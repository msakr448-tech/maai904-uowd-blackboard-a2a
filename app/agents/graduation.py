"""Employer graduation verification (Verification centre, `graduation` problems).

An employer asks UOWD to confirm that someone graduated with a stated degree. Nothing is disclosed without the
graduate's consent, and only the minimum is shared:

  consent_agent             reads the graduate's decision from the Blackboard and states the consent (pending,
                            granted, declined or expired); it `provides` consent_status, so a request re-runs it
  graduation_records_agent  only once consent is granted: checks the Registry's issued-degree records against the
                            details the employer stated (name, award, year) and that the record is still valid
  graduation_reply_agent    writes the employer's reply: confirmed (award and conferral date only), not confirmed
                            (nothing disclosed; a Registry officer reviews), or a consent status message

The graduate's decision arrives later, from a person. The Verification centre gateway writes it as an observation and
asks for `consent_status` again; the fulfilled request opens a new epoch in which the agents reconsider - the same
iteration mechanism as the academic early-warning problem.
"""
from __future__ import annotations

import time
from difflib import SequenceMatcher

from .. import db
from .base import KnowledgeSource, skill

SHARED_FIELDS = ["graduated (yes/no)", "award", "conferral date"]


def _norm(s: str | None) -> str:
    return " ".join(str(s or "").lower().replace("-", " ").split())


class ConsentAgent(KnowledgeSource):
    name = "consent_agent"
    domains = ("graduation",)
    description = "States whether the graduate has consented to share their graduation details with this employer."
    role = "assessment"
    priority = 10
    provides = ["consent_status"]
    trigger = {"kinds": ["graduation"], "requires": ["verification_request"], "absent": ["consent_status"],
               "epoch_scoped": True}
    skills = [skill("consent", "Consent check", "Graduate consent for one employer request (pending, granted, "
                    "declined, expired)", ["privacy", "consent"])]

    def activate(self, pid: str, epoch: int) -> dict:
        req = self.latest(pid, "verification_request")
        decision = self.latest(pid, "graduate_consent")
        r = req["data"]
        now = time.time()
        if decision:
            d = decision["data"]
            state = "granted" if d.get("decision") == "grant" else "declined"
            out = {"state": state, "decided_at": d.get("decided_at"), "decided_by": "graduate",
                   "valid_until": d.get("valid_until") if state == "granted" else None,
                   "scope": SHARED_FIELDS if state == "granted" else [],
                   "reason": "the graduate agreed to share the listed fields with this employer for this request only"
                   if state == "granted" else "the graduate declined; nothing may be shared"}
            derived = [req["entry_id"], decision["entry_id"]]
        elif self.latest(pid, "consent_deadline_passed") or (r.get("consent_deadline") and now > r["consent_deadline"]):
            out = {"state": "expired", "scope": [], "reason": "the graduate did not answer before the deadline"}
            derived = [req["entry_id"]]
        else:
            out = {"state": "pending", "scope": [], "consent_deadline": r.get("consent_deadline"),
                   "reason": "waiting for the graduate - no information is shared until they agree"}
            derived = [req["entry_id"]]
        self.revise(pid, "analysis", "consent_status", out, 1.0, derived_from=derived,
                    rationale=f"consent is now {out['state']}")
        return {"note": f"consent {out['state']}"}

    def fulfil(self, pid: str, epoch: int, act: dict) -> dict:
        return self.activate(pid, epoch)


