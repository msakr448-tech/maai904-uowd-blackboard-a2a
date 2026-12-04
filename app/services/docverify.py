"""Staff document-verification dashboard: upload -> validation -> preprocessing -> OCR -> feature extraction ->
AI detection -> authenticity assessment -> report, with review workflow, audit trail and analytics.

The detection itself runs on the Blackboard (ocr_agent, registry_records_agent, forensics_agent, vlm_agent,
document_verification_agent). This module adds what a staff desk needs around it: input validation (PDF/JPG/PNG),
geometric correction, a second OCR pass on an enhanced image, document-element detection, localisation of suspicious
areas, a comparison with the details the staff member typed in, a three-way assessment with a confidence score,
an explanation, recommended next steps, a PDF report and the review decisions.

The assessment never says a document is officially authentic because of how it looks. Only a match with the
Registry's signed record can support "Likely authentic"; image forensics alone can only raise doubts.
"""
from __future__ import annotations

import base64
import hashlib
import io
import re
import uuid
from difflib import SequenceMatcher

import cv2
import numpy as np

from .. import db
from ..config import settings
from ..models.vision import ocr as ocr_mod

LABELS = {"likely_authentic": "Likely authentic", "potentially_fraudulent": "Potentially fraudulent",
          "inconclusive": "Inconclusive - manual review required"}
