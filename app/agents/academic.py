"""Academic early-warning: the Blackboard applied to spotting students at risk of not progressing.

Same pattern as the brief's worked example, applied to the university:
    EngagementMonitorAgent  reads learning-analytics snapshots -> observation "engagement"; publishes
                            academic.engagement.alert (Pub/Sub); provides "engagement_update" when asked for more data
    AcademicRiskAgent       reads observations -> hypothesis "risk_hypothesis" (combined early-warning score)
    AcademicPolicyAgent     retrieves the relevant academic-progress guidance -> knowledge "policy_knowledge"; also
                            serves direct A2A "analyze" requests (criteria evaluation) from other agents
    AcademicStandingAgent   (LangGraph) woken by the Pub/Sub event, DELEGATES analysis to the AcademicPolicyAgent over
                            A2A and writes the combined assessment; when one snapshot is not enough it REQUESTS an
                            update and later RECONSIDERS (new version)
    InterventionAgent       proposes an intervention for the academic advisor -> solution "intervention"
    Controller              checks the completion criteria (app/blackboard/domains.py: ACADEMIC) and closes the problem

All data is synthetic. Outputs are recommendations for an academic advisor; no automated decision is made about a student.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TypedDict

import yaml

from ..config import settings
from ..services import engagement
from .base import KnowledgeSource, skill
from .frameworks.graph import BACKEND as GRAPH_BACKEND
from .frameworks.graph import END, new_graph

log = logging.getLogger("agents.academic")
DISCLAIMER = "Simulated early-warning support for review by an academic advisor - not an automated decision about the student."
SUPPORT_WORDS = ("withdraw", "drop out", "overwhelm", "cannot cope", "can't cope", "give up")
EVENT = "academic.engagement.alert"
CLAIM = "academic.at_risk"


def ews(s: dict) -> tuple[int, dict]:
    """Combined early-warning score from attendance, average mark, missing work and LMS activity."""
    comp = {}
    a = s.get("attendance_pct")
    if a is not None:
        comp["attendance"] = 3 if a < 60 else 2 if a < 75 else 1 if a < 85 else 0
    m = s.get("avg_mark")
    if m is not None:
        comp["avg_mark"] = 3 if m < 40 else 2 if m < 50 else 1 if m < 60 else 0
    miss = s.get("missing_assessments")
    if miss is not None:
        comp["missing_assessments"] = 3 if miss >= 3 else 2 if miss == 2 else 1 if miss == 1 else 0
    lms = s.get("lms_logins_week")
    if lms is not None:
        comp["lms"] = 2 if lms == 0 else 1 if lms < 2 else 0
    return sum(comp.values()), comp


def measures(snaps: list[dict], student: dict) -> dict:
    s = snaps[-1]
    score, _ = ews(s)
    concerns = [c for x in snaps for c in (x.get("concerns") or [])] + list(student.get("concerns") or [])
    return {"attendance_pct": s.get("attendance_pct"), "avg_mark": s.get("avg_mark"),
            "missing_assessments": s.get("missing_assessments"), "lms_logins_week": s.get("lms_logins_week"),
            "ews": score, "excused": engagement.excused(snaps[0]),
            "support_concern": any(k in c.lower() for c in concerns for k in SUPPORT_WORDS),
            "risk_factor_count": len(student.get("risk_factors") or []), "concerns": concerns, "snapshots": len(snaps)}


class StandingState(TypedDict, total=False):
    """State carried through the AcademicStandingAgent's LangGraph workflow (every key must be declared for LangGraph)."""
    pid: str
    epoch: int
    snaps: list
    ids: list
    student: dict
    findings: dict
    derived: list
    first_flags: list
    last_flags: list
    decision: str
    note: str
    path: list


