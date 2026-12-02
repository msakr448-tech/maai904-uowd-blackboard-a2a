"""Department router - part of the intent_router_agent.

Training-free by design (this is an agentic-AI project, not an MLOps one): routing is decided by
  1. special-intent regexes (account recovery, identity, document, appointment, ... handled by workflow agents),
  2. a vote from the knowledge base - every department whose approved articles match the question lends its
     retrieval score to that department, and
  3. an optional local-LLM tie-break when the vote is close.
No model file, no pipeline, no champion to promote.
"""
from __future__ import annotations

import logging
import re

from .text import normalize, tokens

log = logging.getLogger("router")

# Special intents handled by workflow agents (regex -> intent). Checked before department routing.
SPECIAL_INTENTS = [
    ("account_recovery", r"\b(forgot|forget|reset|change|recover|locked|lock(ed)? out|can'?t (log ?in|login|sign ?in)).{0,40}(password|account|email|login|sols|moodle|wi-?fi)|\bpassword reset\b|\b(account|password).{0,20}(locked|expired|not working)"),
    ("identity_verification", r"\b(verify|verification|authenticate|confirm).{0,25}(identity|my id|face|student id|myself)|\bface (id|scan|match)"),
    ("document_verification", r"\b(verify|check|validate|authentic|fake|genuine|legit).{0,40}(degree|certificate|transcript|diploma|document|testamur)"),
    ("appointment", r"\b(book|schedule|make|arrange).{0,25}(appointment|meeting|session|slot)"),
    ("ticket_status", r"\b(status|update|progress).{0,20}(ticket|request|case|complaint)|\bmy (ticket|request|case)\b"),
    ("timetable", r"\b(timetable|time ?table|class schedule|exam (date|timetable|schedule)|when is my (class|exam)|clash)\b"),
    ("fee_plan", r"\b(instal?ment|payment plan|how much (are|is).{0,20}(fee|tuition)|calculate.{0,15}fee|fee breakdown|pay my fees)\b"),
    ("human", r"\b(talk|speak|chat).{0,15}(human|person|someone|staff|agent|advisor)|\breal person\b|\bhuman agent\b"),
    ("greeting", r"^\s*(hi|hello|hey|salam|assalamu ?alaikum|good (morning|afternoon|evening))[\s!.,]*$"),
    ("thanks", r"^\s*(thanks|thank you|thx|cheers|shukran)[\s!.,]*$"),
]


class DepartmentRouter:
    def __init__(self) -> None:
        self.meta = {"version": "retrieval-router (training-free)"}
        self.keywords: dict[str, set[str]] = {}
        self.load()

    def load(self) -> None:
        try:
            import yaml
            from ..config import settings
            deps = yaml.safe_load((settings.curated_dir / "departments.yaml").read_text())["departments"]
            self.keywords = {d["id"]: set(tokens(d["name"] + " " + d["summary"])) for d in deps}
        except Exception:
            self.keywords = {}

    @staticmethod
    def special_intent(text: str) -> str | None:
        t = normalize(text)
        for name, pat in SPECIAL_INTENTS:
            if re.search(pat, t):
                return name
        return None

    def predict(self, text: str, k: int = 3) -> list[tuple[str, float]]:
        scores: dict[str, float] = {d: 0.0 for d in self.keywords}
        # (1) keyword overlap with each department's name + summary (strong, precise signal)
        q = set(tokens(text))
        for d, kw in self.keywords.items():
            scores[d] += 1.0 * len(q & kw) / (len(q) + 1e-9)
        # (2) retrieval vote: the *best* approved article per department that answers this question
        try:
            from .hub import HUB
            best: dict[str, float] = {}
            for art, s in HUB.kb.search(text, audience="staff", k=10):
                best[art["department"]] = max(best.get(art["department"], 0.0), s)
            for d, s in best.items():
                scores[d] += s
        except Exception:
            pass
        total = sum(scores.values()) or 1.0
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        return [(d, round(s / total, 3)) for d, s in ranked[:k]]
