"""Biometric (face) sign-in: consent, enrolment with quality checks, encrypted templates, liveness + 1:1 match,
lockouts, authentication log and administration.

Pipeline for sign-in
    username -> lockout check -> template lookup -> active liveness (head-turn challenge, motion, same person)
    -> optional passive anti-spoofing model -> 1:1 cosine match against the decrypted template -> session or denial

Models (see app/models/vision/faces.py): YuNet detector + SFace recogniser (OpenCV Zoo, 128-d embeddings, cosine
threshold 0.363 recommended by OpenCV). The LBP fallback engine is refused for sign-in unless
BIOMETRIC_ALLOW_FALLBACK=true, because its accuracy is not good enough to protect an account.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import time

import cv2
import numpy as np
from cryptography.fernet import Fernet, InvalidToken

from .. import db
from ..config import settings
from ..models.vision.faces import decode_image, engine

log = logging.getLogger("biometrics")

CONSENT_TEXT = ("I agree that UOWD may create a face template from my photos and use it only to sign me in. "
                "The template is encrypted, raw photos are not kept, and I can withdraw consent and delete it at any "
                "time. Password sign-in stays available.")


class BiometricError(ValueError):
    """A user-facing problem (bad image, no consent, not enrolled ...)."""


# ------------------------------------------------------------------------------------------------ crypto
def _fernet() -> Fernet:
    raw = settings.biometric_key or ("biometric|" + settings.secret_key)
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


def encrypt_template(v: np.ndarray) -> str:
    return _fernet().encrypt(np.asarray(v, np.float32).tobytes()).decode()


def decrypt_template(token: str) -> np.ndarray:
    try:
        return np.frombuffer(_fernet().decrypt(token.encode()), np.float32)
    except InvalidToken as exc:
        raise BiometricError("The stored face template cannot be read (the key changed). Please enrol again.") from exc


# ------------------------------------------------------------------------------------------------ engine policy
def engine_status() -> dict:
    fe = engine()
    precise = fe.engine == "yunet+sface"
    return {"engine": fe.engine, "production_models": precise,
            "login_available": settings.biometric_login and (precise or settings.biometric_allow_fallback),
            "threshold": threshold(), "liveness": "active head-turn challenge"
            + (" + passive anti-spoofing model" if _spoof_net() is not None else ""),
            "hint": None if precise else "Face models are not installed. Run: python scripts/download_models.py"}


def threshold() -> float:
    return settings.face_match_threshold if engine().engine == "yunet+sface" else settings.face_fallback_threshold


def _require_engine() -> None:
    st = engine_status()
    if not settings.biometric_login:
        raise BiometricError("Face sign-in is switched off on this server.")
    if not st["login_available"]:
        raise BiometricError("Face sign-in needs the face models. An administrator must run "
                             "`python scripts/download_models.py` and restart the server.")


# ------------------------------------------------------------------------------------------------ quality
def quality_check(img: np.ndarray | None) -> dict:
    """Checks one enrolment photo. Returns {"ok", "checks", "metrics", "reason", "face"}."""
    out: dict = {"ok": False, "checks": {}, "metrics": {}}
    if img is None:
        out["reason"] = "The image could not be read. Use a JPG or PNG photo."
        return out
    fe = engine()
    faces = fe.detect(img)
    out["checks"]["one_face"] = len(faces) == 1
    if len(faces) != 1:
        out["reason"] = "No face was found." if not faces else "More than one face is visible. Only you should be in the photo."
        return out
    f = faces[0]
    x, y, w, h = f.box
    H, W = img.shape[:2]
    crop = img[max(0, y):y + h, max(0, x):x + w]
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    m = out["metrics"]
    m["face_px"] = int(min(w, h))
    m["face_fraction"] = round(float(w * h) / float(W * H), 3)
    m["sharpness"] = round(float(cv2.Laplacian(g, cv2.CV_64F).var()), 1)
    m["brightness"] = round(float(g.mean()), 1)
    m["contrast"] = round(float(g.std()), 1)
    m["detector_score"] = round(f.score, 3)
    c = out["checks"]
    c["face_large_enough"] = m["face_px"] >= 90
    c["sharp"] = m["sharpness"] >= 25
    c["well_lit"] = 45 <= m["brightness"] <= 215
    c["contrast"] = m["contrast"] >= 18
    c["inside_frame"] = x >= 0 and y >= 0 and x + w <= W and y + h <= H
    if f.landmarks is not None:
        m["yaw"] = round(fe.yaw_proxy(img, f), 3)
        c["facing_camera"] = abs(m["yaw"]) <= 0.25
        c["confident_detection"] = f.score >= 0.8
    msgs = {"face_large_enough": "Move closer to the camera.", "sharp": "The photo is blurry - hold still.",
            "well_lit": "The lighting is too dark or too bright.", "contrast": "The face has too little contrast.",
            "inside_frame": "Keep your whole face inside the frame.", "facing_camera": "Look straight at the camera.",
            "confident_detection": "The face is not clear enough - remove anything covering it."}
    failed = [k for k, v in c.items() if not v]
    out["ok"] = not failed
    out["reason"] = msgs.get(failed[0]) if failed else None
    out["face"] = f
    return out


# ------------------------------------------------------------------------------------------------ passive anti-spoofing
_SPOOF = {"net": None, "loaded": False}


def _spoof_net():
    if not _SPOOF["loaded"]:
        _SPOOF["loaded"] = True
        p = settings.anti_spoof_model
        if p:
            try:
                _SPOOF["net"] = cv2.dnn.readNetFromONNX(p)
            except Exception as exc:  # a missing/incompatible model must not break sign-in silently
                log.warning("anti-spoofing model %s not loaded: %s", p, exc)
    return _SPOOF["net"]


def passive_spoof_score(img: np.ndarray) -> float | None:
    """Probability that the face is real, from an optional MiniFASNet-style ONNX model (80x80 BGR crop, 2.7x the
    face box). None when no model is configured."""
    net = _spoof_net()
    if net is None:
        return None
    faces = engine().detect(img)
    if not faces:
        return 0.0
    x, y, w, h = faces[0].box
    cx, cy, s = x + w / 2, y + h / 2, 2.7 * max(w, h) / 2
    H, W = img.shape[:2]
    crop = img[int(max(0, cy - s)):int(min(H, cy + s)), int(max(0, cx - s)):int(min(W, cx + s))]
    blob = cv2.dnn.blobFromImage(cv2.resize(crop, (80, 80)), 1.0, (80, 80), swapRB=False)
    net.setInput(blob)
    out = net.forward().flatten().astype(np.float64)
    p = np.exp(out - out.max())
    p /= p.sum()
    return float(p[settings.anti_spoof_real_index])


# ------------------------------------------------------------------------------------------------ logging / lockout
def record(username: str, method: str, success: bool, *, user_id: int | None = None, score: float | None = None,
           liveness: bool | None = None, reason: str = "", ip: str = "") -> None:
    db.execute("INSERT INTO auth_log(ts,username,user_id,method,success,score,threshold,liveness,engine,reason,ip) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (db.now(), (username or "").strip().lower(), user_id, method, int(success), score,
                threshold() if method == "face" else None, None if liveness is None else int(liveness),
                engine().engine if method == "face" else None, reason[:300], ip))


def lockout(username: str) -> dict:
    """Account is locked when LOGIN_MAX_FAILURES failures (any method) happen within the lockout window since the
    last successful sign-in; it unlocks automatically when the window has passed."""
    un = (username or "").strip().lower()
    window = settings.login_lockout_minutes * 60
    since = db.now() - window
    last_ok = db.one("SELECT max(ts) t FROM auth_log WHERE username=? AND success=1", (un,))["t"] or 0
    unlock = db.one("SELECT max(ts) t FROM auth_log WHERE username=? AND method='admin_unlock'", (un,))["t"] or 0
    rows = db.query("SELECT ts FROM auth_log WHERE username=? AND success=0 AND method IN ('password','face') AND ts>? "
                    "ORDER BY ts", (un, max(since, last_ok, unlock)))
    locked = len(rows) >= settings.login_max_failures
    return {"locked": locked, "failures": len(rows), "max_failures": settings.login_max_failures,
            "unlocks_at": (rows[-1]["ts"] + window) if locked else None}


def _lock_message(lk: dict) -> str:
    mins = max(1, int(round(((lk["unlocks_at"] or db.now()) - db.now()) / 60)))
    return f"Too many failed sign-in attempts. The account is locked for about {mins} more minute(s)."


# ------------------------------------------------------------------------------------------------ enrolment
def _user(username: str) -> dict | None:
    un = (username or "").strip().lower()
    return db.one("SELECT * FROM users WHERE (lower(username)=? OR lower(uow_username)=?) AND status='active'", (un, un))


def enrol(user_id: int, images: list[str | bytes], *, consent: bool, actor: dict | None = None) -> dict:
    """Creates or replaces the user's encrypted face template from 1-5 photos. Raw images are discarded."""
    if not consent:
        raise BiometricError("Explicit consent is required before a face template can be created.")
    if not images:
        raise BiometricError("Capture at least one photo.")
    fe = engine()
    reports, vecs = [], []
    for i, data in enumerate(images[:5]):
        try:
            img = decode_image(data)
        except Exception:
            img = None
        q = quality_check(img)
        f = q.pop("face", None)
        reports.append({"image": i + 1, **q})
        if q["ok"]:
            v = fe.embed(img, f)
            if v is not None:
                vecs.append(v)
    if not vecs:
        first = next((r["reason"] for r in reports if r.get("reason")), "No usable photo.")
        raise BiometricError(f"Enrolment failed: {first}")
    if len(vecs) > 1:   # all enrolment photos must show the same person
        sims = [fe.similarity(vecs[0], v) for v in vecs[1:]]
        if min(sims) < threshold():
            raise BiometricError("The photos do not seem to show the same person. Capture them again.")
    tpl = np.mean(vecs, axis=0)
    tpl = tpl / (np.linalg.norm(tpl) + 1e-9)
    now = db.now()
    db.execute("INSERT INTO biometric_templates(user_id,engine,template_enc,samples,quality,consent_at,consent_text,"
               "enrolled_by,created_at,updated_at,expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
               "ON CONFLICT(user_id) DO UPDATE SET engine=excluded.engine, template_enc=excluded.template_enc, "
               "samples=excluded.samples, quality=excluded.quality, consent_at=excluded.consent_at, "
               "consent_text=excluded.consent_text, enrolled_by=excluded.enrolled_by, updated_at=excluded.updated_at, "
               "expires_at=excluded.expires_at",
               (user_id, fe.engine, encrypt_template(tpl), len(vecs), db.dumps(reports), now, CONSENT_TEXT,
                (actor or {}).get("id", user_id), now, now, now + settings.biometric_retention_days * 86400))
    audit((actor or {}).get("id", user_id), user_id, "enrol", f"{len(vecs)} photo(s), engine {fe.engine}")
    return {"ok": True, "engine": fe.engine, "samples_used": len(vecs), "quality": reports,
            "production_models": fe.engine == "yunet+sface"}


