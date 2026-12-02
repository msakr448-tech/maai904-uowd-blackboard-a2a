"""Agent authentication for A2A and the Pub/Sub broker.

Every principal (agent, controller, web gateway, console) proves its identity with a per-agent credential:

    X-A2A-Agent: <agent name>
    X-A2A-Token: HMAC-SHA256(A2A_SHARED_KEY, "a2a-agent:" + <agent name>)

In-process calls carry the same pair inside the A2A message metadata ({"sender", "auth"}), so the wire format
and the check are identical in both transports. The Blackboard uses the *authenticated* caller as the
provenance of every contribution; a self-declared `source_agent` that differs from the caller is rejected.

The A2A specification leaves authentication to standard HTTP schemes declared in the Agent Card
(`securitySchemes`). Deriving per-agent keys from one master secret keeps the classroom deployment to a single
`.env` value; a production deployment would issue independent credentials (OAuth2 client credentials or mTLS).
"""
from __future__ import annotations

import hashlib
import hmac

from ..config import settings

HEADER_AGENT = "X-A2A-Agent"
HEADER_TOKEN = "X-A2A-Token"

SECURITY_SCHEMES = {
    "agentToken": {
        "type": "apiKey", "in": "header", "name": HEADER_TOKEN,
        "description": f"Per-agent credential; the agent name is sent in the {HEADER_AGENT} header.",
    }
}


def agent_token(agent: str) -> str:
    return hmac.new(settings.a2a_shared_key.encode(), f"a2a-agent:{agent}".encode(), hashlib.sha256).hexdigest()


def verify(agent: str | None, token: str | None) -> bool:
    if not agent or not token:
        return False
    return hmac.compare_digest(agent_token(agent), str(token))


def headers(agent: str) -> dict:
    return {HEADER_AGENT: agent, HEADER_TOKEN: agent_token(agent)}


def from_headers(h) -> str | None:
    """Return the authenticated agent name from request headers, or None."""
    agent = h.get(HEADER_AGENT.lower()) or h.get(HEADER_AGENT)
    token = h.get(HEADER_TOKEN.lower()) or h.get(HEADER_TOKEN)
    return agent if verify(agent, token) else None