class _AcademicKS(KnowledgeSource):
    domains = ("academic",)

    def snapshots(self, pid: str) -> tuple[list[dict], list[str]]:
        rows = [e for e in self.read(pid, ktype="observation") if e["topic"] in ("engagement", "engagement_update")]
        rows.sort(key=lambda e: e["data"].get("snapshot_index", 0))
        return [e["data"] for e in rows], [e["entry_id"] for e in rows]

    def student(self, pid: str) -> dict:
        """Student profile from the context, enriched by the (optional, remote Node.js) StudentRecordAgent."""
        st = dict((self.data(pid, "student_context") or {}).get("student", {}))
        rec = self.data(pid, "student_record")
        if rec:
            st["risk_factors"] = list(dict.fromkeys(list(st.get("risk_factors") or []) + list(rec.get("flags") or [])))
            st["record"] = {k: rec.get(k) for k in ("cumulative_gpa", "credits_completed", "previous_terms", "flags")}
        return st


# =============================================================================================== monitoring
class EngagementMonitorAgent(_AcademicKS):
    name = "EngagementMonitorAgent"
    description = "Reads learning-analytics snapshots and contributes attendance, marks, missing-work and LMS observations."
    role = "observation"
    priority = 10
    trigger = {"requires": ["student_context"], "absent": ["engagement"], "epoch_scoped": False}
    provides = ["engagement_update"]
    skills = [skill("observe", "Observe engagement", "Read the learning-analytics feed and write observations",
                    ["monitoring", "learning analytics"]),
              skill("update", "Next checkpoint", "Take a further snapshot when another agent requests it", ["monitoring"])]
    uses_models = ["simulated learning-analytics feed (app/services/engagement.py)", "threshold rules for early alerts"]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx_e = self.latest(pid, "student_context")
        s = engagement.snapshot(ctx_e["data"], 0)
        if not s:
            return {"note": "no engagement data available for this student"}
        e = self.write(pid, "observation", "engagement", s, 0.95, derived_from=[ctx_e["entry_id"]])
        flags = engagement.alert_flags(s)
        if flags:  # Pub/Sub: announce the early alert; the publisher does not know who reacts
            self.publish(EVENT, {"problem_id": pid, "entry_id": e["entry_id"], "flags": flags, "epoch": epoch,
                                 "student_id": ctx_e["data"].get("student_id")})
        return {"note": f"attendance {s['attendance_pct']}%, mark {s['avg_mark']}, {s['missing_assessments']} missing"
                        + (f" -> published {EVENT} ({', '.join(flags)})" if flags else "")}

    def fulfil(self, pid: str, epoch: int, act: dict) -> dict:
        ctx = self.data(pid, "student_context")
        have, _ = self.snapshots(pid)
        s = engagement.snapshot(ctx, len(have))
        if not s:
            return {"note": "no further snapshots"}
        s["requested_by"] = act.get("request_id")
        self.write(pid, "observation", "engagement_update", s, 0.95)
        return {"note": f"update #{s['snapshot_index']}: attendance {s['attendance_pct']}%, mark {s['avg_mark']}, "
                        f"{s['missing_assessments']} missing ({s.get('context')})"}


