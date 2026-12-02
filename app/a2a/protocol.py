"""Spec-shaped implementation of the Agent2Agent (A2A) protocol, JSON-RPC 2.0 binding.

Methods implemented
  * message/send   -> returns a Task. `params.configuration.blocking` (default true) selects synchronous
                      execution or immediate return of a `submitted` task that runs in the background.
  * tasks/get      -> current state of a task (persisted, survives the in-memory cache)
  * tasks/cancel   -> cancels a submitted task; cooperative cancellation for a working task
  * Agent Card     -> GET /a2a/<agent>/.well-known/agent-card.json

Payloads travel as `DataPart`s ({"kind": "data", "data": {...}}), so the Blackboard operations of
"Project idea 2" (read_blackboard, write_blackboard, ...) are plain structured data exactly as in the brief.
Task states follow the A2A lifecycle: submitted -> working -> completed | failed | canceled | input-required.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = "0.3.0"
TERMINAL_STATES = {"completed", "failed", "canceled", "rejected", "input-required"}


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:12]}"


def iso(ts: float | None = None) -> str:
    ts = time.time() if ts is None else ts
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + f".{int((ts % 1) * 1000):03d}Z"


@dataclass
class Skill:
    id: str
    name: str
    description: str
    tags: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "description": self.description,
                "tags": self.tags, "examples": self.examples}


def agent_card(name: str, description: str, url: str, skills: list[Skill], *, version: str = "1.0.0",
               streaming: bool = False, extra: dict | None = None) -> dict:
    from .auth import SECURITY_SCHEMES
    card = {
        "protocolVersion": PROTOCOL_VERSION,
        "name": name,
        "description": description,
        "url": url,
        "preferredTransport": "JSONRPC",
        "version": version,
        "provider": {"organization": "UOWD MAAI904 Blackboard-on-A2A project"},
        "capabilities": {"streaming": streaming, "pushNotifications": False, "stateTransitionHistory": True},
        "securitySchemes": SECURITY_SCHEMES,
        "security": [{"agentToken": []}],
        "defaultInputModes": ["application/json", "text/plain"],
        "defaultOutputModes": ["application/json"],
        "skills": [s.to_dict() for s in skills],
    }
    if extra:
        card.update(extra)
    return card


def data_message(data: dict, *, role: str = "user", context_id: str | None = None,
                 sender: str | None = None, auth_token: str | None = None) -> dict:
    msg = {"kind": "message", "messageId": new_id("msg-"), "role": role, "parts": [{"kind": "data", "data": data}]}
    if context_id:
        msg["contextId"] = context_id
    if sender:
        msg["metadata"] = {"sender": sender}
        if auth_token:
            msg["metadata"]["auth"] = auth_token
    return msg


def rpc_request(method: str, params: dict, req_id: str | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": req_id or new_id("rpc-"), "method": method, "params": params}


def rpc_result(req_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict:
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def task(context_id: str, state: str, result: dict | None = None, *, task_id: str | None = None,
         message: str | None = None, history: list | None = None, metadata: dict | None = None) -> dict:
    t = {
        "kind": "task",
        "id": task_id or new_id("task-"),
        "contextId": context_id,
        "status": {"state": state, "timestamp": iso()},
        "artifacts": [],
        "history": history or [],
        "metadata": metadata or {},
    }
    if message:
        t["status"]["message"] = {"kind": "message", "role": "agent", "messageId": new_id("msg-"),
                                  "parts": [{"kind": "text", "text": message}]}
    if result is not None:
        t["artifacts"].append({"artifactId": new_id("art-"), "name": "result", "parts": [{"kind": "data", "data": result}]})
    return t


def extract_data(message: dict) -> dict:
    """Merge all DataParts of a message; TextParts become {"text": ...}."""
    out: dict = {}
    for part in message.get("parts", []):
        kind = part.get("kind") or part.get("type")
        if kind == "data":
            out.update(part.get("data") or {})
        elif kind == "text":
            out.setdefault("text", part.get("text", ""))
    return out


def task_result(t: dict) -> dict:
    for art in t.get("artifacts", []):
        for part in art.get("parts", []):
            if part.get("kind") == "data":
                return part.get("data") or {}
    return {}


# JSON-RPC / A2A error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002
UNAUTHENTICATED = -32040
