"""Problem domains: what "sufficient knowledge" means for each kind of problem (used by the Controller).

The Blackboard and the Controller are domain-agnostic. A DomainSpec only declares the completion criteria the
Controller checks after every cycle, which agent to call when the society stalls, and how the final status is
derived. Two domains are registered:
  inquiry  UOWD SmartAssist - university support enquiries (the application of this project)
  academic academic early-warning - spotting students at risk of not progressing (the brief's iterative pattern)
  identity student / staff ID-card verification (signed QR, OCR, live face check)
  document certificate verification (registry signature, OCR, forensics)
  graduation employer graduation-verification request, answered only with the graduate's consent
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


def _standing_confirmed(state: dict) -> tuple[bool, str]:
    rows = state["live"].get("standing_assessment", [])
    if not rows:
        return False, "no standing assessment yet"
    d = rows[-1]["data"]
    return (bool(d.get("sufficient")), "assessment based on sufficient, confirmed observations"
            if d.get("sufficient") else "Standing agent reports insufficient information")


ACADEMIC = DomainSpec(
    kind="academic", title="Student academic early warning",
    description="Learning-analytics observations -> at-risk hypothesis -> academic-progress guidance -> standing "
                "assessment -> intervention for the academic advisor.",
    criteria=[Criterion("Engagement observations (attendance, marks, missing work, LMS)", "observation", "engagement"),
              Criterion("At-risk hypothesis proposed", "hypothesis", "risk_hypothesis"),
              Criterion("Relevant academic guidance contributed", "knowledge", "policy_knowledge"),
              Criterion("Academic standing assessment developed", "analysis", "standing_assessment"),
              Criterion("Assessment is based on sufficient information", check=_standing_confirmed),
              Criterion("Intervention proposed for advisor review", "solution", "intervention")],
    final_topic="intervention", stall_agent="InterventionAgent",
    final_status=lambda final, state: ("needs_human" if state["open_conflicts"] else
                                       (final or {}).get("data", {}).get("problem_status", "solved")) if final else "unresolved",
    allow_open_conflicts_when=lambda final: bool(final) and final["data"].get("escalate_to_advisor", False),
)

IDENTITY = DomainSpec(
    kind="identity", title="ID card verification",
    description="ID-card image -> OCR and signed-QR check -> (optional) live face check -> verified / not verified.",
    criteria=[Criterion("ID card read (text and signed QR) or a face-check decision", check=lambda st: (
        bool(st["live"].get("id_card_ocr") or st.get("final")),
        "card read by ocr_agent" if st["live"].get("id_card_ocr") else
        ("face-check decision exists" if st.get("final") else "card not read yet")))],
    final_topic="final",
    final_status=lambda final, state: "solved" if final or state["live"].get("id_card_ocr") else "unresolved",
)

DOCUMENT = DomainSpec(
    kind="document", title="Document verification",
    description="Certificate image -> OCR and QR -> registry signature check + forensics -> VALID / SUSPICIOUS / INVALID.",
    criteria=[Criterion("Document read (text and QR)", "observation", "document_ocr"),
              Criterion("Checked against the issuing registry", "analysis", "registry_match"),
              Criterion("Image forensics completed", "analysis", "forensics"),
              Criterion("A verdict exists", "solution", "final")],
    final_topic="final", final_status=lambda final, state: "solved" if final else "unresolved",
)



def _records_if_consented(state: dict) -> tuple[bool, str]:
    rows = state["live"].get("consent_status", [])
    if not rows:
        return False, "consent not established yet"
    if rows[-1]["data"].get("state") != "granted":
        return True, f"not needed - consent is {rows[-1]['data'].get('state')}"
    rec = state["live"].get("graduation_record", [])
    return (bool(rec), "graduation record checked against the Registry" if rec else "consent granted - Registry check missing")


GRADUATION = DomainSpec(
    kind="graduation", title="Employer graduation verification",
    description="Employer request -> graduate consent -> Registry graduation record check -> minimal-disclosure reply.",
    criteria=[Criterion("Employer request recorded", "observation", "verification_request"),
              Criterion("Graduate consent established", "analysis", "consent_status"),
              Criterion("Registry record checked (only after consent)", check=_records_if_consented),
              Criterion("A reply for the employer exists", "solution", "final")],
    final_topic="final",
    final_status=lambda final, state: "solved" if final else "unresolved",
)

DOMAINS: dict[str, DomainSpec] = {d.kind: d for d in (INQUIRY, ACADEMIC, IDENTITY, DOCUMENT, GRADUATION)}


def spec(kind: str) -> DomainSpec:
    return DOMAINS.get(kind) or DomainSpec(kind=kind, title=kind, description="generic problem",
                                           criteria=[], final_topic="final")
