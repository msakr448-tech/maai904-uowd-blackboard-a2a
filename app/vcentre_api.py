"""HTTP API for the Verification centre (/api/vcentre/...).

Staff and admins: desk identity checks and the list of employer requests. Students: requests about them and their
consent decisions. Employers (no account): submit a request and check its status with the reference and access code."""
from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import security
from .platform_api import body, err, ip, ok, who
from .services import vcentre as vc

STAFF = ("staff", "admin")


async def desk_list(request: Request):
    if not who(request, STAFF):
        return err("Staff only", 403)
    return ok({"checks": await run_in_threadpool(vc.desk_list)})


async def desk_card(request: Request):
    """The issued (SPECIMEN) card of a student, so the demonstration can 'present' a card at the desk."""
    if not who(request, STAFF):
        return err("Staff only", 403)
    png = await run_in_threadpool(vc.card_png_for, request.query_params.get("username", ""))
    return Response(png, media_type="image/png") if png else err("Unknown student or staff number.", 404)


async def desk_check(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    if not b.get("card_image"):
        return err("Upload a photo or scan of the card presented.")
    try:
        return ok(await run_in_threadpool(vc.desk_check, u, b.get("username", ""), b["card_image"]))
    except ValueError as exc:
        return err(str(exc))


async def desk_face(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(vc.desk_face, u, request.path_params["cid"], b.get("frames") or {}))
    except LookupError as exc:
        return err(str(exc), 404)
    except vc.biometrics.BiometricError as exc:
        return err(str(exc), 503)


async def desk_decide(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(vc.desk_decide, u, request.path_params["cid"], b.get("decision", ""),
                                          b.get("note", "")))
    except LookupError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))


async def employer_submit(request: Request):
    if not security.auth_limiter.allow("vc-submit:" + ip(request)):
        return err("Too many requests. Try again later.", 429)
    try:
        return ok(await run_in_threadpool(vc.employer_submit, await body(request)))
    except ValueError as exc:
        return err(str(exc))


async def employer_status(request: Request):
    if not security.auth_limiter.allow("vc-status:" + ip(request)):
        return err("Too many attempts. Try again later.", 429)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(vc.employer_status, b.get("reference", ""), b.get("access_code", "")))
    except LookupError as exc:
        return err(str(exc), 404)


async def my_requests(request: Request):
    u = who(request, ("student",))
    if not u:
        return err("Sign in as a student", 403)
    return ok({"requests": await run_in_threadpool(vc.graduate_requests, u)})


async def consent(request: Request):
    u = who(request, ("student",))
    if not u:
        return err("Sign in as a student", 403)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(vc.consent_decide, u, request.path_params["rid"], b.get("decision", "")))
    except LookupError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))


async def staff_requests(request: Request):
    if not who(request, STAFF):
        return err("Staff only", 403)
    return ok({"requests": await run_in_threadpool(vc.staff_requests)})


async def review(request: Request):
    u = who(request, STAFF)
    if not u:
        return err("Staff only", 403)
    b = await body(request)
    try:
        return ok(await run_in_threadpool(vc.registry_review, u, request.path_params["rid"], b.get("decision", ""),
                                          b.get("note", "")))
    except PermissionError as exc:
        return err(str(exc), 403)
    except LookupError as exc:
        return err(str(exc), 404)
    except ValueError as exc:
        return err(str(exc))


routes = [
    Route("/api/vcentre/desk", desk_list), Route("/api/vcentre/desk/card.png", desk_card),
    Route("/api/vcentre/desk", desk_check, methods=["POST"]),
    Route("/api/vcentre/desk/{cid}/face", desk_face, methods=["POST"]),
    Route("/api/vcentre/desk/{cid}/decision", desk_decide, methods=["POST"]),
    Route("/api/vcentre/employer/requests", employer_submit, methods=["POST"]),
    Route("/api/vcentre/employer/status", employer_status, methods=["POST"]),
    Route("/api/vcentre/my-requests", my_requests),
    Route("/api/vcentre/my-requests/{rid}/consent", consent, methods=["POST"]),
    Route("/api/vcentre/requests", staff_requests),
    Route("/api/vcentre/requests/{rid}/review", review, methods=["POST"]),
]
