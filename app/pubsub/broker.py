"""Publish/Subscribe broker — the event-distribution leg of the hybrid architecture.

This is deliberately a *different mechanism* from the Blackboard and from A2A:

  * A2A        point-to-point request/response; the sender knows the destination agent.
  * Blackboard shared, persistent, versioned problem state; agents know the Blackboard.
  * Pub/Sub    (this module) fire-and-forget event distribution; publishers know only a TOPIC and
               do not know who (if anyone) is subscribed. Nothing here stores problem state.

Features
  * topic patterns with wildcards ("bb.entry.*", "academic.*", "*")
  * durable, ordered event log (`ps_events.seq`) so a subscriber can replay from a sequence number
  * asynchronous delivery on a dispatcher thread + worker pool: a slow or failing subscriber never blocks
    the publisher or other subscribers (failures are counted per subscription)
  * Server-Sent-Event streams for the web console and for remote processes (see `service.py`)

`LocalBroker` runs inside the current process. `RemoteBroker` (remote.py) has the same API but publishes to,
and streams from, the standalone broker service, so events cross process boundaries in split deployments.
"""
from __future__ import annotations

import asyncio
import fnmatch
import itertools
import logging
import queue
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .. import db
from ..config import settings

log = logging.getLogger("pubsub")

Callback = Callable[[str, dict], None]
_delivery = threading.local()


def current_event() -> dict | None:
    """Inside a subscriber callback: the full event envelope (seq, event_id, publisher, ts)."""
    return getattr(_delivery, "event", None)


class Subscription:
    __slots__ = ("id", "pattern", "subscriber", "callback", "delivered", "failed", "last_error", "created_at")

    def __init__(self, pattern: str, subscriber: str, callback: Callback) -> None:
        self.id = "sub-" + uuid.uuid4().hex[:10]
        self.pattern, self.subscriber, self.callback = pattern, subscriber, callback
        self.delivered = self.failed = 0
        self.last_error: str | None = None
        self.created_at = time.time()

    def to_dict(self) -> dict:
        return {"id": self.id, "pattern": self.pattern, "subscriber": self.subscriber, "delivered": self.delivered,
                "failed": self.failed, "last_error": self.last_error}


