"""Blackboard Console API - the window into the architecture (used by /console.html).

The web server is NOT privileged: it reads and writes the Blackboard through A2A as the `console` principal
(or `human_reviewer` for human arbitration), exactly like any agent, so this works unchanged when the Blackboard
runs as a separate server. Problems are solved by the Controller on a background thread, so the console can watch
the society work live through the Server-Sent Event stream (/api/events).
"""
from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import db, security
from .a2a import auth, directory
from .a2a import protocol as P
from .a2a.client import A2AClient, A2AError
from .a2a.server import REGISTRY
from .blackboard import acl, domains
from .blackboard.controller import CONTROLLER
from .blackboard.schemas import OPERATIONS
from .config import settings
from .pubsub import PUBSUB

log = logging.getLogger("console")
CONSOLE = A2AClient("console")
REVIEWER = A2AClient("human_reviewer")
RUNS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="problem-run")
_running: dict[str, float] = {}
PUBLIC = os.environ.get("CONSOLE_PUBLIC", "false").lower() in ("1", "true", "yes")


def _user(request: Request) -> dict | None:
    u = security.read_session(request.cookies.get(security.SESSION_COOKIE))
    if u and u["role"] in ("admin", "staff"):
        return u
    return {"id": 0, "role": "admin", "full_name": "Evaluator (public console)", "username": "public"} if PUBLIC else None


def _deny():
    return JSONResponse({"ok": False, "error": "Sign in as staff or administrator to use the console"}, status_code=403)


def _err(exc: Exception, status: int = 400):
    if isinstance(exc, A2AError):
        return JSONResponse({"ok": False, "error": str(exc), "code": exc.code, "details": exc.details}, status_code=status)
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=status)


def bb(action: str, client: A2AClient = CONSOLE, **kw) -> dict:
    kw = {k: v for k, v in kw.items() if v is not None}
    return client.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))


def start_run(pid: str) -> None:
    if pid in _running:
        return
    _running[pid] = time.time()

    def job():
        try:
            CONTROLLER.run(pid)
        except Exception:
            log.exception("controller run failed for %s", pid)
        finally:
            _running.pop(pid, None)
    RUNS.submit(job)


# ============================================================================== overview / agents
async def overview(request: Request):
    if not _user(request):
        return _deny()

    def work():
        cards = directory.cards(include_blackboard=True)
        probs = bb("list_problems", limit=500)["problems"]
        by_status: dict = {}
        for p in probs:
            by_status[p["status"]] = by_status.get(p["status"], 0) + 1
        tasks = db.query("SELECT state, COUNT(*) n FROM a2a_tasks GROUP BY state")
        return {
            "agents": len(cards), "problems": len(probs), "by_status": by_status,
            "by_kind": {k: sum(1 for p in probs if p["kind"] == k) for k in domains.DOMAINS},
            "tasks": {r["state"]: r["n"] for r in tasks}, "pubsub": PUBSUB.stats(),
            "topology": {"a2a_mode": settings.a2a_mode,
                         "blackboard": settings.blackboard_a2a_base or "in-process A2A server",
                         "pubsub": settings.pubsub_url or "embedded broker",
                         "remote_agents": directory.remote_agents()},
            "llm": __import__("app.models.hub", fromlist=["HUB"]).HUB.llm.status(),
            "running": list(_running), "controller_live": CONTROLLER.live,
            "domains": [{"kind": d.kind, "title": d.title, "description": d.description,
                         "criteria": [c.label for c in d.criteria]} for d in domains.DOMAINS.values()],
        }
    return JSONResponse(await run_in_threadpool(work))


async def agents(request: Request):
    if not _user(request):
        return _deny()
    cards = await run_in_threadpool(directory.cards, True)
    out = []
    for c in cards:
        act = REGISTRY.activity.get(c["name"], {})
        out.append({"card": c, "activity": act, "access": acl.policy(c["name"]).to_dict()})
    return JSONResponse({"agents": out, "acl": acl.describe(), "subscriptions": PUBSUB.subscriptions()})


# ============================================================================== problems
async def problems(request: Request):
    if not _user(request):
        return _deny()
    qp = request.query_params
    try:
        res = await run_in_threadpool(bb, "list_problems", kind=qp.get("kind") or None, status=qp.get("status") or None,
                                      limit=int(qp.get("limit", 80)))
    except Exception as exc:
        return _err(exc)
    for p in res["problems"]:
        p["running"] = p["problem_id"] in _running
        p["live"] = CONTROLLER.live.get(p["problem_id"])
    return JSONResponse({"problems": res["problems"]})


