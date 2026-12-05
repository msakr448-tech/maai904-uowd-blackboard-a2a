"""Renders SPECIMEN student ID cards and degree certificates for the demo and for synthetic training data.

Every image carries a visible "SPECIMEN - SYNTHETIC DEMO" watermark and a generic crest: they exist to
exercise the verification pipeline and to train the forgery detector, not to look like real documents.
"""
from __future__ import annotations

import math
import random
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import signing

FONT_DIR = Path(__file__).resolve().parent.parent / "assets_fonts"
NAVY = (0, 30, 80)
RED = (200, 16, 46)
GOLD = (176, 141, 68)


def font(name: str = "DejaVuSans.ttf", size: int = 20) -> ImageFont.FreeTypeFont:
    # Prefer the operating system font package; do not bundle/share font binaries.
    try:
        return ImageFont.truetype(name, size)
    except Exception:
        return ImageFont.load_default(size=size)


def pil_to_cv(im: Image.Image) -> np.ndarray:
    return cv2.cvtColor(np.array(im.convert("RGB")), cv2.COLOR_RGB2BGR)


def cv_to_pil(img: np.ndarray) -> Image.Image:
    return Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))


def qr_image(payload: str, size: int) -> Image.Image:
    enc = cv2.QRCodeEncoder.create()
    q = enc.encode(payload)
    q = cv2.resize(q, (size - 16, size - 16), interpolation=cv2.INTER_NEAREST)
    q = cv2.copyMakeBorder(q, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=255)
    return Image.fromarray(q).convert("RGB")


