"""The Blackboard as an independent A2A server: the six operations of the brief, validation, provenance and access
control - all exercised through real A2A message/send calls (never by importing the store)."""
import pytest

from app.a2a import protocol as P
from app.a2a.client import A2AClient, A2AError
from app.a2a.server import REGISTRY
from app.services import cardio_cases

CONSOLE, MON, DIAG, RISK = (A2AClient(n) for n in ("console", "MonitoringAgent", "DiagnosisAgent", "RiskAssessmentAgent"))


def bb(client, **data):
    return client.send("blackboard", data, context_id=data.get("problem_id"))


def err(client, **data) -> A2AError:
    with pytest.raises(A2AError) as e:
        bb(client, **data)
    return e.value


@pytest.fixture()
def patient():
    return bb(CONSOLE, action="create_problem", kind="cardio", title="ops test")["problem_id"]


def test_brief_example_requests_work_verbatim(patient):
    # Section 3 of the brief: the Monitoring agent writes an observation ...
    w = bb(MON, action="write_blackboard", problem_id=patient, knowledge_type="observation", source_agent="MonitoringAgent",
           data={"heart_rate": 145, "blood_pressure": "150/95", "ecg_status": "abnormal"})
    assert w["ok"] and w["operation"] == "write_blackboard" and w["entry"]["source_agent"] == "MonitoringAgent"
    assert w["entry"]["topic"] == "observation" and w["version"] == 1 and w["timestamp"]
    # ... and the Diagnosis agent reads it back
    r = bb(DIAG, action="read_blackboard", problem_id=patient, knowledge_type="observation")
    assert r["count"] == 1 and r["entries"][0]["data"]["heart_rate"] == 145


def test_all_six_operations(patient):
    h = bb(RISK, action="write_blackboard", problem_id=patient, knowledge_type="hypothesis", topic="risk",
           data={"summary": "Possible cardiovascular abnormality"}, confidence=0.6)
    upd = bb(RISK, action="update_knowledge", entry_id=h["entry_id"], expected_version=1,
             data={"summary": "Possible cardiovascular abnormality", "confirmed": True}, confidence=0.8)
    assert upd["version"] == 2 and upd["entry"]["lineage_id"] == h["entry_id"]
    assert bb(DIAG, action="get_hypotheses", problem_id=patient)["count"] == 1
    bb(A2AClient("RecommendationAgent"), action="write_blackboard", problem_id=patient, knowledge_type="recommendation",
       topic="recommendation", data={"headline": "Escalate"})                       # alias -> solution
    sol = bb(DIAG, action="get_solutions", problem_id=patient)
    assert sol["count"] == 1 and sol["solutions"][0]["knowledge_type"] == "solution"
    st = bb(DIAG, action="get_problem_status", problem_id=patient)
    assert st["counts"] == {"hypothesis": 1, "solution": 1} and st["revisions"] == 1 and st["status"] == "open"


def test_validation_rejects_malformed_requests(patient):
    assert err(MON, action="write_blackboard", problem_id=patient, knowledge_type="observation", data={}, oops=1).code == "VALIDATION_ERROR"
    assert err(MON, action="write_blackboard", problem_id=patient, knowledge_type="rumour", data={}).code == "VALIDATION_ERROR"
    assert err(MON, action="write_blackboard", problem_id=patient, knowledge_type="observation", data={}, confidence=3).code == "VALIDATION_ERROR"
    assert err(MON, action="read_blackboard").code == "VALIDATION_ERROR"
    assert err(MON, action="drop_table", problem_id=patient).code == "UNKNOWN_OPERATION"
    assert err(MON, action="read_blackboard", problem_id="NOPE-1").code == "NOT_FOUND"


def test_provenance_cannot_be_self_declared(patient):
    e = err(DIAG, action="write_blackboard", problem_id=patient, knowledge_type="observation",
            source_agent="MonitoringAgent", data={"heart_rate": 40})
    assert e.code == "ACCESS_DENIED" and "authenticated caller" in str(e)
    audit = bb(CONSOLE, action="get_snapshot", problem_id=patient)["audit"]
    assert any(a["action"] == "impersonation_denied" and a["agent"] == "DiagnosisAgent" for a in audit)