def delete_template(user_id: int, actor_id: int, reason: str = "consent withdrawn") -> bool:
    cur = db.execute("DELETE FROM biometric_templates WHERE user_id=?", (user_id,))
    if cur.rowcount:
        audit(actor_id, user_id, "delete", reason)
    return bool(cur.rowcount)


def purge_expired() -> int:
    rows = db.query("SELECT user_id FROM biometric_templates WHERE expires_at IS NOT NULL AND expires_at<?", (db.now(),))
    for r in rows:
        delete_template(r["user_id"], 0, "retention period ended")
    return len(rows)


def status(user_id: int) -> dict:
    t = db.one("SELECT user_id,engine,samples,consent_at,created_at,updated_at,expires_at FROM biometric_templates "
               "WHERE user_id=?", (user_id,))
    return {"enrolled": bool(t), "template": t, "consent_text": CONSENT_TEXT, **engine_status()}


def audit(actor_id: int | None, user_id: int | None, action: str, note: str = "") -> None:
    db.execute("INSERT INTO biometric_audit(ts,actor_id,user_id,action,note) VALUES (?,?,?,?,?)",
               (db.now(), actor_id, user_id, action, note))


# ------------------------------------------------------------------------------------------------ sign-in
def face_login(username: str, frames: dict[str, list[str]], ip: str = "") -> dict:
    """Returns {"ok": bool, "user"?, "score", "threshold", "liveness", "reason"}. Never raises for a failed match."""
    lk = lockout(username)
    if lk["locked"]:
        return {"ok": False, "locked": True, "reason": _lock_message(lk)}
    _require_engine()
    u = _user(username)
    tpl_row = db.one("SELECT * FROM biometric_templates WHERE user_id=?", (u["id"],)) if u else None
    if not u or not tpl_row:
        # same answer for unknown users and users without a template (no account enumeration)
        record(username, "face", False, user_id=(u or {}).get("id"), reason="not enrolled", ip=ip)
        return {"ok": False, "reason": "Face sign-in is not set up for this account. Sign in with your password, then "
                                       "enrol your face from the Face sign-in page."}
    if tpl_row["expires_at"] and tpl_row["expires_at"] < db.now():
        delete_template(u["id"], 0, "retention period ended")
        return {"ok": False, "reason": "Your face template expired and was deleted. Please enrol again."}
    fe = engine()
    if tpl_row["engine"] != fe.engine:
        record(username, "face", False, user_id=u["id"], reason="template from another engine", ip=ip)
        return {"ok": False, "reason": "The face models changed since you enrolled. Sign in with your password and enrol again."}
    t0 = time.time()
    live = fe.liveness(frames or {})
    best = live.pop("best_frame", None)
    result: dict = {"ok": False, "threshold": round(threshold(), 3), "engine": fe.engine,
                    "liveness": {k: live.get(k) for k in ("passed", "checks", "reason", "motion", "yaw")}}
    if not live.get("passed"):
        result["reason"] = live.get("reason") or "Liveness check failed."
        record(username, "face", False, user_id=u["id"], liveness=False, reason=result["reason"], ip=ip)
        return {**result, **_after_fail(username)}
    img, face = best
    spoof = passive_spoof_score(img)
    result["anti_spoof_real_probability"] = None if spoof is None else round(spoof, 3)
    if spoof is not None and spoof < settings.anti_spoof_threshold:
        result["reason"] = "The anti-spoofing check suspects a photo or screen. Please try again in person."
        record(username, "face", False, user_id=u["id"], liveness=False, reason="passive anti-spoofing", ip=ip)
        return {**result, **_after_fail(username)}
    probe = fe.embed(img, face)
    if probe is None:
        result["reason"] = "The face could not be measured. Try again facing the camera."
        record(username, "face", False, user_id=u["id"], liveness=True, reason=result["reason"], ip=ip)
        return {**result, **_after_fail(username)}
    score = fe.similarity(probe, decrypt_template(tpl_row["template_enc"]))
    result["score"] = round(score, 3)
    result["elapsed_ms"] = int((time.time() - t0) * 1000)
    if score < threshold():
        result["reason"] = "Your face did not match the enrolled template. Try again or use your password."
        record(username, "face", False, user_id=u["id"], score=score, liveness=True, reason="no match", ip=ip)
        return {**result, **_after_fail(username)}
    record(username, "face", True, user_id=u["id"], score=score, liveness=True, reason="match", ip=ip)
    return {**result, "ok": True, "user": u}