# =============================================================================================== risk
class AcademicRiskAgent(_AcademicKS):
    name = "AcademicRiskAgent"
    description = "Reads the observations and proposes a preliminary at-risk hypothesis (combined early-warning score)."
    role = "hypothesis"
    priority = 20
    trigger = {"requires": ["engagement"], "absent": ["risk_hypothesis"], "epoch_scoped": True}
    skills = [skill("assess_risk", "Assess academic risk", "Combined early-warning score from four signals", ["risk"])]
    uses_models = ["combined early-warning score (attendance, marks, missing work, LMS activity)", "rule-based risk banding"]

    def activate(self, pid: str, epoch: int) -> dict:
        snaps, ids = self.snapshots(pid)
        if not snaps:
            return {"note": "no observations"}
        s = snaps[-1]
        score, comp = ews(s)
        m = measures(snaps, self.student(pid))
        flags = engagement.alert_flags(s)
        if score >= 7 or (m["support_concern"] and flags):
            level = "high"
        elif score >= 5 or 3 in comp.values():
            level = "elevated"
        elif flags:
            level = "moderate"
        else:
            level = "low"
        raised = level != "low"
        statements = (["Possible academic risk", "Further review by an academic advisor required"] if raised
                      else ["No academic risk suggested by current observations"])
        data = {"summary": statements[0], "statements": statements, "risk_level": level, "ews": score, "components": comp,
                "flags": flags, "based_on": f"snapshot #{s.get('snapshot_index', 0)}"
                + (" (update)" if len(snaps) > 1 else " (single snapshot)"),
                "claim": {"key": CLAIM, "value": "raised" if raised else "not raised"}}
        self.revise(pid, "hypothesis", "risk_hypothesis", data, 0.6 if len(snaps) == 1 else 0.8, derived_from=ids,
                    rationale=f"reconsidered with {len(snaps)} snapshots" if epoch else None)
        return {"note": f"risk={level} (early-warning score {score})"}


