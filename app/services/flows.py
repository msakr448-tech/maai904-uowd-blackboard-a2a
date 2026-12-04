"""Application services: open Blackboard problems for user journeys and let the Controller solve them.

The web layer acts as the `gateway_agent` principal: it creates the problem and posts the user's message as a
(restricted) observation through A2A - it never calls an agent's Python methods or the database directly.
Everything after that is decided by the Controller from the Blackboard state.
"""
from __future__ import annotations

import base64
import time
import uuid

import cv2
import numpy as np

from .. import db
from ..a2a.client import A2AClient
from ..blackboard.controller import CONTROLLER
from ..config import settings
from ..models.hub import HUB
from ..models.vision.faces import decode_image
from . import cards

GW = A2AClient(sender="gateway_agent")


def _bb(action: str, **kw) -> dict:
    kw = {k: v for k, v in kw.items() if v is not None}
    return GW.send("blackboard", {"action": action, **kw}, context_id=kw.get("problem_id"))


def _trace(run: dict) -> list[dict]:
    return [{"cycle": a["cycle"], "epoch": a["epoch"], "agent": a["agent"], "ok": a["ok"], "ms": a["ms"],
             "note": a.get("note"), "reason": a.get("reason"), "state": a.get("state")} for a in run["activations"]]


# ------------------------------------------------------------------------------------------------ chat
def open_inquiry(text: str, *, user: dict | None, session_id: str, history: list[dict] | None = None,
                 page: str | None = None) -> str:
    aud = ("staff" if user["role"] in ("staff", "admin") else "student") if user else "visitor"
    pid = _bb("create_problem", kind="inquiry", audience=aud, owner_user_id=(user or {}).get("id"),
              session_id=session_id, title=text[:120], summary=text[:300])["problem_id"]
    profile = {k: user.get(k) for k in ("id", "username", "email", "full_name", "role", "department", "program", "photo")} \
        if user else None
    _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="user_message", sensitivity="restricted",
        data={"text": text[:2000], "audience": aud, "user": profile, "history": (history or [])[-6:], "page": page})
    return pid


def chat(text: str, *, user: dict | None, audience: str = "visitor", session_id: str = "", history: list[dict] | None = None,
         page: str | None = None) -> dict:
    t0 = time.perf_counter()
    pid = open_inquiry(text, user=user, session_id=session_id or uuid.uuid4().hex, history=history, page=page)
    run = CONTROLLER.run(pid)
    final = run.get("final") or {"answer": "Sorry, I could not complete this request. You can ask for human support.",
                                 "status": "unresolved", "decision": {"kind": "error"}, "citations": [], "links": []}
    ms = (time.perf_counter() - t0) * 1000
    db.metric("chat_latency_ms", ms, decision=(final.get("decision") or {}).get("kind"))
    out = {**final, "problem_id": pid, "status": final.get("status", run["status"]), "problem_status": run["status"],
           "latency_ms": round(ms), "cycles": run["cycles"], "epochs": run["epochs"], "trace": _trace(run),
           "versions": versions(), "completion": {k: run["completion"][k] for k in ("sufficient", "criteria", "reason")}}
    return out


def legacy_chat(text: str, **kw) -> dict:  # kept for callers of the previous API
    return chat(text, **kw)


def versions() -> dict:
    return {"kb": HUB.kb.version, "router": HUB.router.meta.get("version", "keyword-fallback"),
            "llm": settings.llm_model if HUB.llm.available() else "offline-extractive"}


# ------------------------------------------------------------------------------------------------ images
def _save_upload(pid: str, name: str, data: bytes | str) -> str:
    img = decode_image(data)
    if img is None:
        raise ValueError("Could not read the image. Use JPG or PNG.")
    d = settings.uploads_dir / pid
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    cv2.imwrite(str(p), img)
    return str(p)


# ------------------------------------------------------------------------------------------------ identity
def identity_start(claimed: dict, purpose: str, card_image: bytes | str) -> dict:
    vid = "VER-" + uuid.uuid4().hex[:10].upper()
    pid = _bb("create_problem", kind="identity", audience="student", owner_user_id=claimed["id"],
              summary=f"identity check ({purpose}) for {claimed['username']}")["problem_id"]
    db.execute("INSERT INTO verifications(id,user_id,purpose,status,steps,score,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
               (vid, claimed["id"], purpose, "card_received", db.dumps({"problem_id": pid}), 0, db.now(), db.now()))
    path = _save_upload(pid, "id_card.jpg", card_image)
    _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="id_card_image",
        data={"path": path, "purpose": purpose, "verification_id": vid,
              "claimed_user": {"id": claimed["id"], "username": claimed["username"], "full_name": claimed["full_name"]}})
    run = CONTROLLER.run(pid)
    ocr = next((e["data"] for e in _bb("read_blackboard", problem_id=pid, topic="id_card_ocr")["entries"]), {})
    ok = bool(ocr.get("student_number")) and ocr.get("student_number") == claimed["username"]
    return {"verification_id": vid, "problem_id": pid, "card": {k: ocr.get(k) for k in
            ("student_number", "name", "mentions_uowd", "qr_valid", "card_face_found", "ocr_engine")},
            "card_matches": ok, "trace": _trace(run)}


