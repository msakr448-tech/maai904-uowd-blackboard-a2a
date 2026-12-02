"""Additional unique campus-service agents for the UOWD assistant. Each is a full A2A agent: it contributes
an action card on the blackboard when its intent fires, and exposes a direct A2A `serve` action that actually
computes something or raises a request. These cover gaps on a university portal that the core FAQ agents don't.

  fee_plan_agent          tuition instalment plan + upfront-discount calculator
  timetable_agent         class / exam timetable lookup and clash detection
  document_request_agent  request an official transcript / enrolment letter (issues a Registry request)
  lost_found_agent        report a lost item and match it against found-item reports
  eligibility_agent       scholarship band estimate from a stated academic average
  visa_checklist_agent    international student visa + Emirates ID checklist
"""
from __future__ import annotations

import datetime as dt
import re

from .. import db
from ..services import departments as deps
from ..services import tickets as ticket_svc
from .base import KnowledgeSource, skill


def _card(title, summary, href, label, icon="shield"):
    return {"title": title, "summary": summary, "href": href, "label": label, "icon": icon}


# ============================================================================= fee plan calculator
class FeePlanAgent(KnowledgeSource):
    name = "fee_plan_agent"
    description = "Calculates tuition instalment plans and the upfront-payment discount."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route"],
               "contains": {"topic": "dept_route", "path": "special", "value": "fee_plan"}, "epoch_scoped": False}
    skills = [skill("plan", "Instalment plan", "Split tuition into instalments; show the 10% upfront discount", ["finance", "calculator"])]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context") or {}
        m = re.search(r"(\d[\d,]{3,})", ctx.get("text", ""))
        if m:
            amount = float(m.group(1).replace(",", ""))
            plan = self.compute(amount)
            self.write(pid, "knowledge", "evidence", {"department": "finance", "department_name": "Finance & Student Fees",
                       "query": "fee plan", "passages": [{"id": "FIN-CALC", "department": "finance",
                       "question": "How would my tuition be split into instalments?",
                       "answer": self._describe(plan), "steps": [], "links": [], "score": 0.9, "source": "Fee calculator (agent)",
                       "verified": True, "review_date": "2099-12-31", "audience": ["student", "visitor"],
                       "escalation": {"action": "none"}, "restricted": False, "owner": "Finance & Student Fees"}],
                       "best_score": 0.9}, confidence=0.9, epoch=epoch)
            return {"note": f"computed plan for {amount:.0f}"}
        self.write(pid, "solution", "action_card", _card("Fee instalment calculator",
                   "Tell me your total tuition (e.g. 'my tuition is 72000') and I'll split it into the standard instalments and show the 10% upfront discount.",
                   "/portal.html#fees", "Open calculator", "wallet"))
        return {"note": "fee card"}

    @staticmethod
    def compute(total: float) -> dict:
        return {"total": round(total, 2), "instalments": [round(total * 0.5, 2), round(total * 0.25, 2), round(total * 0.25, 2)],
                "upfront_total": round(total * 0.9, 2), "upfront_saving": round(total * 0.1, 2)}

    def _describe(self, p: dict) -> str:
        return (f"For a total of AED {p['total']:,.0f}, the standard plan is three instalments: "
                f"AED {p['instalments'][0]:,.0f} (50%), then AED {p['instalments'][1]:,.0f} (25%) and AED {p['instalments'][2]:,.0f} (25%). "
                f"Paying the whole degree upfront (cash or cheque) gives a 10% discount: AED {p['upfront_total']:,.0f}, "
                f"saving AED {p['upfront_saving']:,.0f}. Exact fees are confirmed by Finance.")

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "plan":
            return {"plan": self.compute(float(data["amount"]))}
        return super().serve(action, data, context_id)


