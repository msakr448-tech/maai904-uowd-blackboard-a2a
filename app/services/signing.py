"""HMAC signatures for university-issued documents and demo ID cards.

Real universities verify a certificate by looking it up in the registrar's records (verification code / QR),
not by "looking at it". The forensic model is a second layer that flags edited or fake-looking images.
"""
from __future__ import annotations

import hashlib
import hmac

from ..config import settings


def sign(*parts: str) -> str:
    msg = "|".join(p.strip().upper() for p in parts).encode()
    return hmac.new(settings.secret_key.encode(), msg, hashlib.sha256).hexdigest()[:16].upper()


def doc_payload(doc_id: str, sig: str) -> str:
    return f"UOWD-VERIFY|{doc_id}|{sig}"


def id_payload(student_number: str, sig: str) -> str:
    return f"UOWD-ID|{student_number}|{sig}"


def parse_payload(text: str) -> dict | None:
    if not text:
        return None
    parts = text.strip().split("|")
    if len(parts) == 3 and parts[0] in {"UOWD-VERIFY", "UOWD-ID"}:
        return {"kind": parts[0], "id": parts[1], "sig": parts[2]}
    return None


def valid(sig: str, *parts: str) -> bool:
    return hmac.compare_digest(sig.upper(), sign(*parts))