def test_unauthenticated_and_forged_callers_are_refused(patient):
    req = P.rpc_request("message/send", {"message": P.data_message({"action": "read_blackboard", "problem_id": patient})})
    t = REGISTRY.dispatch("blackboard", req)["result"]                       # no credential at all
    assert t["status"]["state"] == "failed" and P.task_result(t)["error"]["code"] == "ACCESS_DENIED"
    forged = P.data_message({"action": "read_blackboard", "problem_id": patient}, sender="console", auth_token="0" * 64)
    t = REGISTRY.dispatch("blackboard", P.rpc_request("message/send", {"message": forged}))["result"]
    assert t["status"]["state"] == "failed" and t["metadata"]["sender"] == "anonymous"


def test_write_rights_domains_and_restricted_reads(patient):
    assert err(MON, action="write_blackboard", problem_id=patient, knowledge_type="solution", data={"x": 1}).code == "ACCESS_DENIED"
    # UOWD agents cannot even read patient problems (domain scoping)
    assert err(A2AClient("faq_agent"), action="read_blackboard", problem_id=patient).code == "ACCESS_DENIED"
    assert err(A2AClient("unknown_agent"), action="get_problem_status", problem_id=patient).code == "ACCESS_DENIED"
    # restricted entries are withheld from principals without read_restricted rights
    gw = A2AClient("gateway_agent")
    pid = bb(gw, action="create_problem", kind="inquiry")["problem_id"]
    bb(gw, action="write_blackboard", problem_id=pid, knowledge_type="observation", topic="user_message",
       sensitivity="restricted", data={"text": "my student number is 1122334"})
    seen = bb(A2AClient("registry_department_agent"), action="read_blackboard", problem_id=pid)
    assert seen["count"] == 0 and seen["withheld"] == 1
    assert bb(A2AClient("context_agent"), action="read_blackboard", problem_id=pid)["count"] == 1


def test_only_authors_revise_and_only_arbiters_judge(patient):
    h = bb(RISK, action="write_blackboard", problem_id=patient, knowledge_type="hypothesis", data={"summary": "x"})
    assert err(DIAG, action="update_knowledge", entry_id=h["entry_id"], expected_version=1, data={"summary": "y"}).code == "ACCESS_DENIED"
    assert err(DIAG, action="update_knowledge", entry_id=h["entry_id"], expected_version=1, status="rejected",
               rationale="I disagree").code == "ACCESS_DENIED"
    ok = bb(A2AClient("controller"), action="update_knowledge", entry_id=h["entry_id"], expected_version=1,
            status="accepted", rationale="sufficient evidence")
    assert ok["entry"]["status"] == "accepted" and ok["entry"]["status_by"] == "controller"
    assert err(A2AClient("controller"), action="update_knowledge", entry_id=h["entry_id"], expected_version=1,
               status="rejected").code == "VALIDATION_ERROR"   # decisions need a rationale


def test_requests_are_fulfilled_by_matching_contributions(patient):
    req = bb(DIAG, action="write_blackboard", problem_id=patient, knowledge_type="request", topic="request:vitals_repeat",
             data={"need": "vitals_repeat", "reason": "single reading"})
    assert req["entry"]["status"] == "open"
    bb(MON, action="write_blackboard", problem_id=patient, knowledge_type="observation", topic="vitals_repeat",
       data={"heart_rate": 120})
    after = bb(CONSOLE, action="read_blackboard", problem_id=patient, knowledge_type="request")["entries"][0]
    assert after["status"] == "fulfilled" and "MonitoringAgent" in after["status_reason"]


def test_closed_problems_reject_late_contributions():
    pid = cardio_cases.open_case("PATIENT-1003")
    bb(A2AClient("controller"), action="set_problem_status", problem_id=pid, status="solved")
    assert err(MON, action="write_blackboard", problem_id=pid, knowledge_type="observation", data={"x": 1}).code == "PROBLEM_CLOSED"


def test_blackboard_agent_card_publishes_operation_schemas():
    card = A2AClient("console").card("blackboard")
    ops = card["x-blackboard"]["operations"]
    assert {"read_blackboard", "write_blackboard", "update_knowledge", "get_hypotheses", "get_solutions",
            "get_problem_status"} <= set(ops)
    assert "expected_version" in ops["update_knowledge"]["schema"]["required"]
    assert card["securitySchemes"]["agentToken"]["in"] == "header"
