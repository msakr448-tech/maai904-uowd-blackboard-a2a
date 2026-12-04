"""Workflow agents: they turn intents into secure self-service journeys and take decisions on
identity / document problems.

  id_verification_agent        decides identity verification (ID card + live face + registry)
  document_verification_agent  decides VALID / SUSPICIOUS / INVALID for degree/transcript images
  account_recovery_agent       UOW-style password reset: identity check -> code to recovery email -> new password
  appointment_agent            books a slot with a department advisor
  ticket_status_agent          reports the status of the user's tickets
"""
from __future__ import annotations

import datetime as dt
import logging
import secrets

from .. import db
from ..config import settings
from ..security import hash_otp, hash_password, mask_email, new_otp, password_policy
from ..services import departments as deps
from ..services import mail
from ..services import tickets as ticket_svc
from ..blackboard.events import BUS
from .base import KnowledgeSource, skill

log = logging.getLogger("agents.workflows")


def _card(title: str, summary: str, href: str, label: str, icon: str = "shield") -> dict:
    return {"title": title, "summary": summary, "href": href, "label": label, "icon": icon}


# ===================================================================================== identity decision
class IdentityVerificationAgent(KnowledgeSource):
    name = "id_verification_agent"
    domains = ("identity",)
    description = "Decides whether a person is who they claim to be: ID-card OCR/QR + liveness + 3-way face match."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["identity"], "any_of": ["face_match", "liveness"], "absent": ["final"], "epoch_scoped": False}
    skills = [skill("decide_identity", "Identity decision", "Combine OCR, QR, liveness and face match", ["kyc", "auth"])]
    uses_models = ["llm(fast): plain-language explanation"]

    def activate(self, pid: str, epoch: int) -> dict:
        req = self.data(pid, "id_card_image") or self.data(pid, "live_frames") or {}
        purpose = req.get("purpose", "verify")
        claimed = req.get("claimed_user") or {}
        card = self.data(pid, "id_card_ocr")
        live = self.data(pid, "liveness") or {}
        fm = self.data(pid, "face_match") or {}
        checks, reasons = {}, []
        checks["liveness"] = bool(live.get("passed"))
        if not checks["liveness"]:
            reasons.append(live.get("reason", "liveness failed"))
        if purpose != "login":
            checks["card_readable"] = bool(card and (card.get("student_number") or card.get("qr_valid")))
            num = (card or {}).get("student_number")
            checks["card_matches_claim"] = bool(num) and num == claimed.get("username")
            if card and card.get("qr") and not card.get("qr_valid"):
                checks["card_qr_signature"] = False
                reasons.append("ID card QR signature is not valid")
            if not checks["card_matches_claim"]:
                reasons.append("student number on the card does not match the account")
        if not fm.get("scores"):
            checks["face_match"] = False
            reasons.append(fm.get("error") or "no face comparison possible (enrol a registry photo first)")
        else:
            checks["face_match"] = bool(fm.get("match"))
            if not checks["face_match"]:
                reasons.append(f"face similarity below threshold ({fm['scores']})")
        verified = all(checks.values())
        score = round(sum(fm.get("scores", {}).values()) / max(1, len(fm.get("scores", {}))), 3)
        vid = req.get("verification_id")
        db.execute("UPDATE verifications SET status=?, score=?, steps=?, updated_at=? WHERE id=?",
                   ("verified" if verified else "failed", score, db.dumps({"checks": checks, "reasons": reasons}), db.now(), vid))
        res = {"status": "solved" if verified else "failed", "verified": verified, "purpose": purpose, "checks": checks,
               "reasons": reasons, "score": score, "engine": fm.get("engine") or live.get("engine"),
               "verification_id": vid, "user_id": claimed.get("id")}
        self.write(pid, "solution", "final", res, score)
        BUS.publish("verification.updated", {"verification_id": vid, "verified": verified, "purpose": purpose}, self.name)
        db.metric("identity_verification", 1, verified=verified, purpose=purpose)
        return {"note": f"verified={verified}"}


