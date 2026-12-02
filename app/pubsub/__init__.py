"""Publish/Subscribe leg of the hybrid architecture. `PUBSUB` is the broker used by this process:
an embedded `LocalBroker`, or a `RemoteBroker` client when PUBSUB_URL points at the standalone service."""
from __future__ import annotations

import os

from ..config import settings
from .broker import LocalBroker, current_event  # noqa: F401

_url = os.environ.get("PUBSUB_URL", settings.pubsub_url).rstrip("/")
if _url:
    from .remote import RemoteBroker

    PUBSUB: LocalBroker = RemoteBroker(_url, identity=os.environ.get("PUBSUB_IDENTITY", "agent_host"))
else:
    PUBSUB = LocalBroker(persist=True)
