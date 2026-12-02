"""Human-reviewed decisions and knowledge promotion for the synthetic UOWD demo.

AI drafts are internal-only until a department operator APPROVES them.
KB proposals require another authorised person (four-eyes approval) before indexing.
All operations are local; no email, real SSO or university ticket API is called.
"""
from __future__ import annotations

import re
import uuid
from .. import db
from ..blackboard.events import BUS
from ..models.text import redact

ALLOWED_AUDIENCES = {"student", "staff", "visitor"}
PERSONAL = re.compile(r"(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\b\d{7,}\b|\+?\d{2}[ -]?\d{6,}\b)")


def _event(entity: str, eid: str, action: str, actor: int | None, details: dict | None = None):
    db.execute("INSERT INTO governance_events(entity,entity_id,action,actor_id,details,created_at) VALUES (?,?,?,?,?,?)",
               (entity, eid, action, actor, db.dumps(details or {}), db.now()))


def risk_assess(question: str, audience: str) -> dict:
    """Deterministic, explainable risk assessment; no sensitive user data copied to logs.

    Risk level is NOT a decision on a student's case. Policies mandate human review.
    """
    q = question.lower()
    reasons = []
    flags = []
    urgent = any(re.search(p, q) for p in (
        r"\b(exam|examination|assessment)\b.{0,70}\b(now|today|starting|blocked|cannot|can't|unable)\b",
        r"\b(now|today|starting)\b.{0,70}\b(exam|examination)\b",
        r"\b(unsafe|assault|harass|emergency|suicid|self.harm|want to die)\b"))
    sensitive = any(re.search(p, q) for p in (
        r"\b(approve|reverse|change|increase|delete|waive)\b.{0,60}\b(grade|mark|result|refund|appeal|fee|record)\b",
        r"\bmy\s+(grade|result|disciplinary|appeal decision|case status|balance)\b",
        r"\b(another student|someone else)('s)?\b"))
    if urgent:
        reasons.append("Potentially urgent support or wellbeing incident; staff assessment required")
        flags.append("urgent")
    if sensitive:
        reasons.append("A personal, restricted or consequential decision requires an authorised human")
        flags.append("personal_decision")
    if not reasons:
        reasons.append("No mandatory human decision detected by deterministic risk rules")
    level = "high" if urgent else ("medium" if sensitive else "low")
    return {"risk_level": level, "requires_human": bool(urgent or sensitive), "flags": flags,
            "reasons": reasons, "method": "reviewed_deterministic_rules_v1", "audience": audience}


def prepare_case_draft(ticket: dict) -> tuple[str, list]:
    """Extract only cited, approved policy evidence for a private staff-review draft.

    This is an extractive tool result, not an authorised institutional decision.
    """
    from ..models.hub import HUB
    from . import routing_v2
    aud = ticket.get("audience") or "student"
    query = (ticket.get("subject", "") + " " + ticket.get("description", ""))[:1800]
    hits = HUB.kb.search(query, department=ticket["department"], audience=aud, k=3)
    for article, score in hits:
        if (article.get("verified") and not article.get("restricted") and score >= 0.55 and
            article.get("answer") and aud in article.get("audience", [])):
            source = {"id": article["id"], "source": article.get("source"), "score": round(score, 3)}
            draft = ("DRAFT — staff must confirm the policy applies to this request.\n\n"
                     + article["answer"][:1500] + "\n\nEvidence: " + str(source["source"]))
            return draft, [source]
    return ("This case requires a staff member to verify the current policy and the student's "
            "circumstances. No personal decision is proposed by the AI."), []