# =============================================================================================== policy knowledge
class AcademicPolicyAgent(_AcademicKS):
    name = "AcademicPolicyAgent"
    description = ("Contributes the relevant academic-progress guidance and criteria; serves direct A2A 'analyze' requests "
                   "that evaluate the observations against those criteria.")
    role = "knowledge"
    priority = 30
    trigger = {"requires": ["risk_hypothesis"], "absent": ["policy_knowledge"], "epoch_scoped": True}
    skills = [skill("guidance", "Academic guidance", "Retrieve relevant academic-progress guidance", ["knowledge", "retrieval"]),
              skill("analyze", "Analyze engagement", "Evaluate snapshots against the guidance criteria (A2A delegation)",
                    ["a2a", "analysis"])]
    uses_models = ["TF-IDF retrieval over curated academic-progress guidance", "criteria evaluation"]

    def __init__(self) -> None:
        super().__init__()
        self.policies = yaml.safe_load(Path(settings.curated_dir / "academic_policies.yaml").read_text(encoding="utf-8"))
        from sklearn.feature_extraction.text import TfidfVectorizer
        self._vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2))
        self._mat = self._vec.fit_transform([f"{g['title']} {g['text']} {' '.join(g.get('tags', []))}" for g in self.policies])

    @staticmethod
    def _holds(c: dict, m: dict) -> bool:
        v = m.get(c["measure"])
        if v is None:
            return False
        op, t = c["op"], c["value"]
        if isinstance(v, bool) or isinstance(t, bool):
            return op == "==" and v == t
        return {">": v > t, ">=": v >= t, "<": v < t, "<=": v <= t, "==": v == t}[op]

    def analyze(self, snaps: list[dict], student: dict, focus: str = "") -> dict:
        m = measures(snaps, student)
        query = " ".join(engagement.alert_flags(snaps[-1]) + [focus] + m["concerns"]
                         + (["single snapshot confirmation next checkpoint"] if len(snaps) == 1 else ["persistent"])
                         + (["approved absence internship placement"] if m["excused"] else []))
        from sklearn.metrics.pairwise import cosine_similarity
        sims = cosine_similarity(self._vec.transform([query or "academic progress risk"]), self._mat)[0]
        out = []
        for g, s in zip(self.policies, sims):
            matched = [c["label"] for c in g.get("criteria", []) if self._holds(c, m)]
            if matched or s >= 0.12:
                out.append({"id": g["id"], "title": g["title"], "source": g["source"], "summary": " ".join(g["text"].split()),
                            "matched_criteria": matched, "relevance": round(float(s) + 0.3 * len(matched), 3)})
        out.sort(key=lambda x: -x["relevance"])
        return {"guidance": out[:6], "measures": m, "assessment_criteria": [c for g in out[:6] for c in g["matched_criteria"]],
                "contributing_factors": student.get("risk_factors") or [], "disclaimer": DISCLAIMER,
                "method": "tfidf_retrieval+criteria_evaluation"}

    def activate(self, pid: str, epoch: int) -> dict:
        snaps, ids = self.snapshots(pid)
        hyp = self.latest(pid, "risk_hypothesis")
        res = self.analyze(snaps, self.student(pid), " ".join((hyp or {}).get("data", {}).get("statements", [])))
        self.revise(pid, "knowledge", "policy_knowledge", res, 0.9, derived_from=ids + ([hyp["entry_id"]] if hyp else []))
        return {"note": f"{len(res['guidance'])} guidance items; criteria met: {len(res['assessment_criteria'])}"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action != "analyze":
            return super().serve(action, data, context_id)
        pid = data.get("problem_id") or context_id
        snaps = data.get("snapshots") or self.snapshots(pid)[0]
        return self.analyze(snaps, data.get("student") or self.student(pid), data.get("focus", ""))


# =============================================================================================== standing (LangGraph)
class AcademicStandingAgent(_AcademicKS):
    name = "AcademicStandingAgent"
    framework = "LangGraph"
    description = ("Develops the academic-standing assessment as a LangGraph workflow. Woken directly by the "
                   f"{EVENT} event; delegates criteria analysis to the AcademicPolicyAgent over A2A; requests an "
                   "update when one snapshot is not enough and reconsiders its hypothesis when it arrives.")
    role = "analysis"
    priority = 40
    trigger = {"requires": ["engagement", "risk_hypothesis", "policy_knowledge"], "absent": ["standing_assessment"],
               "epoch_scoped": True}
    subscribes = [EVENT]
    skills = [skill("assess_standing", "Academic standing assessment", "Combine observations, hypotheses and guidance",
                    ["analysis", "langgraph"])]
    uses_models = ["LangGraph state graph: load -> delegate -> assess -> request_more | conclude",
                   "A2A delegation to AcademicPolicyAgent", "llm narrative (optional)"]

    def on_event(self, topic: str, payload: dict) -> dict | None:
        return {"epoch": payload.get("epoch", 0)} if topic == EVENT else None

    def _graph(self):
        if getattr(self, "_compiled", None) is None:
            g = new_graph(StandingState)
            g.add_node("load", self._n_load)
            g.add_node("delegate", self._n_delegate)
            g.add_node("assess", self._n_assess)
            g.add_node("request_more", self._n_request_more)
            g.add_node("conclude", self._n_conclude)
            g.set_entry_point("load")
            g.add_conditional_edges("load", lambda s: "stop" if not s.get("snaps") else "go", {"stop": END, "go": "delegate"})
            g.add_edge("delegate", "assess")
            g.add_conditional_edges("assess", lambda s: s["decision"],
                                    {"insufficient": "request_more", "sufficient": "conclude"})
            g.add_edge("request_more", END)
            g.add_edge("conclude", END)
            self._compiled = g.compile()
        return self._compiled

    def activate(self, pid: str, epoch: int) -> dict:
        out = self._graph().invoke({"pid": pid, "epoch": epoch, "path": []})
        return {"note": out.get("note") or "no observations yet",
                "reasoning_graph": {"framework": GRAPH_BACKEND, "path": out.get("path", [])}}

    @staticmethod
    def _step(state: dict, name: str) -> list:
        return list(state.get("path") or []) + [name]

    def _trace(self, s: dict, name: str) -> dict:
        return {"framework": GRAPH_BACKEND, "path": self._step(s, name)}

    def _n_load(self, s: dict) -> dict:
        snaps, ids = self.snapshots(s["pid"])
        return {"snaps": snaps, "ids": ids, "student": self.student(s["pid"]) if snaps else {}, "path": self._step(s, "load")}

    def _n_delegate(self, s: dict) -> dict:
        pid = s["pid"]
        findings = self.delegate("AcademicPolicyAgent", {"action": "analyze", "problem_id": pid, "snapshots": s["snaps"],
                                                         "student": s["student"], "focus": "academic standing"}, pid)
        kb, risk = self.latest(pid, "policy_knowledge"), self.latest(pid, "risk_hypothesis")
        return {"findings": findings, "derived": s["ids"] + [e["entry_id"] for e in (kb, risk) if e],
                "path": self._step(s, "delegate")}

    def _n_assess(self, s: dict) -> dict:
        snaps = s["snaps"]
        first, last = engagement.alert_flags(snaps[0]), engagement.alert_flags(snaps[-1])
        decision = "insufficient" if first and len(snaps) == 1 else "sufficient"
        return {"first_flags": first, "last_flags": last, "decision": decision, "path": self._step(s, "assess")}

    def _n_request_more(self, s: dict) -> dict:
        pid, findings, derived = s["pid"], s["findings"], s["derived"]
        excused = findings["measures"]["excused"]
        hyp = {"summary": ("Approved absence (internship placement) is a plausible explanation" if excused
                           else "Possible academic risk - awaiting confirmation at the next checkpoint"),
               "reasoning": "absence has an approved reason" if excused else "alert signals without an approved reason",
               "claim": {"key": CLAIM, "value": "not raised" if excused else "raised"}}
        self.revise(pid, "hypothesis", "standing_hypothesis", hyp, 0.5, derived_from=derived)
        assessment = {"sufficient": False, "status": "provisional", "headline": "Provisional - insufficient information",
                      "statements": ["A single weekly snapshot is not sufficient for an assessment",
                                     "Update at the next checkpoint requested"],
                      "findings": s["first_flags"], "criteria_met": findings["assessment_criteria"],
                      "missing": ["snapshot at the next checkpoint"],
                      "guidance_used": [g["id"] for g in findings["guidance"]], "disclaimer": DISCLAIMER,
                      "reasoning_graph": self._trace(s, "request_more")}
        self.revise(pid, "analysis", "standing_assessment", assessment, 0.4, derived_from=derived)
        open_req = [r for r in self.read(pid, "request:engagement_update", "request") if r["status"] in ("open", "in_progress")]
        if not open_req:
            self.request(pid, "engagement_update", "single early-alert snapshot - the next checkpoint is needed to confirm "
                         "or rule out a persistent pattern", target="EngagementMonitorAgent", derived_from=derived)
        return {"path": self._step(s, "request_more"),
                "note": "insufficient information -> requested an update" + (" (approved-absence hypothesis proposed)" if excused else "")}

    def _n_conclude(self, s: dict) -> dict:
        pid, findings, derived, snaps = s["pid"], s["findings"], s["derived"], s["snaps"]
        m, first_flags, last_flags = findings["measures"], s["first_flags"], s["last_flags"]
        if first_flags and last_flags:
            assessment = {"sufficient": True, "status": "confirmed", "risk": "raised",
                          "headline": "Student at risk of not meeting academic progress requirements",
                          "statements": ["Early-alert signals persist at the next checkpoint", "Requires academic advisor review"],
                          "findings": last_flags, "support_concerns": m["concerns"] if m["support_concern"] else []}
            claim = "raised"
        elif first_flags:
            assessment = {"sufficient": True, "status": "resolved", "risk": "not raised",
                          "headline": "Early-alert signals resolved at the next checkpoint",
                          "statements": ["Consistent with a temporary, explained dip",
                                         "No persistent academic risk in current observations"],
                          "findings": [f"initial: {', '.join(first_flags)}", "update: within expected range"]}
            claim = "not raised"
        else:
            assessment = {"sufficient": True, "status": "on_track", "risk": "not raised",
                          "headline": "Student on track", "statements": ["Observations within expected ranges"], "findings": []}
            claim = "not raised"
        if s["student"].get("record"):
            assessment["record_considered"] = s["student"]["record"]
        assessment.update({"criteria_met": findings["assessment_criteria"],
                           "guidance_used": [g["id"] for g in findings["guidance"]], "snapshots_considered": len(snaps),
                           "ews": m["ews"], "disclaimer": DISCLAIMER, "delegated_to": "AcademicPolicyAgent (A2A analyze)",
                           "reasoning_graph": self._trace(s, "conclude")})
        narrative = self.think("You write a two-sentence summary for a university academic advisor. Use only the facts "
                               "given. Do not make decisions about the student; say advisor review is needed if risk is raised.",
                               str({k: assessment[k] for k in ("headline", "statements", "findings", "criteria_met")}),
                               max_tokens=120, problem_id=pid)
        if narrative:
            assessment["narrative_llm"] = narrative.strip()
        self.revise(pid, "hypothesis", "standing_hypothesis",
                    {"summary": assessment["headline"], "reasoning": "; ".join(assessment["statements"]),
                     "claim": {"key": CLAIM, "value": claim}}, 0.85, derived_from=derived,
                    rationale="reconsidered after the next checkpoint" if len(snaps) > 1 else None)
        self.revise(pid, "analysis", "standing_assessment", assessment, 0.85, derived_from=derived,
                    rationale="reconsidered with the next checkpoint" if len(snaps) > 1 else None)
        return {"path": self._step(s, "conclude"), "note": f"{assessment['status']}: {assessment['headline']}"}


# =============================================================================================== intervention
class InterventionAgent(_AcademicKS):
    name = "InterventionAgent"
    description = "Reads the findings and proposes an intervention for the student's academic advisor to review."
    role = "solution"
    priority = 50
    trigger = {"requires": ["standing_assessment"], "absent": ["intervention"], "epoch_scoped": True,
               "no_open_requests": True, "contains": {"topic": "standing_assessment", "path": "sufficient", "value": True}}
    skills = [skill("recommend", "Recommend intervention", "Advisor outreach and follow-up proposal", ["recommendation"])]
    uses_models = ["intervention policy rules"]

    def activate(self, pid: str, epoch: int) -> dict:
        a_e = self.latest(pid, "standing_assessment")
        a = (a_e or {}).get("data") or {}
        derived = [a_e["entry_id"]] if a_e else []
        if not a.get("sufficient"):
            rec = {"headline": "Insufficient information for an automated recommendation",
                   "actions": ["Refer the case to an academic advisor for manual review"], "urgency": "advisor review",
                   "escalate_to_advisor": True, "problem_status": "needs_human"}
        elif a.get("risk") == "raised":
            urgent = bool(a.get("support_concerns")) or (a.get("ews") or 0) >= 7
            actions = (["Warm referral to Student Services (counselling and learning support) - the student said they "
                        "feel overwhelmed or may withdraw"] if a.get("support_concerns") else [])
            actions += ["Refer to the student's academic advisor", "Advisor to meet the student and agree a study plan",
                        "Explain options for the missing assessments (extension or special consideration where eligible)",
                        "Review progress at the next checkpoint"]
            rec = {"headline": "Refer to the student's academic advisor", "actions": actions,
                   "urgency": "advisor contact within 48 hours" if urgent else "advisor contact this week",
                   "escalate_to_advisor": True, "problem_status": "solved"}
        else:
            rec = {"headline": "No intervention needed on current observations",
                   "actions": ["Continue routine monitoring", "Re-check at the next checkpoint"],
                   "urgency": "routine", "escalate_to_advisor": False, "problem_status": "solved"}
        rec.update({"based_on": a.get("headline"), "for_review_by": "academic advisor", "disclaimer": DISCLAIMER,
                    "decision": {"kind": "intervention", "urgency": rec["urgency"]}})
        self.revise(pid, "solution", "intervention", rec, 0.8 if a.get("sufficient") else 0.3, derived_from=derived)
        return {"note": f"{rec['headline']} ({rec['urgency']})"}
