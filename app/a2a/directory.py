"""Agent directory: where each agent lives and what its Agent Card says.

* Local agents are registered in this process's REGISTRY.
* Remote agents (other processes, possibly other languages) are declared in A2A_REMOTE_AGENTS
  ("name=http://host:port,..."). Their cards are discovered over HTTP from the standard well-known path
  and cached, so the controller schedules them exactly like local knowledge sources.
* The Blackboard can be remote too (BLACKBOARD_A2A_BASE) - then agents only ever reach it over HTTP.
"""
from __future__ import annotations

import logging
import threading
import time

from ..config import settings
from .server import REGISTRY

log = logging.getLogger("a2a.directory")
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


def remote_agents() -> dict[str, str]:
    out: dict[str, str] = {}
    for item in (settings.a2a_remote_agents or "").split(","):
        if "=" in item:
            name, url = item.split("=", 1)
            if name.strip() and url.strip():
                out[name.strip()] = url.strip().rstrip("/")
    if settings.blackboard_a2a_base:
        out["blackboard"] = settings.blackboard_a2a_base.rstrip("/")
    return out


def endpoint(agent: str) -> str | None:
    """Base URL for an agent reached over HTTP, or None when it should be dispatched in-process."""
    remote = remote_agents()
    if agent in remote:
        return remote[agent]
    if settings.a2a_mode == "http":
        return settings.a2a_base.rstrip("/")
    if REGISTRY.get(agent) is not None:
        return None
    return None


def remote_card(agent: str, url: str, ttl: float = 30.0) -> dict | None:
    with _lock:
        hit = _cache.get(agent)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    try:
        import requests
        r = requests.get(f"{url}/a2a/{agent}/.well-known/agent-card.json", timeout=3)
        r.raise_for_status()
        card = r.json()
        card.setdefault("x-location", "remote")
        card["x-endpoint"] = url
    except Exception as exc:
        log.warning("agent card discovery failed for %s at %s: %s", agent, url, exc)
        card = None
    with _lock:
        _cache[agent] = (time.time(), card)
    return card


def cards(include_blackboard: bool = False) -> list[dict]:
    """Agent Cards of every reachable agent (local first, then remote)."""
    out = []
    for a in REGISTRY.agents.values():
        if a.name == "blackboard" and not include_blackboard:
            continue
        c = a.card(settings.base_url)
        c["x-location"] = "local"
        out.append(c)
    local = {c["name"] for c in out}
    for name, url in remote_agents().items():
        if name in local or (name == "blackboard" and not include_blackboard):
            continue
        c = remote_card(name, url)
        if c:
            out.append(c)
    return out
