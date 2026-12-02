"""Reference scenario of the brief: patient cardiovascular risk assessment (sections 1, 4 and 7 of Project idea 2).

    MonitoringAgent        reads wearable sensor data -> observation "vitals"; publishes cardio.vitals.abnormal
                           (Pub/Sub); provides "vitals_repeat" when another agent asks for more observations
    RiskAssessmentAgent    reads observations -> hypothesis "risk_hypothesis" (early-warning style scoring)
    MedicalKnowledgeAgent  retrieves relevant guidance -> knowledge "clinical_knowledge"; also serves direct A2A
                           "analyze" requests (criteria evaluation) from other agents
    DiagnosisAgent         woken by the Pub/Sub event (or scheduled by the controller), DELEGATES analysis to the
                           MedicalKnowledgeAgent over A2A, writes the combined assessment; when the information is
                           insufficient it REQUESTS further observations and later RECONSIDERS (new version)
    RecommendationAgent    proposes next steps for clinician review -> solution "recommendation"
    Controller             checks the completion criteria (app/blackboard/domains.py: CARDIO) and closes the problem

All data is synthetic. Outputs are decision support for a qualified clinician, never a diagnosis.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TypedDict

import yaml

from ..config import settings
from ..services import sensors
from .base import KnowledgeSource, skill
from .frameworks.graph import BACKEND as GRAPH_BACKEND
from .frameworks.graph import END, new_graph

log = logging.getLogger("agents.cardio")
DISCLAIMER = "Simulated decision support for review by a qualified clinician - not a diagnosis or medical advice."
RED_FLAGS = ("chest", "pain", "pressure", "breath", "faint", "syncope", "dizz", "confus")


def news2_partial(r: dict) -> tuple[int, dict]:
    """Partial NEWS2 from the parameters a wearable provides (heart rate, systolic BP, SpO2)."""
    comp = {}
    hr = r.get("heart_rate")
    if hr is not None:
        comp["heart_rate"] = 3 if hr <= 40 or hr >= 131 else 2 if hr >= 111 else 1 if (hr >= 91 or hr <= 50) else 0
    sbp, _ = sensors.parse_bp(r.get("blood_pressure"))
    if sbp is not None:
        comp["systolic_bp"] = 3 if sbp <= 90 or sbp >= 220 else 2 if sbp <= 100 else 1 if sbp <= 110 else 0
    sp = r.get("spo2")
    if sp is not None:
        comp["spo2"] = 3 if sp <= 91 else 2 if sp <= 93 else 1 if sp <= 95 else 0
    return sum(comp.values()), comp


def measures(readings: list[dict], patient: dict) -> dict:
    r = readings[-1]
    sbp, dbp = sensors.parse_bp(r.get("blood_pressure"))
    news, _ = news2_partial(r)
    symptoms = [s for x in readings for s in (x.get("symptoms") or [])] + list(patient.get("symptoms") or [])
    return {"heart_rate": r.get("heart_rate"), "systolic_bp": sbp, "diastolic_bp": dbp,
            "ecg_abnormal": str(r.get("ecg_status", "")).lower() == "abnormal", "spo2": r.get("spo2"), "news2": news,
            "active": str(readings[0].get("activity", "resting")).lower() not in ("resting", "rest", "seated"),
            "red_flag_symptoms": any(k in s.lower() for s in symptoms for k in RED_FLAGS),
            "risk_factor_count": len(patient.get("risk_factors") or []), "symptoms": symptoms,
            "readings": len(readings)}


class DiagnosisState(TypedDict, total=False):
    """State carried through the DiagnosisAgent's LangGraph workflow (every key must be declared for LangGraph)."""
    pid: str
    epoch: int
    readings: list
    ids: list
    patient: dict
    findings: dict
    derived: list
    first_flags: list
    last_flags: list
    decision: str
    note: str
    path: list


