"""A2A server side.

Every agent is an `A2AAgent` registered in `REGISTRY`. A process exposes its registered agents over JSON-RPC at
POST /a2a/<name>, each with an Agent Card at GET /a2a/<name>/.well-known/agent-card.json.

`REGISTRY.dispatch()` is the single entry point for both transports (in-process and HTTP):
  1. authenticates the caller (per-agent credential, see auth.py) - unauthenticated callers become "anonymous"
  2. runs the agent's `handle()` synchronously (blocking) or on a worker pool (non-blocking)
  3. tracks the task lifecycle (submitted -> working -> completed/failed/canceled), persists it in `a2a_tasks`,
     and publishes `a2a.task.<state>` events on the Pub/Sub broker so the controller and the console can react.
Inside `handle()`, `current_call()` exposes the authenticated caller, task id and context id.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import time
import traceback
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from . import auth
from . import protocol as P

log = logging.getLogger("a2a")


class AgentError(Exception):
    """Structured, expected failure (validation, permission, conflict). Reported as a failed task whose result
    artifact is {"ok": false, "error": {"code", "message", "details"}}."""

    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def to_dict(self) -> dict:
        return {"ok": False, "error": {"code": self.code, "message": self.message, "details": self.details}}


@dataclass
class CallContext:
    sender: str
    authenticated: bool
    task_id: str
    context_id: str
    message_id: str | None = None
    transport: str = "inproc"
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def provenance(self) -> dict:
        return {"a2a_task_id": self.task_id, "a2a_message_id": self.message_id, "transport": self.transport,
                "caller": self.sender}


_CALL: contextvars.ContextVar[CallContext | None] = contextvars.ContextVar("a2a_call", default=None)


def current_call() -> CallContext | None:
    return _CALL.get()


class A2AAgent:
    """Base class. Subclasses set `name`, `description`, `skills` and implement `handle`."""

    name: str = "agent"
    description: str = ""
    skills: list[P.Skill] = []
    version: str = "1.0.0"

    def card(self, base_url: str) -> dict:
        return P.agent_card(self.name, self.description, f"{base_url}/a2a/{self.name}", self.skills,
                            version=self.version, extra=self.card_extra())

    def card_extra(self) -> dict:
        return {}

    def handle(self, data: dict, context_id: str) -> dict:  # pragma: no cover - abstract
        raise NotImplementedError


class AgentRegistry:
    def __init__(self) -> None:
        self.agents: "OrderedDict[str, A2AAgent]" = OrderedDict()
        self.tasks: "OrderedDict[str, dict]" = OrderedDict()
        self.calls: deque = deque(maxlen=1500)   # ring buffer of recent A2A calls (console / tracing)
        self.activity: dict[str, dict] = {}       # per-agent live status for the console
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix="a2a-task")
        self._cancel: dict[str, threading.Event] = {}

    def register(self, agent: A2AAgent) -> A2AAgent:
        self.agents[agent.name] = agent
        self.activity.setdefault(agent.name, {"state": "idle", "tasks": 0, "failed": 0, "last": None, "current": None})
        return agent

    def get(self, name: str) -> A2AAgent | None:
        return self.agents.get(name)

    # ------------------------------------------------------------------ task bookkeeping
    def _remember(self, t: dict) -> None:
        with self._lock:
            self.tasks[t["id"]] = t
            while len(self.tasks) > 3000:
                self.tasks.popitem(last=False)

    def _persist(self, t: dict, agent: str, sender: str, action: str, blocking: bool, request: dict | None,
                 duration_ms: float | None = None) -> None:
        if agent == "blackboard":
            return  # Blackboard operations are audited by the Blackboard itself (bb_audit)
        from .. import db
        res = P.task_result(t)
        try:
            db.execute("INSERT INTO a2a_tasks(task_id,context_id,agent,sender,action,state,blocking,request,result,error,"
                       "created_at,updated_at,duration_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO "
                       "UPDATE SET state=excluded.state,result=excluded.result,error=excluded.error,"
                       "updated_at=excluded.updated_at,duration_ms=excluded.duration_ms",
                       (t["id"], t["contextId"], agent, sender, action, t["status"]["state"], int(blocking),
                        db.dumps(_trim(request)) if request is not None else None, db.dumps(_trim(res)),
                        db.dumps(res.get("error")) if t["status"]["state"] == "failed" else None,
                        time.time(), time.time(), duration_ms))
        except Exception:  # task tracking must never break the protocol
            log.exception("could not persist task %s", t["id"])

    def _publish(self, t: dict, agent: str, sender: str, action: str, ms: float | None = None) -> None:
        if agent == "blackboard":
            return
        try:
            from ..pubsub import PUBSUB
            res = P.task_result(t)
            PUBSUB.publish(f"a2a.task.{t['status']['state']}",
                           {"task_id": t["id"], "agent": agent, "sender": sender, "action": action,
                            "problem_id": t["contextId"], "state": t["status"]["state"], "ms": ms,
                            "note": res.get("note") if isinstance(res, dict) else None,
                            "error": (res.get("error") or {}).get("message") if isinstance(res.get("error"), dict)
                            else res.get("error")}, "a2a:" + agent)
        except Exception:
            log.debug("task event publish failed", exc_info=True)

    def lookup_task(self, task_id: str) -> dict | None:
        t = self.tasks.get(task_id)
        if t:
            return t
        from .. import db
        row = db.one("SELECT * FROM a2a_tasks WHERE task_id=?", (task_id,))
        if not row:
            return None
        return P.task(row["context_id"], row["state"], db.loads(row["result"], {}), task_id=task_id,
                      metadata={"agent": row["agent"], "sender": row["sender"], "persisted": True})

    # ------------------------------------------------------------------ dispatch
    def dispatch(self, agent_name: str, rpc: dict, *, transport_sender: str | None = None,
                 transport: str = "inproc") -> dict:
        """Process one JSON-RPC request addressed to `agent_name`."""
        req_id = rpc.get("id")
        if rpc.get("jsonrpc") != "2.0" or "method" not in rpc:
            return P.rpc_error(req_id, P.INVALID_REQUEST, "Invalid JSON-RPC request")
        agent = self.get(agent_name)
        if agent is None:
            return P.rpc_error(req_id, P.METHOD_NOT_FOUND, f"Unknown agent '{agent_name}'")
        method = rpc["method"]
        params = rpc.get("params") or {}
        if method == "tasks/get":
            t = self.lookup_task(params.get("id", ""))
            return P.rpc_result(req_id, t) if t else P.rpc_error(req_id, P.TASK_NOT_FOUND, "Task not found")
        if method == "tasks/cancel":
            return self._cancel_task(req_id, params.get("id", ""))
        if method != "message/send":
            return P.rpc_error(req_id, P.METHOD_NOT_FOUND, f"Method '{method}' not supported")

        message = params.get("message") or {}
        if not isinstance(message, dict) or not message.get("parts"):
            return P.rpc_error(req_id, P.INVALID_PARAMS, "params.message with at least one part is required")
        meta = message.get("metadata") or {}
        claimed = meta.get("sender")
        if transport_sender:  # HTTP: identity proven by headers; message metadata must not contradict it
            if claimed and claimed != transport_sender:
                return P.rpc_error(req_id, P.UNAUTHENTICATED, "message sender does not match authenticated caller")
            sender, authenticated = transport_sender, True
        elif claimed and auth.verify(claimed, meta.get("auth")):
            sender, authenticated = claimed, True
        else:
            sender, authenticated = "anonymous", False
        context_id = message.get("contextId") or P.new_id("ctx-")
        data = P.extract_data(message)
        action = str(data.get("action") or data.get("op") or "invoke")
        blocking = (params.get("configuration") or {}).get("blocking", True) is not False
        task_id = P.new_id("task-")
        hist = [{k: v for k, v in message.items() if k != "metadata"} | {"metadata": {"sender": sender}}]
        ctx = CallContext(sender, authenticated, task_id, context_id, message.get("messageId"), transport)

        if blocking:
            t = self._execute(agent, data, ctx, action, hist, blocking=True)
            return P.rpc_result(req_id, t)
        t = P.task(context_id, "submitted", task_id=task_id, history=hist,
                   metadata={"agent": agent_name, "sender": sender, "action": action})
        self._remember(t)
        self._cancel[task_id] = ctx.cancel_event
        self._persist(t, agent_name, sender, action, False, data)
        self._publish(t, agent_name, sender, action)
        self._pool.submit(self._execute, agent, data, ctx, action, hist, False)
        return P.rpc_result(req_id, t)

    def _execute(self, agent: A2AAgent, data: dict, ctx: CallContext, action: str, hist: list, blocking: bool) -> dict:
        name = agent.name
        if ctx.cancelled():
            t = P.task(ctx.context_id, "canceled", {"canceled": True}, task_id=ctx.task_id, history=hist)
            self._remember(t)
            self._persist(t, name, ctx.sender, action, blocking, None)
            self._publish(t, name, ctx.sender, action)
            return t
        if not blocking:
            working = P.task(ctx.context_id, "working", task_id=ctx.task_id, history=hist)
            self._remember(working)
            self._publish(working, name, ctx.sender, action)
        act = self.activity.setdefault(name, {"state": "idle", "tasks": 0, "failed": 0, "last": None, "current": None})
        if name != "blackboard":
            act.update(state="working", current={"task_id": ctx.task_id, "action": action, "problem_id": ctx.context_id,
                                                 "since": time.time()})
        t0 = time.perf_counter()
        token = _CALL.set(ctx)
        try:
            result = agent.handle(data, ctx.context_id)
            if not isinstance(result, dict):
                result = {"result": result}
            state = "input-required" if result.get("_input_required") else "completed"
            if ctx.cancelled():
                state = "canceled"
            t = P.task(ctx.context_id, state, result, task_id=ctx.task_id, history=hist)
            ok = True
        except AgentError as exc:
            t = P.task(ctx.context_id, "failed", exc.to_dict(), task_id=ctx.task_id, message=exc.message, history=hist)
            ok = False
        except Exception as exc:  # the protocol reports failures as failed tasks, not HTTP 500s
            log.exception("agent %s failed", name)
            t = P.task(ctx.context_id, "failed", {"ok": False, "error": {"code": "AGENT_ERROR", "message": str(exc)}},
                       task_id=ctx.task_id, message=str(exc), history=hist)
            t["status"]["trace"] = traceback.format_exc(limit=3)
            ok = False
        finally:
            _CALL.reset(token)
            self._cancel.pop(ctx.task_id, None)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        t["metadata"] = {"agent": name, "sender": ctx.sender, "authenticated": ctx.authenticated, "action": action,
                         "duration_ms": ms, "transport": ctx.transport}
        self._remember(t)
        if name != "blackboard":
            act.update(state="idle", current=None, last={"action": action, "problem_id": ctx.context_id, "ok": ok,
                                                         "ms": ms, "at": time.time(), "state": t["status"]["state"]})
            act["tasks"] += 1
            act["failed"] += 0 if ok else 1
        self.calls.append({"ts": time.time(), "from": ctx.sender, "to": name, "action": action, "context": ctx.context_id,
                           "ok": ok, "ms": ms, "task_id": ctx.task_id, "state": t["status"]["state"],
                           "blocking": blocking, "transport": ctx.transport,
                           "error": None if ok else (P.task_result(t).get("error") or {}).get("code")})
        self._persist(t, name, ctx.sender, action, blocking, data, ms)
        self._publish(t, name, ctx.sender, action, ms)
        return t

    def _cancel_task(self, req_id: Any, task_id: str) -> dict:
        t = self.lookup_task(task_id)
        if not t:
            return P.rpc_error(req_id, P.TASK_NOT_FOUND, "Task not found")
        if t["status"]["state"] in P.TERMINAL_STATES:
            return P.rpc_error(req_id, P.TASK_NOT_CANCELABLE, f"Task already {t['status']['state']}")
        ev = self._cancel.get(task_id)
        if ev:
            ev.set()
        t = dict(t, status={"state": "canceled" if t["status"]["state"] == "submitted" else t["status"]["state"],
                            "timestamp": P.iso(), "cancelRequested": True})
        return P.rpc_result(req_id, t)


def _trim(o: Any, limit: int = 4000) -> Any:
    """Keep persisted task payloads small (large evidence lists stay on the Blackboard)."""
    from .. import db
    s = db.dumps(o)
    return o if len(s) <= limit else {"_truncated": True, "preview": s[:limit]}


REGISTRY = AgentRegistry()


def dumps(o: Any) -> str:
    import json
    return json.dumps(o, ensure_ascii=False, default=str)