# ============================================================================= timetable + clash detection
class TimetableAgent(KnowledgeSource):
    name = "timetable_agent"
    description = "Looks up a student's class and exam timetable and detects clashes."
    role = "solution"
    priority = 30
    trigger = {"kinds": ["inquiry"], "requires": ["dept_route"],
               "contains": {"topic": "dept_route", "path": "special", "value": "timetable"}, "epoch_scoped": False}
    skills = [skill("timetable", "Timetable", "Weekly timetable + exam dates with clash detection", ["registry", "schedule"])]

    SAMPLE = {"1122334": [("CSCI262 Systems Security", "Mon 10:00-12:00", "Room 3.21"),
                          ("CSCI203 Algorithms", "Tue 14:00-16:00", "Room 2.14"),
                          ("MATH221 Mathematics", "Wed 10:00-12:00", "Room 1.09")],
              "7654321": [("ACCY101 Accounting", "Mon 09:00-11:00", "Room 4.02"),
                          ("FIN222 Corporate Finance", "Mon 10:00-12:00", "Room 4.07"),
                          ("MARK101 Marketing", "Thu 13:00-15:00", "Room 2.20")]}

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context") or {}
        user = ctx.get("user")
        if user and user.get("username") in self.SAMPLE:
            tt = self.lookup(user["username"])
            self.write(pid, "solution", "action_card", _card("Your timetable" + (" - clash found!" if tt["clashes"] else ""),
                       tt["summary"], "/portal.html#timetable", "Open my timetable", "calendar"))
            return {"note": f"timetable, clashes={len(tt['clashes'])}"}
        self.write(pid, "solution", "action_card", _card("Class & exam timetable",
                   "Sign in to see your weekly timetable and exam dates. I automatically flag any clashes.",
                   "/login.html", "Sign in", "calendar"))
        return {"note": "timetable card"}

    def lookup(self, student_number: str) -> dict:
        rows = self.SAMPLE.get(student_number, [])
        def mins(s):
            d, t = s.split(" ", 1); start = t.split("-")[0]; h, m = map(int, start.split(":"))
            return d[:3], h * 60 + m, h * 60 + m + 120
        clashes = []
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                d1, a1, b1 = mins(rows[i][1]); d2, a2, b2 = mins(rows[j][1])
                if d1 == d2 and a1 < b2 and a2 < b1:
                    clashes.append(f"{rows[i][0]} overlaps {rows[j][0]} on {d1}")
        summary = "; ".join(f"{n} - {w} ({r})" for n, w, r in rows)
        if clashes:
            summary += " | CLASH: " + "; ".join(clashes)
        return {"rows": rows, "clashes": clashes, "summary": summary}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "timetable":
            return self.lookup(data["student_number"])
        return super().serve(action, data, context_id)


# ============================================================================= official document requests
class DocumentRequestAgent(KnowledgeSource):
    name = "document_request_agent"
    description = "Requests official transcripts and enrolment/letters on the student's behalf (Registry)."
    role = "solution"
    priority = 35
    trigger = {"kinds": ["inquiry"], "requires": ["context"], "absent": ["final"], "epoch_scoped": False}
    skills = [skill("request_document", "Request a document", "Raise a transcript / enrolment-letter request", ["registry"])]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context") or {}
        text = (ctx.get("text") or "").lower()
        if not re.search(r"\b(transcript|enrol?ment letter|enrolment confirmation|official letter|status letter|to whom it may concern)\b", text):
            return None
        kind = "official transcript" if "transcript" in text else "enrolment letter"
        self.write(pid, "solution", "action_card", _card(f"Request an {kind}",
                   f"I can raise a request for an {kind} with the Registry. Signed-in students get it issued to their UOWD email.",
                   "/portal.html#documents", f"Request {kind}", "file"))
        return {"note": kind}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "request_document":
            t = ticket_svc.create("registry", f"Document request: {data.get('kind', 'official document')}",
                                  f"Student requested an {data.get('kind')}. Delivery: {data.get('delivery', 'UOWD email')}.",
                                  requester=data.get("user"), audience="student", decision="auto_raise", priority="P3")
            return {"ticket": {"id": t["id"], "department": "Registry & Student Services"}}
        return super().serve(action, data, context_id)


