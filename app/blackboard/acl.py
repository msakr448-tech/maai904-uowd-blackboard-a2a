"""Access-control policy enforced by the Blackboard server.

Every A2A call reaches the Blackboard with an AUTHENTICATED caller (see app/a2a/auth.py). The policy decides:

  domains          which problem kinds the principal may see at all  ("inquiry", "academic", "identity", "document", "graduation", "*")
  write            which knowledge types it may contribute
  arbiter          may accept/reject OTHER principals' entries and resolve conflicts
  update_any       may create new versions of OTHER principals' entries (human reviewers only)
  read_restricted  may read entries marked sensitivity="restricted" (raw personal data)
  admin            may create/list problems and change problem status

Authors may always version, retract or read their own contributions. Unknown principals get no access.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ALL_TYPES = {"observation", "hypothesis", "knowledge", "analysis", "solution", "request", "control"}


@dataclass(frozen=True)
class Policy:
    domains: frozenset = field(default_factory=frozenset)
    write: frozenset = field(default_factory=frozenset)
    arbiter: bool = False
    update_any: bool = False
    read_restricted: bool = False
    admin: bool = False
    create_problems: bool = False

    def to_dict(self) -> dict:
        return {"domains": sorted(self.domains), "write": sorted(self.write), "arbiter": self.arbiter,
                "update_any": self.update_any, "read_restricted": self.read_restricted, "admin": self.admin,
                "create_problems": self.create_problems}


def P(domains, write=(), **kw) -> Policy:
    return Policy(frozenset(domains), frozenset(write), **kw)


INQ, ACAD, ANY = ("inquiry",), ("academic",), ("*",)
IDV, DOC, GRAD = ("identity",), ("document",), ("graduation",)

POLICIES: dict[str, Policy] = {
    # ---- infrastructure principals
    "controller": P(ANY, {"control"}, arbiter=True, read_restricted=True, admin=True),
    "console": P(ANY, {"observation", "knowledge", "analysis", "request"}, read_restricted=True, admin=True,
                 create_problems=True),
    "human_reviewer": P(ANY, {"analysis", "solution", "knowledge"}, arbiter=True, update_any=True),
    "gateway_agent": P(INQ + IDV + DOC, {"observation"}, read_restricted=True, create_problems=True),
    "academic_gateway": P(ACAD, {"observation"}, create_problems=True),
    # Verification centre gateway: opens desk and employer problems, records a graduate's consent decision and asks
    # the society to reconsider (a request), which re-opens an answered problem - hence admin, but only in its domains
    "verification_gateway": P(IDV + GRAD, {"observation", "request"}, read_restricted=True, create_problems=True,
                              admin=True),
    # ---- UOWD inquiry knowledge sources
    "context_agent": P(INQ, {"observation"}, read_restricted=True),
    "safety_agent": P(INQ, {"observation", "analysis"}, read_restricted=True),
    "faq_agent": P(INQ, {"knowledge"}),
    "intent_router_agent": P(INQ, {"hypothesis"}),
    "query_rewriter_agent": P(INQ, {"observation", "hypothesis"}),
    "supervisor_agent": P(INQ, {"control", "analysis"}),
    "website_knowledge_agent": P(INQ, {"knowledge"}),
    "link_agent": P(INQ, {"knowledge"}),
    "risk_review_agent": P(INQ, {"analysis"}),
    "composer_agent": P(INQ, {"solution"}),
    "verifier_agent": P(INQ, {"analysis", "request", "hypothesis"}, arbiter=True),   # evidence_route hypothesis
    "escalation_agent": P(INQ, {"solution", "analysis"}, read_restricted=True),
    "ticket_status_agent": P(INQ, {"knowledge"}, read_restricted=True),
    # ---- Academic early warning (students at risk of not progressing)
    "EngagementMonitorAgent": P(ACAD, {"observation"}),
    "AcademicRiskAgent": P(ACAD, {"hypothesis"}),
    "AcademicPolicyAgent": P(ACAD, {"knowledge"}),
    "AcademicStandingAgent": P(ACAD, {"hypothesis", "analysis", "request"}),   # LangGraph
    "InterventionAgent": P(ACAD, {"solution"}),
    "AdvisorBriefCrew": P(ACAD, {"analysis"}),          # CrewAI crew (app/agents/frameworks/crew.py)
    "StudentRecordAgent": P(ACAD, {"knowledge"}),       # remote agent written in Node.js (agents_node/)
    # ---- ID-card and document verification (app/agents/vision.py, workflows.py)
    "ocr_agent": P(IDV + DOC, {"observation"}, read_restricted=True),
    "liveness_agent": P(IDV, {"analysis"}, read_restricted=True),
    "face_match_agent": P(IDV, {"analysis"}, read_restricted=True),
    "id_verification_agent": P(IDV, {"solution"}, read_restricted=True),
    "forensics_agent": P(DOC, {"analysis"}),
    "registry_records_agent": P(DOC, {"analysis"}),
    "vlm_agent": P(DOC, {"analysis"}),
    "document_verification_agent": P(DOC, {"solution"}),
    # ---- employer graduation verification (app/agents/graduation.py)
    "consent_agent": P(GRAD, {"analysis"}, read_restricted=True),
    "graduation_records_agent": P(GRAD, {"analysis"}, read_restricted=True),
    "graduation_reply_agent": P(GRAD, {"solution"}, read_restricted=True),
}

DEPARTMENT_POLICY = P(INQ, {"knowledge", "hypothesis", "request"})
DENY = Policy()


def policy(principal: str) -> Policy:
    if principal in POLICIES:
        return POLICIES[principal]
    if principal.endswith("_department_agent"):
        return DEPARTMENT_POLICY
    return DENY


def can_see_domain(principal: str, kind: str | None) -> bool:
    p = policy(principal)
    return "*" in p.domains or (kind in p.domains)


def can_write(principal: str, knowledge_type: str) -> bool:
    p = policy(principal)
    return "*" in p.write or knowledge_type in p.write


def describe() -> dict:
    out = {k: v.to_dict() for k, v in POLICIES.items()}
    out["*_department_agent"] = DEPARTMENT_POLICY.to_dict()
    return out