# ===================================================================================== document decision
class DocumentVerificationAgent(KnowledgeSource):
    name = "document_verification_agent"
    domains = ("document",)
    description = "Final verdict on an uploaded degree/transcript: registry record + signature + forensics + VLM."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["document"], "requires": ["forensics", "registry_match"], "absent": ["final"], "epoch_scoped": False}
    skills = [skill("verdict", "Document verdict", "VALID / SUSPICIOUS / INVALID with evidence", ["verification"])]

    def activate(self, pid: str, epoch: int) -> dict:
        f = self.data(pid, "forensics")
        r = self.data(pid, "registry_match")
        v = self.data(pid, "vlm_opinion") or {}
        tp = f.get("tamper_probability")
        evidence = []
        if r["found"] and r["signature_valid"] and not r.get("revoked"):
            evidence.append("Registry record found and signature valid")
        elif r["found"] and not r["signature_valid"]:
            evidence.append("Registry record exists but the signature/QR does not match it")
        else:
            evidence.append("No matching record in the Registry")
        if r.get("revoked"):
            evidence.append("The record has been revoked")
        if tp is not None:
            evidence.append(f"Tamper probability {tp:.0%}" + (f": {', '.join(f['signals'])}" if f["signals"] else ""))
        if v.get("opinion") and v["opinion"].get("anomalies"):
            evidence.append("VLM noted: " + "; ".join(v["opinion"]["anomalies"][:3]))
        if r.get("name_similarity") is not None and r["name_similarity"] < 0.8:
            evidence.append(f"Printed name differs from the record (similarity {r['name_similarity']})")
        if r.get("award_similarity") is not None and r["award_similarity"] < 0.8:
            evidence.append(f"Printed award differs from the record (similarity {r['award_similarity']})")
        # The Registry HMAC signature is authoritative; the forensic score is an advisory visual check.
        name_award_ok = r.get("name_similarity", 1) >= 0.8 and r.get("award_similarity", 1) >= 0.8
        name_award_bad = min(r.get("name_similarity", 1), r.get("award_similarity", 1)) < 0.6
        if (r["found"] and not r["signature_valid"]) or r.get("revoked") or (r["signature_valid"] and name_award_bad) \
                or (not r["found"] and tp is not None and tp >= 0.8):
            verdict = "INVALID"
        elif r["found"] and r["signature_valid"] and not r.get("revoked") and name_award_ok and (tp is None or tp < 0.6):
            verdict = "VALID"
        else:
            verdict = "SUSPICIOUS"   # e.g. no record found, or visual anomalies on a signed doc -> manual review
        res = {"status": "solved", "verdict": verdict, "evidence": evidence, "doc_type": f["doc_type"],
               "tamper_probability": tp, "registry": r, "signals": f["signals"],
               "next_step": {"VALID": "The document matches the Registry's records.",
                             "SUSPICIOUS": "Not conclusive - a Registry officer will review it (ticket raised).",
                             "INVALID": "Do not accept this document. Registry has been notified."}[verdict]}
        if verdict != "VALID":
            t = ticket_svc.create("registry", f"Document verification: {verdict}",
                                  "\n".join(evidence), fields={"problem_id": pid}, audience="staff", problem_id=pid,
                                  decision="auto_raise", priority="P2")
            res["ticket"] = t["id"]
        self.write(pid, "solution", "final", res, 1.0 if verdict == "VALID" else 0.3)
        db.metric("document_verification", 1, verdict=verdict)
        return {"note": verdict}


