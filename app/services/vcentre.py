"""Verification centre: one place for staff identity checks at the desk and employer graduation verification.

Desk identity check (staff)
  1. the card presented is checked by the existing ID-card agents (an `identity` problem: OCR + signed QR)
  2. optionally, the person's live face is compared with the face template they enrolled for face sign-in
  3. the staff member records the decision (confirmed / not confirmed / refer to Registry) on the Blackboard;
     a referral raises a Registry case

Employer graduation verification (public request, graduate consent)
  1. an employer submits a request and receives a reference and a one-time access code
  2. a `graduation` problem is opened; consent_agent states that consent is pending and the reply says so
  3. the graduate sees the request in the Verification centre and grants or declines consent
  4. the decision is written to the Blackboard and a request asks for consent_status again: the problem re-opens,
     a new epoch runs, and only after consent the Registry check and the minimal-disclosure reply follow
  5. a reply that cannot be confirmed raises a Registry review case; nothing is disclosed to the employer
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
import uuid

from .. import db
from ..a2a.client import A2AClient
from ..blackboard.controller import CONTROLLER
from . import biometrics, flows, tickets

GW = A2AClient(sender="verification_gateway")
REVIEWER = A2AClient(sender="human_reviewer")
CONSENT_DAYS = 14          # the graduate has this long to answer
DISCLOSURE_DAYS = 30       # a confirmed answer stays visible to the employer this long
DESK_DECISIONS = {"confirmed": "Identity confirmed", "not_confirmed": "Identity not confirmed",
                  "refer": "Referred to the Registry"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS desk_checks (
  id TEXT PRIMARY KEY, staff_id INTEGER, staff_name TEXT, username TEXT, full_name TEXT, verification_id TEXT,
  problem_id TEXT, card TEXT, face TEXT, decision TEXT, note TEXT, ticket_id TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS employer_requests (
  id TEXT PRIMARY KEY, problem_id TEXT, organisation TEXT, contact_name TEXT, contact_email TEXT, student_number TEXT,
  graduate_user_id INTEGER, graduate_name TEXT, claimed_award TEXT, claimed_year TEXT, purpose TEXT, access_hash TEXT,
  status TEXT, consent TEXT DEFAULT 'pending', consent_at REAL, consent_deadline REAL, disclose_until REAL,
  reply TEXT, ticket_id TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS vcentre_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT, ts REAL, actor TEXT, action TEXT, note TEXT
);
"""
_ready = False


def _db() -> None:
    global _ready
    if not _ready:
        db.conn().executescript(SCHEMA)
        _ready = True


def _bb(client: A2AClient, action: str, **kw) -> dict:
    kw = {k: v for k, v in kw.items() if v is not None}
    return client.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))


def audit(ref: str, actor: str, action: str, note: str = "") -> None:
    _db()
    db.execute("INSERT INTO vcentre_audit(ref,ts,actor,action,note) VALUES (?,?,?,?,?)", (ref, db.now(), actor, action, note[:300]))


def audit_log(ref: str) -> list[dict]:
    _db()
    return db.query("SELECT ts,actor,action,note FROM vcentre_audit WHERE ref=? ORDER BY id", (ref,))


# ============================================================================================ desk identity check
def desk_check(staff: dict, username: str, card_image: str) -> dict:
    _db()
    claimed = db.one("SELECT * FROM users WHERE username=?", ((username or "").strip(),))
    if not claimed:
        raise ValueError("Unknown student or staff number.")
    res = flows.identity_start(claimed, "desk", card_image)
    cid = "DSK-" + uuid.uuid4().hex[:8].upper()
    card = {**res["card"], "card_matches": res["card_matches"]}
    db.execute("INSERT INTO desk_checks(id,staff_id,staff_name,username,full_name,verification_id,problem_id,card,created_at,"
               "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (cid, staff["id"], staff["full_name"], claimed["username"], claimed["full_name"], res["verification_id"],
                res["problem_id"], db.dumps(card), db.now(), db.now()))
    audit(cid, staff["full_name"], "card_checked", f"{claimed['username']}: card {'matches' if res['card_matches'] else 'does not match'}")
    return {**get_desk(cid), "trace": res["trace"]}


