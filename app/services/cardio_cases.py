"""Opens reference-scenario problems (patient cardiovascular risk) on the Blackboard.

Acts as the `cardio_gateway` principal: it creates the problem and posts the patient context; the
MonitoringAgent then reads the (simulated) wearable feed. No agent is called directly.
"""
from __future__ import annotations

import re

from ..a2a.client import A2AClient, A2AError
from . import sensors

GW = A2AClient(sender="cardio_gateway")


def _bb(action: str, **kw) -> dict:
    kw = {k: v for k, v in kw.items() if v is not None}
    return GW.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))


def _clean_reading(r: dict) -> dict:
    out = {"heart_rate": int(r["heart_rate"]), "blood_pressure": str(r["blood_pressure"]).strip(),
           "ecg_status": "abnormal" if str(r.get("ecg_status", "normal")).lower().startswith("ab") else "normal",
           "activity": str(r.get("activity") or "resting")[:30]}
    if not re.fullmatch(r"\d{2,3}/\d{2,3}", out["blood_pressure"]):
        raise ValueError("blood_pressure must look like 150/95")
    if not 20 <= out["heart_rate"] <= 260:
        raise ValueError("heart_rate out of range")
    if r.get("spo2") not in (None, ""):
        out["spo2"] = int(r["spo2"])
    if r.get("symptoms"):
        out["symptoms"] = [s.strip()[:60] for s in str(r["symptoms"]).split(",") if s.strip()][:5]
    out["context"] = str(r.get("context") or "custom reading")[:80]
    return out


def open_case(patient_id: str | None = None, *, custom: dict | None = None, created_by: str = "console") -> str:
    """Create a cardio problem. `patient_id` selects a scenario; `custom` = {"patient": {...}, "readings": [...]}"""
    if custom:
        readings = [_clean_reading(r) for r in (custom.get("readings") or [])][:4]
        if not readings:
            raise ValueError("at least one reading is required")
        patient = {"age": custom.get("patient", {}).get("age"), "sex": custom.get("patient", {}).get("sex"),
                   "risk_factors": [x.strip() for x in str(custom.get("patient", {}).get("risk_factors") or "").split(",")
                                    if x.strip()][:6], "symptoms": []}
        base, ctx = "PATIENT-CUSTOM", {"patient_id": "PATIENT-CUSTOM", "scenario": None, "readings": readings,
                                       "patient": patient}
        title = f"Custom case: HR {readings[0]['heart_rate']}, BP {readings[0]['blood_pressure']}, ECG {readings[0]['ecg_status']}"
    else:
        sc = sensors.SCENARIOS.get(patient_id or "")
        if not sc:
            raise ValueError(f"unknown scenario '{patient_id}'")
        base, ctx = patient_id, {"patient_id": patient_id, "scenario": patient_id, "patient": sc["patient"]}
        title = f"{patient_id}: {sc['label']}"
    pid, n = base, 1
    while True:
        try:
            _bb("create_problem", problem_id=pid, kind="cardio", title=title, summary=title, audience="clinician",
                metadata={"opened_by": created_by, "simulated": True})
            break
        except A2AError as exc:
            if exc.code != "DUPLICATE" or n > 500:
                raise
            n += 1
            pid = f"{base}-R{n}"
    _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="patient_context",
        data={**ctx, "disclaimer": "Synthetic patient data for a simulated scenario."})
    return pid
