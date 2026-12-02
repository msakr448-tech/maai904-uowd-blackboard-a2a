"""Added acceptance tests for the revised MAAI904 scope. All data is synthetic."""
import json
from app import db
from app.services import flows, live_support, routing_v2
from app.models.hub import HUB
from app.security import public_user
from app.blackboard import store


def users():
    st = public_user(db.one("SELECT * FROM users WHERE username='1122334'"))
    re = public_user(db.one("SELECT * FROM users WHERE username='S10001'"))
    it = public_user(db.one("SELECT * FROM users WHERE username='S10002'"))
    return st, re, it


def test_direct_verified_faq_no_supervisor():
    st, _, _ = users()
    r = flows.chat("How can students get IT support?", user=st, audience="visitor", session_id="fast", history=[], page=None)
    assert r["decision"]["kind"] == "direct_faq"
    assert r["citations"][0]["verified"] is True
    agents = [t["agent"] for t in r["trace"]]
    assert "faq_agent" in agents and "supervisor_agent" not in agents
    assert not any(a.endswith("_department_agent") for a in agents)   # the verified FAQ made retrieval unnecessary


def test_parallel_supervisor_agents_blackboard_provenance():
    st, _, _ = users()
    r = flows.chat("What is the process for withdrawing from a subject and receiving a tuition fee refund?",
                   user=st, audience="visitor", session_id="dual", history=[], page=None)
    assert len(r["tasks"]) == 2
    assert {x["agent"] for x in r["tasks"]} == {"registry_department_agent", "finance_department_agent"}
    e = store.read(r["problem_id"], "controller")["entries"]
    assert {"task_A_result", "task_B_result"}.issubset({x["topic"] for x in e})
    provenance = {x["source_agent"] for x in e if x["topic"].startswith("task_")}
    assert provenance == {"registry_department_agent", "finance_department_agent"}
    # the supervisor was scheduled by the controller and delegated both tasks over direct A2A
    from app import db
    delegated = db.query("SELECT agent FROM a2a_tasks WHERE context_id=? AND sender='supervisor_agent'", (r["problem_id"],))
    assert {d["agent"] for d in delegated} == {"registry_department_agent", "finance_department_agent"}


def test_explicit_human_handoff_is_not_a_synthetic_ai_answer():
    st, _, _ = users()
    r = flows.chat("I want to speak to Registry staff now", user=st, audience="visitor",
                   session_id="human", history=[], page=None)
    assert r["decision"]["kind"] == "live_offer"
    assert r["decision"]["department"] == "registry"


def test_live_operator_and_offline_ticket():
    st, registry, it = users()
    live_support.heartbeat(registry)
    result = live_support.start("registry", "Please help me with enrolment", st)
    assert result["mode"] == "live"
    sid = result["session_id"]
    try:
        live_support.accept(sid, it)
        assert False, "Different department should be blocked"
    except PermissionError:
        pass
    live_support.accept(sid, registry)
    live_support.post(sid, st, "Can you check my query?")
    live_support.post(sid, registry, "Registry operator has received the question")
    msgs = live_support.messages(sid, st)
    assert any(m["role"] == "staff" for m in msgs["messages"])
    live_support.close(sid, registry)
    db.execute("UPDATE live_presence SET last_seen=? WHERE user_id=?", (db.now() - 500, registry["id"]))
    offline = live_support.start("registry", "Please review this request", st)
    assert offline["mode"] == "case" and offline["ticket_id"]


def test_guest_needs_consent_and_cannot_read_student_faq():
    try:
        live_support.start("registry", "Please call me", None, name="Guest", email="test@example.com", consent=False)
        assert False, "Missing consent must fail"
    except ValueError:
        pass
    assert not routing_v2._faq("How can students get IT support?", "visitor")


def test_website_retrieval_accepts_only_fetched_public_page_data(tmp_path):
    from app.config import settings
    original = settings.processed_dir
    settings.processed_dir = tmp_path
    # Local HTML fixture, clearly a TEST record, not claimed as a live UOWD scrape.
    (tmp_path / "website_pages.jsonl").write_text(json.dumps({
        "id": "WEB-TEST-01", "url": "https://www.uowdubai.ac.ae/it-services",
        "title": "IT support", "department": "it_services", "text": "IT services support campus wifi and printing requests",
        "audience": ["visitor", "student", "staff"], "verified": True,
        "fetched_at": "2026-11-29"}) + "\n", encoding="utf-8")
    try:
        HUB.kb.reload()
        result = HUB.kb.search_pages("campus wifi and printing", audience="visitor")
        assert result and result[0][0]["id"] == "WEB-TEST-01"
    finally:
        settings.processed_dir = original
        HUB.kb.reload()


def test_fetched_website_evidence_uses_90_day_freshness_not_faq_expiry():
    import datetime as dt
    from app.services.routing_v2 import _safe_passage
    base = {"id": "WEB-FRESH", "source_type": "public_web_page", "verified": True,
            "answer": "A captured public UOWD page excerpt", "url": "https://www.uowdubai.ac.ae/test",
            "audience": ["visitor", "student", "staff"], "score": 0.92,
            "review_date": (dt.date.today() - dt.timedelta(days=5)).isoformat()}
    assert _safe_passage([base], "visitor", "test") is base
    old = {**base, "review_date": (dt.date.today() - dt.timedelta(days=91)).isoformat()}
    assert _safe_passage([old], "visitor", "test") is None