def desk_face(staff: dict, cid: str, frames: dict) -> dict:
    """Compare the live person at the desk with the face template the student enrolled (with consent) for face
    sign-in. Same liveness and matching as face sign-in, but it is not a sign-in attempt (no lockout counting)."""
    _db()
    chk = db.one("SELECT * FROM desk_checks WHERE id=?", (cid,))
    if not chk:
        raise LookupError("unknown desk check")
    u = db.one("SELECT * FROM users WHERE username=?", (chk["username"],))
    tpl = db.one("SELECT * FROM biometric_templates WHERE user_id=?", (u["id"],))
    out: dict = {"match": False, "threshold": round(biometrics.threshold(), 3)}
    if not tpl:
        out["reason"] = "This person has not enrolled a face template; compare them with the card photo instead."
    else:
        biometrics._require_engine()
        fe = biometrics.engine()
        live = fe.liveness(frames or {})
        best = live.pop("best_frame", None)
        out["liveness"] = {k: live.get(k) for k in ("passed", "checks", "reason")}
        if tpl["engine"] != fe.engine:
            out["reason"] = "The template was made with other face models; ask the person to enrol again."
        elif not live.get("passed"):
            out["reason"] = live.get("reason") or "Liveness check failed."
        else:
            img, face = best
            probe = fe.embed(img, face)
            if probe is None:
                out["reason"] = "The face could not be measured."
            else:
                score = fe.similarity(probe, biometrics.decrypt_template(tpl["template_enc"]))
                out.update(score=round(score, 3), match=score >= biometrics.threshold(),
                           reason="matches the enrolled template" if score >= biometrics.threshold()
                           else "does not match the enrolled template")
    _bb(GW, "write_blackboard", problem_id=chk["problem_id"], knowledge_type="observation", topic="desk_face_check",
        data={k: out.get(k) for k in ("match", "score", "threshold", "reason")}, sensitivity="restricted")
    db.execute("UPDATE desk_checks SET face=?, updated_at=? WHERE id=?", (db.dumps(out), db.now(), cid))
    biometrics.audit(staff["id"], u["id"], "desk_face_check", out.get("reason", ""))
    audit(cid, staff["full_name"], "face_checked", out.get("reason", ""))
    return get_desk(cid)


def desk_decide(staff: dict, cid: str, decision: str, note: str = "") -> dict:
    _db()
    if decision not in DESK_DECISIONS:
        raise ValueError("decision must be confirmed, not_confirmed or refer")
    chk = db.one("SELECT * FROM desk_checks WHERE id=?", (cid,))
    if not chk:
        raise LookupError("unknown desk check")
    if chk["decision"]:
        raise ValueError("A decision was already recorded for this check.")
    if decision != "confirmed" and not note.strip():
        raise ValueError("Add a short note explaining the decision.")
    ticket = None
    if decision == "refer":
        ticket = tickets.create("registry", f"Desk identity check referred: {chk['username']}",
                                f"{staff['full_name']} referred a desk identity check for {chk['full_name']} "
                                f"({chk['username']}). Note: {note}", audience="staff", problem_id=chk["problem_id"],
                                decision="desk_referral", priority="P2", category="request",
                                requester={"id": staff["id"], "full_name": staff["full_name"]})
    _bb(REVIEWER, "write_blackboard", problem_id=chk["problem_id"], knowledge_type="analysis", topic="desk_decision",
        data={"decision": decision, "label": DESK_DECISIONS[decision], "note": note[:300], "staff": staff["full_name"],
              "registry_case": (ticket or {}).get("id")})
    db.execute("UPDATE desk_checks SET decision=?, note=?, ticket_id=?, updated_at=? WHERE id=?",
               (decision, note[:300], (ticket or {}).get("id"), db.now(), cid))
    audit(cid, staff["full_name"], "decision", DESK_DECISIONS[decision] + (f" - {note}" if note else ""))
    return get_desk(cid)


