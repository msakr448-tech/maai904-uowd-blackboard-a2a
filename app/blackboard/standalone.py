"""Independent Blackboard A2A server (separate process).

    python -m uvicorn app.blackboard.standalone:app --host 127.0.0.1 --port 8001

Hosts ONLY the BlackboardAgent and its store. Agents (in the agents host, or written in other languages) reach it
over HTTP JSON-RPC with their per-agent credentials. Set PUBSUB_URL to publish change notifications to the
standalone broker so subscribers in other processes are notified; otherwise it uses an embedded broker.
Use a dedicated DB_PATH (e.g. runtime/blackboard.db) to make the ownership boundary explicit.
"""
from __future__ import annotations

import logging

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .. import db
from ..a2a import auth
from ..a2a.server import REGISTRY
from ..config import settings
from ..pubsub import PUBSUB
from .agent import BlackboardAgent

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
REGISTRY.register(BlackboardAgent())


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


async def health(request: Request):
    db.conn()
    return JSONResponse({"status": "ok", "service": "standalone-blackboard", "db": str(settings.db_path.name),
                         "pubsub": PUBSUB.stats()})


async def card(request: Request):
    return JSONResponse(REGISTRY.get("blackboard").card(_base(request)))


async def dispatch(request: Request):
    caller = auth.from_headers(request.headers)
    if not caller:  # HTTP callers must present a valid per-agent credential
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32040, "message": "missing or invalid agent credential (X-A2A-Agent / X-A2A-Token)"}},
                            status_code=401)
    try:
        req = await request.json()
    except Exception:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
    from starlette.concurrency import run_in_threadpool
    res = await run_in_threadpool(REGISTRY.dispatch, "blackboard", req, transport_sender=caller, transport="http")
    return JSONResponse(res)


app = Starlette(routes=[Route("/health", health),
                        Route("/.well-known/agent-card.json", card),
                        Route("/a2a/blackboard/.well-known/agent-card.json", card),
                        Route("/a2a/blackboard", dispatch, methods=["POST"])])