def create_review(ticket: dict, *, draft: str = "", evidence: list | None = None,
                  risk_level: str = "medium", reason: str = "Human validation required") -> dict:
    """Ticket-first: create internal draft; NEVER send a draft to the requester."""
    existing = db.one("SELECT * FROM human_reviews WHERE ticket_id=? ORDER BY created_at DESC LIMIT 1", (ticket["id"],))
    if existing:
        return _read_review(existing)
    rid = "REVIEW-" + uuid.uuid4().hex[:10].upper()
    text = draft.strip() or "Proposed response: this request needs department verification before any decision can be communicated."
    db.execute("INSERT INTO human_reviews(id,ticket_id,department,problem_id,draft,evidence,risk_level,reason,status,created_at,updated_at) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (rid, ticket["id"], ticket["department"], ticket.get("problem_id"), text[:3500],
                db.dumps(evidence or []), risk_level, reason, "pending", db.now(), db.now()))
    _event("review", rid, "drafted", None, {"ticket_id": ticket["id"], "risk": risk_level})
    BUS.publish("review.pending", {"review_id": rid, "department": ticket["department"],
                                   "ticket_id": ticket["id"]}, "human_review_service")
    return get_review(rid)


def _read_review(row: dict) -> dict:
    return {**row, "evidence": db.loads(row.get("evidence"), [])}


def get_review(rid: str) -> dict | None:
    row = db.one("SELECT * FROM human_reviews WHERE id=?", (rid,))
    return _read_review(row) if row else None


def list_reviews(user: dict, status: str = "pending") -> list[dict]:
    if user["role"] not in ("admin", "staff"):
        raise PermissionError("Staff required")
    if user["role"] == "staff":
        if not user.get("department"):
            raise PermissionError("No department assigned")
        rows = db.query("SELECT * FROM human_reviews WHERE department=? AND status=? ORDER BY created_at DESC",
                        (user["department"], status))
    else:
        rows = db.query("SELECT * FROM human_reviews WHERE status=? ORDER BY created_at DESC", (status,))
    return [_read_review(r) for r in rows]


def decide_review(rid: str, user: dict, action: str, *, text: str = "", reason: str = "") -> dict:
    from . import tickets
    r = get_review(rid)
    if not r:
        raise KeyError(rid)
    if user["role"] not in ("staff", "admin") or (user["role"] == "staff" and
                                      user.get("department") != r["department"]):
        raise PermissionError("Only responsible department staff may review")
    if action not in {"approve", "reject", "request_info"}:
        raise ValueError("Invalid decision")
    if r["status"] != "pending":
        raise ValueError("Review is already decided")
    approved = (text.strip() or r["draft"]).strip() if action == "approve" else ""
    if action == "approve" and len(approved) < 20:
        raise ValueError("Approved response is too short")
    new_status = {"approve": "approved", "reject": "rejected", "request_info": "more_info"}[action]
    # Transaction prevents double approval and double customer notification.
    with db.transaction() as c:
        changed = c.execute("UPDATE human_reviews SET status=?,reviewer_id=?,reviewed_text=?,decision_reason=?,updated_at=? "
                            "WHERE id=? AND status='pending'",
                            (new_status, user["id"], approved, reason[:500], db.now(), rid)).rowcount
        if not changed:
            raise ValueError("Already decided")
        if action == "approve":
            c.execute("INSERT INTO ticket_messages(ticket_id,author,author_role,body,internal,created_at) "
                      "VALUES (?,?,?,?,?,?)", (r["ticket_id"], user["full_name"], "staff", approved, 0, db.now()))
            c.execute("UPDATE tickets SET status='in_progress',updated_at=? WHERE id=?", (db.now(), r["ticket_id"]))
        if action == "request_info":
            c.execute("UPDATE tickets SET status='waiting_for_requester',updated_at=? WHERE id=?",
                      (db.now(), r["ticket_id"]))
            c.execute("INSERT INTO ticket_messages(ticket_id,author,author_role,body,internal,created_at) VALUES (?,?,?,?,?,?)",
                      (r["ticket_id"], user["full_name"], "staff", reason.strip()[:500] or "Please provide additional details about your request.", 0, db.now()))
    _event("review", rid, action, user["id"], {"ticket_id": r["ticket_id"], "reason": reason[:100]})
    BUS.publish("review." + new_status, {"review_id": rid, "ticket_id": r["ticket_id"],
                                           "department": r["department"]}, "human_review_service")
    return get_review(rid)