def crest(draw: ImageDraw.ImageDraw, cx: int, cy: int, s: int, color=NAVY, accent=RED) -> None:
    """Generic shield crest (not the university's real coat of arms)."""
    pts = [(cx - s, cy - s), (cx + s, cy - s), (cx + s, cy + int(0.2 * s)), (cx, cy + int(1.2 * s)), (cx - s, cy + int(0.2 * s))]
    draw.polygon(pts, fill=color)
    inner = [(x * 0.8 + cx * 0.2, y * 0.8 + cy * 0.2) for x, y in pts]
    draw.polygon(inner, outline=(255, 255, 255), width=max(1, s // 12))
    draw.rectangle([cx - s // 8, cy - int(0.7 * s), cx + s // 8, cy + int(0.7 * s)], fill=accent)
    draw.rectangle([cx - int(0.55 * s), cy - s // 8, cx + int(0.55 * s), cy + s // 8], fill=accent)


def watermark(im: Image.Image, text: str = "SPECIMEN - SYNTHETIC DEMO", alpha: int = 46) -> Image.Image:
    w, h = im.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    f = font("DejaVuSans-Bold.ttf", max(18, w // 22))
    for i, y in enumerate(range(-h, 2 * h, max(40, h // 3))):  # all offsets relative -> scale invariant
        d.text((-w // 4 + (i % 2) * int(w * 0.086), y), (text + "     ") * 3, font=f, fill=(200, 16, 46, alpha))
    layer = layer.rotate(25, center=(w // 2, h // 2))
    return Image.alpha_composite(im.convert("RGBA"), layer).convert("RGB")


def avatar(size: int, seed: int = 0) -> Image.Image:
    rnd = random.Random(seed)
    bg = tuple(rnd.randint(180, 230) for _ in range(3))
    im = Image.new("RGB", (size, int(size * 1.25)), bg)
    d = ImageDraw.Draw(im)
    skin = rnd.choice([(241, 194, 125), (224, 172, 105), (198, 134, 66), (141, 85, 36), (255, 219, 172)])
    w, h = im.size
    d.ellipse([w * 0.28, h * 0.16, w * 0.72, h * 0.56], fill=skin)
    d.ellipse([w * 0.12, h * 0.6, w * 0.88, h * 1.25], fill=rnd.choice([(30, 60, 110), (60, 60, 60), (120, 30, 40)]))
    return im


def render_id_card(user: dict, photo: np.ndarray | None = None, *, role: str = "STUDENT",
                   valid_until: str = "31/08/2028") -> np.ndarray:
    from pathlib import Path

    W, H = 1012, 638
    im = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 150], fill=NAVY)
    d.rectangle([0, 150, W, 162], fill=RED)

    logo_path = Path(__file__).resolve().parents[1] / "web" / "assets" / "images" / "my_uowd_logo.png"
    logo = Image.open(logo_path).convert("RGBA")
    logo.thumbnail((300, 125), Image.Resampling.LANCZOS)
    im.paste(logo, (35, (150 - logo.height) // 2), logo)

    # photo
    px, py, pw, ph = 50, 200, 270, 340
    if photo is not None:
        p = cv_to_pil(photo)
        p = p.resize((pw, ph))
    else:
        p = avatar(pw, hash(user.get("username", "")) % 1000).resize((pw, ph))
    im.paste(p, (px, py))
    d.rectangle([px - 2, py - 2, px + pw + 2, py + ph + 2], outline=NAVY, width=3)
    x = 360
    d.text((x, 200), role, font=font("DejaVuSans-Bold.ttf", 30), fill=RED)
    d.text((x, 255), "Name: " + user["full_name"], font=font("DejaVuSans-Bold.ttf", 32), fill=(20, 20, 20))
    d.text((x, 315), "ID No: " + user["username"], font=font("DejaVuSans-Bold.ttf", 34), fill=(20, 20, 20))
    if user.get("program"):
        d.text((x, 375), user["program"][:38], font=font("DejaVuSans.ttf", 24), fill=(60, 60, 60))
    d.text((x, 420), f"Valid until: {valid_until}", font=font("DejaVuSans.ttf", 24), fill=(60, 60, 60))
    sig = signing.sign(user["username"], user["full_name"])
    q = qr_image(signing.id_payload(user["username"], sig), 170)
    im.paste(q, (W - 210, 440))
    d.text((x, 560), "Property of UOWD. If found, return to Registry.", font=font("DejaVuSans.ttf", 18), fill=(90, 90, 90))
    im = watermark(im, alpha=38)
    return pil_to_cv(im)


def render_certificate(rec: dict, *, style: dict | None = None) -> np.ndarray:
    """rec: doc_id, holder_name, award, conferral_date, student_number, signature (optional)."""
    st = {"bg": (252, 248, 236), "border": NAVY, "accent": GOLD, "title_font": "DejaVuSerif-Bold.ttf",
          "body_font": "DejaVuSerif.ttf", "name_font": "DejaVuSerif-Italic.ttf", "seal": True, "qr": True,
          "layout_shift": 0, "width": 1400}
    st.update(style or {})
    W = st["width"]
    H = int(W * 0.707)
    k = W / 1400.0  # every coordinate and font size is designed at 1400 px and scaled

    def S(v: float) -> int:
        return int(round(v * k))

    im = Image.new("RGB", (W, H), st["bg"])
    d = ImageDraw.Draw(im)
    for i, wd in enumerate((14, 3)):
        m = S(30 + i * 26)
        d.rectangle([m, m, W - m, H - m], outline=st["border"], width=max(1, S(wd)))
    cx0 = W // 2 + S(st["layout_shift"])
    crest(d, cx0, S(150), S(55), st["border"], RED)
    d.text((cx0, S(250)), "University of Wollongong in Dubai", font=font(st["title_font"], S(46)), fill=st["border"], anchor="mm")
    d.text((cx0, S(330)), "This is to certify that", font=font(st["body_font"], S(28)), fill=(40, 40, 40), anchor="mm")
    d.text((cx0, S(400)), rec["holder_name"], font=font(st["name_font"], S(54)), fill=(10, 10, 10), anchor="mm")
    d.text((cx0, S(470)), "having fulfilled the requirements was admitted to the degree of", font=font(st["body_font"], S(26)),
           fill=(40, 40, 40), anchor="mm")
    d.text((cx0, S(530)), rec["award"], font=font(st["title_font"], S(40)), fill=st["border"], anchor="mm")
    d.text((cx0, S(590)), f"Conferred on {rec['conferral_date']}", font=font(st["body_font"], S(26)), fill=(40, 40, 40), anchor="mm")
    # signatures (generic lines) and the seal sit in the bottom band (y 690-900 at 1400 px)
    base = S(820)
    for i, label in enumerate(("President", "Registrar")):
        x0 = S(180) + i * (W - S(560))
        d.line([x0, base, x0 + S(200), base], fill=(30, 30, 30), width=max(1, S(2)))
        rnd = random.Random(rec["doc_id"] + label)
        pts = [(x0 + S(10 + j * 18), base - S(20) + S(rnd.randint(-14, 10))) for j in range(11)]
        d.line(pts, fill=(20, 40, 120), width=max(1, S(3)))
        d.text((x0 + S(100), base + S(20)), label, font=font(st["body_font"], S(22)), fill=(40, 40, 40), anchor="mm")
    if st["seal"]:
        cx, cy, r = cx0, S(760), S(70)
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=st["accent"])
        for j in range(36):
            a = 2 * math.pi * j / 36
            d.line([cx + (r - S(8)) * math.cos(a), cy + (r - S(8)) * math.sin(a), cx + r * math.cos(a), cy + r * math.sin(a)],
                   fill=(255, 250, 230), width=max(1, S(2)))
        d.text((cx, cy), "UOWD", font=font("DejaVuSerif-Bold.ttf", S(26)), fill=(255, 250, 230), anchor="mm")
    sig = rec.get("signature") or signing.sign(rec["doc_id"], rec["student_number"], rec["holder_name"], rec["award"],
                                              rec["conferral_date"])
    d.text((S(70), H - S(95)), f"Document No: {rec['doc_id']}   Verification code: {rec['doc_id']}|{sig}",
           font=font("DejaVuSans.ttf", S(20)), fill=(60, 60, 60))
    if st["qr"]:
        q = qr_image(signing.doc_payload(rec["doc_id"], sig), S(150))
        im.paste(q, (W - S(210), H - S(270)))
    im = watermark(im, alpha=30)
    return pil_to_cv(im)