class _CardioKS(KnowledgeSource):
    domains = ("cardio",)

    def readings(self, pid: str) -> tuple[list[dict], list[str]]:
        rows = [e for e in self.read(pid, ktype="observation") if e["topic"] in ("vitals", "vitals_repeat")]
        rows.sort(key=lambda e: e["data"].get("reading_index", 0))
        return [e["data"] for e in rows], [e["entry_id"] for e in rows]

    def patient(self, pid: str) -> dict:
        """Patient profile from the context, enriched by the (optional, remote Node.js) PatientHistoryAgent."""
        p = dict((self.data(pid, "patient_context") or {}).get("patient", {}))
        hist = self.data(pid, "patient_history")
        if hist:
            p["risk_factors"] = list(dict.fromkeys(list(p.get("risk_factors") or []) + [c.split(" (")[0] for c in hist.get("conditions", [])]
                                                   + (["family history of premature CVD"] if "infarction" in str(hist.get("family_history", "")) else [])))
            p["history"] = {k: hist.get(k) for k in ("conditions", "medications", "prior_ecg", "smoking", "family_history")}
        return p


# =============================================================================================== monitoring
class MonitoringAgent(_CardioKS):
    name = "MonitoringAgent"
    description = "Reads wearable sensor data and contributes heart-rate, blood-pressure and ECG observations."
    role = "observation"
    priority = 10
    trigger = {"requires": ["patient_context"], "absent": ["vitals"], "epoch_scoped": False}
    provides = ["vitals_repeat"]
    skills = [skill("observe", "Observe vitals", "Read the wearable feed and write observations", ["monitoring", "sensors"]),
              skill("repeat", "Repeat measurement", "Take a further reading when another agent requests it", ["monitoring"])]
    uses_models = ["simulated wearable feed (app/services/sensors.py)", "threshold rules for abnormal-event detection"]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx_e = self.latest(pid, "patient_context")
        r = sensors.reading(ctx_e["data"], 0)
        if not r:
            return {"note": "no sensor data available for this patient"}
        e = self.write(pid, "observation", "vitals", r, 0.95, derived_from=[ctx_e["entry_id"]])
        flags = sensors.abnormal_flags(r)
        if flags:  # Pub/Sub: announce the abnormal event; the publisher does not know who reacts
            self.publish("cardio.vitals.abnormal", {"problem_id": pid, "entry_id": e["entry_id"], "flags": flags,
                                                    "epoch": epoch, "patient_id": ctx_e["data"].get("patient_id")})
        return {"note": f"HR {r['heart_rate']}, BP {r['blood_pressure']}, ECG {r['ecg_status']}"
                        + (f" -> published cardio.vitals.abnormal ({', '.join(flags)})" if flags else "")}

    def fulfil(self, pid: str, epoch: int, act: dict) -> dict:
        ctx = self.data(pid, "patient_context")
        have, _ = self.readings(pid)
        r = sensors.reading(ctx, len(have))
        if not r:
            return {"note": "device has no further readings"}
        r["requested_by"] = act.get("request_id")
        self.write(pid, "observation", "vitals_repeat", r, 0.95)
        return {"note": f"repeat reading #{r['reading_index']}: HR {r['heart_rate']}, BP {r['blood_pressure']}, "
                        f"ECG {r['ecg_status']} ({r.get('context')})"}


