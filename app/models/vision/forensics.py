"""Image-forensics feature extraction + trained classifiers for academic-document verification.

Features (all classic computer vision, CPU-only, explainable):
  ELA (error level analysis) statistics, block-noise inconsistency, sharpness inconsistency,
  copy-move evidence (ORB self-matching), colour statistics and template correlation.
Classifiers are trained by `pipeline/stages/train_doc_models.py` on synthetic genuine/tampered documents:
  models/vision/doc_type.joblib       - degree | transcript | id_card | other
  models/vision/doc_forensics.joblib  - genuine (0) vs tampered (1)
"""
from __future__ import annotations

import logging
from pathlib import Path

import cv2
import joblib
import numpy as np

from ...config import settings

log = logging.getLogger("forensics")
VDIR = settings.models_dir / "vision"

FEATURE_NAMES = [
    "ela_mean", "ela_std", "ela_p99", "ela_block_cv", "ela_block_maxratio",
    "noise_block_cv", "noise_block_maxratio", "sharp_block_cv",
    "copy_move_ratio", "copy_move_count",
    "sat_mean", "sat_std", "edge_density", "template_corr", "aspect", "white_ratio",
    "tpl_inliers", "tpl_block_max", "tpl_block_p99", "tpl_block_ratio", "tpl_anomalous_frac", "tpl_top5",
    "var_bg_shift", "var_stroke_ratio", "var_edge_step", "fixed_bg_step",
]


class _Template:
    """Issuer template (models/vision/template_ref.png) + ORB features + masks of the variable fields."""

    def __init__(self) -> None:
        p = VDIR / "template_ref.png"
        self.ok = p.exists()
        if not self.ok:
            return
        self.ref = cv2.cvtColor(standardize(cv2.imread(str(p))), cv2.COLOR_BGR2GRAY)
        self.H, self.W = self.ref.shape
        self.orb = cv2.ORB_create(3000)
        self.kp, self.des = self.orb.detectAndCompute(self.ref, None)
        k = self.W / 1400.0
        H, W = self.H, self.W
        m = np.ones((H, W), np.uint8)
        self.var_bands = []
        for yc, h in ((400, 46), (530, 34), (590, 22)):          # name, award, date lines
            y0, y1 = int((yc - h) * k), int((yc + h) * k)
            m[y0:y1, :] = 0
            self.var_bands.append((y0, y1))
        m[int(740 * k):int(860 * k), :int(420 * k)] = 0            # President signature
        m[int(740 * k):int(860 * k), W - int(420 * k):] = 0        # Registrar signature + QR
        m[H - int(290 * k):H - int(100 * k), W - int(240 * k):] = 0  # QR
        m[H - int(125 * k):H - int(60 * k), :] = 0                  # document number line
        bx, by = int(W * 0.035), int(H * 0.035)   # outer frame: warping borders / background behind a photo
        m[:by, :] = 0
        m[-by:, :] = 0
        m[:, :bx] = 0
        m[:, -bx:] = 0
        self.mask = m
        self.ref_flat = _flat(self.ref)
        self.quad = find_quad(self.ref)


_TPL: "_Template | None" = None


def template() -> "_Template":
    global _TPL
    if _TPL is None:
        _TPL = _Template()
    return _TPL


def _flat(g: np.ndarray) -> np.ndarray:
    """Flat-field correction: removes shadows / uneven lighting from phone photos."""
    bg = cv2.medianBlur(cv2.dilate(g, np.ones((7, 7), np.uint8)), 31).astype(np.float32) + 1.0
    return np.clip(g.astype(np.float32) / bg * 235.0, 0, 255).astype(np.uint8)


def _order(pts: np.ndarray) -> np.ndarray:
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.float32([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]])


def find_quad(g: np.ndarray) -> np.ndarray | None:
    """Largest 4-corner contour (document edge or printed border), like a phone scanner app."""
    small = cv2.GaussianBlur(g, (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(small, 40, 120), np.ones((3, 3), np.uint8))
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    area = g.shape[0] * g.shape[1]
    best = None
    for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:8]:
        if cv2.contourArea(c) < 0.5 * area:
            break
        ap = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(ap) == 4:
            best = _order(ap.reshape(4, 2).astype(np.float32))
            break
    return best


