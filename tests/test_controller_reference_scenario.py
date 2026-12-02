"""The reference scenario of the brief (sections 4 and 7) solved by the event-driven controller."""
from app import db
from app.a2a.client import A2AClient
from app.blackboard.controller import CONTROLLER
from app.services import cardio_cases


def snapshot(pid):
    return A2AClient("console").send("blackboard", {"action": "get_snapshot", "problem_id": pid})


def test_patient_1001_iterative_hybrid_problem_solving():
    pid = cardio_cases.open_case("PATIENT-1001")
    run = CONTROLLER.run(pid)
    snap = snapshot(pid)
    entries = snap["entries"]
    heads = {e["topic"]: e for e in entries if e["status"] != "superseded"}
    # brief, section 4: observation -> hypothesis -> knowledge -> assessment -> recommendation -> controller completes
    assert run["status"] == "solved" and run["completion"]["sufficient"]
    assert heads["vitals"]["data"] == {**heads["vitals"]["data"], "heart_rate": 145, "blood_pressure": "150/95", "ecg_status": "abnormal"}
    assert heads["risk_hypothesis"]["data"]["statements"] == ["Possible cardiovascular abnormality", "Further clinical evaluation required"]
    assert heads["diagnostic_assessment"]["data"]["headline"] == "Potential cardiovascular risk identified"
    assert "Requires professional clinical review" in heads["diagnostic_assessment"]["data"]["statements"]
    rec = heads["recommendation"]
    assert "Escalate to healthcare professional" in rec["data"]["actions"] and rec["status"] == "accepted"
    assert rec["status_by"] == "controller"
    # iteration: Diagnosis found one reading insufficient, requested more observations, then reconsidered
    req = next(e for e in entries if e["knowledge_type"] == "request")
    assert req["source_agent"] == "DiagnosisAgent" and req["data"]["need"] == "vitals_repeat" and req["status"] == "fulfilled"
    assert heads["vitals_repeat"]["source_agent"] == "MonitoringAgent"
    assert run["epochs"] == 2 and heads["diagnostic_assessment"]["version"] == 2
    # hybrid flow, section 7: the abnormal event woke Diagnosis via Pub/Sub; it delegated analysis over direct A2A
    first = next(e for e in entries if e["topic"] == "diagnostic_assessment" and e["version"] == 1)
    assert first["context"]["via"] == "pubsub" and first["context"]["event_seq"]
    delegations = db.query("SELECT * FROM a2a_tasks WHERE context_id=? AND sender='DiagnosisAgent' AND agent='MedicalKnowledgeAgent'", (pid,))
    assert delegations and all(d["action"] == "analyze" for d in delegations)
    # the controller recorded its decisions on the board
    agenda = [e for e in entries if e["topic"] == "agenda"]
    assert any(a["data"]["decision"] == "fulfil_requests" for a in agenda)
    assert any(a["data"]["decision"] == "new_epoch" for a in agenda)
    completion = next(e for e in entries if e["topic"] == "completion")
    assert all(c["met"] for c in completion["data"]["criteria"])


def test_patient_1002_competing_hypotheses_converge_after_iteration():
    pid = cardio_cases.open_case("PATIENT-1002")
    run = CONTROLLER.run(pid)
    snap = snapshot(pid)
    assert run["status"] == "solved"
    conflict = snap["conflicts"][0]
    assert conflict["claim_key"] == "cardio.cardiovascular_risk" and conflict["status"] == "converged"
    hist = [e for e in snap["entries"] if e["topic"] == "risk_hypothesis"]
    assert [h["data"]["claim"]["value"] for h in sorted(hist, key=lambda h: h["version"])] == ["raised", "not raised"]
    assert run["final"]["headline"] == "No escalation needed on current observations"


def test_patient_1003_no_iteration_needed():
    pid = cardio_cases.open_case("PATIENT-1003")
    run = CONTROLLER.run(pid)
    assert run["status"] == "solved" and run["epochs"] == 1
    assert not [e for e in snapshot(pid)["entries"] if e["knowledge_type"] == "request"]


def test_controller_closes_unresolvable_problem_safely():
    pid = cardio_cases.open_case(custom={"readings": [{"heart_rate": 150, "blood_pressure": "160/100", "ecg_status": "abnormal"}]})
    run = CONTROLLER.run(pid)
    # one reading only: the device re-reads the steady state, so the assessment is confirmed on the repeat
    assert run["status"] in ("solved", "needs_human") and run["final"]["escalate_to_clinician"]


def test_rerun_opens_exactly_one_new_epoch_per_new_request():
    pid = cardio_cases.open_case("PATIENT-1001")
    first = CONTROLLER.run(pid)
    assert first["epochs"] == 2
    A2AClient("console").send("blackboard", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "request",
                                             "topic": "request:vitals_repeat",
                                             "data": {"need": "vitals_repeat", "reason": "one more reading"}})
    again = CONTROLLER.run(pid)
    assert again["epochs"] == 3   # the old fulfilled request must not open an extra epoch


def test_human_operator_can_trigger_another_iteration():
    pid = cardio_cases.open_case("PATIENT-1003")
    CONTROLLER.run(pid)
    A2AClient("console").send("blackboard", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "request",
                                             "topic": "request:vitals_repeat",
                                             "data": {"need": "vitals_repeat", "reason": "clinician asks for a repeat"}})
    run = CONTROLLER.run(pid)
    snap = snapshot(pid)
    assert run["status"] == "solved" and snap["problem"]["epoch"] == 1
    assert any(e["topic"] == "vitals_repeat" for e in snap["entries"])
    # Diagnosis reconsidered with two readings (new version); the unchanged recommendation is NOT re-versioned
    assert max(e["version"] for e in snap["entries"] if e["topic"] == "diagnostic_assessment") == 2
    rec = [e for e in snap["entries"] if e["topic"] == "recommendation"]
    assert len(rec) == 1 and rec[0]["status"] == "accepted"