# =============================================================================================== risk
class RiskAssessmentAgent(_CardioKS):
    name = "RiskAssessmentAgent"
    description = "Reads the observations and proposes a preliminary risk hypothesis (early-warning style scoring)."
    role = "hypothesis"
    priority = 20
    trigger = {"requires": ["vitals"], "absent": ["risk_hypothesis"], "epoch_scoped": True}
    skills = [skill("assess_risk", "Assess risk", "Partial NEWS2 + blood-pressure category + ECG flag", ["risk"])]
    uses_models = ["partial NEWS2 (HR, SBP, SpO2)", "ACC/AHA BP category", "rule-based risk banding"]

    def activate(self, pid: str, epoch: int) -> dict:
        readings, ids = self.readings(pid)
        if not readings:
            return {"note": "no observations"}
        r = readings[-1]
        news, comp = news2_partial(r)
        m = measures(readings, self.patient(pid))
        flags = sensors.abnormal_flags(r)
        if news >= 7 or (m["systolic_bp"] or 0) > 180 or (m["red_flag_symptoms"] and flags):
            level = "high"
        elif news >= 5 or 3 in comp.values() or (m["ecg_abnormal"] and flags and len(flags) > 1):
            level = "elevated"
        elif flags:
            level = "moderate"
        else:
            level = "low"
        raised = level != "low"
        statements = (["Possible cardiovascular abnormality", "Further clinical evaluation required"] if raised
                      else ["No cardiovascular abnormality suggested by current observations"])
        data = {"summary": statements[0], "statements": statements, "risk_level": level, "news2_partial": news,
                "components": comp, "flags": flags, "based_on": f"reading #{r.get('reading_index', 0)}"
                + (" (repeat)" if len(readings) > 1 else " (single reading)"),
                "claim": {"key": "cardio.cardiovascular_risk", "value": "raised" if raised else "not raised"}}
        self.revise(pid, "hypothesis", "risk_hypothesis", data, 0.6 if len(readings) == 1 else 0.8, derived_from=ids,
                    rationale=f"reconsidered with {len(readings)} readings" if epoch else None)
        return {"note": f"risk={level} (partial NEWS2 {news})"}