def _ecc(warped: np.ndarray, t: "_Template") -> np.ndarray:
    try:  # ECC refinement on a half-size pair
        sm = 0.5
        a = cv2.resize(_flat(warped), None, fx=sm, fy=sm).astype(np.float32)
        r = cv2.resize(t.ref_flat, None, fx=sm, fy=sm).astype(np.float32)
        warp = np.eye(3, dtype=np.float32)
        _, warp = cv2.findTransformECC(r, a, warp, cv2.MOTION_HOMOGRAPHY,
                                       (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-5), None, 5)
        S = np.diag([sm, sm, 1.0]).astype(np.float32)
        full = np.linalg.inv(S) @ warp @ S
        return cv2.warpPerspective(warped, full, (t.W, t.H), flags=cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP, borderValue=255)
    except cv2.error:
        return warped


def _fit_err(a: np.ndarray, t: "_Template") -> float:
    d = cv2.absdiff(cv2.GaussianBlur(_flat(a), (9, 9), 3), cv2.GaussianBlur(t.ref_flat, (9, 9), 3)).astype(np.float32)
    return float((d * t.mask).sum() / (t.mask.sum() + 1))


def _align(g: np.ndarray, t: "_Template") -> tuple[np.ndarray, int]:
    """Try document-quad rectification, ORB+RANSAC homography and plain resize; refine each with ECC and keep
    the candidate that fits the issuer template best (robust to photos, scans and screenshots)."""
    cands: list[tuple[np.ndarray, int]] = []
    q = find_quad(g)
    if q is not None and t.quad is not None:
        cands.append((cv2.getPerspectiveTransform(q, t.quad), 400))
    k, d = t.orb.detectAndCompute(g, None)
    if d is not None and t.des is not None:
        ms = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d, t.des, k=2)
        good = [a for a, b in (m for m in ms if len(m) == 2) if a.distance < 0.72 * b.distance]
        if len(good) >= 12:
            src = np.float32([k[a.queryIdx].pt for a in good])
            dst = np.float32([t.kp[a.trainIdx].pt for a in good])
            Hm, inl = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
            if Hm is not None:
                sx, sy = np.hypot(Hm[0, 0], Hm[1, 0]), np.hypot(Hm[0, 1], Hm[1, 1])
                if 0.8 < sx < 1.25 and 0.8 < sy < 1.25 and abs(Hm[2, 0]) < 1e-3 and abs(Hm[2, 1]) < 1e-3:
                    cands.append((Hm, int(inl.sum())))
    cands.append((np.diag([t.W / g.shape[1], t.H / g.shape[0], 1.0]), 0))
    best, best_err, best_n = None, 1e18, 0
    for Hm, n in cands:
        w = _ecc(cv2.warpPerspective(g, Hm, (t.W, t.H), borderValue=255), t)
        e = _fit_err(w, t)
        if e < best_err:
            best, best_err, best_n = w, e, n
    return best, best_n


def _stroke(band: np.ndarray) -> float:
    ink = (band < 110).astype(np.uint8)
    if ink.sum() < 30:
        return 0.0
    dist = cv2.distanceTransform(ink, cv2.DIST_L2, 3)
    return float(dist[ink > 0].mean())


