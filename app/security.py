"""Authentication helpers: scrypt password hashing, signed session cookies, OTP codes, rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from .config import settings
from . import db

_ser = URLSafeTimedSerializer(settings.secret_key, salt="uowd-session")
SESSION_COOKIE = "uowd_session"
SESSION_MAX_AGE = 60 * 60 * 8


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def password_policy(pw: str) -> str | None:
    if len(pw) < 10:
        return "Use at least 10 characters."
    if not any(c.isdigit() for c in pw) or not any(c.isalpha() for c in pw):
        return "Use letters and at least one number."
    if pw.lower() in {"password123", "uowd123456", "1234567890"}:
        return "That password is too common."
    return None


def make_session(user: dict, method: str = "password") -> str:
    return _ser.dumps({"uid": user["id"], "role": user["role"], "m": method, "t": time.time()})


def read_session(token: str | None) -> dict | None:
    if not token:
        return None
    try:
        data = _ser.loads(token, max_age=SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    user = db.one("SELECT * FROM users WHERE id=? AND status='active'", (data["uid"],))
    if not user:
        return None
    user = public_user(user)
    user["auth_method"] = data.get("m", "password")
    return user


def public_user(u: dict) -> dict:
    return {k: u[k] for k in ("id", "username", "uow_username", "email", "full_name", "role", "department", "program")
            if k in u} | {"has_face": bool(u.get("face_embedding")), "photo": bool(u.get("photo_path"))}


def new_otp() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


def hash_otp(code: str) -> str:
    return hmac.new(settings.secret_key.encode(), code.encode(), hashlib.sha256).hexdigest()


def mask_email(e: str | None) -> str:
    if not e or "@" not in e:
        return "your registered email"
    user, dom = e.split("@", 1)
    return f"{user[:2]}{'*' * max(1, len(user) - 2)}@{dom}"


class RateLimiter:
    def __init__(self, limit: int, window: float) -> None:
        self.limit, self.window = limit, window
        self.hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.time()
        q = self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


chat_limiter = RateLimiter(30, 60)
auth_limiter = RateLimiter(10, 300)
