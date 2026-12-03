"""AdvisorBriefCrew - a knowledge source built with CrewAI.

A crew of two CrewAI agents turns the findings on the Blackboard into a briefing for the student's academic advisor
(SBAR: Situation, Background, Assessment, Recommendation):
  * Student-success analyst - extracts the facts that matter from the Blackboard findings
  * Advisor briefing writer - writes the SBAR brief from the analyst's notes (sequential process)
The crew is wrapped as an ordinary knowledge source: the controller activates it from its Agent Card, it reads and
writes the Blackboard through A2A, and its output is an `analysis/advisor_brief` entry with provenance.

LLM: CREWAI_LLM (LiteLLM model string). Default "ollama/<LLM_FAST_MODEL>" (local). Also e.g. "groq/llama-3.1-8b-instant"
with GROQ_API_KEY, or "gemini/gemini-1.5-flash" with GEMINI_API_KEY. When CrewAI is not installed, or no model is
reachable, the agent writes a deterministic SBAR brief instead and records why (framework field).
Numbers in the generated text that are not present in the source findings are flagged.
"""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from ...config import settings
from ..base import KnowledgeSource, skill

try:  # pragma: no cover - exercised in CI where CrewAI is installed
    from crewai import LLM, Agent, Crew, Process, Task

    CREWAI = True
except Exception:  # CrewAI not installed
    CREWAI = False

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="crewai")
KEYS = {"groq/": "GROQ_API_KEY", "gemini/": "GEMINI_API_KEY", "openai/": "OPENAI_API_KEY"}
ROLES = ["Student-success analyst", "Advisor briefing writer"]


def model_name() -> str:
    return os.environ.get("CREWAI_LLM") or f"ollama/{settings.llm_fast_model}"


def build_crew(model: str | None = None):
    """Build (not run) the two-agent crew. Separated so tests can inspect the crew without calling a model."""
    model = model or model_name()
    llm = LLM(model=model, base_url=settings.ollama_url if model.startswith("ollama/") else None, temperature=0)
    analyst = Agent(role=ROLES[0],
                    goal="Extract the relevant facts about a student's academic engagement from a shared blackboard",
                    backstory="You review attendance, marks, missing work, risk hypotheses and academic guidance. You only "
                              "report facts that are present in the data you are given and you never judge the student.",
                    llm=llm, allow_delegation=False, verbose=False)
    writer = Agent(role=ROLES[1],
                   goal="Write a short SBAR brief an academic advisor can read in 30 seconds before meeting the student",
                   backstory="You write concise, supportive SBAR briefs (Situation, Background, Assessment, Recommendation) "
                             "from an analyst's notes, without adding facts, numbers or decisions.",
                   llm=llm, allow_delegation=False, verbose=False)
    extract = Task(description="Case findings from the blackboard (JSON): {findings}\n"
                               "List the key facts: attendance, marks, missing assessments, online activity, how they "
                               "changed between snapshots, risk level, guidance criteria met, and the proposed intervention.",
                   expected_output="A bullet list of facts taken only from the findings", agent=analyst)
    brief = Task(description="Write an SBAR brief for the academic advisor from the analyst's facts. Four short labelled "
                             "lines: Situation, Background, Assessment, Recommendation. End with: 'For advisor review.'",
                 expected_output="Four SBAR lines and the review note", agent=writer, context=[extract])
    return Crew(agents=[analyst, writer], tasks=[extract, brief], process=Process.sequential, verbose=False)


