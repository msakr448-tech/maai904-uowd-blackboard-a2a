"""LangGraph and CrewAI agents. Without the optional packages the built-in fallbacks run; with them (CI installs
requirements-frameworks.txt in a separate job) the real libraries are used and checked."""
import importlib.util

import pytest

from app.a2a.client import A2AClient
from app.agents.frameworks import crew as crew_mod
from app.agents.frameworks import graph
from app.blackboard.controller import CONTROLLER
from app.services import cardio_cases

HAS_LANGGRAPH = importlib.util.find_spec("langgraph") is not None
HAS_CREWAI = importlib.util.find_spec("crewai") is not None


def entries(pid):
    return A2AClient("console").send("blackboard", {"action": "get_snapshot", "problem_id": pid})["entries"]


def test_backend_matches_installed_packages():
    assert graph.BACKEND == ("langgraph" if HAS_LANGGRAPH else "builtin")
    assert crew_mod.CREWAI is HAS_CREWAI


def test_diagnosis_reasoning_runs_as_a_state_graph():
    pid = cardio_cases.open_case("PATIENT-1001")
    run = CONTROLLER.run(pid)
    assert run["status"] == "solved"
    versions = sorted((e for e in entries(pid) if e["topic"] == "diagnostic_assessment"), key=lambda e: e["version"])
    first, last = versions[0]["data"]["reasoning_graph"], versions[-1]["data"]["reasoning_graph"]
    assert first["framework"] == graph.BACKEND and last["framework"] == graph.BACKEND
    assert first["path"] == ["load", "delegate", "assess", "request_more"]      # one reading: ask for more
    assert last["path"] == ["load", "delegate", "assess", "conclude"]           # after the repeat reading


def test_crew_agent_contributes_a_clinician_brief():
    pid = cardio_cases.open_case("PATIENT-1001")
    CONTROLLER.run(pid)
    brief = next(e for e in entries(pid) if e["topic"] == "clinician_brief" and e["status"] != "superseded")
    assert brief["source_agent"] == "ClinicalBriefCrew"
    d = brief["data"]
    assert d["crew"] == ["Clinical data analyst", "Clinical handover writer"]
    for part in ("Situation:", "Background:", "Assessment:", "Recommendation:") if not d["llm_generated"] else ():
        assert part in d["brief"]
    if not d["llm_generated"]:
        assert d["framework"] == "deterministic fallback" and d["fallback_reason"]


def test_agent_cards_name_their_framework():
    cards = {c["name"]: c for c in (A2AClient("x").card(n) for n in ("DiagnosisAgent", "ClinicalBriefCrew", "MonitoringAgent"))}
    assert cards["DiagnosisAgent"]["x-blackboard"]["framework"] == "LangGraph"
    assert cards["ClinicalBriefCrew"]["x-blackboard"]["framework"] == "CrewAI"
    assert cards["MonitoringAgent"]["x-blackboard"]["framework"] == "native Python"


@pytest.mark.skipif(not HAS_LANGGRAPH, reason="LangGraph not installed")
def test_real_langgraph_compiles_and_routes():
    from app.agents.cardio import DiagnosisState
    g = graph.new_graph(DiagnosisState)
    g.add_node("a", lambda s: {"path": s["path"] + ["a"], "decision": "x"})
    g.add_node("b", lambda s: {"path": s["path"] + ["b"]})
    g.set_entry_point("a")
    g.add_conditional_edges("a", lambda s: s["decision"], {"x": "b"})
    g.add_edge("b", graph.END)
    assert g.compile().invoke({"path": []})["path"] == ["a", "b"]


@pytest.mark.skipif(not HAS_CREWAI, reason="CrewAI not installed")
def test_real_crewai_crew_is_built_correctly():
    c = crew_mod.build_crew("ollama/qwen2.5:3b-instruct")   # building does not call the model
    assert [a.role for a in c.agents] == ["Clinical data analyst", "Clinical handover writer"]
    assert len(c.tasks) == 2 and c.tasks[1].context == [c.tasks[0]]
    assert str(c.process).lower().endswith("sequential")


def test_builtin_graph_semantics_match_langgraph_contract():
    g = graph.MiniStateGraph(dict)
    g.add_node("load", lambda s: {"n": 1})
    g.add_node("more", lambda s: {"n": s["n"] + 1})
    g.set_entry_point("load")
    g.add_conditional_edges("load", lambda s: "go", {"go": "more"})
    g.add_edge("more", graph.END)
    assert g.compile().invoke({})["n"] == 2
