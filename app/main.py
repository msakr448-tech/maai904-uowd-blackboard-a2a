"""MY|UOWD Digital Campus - web server (Starlette ASGI, the engine FastAPI is built on).

Run:  python run.py        (or)   uvicorn app.main:app --reload
Then open http://localhost:8000
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import hmac
import time
import uuid

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from . import db, security, console_api, platform_api, vcentre_api
from .services import biometrics
from .a2a import auth as a2a_auth
from .a2a.server import REGISTRY
from .agents.registry import build
from .blackboard.events import BUS
from .config import ROOT, settings
from .models.hub import HUB
from .services import departments as deps
from .services import flows
from .services import tickets as ticket_svc
from .services import live_support
from .services import governance
from starlette.websockets import WebSocket, WebSocketDisconnect

logging.basicConfig(level=getattr(logging, __import__("os").environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO), format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
log = logging.getLogger("app")
WEB = ROOT / "app" / "web"


# ============================================================================== helpers
def ok(data=None, status: int = 200) -> JSONResponse:
    return JSONResponse(data if data is not None else {"ok": True}, status_code=status)


def err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=status)


def current_user(request: Request) -> dict | None:
    return security.read_session(request.cookies.get(security.SESSION_COOKIE))


def require(request: Request, roles: tuple[str, ...] = ("student", "staff", "admin")) -> dict | None:
    u = current_user(request)
    return u if u and u["role"] in roles else None


async def body(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


def client_key(request: Request) -> str:
    return request.client.host if request.client else "local"


# ============================================================================== health / status
async def health(request: Request):
    return ok({"status": "ok", "time": time.time()})


async def status(request: Request):
    st = await run_in_threadpool(HUB.status) if settings.legacy_features else {"llm": await run_in_threadpool(HUB.llm.status), "kb_articles": len(HUB.kb.articles), "website_pages": len(HUB.kb.pages)}
    st["agents"] = len(REGISTRY.agents)
    st["a2a_mode"] = settings.a2a_mode
    st["subscriptions"] = len(BUS.subscriptions())
    st["pubsub"] = BUS.stats()
    st["blackboard"] = settings.blackboard_a2a_base or "in-process"
    return ok(st)


# ============================================================================== chat
async def chat(request: Request):
    b = await body(request)
    text = (b.get("message") or "").strip()
    if not text:
        return err("Empty message")
    if not security.chat_limiter.allow(client_key(request)):
        return err("Too many messages - please wait a minute.", 429)
    user = current_user(request)
    audience = ("staff" if user["role"] in ("staff", "admin") else "student") if user else "visitor"
    res = await run_in_threadpool(flows.chat, text, user=user, audience=audience,
                                  session_id=b.get("session_id") or uuid.uuid4().hex, history=[{"role":h.get("role"),"text":str(h.get("text") or h.get("content") or "")[:2000]} for h in (b.get("history") or [])[-6:] if isinstance(h,dict)],
                                  page=b.get("page"))
    if not settings.legacy_features:
        cards = res.pop("action_cards", []) or []
        if any(c.get("href", "").split("#")[0] in {"/recover.html", "/verify.html", "/documents.html"} for c in cards):
            res = {**res, "answer": "This request needs assistance from the appropriate university team. You can request support here.", "status": "needs_human", "decision": {"kind": "offer_handoff", "department": "it_services" if any(c.get("href") == "/recover.html" for c in cards) else "registry"}}
    return ok(res)


async def feedback(request: Request):
    b = await body(request)
    db.execute("INSERT INTO feedback(problem_id,helpful,comment,created_at) VALUES (?,?,?,?)",
               (b.get("problem_id"), 1 if b.get("helpful") else 0, (b.get("comment") or "")[:500], db.now()))
    db.metric("feedback", 1, helpful=bool(b.get("helpful")))
    if not b.get("helpful") and b.get("problem_id"):
        try:
            p = (await run_in_threadpool(console_api.bb, "list_problems", limit=500))["problems"]
            p = next((x for x in p if x["problem_id"] == b["problem_id"]), None)
        except Exception:
            p = None
        if p:
            BUS.publish("gap.detected", {"problem_id": p["problem_id"], "department": None, "audience": p["audience"],
                                         "question": p["summary"], "reason": "user marked unhelpful"}, "feedback")
    return ok()


# ============================================================================== tickets
async def raise_ticket(request: Request):
    b = await body(request)
    user = current_user(request)
    fields = b.get("fields") or {}
    if not user:
        if not fields.get("personal_email") or not fields.get("full_name"):
            return err("Name and email are required.")
        if not fields.get("consent"):
            return err("Please tick the consent box so the department can contact you.")
    from .a2a.client import A2AClient
    res = await run_in_threadpool(A2AClient("gateway_agent").send, "escalation_agent",
                                  {"action": "raise_ticket", "department": b.get("department"), "fields": fields,
                                   "user": user, "audience": "student" if user else "visitor",
                                   "problem_id": b.get("problem_id"), "kind": (b.get("kind") or "refer").replace("collect_then_", ""),
                                   "question": b.get("question", "")})
    return ok(res)


async def submit_request(request: Request):
    """Student / visitor form: a request, complaint, appeal or enquiry sent straight to a department queue.
    department "auto" lets the routing model choose the department from the text."""
    b = await body(request)
    user = current_user(request)
    cat = b.get("category") if b.get("category") in ticket_svc.CATEGORIES else None
    subject = (b.get("subject") or "").strip()[:200]
    desc = (b.get("description") or "").strip()[:4000]
    if not subject or not desc:
        return err("Please give a subject and describe your request.")
    if not user and (not b.get("full_name") or not b.get("email") or not b.get("consent")):
        return err("Name, email and consent are required when you are not signed in.")
    dep_id = b.get("department") or "auto"
    routed = False
    if dep_id == "auto":
        from .services import evidence
        aud = ("staff" if user["role"] in ("staff", "admin") else "student") if user else "visitor"
        allowed = [d["id"] for d in deps.all_departments() if aud in d["audience"] or aud == "staff"]
        keyword = [d for d in evidence.departments_for(f"{subject} {desc}") if d in allowed]
        ranked = [d for d, _ in HUB.router.predict(f"{subject} {desc}", k=3) if d in allowed]
        dep_id = (keyword or ranked or ["registry" if user else "admissions"])[0]
        routed = True
    if not deps.department(dep_id):
        return err("Unknown department")
    requester = user or {"full_name": b.get("full_name"), "email": b.get("email")}
    t = ticket_svc.create(dep_id, subject, desc, fields={"submitted_via": "request form"}, requester=requester,
                          audience=("student" if user and user["role"] == "student" else (user or {}).get("role", "visitor")),
                          decision="request_form", priority="P2" if cat == "complaint" else "P3", category=cat)
    out = {"ticket": {"id": t["id"], "department": t["department_name"], "department_id": t["department"],
                      "category": t["category_name"], "status": t["status"]}, "auto_routed": routed}
    if not user:
        out["token"] = live_support.serializer.dumps({"case": t["id"], "role": "guest_case"})  # private case link
    return ok(out)


async def my_tickets(request: Request):
    u = require(request)
    if not u:
        return err("Sign in required", 401)
    return ok({"tickets": ticket_svc.for_user(u["id"])})


async def ticket_detail(request: Request):
    u = current_user(request)
    t = ticket_svc.get(request.path_params["tid"])
    if not t:
        return err("Not found", 404)
    operator = bool(u and (u["role"] == "admin" or (u["role"] == "staff" and t["department"] == u.get("department"))))
    owner = bool(u and t["requester_user_id"] == u["id"])
    guest = not u and live_support.guest_case_access(t, request.query_params.get("token"))
    if not (operator or owner or guest):
        return err("Not found", 404)
    if not operator or request.query_params.get("view") == "requester":
        t["messages"] = [m for m in t["messages"] if not m["internal"]]
        t.pop("fields", None)
    return ok(t)


async def ticket_reply_student(request: Request):
    u = current_user(request)
    t = ticket_svc.get(request.path_params["tid"])
    b = await body(request)
    if not t or not ((u and t["requester_user_id"] == u["id"]) or (not u and live_support.guest_case_access(t, b.get("token")))):
        return err("Not found", 404)
    if not str(b.get("body") or "").strip():
        return err("Message required")
    ticket_svc.add_message(t["id"], (u or {}).get("full_name") or t["requester_name"], "requester", str(b["body"])[:2000])
    ticket_svc.update(t["id"], status="open")
    return ok()


# ============================================================================== live human handoff (demo only)
async def live_presence(request: Request):
    u = require(request, ("staff", "admin"))
    if not u or not u.get("department"):
        return err("Department staff sign-in required", 403)
    return ok(live_support.heartbeat(u))


async def live_offline(request: Request):
    u = require(request, ("staff", "admin"))
    if not u: return err("Staff only", 403)
    db.execute("DELETE FROM live_presence WHERE user_id=?", (u["id"],))
    return ok()


async def live_start(request: Request):
    b = await body(request)
    try:
        data = live_support.start(b.get("department", "registry"), b.get("question", "")[:1500],
                                  current_user(request), name=b.get("name", ""), email=b.get("email", ""),
                                  consent=b.get("consent") is True)
        return ok(data)
    except ValueError as exc:
        return err(str(exc))


async def live_queue(request: Request):
    u = require(request, ("staff", "admin"))
    return ok({"sessions": live_support.queue(u)}) if u else err("Staff only", 403)


async def live_accept(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    try:
        return ok(live_support.accept(request.path_params["sid"], u))
    except PermissionError:
        return err("Forbidden", 403)


async def live_messages(request: Request):
    try:
        return ok(live_support.messages(request.path_params["sid"], current_user(request),
                                        request.query_params.get("token"),
                                        int(request.query_params.get("since", "0"))))
    except (ValueError, PermissionError):
        return err("Not authorised", 403)


async def live_send(request: Request):
    b = await body(request)
    try:
        return ok(live_support.post(request.path_params["sid"], current_user(request), b.get("message", ""),
                                    token=b.get("token")))
    except PermissionError:
        return err("Forbidden", 403)
    except ValueError as exc:
        return err(str(exc))


async def live_close(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    try:
        return ok(live_support.close(request.path_params["sid"], u))
    except PermissionError:
        return err("Forbidden", 403)


async def live_websocket(websocket: WebSocket):
    sid = websocket.path_params["sid"]
    user = security.read_session(websocket.cookies.get(security.SESSION_COOKIE))
    token = websocket.query_params.get("token")
    if not live_support.permitted(sid, user, token):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    last = 0
    try:
        while True:
            update = live_support.messages(sid, user, token, last)
            for m in update["messages"]:
                await websocket.send_json(m)
                last = m["id"]
            try:
                incoming = await asyncio.wait_for(websocket.receive_json(), timeout=1)
                if isinstance(incoming, dict) and incoming.get("message"):
                    live_support.post(sid, user, incoming["message"], token=token)
            except asyncio.TimeoutError:
                pass
            except ValueError:
                await websocket.send_json({"error": "Message rejected"})
            except PermissionError:
                await websocket.close(code=1008)
                return
    except WebSocketDisconnect:
        return


# ============================================================================== auth
async def login(request: Request):
    if not security.auth_limiter.allow(client_key(request)):
        return err("Too many attempts. Try again in a few minutes.", 429)
    b = await body(request)
    ident = (b.get("username") or "").strip().lower()
    u = db.one("SELECT * FROM users WHERE (lower(username)=? OR lower(email)=? OR lower(uow_username)=?) AND status='active'",
               (ident, ident, ident))
    lk = await run_in_threadpool(biometrics.lockout, ident)
    if lk["locked"]:
        return err("Too many failed sign-in attempts. The account is temporarily locked; try again later.", 423)
    if not u or not security.verify_password(b.get("password") or "", u["password_hash"]):
        await run_in_threadpool(lambda: biometrics.record(ident, "password", False, user_id=(u or {}).get("id"),
                                                          reason="wrong password", ip=client_key(request)))
        return err("Incorrect username or password.", 401)
    await run_in_threadpool(lambda: biometrics.record(ident, "password", True, user_id=u["id"], reason="ok",
                                                      ip=client_key(request)))
    resp = ok({"user": security.public_user(u)})
    resp.set_cookie(security.SESSION_COOKIE, security.make_session(u), httponly=True, samesite="lax",
                    max_age=security.SESSION_MAX_AGE)
    return resp


async def logout(request: Request):
    resp = ok()
    resp.delete_cookie(security.SESSION_COOKIE)
    return resp


async def me(request: Request):
    return ok({"user": current_user(request)})


async def face_login(request: Request):
    if not security.auth_limiter.allow(client_key(request)):
        return err("Too many attempts.", 429)
    b = await body(request)
    u = db.one("SELECT * FROM users WHERE username=? OR lower(uow_username)=?", (b.get("username", ""), (b.get("username") or "").lower()))
    if not u or not u["face_embedding"]:
        return err("Face sign-in is not set up for this account. Sign in with your password and enrol your face in the portal.")
    res = await run_in_threadpool(flows.identity_live, None, b.get("frames") or {}, claimed=u, purpose="login")
    if not res["verified"]:
        return ok({"ok": False, **res})
    resp = ok({"ok": True, **res, "user": security.public_user(u)})
    resp.set_cookie(security.SESSION_COOKIE, security.make_session(u, "face"), httponly=True, samesite="lax",
                    max_age=security.SESSION_MAX_AGE)
    return resp


# ============================================================================== identity
async def identity_start(request: Request):
    b = await body(request)
    u = current_user(request)
    claimed = None
    if not settings.legacy_features:   # signed-in only; students may check only their own card, staff/admin any card
        if not u:
            return err("Sign in required", 401)
        if b.get("username") and b["username"].strip() != u["username"] and u["role"] not in ("staff", "admin"):
            return err("You can only verify your own ID card.", 403)
    if b.get("username"):
        claimed = db.one("SELECT * FROM users WHERE username=?", (b["username"].strip(),))
    elif u:
        claimed = db.one("SELECT * FROM users WHERE id=?", (u["id"],))
    if not claimed:
        return err("Unknown student/staff number.")
    if not b.get("card_image"):
        return err("Please scan or upload your ID card.")
    try:
        res = await run_in_threadpool(flows.identity_start, claimed, b.get("purpose", "verify"), b["card_image"])
    except ValueError as exc:
        return err(str(exc))
    return ok(res)


async def identity_live(request: Request):
    b = await body(request)
    if not b.get("verification_id"):
        return err("verification_id missing")
    res = await run_in_threadpool(flows.identity_live, b["verification_id"], b.get("frames") or {})
    return ok(res)


async def identity_enrol(request: Request):
    u = require(request)
    if not u:
        return err("Sign in required", 401)
    b = await body(request)
    res = await run_in_threadpool(flows.enrol_face, u["id"], b.get("image") or "")
    return ok(res)


async def identity_card(request: Request):
    u = require(request)
    if not u:
        return err("Sign in required", 401)
    png = await run_in_threadpool(flows.id_card_png, u["id"])
    return Response(png, media_type="image/png",
                    headers={"Content-Disposition": f"inline; filename=uowd-id-{u['username']}-SPECIMEN.png"})


# ============================================================================== recovery
async def recovery(request: Request):
    step = request.path_params["step"]
    if not security.auth_limiter.allow(client_key(request) + step):
        return err("Too many attempts. Try again later.", 429)
    b = await body(request)
    from .a2a.client import A2AClient
    action = {"start": "start", "send-code": "send_code", "verify-code": "verify_code", "reset": "reset"}.get(step)
    if not action:
        return err("unknown step", 404)
    res = await run_in_threadpool(A2AClient("gateway_agent").send, "account_recovery_agent", {"action": action, **b})
    return ok(res)


# ============================================================================== documents
async def doc_verify(request: Request):
    b = await body(request)
    if not b.get("image"):
        return err("Upload an image of the document.")
    try:
        res = await run_in_threadpool(flows.verify_document, b["image"], b.get("code", ""), current_user(request))
    except ValueError as exc:
        return err(str(exc))
    return ok(res)


async def doc_samples(request: Request):
    d = settings.runtime_dir / "samples"
    return ok({"samples": sorted(p.name for p in d.glob("*.jpg")) if d.exists() else []})


async def doc_sample_file(request: Request):
    p = settings.runtime_dir / "samples" / request.path_params["name"]
    if not p.exists() or p.parent != settings.runtime_dir / "samples":
        return err("Not found", 404)
    return FileResponse(p)


# ============================================================================== appointments
async def appt_slots(request: Request):
    from .a2a.client import A2AClient
    dep = request.query_params.get("department", "careers")
    return ok(A2AClient("gateway_agent").send("appointment_agent", {"action": "slots", "department": dep}))


async def appt_book(request: Request):
    u = require(request)
    if not u:
        return err("Sign in required", 401)
    b = await body(request)
    from .a2a.client import A2AClient
    return ok(A2AClient("gateway_agent").send("appointment_agent", {"action": "book", "user_id": u["id"], **b}))


async def my_appts(request: Request):
    u = require(request)
    if not u:
        return err("Sign in required", 401)
    rows = db.query("SELECT * FROM appointments WHERE user_id=? ORDER BY slot", (u["id"],))
    for r in rows:
        r["department_name"] = deps.name(r["department"])
    return ok({"appointments": rows})


# ============================================================================== departments / search
async def departments(request: Request):
    kb = HUB.kb
    out = []
    for d in deps.all_departments():
        n = sum(1 for a in kb.articles if a["department"] == d["id"])
        out.append({**{k: d.get(k) for k in ("id", "name", "icon", "summary", "audience", "sla_hours", "restricted")},
                    "contact": deps.verified_contact(d["id"]), "articles": n})
    return ok({"university": deps.university(), "departments": out})


async def department_detail(request: Request):
    d = deps.department(request.path_params["dep"])
    if not d:
        return err("Unknown department", 404)
    u = current_user(request)
    aud = "staff" if u and u["role"] != "student" else ("student" if u else "public")
    # public department pages show student + visitor FAQs; staff-only content needs a staff session
    allowed = {"staff": {"staff", "student", "visitor"}, "student": {"student", "visitor"}, "public": {"visitor"}}[aud]
    arts = [{"id": a["id"], "question": a["question"], "answer": a["answer"], "steps": a.get("steps", []),
             "links": a.get("links", []), "verified": a.get("verified"), "audience": a.get("audience"),
             "escalation": (a.get("escalation") or {}).get("action", "none"), "source": a.get("source")}
            for a in HUB.kb.articles if a["department"] == d["id"] and allowed & set(a.get("audience", []))]
    links = [l for l in HUB.kb.links if l["department"] == d["id"]]
    return ok({"department": {k: d.get(k) for k in ("id", "name", "icon", "summary", "audience", "sla_hours")},
               "contact": deps.verified_contact(d["id"]), "articles": arts, "links": links, "audience": aud})


async def search(request: Request):
    q = request.query_params.get("q", "")
    u = current_user(request)
    aud = ("staff" if u["role"] != "student" else "student") if u else "visitor"
    arts = [{"id": a["id"], "question": a["question"], "department": a["department"], "score": round(s, 3),
             "department_name": deps.name(a["department"])} for a, s in HUB.kb.search(q, audience=aud, k=8) if s > 0.08]
    links = [{"title": l["title"], "url": l["url"], "verified": l["verified"], "score": round(s, 3)}
             for l, s in HUB.kb.search_links(q, audience=aud, k=5) if s > 0.08]
    return ok({"articles": arts, "links": links})


# ============================================================================== staff console
async def staff_queue(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    if u["role"] == "staff" and not u.get("department"):
        return err("Staff department not assigned", 403)
    dep = request.query_params.get("department") if u["role"] == "admin" else u["department"]
    if dep == "all":
        dep = None
    cat = request.query_params.get("category") or None
    tickets = ticket_svc.queue(dep, request.query_params.get("status") or None, cat)
    everything = ticket_svc.queue(dep)  # counts are for the whole visible queue, not only the filtered view
    counts: dict = {}
    for t in everything:
        counts[t["category"]] = counts.get(t["category"], 0) + 1
    return ok({"tickets": tickets, "department": dep, "category": cat, "category_counts": counts,
               "categories": ticket_svc.CATEGORIES, "total": len(everything)})


async def staff_ticket_update(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    tid = request.path_params["tid"]
    existing = ticket_svc.get(tid)
    if not existing or (u["role"] == "staff" and existing["department"] != u.get("department")):
        return err("Not found", 404)
    if b.get("department") and u["role"] != "admin":
        return err("Only an administrator can transfer a case to another department", 403)
    t = ticket_svc.update(tid, status=b.get("status"), reply=b.get("reply"), author=u["full_name"],
                          assigned_to=b.get("assign_to"), category=b.get("category"),
                          department_id=b.get("department"))
    if b.get("internal_note"):
        ticket_svc.add_message(tid, u["full_name"], "staff", b["internal_note"], internal=True)
    proposal = None
    if b.get("promote_to_kb") and b.get("reply") and t:
        try:
            proposal = governance.propose_kb(u, t["department"], b.get("kb_question") or t["subject"],
                                              b["reply"], b.get("audience") or ["student"], ticket_id=tid)
        except (ValueError, PermissionError) as exc:
            return err(str(exc))
    return ok({"ticket": ticket_svc.get(tid), "kb_proposal": proposal})


def _propose_kb(dep: str, question: str, answer: str, u: dict, audience: list[str]) -> str:
    """Only creates a proposal; a different authorised reviewer must approve it."""
    return governance.propose_kb(u, dep, question, answer, audience)["id"]


async def staff_gaps(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    st = request.query_params.get("status", "open")
    if u["role"] == "staff" and not u.get("department"):
        return err("Staff department not assigned", 403)
    dep = request.query_params.get("department") if u["role"] == "admin" else u.get("department")
    sql, p = "SELECT * FROM knowledge_gaps WHERE status=?", [st]
    if dep and dep != "all":
        sql += " AND department=?"
        p.append(dep)
    return ok({"gaps": db.query(sql + " ORDER BY created_at DESC LIMIT 200", p)})


async def staff_gap_update(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    gid = int(request.path_params["gid"])
    g = db.one("SELECT * FROM knowledge_gaps WHERE id=?", (gid,))
    if not g or (u["role"] == "staff" and g["department"] != u.get("department")):
        return err("Not found", 404)
    res = None
    if b.get("answer"):
        try:
            res = _propose_kb(g["department"] or "registry", b.get("question") or g["question_redacted"],
                              b["answer"], u, b.get("audience") or [g["audience"] or "student"])
        except (PermissionError, ValueError) as exc:
            return err(str(exc))
    db.execute("UPDATE knowledge_gaps SET status=?, resolution=?, reviewed_at=? WHERE id=?",
               (b.get("status", "reviewed"), b.get("resolution") or (f"proposed {res} (pending review)" if res else ""), db.now(), gid))
    return ok({"kb_id": res})


async def staff_reviews(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    try:
        return ok({"reviews": governance.list_reviews(u, request.query_params.get("status", "pending"))})
    except PermissionError as exc:
        return err(str(exc), 403)


async def staff_review_decision(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok({"review": governance.decide_review(request.path_params["rid"], u,
                   b.get("action", ""), text=b.get("text", ""), reason=b.get("reason", ""))})
    except PermissionError as exc:
        return err(str(exc), 403)
    except KeyError:
        return err("Unknown review", 404)
    except ValueError as exc:
        return err(str(exc))


async def staff_proposals(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    try:
        return ok({"proposals": governance.list_proposals(u, request.query_params.get("status", "pending"))})
    except PermissionError as exc:
        return err(str(exc), 403)


async def staff_propose_kb(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok({"proposal": governance.propose_kb(u, b.get("department", u.get("department")),
                  b.get("question", ""), b.get("answer", ""), b.get("audience") or ["student"],
                  b.get("ticket_id"))})
    except PermissionError as exc:
        return err(str(exc), 403)
    except ValueError as exc:
        return err(str(exc))


async def staff_proposal_decision(request: Request):
    u = require(request, ("staff", "admin"))
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok({"proposal": governance.decide_proposal(request.path_params["kid"], u,
                    b.get("action", ""), reason=b.get("reason", ""))})
    except PermissionError as exc:
        return err(str(exc), 403)
    except KeyError:
        return err("Unknown proposal", 404)
    except ValueError as exc:
        return err(str(exc))


async def staff_governance_metrics(request: Request):
    u = require(request, ("admin",))
    if not u:
        return err("Admin only", 403)
    review_states = db.query("SELECT status,department,COUNT(*) AS n FROM human_reviews GROUP BY status,department")
    proposals = db.query("SELECT status,department,COUNT(*) AS n FROM kb_proposals GROUP BY status,department")
    overdue = db.query("SELECT department,COUNT(*) n FROM tickets WHERE sla_due<? AND status NOT IN ('resolved','closed') GROUP BY department", (db.now(),))
    return ok({"reviews": review_states, "kb_proposals": proposals, "overdue_cases": overdue})


async def staff_knowledge(request: Request):
    u = require(request, ("staff", "admin"))
    if not u: return err("Staff only", 403)
    allowed = lambda a: u["role"] == "admin" or a.get("department") == u.get("department")
    articles = [{k:a.get(k) for k in ("id","question","answer","department","audience","verified","source","review_date")} for a in HUB.kb.articles if allowed(a)]
    pages = [{k:a.get(k) for k in ("id","title","url","department","fetched_at","verified")} for a in HUB.kb.pages if allowed(a)]
    links = [{k:a.get(k) for k in ("title","url","department","verified")} for a in HUB.kb.links if allowed(a)]
    return ok({"articles": articles, "pages": pages, "links": links, "version": HUB.kb.version})


async def technical_model(request: Request):
    if not require(request, ("admin",)): return err("Admin only", 403)
    return ok({"status": await run_in_threadpool(HUB.llm.status), "usage": HUB.llm.usage_snapshot(), "enabled": settings.llm_enabled,
               "model": settings.llm_model, "fast_model": settings.llm_fast_model, "transport": settings.a2a_mode,
               "blackboard": settings.blackboard_a2a_base or "in-process", "website_pages": len(HUB.kb.pages)})


async def staff_reindex(request: Request):
    u = require(request, ("admin",))
    if not u:
        return err("Staff only", 403)
    await run_in_threadpool(HUB.reload)
    return ok({"kb_version": HUB.kb.version, "articles": len(HUB.kb.articles)})


# ============================================================================== blackboard / A2A
async def bb_problems(request: Request):
    """Legacy endpoint (old technical page) - now served through A2A like every other Blackboard read."""
    if not console_api._user(request):
        return err("Staff or admin only", 403)
    res = await run_in_threadpool(console_api.bb, "list_problems", kind=request.query_params.get("kind") or None, limit=60)
    return ok({"problems": res["problems"]})


async def bb_snapshot(request: Request):
    pid = request.path_params["pid"]
    u = current_user(request)
    try:
        snap = await run_in_threadpool(console_api.bb, "get_snapshot", problem_id=pid)
    except Exception:
        return err("Unknown problem", 404)
    if not u or (u["role"] not in ("admin", "staff") and snap["problem"].get("owner_user_id") != u["id"]):
        return err("Not authorised", 403)
    for e in snap["entries"]:
        if e.get("sensitivity") == "restricted" and u["role"] != "admin":
            e["data"] = {"redacted": True}
    return ok(snap)


async def agents(request: Request):
    from .a2a import directory
    return ok({"agents": await run_in_threadpool(directory.cards, True)})


async def a2a_calls(request: Request):
    if not console_api._user(request):
        return err("Staff or admin only", 403)
    return ok({"calls": list(REGISTRY.calls)[-200:], "events": list(BUS.recent)[-100:], "subscriptions": BUS.subscriptions()})


async def a2a_card(request: Request):
    name = request.path_params.get("agent", "blackboard")
    a = REGISTRY.get(name)
    base = str(request.base_url).rstrip("/")
    return ok(a.card(base)) if a else err("Unknown agent", 404)


async def a2a_rpc(request: Request):
    """A2A JSON-RPC endpoint for every agent hosted in this process. The caller proves its identity with the per-agent
    credential headers; the registry binds that identity to the task (provenance, access control)."""
    caller = a2a_auth.from_headers(request.headers)
    if not caller:  # HTTP callers must present a valid per-agent credential
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32040, "message": "missing or invalid agent credential (X-A2A-Agent / X-A2A-Token)"}},
                            status_code=401)
    try:
        rpc = await request.json()
    except Exception:
        return ok({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
    res = await run_in_threadpool(REGISTRY.dispatch, request.path_params["agent"], rpc, transport_sender=caller,
                                  transport="http")
    return ok(res)


async def events(request: Request):
    """Live Server-Sent-Event stream of the Pub/Sub broker for the console (staff / admin)."""
    if not console_api._user(request):
        return err("Staff or admin only", 403)
    pattern = request.query_params.get("topic", "*")
    q = BUS.open_stream(pattern)

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(evt, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            BUS.close_stream(q)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ============================================================================== dev inbox
async def inbox(request: Request):
    if not require(request, ("admin",)):
        return err("Demo mail inbox restricted to administrator", 403)
    to = request.query_params.get("to")
    sql, p = "SELECT id,to_addr,subject,body,created_at,read FROM mail", []
    if to:
        sql += " WHERE to_addr=?"
        p.append(to)
    return ok({"mail": db.query(sql + " ORDER BY id DESC LIMIT 100", p)})


# ============================================================================== metrics
def _summary() -> dict:
    since = db.now() - 7 * 86400
    q = lambda name: db.query("SELECT value, labels FROM metrics_events WHERE name=? AND created_at>?", (name, since))  # noqa: E731
    lat = sorted(r["value"] for r in q("chat_latency_ms"))
    decisions: dict = {}
    for r in q("chat_latency_ms"):
        k = db.loads(r["labels"], {}).get("decision") or "unknown"
        decisions[k] = decisions.get(k, 0) + 1
    fb = q("feedback")
    helpful = sum(1 for r in fb if db.loads(r["labels"], {}).get("helpful"))
    agent_lat: dict = {}
    for r in q("agent_latency_ms"):
        a = db.loads(r["labels"], {}).get("agent")
        agent_lat.setdefault(a, []).append(r["value"])
    tickets = db.query("SELECT department, decision, status, COUNT(*) n FROM tickets GROUP BY department, decision, status")
    return {
        "chats": len(lat), "p50_ms": lat[len(lat) // 2] if lat else 0, "p95_ms": lat[int(len(lat) * 0.95) - 1] if lat else 0,
        "decisions": decisions, "feedback": {"total": len(fb), "helpful": helpful},
        "agent_latency": {a: round(sum(v) / len(v), 1) for a, v in agent_lat.items()},
        "tickets": tickets, "open_gaps": db.one("SELECT COUNT(*) n FROM knowledge_gaps WHERE status='open'")["n"],
        "identity": db.query("SELECT status, COUNT(*) n FROM verifications GROUP BY status"),
    }


async def metrics_summary(request: Request):
    if not require(request, ("admin",)):
        return err("Admin only", 403)
    return ok(await run_in_threadpool(_summary))


# ============================================================================== app
routes = [
    Route("/api/health", health), Route("/api/status", status),
    Route("/api/chat", chat, methods=["POST"]), Route("/api/feedback", feedback, methods=["POST"]),
    Route("/api/tickets", raise_ticket, methods=["POST"]), Route("/api/tickets/mine", my_tickets),
    Route("/api/requests", submit_request, methods=["POST"]),
    Route("/api/tickets/{tid}", ticket_detail), Route("/api/tickets/{tid}/reply", ticket_reply_student, methods=["POST"]),
    Route("/api/live/start", live_start, methods=["POST"]),
    Route("/api/live/presence", live_presence, methods=["POST"]),
    Route("/api/live/offline", live_offline, methods=["POST"]),
    Route("/api/live/queue", live_queue),
    Route("/api/live/{sid}/accept", live_accept, methods=["POST"]),
    Route("/api/live/{sid}/messages", live_messages),
    Route("/api/live/{sid}/messages", live_send, methods=["POST"]),
    Route("/api/live/{sid}/close", live_close, methods=["POST"]),
    WebSocketRoute("/ws/live/{sid}", live_websocket),
    Route("/api/auth/login", login, methods=["POST"]), Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/auth/me", me), Route("/api/auth/face-login", face_login, methods=["POST"]),
    Route("/api/identity/start", identity_start, methods=["POST"]), Route("/api/identity/live", identity_live, methods=["POST"]),
    Route("/api/identity/enrol", identity_enrol, methods=["POST"]), Route("/api/identity/card.png", identity_card),
    Route("/api/recovery/{step}", recovery, methods=["POST"]),
    Route("/api/documents/verify", doc_verify, methods=["POST"]), Route("/api/documents/samples", doc_samples),
    Route("/api/documents/samples/{name}", doc_sample_file),
    Route("/api/appointments/slots", appt_slots), Route("/api/appointments", appt_book, methods=["POST"]),
    Route("/api/appointments/mine", my_appts),
    Route("/api/departments", departments), Route("/api/departments/{dep}", department_detail), Route("/api/search", search),
    Route("/api/staff/queue", staff_queue), Route("/api/staff/tickets/{tid}", staff_ticket_update, methods=["POST"]),
    Route("/api/staff/gaps", staff_gaps), Route("/api/staff/gaps/{gid}", staff_gap_update, methods=["POST"]),
    Route("/api/staff/reindex", staff_reindex, methods=["POST"]),
    Route("/api/staff/knowledge", staff_knowledge), Route("/api/technical/model", technical_model),
    Route("/api/staff/reviews", staff_reviews),
    Route("/api/staff/reviews/{rid}/decision", staff_review_decision, methods=["POST"]),
    Route("/api/staff/kb-proposals", staff_proposals),
    Route("/api/staff/kb-proposals", staff_propose_kb, methods=["POST"]),
    Route("/api/staff/kb-proposals/{kid}/decision", staff_proposal_decision, methods=["POST"]),
    Route("/api/staff/governance/summary", staff_governance_metrics),
    Route("/api/blackboard/problems", bb_problems), Route("/api/blackboard/{pid}", bb_snapshot),
    Route("/api/agents", agents), Route("/api/a2a/calls", a2a_calls), Route("/api/events", events),
    Route("/api/inbox", inbox), Route("/api/metrics/summary", metrics_summary),
    *console_api.routes,
    *platform_api.routes,
    *vcentre_api.routes,
    Route("/.well-known/agent-card.json", a2a_card),
    Route("/a2a/{agent}/.well-known/agent-card.json", a2a_card), Route("/a2a/{agent}", a2a_rpc, methods=["POST"]),
    Mount("/", StaticFiles(directory=str(WEB), html=True), name="web"),
]


async def startup() -> None:
    from .seed import seed
    from .services import knowledge_loader
    db.conn()
    await run_in_threadpool(knowledge_loader.build)   # build the knowledge base from the department source files
    build()                                           # assemble the A2A agent society
    await run_in_threadpool(seed)
    await run_in_threadpool(biometrics.purge_expired)   # biometric retention policy
    if settings.legacy_features:
        await run_in_threadpool(HUB.status)
    else:
        await run_in_threadpool(HUB.llm.status)
    log.info("UOWD agent society ready: %d agents. Open %s", len(REGISTRY.agents), settings.base_url)


@contextlib.asynccontextmanager
async def lifespan(app):
    await startup()
    yield


# Removed demo-only identity/document/recovery features from the default public API.
if not settings.legacy_features:
    disabled = ("/api/recovery/", "/api/appointments") + (() if settings.id_verification else ("/api/identity/", "/api/documents/"))
    routes = [r for r in routes if not (getattr(r, "path", "").startswith(disabled) or getattr(r, "path", "") == "/api/auth/face-login")]

app = Starlette(routes=routes, middleware=[Middleware(GZipMiddleware, minimum_size=1000)], lifespan=lifespan)