def get_desk(cid: str) -> dict:
    r = db.one("SELECT * FROM desk_checks WHERE id=?", (cid,))
    if not r:
        raise LookupError("unknown desk check")
    enrolled = db.one("SELECT 1 x FROM biometric_templates t JOIN users u ON u.id=t.user_id WHERE u.username=?",
                      (r["username"],))
    return {**r, "card": db.loads(r["card"], {}), "face": db.loads(r["face"], None), "face_enrolled": bool(enrolled),
            "audit": audit_log(cid)}


def desk_list(limit: int = 30) -> list[dict]:
    _db()
    rows = db.query("SELECT * FROM desk_checks ORDER BY created_at DESC LIMIT ?", (limit,))
    return [{**r, "card": db.loads(r["card"], {}), "face": db.loads(r["face"], None)} for r in rows]


# ============================================================================================ employer requests
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _hash(code: str) -> str:
    return hashlib.sha256(("vcentre|" + code).encode()).hexdigest()


def employer_submit(b: dict) -> dict:
    _db()
    f = {k: str(b.get(k) or "").strip() for k in ("organisation", "contact_name", "contact_email", "student_number",
                                                     "graduate_name", "award", "year", "purpose")}
    missing = [k.replace("_", " ") for k, v in f.items() if not v]
    if missing:
        raise ValueError("Please complete: " + ", ".join(missing))
    if not EMAIL.match(f["contact_email"]):
        raise ValueError("Enter a valid contact e-mail address.")
    if not re.fullmatch(r"\d{4}", f["year"]):
        raise ValueError("Enter the graduation year as four digits.")
    if not b.get("declaration"):
        raise ValueError("Please confirm that you have a legitimate reason and the candidate knows about this check.")
    rid = "GV-" + time.strftime("%y%m%d") + "-" + uuid.uuid4().hex[:4].upper()
    code = secrets.token_hex(4).upper()
    grad = db.one("SELECT id FROM users WHERE username=? AND role='student'", (f["student_number"],))
    deadline = db.now() + CONSENT_DAYS * 86400
    pid = _bb(GW, "create_problem", kind="graduation", audience="visitor", owner_user_id=(grad or {}).get("id"),
              title=f"Graduation verification {rid}", summary=f"{f['organisation']} asks to verify a UOWD degree")["problem_id"]
    db.execute("INSERT INTO employer_requests(id,problem_id,organisation,contact_name,contact_email,student_number,"
               "graduate_user_id,graduate_name,claimed_award,claimed_year,purpose,access_hash,status,consent,consent_deadline,"
               "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (rid, pid, f["organisation"], f["contact_name"], f["contact_email"], f["student_number"],
                (grad or {}).get("id"), f["graduate_name"], f["award"], f["year"], f["purpose"][:300], _hash(code),
                "awaiting_consent", "pending", deadline, db.now(), db.now()))
    _bb(GW, "write_blackboard", problem_id=pid, knowledge_type="observation", topic="verification_request",
        sensitivity="restricted",
        data={"reference": rid, "organisation": f["organisation"], "purpose": f["purpose"][:300],
              "student_number": f["student_number"], "graduate_name": f["graduate_name"], "award": f["award"],
              "year": f["year"], "consent_deadline": deadline})
    audit(rid, f"{f['contact_name']} ({f['organisation']})", "request_submitted", f["purpose"][:200])
    _solve(rid)
    return {**employer_view(rid), "access_code": code}


