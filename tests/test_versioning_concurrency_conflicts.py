"""Engineering considerations of section 8: version control, concurrency control and conflict resolution."""
import threading

import pytest

from app.a2a.client import A2AClient, A2AError
from app.blackboard import store


def bb(client, **data):
    return client.send("blackboard", data, context_id=data.get("problem_id"))


@pytest.fixture()
def pid():
    return bb(A2AClient("console"), action="create_problem", kind="academic")["problem_id"]


def test_every_change_is_a_new_version_and_history_is_kept(pid):
    risk = A2AClient("AcademicRiskAgent")
    h = bb(risk, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis", topic="risk", data={"level": "moderate"})
    v2 = bb(risk, action="update_knowledge", entry_id=h["entry_id"], expected_version=1, data={"level": "elevated"})
    v3 = bb(risk, action="update_knowledge", entry_id=v2["entry_id"], expected_version=2, data={"level": "high"},
            rationale="second reading confirms")
    hist = bb(risk, action="get_history", entry_id=h["entry_id"])["versions"]
    assert [v["version"] for v in hist] == [1, 2, 3]
    assert [v["status"] for v in hist] == ["superseded", "superseded", "active"]
    assert [v["data"]["level"] for v in hist] == ["moderate", "elevated", "high"]
    assert hist[2]["parent_id"] == v2["entry_id"] and v3["entry"]["status_reason"] == "second reading confirms"
    live = bb(risk, action="read_blackboard", problem_id=pid, knowledge_type="hypothesis")["entries"]
    assert len(live) == 1 and live[0]["version"] == 3


def test_stale_writer_gets_a_version_conflict(pid):
    risk = A2AClient("AcademicRiskAgent")
    h = bb(risk, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis", data={"level": "low"})
    bb(risk, action="update_knowledge", entry_id=h["entry_id"], expected_version=1, data={"level": "elevated"})
    with pytest.raises(A2AError) as e:
        bb(risk, action="update_knowledge", entry_id=h["entry_id"], expected_version=1, data={"level": "low"})
    assert e.value.code == "VERSION_CONFLICT" and e.value.details["current_version"] == 2


def test_concurrent_updates_exactly_one_wins(pid):
    risk = A2AClient("AcademicRiskAgent")
    h = bb(risk, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis", data={"n": 0})
    results, barrier = [], threading.Barrier(12)

    def worker(i):
        barrier.wait()
        try:
            bb(risk, action="update_knowledge", entry_id=h["entry_id"], expected_version=1, data={"n": i})
            results.append("ok")
        except A2AError as exc:
            results.append(exc.code)
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 1 and results.count("VERSION_CONFLICT") == 11
    assert len(bb(risk, action="get_history", entry_id=h["entry_id"])["versions"]) == 2


def test_concurrent_writes_are_all_preserved(pid):
    mon = A2AClient("EngagementMonitorAgent")
    threads = [threading.Thread(target=bb, args=(mon,), kwargs=dict(action="write_blackboard", problem_id=pid,
               knowledge_type="observation", topic="engagement", data={"reading": i})) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert bb(mon, action="read_blackboard", problem_id=pid, topic="engagement")["count"] == 20


def test_activation_claim_is_mutually_exclusive(pid):
    out, barrier = [], threading.Barrier(8)

    def worker():
        barrier.wait()
        out.append(bb(A2AClient("AcademicStandingAgent"), action="claim_activation", problem_id=pid, key="AcademicStandingAgent:activate:e0"))
    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(o["granted"] for o in out) == 1


def test_competing_hypotheses_are_preserved_and_resolved_explicitly(pid):
    risk, diag = A2AClient("AcademicRiskAgent"), A2AClient("AcademicStandingAgent")
    a = bb(risk, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis", topic="risk",
           data={"summary": "at risk", "claim": {"key": "academic.risk", "value": "raised"}})
    b = bb(diag, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis", topic="dx",
           data={"summary": "approved absence", "claim": {"key": "academic.risk", "value": "not raised"}})
    hyps = bb(diag, action="get_hypotheses", problem_id=pid)
    assert hyps["count"] == 2 and hyps["competing"][0]["claim_key"] == "academic.risk"   # nothing overwritten
    conflicts = bb(diag, action="get_conflicts", problem_id=pid)["conflicts"]
    assert len(conflicts) == 1 and conflicts[0]["status"] == "open" and len(conflicts[0]["entries"]) == 2
    cid = conflicts[0]["conflict_id"]
    with pytest.raises(A2AError) as e:   # a party to the conflict is not an arbiter
        bb(diag, action="resolve_conflict", problem_id=pid, conflict_id=cid, decision="accept",
           winner_entry_id=b["entry_id"], rationale="mine is better")
    assert e.value.code == "ACCESS_DENIED"
    res = bb(A2AClient("human_reviewer"), action="resolve_conflict", problem_id=pid, conflict_id=cid, decision="accept",
             winner_entry_id=a["entry_id"], rationale="advisor reviewed the figures")
    assert res["conflict"]["status"] == "resolved"
    statuses = {e["source_agent"]: e["status"] for e in bb(diag, action="get_hypotheses", problem_id=pid)["hypotheses"]}
    assert statuses == {"AcademicRiskAgent": "accepted", "AcademicStandingAgent": "rejected"}   # loser kept, not deleted


def test_conflict_converges_when_an_agent_reconsiders(pid):
    risk, diag = A2AClient("AcademicRiskAgent"), A2AClient("AcademicStandingAgent")
    bb(risk, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis",
       data={"claim": {"key": "k", "value": "raised"}})
    d = bb(diag, action="write_blackboard", problem_id=pid, knowledge_type="hypothesis",
           data={"claim": {"key": "k", "value": "not raised"}})
    bb(diag, action="update_knowledge", entry_id=d["entry_id"], expected_version=1, data={"claim": {"key": "k", "value": "raised"}})
    c = bb(diag, action="get_conflicts", problem_id=pid)["conflicts"][0]
    assert c["status"] == "converged" and c["resolution"]["value"] == "raised"


def test_audit_log_records_every_action(pid):
    mon = A2AClient("EngagementMonitorAgent")
    bb(mon, action="write_blackboard", problem_id=pid, knowledge_type="observation", data={"x": 1})
    with pytest.raises(A2AError):
        bb(mon, action="write_blackboard", problem_id=pid, knowledge_type="solution", data={"x": 1})
    actions = [(a["action"], a["agent"]) for a in store.audit_log(pid)]
    assert ("write", "EngagementMonitorAgent") in actions and ("write_denied", "EngagementMonitorAgent") in actions
