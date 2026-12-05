"""Regressions found by running the live system: verifier permissions and keyword routing."""
from app.blackboard import acl
from app.services import evidence
from app import db
from app.services import flows


def test_verifier_may_record_its_evidence_route_hypothesis():
    # the verifier writes an `evidence_route` hypothesis when the evidence points to another department
    assert "hypothesis" in acl.POLICIES["verifier_agent"].write


def test_wellbeing_and_withdrawal_reach_the_right_departments():
    assert evidence.departments_for("I feel overwhelmed and want to drop out") == ["registry", "wellbeing"]
    assert evidence.departments_for("I feel stressed and want to talk to a counsellor") == ["wellbeing"]


def test_two_part_question_names_both_departments():
    assert evidence.departments_for("Can I pay my fees in instalments and how do I get my student ID card?") == ["finance", "facilities"]


def test_follow_up_pronoun_keeps_the_previous_topic():
    from app.agents.inquiry import ContextAgent
    q1 = "How do I submit an academic appeal?"
    assert ContextAgent._resolve("Where should I submit it?", q1, True) == "Where should I submit the academic appeal?"
    assert ContextAgent._resolve("Who decides it?", q1, True) == "Who decides the academic appeal?"
    st = db.one("SELECT * FROM users WHERE username='1122334'")
    r1 = flows.chat(q1, user=st, audience="student", session_id="mem", history=[], page=None)
    h = [{"role": "user", "text": q1}, {"role": "assistant", "text": r1["answer"]}]
    r2 = flows.chat("Where should I submit it?", user=st, audience="student", session_id="mem", history=h, page=None)
    assert "Registry" in r2["answer"] and "ITTS" not in r2["answer"]


def test_follow_up_ignores_a_bad_llm_rewrite(monkeypatch):
    from app.agents import inquiry
    bad = ["Sure! You can email your documents to the office.", ""]   # an answer instead of a rewrite / nothing
    for reply in bad:
        monkeypatch.setattr(inquiry.ContextAgent, "think", lambda self, *a, **k: reply)
        st = db.one("SELECT * FROM users WHERE username='1122334'")
        q1 = "How do I submit an academic appeal?"
        r1 = flows.chat(q1, user=st, audience="student", session_id="llm", history=[], page=None)
        h = [{"role": "user", "text": q1}, {"role": "assistant", "text": r1["answer"]}]
        r2 = flows.chat("and where to submit it", user=st, audience="student", session_id="llm", history=h, page=None)
        assert "Registry" in r2["answer"] and "ITTS" not in r2["answer"]
