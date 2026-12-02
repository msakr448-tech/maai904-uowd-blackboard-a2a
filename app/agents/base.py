"""Knowledge-source base class.

A knowledge source (KS) is an independent A2A agent. It never touches the database: it reads and writes the shared
workspace through the Blackboard A2A server, delegates sub-tasks to other agents with direct A2A requests, and
may react to Pub/Sub events. Its scheduling metadata is published in its Agent Card under "x-blackboard", so the
Controller schedules it from protocol metadata alone (local and remote agents alike).

How a KS can be activated
  1. by the Controller, because its trigger matches the Blackboard state      (opportunistic scheduling)
  2. by the Controller, because it `provides` what an open request needs      (iterative refinement)
  3. by the Controller, as an arbiter for an open conflict                    (conflict resolution)
  4. by itself, when a subscribed Pub/Sub event arrives                       (event-driven, hybrid design)
Every activation first takes an activation claim on the Blackboard, so routes 1 and 4 can race safely.

Trigger language (x-blackboard.trigger)
  kinds            problem kinds this KS works on
  requires         topics that must be live (any epoch up to the current one)
  absent           topics that must NOT be live (current epoch if epoch_scoped, otherwise any epoch)
  any_of           at least one of these topics live
  contains         {"topic","path","value"} (or list): latest(topic).data[path] equals / contains value
  not_contains     same shape, must NOT hold
  no_open_requests True -> wait until every open request has been fulfilled
  epoch_scoped     True -> may run again in each new epoch (iteration); False -> once per problem
  min_epoch        only from this epoch on
  priority         lower runs first; equal priorities run in parallel
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from ..a2a.client import A2AClient, A2AError
from ..a2a.protocol import Skill
from ..a2a.server import A2AAgent, current_call
from ..blackboard import acl
from ..models.hub import HUB
from ..pubsub import PUBSUB, current_event

log = logging.getLogger("agents")
_local = threading.local()


class KnowledgeSource(A2AAgent):
    priority: int = 50
    trigger: dict = {}
    role: str = "knowledge source"
    domains: tuple[str, ...] = ("inquiry",)
    provides: list[str] = []          # topics this KS can contribute when a request asks for them
    subscribes: list[str] = []        # Pub/Sub topic patterns that activate this KS directly
    arbiter_for: list[str] = []       # claim-key prefixes of conflicts this KS can arbitrate
    uses_models: list[str] = []
    framework: str = "native Python"  # LangGraph / CrewAI agents override this (app/agents/frameworks)

    def __init__(self) -> None:
        self.client = A2AClient(sender=self.name)
        self.models = HUB
        for pattern in self.subscribes:
            PUBSUB.subscribe(pattern, self._on_event, self.name)

    # ---------------------------------------------------------- A2A metadata
    def card_extra(self) -> dict:
        trig = dict(self.trigger)
        if trig:
            trig.setdefault("priority", self.priority)
            trig.setdefault("kinds", list(self.domains))
        return {"x-blackboard": {"role": self.role, "framework": self.framework, "domains": list(self.domains), "trigger": trig,
                                 "provides": list(self.provides), "subscribes": list(self.subscribes),
                                 "arbiter_for": list(self.arbiter_for), "models": self.uses_models,
                                 "access": acl.policy(self.name).to_dict()}}

    # ---------------------------------------------------------- activation context (provenance)
    @property
    def activation(self) -> dict:
        return getattr(_local, "activation", None) or {}

    def _context(self) -> dict:
        act = self.activation
        ctx = {k: act[k] for k in ("reason", "cycle", "via", "request_id", "conflict_id", "activation_task", "event_seq",
                                   "event_publisher") if act.get(k) is not None}
        return ctx

    # ---------------------------------------------------------- blackboard helpers (all via A2A)
    def bb(self, action: str, **kw: Any) -> dict:
        kw = {k: v for k, v in kw.items() if v is not None}
        return self.client.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))

    def read(self, pid: str, topic: str | None = None, ktype: str | None = None, *, author: str | None = None,
             include_history: bool = False) -> list[dict]:
        return self.bb("read_blackboard", problem_id=pid, topic=topic, knowledge_type=ktype, author=author,
                       include_history=include_history or None)["entries"]

    def latest(self, pid: str, topic: str, epoch: int | None = None) -> dict | None:
        rows = [r for r in self.read(pid, topic) if r["status"] not in ("rejected", "retracted")]
        if epoch is not None:
            rows = [r for r in rows if r.get("epoch", 0) == epoch] or rows
        return rows[-1] if rows else None

    def data(self, pid: str, topic: str, default: Any = None, epoch: int | None = None) -> Any:
        e = self.latest(pid, topic, epoch)
        return e["data"] if e else default

    def write(self, pid: str, ktype: str, topic: str, data: dict, confidence: float | None = None,
              epoch: int | None = None, derived_from: list[str] | None = None, sensitivity: str = "public",
              competes_with: list[str] | None = None) -> dict:
        if confidence is not None:
            confidence = max(0.0, min(1.0, float(confidence)))
        return self.bb("write_blackboard", problem_id=pid, knowledge_type=ktype, topic=topic, data=data,
                       confidence=confidence, epoch=epoch, derived_from=derived_from or None,
                       sensitivity=sensitivity if sensitivity != "public" else None, context=self._context(),
                       competes_with=competes_with or None)["entry"]

    def revise(self, pid: str, ktype: str, topic: str, data: dict, confidence: float | None = None,
               derived_from: list[str] | None = None, rationale: str | None = None) -> dict:
        """Reconsider: create a NEW VERSION of this agent's own live entry on `topic` (optimistic locking, one
        retry after a version conflict), or write a first version when none exists."""
        for attempt in range(3):
            mine = [e for e in self.read(pid, topic, ktype, author=self.name) if e["status"] not in ("retracted",)]
            if not mine:
                return self.write(pid, ktype, topic, data, confidence, derived_from=derived_from)
            head = mine[-1]
            if head["data"] == data and head.get("confidence") == confidence:
                return head
            try:
                return self.bb("update_knowledge", problem_id=pid, entry_id=head["entry_id"],
                               expected_version=head["version"], data=data,
                               confidence=max(0.0, min(1.0, float(confidence))) if confidence is not None else None,
                               derived_from=derived_from, rationale=rationale, context=self._context())["entry"]
            except A2AError as exc:
                if exc.code != "VERSION_CONFLICT" or attempt == 2:
                    raise
        raise RuntimeError("unreachable")

    def request(self, pid: str, need: str, reason: str, *, target: str | None = None, params: dict | None = None,
                epoch: int | None = None, derived_from: list[str] | None = None) -> dict:
        """Ask the society for more knowledge. The controller routes it to a KS that `provides` `need`."""
        return self.write(pid, "request", f"request:{need}",
                          {"need": need, "reason": reason, "target": target, "params": params or {}},
                          epoch=epoch, derived_from=derived_from)

    def set_status(self, pid: str, entry: dict, status: str, rationale: str) -> dict:
        return self.bb("update_knowledge", problem_id=pid, entry_id=entry["entry_id"], expected_version=entry["version"],
                       status=status, rationale=rationale, context=self._context())["entry"]

    def claim(self, pid: str, key: str) -> dict:
        return self.bb("claim_activation", problem_id=pid, key=key)

    def publish(self, topic: str, payload: dict) -> dict:
        """Publish a domain event (Pub/Sub). Publishers do not know the subscribers."""
        return PUBSUB.publish(topic, payload, self.name)

    def delegate(self, agent: str, payload: dict, context_id: str | None = None) -> dict:
        """Direct A2A task delegation to another agent (point-to-point leg of the hybrid design)."""
        return self.client.send(agent, payload, context_id)

    # ---------------------------------------------------------- reasoning
    def think(self, system: str, prompt: str, *, fast: bool = False, json_mode: bool = False,
              max_tokens: int = 600, problem_id: str | None = None) -> str | None:
        return self.models.llm.generate(system, prompt, fast=fast, json_mode=json_mode, max_tokens=max_tokens,
                                        stage=self.name, problem_id=problem_id)

    # ---------------------------------------------------------- A2A entry point
    def handle(self, data: dict, context_id: str) -> dict:
        action = data.get("action", "activate")
        if action == "activate":
            extra = {k: v for k, v in data.items() if k not in ("action", "problem_id", "epoch")}
            extra.setdefault("reason", "trigger")
            extra.setdefault("via", "controller")
            return self._run(data["problem_id"], int(data.get("epoch", 0)), extra)
        return self.serve(action, data, context_id)

    def _run(self, pid: str, epoch: int, act: dict) -> dict:
        call = current_call()
        act = dict(act, activation_task=call.task_id if call else None)
        key = act.get("claim_key") or self.claim_key(pid, epoch, act)
        granted = self.claim(pid, key)
        if not granted["granted"]:
            return {"agent": self.name, "problem_id": pid, "epoch": epoch, "skipped": True,
                    "note": f"claim '{key}' already held by {granted['holder']} - not running twice"}
        prev = getattr(_local, "activation", None)
        _local.activation = act
        try:
            if act.get("request_id"):
                out = self.fulfil(pid, epoch, act) or {}
            elif act.get("conflict_id"):
                out = self.arbitrate(pid, epoch, act["conflict_id"]) or {}
            else:
                out = self.activate(pid, epoch) or {}
        finally:
            _local.activation = prev
        return {"agent": self.name, "problem_id": pid, "epoch": epoch, "reason": act.get("reason"), **out}

    def claim_key(self, pid: str, epoch: int, act: dict) -> str:
        if act.get("request_id"):
            return f"{self.name}:request:{act['request_id']}"
        if act.get("conflict_id"):
            return f"{self.name}:conflict:{act['conflict_id']}"
        scoped = (self.trigger or {}).get("epoch_scoped", True)
        return f"{self.name}:activate:e{epoch}" if scoped else f"{self.name}:activate"

    def _on_event(self, topic: str, payload: dict) -> None:
        """Pub/Sub delivery -> event-driven activation.

        The subscriber only decides whether to react; the work itself is submitted as a non-blocking A2A task to this
        agent, so it is tracked like every other activation (the controller sees it in flight, the console shows it)."""
        pid = payload.get("problem_id")
        if not pid:
            return
        evt = current_event() or {}
        try:
            act = self.on_event(topic, payload)
            if act is None:
                return
            epoch = int(act.pop("epoch", payload.get("epoch", 0)) or 0)
            self.client.submit(self.name, {"action": "activate", "problem_id": pid, "epoch": epoch,
                                           "reason": f"event {topic}", "via": "pubsub", "event_seq": evt.get("seq"),
                                           "event_publisher": evt.get("publisher"), **act}, context_id=pid)
        except A2AError as exc:
            log.info("%s ignored event %s for %s: %s", self.name, topic, pid, exc)
        except Exception:
            log.exception("%s failed handling event %s", self.name, topic)

    # ---------------------------------------------------------- overridable behaviour
    def activate(self, pid: str, epoch: int) -> dict | None:  # pragma: no cover - abstract
        raise NotImplementedError

    def fulfil(self, pid: str, epoch: int, act: dict) -> dict | None:
        """Contribute what an open request needs (default: a normal activation)."""
        return self.activate(pid, epoch)

    def arbitrate(self, pid: str, epoch: int, conflict_id: str) -> dict | None:
        return {"note": "no arbitration logic"}

    def on_event(self, topic: str, payload: dict) -> dict | None:
        """Return activation details (e.g. {"epoch": 0}) to run, or None to ignore the event."""
        return None

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        from ..a2a.server import AgentError
        raise AgentError("UNKNOWN_ACTION", f"{self.name}: unknown action '{action}'",
                         {"skills": [s.id for s in self.skills]})


def skill(id: str, name: str, desc: str, tags: list[str] | None = None, examples: list[str] | None = None) -> Skill:
    return Skill(id, name, desc, tags or [], examples or [])
