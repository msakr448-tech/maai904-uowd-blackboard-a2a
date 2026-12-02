"""Standalone Publish/Subscribe broker service.

    python -m uvicorn app.pubsub.service:app --host 127.0.0.1 --port 8002

Endpoints (all require the per-agent credential headers X-A2A-Agent / X-A2A-Token):
    POST /pubsub/publish          {"topic", "payload", "on_behalf_of"?}   -> {"event"}
    GET  /pubsub/stream?after=N   Server-Sent Events: replays events with seq > N, then streams live
    GET  /pubsub/events?after=N&topic=bb.*&problem_id=..                   -> {"events"}
    GET  /pubsub/head                                                     -> {"seq"}
    GET  /pubsub/subscriptions     POST /pubsub/subscriptions  {"pattern", "subscriber"}
    GET  /health
"""
from __future__ import annotations

import asyncio
import json
import logging

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from .. import db
from .. import pubsub as _pkg
from ..a2a import auth
from .broker import LocalBroker

# This process IS the broker: always use an embedded, persistent broker here, whatever PUBSUB_URL says.
PUBSUB = LocalBroker(persist=True)
_pkg.PUBSUB = PUBSUB

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
REMOTE_SUBSCRIBERS: list[dict] = []


def _caller(request: Request) -> str | None:
    return auth.from_headers(request.headers)


def _deny():
    return JSONResponse({"ok": False, "error": "agent authentication required"}, status_code=401)


async def health(request: Request):
    db.conn()
    return JSONResponse({"status": "ok", "service": "pubsub-broker", **PUBSUB.stats()})


async def publish(request: Request):
    caller = _caller(request)
    if not caller:
        return _deny()
    body = await request.json()
    topic = str(body.get("topic") or "").strip()
    if not topic or len(topic) > 120:
        return JSONResponse({"ok": False, "error": "topic required"}, status_code=400)
    obo = body.get("on_behalf_of")
    publisher = caller if not obo or obo == caller else f"{obo}@{caller}"
    evt = PUBSUB.publish(topic, body.get("payload") or {}, publisher)
    return JSONResponse({"ok": True, "event": evt})


async def head(request: Request):
    if not _caller(request):
        return _deny()
    row = db.one("SELECT MAX(seq) seq FROM ps_events")
    return JSONResponse({"seq": (row or {}).get("seq") or 0})


async def events(request: Request):
    if not _caller(request):
        return _deny()
    qp = request.query_params
    if qp.get("tail"):
        return JSONResponse({"events": PUBSUB.tail(int(qp["tail"]), qp.get("topic", "*"))})
    rows = PUBSUB.events(int(qp.get("after", 0)), qp.get("topic", "*"), qp.get("problem_id"), int(qp.get("limit", 300)))
    return JSONResponse({"events": rows})


async def subscriptions(request: Request):
    caller = _caller(request)
    if not caller:
        return _deny()
    if request.method == "POST":
        b = await request.json()
        REMOTE_SUBSCRIBERS.append({"pattern": b.get("pattern", "*"), "subscriber": b.get("subscriber", caller),
                                   "via": caller})
        del REMOTE_SUBSCRIBERS[:-500]
        return JSONResponse({"ok": True})
    return JSONResponse({"subscriptions": PUBSUB.subscriptions() + REMOTE_SUBSCRIBERS})


async def stream(request: Request):
    if not _caller(request):
        return _deny()
    after = int(request.query_params.get("after", 0))
    pattern = request.query_params.get("topic", "*")
    q = PUBSUB.open_stream(pattern)

    async def gen():
        last = after
        try:
            for evt in PUBSUB.events(after, pattern, limit=5000):  # durable replay first
                last = evt["seq"]
                yield f"data: {json.dumps(evt, default=str)}\n\n"
            while not await request.is_disconnected():
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if evt.get("seq") and evt["seq"] <= last:
                    continue
                last = evt.get("seq") or last
                yield f"data: {json.dumps(evt, default=str)}\n\n"
        finally:
            PUBSUB.close_stream(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


app = Starlette(routes=[
    Route("/health", health), Route("/pubsub/publish", publish, methods=["POST"]), Route("/pubsub/head", head),
    Route("/pubsub/events", events), Route("/pubsub/stream", stream),
    Route("/pubsub/subscriptions", subscriptions, methods=["GET", "POST"]),
])
