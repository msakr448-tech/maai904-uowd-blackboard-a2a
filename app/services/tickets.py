"""Department ticket queues (simulated ServiceNow) - the human-in-the-loop channel."""
from __future__ import annotations

import re
import time

from .. import db
from ..a2a.protocol import new_id
from ..blackboard.events import BUS
from .departments import department


# Case categories shown to staff. Assigned automatically, editable by staff.
CATEGORIES = {
    "urgent": "Urgent / wellbeing",
    "complaint": "Complaint",
    "appeal": "Appeal / dispute",
    "request": "Service request",
    "enquiry": "General enquiry",
}
_RULES = [
    ("complaint", r"\b(complain\w*|unfair|unhappy|dissatisf\w*|disappoint\w*|rude|poor service|not acceptable|unacceptable|"
                  r"frustrat\w*|harass\w*|discriminat\w*|bully\w*|ignored|no one (has )?respond\w*|nobody respond\w*)\b"),
    ("appeal", r"\b(appeal\w*|dispute\w*|re-?mark\w*|review (of )?my (grade|mark|result)|contest\w*|special consideration)\b"),
    ("request", r"\b(change|update|correct|fix|issue|reset|unlock|refund|transcript|certificate|letter|enrol\w*|withdraw\w*|"
                r"extension|approve|apply|application|process|replace\w*|book\w*|cancel\w*|need|request\w*)\b"),
]


def classify(text: str, decision: str = "", priority: str = "P3") -> str:
    """Rule-based category of a case (staff can correct it)."""
    if priority == "P1" or "urgent" in (decision or ""):
        return "urgent"
    t = (text or "").lower()
    for cat, rx in _RULES:
        if re.search(rx, t):
            return cat
    return "enquiry"


def _decorate(r: dict) -> dict:
    r["category"] = r.get("category") or "enquiry"
    r["category_name"] = CATEGORIES.get(r["category"], r["category"])
    r["department_name"] = (department(r["department"]) or {}).get("name", r["department"])
    return r


def create(department_id: str, subject: str, description: str, *, fields: dict | None = None,
           requester: dict | None = None, audience: str = "student", problem_id: str | None = None,
           decision: str = "auto_ticket", priority: str = "P3", category: str | None = None) -> dict:
    if category not in CATEGORIES:
        category = classify(f"{subject} {description}", decision, priority)
    dep = department(department_id) or {"queue": "GEN", "sla_hours": 72, "name": department_id}
    tid = f"{dep.get('queue', 'GEN')}-{time.strftime('%y%m%d')}-{new_id()[:4].upper()}"
    sla_h = dep.get("sla_hours", 72)
    if priority == "P1":
        sla_h = min(sla_h, 2)
    req = requester or {}
    db.execute("INSERT INTO tickets(id,department,queue,status,priority,subject,description,fields,requester_user_id,"
               "requester_name,requester_email,audience,problem_id,decision,sla_due,created_at,updated_at,category) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (tid, department_id, dep.get("queue"), "new", priority, subject[:200], description, db.dumps(fields or {}),
                req.get("id"), req.get("full_name") or req.get("name"), req.get("email"), audience, problem_id,
                decision, db.now() + sla_h * 3600, db.now(), db.now(), category))
    add_message(tid, "Assistant", "system", f"Case created ({decision}); category: {CATEGORIES[category]}. "
                + (f"Blackboard problem {problem_id}." if problem_id else "Submitted directly by the requester."), internal=True)
    t = get(tid)
    # Always hold any AI-suggested answer for an authorised human decision.
    from . import governance
    draft, evidence = governance.prepare_case_draft(t)
    risk = governance.risk_assess(description + " " + subject, audience)
    governance.create_review(t, draft=draft, evidence=evidence, risk_level=risk["risk_level"],
                             reason="; ".join(risk["reasons"]) if risk["requires_human"]
                                    else "Staff to confirm case-specific policy and requester circumstances")
    BUS.publish("ticket.created", {"ticket": t}, "tickets")
    db.metric("tickets_created", 1, department=department_id, decision=decision)
    return t


def get(tid: str) -> dict | None:
    t = db.one("SELECT * FROM tickets WHERE id=?", (tid,))
    if t:
        t["fields"] = db.loads(t["fields"], {})
        t["messages"] = db.query("SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY id", (tid,))
        _decorate(t)
    return t


def add_message(tid: str, author: str, role: str, body: str, internal: bool = False) -> None:
    db.execute("INSERT INTO ticket_messages(ticket_id,author,author_role,body,internal,created_at) VALUES (?,?,?,?,?,?)",
               (tid, author, role, body, 1 if internal else 0, db.now()))


def update(tid: str, *, status: str | None = None, reply: str | None = None, author: str = "staff",
           assigned_to: str | None = None, category: str | None = None, department_id: str | None = None) -> dict | None:
    cur = db.one("SELECT category, department FROM tickets WHERE id=?", (tid,)) or {}
    if category and category in CATEGORIES and category != cur.get("category"):
        db.execute("UPDATE tickets SET category=?, updated_at=? WHERE id=?", (category, db.now(), tid))
        add_message(tid, author, "staff", f"Category changed to {CATEGORIES[category]}", internal=True)
    if department_id and department(department_id) and department_id != cur.get("department"):
        dep = department(department_id)
        db.execute("UPDATE tickets SET department=?, queue=?, updated_at=? WHERE id=?",
                   (department_id, dep.get("queue"), db.now(), tid))
        add_message(tid, author, "staff", f"Transferred to {dep.get('name', department_id)}", internal=True)
    if status:
        db.execute("UPDATE tickets SET status=?, updated_at=? WHERE id=?", (status, db.now(), tid))
    if assigned_to:
        db.execute("UPDATE tickets SET assigned_to=?, updated_at=? WHERE id=?", (assigned_to, db.now(), tid))
    if reply:
        add_message(tid, author, "staff", reply)
        db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (db.now(), tid))
    t = get(tid)
    BUS.publish("ticket.updated", {"ticket": t, "reply": reply, "status": status}, "tickets")
    return t


def for_user(user_id: int) -> list[dict]:
    rows = db.query("SELECT * FROM tickets WHERE requester_user_id=? ORDER BY created_at DESC", (user_id,))
    for r in rows:
        r["fields"] = db.loads(r["fields"], {})
        _decorate(r)
    return rows


def queue(department_id: str | None = None, status: str | None = None, category: str | None = None) -> list[dict]:
    sql, p = "SELECT * FROM tickets WHERE 1=1", []
    if category:
        sql += " AND COALESCE(category,'enquiry')=?"
        p.append(category)
    if department_id:
        sql += " AND department=?"
        p.append(department_id)
    if status:
        sql += " AND status=?"
        p.append(status)
    rows = db.query(sql + " ORDER BY CASE priority WHEN 'P1' THEN 0 WHEN 'P2' THEN 1 ELSE 2 END, created_at DESC", p)
    for r in rows:
        r["fields"] = db.loads(r["fields"], {})
        _decorate(r)
        r["overdue"] = r["status"] not in ("resolved", "closed") and (r["sla_due"] or 0) < db.now()
    return rows