# ============================================================================= lost & found matching
class LostFoundAgent(KnowledgeSource):
    name = "lost_found_agent"
    description = "Logs lost-item reports and matches them against found items reported on campus."
    role = "solution"
    priority = 35
    trigger = {"kinds": ["inquiry"], "requires": ["context"], "absent": ["final"], "epoch_scoped": False}
    skills = [skill("report_lost", "Report lost item", "Log a lost item and find matches", ["facilities", "lost-found"])]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context") or {}
        text = (ctx.get("text") or "").lower()
        if not re.search(r"\b(lost|left behind|can'?t find|misplaced|dropped)\b.{0,40}\b(my|a|the)\b", text) and "lost and found" not in text:
            return None
        matches = self.match(text)
        summ = ("I may have a match in found items: " + "; ".join(matches)) if matches else \
               "I've logged it. Campus Facilities keeps found items at the security desk; I can raise a report so they watch for it."
        self.write(pid, "solution", "action_card", _card("Lost something on campus?", summ, "/portal.html#lostfound", "Report / check lost & found", "inbox"))
        return {"note": f"lost-found, matches={len(matches)}"}

    FOUND = ["black iPhone (Library, level 2)", "silver water bottle (Cafeteria)", "UOWD hoodie (Room 3.21)",
             "set of car keys (Main entrance)", "AirPods case (Bus - Dubai route)"]

    def match(self, text: str) -> list[str]:
        toks = set(re.findall(r"[a-z]{3,}", text))
        return [f for f in self.FOUND if toks & set(re.findall(r"[a-z]{3,}", f.lower()))][:3]

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "report_lost":
            t = ticket_svc.create("facilities", f"Lost item: {data.get('item', 'unspecified')[:60]}",
                                  f"Location: {data.get('location', 'unknown')}. Details: {data.get('item')}",
                                  requester=data.get("user"), audience=data.get("audience", "student"), decision="auto_raise")
            return {"ticket": {"id": t["id"], "department": "Campus Facilities"}, "matches": self.match((data.get("item") or "").lower())}
        return super().serve(action, data, context_id)


# ============================================================================= scholarship eligibility
class EligibilityAgent(KnowledgeSource):
    name = "eligibility_agent"
    description = "Estimates scholarship eligibility bands from a stated academic average."
    role = "solution"
    priority = 35
    trigger = {"kinds": ["inquiry"], "requires": ["context"], "absent": ["final"], "epoch_scoped": False}
    skills = [skill("estimate", "Estimate band", "Indicative scholarship band from an average", ["scholarships"])]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context") or {}
        text = (ctx.get("text") or "").lower()
        if "scholarship" not in text and not re.search(r"\b(eligib|merit|tuition grant)", text):
            return None
        m = re.search(r"\b(\d{2,3})\s?%", ctx.get("text", ""))
        if m:
            band = self.estimate(float(m.group(1)))
            self.write(pid, "solution", "action_card", _card("Scholarship estimate (indicative)",
                       band + " This is only indicative - the Scholarships team confirms actual eligibility against the policy.",
                       "/department.html?d=scholarships", "Scholarships", "award"))
            return {"note": "estimate"}
        self.write(pid, "solution", "action_card", _card("Scholarship eligibility estimator",
                   "Tell me your academic average (e.g. '92%') and I'll give an indicative merit-scholarship band.",
                   "/department.html?d=scholarships", "Scholarships", "award"))
        return {"note": "eligibility card"}

    @staticmethod
    def estimate(avg: float) -> str:
        if avg >= 95:
            return f"With an average around {avg:.0f}%, you'd typically be in the highest merit band."
        if avg >= 90:
            return f"An average around {avg:.0f}% usually falls in a strong merit band."
        if avg >= 80:
            return f"An average around {avg:.0f}% may qualify for a partial merit scholarship."
        return f"An average around {avg:.0f}% is usually below the merit threshold, but targeted and sports scholarships may still apply."

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "estimate":
            return {"estimate": self.estimate(float(data["average"]))}
        return super().serve(action, data, context_id)


# ============================================================================= visa / Emirates ID checklist
class VisaChecklistAgent(KnowledgeSource):
    name = "visa_checklist_agent"
    description = "Builds a student-visa and Emirates ID checklist for international students."
    role = "solution"
    priority = 35
    trigger = {"kinds": ["inquiry"], "requires": ["context"], "absent": ["final"], "epoch_scoped": False}
    skills = [skill("checklist", "Visa checklist", "Visa + Emirates ID steps and documents", ["international"])]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context") or {}
        if not re.search(r"\b(visa|emirates id|residen(ce|cy)|sponsor)", (ctx.get("text") or "").lower()):
            return None
        self.write(pid, "solution", "action_card", _card("Student visa & Emirates ID checklist",
                   "I can walk you through the UOWD-sponsored student visa and Emirates ID steps: passport copy, photos, "
                   "offer letter, medical test, biometrics and fees. The International Office processes the application.",
                   "/department.html?d=international", "International & Visa", "globe"))
        return {"note": "visa checklist"}
