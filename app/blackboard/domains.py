"""Problem domains: what "sufficient knowledge" means for each kind of problem (used by the Controller).

The Blackboard and the Controller are domain-agnostic. A DomainSpec only declares the completion criteria the
Controller checks after every cycle, which agent to call when the society stalls, and how the final status is
derived. Two domains are registered:
  inquiry  UOWD SmartAssist - university support enquiries (the application of this project)
  cardio   the reference scenario of the brief (patient cardiovascular risk assessment, sections 1, 4 and 7)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Criterion:
    label: str
    knowledge_type: str | None = None
    topic: str | None = None
    check: Callable[[dict], tuple[bool, str]] | None = None


@dataclass
class DomainSpec:
    kind: str
    title: str
    description: str
    criteria: list[Criterion]
    final_topic: str
    stall_agent: str | None = None
    final_status: Callable[[dict | None, dict], str] = lambda final, state: "solved"
    allow_open_conflicts_when: Callable[[dict | None], bool] = lambda final: False
    extra: dict = field(default_factory=dict)

    def evaluate(self, state: dict) -> tuple[bool, list[dict]]:
        """state: {"live": {topic: [entries]}, "open_requests": [...], "open_conflicts": [...], "final": entry|None}"""
        items = []
        for c in self.criteria:
            if c.check:
                ok, detail = c.check(state)
            else:
                rows = [e for e in state["live"].get(c.topic, []) if not c.knowledge_type or e["knowledge_type"] == c.knowledge_type]
                ok = bool(rows)
                detail = f"{len(rows)} live {c.knowledge_type or ''} entr{'y' if len(rows) == 1 else 'ies'} on '{c.topic}'" \
                    if rows else f"missing {c.knowledge_type or ''} '{c.topic}'"
            items.append({"criterion": c.label, "met": bool(ok), "detail": detail})
        reqs = state["open_requests"]
        items.append({"criterion": "No unanswered requests for more information", "met": not reqs,
                      "detail": f"{len(reqs)} open: " + ", ".join(r['data'].get('need', '?') for r in reqs) if reqs else "none open"})
        conf = state["open_conflicts"]
        tolerated = bool(conf) and self.allow_open_conflicts_when(state.get("final"))
        items.append({"criterion": "Competing contributions resolved (or escalated to a human)",
                      "met": not conf or tolerated,
                      "detail": (f"{len(conf)} open conflict(s)" + (" - escalated in final decision" if tolerated else ""))
                      if conf else "no open conflicts"})
        return all(i["met"] for i in items), items


def _final(state: dict) -> tuple[bool, str]:
    f = state.get("final")
    return (bool(f), f"final decision '{(f or {}).get('data', {}).get('decision', {}).get('kind', '?')}' by {f['source_agent']}"
            if f else "no final solution yet")


def _screened(state: dict) -> tuple[bool, str]:
    rows = state["live"].get("safety", [])
    return (bool(rows), "request screened by safety_agent" if rows else "safety screening missing")


INQUIRY = DomainSpec(
    kind="inquiry", title="UOWD support enquiry",
    description="A student, staff or visitor question answered from approved university knowledge, or routed to staff.",
    criteria=[Criterion("Request context established", "observation", "context"),
              Criterion("Safety and risk screening completed", check=_screened),
              Criterion("A final, verified solution or a human hand-off decision exists", check=_final)],
    final_topic="final", stall_agent="escalation_agent",
    final_status=lambda final, state: (final or {}).get("data", {}).get("status", "solved") if final else "unresolved",
    allow_open_conflicts_when=lambda final: bool(final) and final["data"].get("status") in ("needs_human", "escalated"),
)


def _diag_confirmed(state: dict) -> tuple[bool, str]:
    rows = state["live"].get("diagnostic_assessment", [])
    if not rows:
        return False, "no diagnostic assessment yet"
    d = rows[-1]["data"]
    return (bool(d.get("sufficient")), "assessment based on sufficient, confirmed observations"
            if d.get("sufficient") else "Diagnosis agent reports insufficient information")


CARDIO = DomainSpec(
    kind="cardio", title="Patient cardiovascular risk assessment",
    description="Reference scenario of the brief: wearable observations -> risk hypothesis -> clinical knowledge -> "
                "diagnostic assessment -> recommendation for clinician review.",
    criteria=[Criterion("Observations from monitoring (heart rate, blood pressure, ECG)", "observation", "vitals"),
              Criterion("Risk hypothesis proposed", "hypothesis", "risk_hypothesis"),
              Criterion("Relevant clinical knowledge contributed", "knowledge", "clinical_knowledge"),
              Criterion("Diagnostic assessment developed", "analysis", "diagnostic_assessment"),
              Criterion("Diagnostic assessment is based on sufficient information", check=_diag_confirmed),
              Criterion("Recommendation proposed for clinician review", "solution", "recommendation")],
    final_topic="recommendation", stall_agent="RecommendationAgent",
    final_status=lambda final, state: ("needs_human" if state["open_conflicts"] else
                                       (final or {}).get("data", {}).get("problem_status", "solved")) if final else "unresolved",
    allow_open_conflicts_when=lambda final: bool(final) and final["data"].get("escalate_to_clinician", False),
)

DOMAINS: dict[str, DomainSpec] = {d.kind: d for d in (INQUIRY, CARDIO)}


def spec(kind: str) -> DomainSpec:
    return DOMAINS.get(kind) or DomainSpec(kind=kind, title=kind, description="generic problem",
                                           criteria=[], final_topic="final")