def template_features(gray: np.ndarray) -> list[float]:
    """Align the scan to the issuer template and look for local differences outside the variable fields,
    background shifts behind variable text (pasted patches) and stroke-width mismatch between text lines."""
    t = template()
    if not t.ok:
        return [0.0] * 10
    a_raw, inl = _align(gray, t)
    a = _flat(a_raw)
    ab = cv2.GaussianBlur(a, (5, 5), 1.5).astype(np.int16)
    rb = cv2.GaussianBlur(t.ref_flat, (5, 5), 1.5)
    k = np.ones((7, 7), np.uint8)
    hi, lo = cv2.dilate(rb, k).astype(np.int16), cv2.erode(rb, k).astype(np.int16)
    d = (np.maximum(0, ab - hi) + np.maximum(0, lo - ab)).astype(np.float32) * t.mask  # misalignment-tolerant diff
    b = _blocks(d, 24).mean(axis=(1, 2))
    mb = _blocks(t.mask.astype(np.float32), 24).mean(axis=(1, 2))
    b = b[mb > 0.9]
    med = float(np.median(b)) + 1e-3
    srt = np.sort(b)
    # variable fields: a pasted patch leaves a background tone step at its left/right edges
    raw = cv2.normalize(a_raw, None, 0, 255, cv2.NORM_MINMAX).astype(np.float32)
    shifts, strokes, steps = [], [], []
    for y0, y1 in t.var_bands + [(int(t.H * 0.30), int(t.H * 0.36))]:
        band = raw[y0:y1]
        w = band.shape[1]
        bgmask = band > np.percentile(band, 40)
        colmed = np.array([np.median(band[:, x][bgmask[:, x]]) if bgmask[:, x].sum() > 3 else np.nan for x in range(w)])
        xs = np.arange(w)
        ok = np.isfinite(colmed)
        ok[: int(w * 0.05)] = False
        ok[int(w * 0.95):] = False
        if ok.sum() < w * 0.3:
            continue
        fit = np.polyval(np.polyfit(xs[ok], colmed[ok], 2), xs)
        resid = np.where(ok, colmed - fit, np.nan)
        prof = np.convolve(np.nan_to_num(resid), np.ones(9) / 9, mode="same")
        step = np.abs(prof[12:] - prof[:-12])
        step = step[int(w * 0.06): int(w * 0.94) - 12]
        noise = np.nanstd(resid) + 0.5
        steps.append(float(step.max() / noise) if step.size else 0.0)
        c = resid[int(w * 0.3):int(w * 0.7)]
        m = np.concatenate([resid[int(w * 0.05):int(w * 0.13)], resid[int(w * 0.87):int(w * 0.95)]])
        if np.isfinite(c).sum() > 5 and np.isfinite(m).sum() > 5:
            shifts.append(abs(float(np.nanmedian(c) - np.nanmedian(m))))
        strokes.append(_stroke(a[y0:y1]))
    ref_strokes = [s for s in strokes if s > 0]
    stroke_ratio = (max(ref_strokes) / (min(ref_strokes) + 1e-3)) if len(ref_strokes) >= 2 else 1.0
    return [inl / 100.0, float(b.max()), float(np.percentile(b, 99)), float(b.max()) / med, float((b > 4 * med + 3).mean()),
            float(srt[-5:].mean()), max(shifts[:3]) if shifts[:3] else 0.0, stroke_ratio,
            max(steps[:3]) if steps[:3] else 0.0, steps[3] if len(steps) > 3 else 0.0]


def _blocks(a: np.ndarray, size: int = 32) -> np.ndarray:
    h, w = a.shape[:2]
    h2, w2 = h - h % size, w - w % size
    a = a[:h2, :w2]
    return a.reshape(h2 // size, size, w2 // size, size).swapaxes(1, 2).reshape(-1, size, size)


def _ratio_cv(vals: np.ndarray) -> tuple[float, float]:
    vals = vals[np.isfinite(vals)]
    if vals.size == 0:
        return 0.0, 0.0
    med = np.median(vals) + 1e-6
    return float(vals.std() / (vals.mean() + 1e-6)), float(np.percentile(vals, 99) / med)


def standardize(img: np.ndarray, width: int = 900) -> np.ndarray:
    h, w = img.shape[:2]
    return cv2.resize(img, (width, int(h * width / w)), interpolation=cv2.INTER_AREA)


def template_reference() -> np.ndarray | None:
    p = VDIR / "template_mean.npy"
    return np.load(p) if p.exists() else None


def features(img: np.ndarray) -> np.ndarray:
    img = standardize(img)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # --- ELA
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    re = cv2.imdecode(enc, cv2.IMREAD_COLOR)
    ela = cv2.absdiff(img, re).astype(np.float32).mean(axis=2)
    eb = _blocks(ela).mean(axis=(1, 2))
    ela_cv, ela_mr = _ratio_cv(eb)
    # --- noise residual
    resid = gray.astype(np.float32) - cv2.medianBlur(gray, 3).astype(np.float32)
    nb = _blocks(resid).var(axis=(1, 2))
    textured = nb > 1.0
    n_cv, n_mr = _ratio_cv(nb[textured] if textured.sum() > 8 else nb)
    # --- sharpness
    lap = cv2.Laplacian(gray, cv2.CV_32F)
    sb = _blocks(lap).var(axis=(1, 2))
    s_cv, _ = _ratio_cv(sb[sb > 5] if (sb > 5).sum() > 8 else sb)
    # --- copy-move: ORB self matching with spatial separation
    orb = cv2.ORB_create(nfeatures=700)
    kps, des = orb.detectAndCompute(gray, None)
    cm = 0
    if des is not None and len(kps) > 10:
        bf = cv2.BFMatcher(cv2.NORM_HAMMING)
        for ms in bf.knnMatch(des, des, k=3):
            for m in ms[1:]:
                if m.distance < 18:
                    p1, p2 = np.array(kps[m.queryIdx].pt), np.array(kps[m.trainIdx].pt)
                    if np.linalg.norm(p1 - p2) > 40:
                        cm += 1
    cm_ratio = cm / (len(kps) + 1)
    # --- colour / layout
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    edges = cv2.Canny(gray, 80, 160)
    ref = template_reference()
    small = cv2.resize(gray, (64, 45)).astype(np.float32)
    tcorr = float(np.corrcoef(small.ravel(), ref.ravel())[0, 1]) if ref is not None and ref.shape == small.shape else 0.0
    return np.array([
        ela.mean(), ela.std(), np.percentile(ela, 99), ela_cv, ela_mr,
        n_cv, n_mr, s_cv, cm_ratio, cm,
        hsv[..., 1].mean(), hsv[..., 1].std(), edges.mean() / 255.0, tcorr,
        img.shape[1] / img.shape[0], (gray > 230).mean(),
    ] + template_features(gray), dtype=np.float32)


def hog_features(img: np.ndarray) -> np.ndarray:
    from skimage.feature import hog
    g = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (128, 96))
    h = hog(g, orientations=9, pixels_per_cell=(16, 16), cells_per_block=(2, 2), feature_vector=True)
    hsv = cv2.cvtColor(cv2.resize(img, (64, 48)), cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [8, 4], [0, 180, 0, 256]).ravel()
    hist = hist / (hist.sum() + 1e-6)
    return np.concatenate([h, hist, [img.shape[1] / img.shape[0]]]).astype(np.float32)


