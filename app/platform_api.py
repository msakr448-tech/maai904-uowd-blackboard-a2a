"""HTTP API for the two platform modules: biometric sign-in (/api/biometric/...) and the staff document-verification
dashboard (/api/verification/...). Role-based access: students manage only their own face template; staff and admins
use the verification dashboard; only admins manage other people's templates and read the authentication log."""
from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from . import db, security
from .services import biometrics as bio
from .services import docverify as dv

STAFF = ("staff", "admin")


def ok(data=None, status: int = 200) -> JSONResponse:
    return JSONResponse(data if data is not None else {"ok": True}, status_code=status)


def err(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=status)


def who(request: Request, roles=("student", "staff", "admin")) -> dict | None:
    u = security.read_session(request.cookies.get(security.SESSION_COOKIE))
    return u if u and u["role"] in roles else None


async def body(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:
        return {}


def ip(request: Request) -> str:
    return request.client.host if request.client else "local"


# ============================================================================== biometric sign-in
async def bio_engine(request: Request):
    return ok(await run_in_threadpool(bio.engine_status))


async def bio_me(request: Request):
    u = who(request)
    if not u:
        return err("Sign in required", 401)
    return ok(await run_in_threadpool(bio.status, u["id"]))


async def bio_enrol(request: Request):
    u = who(request)
    if not u:
        return err("Sign in required", 401)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(bio.enrol, u["id"], b.get("images") or [], consent=b.get("consent") is True,
                                          actor=u))
    except bio.BiometricError as exc:
        return err(str(exc))


async def bio_delete_me(request: Request):
    u = who(request)
    if not u:
        return err("Sign in required", 401)
    deleted = await run_in_threadpool(bio.delete_template, u["id"], u["id"], "consent withdrawn by the student")
    return ok({"ok": True, "deleted": deleted})


async def bio_login(request: Request):
    if not security.auth_limiter.allow(ip(request)):
        return err("Too many attempts from this device. Try again in a few minutes.", 429)
    b = await body(request)
    username = (b.get("username") or "").strip()
    if not username:
        return err("Enter your student ID first.")
    try:
        res = await run_in_threadpool(bio.face_login, username, b.get("frames") or {}, ip(request))
    except bio.BiometricError as exc:
        return err(str(exc), 503)
    u = res.pop("user", None)
    if not res["ok"]:
        return ok({**res, "ok": False}, status=423 if res.get("locked") else 200)
    resp = ok({**res, "user": security.public_user(u)})
    resp.set_cookie(security.SESSION_COOKIE, security.make_session(u, "face"), httponly=True, samesite="lax",
                    max_age=security.SESSION_MAX_AGE)
    return resp


async def bio_admin_summary(request: Request):
    if not who(request, ("admin",)):
        return err("Admin only", 403)
    return ok(await run_in_threadpool(bio.admin_summary))


async def bio_admin_students(request: Request):
    if not who(request, ("admin",)):
        return err("Admin only", 403)
    return ok({"students": await run_in_threadpool(bio.admin_templates)})


async def bio_admin_logs(request: Request):
    if not who(request, ("admin",)):
        return err("Admin only", 403)
    q = request.query_params
    return ok({"logs": await run_in_threadpool(bio.admin_logs, int(q.get("limit", 200)), q.get("username", ""),
                                               q.get("method", ""))})


async def bio_admin_enrol(request: Request):
    a = who(request, ("admin",))
    if not a:
        return err("Admin only", 403)
    b = await body(request)
    target = db.one("SELECT * FROM users WHERE username=? AND role='student'", ((b.get("username") or "").strip(),))
    if not target:
        return err("Unknown student ID.")
    try:   # the administrator confirms the student gave written consent in person
        return ok(await run_in_threadpool(bio.enrol, target["id"], b.get("images") or [],
                                          consent=b.get("consent_confirmed") is True, actor=a))
    except bio.BiometricError as exc:
        return err(str(exc))


