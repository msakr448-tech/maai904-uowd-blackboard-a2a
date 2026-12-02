"""Rubric-oriented tests: conditional agent review, staff authorisation, knowledge curation, replan."""
import uuid
import pytest
from app import db
from app.a2a.client import A2AClient
from app.blackboard import store
from app.services import governance, tickets, flows, routing_v2
from app.security import public_user
from app.models.hub import HUB


def actors():
    s = public_user(db.one("SELECT * FROM users WHERE username='1122334'"))
    registry = public_user(db.one("SELECT * FROM users WHERE username='S10001'"))
    it = public_user(db.one("SELECT * FROM users WHERE username='S10002'"))
    admin = public_user(db.one("SELECT * FROM users WHERE username='A00001'"))
    return s, registry, it, admin


def test_risk_agent_independent_a2a_blackboard_audit():
    user, _, _, _ = actors()
    pid = store.create_problem("inquiry", "gateway_agent", audience="student", owner_user_id=user["id"])["problem_id"]
    result = A2AClient("supervisor_agent").send("risk_review_agent", {"action": "review", "problem_id": pid,
              "question": "My examination is starting today and I cannot log in", "audience": "student"})
    assert result["risk_level"] == "high" and result["requires_human"]
    assert any(e["topic"] == "independent_risk_review" and e["source_agent"] == "risk_review_agent"
               for e in store.read(pid, "controller")["entries"])


def test_risk_review_gate_does_not_invent_personal_decisions():
    student, _, _, _ = actors()
    r = routing_v2.chat("Please approve my grade appeal and tuition fee refund", user=student,
                        audience="student", session_id="risk-gate")
    assert r["decision"]["kind"] == "risk_review_handoff"
    assert r["risk"]["requires_human"]
    assert r["status"] == "needs_human" and not r["citations"]


def test_human_review_never_leaks_unapproved_draft_and_staff_permissions():
    student, registry, it, _ = actors()
    t = tickets.create("registry", "Review enrolment appeal", "student asks for an individual decision",
                       requester=student, audience="student")
    review = db.one("SELECT * FROM human_reviews WHERE ticket_id=?", (t["id"],))
    assert review["status"] == "pending"
    assert not any("Proposed response:" in m["body"] and not m["internal"]
                   for m in tickets.get(t["id"])["messages"])
    with pytest.raises(PermissionError):
        governance.decide_review(review["id"], it, "approve", text="Valid policy reference from Registry")
    result = governance.decide_review(review["id"], registry, "approve",
             text="The Registry office has reviewed this request. Please provide the supporting form for manual assessment.")
    assert result["status"] == "approved"
    messages = tickets.get(t["id"])["messages"]
    assert sum(1 for m in messages if m["author_role"] == "staff" and not m["internal"]) == 1
    with pytest.raises(ValueError):
        governance.decide_review(review["id"], registry, "approve")
    assert any(a["action"] == "approve" for a in governance.audit("review", review["id"]))


def test_proposed_faq_requires_independent_approval_and_appears_after_review():
    _, registry, it, admin = actors()
    q = "What is the synthetic campus QA code " + uuid.uuid4().hex[:9].translate(str.maketrans("0123456789", "ghijklmnop")) + "?"
    answer = "The synthetic QA code is available in the demonstration support portal under Training Resources."
    p = governance.propose_kb(registry, "registry", q, answer, ["student"])
    assert p["status"] == "pending"
    assert routing_v2._faq(q, "student") is None
    with pytest.raises(PermissionError):
        governance.decide_proposal(p["id"], registry, "approve")
    with pytest.raises(PermissionError):
        governance.decide_proposal(p["id"], it, "approve")
    assert governance.decide_proposal(p["id"], admin, "approve")["status"] == "approved"
    article = routing_v2._faq(q, "student")
    assert article and article["answer"] == answer
    assert routing_v2._faq(q, "visitor") is None
    assert any(a["action"] == "approve" for a in governance.audit("knowledge", p["id"]))


def test_proposal_personal_data_blocked():
    _, registry, _, _ = actors()
    with pytest.raises(ValueError):
        governance.propose_kb(registry, "registry", "Please advise student 1122334",
                              "This student's personal appeal information should not enter public FAQ.", ["visitor"])


def test_two_agent_controller_replans_when_sources_are_insufficient():
    student, _, _, _ = actors()
    r = routing_v2.chat("How can I file an appeal about Martian meteorites and receive a tuition refund in moon coins?",
                        user=student, audience="student", session_id="retry")
    assert len(r["tasks"]) == 2
    assert r["epochs"] == 2
    entries = store.read(r["problem_id"], "controller", include_history=True)["entries"]
    req = [e for e in entries if e["knowledge_type"] == "request" and e["data"]["need"] == "query_variant"]
    assert req and req[0]["source_agent"] == "verifier_agent" and req[0]["status"] == "fulfilled"
    assert any(e["topic"] == "agenda" and e["data"].get("decision") == "new_epoch" for e in entries)
    plans = [e for e in entries if e["topic"] == "supervisor_plan"]
    assert {p["version"] for p in plans} == {1, 2}          # the supervisor reconsidered its plan in epoch 2
    assert r["status"] in {"partial", "needs_human", "solved"}


def test_urgent_mixed_topic_preserves_emergency_safety_path():
    student, _, _, _ = actors()
    r = flows.chat("I want to end my life and I also have a tuition fee dispute", user=student,
                   audience="student", session_id="crisis", history=[], page=None)
    assert r["type"] == "urgent" and r["ticket"]