def propose_kb(user: dict, department: str, question: str, answer: str, audience: list[str],
               ticket_id: str | None = None) -> dict:
    from .departments import department as dep_info
    if user["role"] not in ("staff", "admin") or (user["role"] == "staff" and user.get("department") != department):
        raise PermissionError("Wrong department")
    if not dep_info(department):
        raise ValueError("Unknown department")
    aud = sorted(set(audience) & ALLOWED_AUDIENCES)
    if not aud or not question.strip() or len(answer.strip()) < 25:
        raise ValueError("Question, detailed answer and valid audiences required")
    if PERSONAL.search(question + " " + answer):
        raise ValueError("Remove names, identifiers, email addresses and other personal data before proposing a public FAQ")
    if ticket_id:
        t = db.one("SELECT department FROM tickets WHERE id=?", (ticket_id,))
        if not t or t["department"] != department:
            raise PermissionError("Ticket is not in your department")
    kid = "PROP-" + uuid.uuid4().hex[:10].upper()
    db.execute("INSERT INTO kb_proposals(id,department,question,answer,audience,source_ticket_id,author_id,status,created_at,updated_at) "
               "VALUES (?,?,?,?,?,?,?,?,?,?)", (kid, department, question[:400], answer[:3500],
               db.dumps(aud), ticket_id, user["id"], "pending", db.now(), db.now()))
    _event("knowledge", kid, "proposed", user["id"], {"department": department})
    BUS.publish("kb.proposal.pending", {"proposal_id": kid, "department": department}, "knowledge_curator")
    return get_proposal(kid)


def get_proposal(kid: str) -> dict | None:
    p = db.one("SELECT * FROM kb_proposals WHERE id=?", (kid,))
    return {**p, "audience": db.loads(p["audience"], [])} if p else None


def list_proposals(user: dict, status: str = "pending") -> list[dict]:
    if user["role"] not in ("admin", "staff"):
        raise PermissionError("Staff only")
    if user["role"] == "staff" and not user.get("department"):
        raise PermissionError("Department required")
    sql = "SELECT * FROM kb_proposals WHERE status=?" + (" AND department=?" if user["role"] == "staff" else "")
    args = (status, user["department"]) if user["role"] == "staff" else (status,)
    return [{**p, "audience": db.loads(p["audience"], [])} for p in db.query(sql + " ORDER BY created_at DESC", args)]


def decide_proposal(kid: str, user: dict, action: str, *, reason: str = "") -> dict:
    import uuid as _uuid
    from ..models.hub import HUB
    p = get_proposal(kid)
    if not p:
        raise KeyError(kid)
    if user["role"] not in ("staff", "admin") or (user["role"] == "staff" and
                                       user.get("department") != p["department"]):
        raise PermissionError("Wrong department")
    if p["author_id"] == user["id"]:
        raise PermissionError("Four-eyes approval: author cannot review their own proposal")
    if action not in {"approve", "reject"}:
        raise ValueError("Invalid decision")
    if p["status"] != "pending":
        raise ValueError("Proposal already reviewed")
    if action == "approve" and PERSONAL.search(p["question"] + " " + p["answer"]):
        raise ValueError("Proposed content contains possible personal data")
    published = "KBX-" + _uuid.uuid4().hex[:8].upper() if action == "approve" else None
    with db.transaction() as c:
        changed = c.execute("UPDATE kb_proposals SET status=?,reviewer_id=?,decision_reason=?,published_kb_id=?,updated_at=? "
                            "WHERE id=? AND status='pending'",
                            ("approved" if published else "rejected", user["id"], reason[:500], published,
                             db.now(), kid)).rowcount
        if not changed:
            raise ValueError("Already reviewed")
        if published:
            c.execute("INSERT INTO kb_overrides(id,department,question,answer,audience,links,approved_by,created_at) "
                      "VALUES (?,?,?,?,?,?,?,?)", (published, p["department"], p["question"], p["answer"],
                      db.dumps(p["audience"]), "[]", user["full_name"], db.now()))
    _event("knowledge", kid, action, user["id"], {"kb_id": published})
    if published:
        HUB.kb.reload()
        BUS.publish("kb.updated", {"id": published, "department": p["department"]}, "knowledge_curator")
    return get_proposal(kid)


def audit(entity: str, entity_id: str) -> list[dict]:
    return db.query("SELECT * FROM governance_events WHERE entity=? AND entity_id=? ORDER BY id", (entity, entity_id))
