"""Client for the standalone Pub/Sub broker service (split / multi-process deployment).

* publish()    -> authenticated HTTP POST to <PUBSUB_URL>/pubsub/publish
* subscribe()  -> registers the callback locally and with the broker (for visibility); one background bridge
                  thread consumes the broker's SSE stream and dispatches each event to matching local
                  subscribers. The bridge remembers the last sequence number and resumes from it after a
                  disconnect, so no event is lost while the broker or network restarts (durable replay).
"""
from __future__ import annotations

import json
import logging
import threading
import time

import requests

from ..a2a import auth
from .broker import LocalBroker

log = logging.getLogger("pubsub.remote")


class RemoteBroker(LocalBroker):
    mode = "remote"

    def __init__(self, url: str, identity: str = "agent_host") -> None:
        super().__init__(persist=False)
        self.url = url.rstrip("/")
        self.identity = identity
        self.last_seq = 0
        self.connected = False
        self._bridge: threading.Thread | None = None
        self._session = requests.Session()

    # ------------------------------------------------------------------ publish
    def publish(self, topic: str, payload: dict | None = None, publisher: str = "system") -> dict:
        try:
            r = self._session.post(f"{self.url}/pubsub/publish", json={"topic": topic, "payload": payload or {},
                                                                       "on_behalf_of": publisher},
                                   headers=auth.headers(self.identity), timeout=10)
            r.raise_for_status()
            evt = r.json()["event"]
        except Exception as exc:  # broker down: degrade to local-only delivery, never crash the publisher
            log.warning("broker publish failed (%s); delivering locally only", exc)
            evt = {"event_id": "local-" + str(time.time()), "topic": topic, "payload": payload or {},
                   "publisher": publisher, "ts": time.time(), "seq": None, "undelivered_remote": True}
            self._ingest(evt)
            return evt
        self._ensure_bridge()
        return evt

    # ------------------------------------------------------------------ subscribe
    def subscribe(self, pattern, callback, subscriber="anon") -> str:
        sid = super().subscribe(pattern, callback, subscriber)
        self._ensure_bridge()
        try:
            self._session.post(f"{self.url}/pubsub/subscriptions", json={"pattern": pattern, "subscriber": subscriber},
                               headers=auth.headers(self.identity), timeout=5)
        except Exception:
            pass  # registration is informational; delivery uses the stream
        return sid

    def _ensure_bridge(self) -> None:
        if self._bridge and self._bridge.is_alive():
            return
        with self._lock:
            if self._bridge and self._bridge.is_alive():
                return
            if not self.last_seq:
                try:  # start from "now": history is available through events() / replay
                    r = self._session.get(f"{self.url}/pubsub/head", headers=auth.headers(self.identity), timeout=5)
                    self.last_seq = int(r.json().get("seq") or 0)
                except Exception:
                    self.last_seq = 0
            self._bridge = threading.Thread(target=self._bridge_loop, name="pubsub-bridge", daemon=True)
            self._bridge.start()

    def _bridge_loop(self) -> None:
        backoff = 0.5
        while True:
            try:
                with self._session.get(f"{self.url}/pubsub/stream", params={"after": self.last_seq, "topic": "*"},
                                       headers=auth.headers(self.identity), stream=True, timeout=(5, 60)) as r:
                    r.raise_for_status()
                    self.connected, backoff = True, 0.5
                    for line in r.iter_lines(decode_unicode=True):
                        if not line or not line.startswith("data: "):
                            continue
                        evt = json.loads(line[6:])
                        if evt.get("seq") and evt["seq"] <= self.last_seq:
                            continue
                        self.last_seq = evt.get("seq") or self.last_seq
                        self._ingest(evt)
            except Exception as exc:
                self.connected = False
                log.debug("broker stream interrupted: %s", exc)
                time.sleep(backoff)
                backoff = min(backoff * 2, 5)

    # ------------------------------------------------------------------ inspection
    def events(self, after=0, pattern="*", problem_id=None, limit=300):
        try:
            r = self._session.get(f"{self.url}/pubsub/events", params={"after": after, "topic": pattern, "limit": limit,
                                                                      **({"problem_id": problem_id} if problem_id else {})},
                                  headers=auth.headers(self.identity), timeout=10)
            return r.json()["events"]
        except Exception:
            return super().events(after, pattern, problem_id, limit)

    def tail(self, n=150, pattern="*"):
        try:
            r = self._session.get(f"{self.url}/pubsub/events", params={"tail": n, "topic": pattern},
                                  headers=auth.headers(self.identity), timeout=10)
            return r.json()["events"]
        except Exception:
            return super().tail(n, pattern)

    def subscriptions(self) -> list[dict]:
        local = [dict(s, location="this process") for s in super().subscriptions()]
        try:
            r = self._session.get(f"{self.url}/pubsub/subscriptions", headers=auth.headers(self.identity), timeout=5)
            return local + [dict(s, location="broker") for s in r.json()["subscriptions"]]
        except Exception:
            return local

    def stats(self) -> dict:
        return {**super().stats(), "url": self.url, "connected": self.connected, "last_seq": self.last_seq}