class LocalBroker:
    mode = "embedded"

    def __init__(self, persist: bool = True, workers: int = 8) -> None:
        self.persist = persist
        self._subs: dict[str, Subscription] = {}
        self._streams: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue, str]] = []
        self._lock = threading.RLock()
        self._q: "queue.Queue[dict]" = queue.Queue()
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pubsub")
        self._idle = threading.Condition()
        self._pending = 0
        self._local_seq = itertools.count(1)
        self.recent: deque = deque(maxlen=600)
        self.published = 0
        self._started = False
        self._pruned_at = 0.0

    # ------------------------------------------------------------------ lifecycle
    def _ensure_started(self) -> None:
        if self._started:
            return
        with self._lock:
            if self._started:
                return
            threading.Thread(target=self._dispatch_loop, name="pubsub-dispatcher", daemon=True).start()
            self._started = True

    # ------------------------------------------------------------------ publish
    def publish(self, topic: str, payload: dict | None = None, publisher: str = "system") -> dict:
        payload = payload or {}
        evt = {"event_id": "evt-" + uuid.uuid4().hex[:12], "topic": topic, "payload": payload,
               "publisher": publisher, "ts": time.time(), "problem_id": _problem_id(payload)}
        if self.persist:
            cur = db.execute("INSERT INTO ps_events(event_id,topic,publisher,payload,problem_id,ts) VALUES (?,?,?,?,?,?)",
                             (evt["event_id"], topic, publisher, db.dumps(payload), evt["problem_id"], evt["ts"]))
            evt["seq"] = cur.lastrowid
            self._maybe_prune()
        else:
            evt["seq"] = next(self._local_seq)
        self._ingest(evt)
        return evt

    def _ingest(self, evt: dict) -> None:
        """Fan an event out to local subscribers and SSE streams (used by publish and by remote bridges)."""
        self._ensure_started()
        with self._lock:
            self.published += 1
            self.recent.append(evt)
            streams = list(self._streams)
        for loop, q, pattern in streams:
            if fnmatch.fnmatch(evt["topic"], pattern):
                try:
                    loop.call_soon_threadsafe(_put_nowait, q, evt)
                except RuntimeError:  # loop closed
                    pass
        with self._idle:
            self._pending += 1
        self._q.put(evt)

    def _dispatch_loop(self) -> None:
        while True:
            evt = self._q.get()
            with self._lock:
                targets = [s for s in self._subs.values() if fnmatch.fnmatch(evt["topic"], s.pattern)]
            with self._idle:
                self._pending += len(targets) - 1
                if self._pending == 0:
                    self._idle.notify_all()
            for sub in targets:
                self._pool.submit(self._deliver, sub, evt)

    def _deliver(self, sub: Subscription, evt: dict) -> None:
        _delivery.event = evt
        try:
            sub.callback(evt["topic"], evt["payload"])
            sub.delivered += 1
        except Exception as exc:  # a faulty subscriber must never break the publisher or other subscribers
            sub.failed += 1
            sub.last_error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("subscriber %s failed on %s: %s", sub.subscriber, evt["topic"], sub.last_error)
        finally:
            _delivery.event = None
            with self._idle:
                self._pending -= 1
                if self._pending <= 0:
                    self._pending = 0
                    self._idle.notify_all()

    def drain(self, timeout: float = 5.0) -> bool:
        """Block until every published event has been delivered (used by tests and the controller)."""
        end = time.time() + timeout
        with self._idle:
            while self._pending > 0:
                left = end - time.time()
                if left <= 0:
                    return False
                self._idle.wait(left)
        return True

    # ------------------------------------------------------------------ subscribe
    def subscribe(self, pattern: str, callback: Callback, subscriber: str = "anon") -> str:
        sub = Subscription(pattern, subscriber, callback)
        with self._lock:
            self._subs[sub.id] = sub
        self._ensure_started()
        return sub.id

    def unsubscribe(self, sub_id: str) -> None:
        with self._lock:
            self._subs.pop(sub_id, None)

    def subscriptions(self) -> list[dict]:
        with self._lock:
            return [s.to_dict() for s in self._subs.values()]

    # ------------------------------------------------------------------ SSE streams (asyncio)
    def open_stream(self, pattern: str = "*") -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        with self._lock:
            self._streams.append((asyncio.get_running_loop(), q, pattern))
        return q

    def close_stream(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._streams = [t for t in self._streams if t[1] is not q]

    # ------------------------------------------------------------------ replay / inspection
    def events(self, after: int = 0, pattern: str = "*", problem_id: str | None = None, limit: int = 300) -> list[dict]:
        if not self.persist:
            rows = [e for e in self.recent if e["seq"] > after and fnmatch.fnmatch(e["topic"], pattern)
                    and (problem_id is None or e.get("problem_id") == problem_id)]
            return rows[:limit]
        sql, params = "SELECT * FROM ps_events WHERE seq>?", [after]
        if problem_id:
            sql += " AND problem_id=?"
            params.append(problem_id)
        rows = db.query(sql + " ORDER BY seq LIMIT ?", params + [limit * 4 if pattern != "*" else limit])
        out = []
        for r in rows:
            if fnmatch.fnmatch(r["topic"], pattern):
                out.append({"seq": r["seq"], "event_id": r["event_id"], "topic": r["topic"], "publisher": r["publisher"],
                            "payload": db.loads(r["payload"], {}), "ts": r["ts"], "problem_id": r["problem_id"]})
            if len(out) >= limit:
                break
        return out

    def tail(self, n: int = 150, pattern: str = "*") -> list[dict]:
        """The most recent `n` events (oldest first)."""
        if not self.persist:
            return [e for e in self.recent if fnmatch.fnmatch(e["topic"], pattern)][-n:]
        rows = db.query("SELECT * FROM ps_events ORDER BY seq DESC LIMIT ?", (n * (4 if pattern != "*" else 1),))
        out = [{"seq": r["seq"], "event_id": r["event_id"], "topic": r["topic"], "publisher": r["publisher"],
                "payload": db.loads(r["payload"], {}), "ts": r["ts"], "problem_id": r["problem_id"]}
               for r in rows if fnmatch.fnmatch(r["topic"], pattern)][:n]
        return list(reversed(out))

    def stats(self) -> dict:
        return {"mode": self.mode, "published": self.published, "subscriptions": len(self._subs),
                "streams": len(self._streams), "pending": self._pending}

    def _maybe_prune(self) -> None:
        if time.time() - self._pruned_at < 60:
            return
        self._pruned_at = time.time()
        db.execute("DELETE FROM ps_events WHERE seq < (SELECT MAX(seq) FROM ps_events) - ?", (settings.pubsub_retention,))


def _put_nowait(q: asyncio.Queue, evt: dict) -> None:
    try:
        q.put_nowait(evt)
    except asyncio.QueueFull:  # a stalled browser tab must not grow memory without bound
        pass


def _problem_id(payload: dict) -> str | None:
    if not isinstance(payload, dict):
        return None
    pid = payload.get("problem_id") or payload.get("context_id")
    if not pid and isinstance(payload.get("entry"), dict):
        pid = payload["entry"].get("problem_id")
    return pid if isinstance(pid, str) else None