def _solve(rid: str) -> dict:
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    run = CONTROLLER.run(r["problem_id"])
    final = (run.get("final") or {}) if isinstance(run.get("final"), dict) else {}
    status = final.get("status") or "awaiting_consent"
    ticket = r["ticket_id"]
    if final.get("registry_review") and not ticket:
        ticket = tickets.create("registry", f"Graduation verification could not be confirmed ({rid})",
                                f"{r['organisation']} asked to verify a degree for student number {r['student_number']}. "
                                f"The graduate consented, but the stated details did not match the Registry record. "
                                "Review the request and contact the employer; nothing was disclosed automatically.",
                                audience="staff", problem_id=r["problem_id"], decision="graduation_review",
                                priority="P3", category="request",
                                requester={"full_name": r["contact_name"], "email": r["contact_email"]})["id"]
        audit(rid, "graduation_reply_agent", "registry_review", f"case {ticket}")
    until = db.now() + DISCLOSURE_DAYS * 86400 if status == "confirmed" else None
    db.execute("UPDATE employer_requests SET status=?, reply=?, ticket_id=?, disclose_until=COALESCE(disclose_until,?), "
               "updated_at=? WHERE id=?", (status, db.dumps(final), ticket, until, db.now(), rid))
    return run


def _expire_stale() -> None:
    _db()
    for r in db.query("SELECT id FROM employer_requests WHERE consent='pending' AND consent_deadline < ?", (db.now(),)):
        db.execute("UPDATE employer_requests SET consent='expired', updated_at=? WHERE id=?", (db.now(), r["id"]))
        pid = db.one("SELECT problem_id FROM employer_requests WHERE id=?", (r["id"],))["problem_id"]
        _bb(GW, "write_blackboard", problem_id=pid, knowledge_type="observation", topic="consent_deadline_passed",
            data={"at": db.now(), "request": r["id"]})
        _reconsider(r["id"], "the consent deadline passed")
        audit(r["id"], "system", "consent_expired")


def _reconsider(rid: str, reason: str, need: str = "consent_status", target: str = "consent_agent") -> None:
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    _bb(GW, "write_blackboard", problem_id=r["problem_id"], knowledge_type="request", topic=f"request:{need}",
        data={"need": need, "reason": reason, "target": target})
    _solve(rid)


def consent_decide(student: dict, rid: str, decision: str) -> dict:
    _db()
    if decision not in ("grant", "decline"):
        raise ValueError("decision must be grant or decline")
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    if not r or r["graduate_user_id"] != student["id"]:
        raise LookupError("unknown request")
    if r["consent"] != "pending":
        raise ValueError(f"This request is already {r['consent']}.")
    if r["consent_deadline"] and r["consent_deadline"] < db.now():
        _expire_stale()
        raise ValueError("The deadline for this request has passed.")
    now = db.now()
    _bb(GW, "write_blackboard", problem_id=r["problem_id"], knowledge_type="observation", topic="graduate_consent",
        data={"decision": decision, "decided_at": now, "scope": ["graduated", "award", "conferral date"],
              "valid_until": now + DISCLOSURE_DAYS * 86400 if decision == "grant" else None,
              "request": rid})
    db.execute("UPDATE employer_requests SET consent=?, consent_at=?, updated_at=? WHERE id=?",
               ("granted" if decision == "grant" else "declined", now, now, rid))
    audit(rid, student["full_name"], "consent_" + ("granted" if decision == "grant" else "declined"))
    _reconsider(rid, f"the graduate {'granted' if decision == 'grant' else 'declined'} consent")
    return graduate_view(rid)


def registry_review(staff: dict, rid: str, decision: str, note: str = "") -> dict:
    """A Registry officer reviews a request the agents could not confirm. "confirm" discloses the degree as held in the
    Registry record (the graduate already consented); "uphold" keeps the answer "not confirmed". The decision is a
    human-reviewer entry on the Blackboard, and the problem is reconsidered in a new epoch."""
    _db()
    if decision not in ("confirm", "uphold"):
        raise ValueError("decision must be confirm or uphold")
    if staff["role"] != "admin" and staff.get("department") != "registry":
        raise PermissionError("Only Registry staff or an administrator can review graduation requests.")
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    if not r:
        raise LookupError("unknown request")
    if r["consent"] != "granted" or r["status"] != "not_confirmed":
        raise ValueError("Only requests that the graduate consented to and that could not be confirmed can be reviewed.")
    if (db.loads(r["reply"], {}) or {}).get("registry_reviewed"):
        raise ValueError("This request was already reviewed.")
    if not note.strip():
        raise ValueError("Add a short note explaining the decision.")
    if decision == "confirm" and not db.one("SELECT 1 x FROM issued_documents WHERE student_number=? AND doc_type='degree' "
                                            "AND status='valid'", (r["student_number"],)):
        raise ValueError("There is no valid degree record for this student number in the Registry, so it cannot be "
                         "confirmed. Use 'Cannot confirm'.")
    _bb(REVIEWER, "write_blackboard", problem_id=r["problem_id"], knowledge_type="analysis", topic="registry_review",
        data={"decision": decision, "note": note[:300], "officer": staff["full_name"]})
    audit(rid, staff["full_name"], "registry_" + ("confirmed" if decision == "confirm" else "upheld"), note[:200])
    _reconsider(rid, f"Registry review by {staff['full_name']}: {decision}", need="final", target="graduation_reply_agent")
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    if r["ticket_id"]:
        tickets.update(r["ticket_id"], status="resolved", author=staff["full_name"],
                       reply=f"Registry review recorded ({decision}): {note[:200]}")
    return {r2["reference"]: r2 for r2 in staff_requests()}[rid]


