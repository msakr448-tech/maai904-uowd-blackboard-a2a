"""Generates the SPECIMEN demo documents for the degree-verification agent (one genuine certificate and three
manipulated versions). Self-contained - used by seed.py. Every image carries a visible SPECIMEN watermark."""
from __future__ import annotations

import random
import string

import cv2
import numpy as np
from PIL import ImageDraw

from . import cards

FIRST = ["Aisha", "Omar", "Fatima", "John", "Priya", "Ahmed", "Sara", "Ravi", "Layla", "Yousef", "Maria", "Chen"]
LAST = ["Rahman", "Khalid", "Zahra", "Mathew", "Nair", "Hassan", "Ahmed", "Kumar", "Nasser", "Saleh", "Garcia", "Wei"]
AWARDS = ["Bachelor of Computer Science", "Bachelor of Business - Finance", "Master of Business Administration",
          "Master of Computer Science", "Bachelor of Business Administration", "Master of Media and Communication"]
MONTHS = ["January", "March", "April", "June", "October", "November"]


def rand_record(rnd: random.Random) -> dict:
    y = rnd.randint(2015, 2026)
    return {"doc_id": f"UOWD-{y}-" + "".join(rnd.choices(string.ascii_uppercase + string.digits, k=6)),
            "holder_name": f"{rnd.choice(FIRST)} {rnd.choice(LAST)}", "student_number": str(rnd.randint(1000000, 9999999)),
            "award": rnd.choice(AWARDS), "conferral_date": f"{rnd.randint(1, 28):02d} {rnd.choice(MONTHS)} {y}"}


def tamper_text(img: np.ndarray, rec: dict, seed: int = 0) -> np.ndarray:
    """Paste a re-typed name or award over the original (different font size / colour / background)."""
    rnd = random.Random(seed)
    im = cards.cv_to_pil(img)
    W, H = im.size
    d = ImageDraw.Draw(im)
    s = W / 1400
    if rnd.random() < 0.5:
        y, txt, f = int(400 * s), f"{rnd.choice(FIRST)} {rnd.choice(LAST)}", cards.font("DejaVuSans-Bold.ttf", int(rnd.randint(44, 58) * s))
    else:
        y, txt, f = int(530 * s), rnd.choice(AWARDS).replace("Bachelor", "Master"), cards.font("DejaVuSans.ttf", int(rnd.randint(34, 44) * s))
    bg = tuple(int(c) for c in np.array(im)[y, 60])
    bg = tuple(min(255, max(0, c + rnd.randint(-6, 6))) for c in bg)
    d.rectangle([int(W * 0.15), y - int(36 * s), int(W * 0.85), y + int(36 * s)], fill=bg)
    d.text((W // 2 + rnd.randint(-15, 15), y + rnd.randint(-4, 4)), txt, font=f, fill=(rnd.randint(0, 40),) * 3, anchor="mm")
    out = cards.pil_to_cv(im)
    x0, x1, y0, y1 = int(W * 0.15), int(W * 0.85), y - int(40 * s), y + int(40 * s)
    ok, enc = cv2.imencode(".jpg", out[y0:y1, x0:x1], [cv2.IMWRITE_JPEG_QUALITY, rnd.randint(55, 75)])
    out[y0:y1, x0:x1] = cv2.imdecode(enc, cv2.IMREAD_COLOR)
    return out


def tamper_copy_move(img: np.ndarray, seed: int = 0) -> np.ndarray:
    rnd = random.Random(seed)
    out = img.copy()
    H, W = out.shape[:2]
    bw, bh = int(W * rnd.uniform(0.12, 0.2)), int(H * rnd.uniform(0.12, 0.2))
    sx, sy = int(W * 0.5 - bw / 2), int(H * 0.77 - bh / 2)
    dx, dy = rnd.randint(60, W - bw - 60), rnd.randint(int(H * 0.15), int(H * 0.5))
    out[dy:dy + bh, dx:dx + bw] = img[sy:sy + bh, sx:sx + bw]
    return out


def forged_template(seed: int = 0, width: int = 1400) -> np.ndarray:
    rnd = random.Random(seed)
    rec = rand_record(rnd)
    style = {"bg": (rnd.randint(225, 255), rnd.randint(225, 255), rnd.randint(200, 255)),
             "border": (rnd.randint(0, 120), rnd.randint(0, 120), rnd.randint(0, 120)),
             "accent": (rnd.randint(100, 220), rnd.randint(60, 200), rnd.randint(0, 120)),
             "title_font": rnd.choice(["DejaVuSans-Bold.ttf", "DejaVuSerif.ttf"]),
             "body_font": rnd.choice(["DejaVuSans.ttf", "DejaVuSerif-Italic.ttf"]),
             "name_font": rnd.choice(["DejaVuSans-Bold.ttf", "DejaVuSerif.ttf"]),
             "seal": rnd.random() < 0.3, "qr": rnd.random() < 0.4, "layout_shift": rnd.randint(-160, 160), "width": width}
    rec["signature"] = "".join(rnd.choices("0123456789ABCDEF", k=16))  # invalid signature
    return cards.render_certificate(rec, style=style)
