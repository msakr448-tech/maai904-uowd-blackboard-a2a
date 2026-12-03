"""Academic early warning solved by the event-driven controller (iteration, competing hypotheses, hybrid Pub/Sub + A2A)."""
from app import db
from app.a2a.client import A2AClient
from app.blackboard.controller import CONTROLLER
from app.services import academic_cases


def snapshot(pid):
    return A2AClient("console").send("blackboard", {"action": "get_snapshot", "problem_id": pid})


def test_student_1001_iterative_hybrid_problem_solving():
    pid = academic_cases.open_case("STUDENT-1001")
    run = CONTROLLER.run(pid)
    snap = snapshot(pid)
    entries = snap["entries"]
    heads = {e["topic"]: e for e in entries if e["status"] != "superseded"}
    # observation -> hypothesis -> knowledge -> assessment -> intervention -> controller completes
    assert run["status"] == "solved" and run["completion"]["sufficient"]
    assert heads["engagement"]["data"] == {**heads["engagement"]["data"], "attendance_pct": 58, "avg_mark": 44, "missing_assessments": 2}
    assert heads["risk_hypothesis"]["data"]["statements"] == ["Possible academic risk", "Further review by an academic advisor required"]
    assert heads["standing_assessment"]["data"]["headline"] == "Student at risk of not meeting academic progress requirements"
    assert "Requires academic advisor review" in heads["standing_assessment"]["data"]["statements"]
    rec = heads["intervention"]
    assert "Refer to the student's academic advisor" in rec["data"]["actions"] and rec["status"] == "accepted"
    assert rec["status_by"] == "controller"
    assert rec["data"]["urgency"] == "advisor contact within 48 hours" and any("Student Services" in a for a in rec["data"]["actions"])
    # iteration: the Standing agent found one snapshot insufficient, requested an update, then reconsidered
    req = next(e for e in entries if e["knowledge_type"] == "request")
    assert req["source_agent"] == "AcademicStandingAgent" and req["data"]["need"] == "engagement_update" and req["status"] == "fulfilled"
    assert heads["engagement_update"]["source_agent"] == "EngagementMonitorAgent"
    assert run["epochs"] == 2 and heads["standing_assessment"]["version"] == 2
    # hybrid flow: the early-alert event woke the Standing agent via Pub/Sub; it delegated analysis over direct A2A
    first = next(e for e in entries if e["topic"] == "standing_assessment" and e["version"] == 1)
    assert first["context"]["via"] == "pubsub" and first["context"]["event_seq"]
    delegations = db.query("SELECT * FROM a2a_tasks WHERE context_id=? AND sender='AcademicStandingAgent' AND agent='AcademicPolicyAgent'", (pid,))
    assert delegations and all(d["action"] == "analyze" for d in delegations)
    # the controller recorded its decisions on the board
    agenda = [e for e in entries if e["topic"] == "agenda"]
    assert any(a["data"]["decision"] == "fulfil_requests" for a in agenda)
    assert any(a["data"]["decision"] == "new_epoch" for a in agenda)
    completion = next(e for e in entries if e["topic"] == "completion")
    assert all(c["met"] for c in completion["data"]["criteria"])


def test_student_1002_competing_hypotheses_converge_after_iteration():
    pid = academic_cases.open_case("STUDENT-1002")
    run = CONTROLLER.run(pid)
    snap = snapshot(pid)
    assert run["status"] == "solved"
    conflict = snap["conflicts"][0]
    assert conflict["claim_key"] == "academic.at_risk" and conflict["status"] == "converged"
    hist = [e for e in snap["entries"] if e["topic"] == "risk_hypothesis"]
    assert [h["data"]["claim"]["value"] for h in sorted(hist, key=lambda h: h["version"])] == ["raised", "not raised"]
    assert run["final"]["headline"] == "No intervention needed on current observations"


def test_student_1003_no_iteration_needed():
    pid = academic_cases.open_case("STUDENT-1003")
    run = CONTROLLER.run(pid)
    assert run["status"] == "solved" and run["epochs"] == 1
    assert not [e for e in snapshot(pid)["entries"] if e["knowledge_type"] == "request"]


def test_controller_closes_unresolvable_problem_safely():
    pid = academic_cases.open_case(custom={"snapshots": [{"attendance_pct": 50, "avg_mark": 38, "missing_assessments": 3, "lms_logins_week": 0}]})
    run = CONTROLLER.run(pid)
    # one snapshot only: the feed returns the unchanged figures at the next checkpoint, so the risk is confirmed
    assert run["status"] in ("solved", "needs_human") and run["final"]["escalate_to_advisor"]


def test_rerun_opens_exactly_one_new_epoch_per_new_request():
    pid = academic_cases.open_case("STUDENT-1001")
    first = CONTROLLER.run(pid)
    assert first["epochs"] == 2
    A2AClient("console").send("blackboard", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "request",
                                             "topic": "request:engagement_update",
                                             "data": {"need": "engagement_update", "reason": "one more checkpoint"}})
    again = CONTROLLER.run(pid)
    assert again["epochs"] == 3   # the old fulfilled request must not open an extra epoch


def test_human_operator_can_trigger_another_iteration():
    pid = academic_cases.open_case("STUDENT-1003")
    CONTROLLER.run(pid)
    A2AClient("console").send("blackboard", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "request",
                                             "topic": "request:engagement_update",
                                             "data": {"need": "engagement_update", "reason": "advisor asks for the next checkpoint"}})
    run = CONTROLLER.run(pid)
    snap = snapshot(pid)
    assert run["status"] == "solved" and snap["problem"]["epoch"] == 1
    assert any(e["topic"] == "engagement_update" for e in snap["entries"])
    # the Standing agent reconsidered with two snapshots (new version); the unchanged intervention is NOT re-versioned
    assert max(e["version"] for e in snap["entries"] if e["topic"] == "standing_assessment") == 2
    rec = [e for e in snap["entries"] if e["topic"] == "intervention"]
    assert len(rec) == 1 and rec[0]["status"] == "accepted"
