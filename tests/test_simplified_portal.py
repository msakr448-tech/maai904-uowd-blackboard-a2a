from starlette.testclient import TestClient
from app.main import app
from app import db
from app.models.llm import LocalLLM
from app.config import settings
from app.services import routing_v2


def test_simple_pages_and_disabled_identity_endpoints():
    with TestClient(app) as c:
        for path in ('/login.html','/chat.html','/staff.html','/knowledge.html'):
            r=c.get(path)
            assert r.status_code==200 and 'smartassist.js' in r.text and 'UOWD SmartAssist' in r.text
        console = c.get('/console.html')
        assert console.status_code == 200 and 'console.js' in console.text
        assert 'url=/console.html' in c.get('/technical.html').text   # the old admin page now leads to the console
        if not settings.legacy_features:
            assert c.post('/api/auth/face-login',json={}).status_code in (404,405)
            from app.a2a.server import REGISTRY
            assert REGISTRY.get('supervisor_agent') is not None
            assert c.post('/api/recovery/start', json={}).status_code in (404, 405)       # account recovery stays off
            assert REGISTRY.get('account_recovery_agent') is None and REGISTRY.get('fee_plan_agent') is None
            # ID-card and document verification is part of the system (VERIFICATION_FEATURES, on by default)
            assert (REGISTRY.get('face_match_agent') is not None) == settings.id_verification
            assert (REGISTRY.get('document_verification_agent') is not None) == settings.id_verification
        assert c.get('/api/staff/knowledge').status_code==403
        assert c.get('/api/technical/model').status_code==403
        assert c.post('/api/auth/login',json={'username':'A00001','password':'Admin@12345'}).status_code==200
        assert c.get('/api/staff/knowledge').json()['articles']
        assert 'usage' in c.get('/api/technical/model').json()


def test_guest_case_token_is_private_and_requester_can_reply():
    with TestClient(app) as c:
        db.execute('DELETE FROM live_presence')
        r=c.post('/api/live/start',json={'department':'registry','question':'Synthetic guest enquiry','name':'Demo Visitor','email':'guest@example.com','consent':True}).json()
        assert r['mode']=='case' and r['token']
        tid=r['ticket_id']
        assert c.get('/api/tickets/'+tid).status_code==404
        assert c.get('/api/tickets/'+tid+'?token=wrong').status_code==404
        t=c.get('/api/tickets/'+tid,params={'token':r['token']}).json()
        assert t['id']==tid and all(not m['internal'] for m in t['messages'])
        assert c.post('/api/tickets/'+tid+'/reply',json={'token':r['token'],'body':'Additional synthetic information'}).status_code==200
        assert any(m['body']=='Additional synthetic information' for m in c.get('/api/tickets/'+tid,params={'token':r['token']}).json()['messages'])


def test_measured_model_usage_only_from_response(monkeypatch):
    from app.models import llm
    instance=LocalLLM()
    monkeypatch.setattr(instance,'available',lambda:True)
    class Reply:
        def raise_for_status(self): pass
        def json(self): return {'message':{'content':'{"id":"FAQ-1"}'},'prompt_eval_count':31,'eval_count':7}
    monkeypatch.setattr(llm.requests,'post',lambda *a,**k:Reply())
    assert instance.generate_json('system','question',model='test',stage='test_stage',problem_id='TEST')=={'id':'FAQ-1'}
    usage=instance.usage_snapshot()
    assert usage['input_tokens_recent']==31 and usage['output_tokens_recent']==7
    assert usage['recent'][0]['problem_id']=='TEST'


def test_llm_evidence_selection_cannot_invent_passage(monkeypatch):
    from app.models.hub import HUB
    good={'id':'FAQ-1','answer':'Approved policy','score':.9,'verified':True,'audience':['student'],'review_date':'2099-12-31'}
    bad={**good,'id':'FAQ-2','verified':False}
    monkeypatch.setattr(HUB.llm,'available',lambda:True)
    monkeypatch.setattr(HUB.llm,'generate_json',lambda *a,**k:{'id':'FAQ-2'})
    items,method=routing_v2.rank_evidence([good,bad],'policy','student','TEST','test_agent')
    assert items[0]['id']=='FAQ-1' and method=='deterministic_fallback'


def test_conservative_conflicting_evidence_detection():
    a={"id":"A","question":"What is the policy?","answer":"Five days"}
    b={**a,"id":"B","answer":"Ten days"}
    assert routing_v2.evidence_conflict(a,b)
    assert not routing_v2.evidence_conflict(a,{**b,"question":"What is the payment process?"})