class AdvisorBriefCrew(KnowledgeSource):
    name = "AdvisorBriefCrew"
    framework = "CrewAI"
    domains = ("academic",)
    description = ("CrewAI crew (student-success analyst + briefing writer) that turns the Blackboard findings into an "
                   "SBAR brief for the student's academic advisor.")
    role = "analysis"
    priority = 60
    trigger = {"requires": ["intervention", "standing_assessment"], "absent": ["advisor_brief"], "epoch_scoped": True}
    skills = [skill("advisor_brief", "Advisor brief", "SBAR summary of the case for the academic advisor",
                    ["crewai", "summarisation"])]
    uses_models = ["CrewAI crew, sequential process: analyst -> writer", "LLM via LiteLLM (CREWAI_LLM; default local Ollama)"]

    def _findings(self, pid: str) -> dict:
        def d(topic):
            return (self.latest(pid, topic) or {}).get("data") or {}
        return {"student": (d("student_context").get("student") or {}), "engagement": d("engagement"),
                "update": d("engagement_update"),
                "risk": {k: d("risk_hypothesis").get(k) for k in ("summary", "risk_level", "ews", "flags")},
                "assessment": {k: d("standing_assessment").get(k) for k in ("headline", "statements", "findings",
                                                                            "criteria_met", "status")},
                "intervention": {k: d("intervention").get(k) for k in ("headline", "actions", "urgency")}}

    def _availability(self) -> str | None:
        """None when a crew can run, otherwise the reason it cannot."""
        if os.environ.get("CREWAI_ENABLED", "true").lower() in ("0", "false", "no"):
            return "disabled (CREWAI_ENABLED=false)"
        if not CREWAI:
            return "CrewAI not installed (pip install -r requirements-frameworks.txt)"
        model = model_name()
        if model.startswith("ollama/"):
            return None if self.models.llm.available() else "Ollama not reachable"
        key = next((v for k, v in KEYS.items() if model.startswith(k)), None)
        return None if not key or os.environ.get(key) else f"{key} not set"

    @staticmethod
    def _deterministic(f: dict) -> str:
        e, u, r, a, rec, st = f["engagement"], f["update"], f["risk"], f["assessment"], f["intervention"], f["student"]
        return (f"Situation: early alert - attendance {e.get('attendance_pct')}%, average mark {e.get('avg_mark')}, "
                f"{e.get('missing_assessments')} missing assessments"
                + (f"; at the next checkpoint attendance {u.get('attendance_pct')}%, mark {u.get('avg_mark')}" if u else "") + ".\n"
                f"Background: year {st.get('year', '?')} {st.get('programme') or 'student'}; context: "
                f"{', '.join(st.get('risk_factors') or []) or 'none recorded'}.\n"
                f"Assessment: {a.get('headline')} (risk {r.get('risk_level')}); "
                f"criteria met: {', '.join(a.get('criteria_met') or []) or 'none'}.\n"
                f"Recommendation: {'; '.join(rec.get('actions') or [])} ({rec.get('urgency')}).\nFor advisor review.")

    @staticmethod
    def _unverified_numbers(text: str, source: dict) -> list[str]:
        src = json.dumps(source)
        return sorted({n for n in re.findall(r"\d+(?:\.\d+)?", text) if n not in src})

    def activate(self, pid: str, epoch: int) -> dict:
        f = self._findings(pid)
        reason = self._availability()
        model = model_name()
        if reason is None:
            try:
                crew = build_crew(model)
                result = _POOL.submit(crew.kickoff, inputs={"findings": json.dumps(f, ensure_ascii=False)}) \
                    .result(timeout=min(settings.a2a_task_timeout - 10, 110))
                text = (getattr(result, "raw", None) or str(result)).strip()
                data = {"brief": text, "framework": "crewai", "model": model, "process": "sequential",
                        "crew": ROLES,
                        "unverified_numbers": self._unverified_numbers(text, f), "llm_generated": True}
            except FutureTimeout:
                reason = "crew timed out"
            except Exception as exc:  # the model or CrewAI failed: fall back, never break the problem
                reason = f"crew failed: {type(exc).__name__}: {str(exc)[:120]}"
        if reason is not None:
            data = {"brief": self._deterministic(f), "framework": "deterministic fallback", "fallback_reason": reason,
                    "crew": ROLES, "llm_generated": False}
        data["disclaimer"] = "Support for the academic advisor; not an automated decision about the student."
        self.revise(pid, "analysis", "advisor_brief", data, 0.7 if data["llm_generated"] else 0.6)
        return {"note": f"SBAR brief via {data['framework']}" + (f" ({reason})" if reason else f" ({model})")}