def _reply(r: dict) -> dict:
    rep = db.loads(r["reply"], {}) or {}
    out = {"status": r["status"], "message": rep.get("message"), "disclosed": rep.get("disclosed") or {}}
    if r["status"] == "confirmed" and r["disclose_until"] and r["disclose_until"] < db.now():
        out = {"status": "closed", "message": "This answer is no longer available. Submit a new request if needed.",
               "disclosed": {}}
    return out


def employer_view(rid: str) -> dict:
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    return {"reference": rid, "organisation": r["organisation"], "submitted_at": r["created_at"],
            "consent_deadline": r["consent_deadline"], **_reply(r)}


def employer_status(rid: str, code: str) -> dict:
    _expire_stale()
    r = db.one("SELECT * FROM employer_requests WHERE id=?", ((rid or "").strip().upper(),))
    if not r or not hmac.compare_digest(r["access_hash"], _hash((code or "").strip().upper())):
        raise LookupError("No request matches this reference and access code.")
    audit(r["id"], r["contact_name"], "status_viewed")
    return employer_view(r["id"])


def graduate_view(rid: str) -> dict:
    r = db.one("SELECT * FROM employer_requests WHERE id=?", (rid,))
    return {"reference": rid, "organisation": r["organisation"], "contact_name": r["contact_name"],
            "contact_email": r["contact_email"], "purpose": r["purpose"], "claimed_award": r["claimed_award"],
            "claimed_year": r["claimed_year"], "consent": r["consent"], "consent_deadline": r["consent_deadline"],
            "shared_if_granted": ["that you graduated", "your award", "your conferral date"], "created_at": r["created_at"],
            **_reply(r), "audit": audit_log(rid)}


def graduate_requests(student: dict) -> list[dict]:
    _expire_stale()
    return [graduate_view(r["id"]) for r in db.query(
        "SELECT id FROM employer_requests WHERE graduate_user_id=? ORDER BY created_at DESC", (student["id"],))]


def staff_requests() -> list[dict]:
    _expire_stale()
    rows = db.query("SELECT * FROM employer_requests ORDER BY created_at DESC LIMIT 50")
    return [{"reference": r["id"], "problem_id": r["problem_id"], "organisation": r["organisation"],
             "student_number": r["student_number"], "claimed_award": r["claimed_award"], "claimed_year": r["claimed_year"],
             "consent": r["consent"], "status": r["status"], "ticket_id": r["ticket_id"], "created_at": r["created_at"],
             "reviewed": bool((db.loads(r["reply"], {}) or {}).get("registry_reviewed")),
             "review_needed": r["consent"] == "granted" and r["status"] == "not_confirmed"
             and not (db.loads(r["reply"], {}) or {}).get("registry_reviewed"),
             "audit": audit_log(r["id"])} for r in rows]


def card_png_for(username: str) -> bytes | None:
    u = db.one("SELECT id FROM users WHERE username=?", ((username or "").strip(),))
    return flows.id_card_png(u["id"]) if u else None
