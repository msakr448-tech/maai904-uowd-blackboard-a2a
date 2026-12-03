"""Simulated student-engagement feed for the academic early-warning scenario.

All students and figures are SYNTHETIC. The EngagementMonitorAgent "reads" learning-analytics snapshots from here
(attendance, average mark, missing assessments, LMS logins): snapshot 0 is the first alert; later snapshots are
returned when another agent requests an update. A custom case can supply its own snapshots from the console form.
"""
from __future__ import annotations

import time

SCENARIOS: dict[str, dict] = {
    "STUDENT-1001": {
        "label": "Disengagement that persists at the next checkpoint",
        "student": {"programme": "Bachelor of Computer Science", "year": 2, "risk_factors": ["first-generation student"],
                    "concerns": []},
        "snapshots": [
            {"attendance_pct": 58, "avg_mark": 44, "missing_assessments": 2, "lms_logins_week": 1,
             "absence_reason": "none", "context": "week 6 early-alert snapshot"},
            {"attendance_pct": 55, "avg_mark": 42, "missing_assessments": 3, "lms_logins_week": 0,
             "absence_reason": "none", "context": "week 7 checkpoint",
             "concerns": ["told the tutor they feel overwhelmed and are thinking of withdrawing"]},
        ],
    },
    "STUDENT-1002": {
        "label": "Competing hypotheses - low attendance during an approved internship week, normal afterwards",
        "student": {"programme": "Bachelor of Business Administration", "year": 3, "risk_factors": [], "concerns": []},
        "snapshots": [
            {"attendance_pct": 62, "avg_mark": 71, "missing_assessments": 0, "lms_logins_week": 2,
             "absence_reason": "approved internship placement week", "context": "week 5 early-alert snapshot"},
            {"attendance_pct": 92, "avg_mark": 72, "missing_assessments": 0, "lms_logins_week": 6,
             "absence_reason": "none", "context": "week 6 checkpoint (after the placement)"},
        ],
    },
    "STUDENT-1003": {
        "label": "On track - no further information needed",
        "student": {"programme": "Master of Business Administration", "year": 1, "risk_factors": [], "concerns": []},
        "snapshots": [
            {"attendance_pct": 94, "avg_mark": 76, "missing_assessments": 0, "lms_logins_week": 7,
             "absence_reason": "none", "context": "routine weekly sync"},
        ],
    },
}


def scenarios() -> list[dict]:
    return [{"student_id": k, "label": v["label"], "student": v["student"], "snapshots": len(v["snapshots"])}
            for k, v in SCENARIOS.items()]


def snapshot(ctx: dict, index: int) -> dict | None:
    """Snapshot `index` for the student (scenario feed or custom), or None when there is no data at all."""
    custom = ctx.get("snapshots")
    seq = custom if custom else (SCENARIOS.get(ctx.get("scenario") or ctx.get("student_id"), {}) or {}).get("snapshots", [])
    if index >= len(seq):
        if not seq:
            return None
        s = dict(seq[-1], context="next checkpoint (no change since the last snapshot)")
    else:
        s = dict(seq[index])
    s.update({"snapshot_index": index, "source": ctx.get("source", "learning-analytics-sim"),
              "taken_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    return s


def excused(s: dict) -> bool:
    return str(s.get("absence_reason") or "none").lower() not in ("", "none")


def alert_flags(s: dict) -> list[str]:
    flags = []
    att, mark = s.get("attendance_pct"), s.get("avg_mark")
    miss, lms = s.get("missing_assessments"), s.get("lms_logins_week")
    if att is not None and att < 75:
        flags.append(f"attendance {att}% (below 75%)")
    if mark is not None and mark < 50:
        flags.append(f"average mark {mark} (below the pass mark)")
    if miss is not None and miss >= 2:
        flags.append(f"{miss} missing assessments")
    if lms is not None and lms < 2:
        flags.append(f"low online-learning activity ({lms} logins this week)")
    return flags