async def create_problem(request: Request):
    u = _user(request)
    if not u:
        return _deny()
    b = await request.json()
    kind = b.get("kind", "inquiry")
    try:
        if kind == "academic":
            from .services import academic_cases
            pid = await run_in_threadpool(academic_cases.open_case, b.get("student_id"), custom=b.get("custom"),
                                          created_by=u["username"])
        elif kind == "inquiry":
            from .services import flows
            text = (b.get("question") or "").strip()
            if not text:
                return JSONResponse({"ok": False, "error": "question required"}, status_code=400)
            aud = b.get("audience", "visitor")
            persona = None
            if aud in ("student", "staff"):
                row = db.one("SELECT * FROM users WHERE username=?", ("1122334" if aud == "student" else "S10002",))
                persona = security.public_user(row) if row else None
            pid = await run_in_threadpool(flows.open_inquiry, text[:2000], user=persona, session_id="console")
        else:
            return JSONResponse({"ok": False, "error": f"unknown kind '{kind}'"}, status_code=400)
    except (ValueError, A2AError) as exc:
        return _err(exc)
    start_run(pid)
    return JSONResponse({"ok": True, "problem_id": pid})


async def problem_detail(request: Request):
    if not _user(request):
        return _deny()
    pid = request.path_params["pid"]

    def work():
        snap = bb("get_snapshot", problem_id=pid)
        for e in snap["entries"]:  # restricted personal data is shown redacted in the console
            if e.get("sensitivity") == "restricted" and isinstance(e["data"], dict) and e["data"].get("user"):
                e["data"] = dict(e["data"], user={k: e["data"]["user"].get(k) for k in ("role",)} | {"redacted": True})
        tasks = db.query("SELECT task_id,agent,sender,action,state,blocking,created_at,updated_at,duration_ms,result,error "
                         "FROM a2a_tasks WHERE context_id=? ORDER BY created_at", (pid,))
        for t in tasks:
            res = db.loads(t.pop("result"), {}) or {}
            t["note"] = res.get("note") if isinstance(res, dict) else None
            t["reason"] = res.get("reason") if isinstance(res, dict) else None
            t["skipped"] = bool(res.get("skipped")) if isinstance(res, dict) else False
            t["error"] = db.loads(t["error"], None)
        calls = [c for c in list(REGISTRY.calls) if c.get("context") == pid]
        events = PUBSUB.events(0, "*", pid, limit=600)
        spec = domains.spec(snap["problem"]["kind"])
        return {"snapshot": snap, "tasks": tasks, "calls": calls[-400:], "events": events,
                "running": pid in _running, "live": CONTROLLER.live.get(pid),
                "domain": {"kind": spec.kind, "title": spec.title, "criteria": [c.label for c in spec.criteria],
                           "final_topic": spec.final_topic},
                "providers": sorted({n for c in directory.cards() for n in ((c.get("x-blackboard") or {}).get("provides") or [])
                                     if snap["problem"]["kind"] in ((c.get("x-blackboard") or {}).get("domains") or [])})}
    try:
        return JSONResponse(await run_in_threadpool(work))
    except Exception as exc:
        return _err(exc, 404 if "unknown problem" in str(exc) else 400)


async def history(request: Request):
    if not _user(request):
        return _deny()
    try:
        res = await run_in_threadpool(bb, "get_history", entry_id=request.path_params["eid"])
        return JSONResponse(res)
    except Exception as exc:
        return _err(exc, 404)


async def iterate(request: Request):
    """A human operator asks the society for more knowledge -> a request entry -> the controller iterates again."""
    u = _user(request)
    if not u:
        return _deny()
    pid = request.path_params["pid"]
    b = await request.json()
    need = (b.get("need") or "").strip()
    if not need:
        return JSONResponse({"ok": False, "error": "need required"}, status_code=400)

    def work():
        e = bb("write_blackboard", problem_id=pid, knowledge_type="request", topic=f"request:{need}",
               data={"need": need, "reason": (b.get("reason") or f"requested by {u['full_name']} in the console")[:300],
                     "target": b.get("target") or None, "requested_by_human": u.get("username")})
        return e["entry"]
    try:
        entry = await run_in_threadpool(work)
    except Exception as exc:
        return _err(exc)
    start_run(pid)
    return JSONResponse({"ok": True, "request": entry})


