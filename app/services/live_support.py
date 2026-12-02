"""Real human-in-the-loop demonstration: operator presence, queue, WebSocket and offline case.

No university contact or production ServiceNow connection. Shared SQLite allows a single-process
classroom demo. WebSocket clients poll persisted messages at 1 s so the second browser sees replies.
"""
from __future__ import annotations

import secrets
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from .. import db
from ..blackboard.events import BUS
from ..config import settings
from . import departments as deps, tickets

serializer = URLSafeTimedSerializer(settings.secret_key, salt="uowd-demo-live")

def setup():
    db.conn()  # schema is initialized centrally in app.db under its connection lock

def online(department: str) -> bool:
    setup()
    return bool(db.one("SELECT user_id FROM live_presence WHERE department=? AND last_seen>? LIMIT 1", (department, db.now()-90)))

def heartbeat(user: dict):
    if user["role"] not in ("staff", "admin") or not user.get("department"):
        raise PermissionError("Department staff required")
    setup()
    db.execute("INSERT INTO live_presence(user_id,department,last_seen) VALUES(?,?,?) "
               "ON CONFLICT(user_id) DO UPDATE SET department=excluded.department,last_seen=excluded.last_seen",
               (user["id"], user["department"], db.now()))
    return {"department": user["department"], "online": True}

def start(dep: str, subject: str, user: dict | None, *, name: str = "", email: str = "", consent: bool = False):
    setup()
    if not deps.department(dep):
        raise ValueError("Unknown department")
    if not user and (not name.strip() or "@" not in email or not consent):
        raise ValueError("Visitors must provide name, email and consent before starting a chat or case")
    display = (user or {}).get("full_name") or name.strip()
    contact = (user or {}).get("email") or email.strip()
    if not online(dep):
        t = tickets.create(dep, subject[:120] or "Live support request", subject[:1500],
                           requester=user or {"full_name": display, "email": contact},
                           audience="staff" if user and user["role"] != "student" else ("student" if user else "visitor"),
                           decision="offline_live_handoff")
        return {"mode": "case", "ticket_id": t["id"], "department": dep, "status": t["status"],
                "token": serializer.dumps({"case": t["id"], "role": "guest_case"}) if not user else None,
                "message": "No operator is online. A demo case has been created in the department queue."}
    sid = "LIVE-" + secrets.token_hex(6).upper()
    db.execute("INSERT INTO live_sessions(id,department,status,requester_user_id,requester_name,requester_email,subject,created_at,updated_at) "
               "VALUES(?,?,?,?,?,?,?,?,?)",
               (sid, dep, "waiting", (user or {}).get("id"), display, contact, subject[:1500], db.now(), db.now()))
    BUS.publish("live.requested", {"session": sid, "department": dep}, "handoff_agent")
    return {"mode": "live", "session_id": sid, "token": serializer.dumps({"session": sid, "role": "guest"}) if not user else None,
            "department": dep, "status": "waiting", "message": "Waiting for an authorised human operator"}

def staff_allowed(user: dict | None, dep: str) -> bool:
    return bool(user and (user["role"] == "admin" or (user["role"] == "staff" and user.get("department") == dep)))

def permitted(sid: str, user: dict | None, token: str | None = None) -> dict | None:
    setup()
    row = db.one("SELECT * FROM live_sessions WHERE id=?", (sid,))
    if not row:
        return None
    if staff_allowed(user, row["department"]):
        return row
    if user and row["requester_user_id"] == user["id"]:
        return row
    if not user and token:
        try:
            signed = serializer.loads(token, max_age=7200)
        except (BadSignature, SignatureExpired):
            return None
        if signed.get("session") == sid and row["requester_user_id"] is None:
            return row
    return None

def queue(user: dict):
    setup()
    if user["role"] not in ("staff", "admin"):
        raise PermissionError("Staff only")
    if user["role"] == "admin":
        return db.query("SELECT * FROM live_sessions WHERE status IN ('waiting','active') ORDER BY created_at DESC LIMIT 100")
    return db.query("SELECT * FROM live_sessions WHERE department=? AND status IN ('waiting','active') ORDER BY created_at DESC LIMIT 100", (user.get("department"),))

def accept(sid: str, user: dict) -> dict:
    setup()
    row = db.one("SELECT * FROM live_sessions WHERE id=?", (sid,))
    if not row or not staff_allowed(user, row["department"]):
        raise PermissionError("Not authorised for this department")
    if row["status"] == "waiting":
        db.execute("UPDATE live_sessions SET status='active',assigned_user_id=?,updated_at=? WHERE id=? AND status='waiting'",
                   (user["id"], db.now(), sid))
        post(sid, user, "Human operator joined the chat.", system=True)
    return db.one("SELECT * FROM live_sessions WHERE id=?", (sid,))

def post(sid: str, user: dict | None, message: str, *, token: str | None = None, system: bool = False):
    row = permitted(sid, user, token)
    if not row:
        raise PermissionError("Session access denied")
    if row["status"] not in ("active", "waiting"):
        raise ValueError("Live chat is closed")
    text = message.strip()[:2000]
    if not text:
        raise ValueError("Empty message")
    is_staff = staff_allowed(user, row["department"])
    if is_staff and row["assigned_user_id"] not in (None, user["id"]):
        raise PermissionError("Only the assigned operator can reply")
    role = "system" if system else ("staff" if is_staff else "requester")
    author = "System" if system else ((user or {}).get("full_name") or row["requester_name"])
    db.execute("INSERT INTO live_messages(session_id,author_id,author_name,role,body,created_at) VALUES(?,?,?,?,?,?)",
               (sid, (user or {}).get("id"), author, role, text, db.now()))
    db.execute("UPDATE live_sessions SET updated_at=? WHERE id=?", (db.now(), sid))
    BUS.publish("live.message", {"session_id": sid, "department": row["department"]}, "handoff_agent")
    return {"ok": True}

def messages(sid: str, user: dict | None, token: str | None = None, since: int = 0):
    row = permitted(sid, user, token)
    if not row:
        raise PermissionError("Session access denied")
    return {"session": row, "messages": db.query("SELECT id,author_name,role,body,created_at FROM live_messages "
            "WHERE session_id=? AND id>? ORDER BY id LIMIT 150", (sid, since))}

def close(sid: str, user: dict):
    row = permitted(sid, user)
    if not row or not staff_allowed(user, row["department"]):
        raise PermissionError("Staff only")
    db.execute("UPDATE live_sessions SET status='closed',updated_at=? WHERE id=?", (db.now(), sid))
    BUS.publish("live.closed", {"session_id": sid}, "handoff_agent")
    return {"ok": True}


def guest_case_access(ticket, token):
    if not token or ticket.get("requester_user_id") is not None:
        return False
    try:
        data = serializer.loads(token, max_age=7*86400)
        return data.get("case") == ticket["id"] and data.get("role") == "guest_case"
    except (BadSignature, SignatureExpired):
        return False