def _after_fail(username: str) -> dict:
    lk = lockout(username)
    return {"locked": lk["locked"], "attempts_left": max(0, lk["max_failures"] - lk["failures"])}


# ------------------------------------------------------------------------------------------------ administration
def admin_summary() -> dict:
    purge_expired()
    since = db.now() - 7 * 86400
    rows = db.query("SELECT method, success, count(*) n FROM auth_log WHERE ts>? AND method IN ('password','face') "
                    "GROUP BY method, success", (since,))
    by = {f"{r['method']}_{'ok' if r['success'] else 'fail'}": r["n"] for r in rows}
    students = db.one("SELECT count(*) n FROM users WHERE role='student'")["n"]
    enrolled = db.one("SELECT count(*) n FROM biometric_templates")["n"]
    users = db.query("SELECT DISTINCT username FROM auth_log WHERE success=0 AND ts>?",
                     (db.now() - settings.login_lockout_minutes * 60,))
    locked = [u["username"] for u in users if lockout(u["username"])["locked"]]
    daily = db.query("SELECT date(ts,'unixepoch') d, method, sum(success) ok, sum(1-success) fail FROM auth_log "
                     "WHERE ts>? AND method IN ('password','face') GROUP BY d, method ORDER BY d", (since,))
    return {"students": students, "enrolled": enrolled, "enrolment_rate": round(enrolled / students, 3) if students else 0,
            "last_7_days": by, "locked_accounts": locked, "daily": daily, **engine_status(),
            "settings": {"max_failures": settings.login_max_failures, "lockout_minutes": settings.login_lockout_minutes,
                         "retention_days": settings.biometric_retention_days}}


