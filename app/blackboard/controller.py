"""Blackboard Controller Agent (the "Control Component" of the brief).

Monitors the shared workspace, decides which knowledge source to activate next, evaluates whether sufficient
knowledge has been accumulated, and opens further iterations when agents ask for more information.

The controller is EVENT-DRIVEN: it subscribes to the Pub/Sub broker for `bb.*` change notifications and
`a2a.task.*` lifecycle events of its problem, so a cycle starts when something on the board changes or an
activation finishes - including activations it did not start (agents woken directly by Pub/Sub events).

One control cycle
  1. read the Blackboard state (A2A get_snapshot - the controller has no database access either)
  2. ITERATION   requests that were fulfilled since the last epoch open a new epoch: epoch-scoped knowledge
                 sources become eligible again and reconsider with the new knowledge
  3. REQUESTS    each open request is routed to a knowledge source whose card `provides` the needed topic
  4. CONFLICTS   each open conflict is offered to an agent whose card declares it can arbitrate it
  5. TRIGGERS    otherwise, evaluate every agent card's trigger against the board (opportunistic scheduling)
                 and activate the highest-priority eligible agents (equal priority -> in parallel)
  6. dispatch the batch as NON-BLOCKING A2A tasks and wait for their completion events (poll as fallback)
  7. when nothing is eligible and no activation is in flight: evaluate the domain's completion criteria
     -> complete (accept the final solution) | call the stall handler | finish unresolved
Every decision is written to the Blackboard (control entries "agenda", "sufficiency", "completion").
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

from .. import db
from ..a2a import directory
from ..a2a.client import A2AClient, A2AError
from ..a2a.protocol import TERMINAL_STATES, task_result
from ..config import settings
from ..pubsub import PUBSUB
from . import domains

log = logging.getLogger("controller")


def _get(d: Any, path: str) -> Any:
    for part in path.split("."):
        d = d.get(part) if isinstance(d, dict) else None
    return d


class Controller:
    name = "controller"

    def __init__(self) -> None:
        self.client = A2AClient(sender=self.name)
        self.live: dict[str, dict] = {}     # problem_id -> live run status (console)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ blackboard access (A2A only)
    def bb(self, action: str, **kw: Any) -> dict:
        kw = {k: v for k, v in kw.items() if v is not None}
        return self.client.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))

    def _write(self, pid: str, topic: str, data: dict) -> dict:
        return self.bb("write_blackboard", problem_id=pid, knowledge_type="control", topic=topic, data=data)["entry"]

    # ------------------------------------------------------------------ state
    def _state(self, pid: str, spec: domains.DomainSpec) -> dict:
        snap = self.bb("get_snapshot", problem_id=pid)
        heads = [e for e in snap["entries"] if e["status"] != "superseded"]
        live: dict[str, list] = {}
        for e in heads:
            if e["knowledge_type"] == "request" or (e["knowledge_type"] == "control" and e["source_agent"] == self.name):
                continue
            if e["status"] in ("active", "accepted"):
                live.setdefault(e["topic"], []).append(e)
        final_rows = live.get(spec.final_topic, [])
        return {"problem": snap["problem"], "kind": snap["problem"]["kind"], "live": live, "heads": heads,
                "open_requests": [e for e in heads if e["knowledge_type"] == "request" and e["status"] in ("open", "in_progress")],
                "fulfilled": [e for e in heads if e["knowledge_type"] == "request" and e["status"] == "fulfilled"],
                "open_conflicts": [c for c in snap["conflicts"] if c["status"] == "open"],
                "final": final_rows[-1] if final_rows else None}

    # ------------------------------------------------------------------ trigger evaluation
    @staticmethod
    def _cond(cond: dict, live: dict) -> bool:
        rows = live.get(cond.get("topic"), [])
        if not rows:
            return False
        val = _get(rows[-1]["data"], cond.get("path", ""))
        target = cond.get("value")
        if isinstance(val, list):
            return target in val
        if isinstance(target, list):  # "value": [a, b] means "one of"
            return val in target
        return val == target

    def _eligible(self, card: dict, st: dict, epoch: int, ran: set) -> tuple[bool, str]:
        xb = card.get("x-blackboard") or {}
        trig = xb.get("trigger") or {}
        if not trig:
            return False, ""
        kinds = trig.get("kinds") or xb.get("domains") or []
        if kinds and st["kind"] not in kinds:
            return False, ""
        scoped = trig.get("epoch_scoped", True)
        if (card["name"], epoch if scoped else -1) in ran:
            return False, ""
        if trig.get("min_epoch", 0) > epoch:
            return False, ""
        live = st["live"]
        why = []
        for t in trig.get("requires", []):
            if t not in live:
                return False, ""
        if trig.get("requires"):
            why.append("has " + ", ".join(trig["requires"]))
        for t in trig.get("absent", []):
            rows = live.get(t, [])
            if scoped:
                rows = [r for r in rows if r.get("epoch", 0) == epoch]
            if rows:
                return False, ""
        if trig.get("any_of"):
            if not any(t in live for t in trig["any_of"]):
                return False, ""
            why.append("any of " + "/".join(trig["any_of"]))
        conds = trig.get("contains") or []
        for c in conds if isinstance(conds, list) else [conds]:
            if not self._cond(c, live):
                return False, ""
            why.append(f"{c['topic']}.{c['path']}∋{c['value']}")
        nconds = trig.get("not_contains") or []
        for c in nconds if isinstance(nconds, list) else [nconds]:
            if self._cond(c, live):
                return False, ""
        if trig.get("no_open_requests") and st["open_requests"]:
            return False, ""
        return True, "; ".join(why) or "trigger satisfied"

    # ------------------------------------------------------------------ main loop
    def run(self, pid: str, *, timeout: float | None = None) -> dict:
        t0 = time.perf_counter()
        deadline = time.time() + (timeout or settings.controller_timeout)
        events: "queue.Queue[tuple[str, dict]]" = queue.Queue()

        def on_event(topic: str, payload: dict) -> None:
            if payload.get("problem_id") == pid:
                events.put((topic, payload))

        subs = [PUBSUB.subscribe("bb.*", on_event, f"controller[{pid}]"),
                PUBSUB.subscribe("a2a.task.*", on_event, f"controller[{pid}]")]
        inflight: dict[str, dict] = {}
        try:
            return self._loop(pid, events, inflight, deadline, t0)
        finally:
            for s in subs:
                PUBSUB.unsubscribe(s)
            with self._lock:
                self.live.pop(pid, None)

    def _loop(self, pid: str, events: queue.Queue, inflight: dict, deadline: float, t0: float) -> dict:
        prob = self.bb("get_problem_status", problem_id=pid)
        spec = domains.spec(prob["kind"])
        cards = [c for c in directory.cards() if c.get("name") != self.name]
        epoch = int(prob.get("epoch") or 0)
        cycle = int(prob.get("cycles") or 0)
        start_cycle = cycle
        ran: set = set()
        dispatched_requests: set[str] = set()
        consumed_requests: set[str] = set()
        tried_conflicts: set[tuple] = set()
        activations: list[dict] = []
        stall_used = False
        last_suff = None
        status, reason = "unresolved", "cycle budget exhausted"
        # requests fulfilled before this run (e.g. in an earlier run of a re-opened problem) were already acted on
        consumed_requests.update(r["entry_id"] for r in self._state(pid, spec)["fulfilled"])
        self.bb("set_problem_status", problem_id=pid, status="solving", epoch=epoch)
        PUBSUB.publish("controller.started", {"problem_id": pid, "kind": spec.kind}, self.name)

        while cycle - start_cycle < settings.max_cycles:
            if time.time() > deadline:
                reason = "time budget exhausted"
                break
            self._absorb(events, inflight)
            st = self._state(pid, spec)
            cycle += 1
            self._live(pid, cycle, epoch, "evaluating")

            # ---- iteration: a fulfilled request re-opens the problem for reconsideration
            fresh = [r for r in st["fulfilled"] if r["entry_id"] not in consumed_requests and r["data"].get("reopen", True)]
            if fresh and epoch < settings.max_epochs:
                consumed_requests.update(r["entry_id"] for r in fresh)
                epoch += 1
                self.bb("set_problem_status", problem_id=pid, status="solving", epoch=epoch, cycles=cycle)
                self._write(pid, "agenda", {"cycle": cycle, "epoch": epoch, "decision": "new_epoch", "activate": [],
                                            "why": "new knowledge fulfilled " + ", ".join(
                                                f"{r['source_agent']}'s request for '{r['data'].get('need')}'" for r in fresh)
                                            + " - epoch-scoped agents may reconsider"})
                PUBSUB.publish("controller.cycle", {"problem_id": pid, "cycle": cycle, "epoch": epoch,
                                                    "decision": "new_epoch"}, self.name)
                continue
            consumed_requests.update(r["entry_id"] for r in fresh)

            batch: list[tuple[dict, dict, str]] = []
            decision = "trigger"
            # ---- route open requests to providers
            for r in st["open_requests"]:
                if r["entry_id"] in dispatched_requests:
                    continue
                need = r["data"].get("need")
                target = r["data"].get("target")
                providers = [c for c in cards if need in ((c.get("x-blackboard") or {}).get("provides") or [])
                             and (not target or c["name"] == target)
                             and (not (c.get("x-blackboard") or {}).get("domains")
                                  or st["kind"] in c["x-blackboard"]["domains"])]
                dispatched_requests.add(r["entry_id"])
                if not providers:
                    self.bb("update_knowledge", problem_id=pid, entry_id=r["entry_id"], expected_version=r["version"],
                            status="cancelled", rationale=f"no knowledge source provides '{need}'")
                    continue
                batch.append((providers[0], {"request_id": r["entry_id"], "need": need},
                              f"request {r['entry_id']} from {r['source_agent']} needs '{need}'"))
            if batch:
                decision = "fulfil_requests"
            # ---- offer open conflicts to arbiters
            if not batch:
                for c in st["open_conflicts"]:
                    for card in cards:
                        prefixes = (card.get("x-blackboard") or {}).get("arbiter_for") or []
                        if any(str(c.get("claim_key") or "").startswith(p) for p in prefixes) \
                                and (c["conflict_id"], card["name"], epoch) not in tried_conflicts:
                            tried_conflicts.add((c["conflict_id"], card["name"], epoch))
                            batch.append((card, {"conflict_id": c["conflict_id"]},
                                          f"arbitrate conflict {c['conflict_id']} on '{c.get('claim_key')}'"))
                            break
                if batch:
                    decision = "arbitrate"
            # ---- opportunistic scheduling from agent-card triggers
            if not batch:
                eligible = []
                for card in cards:
                    ok, why = self._eligible(card, st, epoch, ran)
                    if ok:
                        eligible.append((card, why))
                if eligible:
                    best = min(c["x-blackboard"]["trigger"].get("priority", 50) for c, _ in eligible)
                    for c, why in eligible:
                        if c["x-blackboard"]["trigger"].get("priority", 50) == best:
                            scoped = c["x-blackboard"]["trigger"].get("epoch_scoped", True)
                            ran.add((c["name"], epoch if scoped else -1))
                            batch.append((c, {}, f"trigger (priority {best}): {why}"))

            if batch:
                names = [c["name"] for c, _, _ in batch]
                self._write(pid, "agenda", {"cycle": cycle, "epoch": epoch, "decision": decision, "activate": names,
                                            "why": [w for _, _, w in batch]})
                PUBSUB.publish("controller.cycle", {"problem_id": pid, "cycle": cycle, "epoch": epoch,
                                                    "decision": decision, "activate": names}, self.name)
                self._live(pid, cycle, epoch, "running " + ", ".join(names))
                activations += self._dispatch(pid, batch, cycle, epoch, events, inflight, deadline)
                continue

            # ---- nothing to schedule: let event-driven agents finish, then judge sufficiency
            if self._quiesce(pid, events, inflight, deadline):
                continue
            st = self._state(pid, spec)
            sufficient, checklist = spec.evaluate(st)
            if checklist != last_suff:
                self._write(pid, "sufficiency", {"cycle": cycle, "epoch": epoch, "sufficient": sufficient,
                                                 "criteria": checklist})
                last_suff = checklist
            if sufficient:
                status = spec.final_status(st["final"], st)
                reason = "sufficient knowledge accumulated"
                if st["final"] and st["final"]["status"] == "active":
                    self.bb("update_knowledge", problem_id=pid, entry_id=st["final"]["entry_id"],
                            expected_version=st["final"]["version"], status="accepted",
                            rationale=f"Controller: all completion criteria met at cycle {cycle}, epoch {epoch}")
                break
            if spec.stall_agent and not stall_used:
                stall_used = True
                card = next((c for c in cards if c["name"] == spec.stall_agent), None)
                if card:
                    unmet = [i["criterion"] for i in checklist if not i["met"]]
                    self._write(pid, "agenda", {"cycle": cycle, "epoch": epoch, "decision": "stall", "activate": [card["name"]],
                                                "why": ["no eligible knowledge source; unmet: " + "; ".join(unmet)]})
                    activations += self._dispatch(pid, [(card, {"reason_detail": "stall"}, "stall handler")], cycle, epoch,
                                                  events, inflight, deadline)
                    continue
            reason = "no knowledge source can make further progress"
            break

        ms = round((time.perf_counter() - t0) * 1000, 1)
        st = self._state(pid, spec)
        sufficient, checklist = spec.evaluate(st)
        completion = {"status": status, "reason": reason, "sufficient": sufficient, "criteria": checklist,
                      "final_entry_id": (st["final"] or {}).get("entry_id"), "cycles": cycle, "epochs": epoch + 1,
                      "activations": len(activations), "latency_ms": ms}
        self._write(pid, "completion", completion)
        self.bb("set_problem_status", problem_id=pid, status=status, cycles=cycle, epoch=epoch, completion=completion)
        PUBSUB.publish("controller.completed", {"problem_id": pid, "status": status, "cycles": cycle, "epochs": epoch + 1,
                                                "ms": ms}, self.name)
        db.metric("problem_latency_ms", ms, status=status, kind=spec.kind)
        db.metric("problem_cycles", cycle, kind=spec.kind)
        final = st["final"]
        return {"problem_id": pid, "status": status, "cycles": cycle, "epochs": epoch + 1, "latency_ms": ms,
                "reason": reason, "final": final["data"] if final else None, "final_entry": final,
                "completion": completion, "activations": activations}

    # ------------------------------------------------------------------ dispatch / wait
    def _dispatch(self, pid, batch, cycle, epoch, events, inflight, deadline) -> list[dict]:
        mine: dict[str, dict] = {}
        out = []
        for card, extra, why in batch:
            payload = {"action": "activate", "problem_id": pid, "epoch": epoch, "cycle": cycle, "reason": why, **extra}
            started = time.perf_counter()
            try:
                t = self.client.submit(card["name"], payload, context_id=pid)
                info = {"agent": card["name"], "why": why, "started": started, "polled": 0.0}
                if t["status"]["state"] in TERMINAL_STATES:  # agent chose to complete synchronously
                    res = task_result(t)
                    err = res.get("error")
                    out.append(self._record(info, cycle, epoch, t["id"], t["status"]["state"], res.get("note"),
                                            err.get("message") if isinstance(err, dict) else err))
                    continue
                mine[t["id"]] = info
                inflight[t["id"]] = {"agent": card["name"]}
            except A2AError as exc:
                out.append({"cycle": cycle, "epoch": epoch, "agent": card["name"], "reason": why, "ok": False,
                            "state": "unreachable", "error": str(exc), "ms": 0})
        task_deadline = min(deadline, time.time() + settings.a2a_task_timeout)
        while mine and time.time() < task_deadline:
            try:
                topic, p = events.get(timeout=0.4)
                self._track(topic, p, inflight)
                tid = p.get("task_id")
                if topic.startswith("a2a.task.") and tid in mine and p.get("state") in TERMINAL_STATES:
                    out.append(self._record(mine.pop(tid), cycle, epoch, tid, p.get("state"), p.get("note"), p.get("error")))
            except queue.Empty:
                pass
            now = time.perf_counter()
            for tid, info in list(mine.items()):  # fallback: poll tasks/get (remote agents without shared broker)
                if now - info["started"] > 1.0 and now - info["polled"] > 1.0:
                    info["polled"] = now
                    try:
                        t = self.client.get_task(info["agent"], tid)
                    except A2AError:
                        continue
                    if t["status"]["state"] in TERMINAL_STATES:
                        res = task_result(t)
                        err = res.get("error")
                        out.append(self._record(mine.pop(tid), cycle, epoch, tid, t["status"]["state"], res.get("note"),
                                                err.get("message") if isinstance(err, dict) else err))
                        inflight.pop(tid, None)
        for tid, info in mine.items():  # timed out
            try:
                self.client.cancel_task(info["agent"], tid)
            except A2AError:
                pass
            inflight.pop(tid, None)
            out.append(self._record(info, cycle, epoch, tid, "timeout", None, "activation timed out and was cancelled"))
        return out

    def _record(self, info, cycle, epoch, tid, state, note, error) -> dict:
        ms = round((time.perf_counter() - info["started"]) * 1000, 1)
        db.metric("agent_latency_ms", ms, agent=info["agent"], ok=state == "completed")
        return {"cycle": cycle, "epoch": epoch, "agent": info["agent"], "reason": info["why"], "task_id": tid,
                "ok": state == "completed", "state": state, "note": note, "error": error, "ms": ms}

    @staticmethod
    def _track(topic: str, p: dict, inflight: dict) -> None:
        if not topic.startswith("a2a.task."):
            return
        tid = p.get("task_id")
        if p.get("state") in ("submitted", "working"):
            inflight.setdefault(tid, {"agent": p.get("agent")})
        else:
            inflight.pop(tid, None)

    def _own(self, topic: str, p: dict) -> bool:
        """Events caused by the controller's own bookkeeping do not count as new knowledge."""
        return (p.get("entry") or {}).get("source_agent") == self.name or p.get("by") == self.name

    def _absorb(self, events: queue.Queue, inflight: dict) -> int:
        n = 0
        while True:
            try:
                topic, p = events.get_nowait()
            except queue.Empty:
                return n
            self._track(topic, p, inflight)
            if not self._own(topic, p):
                n += 1

    def _quiesce(self, pid, events, inflight, deadline) -> bool:
        """Wait for event-driven activations to settle. Returns True if the board changed meanwhile."""
        PUBSUB.drain(timeout=3.0)
        changed = self._absorb(events, inflight) > 0
        window_end = time.time() + settings.quiescence_ms / 1000
        while time.time() < deadline and (inflight or time.time() < window_end):
            try:
                topic, p = events.get(timeout=0.2)
            except queue.Empty:
                if not inflight:
                    continue
                if time.time() > window_end + settings.a2a_task_timeout:
                    inflight.clear()
                continue
            self._track(topic, p, inflight)
            if (topic.startswith("bb.entry") or topic.startswith("bb.request") or topic.startswith("bb.conflict")) \
                    and not self._own(topic, p):
                changed = True
        return changed

    def _live(self, pid: str, cycle: int, epoch: int, state: str) -> None:
        with self._lock:
            self.live[pid] = {"cycle": cycle, "epoch": epoch, "state": state, "at": time.time()}


CONTROLLER = Controller()