def identity_live(vid: str, frames: dict[str, list[str]], *, claimed: dict | None = None, purpose: str | None = None) -> dict:
    v = db.one("SELECT * FROM verifications WHERE id=?", (vid,)) if vid else None
    if v:
        # the card check is its own (closed) problem; the face check is a new, linked problem that re-reads the card
        card_pid = db.loads(v["steps"], {}).get("problem_id")
        card = next((e["data"] for e in _bb("read_blackboard", problem_id=card_pid, topic="id_card_image")["entries"]), None) \
            if card_pid else None
        u0 = db.one("SELECT * FROM users WHERE id=?", (v["user_id"],))
        pid = _bb("create_problem", kind="identity", audience="student", owner_user_id=v["user_id"],
                  summary=f"live face check ({v['purpose']}) for {u0['username']}",
                  metadata={"card_check_problem": card_pid})["problem_id"]
        if card:
            _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="id_card_image", data=card)
        steps = {"problem_id": pid, "card_problem_id": card_pid}
        db.execute("UPDATE verifications SET steps=?, updated_at=? WHERE id=?", (db.dumps(steps), db.now(), vid))
    else:  # face-only (login) journey
        vid = "VER-" + uuid.uuid4().hex[:10].upper()
        pid = _bb("create_problem", kind="identity", audience="student", owner_user_id=claimed["id"],
                  summary=f"face login for {claimed['username']}")["problem_id"]
        steps = {"problem_id": pid}
        db.execute("INSERT INTO verifications(id,user_id,purpose,status,steps,score,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                   (vid, claimed["id"], purpose or "login", "live_received", db.dumps(steps), 0, db.now(), db.now()))
        v = db.one("SELECT * FROM verifications WHERE id=?", (vid,))
    u = db.one("SELECT * FROM users WHERE id=?", (v["user_id"],))
    _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="live_frames",
        data={"frames": frames, "purpose": v["purpose"], "verification_id": vid,
              "claimed_user": {"id": u["id"], "username": u["username"], "full_name": u["full_name"]}})
    run = CONTROLLER.run(pid)
    final = run.get("final") or {"verified": False, "reasons": ["verification did not complete"]}
    snap = _bb("get_snapshot", problem_id=pid)
    live = next((e["data"] for e in snap["entries"] if e["topic"] == "liveness"), {})
    fm = next((e["data"] for e in snap["entries"] if e["topic"] == "face_match"), {})
    return {"verification_id": vid, "problem_id": pid, "verified": final.get("verified", False), "final": final,
            "liveness": {k: live.get(k) for k in ("passed", "checks", "yaw", "motion", "reason", "engine")},
            "face_match": {k: fm.get(k) for k in ("scores", "threshold", "engine", "match")}, "trace": _trace(run)}


def enrol_face(user_id: int, image: bytes | str) -> dict:
    """Store the registry photo + template (demo stand-in for the photo taken at enrolment)."""
    img = decode_image(image)
    fe = HUB.faces
    faces = fe.detect(img) if img is not None else []
    if len(faces) != 1:
        return {"ok": False, "error": "Exactly one face must be visible." if faces else "No face detected."}
    v = fe.embed(img, faces[0])
    crop = fe.crop_face(img, 0.45)
    d = settings.uploads_dir / "registry"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"user_{user_id}.jpg"
    cv2.imwrite(str(p), crop)
    from ..agents.vision import emb_pack
    db.execute("UPDATE users SET face_embedding=?, photo_path=? WHERE id=?", (db.dumps(emb_pack(fe.engine, v)), str(p), user_id))
    return {"ok": True, "engine": fe.engine}


def id_card_png(user_id: int) -> bytes:
    u = db.one("SELECT * FROM users WHERE id=?", (user_id,))
    photo = cv2.imread(u["photo_path"]) if u.get("photo_path") else None
    img = cards.render_id_card(u, photo, role="STAFF" if u["role"] != "student" else "STUDENT")
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


# ------------------------------------------------------------------------------------------------ documents
def verify_document(image: bytes | str, code: str = "", requester: dict | None = None) -> dict:
    pid = _bb("create_problem", kind="document", audience="staff", owner_user_id=(requester or {}).get("id"),
              summary="document verification")["problem_id"]
    path = _save_upload(pid, "document.jpg", image)
    _bb("write_blackboard", problem_id=pid, knowledge_type="observation", topic="document_image",
        data={"path": path, "verification_code": code})
    run = CONTROLLER.run(pid)
    final = run.get("final") or {"verdict": "SUSPICIOUS", "evidence": ["verification did not complete"]}
    return {"problem_id": pid, **final, "trace": _trace(run)}


def certificate_png(doc_id: str) -> bytes | None:
    rec = db.one("SELECT * FROM issued_documents WHERE doc_id=?", (doc_id,))
    if not rec:
        return None
    img = cards.render_certificate(rec)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return buf.tobytes()


def b64img(img: np.ndarray) -> str:
    ok, buf = cv2.imencode(".jpg", img)
    return "data:image/jpeg;base64," + base64.b64encode(buf).decode()