# ===================================================================================== account recovery
class AccountRecoveryAgent(KnowledgeSource):
    """Mirrors the UOW flow: identify account -> prove identity -> code sent to recovery email ->
    enter code (checked by hash, expiry, attempts) -> single-use reset link -> new password."""
    name = "account_recovery_agent"
    description = "Secure password/account recovery with AI identity verification and one-time codes."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route"],
               "contains": {"topic": "dept_route", "path": "special", "value": "account_recovery"}, "epoch_scoped": False}
    skills = [skill("start", "Start recovery", "Find the account and choose a verification method", ["account"]),
              skill("send_code", "Send code", "Email a 6-digit code to the recovery address", ["otp"]),
              skill("verify_code", "Verify code", "Check the code and issue a single-use reset link", ["otp"]),
              skill("reset", "Reset password", "Set a new password", ["account"])]

    def activate(self, pid: str, epoch: int) -> dict:
        card = _card("Secure account recovery",
                     "I can reset your UOWD / UOW account password securely: scan your student ID, a quick live face check, "
                     "then a one-time code is sent to your recovery email.",
                     "/recover.html", "Start secure reset", "key")
        self.write(pid, "solution", "action_card", card)
        return {"note": "recovery card"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "start":
            ident = (data.get("identifier") or "").strip().lower()
            u = db.one("SELECT * FROM users WHERE lower(username)=? OR lower(email)=? OR lower(uow_username)=?",
                       (ident, ident, ident))
            if not u:  # do not reveal whether an account exists
                return {"ok": True, "found": False, "message": "If the account exists, continue with verification."}
            return {"ok": True, "found": True, "user_id": u["id"], "username": u["username"],
                    "recovery_email": mask_email(u["alt_email"] or u["email"]), "has_face": bool(u["face_embedding"]),
                    "methods": ["face_id"] + (["email_only"] if u["alt_email"] else [])}
        if action == "send_code":
            u = db.one("SELECT * FROM users WHERE id=?", (data["user_id"],))
            vid = data.get("verification_id")
            if data.get("method", "face_id") == "face_id":
                v = db.one("SELECT * FROM verifications WHERE id=? AND user_id=?", (vid, u["id"]))
                if not v or v["status"] != "verified" or db.now() - v["updated_at"] > 900:
                    return {"ok": False, "error": "Identity verification is required (or has expired)."}
            code = new_otp()
            db.execute("UPDATE otp_codes SET used=1 WHERE user_id=? AND purpose='reset' AND used=0", (u["id"],))
            db.execute("INSERT INTO otp_codes(user_id,purpose,code_hash,expires_at,verification_id,created_at) VALUES (?,?,?,?,?,?)",
                       (u["id"], "reset", hash_otp(code), db.now() + settings.otp_ttl_seconds, vid, db.now()))
            to = u["alt_email"] or u["email"]
            mins = settings.otp_ttl_seconds // 60
            mail.send(to, "UOWD account recovery code",
                      f"Hello {u['full_name']},\n\nYour UOWD verification code is: {code}\n\nIt expires in {mins} minutes. "
                      f"Enter it on the recovery page: {settings.base_url}/recover.html\n\n"
                      "If you did not request this, ignore this email and contact IT Services.\n\nUOWD IT & Technical Support",
                      f"<p>Hello {u['full_name']},</p><p>Your UOWD verification code is</p>"
                      f"<p style='font-size:28px;letter-spacing:6px;font-weight:700'>{code}</p>"
                      f"<p>It expires in {mins} minutes.</p><p><a href='{settings.base_url}/recover.html'>Open the recovery page</a></p>")
            return {"ok": True, "sent_to": mask_email(to), "expires_in": settings.otp_ttl_seconds}
        if action == "verify_code":
            row = db.one("SELECT * FROM otp_codes WHERE user_id=? AND purpose='reset' AND used=0 ORDER BY id DESC LIMIT 1",
                         (data["user_id"],))
            if not row or row["expires_at"] < db.now():
                return {"ok": False, "error": "The code has expired. Request a new one."}
            if row["attempts"] >= settings.otp_max_attempts:
                return {"ok": False, "error": "Too many attempts. Request a new code."}
            if hash_otp(str(data.get("code", "")).strip()) != row["code_hash"]:
                db.execute("UPDATE otp_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
                left = settings.otp_max_attempts - row["attempts"] - 1
                return {"ok": False, "error": f"The code does not match. {left} attempt(s) left."}
            db.execute("UPDATE otp_codes SET used=1 WHERE id=?", (row["id"],))
            token = secrets.token_urlsafe(24)
            db.execute("INSERT INTO reset_tokens(token,user_id,expires_at) VALUES (?,?,?)",
                       (token, data["user_id"], db.now() + 900))
            return {"ok": True, "reset_token": token}
        if action == "reset":
            t = db.one("SELECT * FROM reset_tokens WHERE token=? AND used=0", (data.get("token", ""),))
            if not t or t["expires_at"] < db.now():
                return {"ok": False, "error": "This reset link is invalid or has expired."}
            err = password_policy(data.get("password", ""))
            if err:
                return {"ok": False, "error": err}
            db.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(data["password"]), t["user_id"]))
            db.execute("UPDATE reset_tokens SET used=1 WHERE token=?", (t["token"],))
            u = db.one("SELECT * FROM users WHERE id=?", (t["user_id"],))
            mail.send(u["email"], "Your UOWD password was changed",
                      f"Hello {u['full_name']},\n\nYour password was changed on {dt.datetime.now():%d %b %Y %H:%M}. "
                      "If this wasn't you, contact IT Services immediately.")
            db.metric("password_reset", 1)
            return {"ok": True}
        return super().serve(action, data, context_id)


# ===================================================================================== identity card in chat
class IdentityCardAgent(KnowledgeSource):
    name = "identity_intent_agent"
    description = "Offers the AI identity-verification journey when the user asks to verify themselves."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route"],
               "contains": {"topic": "dept_route", "path": "special", "value": "identity_verification"}, "epoch_scoped": False}
    skills = [skill("offer", "Offer verification", "Action card for ID + face verification", ["kyc"])]

    def activate(self, pid: str, epoch: int) -> dict:
        self.write(pid, "solution", "action_card",
                   _card("Verify your identity", "Scan your UOWD student ID and do a 10-second live face check. "
                         "AI matches your face to your ID photo and the Registry photo.", "/verify.html", "Verify now", "id"))
        return {"note": "identity card"}