async def resolve(request: Request):
    u = _user(request)
    if not u:
        return _deny()
    b = await request.json()
    try:
        res = await run_in_threadpool(bb, "resolve_conflict", REVIEWER, problem_id=request.path_params["pid"],
                                      conflict_id=request.path_params["cid"], decision=b.get("decision", "accept"),
                                      winner_entry_id=b.get("winner_entry_id"),
                                      rationale=f"{(b.get('rationale') or '').strip()} (human reviewer: {u['full_name']})")
        return JSONResponse({"ok": True, **res})
    except Exception as exc:
        return _err(exc)


async def scenarios(request: Request):
    from .services import engagement
    return JSONResponse({"scenarios": engagement.scenarios()})


# ============================================================================== A2A operations playground
PLAYGROUND_IDENTITIES = ("console", "human_reviewer", "anonymous")


async def playground(request: Request):
    """Send a real JSON-RPC message/send to an agent and return the raw request and response.

    Identities: console / human_reviewer (authenticated), or anonymous (no credential) to demonstrate access control.
    The payload may claim any source_agent - the Blackboard rejects claims that differ from the caller."""
    u = _user(request)
    if not u or u.get("role") != "admin":
        return JSONResponse({"ok": False, "error": "Administrator only"}, status_code=403)
    b = await request.json()
    identity = b.get("identity", "console")
    if identity not in PLAYGROUND_IDENTITIES:
        return JSONResponse({"ok": False, "error": f"identity must be one of {PLAYGROUND_IDENTITIES}"}, status_code=400)
    agent = b.get("agent", "blackboard")
    payload = b.get("payload")
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "payload must be a JSON object"}, status_code=400)
    msg = P.data_message(payload, context_id=payload.get("problem_id"),
                         sender=None if identity == "anonymous" else identity,
                         auth_token=None if identity == "anonymous" else auth.agent_token(identity))
    rpc = P.rpc_request("message/send", {"message": msg, "configuration": {"blocking": True}})

    def work():
        url = directory.endpoint(agent)
        if url:
            import requests
            hdrs = {"Content-Type": "application/json", **({} if identity == "anonymous" else auth.headers(identity))}
            return requests.post(f"{url}/a2a/{agent}", data=json.dumps(rpc), headers=hdrs, timeout=60).json()
        return json.loads(json.dumps(REGISTRY.dispatch(agent, json.loads(json.dumps(rpc))), default=str))
    shown = json.loads(json.dumps(rpc))
    if shown["params"]["message"].get("metadata", {}).get("auth"):
        shown["params"]["message"]["metadata"]["auth"] = "<per-agent credential>"
    t0 = time.perf_counter()
    resp = await run_in_threadpool(work)
    return JSONResponse({"request": shown, "response": resp, "ms": round((time.perf_counter() - t0) * 1000, 1),
                         "operations": list(OPERATIONS)})


async def operations(request: Request):
    return JSONResponse({"operations": {k: {"description": d, "schema": m.model_json_schema()}
                                        for k, (m, d) in OPERATIONS.items()}})


async def events_poll(request: Request):
    if not _user(request):
        return _deny()
    qp = request.query_params
    if qp.get("tail"):
        return JSONResponse({"events": await run_in_threadpool(PUBSUB.tail, int(qp["tail"]), qp.get("topic", "*")),
                             "stats": PUBSUB.stats()})
    rows = await run_in_threadpool(PUBSUB.events, int(qp.get("after", 0)), qp.get("topic", "*"),
                                   qp.get("problem_id") or None, int(qp.get("limit", 200)))
    return JSONResponse({"events": rows, "stats": PUBSUB.stats()})


async def tasks(request: Request):
    if not _user(request):
        return _deny()
    rows = db.query("SELECT task_id,context_id,agent,sender,action,state,blocking,created_at,duration_ms FROM a2a_tasks "
                    "ORDER BY created_at DESC LIMIT 150")
    return JSONResponse({"tasks": rows, "calls": list(REGISTRY.calls)[-200:]})


routes = [
    Route("/api/console/overview", overview), Route("/api/console/agents", agents),
    Route("/api/console/problems", problems), Route("/api/console/problems", create_problem, methods=["POST"]),
    Route("/api/console/problems/{pid}", problem_detail),
    Route("/api/console/problems/{pid}/iterate", iterate, methods=["POST"]),
    Route("/api/console/problems/{pid}/conflicts/{cid}/resolve", resolve, methods=["POST"]),
    Route("/api/console/history/{eid}", history), Route("/api/console/scenarios", scenarios),
    Route("/api/console/playground", playground, methods=["POST"]), Route("/api/console/operations", operations),
    Route("/api/console/events", events_poll), Route("/api/console/tasks", tasks),
]
