"""A2A client used by every agent, the controller and the web gateway.

Transport is chosen per destination (see directory.py):
  * in-process: the JSON-RPC request is serialised to JSON and dispatched to the local REGISTRY (identical wire
    format, no network hop);
  * HTTP: the same request is POSTed to <base>/a2a/<agent> with the caller's per-agent credential headers.

The client always authenticates as `sender`; the receiving server derives provenance from that identity.
"""
from __future__ import annotations

import json
import time
from typing import Any

from ..config import settings
from . import auth
from . import directory
from . import protocol as P
from .server import REGISTRY


class A2AError(RuntimeError):
    def __init__(self, message: str, code: str = "A2A_ERROR", details: Any = None, task: dict | None = None) -> None:
        super().__init__(message)
        self.code, self.details, self.task = code, details, task


class A2AClient:
    def __init__(self, sender: str, mode: str | None = None, base: str | None = None) -> None:
        self.sender = sender
        self.mode = mode or settings.a2a_mode
        self.base = base or settings.a2a_base
        self._session = None

    # ------------------------------------------------------------------ transport
    def _http(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
        return self._session

    def _rpc(self, agent: str, method: str, params: dict, timeout: float | None = None) -> dict:
        req = P.rpc_request(method, params)
        url = directory.endpoint(agent)
        if url is None and self.mode == "http":
            url = self.base.rstrip("/")
        if url is None:
            wire = json.dumps(req, ensure_ascii=False, default=str)
            resp = REGISTRY.dispatch(agent, json.loads(wire), transport="inproc")
            return json.loads(json.dumps(resp, ensure_ascii=False, default=str))
        started = time.perf_counter()
        try:
            r = self._http().post(f"{url}/a2a/{agent}", data=json.dumps(req, ensure_ascii=False, default=str).encode(),
                                  headers={"Content-Type": "application/json", **auth.headers(self.sender)},
                                  timeout=timeout or (settings.a2a_task_timeout + 30))
            resp = r.json()
        except Exception as exc:
            REGISTRY.calls.append({"ts": time.time(), "from": self.sender, "to": agent, "action": _action(params),
                                   "context": _ctx(params), "ok": False, "ms": round((time.perf_counter() - started) * 1000, 1),
                                   "transport": "http", "error": "UNREACHABLE"})
            raise A2AError(f"agent '{agent}' unreachable at {url}: {exc}", "UNREACHABLE") from exc
        if method == "message/send":
            t = resp.get("result") or {}
            if agent != "blackboard" and t.get("id") and REGISTRY.get(agent) is None:
                # task executed by a remote agent (another process / language): track it locally as well
                REGISTRY._persist(t, agent, self.sender, _action(params),
                                  (params.get("configuration") or {}).get("blocking", True),
                                  P.extract_data(params["message"]), round((time.perf_counter() - started) * 1000, 1))
            REGISTRY.calls.append({"ts": time.time(), "from": self.sender, "to": agent, "action": _action(params),
                                   "context": _ctx(params), "ok": "error" not in resp and t.get("status", {}).get("state") != "failed",
                                   "ms": round((time.perf_counter() - started) * 1000, 1), "task_id": t.get("id"),
                                   "state": t.get("status", {}).get("state"), "transport": "http",
                                   "blocking": (params.get("configuration") or {}).get("blocking", True)})
        return resp

    def _message(self, data: dict, context_id: str | None) -> dict:
        return P.data_message(data, context_id=context_id, sender=self.sender, auth_token=auth.agent_token(self.sender))

    # ------------------------------------------------------------------ API
    def send(self, agent: str, data: dict, context_id: str | None = None, *, raise_on_fail: bool = True,
             timeout: float | None = None) -> dict:
        """Blocking message/send. Returns the task's result artifact."""
        resp = self._rpc(agent, "message/send", {"message": self._message(data, context_id),
                                                 "configuration": {"blocking": True}}, timeout)
        if "error" in resp:
            raise A2AError(resp["error"]["message"], str(resp["error"].get("code")), resp["error"].get("data"))
        t = resp["result"]
        result = P.task_result(t)
        if t["status"]["state"] == "failed" and raise_on_fail:
            err = result.get("error") if isinstance(result.get("error"), dict) else {"message": result.get("error")}
            raise A2AError(err.get("message") or "agent failed", err.get("code") or "AGENT_ERROR", err.get("details"), t)
        return result

    def submit(self, agent: str, data: dict, context_id: str | None = None) -> dict:
        """Non-blocking message/send. Returns the Task (state `submitted`); poll with get_task or listen for
        `a2a.task.*` events on the Pub/Sub broker."""
        resp = self._rpc(agent, "message/send", {"message": self._message(data, context_id),
                                                 "configuration": {"blocking": False}})
        if "error" in resp:
            raise A2AError(resp["error"]["message"], str(resp["error"].get("code")))
        return resp["result"]

    def get_task(self, agent: str, task_id: str) -> dict:
        resp = self._rpc(agent, "tasks/get", {"id": task_id}, timeout=15)
        if "error" in resp:
            raise A2AError(resp["error"]["message"], str(resp["error"].get("code")))
        return resp["result"]

    def cancel_task(self, agent: str, task_id: str) -> dict:
        resp = self._rpc(agent, "tasks/cancel", {"id": task_id}, timeout=15)
        if "error" in resp:
            raise A2AError(resp["error"]["message"], str(resp["error"].get("code")))
        return resp["result"]

    def card(self, agent: str) -> dict:
        a = REGISTRY.get(agent)
        if a:
            return a.card(settings.base_url)
        url = directory.remote_agents().get(agent)
        return (directory.remote_card(agent, url) or {}) if url else {}


def _action(params: dict) -> str:
    try:
        return str(P.extract_data(params["message"]).get("action") or "invoke")
    except Exception:
        return "invoke"


def _ctx(params: dict) -> str | None:
    try:
        return params["message"].get("contextId")
    except Exception:
        return None
