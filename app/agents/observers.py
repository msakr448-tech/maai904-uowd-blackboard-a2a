"""Event-driven agents (Pub/Sub subscribers). They are not scheduled by the controller; they react to events.

  knowledge_gap_agent   gap.detected      -> redacted gap log for weekly department review
  notification_agent    ticket.*          -> emails the requester; staff replies become portal notifications
  telemetry_agent       *                 -> per-topic event counters for the console (observability)

They demonstrate the Pub/Sub leg in its purest form: publishers (escalation agent, ticket service, blackboard)
do not know these subscribers exist.
"""
from __future__ import annotations

from collections import Counter

from .. import db
from ..blackboard.events import BUS
from ..models.text import redact
from ..services import mail
from .base import KnowledgeSource, skill


class KnowledgeGapAgent(KnowledgeSource):
    name = "knowledge_gap_agent"
    description = "Records unanswered questions (redacted) for the owning department's weekly review."
    role = "observer"
    skills = [skill("gaps", "List gaps", "Open knowledge gaps by department", ["gaps", "mlops"])]

    def __init__(self) -> None:
        super().__init__()
        BUS.subscribe("gap.detected", self.on_gap, self.name)

    def on_gap(self, topic: str, p: dict) -> None:
        q, _ = redact(p.get("question") or "")
        db.execute("INSERT INTO knowledge_gaps(question_redacted,audience,department,reason,problem_id,created_at)"
                   " VALUES (?,?,?,?,?,?)", (q[:500], p.get("audience"), p.get("department"), p.get("reason"),
                                            p.get("problem_id"), db.now()))
        db.metric("knowledge_gap", 1, department=p.get("department"))
        BUS.publish("gap.logged", {"department": p.get("department")}, self.name)

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "gaps":
            return {"gaps": db.query("SELECT * FROM knowledge_gaps WHERE status=? ORDER BY created_at DESC",
                                     (data.get("status", "open"),))}
        return super().serve(action, data, context_id)

    def activate(self, pid, epoch):
        return {"note": "event-driven observer"}


class NotificationAgent(KnowledgeSource):
    name = "notification_agent"
    description = "Notifies students and visitors by email when a department creates or answers their ticket."
    role = "observer"
    skills = [skill("notify", "Notify", "Email notifications for ticket events", ["email"])]

    def __init__(self) -> None:
        super().__init__()
        BUS.subscribe("ticket.*", self.on_ticket, self.name)

    def on_ticket(self, topic: str, p: dict) -> None:
        t = p.get("ticket") or {}
        to = t.get("requester_email")
        if not to:
            return
        if topic == "ticket.created":
            mail.send(to, f"[{t['id']}] We've received your request",
                      f"Hello {t.get('requester_name') or ''},\n\nYour request '{t['subject']}' was sent to "
                      f"{t.get('department_name')} (ticket {t['id']}). You'll be notified when they reply.\n\nUOWD AI Assistant")
        elif topic == "ticket.updated" and p.get("reply"):
            mail.send(to, f"[{t['id']}] Reply from {t.get('department_name')}",
                      f"Hello {t.get('requester_name') or ''},\n\n{p['reply']}\n\nStatus: {t['status']}\n\n{t.get('department_name')}")


class TelemetryAgent(KnowledgeSource):
    name = "telemetry_agent"
    description = "Observer: counts every Pub/Sub event by topic for the console's observability panel."
    role = "observer"
    skills = [skill("counters", "Event counters", "Counts of Pub/Sub events by topic", ["observability"])]

    def __init__(self) -> None:
        super().__init__()
        self.counts: Counter = Counter()
        BUS.subscribe("*", self.on_any, self.name)

    def on_any(self, topic: str, p: dict) -> None:
        self.counts[topic] += 1

    def activate(self, pid, epoch):
        return {"note": "event-driven observer"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "counters":
            return {"counts": dict(self.counts)}
        return super().serve(action, data, context_id)
