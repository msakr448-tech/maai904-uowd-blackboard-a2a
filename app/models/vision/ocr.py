"""OCR + QR reading for student ID cards and academic documents (Tesseract via pytesseract, QR via OpenCV)."""
from __future__ import annotations

import logging
import re
import shutil

import cv2
import numpy as np

log = logging.getLogger("ocr")

try:
    import pytesseract
    HAS_TESS = shutil.which("tesseract") is not None
    if not HAS_TESS:
        # common Windows install path
        import os
        win = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        if os.path.exists(win):
            pytesseract.pytesseract.tesseract_cmd = win
            HAS_TESS = True
except Exception:  # pragma: no cover
    pytesseract = None
    HAS_TESS = False


def read_qr(img: np.ndarray) -> str | None:
    if img is None:
        return None
    det = cv2.QRCodeDetector()
    for candidate in (img, cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)):
        try:
            data, pts, _ = det.detectAndDecode(candidate)
            if data:
                return data
        except Exception:
            continue
    # try upscaled
    try:
        big = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        data, _, _ = det.detectAndDecode(big)
        return data or None
    except Exception:
        return None


def ocr_text(img: np.ndarray) -> str:
    if img is None or not HAS_TESS:
        return ""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if max(gray.shape) < 1200:
        gray = cv2.resize(gray, None, fx=1.8, fy=1.8, interpolation=cv2.INTER_CUBIC)
    gray = cv2.bilateralFilter(gray, 7, 50, 50)
    th = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 12)
    try:
        return pytesseract.image_to_string(th, config="--psm 6")
    except Exception as exc:
        log.warning("tesseract failed: %s", exc)
        return ""


def parse_id_card(text: str) -> dict:
    t = text.replace("\r", "")
    out: dict = {"raw_text": t[:800]}
    m = re.search(r"\b(\d{7})\b", t)
    out["student_number"] = m.group(1) if m else None
    m = re.search(r"name[:\s]+([A-Za-z][A-Za-z .'-]{2,60})", t, re.I)
    if m:
        out["name"] = m.group(1).strip()
    out["mentions_uowd"] = bool(re.search(r"wollongong|uowd|u o w d", t, re.I))
    m = re.search(r"(valid|expiry|expires)[^\d]{0,10}(\d{2}[/-]\d{2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})", t, re.I)
    out["expiry"] = m.group(2) if m else None
    out["staff"] = bool(re.search(r"\bstaff\b", t, re.I))
    return out


def parse_document(text: str) -> dict:
    t = re.sub(r"[ \t]+", " ", text)
    out: dict = {"raw_text": t[:1500]}
    m = re.search(r"(bachelor|master|doctor|graduate certificate|graduate diploma)[^\n]{0,80}", t, re.I)
    out["award"] = m.group(0).strip() if m else None
    m = re.search(r"\b(\d{7})\b", t)
    out["student_number"] = m.group(1) if m else None
    m = re.search(r"\b(UOWD-\d{4}-[A-Z0-9]{6})\b", t)
    out["doc_id"] = m.group(1) if m else None
    m = re.search(r"(?:that|certify that|awarded to)\s+([A-Z][A-Za-z .'-]{3,60})", t)
    out["holder_name"] = m.group(1).strip() if m else None
    return out
