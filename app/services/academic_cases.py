"""Opens academic early-warning problems on the Blackboard.

Acts as the `academic_gateway` principal: it creates the problem and posts the student context; the
EngagementMonitorAgent then reads the (simulated) learning-analytics feed. No agent is called directly.
"""
from __future__ import annotations

from ..a2a.client import A2AClient, A2AError
from . import engagement

GW = A2AClient(sender="academic_gateway")


def _bb(action: str, **kw) -> dict:
    kw = {k: v for k, v in kw.items() if v is not None}
    return GW.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))


def _clean(s: dict) -> dict:
    out = {"attendance_pct": int(s["attendance_pct"]), "avg_mark": int(s["avg_mark"]),
           "missing_assessments": int(s.get("missing_assessments") or 0), "lms_logins_week": int(s.get("lms_logins_week") or 0),
           "absence_reason": str(s.get("absence_reason") or "none")[:60]}
    if not (0 <= out["attendance_pct"] <= 100 and 0 <= out["avg_mark"] <= 100):
        raise ValueError("attendance and average mark must be between 0 and 100")
    if not (0 <= out["missing_assessments"] <= 20 and 0 <= out["lms_logins_week"] <= 100):
        raise ValueError("missing assessments or LMS logins out of range")
    if s.get("concerns"):
        out["concerns"] = [c.strip()[:80] for c in str(s["concerns"]).split(",") if c.strip()][:5]
    out["context"] = str(s.get("context") or "custom snapshot")[:80]
    return out


def open_case(student_id: str | None = None, *, custom: dict | None = None, created_by: str = "console") -> str:
    """Create an academic problem. `student_id` selects a scenario; `custom` = {"student": {...}, "snapshots": [...]}"""
    if custom:
        snaps = [_clean(s) for s in (custom.get("snapshots") or [])][:4]
        if not snaps:
            raise ValueError("at least one snapshot is required")
        st = custom.get("student") or {}
        student = {"programme": st.get("programme"), "year": st.get("year"), "concerns": [],
                   "risk_factors": [x.strip() for x in str(st.get("risk_factors") or "").split(",") if x.strip()][:6]}
        base, ctx = "STUDENT-CUSTOM", {"student_id": "STUDENT-CUSTOM", "scenario": None, "snapshots": snaps, "student": student}
        s0 = snaps[0]
        title = f"Custom case: attendance {s0['attendance_pct']}%, average mark {s0['avg_mark']}, {s0['missing_assessments']} missing"
    else:
        sc = engagement.SCENARIOS.get(student_id or "")
        if not sc:
            raise ValueError(f"unknown scenario '{student_id}'")
        base, ctx = student_id, {"student_id": student_id, "scenario": student_id, "student": sc["student"]}
        title = f"{student_id}: {sc['label']}"
    pid, n = base, 1
    while True:
        try:
            _bb("create_problem", problem_id=pid, kind="academic", title=title, summary=title, audience="academic advisor",
                metadata={"opened_by": created_by, "simulated": True})
            break
        except A2AError as exc:
            if exc.code != "DUPLICATE" or n > 500:
                raise
            n += 1
            pid = f"{base}-R{n}"
    _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="student_context",
        data={**ctx, "disclaimer": "Synthetic student data for a simulated scenario."})
    return pid