# =============================================================================================== medical knowledge
class MedicalKnowledgeAgent(_CardioKS):
    name = "MedicalKnowledgeAgent"
    description = ("Contributes relevant clinical guidance and assessment criteria; serves direct A2A 'analyze' requests "
                   "that evaluate observations against those criteria.")
    role = "knowledge"
    priority = 30
    trigger = {"requires": ["risk_hypothesis"], "absent": ["clinical_knowledge"], "epoch_scoped": True}
    skills = [skill("guidance", "Clinical guidance", "Retrieve relevant guideline summaries", ["knowledge", "retrieval"]),
              skill("analyze", "Analyze observations", "Evaluate readings against guideline criteria (A2A delegation)",
                    ["a2a", "analysis"])]
    uses_models = ["TF-IDF retrieval over curated guideline summaries", "criteria evaluation"]

    def __init__(self) -> None:
        super().__init__()
        self.guidelines = yaml.safe_load(Path(settings.curated_dir / "cardio_guidelines.yaml").read_text(encoding="utf-8"))
        from sklearn.feature_extraction.text import TfidfVectorizer
        self._vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2))
        self._mat = self._vec.fit_transform([f"{g['title']} {g['text']} {' '.join(g.get('tags', []))}" for g in self.guidelines])

    @staticmethod
    def _holds(c: dict, m: dict) -> bool:
        v = m.get(c["measure"])
        if v is None:
            return False
        op, t = c["op"], c["value"]
        if isinstance(v, bool) or isinstance(t, bool):
            return op == "==" and v == t
        return {">": v > t, ">=": v >= t, "<": v < t, "<=": v <= t, "==": v == t}[op]

    def analyze(self, readings: list[dict], patient: dict, focus: str = "") -> dict:
        m = measures(readings, patient)
        query = " ".join(sensors.abnormal_flags(readings[-1]) + [focus] + m["symptoms"]
                         + (["single reading confirmation repeat"] if len(readings) == 1 else ["persistent at rest"])
                         + (["exercise activity"] if m["active"] else []))
        from sklearn.metrics.pairwise import cosine_similarity
        sims = cosine_similarity(self._vec.transform([query or "cardiovascular risk"]), self._mat)[0]
        out = []
        for g, s in zip(self.guidelines, sims):
            matched = [c["label"] for c in g.get("criteria", []) if self._holds(c, m)]
            if matched or s >= 0.12:
                out.append({"id": g["id"], "title": g["title"], "source": g["source"], "summary": " ".join(g["text"].split()),
                            "matched_criteria": matched, "relevance": round(float(s) + 0.3 * len(matched), 3)})
        out.sort(key=lambda x: -x["relevance"])
        return {"guidelines": out[:6], "measures": m,
                "assessment_criteria": [c for g in out[:6] for c in g["matched_criteria"]],
                "contributing_factors": patient.get("risk_factors") or [], "disclaimer": DISCLAIMER,
                "method": "tfidf_retrieval+criteria_evaluation"}

    def activate(self, pid: str, epoch: int) -> dict:
        readings, ids = self.readings(pid)
        hyp = self.latest(pid, "risk_hypothesis")
        res = self.analyze(readings, self.patient(pid), " ".join((hyp or {}).get("data", {}).get("statements", [])))
        self.revise(pid, "knowledge", "clinical_knowledge", res, 0.9,
                    derived_from=ids + ([hyp["entry_id"]] if hyp else []))
        return {"note": f"{len(res['guidelines'])} guidance items; criteria met: {len(res['assessment_criteria'])}"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action != "analyze":
            return super().serve(action, data, context_id)
        pid = data.get("problem_id") or context_id
        readings = data.get("readings") or self.readings(pid)[0]
        return self.analyze(readings, data.get("patient") or self.patient(pid), data.get("focus", ""))


# =============================================================================================== diagnosis
class DiagnosisAgent(_CardioKS):
    name = "DiagnosisAgent"
    description = ("Develops the diagnostic assessment. Woken directly by the cardio.vitals.abnormal event; delegates "
                   "criteria analysis to the MedicalKnowledgeAgent over A2A; requests further observations when the "
                   "information is insufficient and reconsiders its hypothesis when they arrive.")
    role = "analysis"
    priority = 40
    trigger = {"requires": ["vitals", "risk_hypothesis", "clinical_knowledge"], "absent": ["diagnostic_assessment"],
               "epoch_scoped": True}
    subscribes = ["cardio.vitals.abnormal"]
    skills = [skill("diagnose", "Diagnostic assessment", "Combine observations, hypotheses and knowledge", ["diagnosis"])]
    uses_models = ["LangGraph state graph: load -> delegate -> assess -> request_more | conclude",
                   "A2A delegation to MedicalKnowledgeAgent", "llm narrative (optional)"]

    def on_event(self, topic: str, payload: dict) -> dict | None:
        return {"epoch": payload.get("epoch", 0)} if topic == "cardio.vitals.abnormal" else None

    framework = "LangGraph"

    # ---- the reasoning workflow is a LangGraph state graph:
    #      load -> delegate -> assess -> (insufficient) request_more | (sufficient) conclude
    def _graph(self):
        if getattr(self, "_compiled", None) is None:
            g = new_graph(DiagnosisState)
            g.add_node("load", self._n_load)
            g.add_node("delegate", self._n_delegate)
            g.add_node("assess", self._n_assess)
            g.add_node("request_more", self._n_request_more)
            g.add_node("conclude", self._n_conclude)
            g.set_entry_point("load")
            g.add_conditional_edges("load", lambda s: "stop" if not s.get("readings") else "go",
                                    {"stop": END, "go": "delegate"})
            g.add_edge("delegate", "assess")
            g.add_conditional_edges("assess", lambda s: s["decision"],
                                    {"insufficient": "request_more", "sufficient": "conclude"})
            g.add_edge("request_more", END)
            g.add_edge("conclude", END)
            self._compiled = g.compile()
        return self._compiled

    def activate(self, pid: str, epoch: int) -> dict:
        out = self._graph().invoke({"pid": pid, "epoch": epoch, "path": []})
        return {"note": out.get("note") or "no observations yet", "reasoning_graph": {"framework": GRAPH_BACKEND,
                                                                                        "path": out.get("path", [])}}

    @staticmethod
    def _step(state: dict, name: str) -> list:
        return list(state.get("path") or []) + [name]

    def _n_load(self, s: dict) -> dict:
        readings, ids = self.readings(s["pid"])
        return {"readings": readings, "ids": ids, "patient": self.patient(s["pid"]) if readings else {},
                "path": self._step(s, "load")}

    def _n_delegate(self, s: dict) -> dict:
        pid = s["pid"]
        # hybrid design, step 3: delegate a specific analysis task to the Medical Knowledge agent over direct A2A
        findings = self.delegate("MedicalKnowledgeAgent", {"action": "analyze", "problem_id": pid, "readings": s["readings"],
                                                           "patient": s["patient"], "focus": "diagnostic assessment"}, pid)
        kb, risk = self.latest(pid, "clinical_knowledge"), self.latest(pid, "risk_hypothesis")
        return {"findings": findings, "derived": s["ids"] + [e["entry_id"] for e in (kb, risk) if e],
                "path": self._step(s, "delegate")}

    def _n_assess(self, s: dict) -> dict:
        readings = s["readings"]
        first, last = sensors.abnormal_flags(readings[0]), sensors.abnormal_flags(readings[-1])
        decision = "insufficient" if first and len(readings) == 1 else "sufficient"
        return {"first_flags": first, "last_flags": last, "decision": decision, "path": self._step(s, "assess")}

    def _trace(self, s: dict, name: str) -> dict:
        return {"framework": GRAPH_BACKEND, "path": self._step(s, name)}

    def _n_request_more(self, s: dict) -> dict:
        # insufficient: one abnormal reading cannot be interpreted - ask the society for more observations
        pid, findings, derived = s["pid"], s["findings"], s["derived"]
        exertional = findings["measures"]["active"]
        hyp = {"summary": ("Exertional (physiological) tachycardia is a plausible explanation" if exertional
                           else "Possible cardiovascular abnormality - awaiting confirmation"),
               "reasoning": "reading captured during activity" if exertional else "abnormal values at rest",
               "claim": {"key": "cardio.cardiovascular_risk", "value": "not raised" if exertional else "raised"}}
        self.revise(pid, "hypothesis", "diagnostic_hypothesis", hyp, 0.5, derived_from=derived)
        assessment = {"sufficient": False, "status": "provisional", "headline": "Provisional - insufficient information",
                      "statements": ["A single abnormal reading is not sufficient for an assessment",
                                     "Repeat measurement after rest requested"],
                      "findings": s["first_flags"], "criteria_met": findings["assessment_criteria"],
                      "missing": ["repeat measurement at rest"],
                      "guidance_used": [g["id"] for g in findings["guidelines"]], "disclaimer": DISCLAIMER,
                      "reasoning_graph": self._trace(s, "request_more")}
        self.revise(pid, "analysis", "diagnostic_assessment", assessment, 0.4, derived_from=derived)
        open_req = [r for r in self.read(pid, "request:vitals_repeat", "request") if r["status"] in ("open", "in_progress")]
        if not open_req:
            self.request(pid, "vitals_repeat", "single abnormal reading - a repeat measurement after rest is needed to "
                         "confirm or exclude a persistent abnormality", target="MonitoringAgent", derived_from=derived)
        return {"path": self._step(s, "request_more"),
                "note": "insufficient information -> requested repeat observations"
                        + (" (exertional alternative hypothesis proposed)" if exertional else "")}

    def _n_conclude(self, s: dict) -> dict:
        pid, findings, derived, readings = s["pid"], s["findings"], s["derived"], s["readings"]
        m, first_flags, last_flags = findings["measures"], s["first_flags"], s["last_flags"]
        if first_flags and last_flags:
            assessment = {"sufficient": True, "status": "confirmed", "risk": "raised",
                          "headline": "Potential cardiovascular risk identified",
                          "statements": ["Abnormal findings persist on repeat measurement",
                                         "Requires professional clinical review"],
                          "findings": last_flags, "red_flags": m["symptoms"] if m["red_flag_symptoms"] else []}
            claim = "raised"
        elif first_flags:
            assessment = {"sufficient": True, "status": "resolved_at_rest", "risk": "not raised",
                          "headline": "Abnormal values resolved at rest",
                          "statements": ["Consistent with a transient, exertional change",
                                         "No persistent cardiovascular abnormality in current observations"],
                          "findings": [f"initial: {', '.join(first_flags)}", "repeat: within expected range"]}
            claim = "not raised"
        else:
            assessment = {"sufficient": True, "status": "no_abnormality", "risk": "not raised",
                          "headline": "No abnormality detected in current observations",
                          "statements": ["Observations within expected ranges"], "findings": []}
            claim = "not raised"
        if s["patient"].get("history"):
            assessment["history_considered"] = s["patient"]["history"]
        assessment.update({"criteria_met": findings["assessment_criteria"],
                           "guidance_used": [g["id"] for g in findings["guidelines"]],
                           "readings_considered": len(readings), "news2_partial": m["news2"], "disclaimer": DISCLAIMER,
                           "delegated_to": "MedicalKnowledgeAgent (A2A analyze)", "reasoning_graph": self._trace(s, "conclude")})
        narrative = self.think("You write a two-sentence clinical decision-support summary for a clinician. Use only the "
                               "facts given. Do not diagnose; say the findings require clinician review if risk is raised.",
                               str({k: assessment[k] for k in ("headline", "statements", "findings", "criteria_met")}),
                               max_tokens=120, problem_id=pid)
        if narrative:
            assessment["narrative_llm"] = narrative.strip()
        self.revise(pid, "hypothesis", "diagnostic_hypothesis",
                    {"summary": assessment["headline"], "reasoning": "; ".join(assessment["statements"]),
                     "claim": {"key": "cardio.cardiovascular_risk", "value": claim}}, 0.85, derived_from=derived,
                    rationale="reconsidered after repeat observations" if len(readings) > 1 else None)
        self.revise(pid, "analysis", "diagnostic_assessment", assessment, 0.85, derived_from=derived,
                    rationale="reconsidered with repeat observations" if len(readings) > 1 else None)
        return {"path": self._step(s, "conclude"), "note": f"{assessment['status']}: {assessment['headline']}"}


# =============================================================================================== recommendation
class RecommendationAgent(_CardioKS):
    name = "RecommendationAgent"
    description = "Reads the findings and proposes an appropriate response for clinician review."
    role = "solution"
    priority = 50
    trigger = {"requires": ["diagnostic_assessment"], "absent": ["recommendation"], "epoch_scoped": True,
               "no_open_requests": True, "contains": {"topic": "diagnostic_assessment", "path": "sufficient", "value": True}}
    skills = [skill("recommend", "Recommend next steps", "Escalation and follow-up proposal", ["recommendation"])]
    uses_models = ["escalation policy rules"]

    def activate(self, pid: str, epoch: int) -> dict:
        a_e = self.latest(pid, "diagnostic_assessment")
        a = (a_e or {}).get("data") or {}
        derived = [a_e["entry_id"]] if a_e else []
        if not a.get("sufficient"):
            rec = {"headline": "Insufficient information for an automated assessment",
                   "actions": ["Refer the case to a clinician for manual review"], "urgency": "clinician review",
                   "escalate_to_clinician": True, "problem_status": "needs_human"}
        elif a.get("risk") == "raised":
            emergency = bool(a.get("red_flags")) or (a.get("news2_partial") or 0) >= 7
            actions = (["Advise the patient to contact emergency medical services now (red-flag symptom reported)"]
                       if emergency else [])
            actions += ["Escalate to healthcare professional", "Review patient measurements and symptoms",
                        "Clinician to consider a 12-lead ECG and repeat blood-pressure assessment"]
            rec = {"headline": "Escalate to a healthcare professional", "actions": actions,
                   "urgency": "emergency" if emergency else "same-day clinical review",
                   "escalate_to_clinician": True, "problem_status": "solved"}
        else:
            rec = {"headline": "No escalation needed on current observations",
                   "actions": ["Continue routine monitoring", "Re-check and seek review if symptoms develop"],
                   "urgency": "routine", "escalate_to_clinician": False, "problem_status": "solved"}
        rec.update({"based_on": a.get("headline"), "for_review_by": "qualified clinician", "disclaimer": DISCLAIMER,
                    "decision": {"kind": "recommendation", "urgency": rec["urgency"]}})
        self.revise(pid, "solution", "recommendation", rec, 0.8 if a.get("sufficient") else 0.3, derived_from=derived)
        return {"note": f"{rec['headline']} ({rec['urgency']})"}
