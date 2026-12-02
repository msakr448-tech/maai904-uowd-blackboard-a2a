"""Simulated wearable sensor feed for the reference scenario of the brief (patient cardiovascular risk).

All patients and readings are SYNTHETIC. The MonitoringAgent "reads wearable sensor data" from here: reading 0
is the initial observation, later readings are returned when another agent requests a repeat measurement.
A custom case can supply its own readings (from the console form) inside the problem's patient context.
"""
from __future__ import annotations

import time

SCENARIOS: dict[str, dict] = {
    "PATIENT-1001": {
        "label": "Reference case from the brief - abnormal vitals that persist at rest",
        "patient": {"age": 58, "sex": "male", "risk_factors": ["hypertension"], "symptoms": []},
        "readings": [
            {"heart_rate": 145, "blood_pressure": "150/95", "ecg_status": "abnormal", "spo2": 95, "activity": "resting",
             "context": "initial wearable alert"},
            {"heart_rate": 138, "blood_pressure": "152/96", "ecg_status": "abnormal", "spo2": 95, "activity": "resting",
             "context": "repeat after 5 minutes seated rest", "symptoms": ["chest discomfort"]},
        ],
    },
    "PATIENT-1002": {
        "label": "Competing hypotheses - high heart rate measured while running, normal at rest",
        "patient": {"age": 34, "sex": "female", "risk_factors": [], "symptoms": []},
        "readings": [
            {"heart_rate": 132, "blood_pressure": "142/84", "ecg_status": "normal", "spo2": 97, "activity": "running",
             "context": "wearable alert during a run"},
            {"heart_rate": 78, "blood_pressure": "122/78", "ecg_status": "normal", "spo2": 98, "activity": "resting",
             "context": "repeat after 10 minutes rest"},
        ],
    },
    "PATIENT-1003": {
        "label": "Normal observations - no further information needed",
        "patient": {"age": 45, "sex": "male", "risk_factors": [], "symptoms": []},
        "readings": [
            {"heart_rate": 72, "blood_pressure": "118/76", "ecg_status": "normal", "spo2": 98, "activity": "resting",
             "context": "routine sync"},
        ],
    },
}


def scenarios() -> list[dict]:
    return [{"patient_id": k, "label": v["label"], "patient": v["patient"], "readings": len(v["readings"])}
            for k, v in SCENARIOS.items()]


def reading(patient_ctx: dict, index: int) -> dict | None:
    """Return reading `index` for the patient (scenario feed or custom readings), or None when the device has no more."""
    custom = patient_ctx.get("readings")
    seq = custom if custom else (SCENARIOS.get(patient_ctx.get("scenario") or patient_ctx.get("patient_id"), {}) or {}).get("readings", [])
    if index >= len(seq):
        if seq:  # a real device would take a new measurement; the simulation re-reads the last steady-state value
            r = dict(seq[-1], context="repeat measurement (device returned steady-state value)")
        else:
            return None
    else:
        r = dict(seq[index])
    r.update({"reading_index": index, "device": patient_ctx.get("device", "wearable-sim-01"),
              "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return r


def parse_bp(bp: str | None) -> tuple[int | None, int | None]:
    try:
        s, d = str(bp).split("/")
        return int(s), int(d)
    except Exception:
        return None, None


def abnormal_flags(r: dict) -> list[str]:
    flags = []
    hr = r.get("heart_rate")
    sbp, dbp = parse_bp(r.get("blood_pressure"))
    if hr is not None and hr > 100:
        flags.append(f"tachycardia {hr} bpm")
    if hr is not None and hr < 50:
        flags.append(f"bradycardia {hr} bpm")
    if (sbp or 0) >= 140 or (dbp or 0) >= 90:
        flags.append(f"blood pressure {r.get('blood_pressure')} mmHg")
    if str(r.get("ecg_status", "")).lower() == "abnormal":
        flags.append("abnormal ECG")
    if r.get("spo2") is not None and r["spo2"] <= 93:
        flags.append(f"SpO2 {r['spo2']}%")
    return flags