class DocModels:
    def __init__(self) -> None:
        self.type_model = self._load("doc_type.joblib")
        self.forensic_model = self._load("doc_forensics.joblib")
        import json as _json
        mp = VDIR / "doc_models.json"
        self.meta = _json.loads(mp.read_text()) if mp.exists() else {}
        self.threshold = float(self.meta.get("threshold", 0.5))

    @staticmethod
    def _load(name: str):
        p = Path(VDIR / name)
        if p.exists():
            try:
                return joblib.load(p)
            except Exception as exc:
                log.warning("cannot load %s: %s", name, exc)
        return None

    def classify_type(self, img: np.ndarray) -> tuple[str, float]:
        if self.type_model is not None:
            p = self.type_model.predict_proba([hog_features(img)])[0]
            i = int(np.argmax(p))
            return str(self.type_model.classes_[i]), float(p[i])
        # training-free heuristic: landscape + lots of white space -> certificate; portrait text page -> transcript
        g = standardize(img)
        aspect = img.shape[1] / img.shape[0]
        white = float((cv2.cvtColor(g, cv2.COLOR_BGR2GRAY) > 230).mean())
        if aspect > 1.15 and white > 0.45:
            return "degree", 0.6
        if aspect < 0.95:
            return "transcript", 0.55
        return "document", 0.5

    def tamper_probability(self, img: np.ndarray) -> tuple[float | None, dict]:
        f = features(img)
        expl = {n: round(float(v), 4) for n, v in zip(FEATURE_NAMES, f)}
        if self.forensic_model is not None:
            p = float(self.forensic_model.predict_proba([f])[0][1])
            t = self.threshold
            return round(0.5 * p / t if p < t else 0.5 + 0.5 * (p - t) / (1 - t + 1e-9), 4), expl
        # Training-free advisory forgery score (no classifier). The Registry HMAC signature is the authoritative
        # check; this flags *visual* manipulation and is deliberately conservative so it never alone rejects a
        # genuine document. Template-based signals are trusted only when the scan aligned to the issuer template.
        e = expl
        aligned = e.get("tpl_inliers", 0) >= 0.3
        if aligned:
            signals = [
                min(1.0, e.get("tpl_anomalous_frac", 0) / 0.05),              # several regions differ from template
                min(1.0, max(0.0, e.get("tpl_top5", 0) - 15) / 40.0),        # strong localised difference
                min(1.0, max(0.0, 0.6 - e.get("template_corr", 1)) / 0.3),  # wrong layout
                min(1.0, e.get("var_edge_step", 0) / 8.0),                   # pasted-patch boundary
            ]
            signals.sort(reverse=True)
            prob = 1 - (1 - signals[0]) * (1 - 0.6 * signals[1])
        else:
            # alignment failed -> template diff is unreliable; rely only on local copy-move evidence, capped low
            prob = min(0.45, e.get("copy_move_ratio", 0) / 0.12 * 0.45 + min(0.3, e.get("copy_move_count", 0) / 40.0))
        return round(float(prob), 4), expl


_DM: DocModels | None = None


def models() -> DocModels:
    global _DM
    if _DM is None:
        _DM = DocModels()
    return _DM


def reload() -> None:
    global _DM, _TPL
    _DM = DocModels()
    _TPL = None
