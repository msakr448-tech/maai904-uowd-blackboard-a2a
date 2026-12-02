"""Authentic HTTP-level RBAC and approval route tests, no mocked endpoint handlers."""
import uuid
from starlette.testclient import TestClient
from app.main import app
from app.services import tickets
from app import db
from app.security import public_user


def sign_in(client, username, password):
    response = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert response.status_code == 200, response.text


def test_staff_http_review_and_four_eyes_api():
    with TestClient(app) as guest:
        assert guest.get('/api/staff/reviews').status_code == 403
        assert guest.get('/api/staff/kb-proposals').status_code == 403
        student = public_user(db.one("SELECT * FROM users WHERE username='1122334'"))
        t = tickets.create('registry', 'Academic appeal advice', 'Please review the relevant appeal procedure',
                           requester=student, audience='student')
        review_id = db.one('SELECT id FROM human_reviews WHERE ticket_id=?', (t['id'],))['id']
        with TestClient(app) as it:
            sign_in(it, 'S10002', 'Staff@12345')
            r = it.post('/api/staff/reviews/'+review_id+'/decision', json={
                'action':'approve', 'text':'This request needs Registry assessment with valid supporting records.'})
            assert r.status_code == 403
        with TestClient(app) as reg:
            sign_in(reg, 'S10001', 'Staff@12345')
            reviews = reg.get('/api/staff/reviews').json()['reviews']
            assert any(r['id']==review_id for r in reviews)
            sent = reg.post('/api/staff/reviews/'+review_id+'/decision', json={
                'action':'approve', 'text':'Please provide relevant appeal documents for Registry staff assessment.'})
            assert sent.status_code == 200, sent.text
            q = 'What is the approved synthetic task '+uuid.uuid4().hex[:8].translate(str.maketrans('0123456789', 'ghijklmnop'))+'?'  # never a 7+ digit 'student number'
            resp = reg.post('/api/staff/kb-proposals', json={
                'department':'registry','question':q,
                'answer':'For this synthetic demonstration, first submit a request through the student portal.',
                'audience':['student']})
            assert resp.status_code == 200, resp.text
            kid = resp.json()['proposal']['id']
            assert reg.post('/api/staff/kb-proposals/'+kid+'/decision', json={'action':'approve'}).status_code == 403
        with TestClient(app) as admin:
            sign_in(admin, 'A00001', 'Admin@12345')
            assert admin.get('/api/staff/governance/summary').status_code == 200
            approved = admin.post('/api/staff/kb-proposals/'+kid+'/decision', json={'action':'approve'})
            assert approved.status_code == 200 and approved.json()['proposal']['published_kb_id']
