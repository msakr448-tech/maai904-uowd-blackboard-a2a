"""Explainable Risk Review Agent: activated by the Controller only when the safety screening flags a personal,
consequential or urgent request (conditional activation keeps low-risk questions cheap)."""
from __future__ import annotations

from ..services.governance import risk_assess
from .base import KnowledgeSource, skill


class RiskReviewAgent(KnowledgeSource):
    name = "risk_review_agent"
    description = "Risk-assessment role: independently evaluates urgency and human-approval obligations without deciding."
    role = "analysis"
    priority = 15
    trigger = {"requires": ["safety", "context"], "absent": ["independent_risk_review"], "epoch_scoped": False,
               "contains": {"topic": "safety", "path": "risk.requires_human", "value": True}}
    skills = [skill("risk_review", "Risk review", "Structured severity, rationale and human review requirement",
                    ["governance", "human-in-the-loop", "risk"])]
    uses_models = ["reviewed deterministic rules"]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context")
        result = risk_assess(ctx["text"], ctx["audience"])
        result["independent"] = True
        self.write(pid, "analysis", "independent_risk_review", result, 1.0)
        return {"note": f"risk={result['risk_level']} human={result['requires_human']}"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action != "review":
            return super().serve(action, data, context_id)
        result = risk_assess(data.get("question", ""), data.get("audience", "visitor"))
        if data.get("problem_id"):
            self.write(data["problem_id"], "analysis", "independent_risk_review", result, 1.0)
        return result