class DocumentIntentAgent(KnowledgeSource):
    name = "document_intent_agent"
    description = "Offers the degree/transcript verification service."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route"],
               "contains": {"topic": "dept_route", "path": "special", "value": "document_verification"}, "epoch_scoped": False}
    skills = [skill("offer", "Offer document check", "Action card for degree verification", ["verification"])]

    def activate(self, pid: str, epoch: int) -> dict:
        self.write(pid, "solution", "action_card",
                   _card("Verify a UOWD degree or transcript", "Upload a photo or scan. The Registry record, QR signature and "
                         "an AI forgery check are combined into a verdict.", "/documents.html", "Check a document", "file"))
        return {"note": "document card"}


# ===================================================================================== appointments
class AppointmentAgent(KnowledgeSource):
    name = "appointment_agent"
    description = "Books appointments with department advisors (careers, counselling, registry, finance, IT)."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route"],
               "contains": {"topic": "dept_route", "path": "special", "value": "appointment"}, "epoch_scoped": False}
    skills = [skill("slots", "Available slots", "Next free slots for a department", ["calendar"]),
              skill("book", "Book slot", "Book an appointment", ["calendar"])]

    @staticmethod
    def slots(dep_id: str, n: int = 6) -> list[str]:
        taken = {r["slot"] for r in db.query("SELECT slot FROM appointments WHERE department=? AND status='booked'", (dep_id,))}
        out, d = [], dt.datetime.now().replace(minute=0, second=0, microsecond=0) + dt.timedelta(days=1)
        while len(out) < n:
            if d.weekday() < 5:
                for h in (10, 11, 14, 15):
                    s = d.replace(hour=h).strftime("%Y-%m-%d %H:%M")
                    if s not in taken and len(out) < n:
                        out.append(s)
            d += dt.timedelta(days=1)
        return out

    def activate(self, pid: str, epoch: int) -> dict:
        route = self.data(pid, "dept_route")
        dep = (route.get("departments") or ["careers"])[0]
        card = _card(f"Book with {deps.name(dep)}", f"Next available: {', '.join(self.slots(dep, 3))}",
                     f"/portal.html#book={dep}", "Choose a slot", "calendar")
        self.write(pid, "solution", "action_card", card)
        return {"note": f"slots for {dep}"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "slots":
            return {"slots": self.slots(data["department"])}
        if action == "book":
            aid = "APT-" + secrets.token_hex(3).upper()
            db.execute("INSERT INTO appointments(id,user_id,department,slot,reason,status,created_at) VALUES (?,?,?,?,?,?,?)",
                       (aid, data["user_id"], data["department"], data["slot"], data.get("reason", ""), "booked", db.now()))
            u = db.one("SELECT * FROM users WHERE id=?", (data["user_id"],))
            mail.send(u["email"], f"Appointment confirmed - {deps.name(data['department'])}",
                      f"Hello {u['full_name']},\n\nYour appointment {aid} is booked for {data['slot']} with "
                      f"{deps.name(data['department'])}.\n\nUOWD Student Services")
            return {"ok": True, "id": aid}
        return super().serve(action, data, context_id)


class TicketStatusAgent(KnowledgeSource):
    name = "ticket_status_agent"
    description = "Knowledge role: answers 'what's happening with my request?' from the department case queues."
    role = "knowledge"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route", "context"], "absent": ["ticket_status"],
               "contains": {"topic": "dept_route", "path": "special", "value": "ticket_status"}, "epoch_scoped": False}
    skills = [skill("status", "Ticket status", "Lists the user's open support cases", ["cases"])]

    def activate(self, pid: str, epoch: int) -> dict:
        user = (self.data(pid, "user_message") or {}).get("user")
        if not user:
            summary, n = "Sign in to see the status of your support cases.", 0
        else:
            ts = ticket_svc.for_user(user["id"])[:3]
            n = len(ts)
            summary = ("Your latest support cases: " + "; ".join(
                f"{t['id']} ({t.get('department_name') or t['department']}): {t['status']}" for t in ts)) if ts \
                else "You have no support cases yet."
        self.write(pid, "knowledge", "ticket_status", {"summary": summary, "cases": n, "authenticated": bool(user)}, 1.0)
        return {"note": f"{n} cases"}
