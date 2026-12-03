"""Publish/Subscribe broker and A2A protocol behaviour (task lifecycle, non-blocking tasks, cancellation, cards)."""
import threading
import time

from app.a2a import protocol as P
from app.a2a.client import A2AClient
from app.a2a.server import REGISTRY, A2AAgent
from app.pubsub import PUBSUB
from app.pubsub.broker import LocalBroker


def test_wildcards_durable_replay_and_isolated_failures():
    b = LocalBroker(persist=True)
    got = []
    b.subscribe("academic.*", lambda t, p: got.append((t, p["n"])), "ok")
    b.subscribe("*", lambda t, p: 1 / 0, "faulty")
    first = b.publish("academic.engagement.alert", {"n": 1, "problem_id": "P-X"}, "test")
    b.publish("academic.other", {"n": 2}, "test")
    b.publish("bb.entry.created", {"n": 3}, "test")
    assert b.drain(5)
    assert got == [("academic.engagement.alert", 1), ("academic.other", 2)]
    subs = {s["subscriber"]: s for s in b.subscriptions()}
    assert subs["faulty"]["failed"] == 3 and subs["ok"]["delivered"] == 2       # failures never reach the publisher
    replay = b.events(after=first["seq"] - 1, pattern="academic.*")
    assert [e["payload"]["n"] for e in replay][:2] == [1, 2]
    assert b.events(problem_id="P-X")[-1]["event_id"] == first["event_id"]


def test_blackboard_publishes_change_notifications():
    seen = []
    sid = PUBSUB.subscribe("bb.*", lambda t, p: seen.append(t), "test-listener")
    try:
        c = A2AClient("console")
        pid = c.send("blackboard", {"action": "create_problem", "kind": "academic"})["problem_id"]
        A2AClient("EngagementMonitorAgent").send("blackboard", {"action": "write_blackboard", "problem_id": pid,
                                                          "knowledge_type": "observation", "data": {"hr": 1}})
        PUBSUB.drain(5)
        assert "bb.problem.created" in seen and "bb.entry.created" in seen
    finally:
        PUBSUB.unsubscribe(sid)


class SlowAgent(A2AAgent):
    name = "slow_test_agent"

    def handle(self, data, context_id):
        time.sleep(data.get("sleep", 0.3))
        return {"note": "done", "echo": data.get("x")}


def test_non_blocking_task_lifecycle_and_events():
    REGISTRY.register(SlowAgent())
    states = []
    sid = PUBSUB.subscribe("a2a.task.*", lambda t, p: states.append(p["state"]) if p["agent"] == "slow_test_agent" else None, "t")
    try:
        c = A2AClient("console")
        t = c.submit("slow_test_agent", {"action": "go", "x": 7}, context_id="ctx-1")
        assert t["status"]["state"] == "submitted"
        for _ in range(50):
            got = c.get_task("slow_test_agent", t["id"])
            if got["status"]["state"] == "completed":
                break
            time.sleep(0.05)
        assert P.task_result(got)["echo"] == 7 and got["metadata"]["sender"] == "console"
        for _ in range(100):  # the completion event is published right after the task state is stored
            PUBSUB.drain(1)
            if "completed" in states:
                break
            time.sleep(0.02)
        assert states[:1] == ["submitted"] and "working" in states and states[-1] == "completed"
        from app import db
        row = db.one("SELECT * FROM a2a_tasks WHERE task_id=?", (t["id"],))
        assert row["state"] == "completed" and row["sender"] == "console"      # persisted task tracking
    finally:
        PUBSUB.unsubscribe(sid)


def test_cancel_and_protocol_errors():
    REGISTRY.register(SlowAgent())
    c = A2AClient("console")
    blockers = [c.submit("slow_test_agent", {"sleep": 0.4}) for _ in range(20)]   # saturate the worker pool
    t = c.submit("slow_test_agent", {"sleep": 0.1})
    out = c.cancel_task("slow_test_agent", t["id"])
    assert out["status"].get("cancelRequested")
    assert REGISTRY.dispatch("nope", P.rpc_request("message/send", {"message": P.data_message({})}))["error"]["code"] == P.METHOD_NOT_FOUND
    assert REGISTRY.dispatch("blackboard", P.rpc_request("tasks/get", {"id": "missing"}))["error"]["code"] == P.TASK_NOT_FOUND
    assert REGISTRY.dispatch("blackboard", {"method": "x"})["error"]["code"] == P.INVALID_REQUEST


def test_agent_cards_publish_scheduling_metadata():
    cards = {a.name: a.card("http://test") for a in REGISTRY.agents.values()}
    assert {"blackboard", "supervisor_agent", "registry_department_agent", "EngagementMonitorAgent", "AcademicStandingAgent"} <= set(cards)
    assert cards["composer_agent"]["x-blackboard"]["trigger"]["priority"] == 40
    assert cards["EngagementMonitorAgent"]["x-blackboard"]["provides"] == ["engagement_update"]
    assert cards["AcademicStandingAgent"]["x-blackboard"]["subscribes"] == ["academic.engagement.alert"]
    assert cards["verifier_agent"]["x-blackboard"]["arbiter_for"] == ["route.", "answer:"]
    assert cards["knowledge_gap_agent"]["x-blackboard"]["trigger"] == {}   # event-driven observer, never scheduled
    assert cards["blackboard"]["security"] == [{"agentToken": []}]


def test_direct_delegation_to_department_agent():
    out = A2AClient("tester").send("library_department_agent", {"action": "lookup", "query": "library opening hours",
                                                                "audience": "student"})
    assert out["passages"] and out["passages"][0]["department"] == "library"