def admin_templates() -> list[dict]:
    purge_expired()
    rows = db.query("SELECT u.id user_id, u.username, u.full_name, u.role, u.program, t.engine, t.samples, t.consent_at, "
                    "t.created_at, t.updated_at, t.expires_at FROM users u LEFT JOIN biometric_templates t "
                    "ON t.user_id=u.id WHERE u.role='student' ORDER BY u.full_name")
    for r in rows:
        r["enrolled"] = r["engine"] is not None
        last = db.one("SELECT ts, method, success FROM auth_log WHERE username=? AND method IN ('password','face') "
                      "ORDER BY ts DESC LIMIT 1", (r["username"].lower(),))
        r["last_sign_in"] = last
        r["locked"] = lockout(r["username"])["locked"]
    return rows


def admin_logs(limit: int = 200, username: str = "", method: str = "") -> list[dict]:
    q, args = "SELECT * FROM auth_log WHERE 1=1", []
    if username:
        q += " AND username=?"
        args.append(username.strip().lower())
    if method:
        q += " AND method=?"
        args.append(method)
    return db.query(q + " ORDER BY ts DESC LIMIT ?", (*args, min(int(limit), 1000)))


def admin_unlock(username: str, actor: dict) -> None:
    record(username, "admin_unlock", True, reason=f"unlocked by {actor['username']}")
    audit(actor["id"], (_user(username) or {}).get("id"), "unlock", username)