class GraduationRecordsAgent(KnowledgeSource):
    name = "graduation_records_agent"
    domains = ("graduation",)
    description = "After consent, checks the stated degree against the Registry's issued-degree records."
    role = "assessment"
    priority = 20
    trigger = {"kinds": ["graduation"], "requires": ["consent_status", "verification_request"],
               "contains": {"topic": "consent_status", "path": "state", "value": "granted"},
               "absent": ["graduation_record"], "epoch_scoped": True}
    skills = [skill("graduation_lookup", "Graduation record check", "Registry issued-degree lookup and comparison "
                    "with the details stated by the employer", ["registry", "verification"])]

    def activate(self, pid: str, epoch: int) -> dict:
        req = self.latest(pid, "verification_request")
        consent = self.latest(pid, "consent_status")
        r = req["data"]
        rows = db.query("SELECT * FROM issued_documents WHERE student_number=? AND doc_type='degree'",
                        (str(r.get("student_number", "")).strip(),))
        out: dict = {"found": bool(rows), "checked": ["student number", "name", "award", "conferral year", "record status"]}
        best = None
        for rec in rows:
            score = SequenceMatcher(None, _norm(r.get("award")), _norm(rec["award"])).ratio()
            if best is None or score > best[0]:
                best = (score, rec)
        if best:
            score, rec = best
            out.update(
                name_match=SequenceMatcher(None, _norm(r.get("graduate_name")), _norm(rec["holder_name"])).ratio() >= 0.85,
                award_match=score >= 0.9,
                year_match=str(r.get("year") or "").strip() in rec["conferral_date"],
                record_valid=rec["status"] == "valid")
            out["all_match"] = all(out[k] for k in ("name_match", "award_match", "year_match", "record_valid"))
            out["record"] = {"holder_name": rec["holder_name"], "award": rec["award"],
                             "conferral_date": rec["conferral_date"], "valid": rec["status"] == "valid"}
            if out["all_match"]:
                out["confirmed"] = {"award": rec["award"], "conferral_date": rec["conferral_date"]}
            out["mismatches"] = [k.replace("_match", "").replace("record_valid", "record not valid")
                                 for k in ("name_match", "award_match", "year_match", "record_valid") if not out[k]]
        else:
            out.update(all_match=False, mismatches=["no degree record for this student number"])
        self.write(pid, "analysis", "graduation_record", out, 1.0 if out.get("all_match") else 0.6,
                   derived_from=[req["entry_id"], consent["entry_id"]], sensitivity="restricted")
        return {"note": "all details match" if out.get("all_match") else "not confirmed: " + ", ".join(out["mismatches"])}


class GraduationReplyAgent(KnowledgeSource):
    name = "graduation_reply_agent"
    domains = ("graduation",)
    description = "Writes the employer's reply with minimal disclosure, or a consent status message."
    role = "solution"
    priority = 40
    provides = ["final"]          # a Registry review asks for the reply to be reconsidered
    trigger = {"kinds": ["graduation"], "requires": ["consent_status"], "absent": ["final"], "epoch_scoped": True}
    skills = [skill("reply", "Employer reply", "Minimal-disclosure reply for a graduation verification request",
                    ["privacy", "verification"])]

    def activate(self, pid: str, epoch: int) -> dict:
        consent = self.latest(pid, "consent_status")
        state = consent["data"]["state"]
        derived = [consent["entry_id"]]
        if state == "pending":
            out = {"status": "awaiting_consent", "disclosed": {},
                   "message": "The graduate has been asked to consent. No information is shared until they agree."}
        elif state == "declined":
            out = {"status": "declined", "disclosed": {},
                   "message": "The graduate did not consent to this request, so UOWD cannot share any information."}
        elif state == "expired":
            out = {"status": "expired", "disclosed": {},
                   "message": "The graduate did not respond in time, so no information was shared."}
        else:
            rec = self.latest(pid, "graduation_record")
            if not rec:
                return {"note": "waiting for the Registry check"}
            derived.append(rec["entry_id"])
            d = rec["data"]
            review = self.latest(pid, "registry_review")
            if review:
                derived.append(review["entry_id"])
                rv = review["data"]
                if rv.get("decision") == "confirm" and d.get("record", {}).get("valid"):
                    out = {"status": "confirmed", "registry_reviewed": True,
                           "disclosed": {"graduated": True, "award": d["record"]["award"],
                                         "conferral_date": d["record"]["conferral_date"]},
                           "valid_until": consent["data"].get("valid_until"),
                           "message": "After review, the UOWD Registry confirms the graduate's degree as shown."}
                else:
                    out = {"status": "not_confirmed", "registry_reviewed": True, "disclosed": {},
                           "message": "After review, the UOWD Registry cannot confirm the details given."}
                self.revise(pid, "solution", "final", {**out, "decision": {"kind": out["status"]}}, 1.0,
                            derived_from=derived, rationale=f"Registry review: {rv.get('decision')}")
                return {"note": f"{out['status']} after Registry review"}
            if d.get("all_match"):
                out = {"status": "confirmed", "disclosed": {"graduated": True, **d["confirmed"]},
                       "valid_until": consent["data"].get("valid_until"),
                       "message": "UOWD confirms that the graduate was awarded the stated degree."}
            else:
                out = {"status": "not_confirmed", "disclosed": {}, "registry_review": True,
                       "message": "The details could not be confirmed as stated. A Registry officer will review the "
                                  "request and contact you."}
        self.revise(pid, "solution", "final", {**out, "decision": {"kind": out["status"]}}, 1.0, derived_from=derived,
                    rationale=f"reply is now {out['status']}")
        return {"note": out["status"]}
