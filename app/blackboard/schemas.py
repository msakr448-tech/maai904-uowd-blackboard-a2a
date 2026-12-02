"""Request schemas for every Blackboard operation (validated with pydantic; unknown fields are rejected).

These are application-defined operations carried in an A2A DataPart, as recommended by the brief:
    {"action": "write_blackboard", "problem_id": "PATIENT-1001", "knowledge_type": "observation",
     "source_agent": "MonitoringAgent", "data": {"heart_rate": 145, "blood_pressure": "150/95", "ecg_status": "abnormal"}}
The JSON Schema of each operation is published in the Blackboard's Agent Card (x-blackboard.operations).
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

ID = r"^[A-Za-z0-9_.:\-]{2,80}$"


class Op(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    source_agent: Optional[str] = Field(None, description="Optional; when present it must equal the authenticated caller")


class CreateProblem(Op):
    problem_id: Optional[str] = Field(None, pattern=ID)
    kind: str = Field("inquiry", pattern=r"^[a-z_]{3,30}$")
    title: str = Field("", max_length=200)
    summary: str = Field("", max_length=2000)
    audience: str = Field("visitor", max_length=30)
    owner_user_id: Optional[int] = None
    session_id: Optional[str] = Field(None, max_length=120)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ListProblems(Op):
    kind: Optional[str] = None
    status: Optional[str] = None
    owner_user_id: Optional[int] = None
    limit: int = Field(60, ge=1, le=500)


class ReadBlackboard(Op):
    problem_id: str = Field(..., pattern=ID)
    knowledge_type: Optional[str] = None
    topic: Optional[str] = Field(None, max_length=80)
    author: Optional[str] = Field(None, description="filter by contributing agent")
    status: Optional[str] = None
    epoch: Optional[int] = Field(None, ge=0)
    include_history: bool = False


class WriteBlackboard(Op):
    problem_id: str = Field(..., pattern=ID)
    knowledge_type: str
    data: dict[str, Any]
    topic: Optional[str] = Field(None, max_length=80)
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    derived_from: list[str] = Field(default_factory=list, max_length=50)
    epoch: Optional[int] = Field(None, ge=0)
    sensitivity: Literal["public", "restricted"] = "public"
    context: dict[str, Any] = Field(default_factory=dict)
    competes_with: list[str] = Field(default_factory=list, max_length=10)
    status: Optional[str] = None


class UpdateKnowledge(Op):
    entry_id: str = Field(..., pattern=ID)
    expected_version: int = Field(..., ge=1, description="optimistic lock: the version you last read")
    problem_id: Optional[str] = Field(None, pattern=ID)
    data: Optional[dict[str, Any]] = None
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    status: Optional[str] = None
    rationale: Optional[str] = Field(None, max_length=1000)
    derived_from: Optional[list[str]] = None
    context: dict[str, Any] = Field(default_factory=dict)


class GetHypotheses(Op):
    problem_id: str = Field(..., pattern=ID)
    topic: Optional[str] = None
    include_rejected: bool = True


class GetSolutions(Op):
    problem_id: str = Field(..., pattern=ID)
    topic: Optional[str] = None
    final_only: bool = False


class GetProblemStatus(Op):
    problem_id: str = Field(..., pattern=ID)


class GetHistory(Op):
    entry_id: str = Field(..., pattern=ID)
    problem_id: Optional[str] = Field(None, pattern=ID)


class GetConflicts(Op):
    problem_id: str = Field(..., pattern=ID)
    status: Optional[str] = None


class ResolveConflict(Op):
    problem_id: str = Field(..., pattern=ID)
    conflict_id: str = Field(..., pattern=ID)
    decision: Literal["accept", "escalate", "dismiss"]
    winner_entry_id: Optional[str] = None
    rationale: str = Field(..., min_length=3, max_length=1000)


class SetProblemStatus(Op):
    problem_id: str = Field(..., pattern=ID)
    status: str
    cycles: Optional[int] = Field(None, ge=0)
    epoch: Optional[int] = Field(None, ge=0)
    completion: Optional[dict[str, Any]] = None


class ClaimActivation(Op):
    problem_id: str = Field(..., pattern=ID)
    key: str = Field(..., min_length=2, max_length=200)


class GetSnapshot(Op):
    problem_id: str = Field(..., pattern=ID)


OPERATIONS: dict[str, tuple[type[Op], str]] = {
    # the six operations named in the brief
    "read_blackboard": (ReadBlackboard, "Retrieve the current shared knowledge (filters: type, topic, author, epoch)"),
    "write_blackboard": (WriteBlackboard, "Add a new observation, hypothesis, knowledge item, analysis, solution or request"),
    "update_knowledge": (UpdateKnowledge, "Create a new version of an entry, or accept/reject/retract it (optimistic locking)"),
    "get_hypotheses": (GetHypotheses, "Retrieve proposed hypotheses, grouped by competing claims"),
    "get_solutions": (GetSolutions, "Retrieve proposed solutions and the final solution"),
    "get_problem_status": (GetProblemStatus, "Check the current problem-solving status"),
    # supporting operations
    "create_problem": (CreateProblem, "Open a new problem on the Blackboard"),
    "list_problems": (ListProblems, "List problems visible to the caller"),
    "get_history": (GetHistory, "Full version history of one contribution"),
    "get_conflicts": (GetConflicts, "Competing contributions and how they were resolved"),
    "resolve_conflict": (ResolveConflict, "Arbiter decision on a conflict (accept one, escalate, dismiss)"),
    "set_problem_status": (SetProblemStatus, "Controller: change the problem lifecycle status"),
    "claim_activation": (ClaimActivation, "Mutual exclusion: claim a unit of work so it runs once"),
    "get_snapshot": (GetSnapshot, "Everything about a problem (entries incl. history, conflicts, audit)"),
}