async def bio_admin_create_student(request: Request):
    """Admin creates a local test student account (synthetic or with the person's consent); face enrolment follows."""
    a = who(request, ("admin",))
    if not a:
        return err("Admin only", 403)
    b = await body(request)
    sn = (b.get("student_no") or "").strip()
    name = " ".join((b.get("full_name") or "").split())
    program = " ".join((b.get("program") or "").split()) or "Master of Applied Artificial Intelligence"
    pw = b.get("password") or ""
    if not sn.isdigit() or not 6 <= len(sn) <= 10:
        return err("Student ID must be 6 to 10 digits.")
    if not 2 <= len(name) <= 80:
        return err("Enter the student's full name.")
    if len(pw) < 8:
        return err("The password must be at least 8 characters.")
    if db.one("SELECT id FROM users WHERE username=? OR lower(uow_username)=?", (sn, sn.lower())):
        return err("An account with this ID already exists.", 409)
    db.execute("INSERT INTO users(username,email,full_name,role,program,password_hash,created_at) VALUES (?,?,?,?,?,?,?)",
               (sn, f"{sn}@student.local", name, "student", program[:120], security.hash_password(pw), db.now()))
    u = db.one("SELECT id FROM users WHERE username=?", (sn,))
    bio.audit(a["id"], u["id"], "account_created", "student account created by administrator")
    return ok({"ok": True, "student": {"username": sn, "full_name": name, "program": program}}, status=201)


async def bio_admin_delete(request: Request):
    a = who(request, ("admin",))
    if not a:
        return err("Admin only", 403)
    target = db.one("SELECT * FROM users WHERE username=?", (request.path_params["username"],))
    if not target:
        return err("Unknown user.", 404)
    deleted = await run_in_threadpool(bio.delete_template, target["id"], a["id"], "deleted by administrator")
    return ok({"ok": True, "deleted": deleted})


async def bio_admin_unlock(request: Request):
    a = who(request, ("admin",))
    if not a:
        return err("Admin only", 403)
    await run_in_threadpool(bio.admin_unlock, request.path_params["username"], a)
    return ok()


# ============================================================================== document verification dashboard
async def dv_submit(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    if not b.get("file"):
        return err("Choose a PDF, JPG or PNG file.")
    try:
        res = await run_in_threadpool(dv.submit, b["file"], (b.get("filename") or "document")[:200],
                                      b.get("metadata") or {}, u)
    except dv.InvalidUpload as exc:
        return err(str(exc))
    return ok(res)


async def dv_list(request: Request):
    if not who(request, STAFF):
        return err("Staff only", 403)
    q = request.query_params
    return ok({"submissions": await run_in_threadpool(dv.listing, q.get("status", ""), q.get("label", ""), q.get("q", ""))})


async def dv_get(request: Request):
    if not who(request, STAFF):
        return err("Staff only", 403)
    s = await run_in_threadpool(dv.get, request.path_params["sid"])
    return ok(s) if s else err("Not found", 404)


async def dv_decide(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(dv.decide, request.path_params["sid"], b.get("action", ""),
                                          b.get("note") or "", u))
    except LookupError:
        return err("Not found", 404)
    except ValueError as exc:
        return err(str(exc))


async def dv_analytics(request: Request):
    if not who(request, STAFF):
        return err("Staff only", 403)
    return ok(await run_in_threadpool(dv.analytics))


async def dv_image(request: Request):
    if not who(request, STAFF):
        return err("Staff only", 403)
    p = dv.image_path(request.path_params["sid"], request.path_params["kind"])
    return FileResponse(p) if p else err("Not found", 404)


async def dv_report(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    sid = request.path_params["sid"]
    try:
        pdf = await run_in_threadpool(dv.report_pdf, sid)
    except LookupError:
        return err("Not found", 404)
    await run_in_threadpool(dv.audit, sid, u, "report downloaded", "")
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="verification-report-{sid}.pdf"'})


routes = [
    Route("/api/biometric/engine", bio_engine), Route("/api/biometric/me", bio_me),
    Route("/api/biometric/me", bio_delete_me, methods=["DELETE"]),
    Route("/api/biometric/enrol", bio_enrol, methods=["POST"]), Route("/api/biometric/login", bio_login, methods=["POST"]),
    Route("/api/biometric/admin/summary", bio_admin_summary), Route("/api/biometric/admin/students", bio_admin_students),
    Route("/api/biometric/admin/logs", bio_admin_logs),
    Route("/api/biometric/admin/enrol", bio_admin_enrol, methods=["POST"]),
    Route("/api/biometric/admin/students", bio_admin_create_student, methods=["POST"]),
    Route("/api/biometric/admin/students/{username}", bio_admin_delete, methods=["DELETE"]),
    Route("/api/biometric/admin/students/{username}/unlock", bio_admin_unlock, methods=["POST"]),
    Route("/api/verification/submissions", dv_submit, methods=["POST"]),
    Route("/api/verification/submissions", dv_list), Route("/api/verification/analytics", dv_analytics),
    Route("/api/verification/submissions/{sid}", dv_get),
    Route("/api/verification/submissions/{sid}/decision", dv_decide, methods=["POST"]),
    Route("/api/verification/submissions/{sid}/image/{kind}", dv_image),
    Route("/api/verification/submissions/{sid}/report.pdf", dv_report),
]