STATUSES = ("awaiting_review", "approved", "rejected", "escalated")
DECISIONS = {"approve": "approved", "reject": "rejected", "escalate": "escalated"}
UOWD_NAMES = ("university of wollongong in dubai", "uowd", "university of wollongong")
MAGIC = {b"%PDF": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png"}
META_FIELDS = ("student_name", "university", "degree_title", "graduation_date", "reference_number")


class InvalidUpload(ValueError):
    pass


# ------------------------------------------------------------------------------------------------ 1. upload
def decode_upload(data: str | bytes, filename: str = "") -> tuple[bytes, str]:
    if isinstance(data, str):
        if data.startswith("data:"):
            data = data.split(",", 1)[1] if "," in data else ""
        try:
            data = base64.b64decode(data, validate=False)
        except Exception as exc:
            raise InvalidUpload("The file could not be read.") from exc
    if not data:
        raise InvalidUpload("The file is empty.")
    if len(data) > settings.docverify_max_mb * 1024 * 1024:
        raise InvalidUpload(f"The file is larger than {settings.docverify_max_mb:g} MB.")
    mime = next((m for sig, m in MAGIC.items() if data.startswith(sig)), None)
    if not mime:
        raise InvalidUpload("Unsupported file type. Upload a PDF, JPG or PNG document.")
    return data, mime


def to_image(data: bytes, mime: str) -> tuple[np.ndarray, int]:
    """Returns the first page as a BGR image and the number of pages."""
    if mime == "application/pdf":
        try:
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(data)
            pages = len(pdf)
            if not pages:
                raise InvalidUpload("The PDF has no pages.")
            pil = pdf[0].render(scale=2.5).to_pil().convert("RGB")
            img = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
        except InvalidUpload:
            raise
        except Exception as exc:
            raise InvalidUpload("The PDF could not be opened (it may be encrypted or damaged).") from exc
        return img, pages
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise InvalidUpload("The image is damaged or not a real JPG/PNG.")
    return img, 1


def validate_image(img: np.ndarray) -> list[str]:
    h, w = img.shape[:2]
    if max(h, w) < 600 or min(h, w) < 400:
        raise InvalidUpload(f"The image is too small ({w}x{h}). Scan the document at 150 dpi or more.")
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if g.std() < 6:
        raise InvalidUpload("The page looks blank.")
    warnings = []
    if cv2.Laplacian(g, cv2.CV_64F).var() < 30:
        warnings.append("The scan is blurry; text recognition may be unreliable.")
    if g.mean() < 60 or g.mean() > 248:
        warnings.append("The scan is very dark or very bright.")
    return warnings


# ------------------------------------------------------------------------------------------------ 2. preprocessing
def _skew_angle(g: np.ndarray) -> float:
    th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    lines = cv2.HoughLinesP(th, 1, np.pi / 720, threshold=200, minLineLength=g.shape[1] // 4, maxLineGap=12)
    if lines is None:
        return 0.0
    angles = [np.degrees(np.arctan2(y2 - y1, x2 - x1)) for x1, y1, x2, y2 in lines.reshape(-1, 4)]
    angles = [a for a in angles if abs(a) < 15]
    return float(np.median(angles)) if angles else 0.0


def preprocess(img: np.ndarray) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Returns (geometry-corrected image for the forensic agents, enhanced image for OCR, steps applied).
    Forensic features (compression, noise) are measured on the corrected image without photometric changes,
    because sharpening or denoising would hide or invent traces of editing."""
    steps = []
    h, w = img.shape[:2]
    if h > w * 1.15:   # the certificate layout is landscape; try the rotation tesseract's OSD suggests, else 90 deg
        rot = None
        try:
            import pytesseract
            osd = pytesseract.image_to_osd(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
            m = re.search(r"Rotate: (\d+)", osd)
            rot = int(m.group(1)) if m else None
        except Exception:
            pass
        code = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(rot or 90)
        img = cv2.rotate(img, code)
        steps.append(f"rotated {rot or 90} degrees to landscape")
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    ang = _skew_angle(g)
    if 0.3 <= abs(ang) <= 15:
        h, w = img.shape[:2]
        M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
        img = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        steps.append(f"deskewed by {ang:.1f} degrees")
    if img.shape[1] < 1400:
        f = 1400 / img.shape[1]
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
        steps.append(f"upscaled x{f:.2f} to 1400 px width")
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
    enhanced = cv2.fastNlMeansDenoisingColored(cv2.cvtColor(lab, cv2.COLOR_LAB2BGR), None, 4, 4, 7, 15)
    steps.append("contrast equalised (CLAHE) and denoised for OCR")
    return img, enhanced, steps


# ------------------------------------------------------------------------------------------------ 4. features
def detect_elements(img: np.ndarray, ocr_text: str, qr: str | None) -> dict:
    """Structural elements a degree certificate is expected to have."""
    h, w = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    low = g[int(h * 0.62):, :]
    circles = cv2.HoughCircles(cv2.medianBlur(low, 5), cv2.HOUGH_GRADIENT, dp=1.2, minDist=w // 6, param1=120,
                               param2=45, minRadius=int(h * 0.04), maxRadius=int(h * 0.16))
    # signature lines: long, thin horizontal strokes in the bottom band
    th = cv2.threshold(low, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    horiz = cv2.morphologyEx(th, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(40, w // 12), 1)))
    n_lines = len([c for c in cv2.findContours(horiz, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
                   if cv2.boundingRect(c)[2] > w // 12])
    top = g[: int(h * 0.3), :]
    crest_ink = float((cv2.threshold(top, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1] > 0).mean())
    text = ocr_text.lower()
    payload = qr or ""
    return {"qr_code": bool(qr), "qr_is_uowd": payload.startswith("UOWD-VERIFY|"),
            "seal_or_stamp": circles is not None, "signature_lines": n_lines,
            "header_or_logo_ink": round(crest_ink, 3), "mentions_issuer": any(n in text for n in UOWD_NAMES),
            "reference_number": (re.search(r"UOWD-\d{4}-[A-Z0-9]{6}", ocr_text + " " + payload) or [None])[0]}


def suspicious_areas(img: np.ndarray, max_regions: int = 6, z_min: float = 6.0) -> tuple[list[dict], np.ndarray]:
    """Localises the strongest anomalies after aligning the page to the issuer's clean template (the same alignment
    the forensic model uses): regions that differ from the template outside the variable fields, background steps
    around the name/award/date lines (a pasted patch), and error-level-analysis hot spots. Boxes are drawn on the
    page as aligned to the template."""
    from ..models.vision import forensics as fx
    t = fx.template()
    gray = cv2.cvtColor(fx.standardize(img), cv2.COLOR_BGR2GRAY)
    regions: list[dict] = []
    if t.ok:
        a_raw, _ = fx._align(gray, t)
        base = cv2.cvtColor(a_raw, cv2.COLOR_GRAY2BGR)
        a = fx._flat(a_raw)
        ab = cv2.GaussianBlur(a, (5, 5), 1.5).astype(np.int16)
        rb = cv2.GaussianBlur(t.ref_flat, (5, 5), 1.5)
        k = np.ones((7, 7), np.uint8)
        hi, lo = cv2.dilate(rb, k).astype(np.int16), cv2.erode(rb, k).astype(np.int16)
        d = (np.maximum(0, ab - hi) + np.maximum(0, lo - ab)).astype(np.float32) * t.mask
        B = 24
        H, W = d.shape
        grid = np.array([[d[y:y + B, x:x + B].mean() for x in range(0, W - B + 1, B)] for y in range(0, H - B + 1, B)])
        mgrid = np.array([[t.mask[y:y + B, x:x + B].mean() for x in range(0, W - B + 1, B)] for y in range(0, H - B + 1, B)])
        med = float(np.median(grid[mgrid > 0.9])) + 1e-3
        for by, bx in zip(*np.where((grid > 4 * med + 3) & (mgrid > 0.9))):
            regions.append({"kind": "differs from the issuer template", "score": float(grid[by, bx]),
                            "box": [int(bx * B), int(by * B), B, B]})
        raw = cv2.normalize(a_raw, None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)
        names = ["name line", "award line", "date line"]
        for (y0, y1), nm in zip(t.var_bands, names):
            band = raw[y0:y1]
            w = band.shape[1]
            bg = band > np.percentile(band, 40)
            col = np.array([np.median(band[:, x][bg[:, x]]) if bg[:, x].sum() > 3 else np.nan for x in range(w)])
            xs = np.arange(w)
            okm = np.isfinite(col)
            okm[: int(w * 0.05)] = False
            okm[int(w * 0.95):] = False
            if okm.sum() < w * 0.3:
                continue
            resid = np.where(okm, col - np.polyval(np.polyfit(xs[okm], col[okm], 2), xs), np.nan)
            prof = np.convolve(np.nan_to_num(resid), np.ones(9) / 9, mode="same")
            step = np.abs(prof[12:] - prof[:-12])
            lo_, hi_ = int(w * 0.06), int(w * 0.94) - 12
            if hi_ <= lo_:
                continue
            seg = step[lo_:hi_]
            sc = float(seg.max() / (np.nanstd(resid) + 0.5))
            if sc > 5:
                # the patch lies between the two strongest steps
                order = np.argsort(-seg)
                xa = int(order[0] + lo_ + 6)
                xb = next((int(o + lo_ + 6) for o in order[1:] if abs(o + lo_ + 6 - xa) > 40), xa + 60)
                x0, x1 = sorted((xa, xb))
                regions.append({"kind": f"background step on the {nm} (possible pasted patch)", "score": sc,
                                "box": [x0, y0, max(20, x1 - x0), y1 - y0]})
    else:
        base = fx.standardize(img)
    if regions:   # keep only the strong template differences (light watermark/print noise also differs a little)
        top = max(r["score"] for r in regions)
        regions = [r for r in regions if r["score"] >= max(0.3 * top, 6.0) or "patch" in r["kind"]]
    # error level analysis on the same frame (used when no issuer template is available)
    ok, buf = cv2.imencode(".jpg", base, [cv2.IMWRITE_JPEG_QUALITY, 90])
    ela = cv2.cvtColor(cv2.absdiff(base, cv2.imdecode(buf, cv2.IMREAD_COLOR)), cv2.COLOR_BGR2GRAY).astype(np.float32)
    B = 32
    H, W = ela.shape
    blocks = np.array([[ela[y:y + B, x:x + B].mean() for x in range(0, W - B + 1, B)] for y in range(0, H - B + 1, B)])
    med, mad = np.median(blocks), np.median(np.abs(blocks - np.median(blocks))) + 1e-6
    z = (blocks - med) / (1.4826 * mad)
    for by, bx in zip(*np.where(z > z_min)) if not t.ok else []:
        regions.append({"kind": "compression inconsistency (ELA)", "score": float(z[by, bx]),
                        "box": [int(bx * B), int(by * B), B, B]})
    regions = _merge(sorted(regions, key=lambda r: -r["score"]))[:max_regions]
    annotated = base.copy()
    for i, r in enumerate(regions, 1):
        x, y, w, h = r["box"]
        col = (40, 40, 220) if "patch" in r["kind"] else (0, 140, 255)
        cv2.rectangle(annotated, (x, y), (x + w, y + h), col, 2)
        cv2.putText(annotated, str(i), (x, max(14, y - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)
        r["id"] = i
        r["score"] = round(r["score"], 1)
    return regions, annotated


def _merge(rs: list[dict]) -> list[dict]:
    out: list[dict] = []
    for r in rs:
        x, y, w, h = r["box"]
        for o in out:
            ox, oy, ow, oh = o["box"]
            if x <= ox + ow + w and ox <= x + w + w and y <= oy + oh + h and oy <= y + h + h:
                nx, ny = min(x, ox), min(y, oy)
                o["box"] = [nx, ny, max(x + w, ox + ow) - nx, max(y + h, oy + oh) - ny]
                o["score"] = max(o["score"], r["score"])
                break
        else:
            out.append(dict(r))
    return out


# ------------------------------------------------------------------------------------------------ 6. assessment
def _sim(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    norm = lambda s: re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()
    return round(SequenceMatcher(None, norm(a), norm(b)).ratio(), 2)


def compare_metadata(meta: dict, record: dict | None, extracted: dict, ocr_text: str) -> list[dict]:
    """Staff-entered details vs the Registry record (authoritative) or, failing that, the text read from the page."""
    rec = record or {}
    low = ocr_text.lower()
    pairs = {"student_name": rec.get("holder_name") or extracted.get("holder_name"),
             "degree_title": rec.get("award") or extracted.get("award"),
             "graduation_date": rec.get("conferral_date"),
             "reference_number": rec.get("doc_id") or extracted.get("reference_number"),
             "university": "University of Wollongong in Dubai" if (record or extracted.get("mentions_issuer")) else None}
    out = []
    for f in META_FIELDS:
        entered = (meta.get(f) or "").strip()
        if not entered:
            continue
        ref = pairs.get(f)
        s = _sim(entered, ref) if ref else None
        if f == "university" and entered and ref:
            s = 1.0 if any(n in entered.lower() for n in UOWD_NAMES) else s
        if s is None and entered.lower() in low:
            s, ref = 0.9, "found in the document text"
        out.append({"field": f, "entered": entered, "found": ref, "similarity": s,
                    "source": "Registry record" if record and pairs.get(f) and f != "university" else "document text",
                    "result": "not checked" if s is None else "match" if s >= 0.85 else "mismatch"})
    return out


def assess(final: dict, forensics: dict, elements: dict, fields: list[dict], meta: dict) -> dict:
    reg = final.get("registry") or {}
    tp = final.get("tamper_probability")
    tp = 0.5 if tp is None else float(tp)
    sig_ok = bool(reg.get("found") and reg.get("signature_valid") and not reg.get("revoked"))
    mismatches = [f for f in fields if f["result"] == "mismatch"]
    checked = [f for f in fields if f["result"] != "not checked"]
    claims_uowd = not meta.get("university") or any(n in meta["university"].lower() for n in UOWD_NAMES)
    reasons: list[str] = []
    if sig_ok:
        reasons.append("The certificate's QR code matches a signed record in the UOWD Registry.")
    elif reg.get("found"):
        reasons.append("A Registry record with this reference exists, but the signature on the document does not match it.")
    elif claims_uowd:
        reasons.append("No matching record was found in the UOWD Registry.")
    else:
        reasons.append("The document is from another institution, so it cannot be checked against UOWD records.")
    if reg.get("revoked"):
        reasons.append("The Registry record has been revoked.")
    for f in mismatches:
        reasons.append(f"The {f['field'].replace('_', ' ')} entered ('{f['entered']}') does not match the "
                       f"{f['source']} ('{f['found']}').")
    for s in final.get("signals") or []:
        reasons.append(f"Image forensics: {s}.")
    reasons.append(f"The forensic model estimates a {tp:.0%} probability that the image was edited.")
    # decision: the Registry signature is authoritative; visual evidence can only lower trust
    if final.get("verdict") == "INVALID" or reg.get("revoked") or (reg.get("found") and not reg.get("signature_valid")):
        label = "potentially_fraudulent"
        conf = max(0.75, tp) if reg.get("found") else max(0.6, tp)
    elif sig_ok and tp >= 0.6:
        label = "potentially_fraudulent"      # genuine record, but the image of it was edited
        conf = tp
    elif sig_ok and mismatches:
        label = "potentially_fraudulent" if any(f["similarity"] is not None and f["similarity"] < 0.6 for f in mismatches) \
            else "inconclusive"
        conf = 0.7 if label == "potentially_fraudulent" else 0.5
    elif sig_ok:
        label = "likely_authentic"
        conf = round(0.6 + 0.25 * (1 - tp) + 0.15 * (len(checked) - len(mismatches)) / max(1, len(checked)), 3) \
            if checked else round(0.6 + 0.3 * (1 - tp), 3)
    elif not claims_uowd:
        label = "inconclusive"
        conf = 0.5
    elif tp >= 0.8:
        label = "potentially_fraudulent"
        conf = tp
    else:
        label = "inconclusive"
        conf = round(0.5 + 0.3 * abs(tp - 0.5), 3)
    steps = {
        "likely_authentic": ["Confirm the holder's identity (ID card) before accepting the document.",
                             "Approve the submission; the decision is recorded in the audit trail."],
        "potentially_fraudulent": ["Do not accept the document yet.",
                                   "Escalate to the Registry and keep the original file and this report as evidence.",
                                   "Contact the holder and request an officially issued copy or verification letter."],
        "inconclusive": ["Request verification directly from the issuing institution's Registry or official "
                         "credential verification service.",
                         "Ask the holder for the original document or an official verification code.",
                         "Escalate if the institution cannot confirm it."],
    }[label]
    if not claims_uowd:
        steps.insert(0, f"Verify with {meta.get('university')} directly - UOWD records only cover UOWD awards.")
    return {"label": label, "label_text": LABELS[label], "confidence": round(float(min(conf, 0.99)), 3),
            "explanation": reasons, "next_steps": steps,
            "disclaimer": "This is decision support, not an official verification. Only a match with the issuing "
                          "institution's records can confirm a degree; staff make the final decision."}


# ------------------------------------------------------------------------------------------------ pipeline
def submit(file_data: str | bytes, filename: str, metadata: dict, actor: dict) -> dict:
    from . import flows
    data, mime = decode_upload(file_data, filename)
    img, pages = to_image(data, mime)
    warnings = validate_image(img)
    sid = "DOC-" + uuid.uuid4().hex[:10].upper()
    folder = settings.uploads_dir / "docverify" / sid
    folder.mkdir(parents=True, exist_ok=True)
    ext = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}[mime]
    (folder / f"original{ext}").write_bytes(data)
    corrected, enhanced, steps = preprocess(img)
    cv2.imwrite(str(folder / "corrected.png"), corrected)
    ok, buf = cv2.imencode(".jpg", corrected, [cv2.IMWRITE_JPEG_QUALITY, 95])
    # 3 + 5: OCR, QR, registry, forensics and the verdict run as a Blackboard problem
    bb = flows.verify_document(buf.tobytes(), (metadata.get("verification_code") or "").strip(), actor)
    snap = flows._bb("get_snapshot", problem_id=bb["problem_id"])
    entry = lambda t: next((e["data"] for e in snap["entries"] if e["topic"] == t), {})
    bb_ocr, forensics = entry("document_ocr"), entry("forensics")
    text2 = ocr_mod.ocr_text(enhanced)              # second OCR pass on the enhanced image
    text = (bb_ocr.get("raw_text") or "") + "\n" + text2
    qr = ocr_mod.read_qr(corrected) or ocr_mod.read_qr(enhanced)
    parsed = ocr_mod.parse_document(text2)
    elements = detect_elements(corrected, text, qr)
    extracted = {"holder_name": bb_ocr.get("holder_name") or parsed.get("holder_name"),
                 "award": bb_ocr.get("award") or parsed.get("award"),
                 "student_number": bb_ocr.get("student_number") or parsed.get("student_number"),
                 "reference_number": elements["reference_number"] or bb_ocr.get("doc_id"),
                 "mentions_issuer": elements["mentions_issuer"], "qr_payload": qr,
                 "ocr_text": re.sub(r"\n{2,}", "\n", text2).strip()[:2000]}
    # localisation is shown only when the forensic model already considers editing likely; on clean documents
    # local hot spots are normal print/compression variation and would only mislead the reviewer
    risky = (bb.get("tamper_probability") or 0) >= 0.5
    regions, annotated = suspicious_areas(corrected, z_min=4.0) if risky else ([], corrected)
    cv2.imwrite(str(folder / "annotated.png"), annotated if regions else corrected)
    record = (bb.get("registry") or {}).get("record")
    fields = compare_metadata(metadata, record, extracted, text)
    verdict = assess(bb, forensics, elements, fields, metadata)
    result = {"pipeline": {"upload": {"filename": filename, "mime": mime, "bytes": len(data), "pages": pages,
                                      "sha256": hashlib.sha256(data).hexdigest(), "warnings": warnings},
                           "preprocessing": steps, "ocr_engine": "Tesseract (two passes)",
                           "blackboard_problem": bb["problem_id"], "blackboard_verdict": bb.get("verdict"),
                           "agents": [t.get("agent") for t in bb.get("trace", []) if t.get("agent")]},
              "extracted": extracted, "elements": elements, "metadata_check": fields,
              "forensics": {"tamper_probability": bb.get("tamper_probability"), "signals": bb.get("signals") or [],
                            "doc_type": forensics.get("doc_type"), "model_available": forensics.get("model_available"),
                            "features": {k: v for k, v in (forensics.get("features") or {}).items()
                                         if k in ("template_corr", "tpl_inliers", "copy_move_count", "ela_block_maxratio",
                                                  "noise_block_maxratio", "tpl_anomalous_frac")}},
              "registry": bb.get("registry"), "registry_case": bb.get("ticket"), "suspicious_areas": regions,
              **verdict}
    now = db.now()
    db.execute("INSERT INTO doc_submissions(id,submitted_by,filename,mime,sha256,pages,metadata,problem_id,result,label,"
               "confidence,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (sid, actor["id"], filename[:200], mime, result["pipeline"]["upload"]["sha256"], pages,
                db.dumps({k: (metadata.get(k) or "")[:200] for k in META_FIELDS}), bb["problem_id"], db.dumps(result),
                verdict["label"], verdict["confidence"], "awaiting_review", now, now))
    audit(sid, actor, "submitted", f"{filename} -> {verdict['label_text']} ({verdict['confidence']:.0%})")
    db.metric("docverify_submission", 1, label=verdict["label"])
    return get(sid)


def audit(sid: str, actor: dict | None, action: str, note: str = "") -> None:
    db.execute("INSERT INTO doc_audit(submission_id,ts,actor_id,actor_name,action,note) VALUES (?,?,?,?,?,?)",
               (sid, db.now(), (actor or {}).get("id"), (actor or {}).get("full_name", "system"), action, note[:500]))


def get(sid: str) -> dict | None:
    r = db.one("SELECT s.*, u.full_name submitted_by_name FROM doc_submissions s LEFT JOIN users u ON u.id=s.submitted_by "
               "WHERE s.id=?", (sid,))
    if not r:
        return None
    r["metadata"] = db.loads(r["metadata"], {})
    r["result"] = db.loads(r["result"], {})
    r["label_text"] = LABELS.get(r["label"], r["label"])
    r["audit"] = db.query("SELECT ts, actor_name, action, note FROM doc_audit WHERE submission_id=? ORDER BY ts", (sid,))
    return r


def listing(status: str = "", label: str = "", q: str = "", limit: int = 200) -> list[dict]:
    sql, args = ("SELECT s.id, s.filename, s.label, s.confidence, s.status, s.created_at, s.updated_at, s.metadata, "
                 "u.full_name submitted_by_name FROM doc_submissions s LEFT JOIN users u ON u.id=s.submitted_by WHERE 1=1"), []
    if status:
        sql += " AND s.status=?"
        args.append(status)
    if label:
        sql += " AND s.label=?"
        args.append(label)
    if q:
        sql += " AND (s.id LIKE ? OR s.filename LIKE ? OR s.metadata LIKE ?)"
        args += [f"%{q}%"] * 3
    rows = db.query(sql + " ORDER BY s.created_at DESC LIMIT ?", (*args, min(int(limit), 500)))
    for r in rows:
        r["metadata"] = db.loads(r["metadata"], {})
        r["label_text"] = LABELS.get(r["label"], r["label"])
    return rows


def decide(sid: str, action: str, note: str, actor: dict) -> dict:
    if action not in DECISIONS:
        raise ValueError("Unknown decision.")
    s = get(sid)
    if not s:
        raise LookupError(sid)
    if action in ("approve", "reject") and not note.strip() and s["label"] != "likely_authentic":
        raise ValueError("Add a short reason when overriding or rejecting a flagged document.")
    db.execute("UPDATE doc_submissions SET status=?, decided_by=?, decided_at=?, updated_at=? WHERE id=?",
               (DECISIONS[action], actor["id"], db.now(), db.now(), sid))
    audit(sid, actor, DECISIONS[action], note)
    if action == "escalate":
        from . import tickets as ticket_svc
        t = ticket_svc.create("registry", f"Escalated document verification {sid}",
                              f"{s['label_text']} ({s['confidence']:.0%}). {note}".strip(),
                              fields={"submission": sid, "problem_id": s["problem_id"]}, audience="staff",
                              problem_id=s["problem_id"], decision="escalated", priority="P1")
        audit(sid, actor, "registry case raised", t["id"])
    return get(sid)


def analytics() -> dict:
    tot = db.one("SELECT count(*) n FROM doc_submissions")["n"]
    by_label = {r["label"]: r["n"] for r in db.query("SELECT label, count(*) n FROM doc_submissions GROUP BY label")}
    by_status = {r["status"]: r["n"] for r in db.query("SELECT status, count(*) n FROM doc_submissions GROUP BY status")}
    daily = db.query("SELECT date(created_at,'unixepoch') d, count(*) n, sum(label='likely_authentic') authentic, "
                     "sum(label='potentially_fraudulent') flagged, sum(label='inconclusive') inconclusive "
                     "FROM doc_submissions WHERE created_at>? GROUP BY d ORDER BY d", (db.now() - 30 * 86400,))
    return {"total": tot, "likely_authentic": by_label.get("likely_authentic", 0),
            "flagged": by_label.get("potentially_fraudulent", 0), "inconclusive": by_label.get("inconclusive", 0),
            "pending_review": by_status.get("awaiting_review", 0) + by_status.get("escalated", 0),
            "by_status": by_status, "daily": daily}


def image_path(sid: str, kind: str):
    if kind not in ("corrected", "annotated"):
        return None
    p = settings.uploads_dir / "docverify" / sid / f"{kind}.png"
    return p if p.exists() else None


# ------------------------------------------------------------------------------------------------ 7. report
def report_pdf(sid: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    s = get(sid)
    if not s:
        raise LookupError(sid)
    r = s["result"]
    st = getSampleStyleSheet()
    P = lambda t, style="BodyText": Paragraph(_xml(str(t)), st[style])
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.8 * cm, rightMargin=1.8 * cm, topMargin=1.6 * cm,
                            bottomMargin=1.6 * cm, title=f"Verification report {sid}")
    col = {"likely_authentic": colors.HexColor("#1b7a3d"), "potentially_fraudulent": colors.HexColor("#b3261e"),
           "inconclusive": colors.HexColor("#946200")}[s["label"]]
    story = [P("UOWD document verification report", "Title"),
             P(f"Submission {sid} - {s['filename']} - submitted by {s['submitted_by_name']} on "
               f"{_dt(s['created_at'])}. Status: {s['status'].replace('_', ' ')}."),
             Spacer(1, 8),
             Table([[P(f"<b>{s['label_text']}</b>"), P(f"Confidence {s['confidence']:.0%}")]],
                   colWidths=[11 * cm, 6 * cm], style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), col),
                                                                  ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
                                                                  ("BOX", (0, 0), (-1, -1), 0.5, col)])),
             Spacer(1, 8), P("Why", "Heading2"), *[P("- " + x) for x in r.get("explanation", [])],
             P("Recommended next steps", "Heading2"), *[P("- " + x) for x in r.get("next_steps", [])]]
    ex = r.get("extracted", {})
    rows = [["Field", "Value"], ["Holder name", ex.get("holder_name") or "-"], ["Award", ex.get("award") or "-"],
            ["Student number", ex.get("student_number") or "-"], ["Reference number", ex.get("reference_number") or "-"],
            ["QR code", "found" if r.get("elements", {}).get("qr_code") else "not found"],
            ["Seal / stamp", "detected" if r.get("elements", {}).get("seal_or_stamp") else "not detected"],
            ["Signature lines", str(r.get("elements", {}).get("signature_lines", 0))]]
    story += [P("Extracted information", "Heading2"), _table(rows, P)]
    if r.get("metadata_check"):
        story += [P("Details entered by staff", "Heading2"),
                  _table([["Field", "Entered", "Found", "Result"]] +
                         [[f["field"].replace("_", " "), f["entered"], f["found"] or "-",
                           f["result"] + (f" ({f['similarity']:.0%})" if f["similarity"] is not None else "")]
                          for f in r["metadata_check"]], P)]
    fz = r.get("forensics", {})
    story += [P("Forensic analysis", "Heading2"),
              P(f"Tamper probability: {fz.get('tamper_probability') if fz.get('tamper_probability') is not None else 'n/a'}. "
                f"Signals: {', '.join(fz.get('signals') or []) or 'none'}.")]
    p = image_path(sid, "annotated")
    if p:
        im = cv2.imread(str(p))
        h, w = im.shape[:2]
        story += [Image(str(p), width=16 * cm, height=16 * cm * h / w)]
    if r.get("suspicious_areas"):
        story += [_table([["#", "Kind", "Score"]] + [[str(a["id"]), a["kind"], str(a["score"])]
                                                     for a in r["suspicious_areas"]], P)]
    pl = r.get("pipeline", {})
    story += [P("Processing", "Heading2"),
              P(f"File {pl.get('upload', {}).get('mime')} ({pl.get('upload', {}).get('pages')} page(s)), SHA-256 "
                f"{pl.get('upload', {}).get('sha256', '')[:16]}... Preprocessing: {'; '.join(pl.get('preprocessing', []))}. "
                f"Blackboard problem {pl.get('blackboard_problem')} (verdict {pl.get('blackboard_verdict')})."),
              P("Audit trail", "Heading2"),
              _table([["When", "Who", "Action", "Note"]] + [[_dt(a["ts"]), a["actor_name"], a["action"], a["note"] or ""]
                                                          for a in s["audit"]], P),
              Spacer(1, 10), P(r.get("disclaimer", ""), "Italic")]
    doc.build(story)
    return buf.getvalue()


def _table(rows, P):
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle
    t = Table([[P(c) for c in row] for row in rows], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c8cdd5")),
                           ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef1f5")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return t


def _xml(s: str) -> str:
    keep = s.replace("<b>", "\x01").replace("</b>", "\x02")
    keep = keep.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return keep.replace("\x01", "<b>").replace("\x02", "</b>")


def _dt(ts: float | None) -> str:
    import datetime as _d
    return _d.datetime.fromtimestamp(ts or 0).strftime("%d %b %Y %H:%M")
