"""Face detection, embedding, matching and active liveness.

Primary engine (run `python scripts/download_models.py` once):
  * YuNet face detector   (OpenCV Zoo, face_detection_yunet_2023mar.onnx)
  * SFace face recogniser (OpenCV Zoo, face_recognition_sface_2021dec.onnx) - cosine threshold 0.363
Fallback engine (works out of the box, demo-grade accuracy):
  * Haar cascade detector + LBP-histogram descriptor (Hellinger similarity)
The engine in use is always reported to the UI so nobody mistakes the fallback for production accuracy.
"""
from __future__ import annotations

import base64
import logging
from dataclasses import dataclass

import cv2
import numpy as np

from ...config import settings

log = logging.getLogger("faces")

FACE_DIR = settings.models_dir / "face"
YUNET = FACE_DIR / "face_detection_yunet_2023mar.onnx"
SFACE = FACE_DIR / "face_recognition_sface_2021dec.onnx"


def decode_image(data: bytes | str) -> np.ndarray | None:
    if isinstance(data, str):
        if "," in data[:100]:
            data = data.split(",", 1)[1]
        data = base64.b64decode(data)
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img


def _iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix, iy = max(0, min(ax + aw, bx + bw) - max(ax, bx)), max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    return inter / (aw * ah + bw * bh - inter + 1e-9)


@dataclass
class Face:
    box: tuple[int, int, int, int]       # x, y, w, h
    score: float
    landmarks: np.ndarray | None          # 5x2 (right eye, left eye, nose, mouth r, mouth l) or None
    raw: np.ndarray | None = None         # YuNet row (needed for alignCrop)


class FaceEngine:
    def __init__(self) -> None:
        self.engine = "fallback-lbp"
        self.detector = None
        self.recognizer = None
        if YUNET.exists() and SFACE.exists() and hasattr(cv2, "FaceDetectorYN"):
            try:
                self.detector = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.7, 0.3, 5000)
                self.recognizer = cv2.FaceRecognizerSF.create(str(SFACE), "")
                self.engine = "yunet+sface"
            except Exception as exc:
                log.warning("YuNet/SFace unavailable (%s) - using fallback", exc)
                self.detector = None
        self.cascade = None
        self.sk_cascade = None
        try:
            c = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
            self.cascade = None if c.empty() else c
        except Exception:
            self.cascade = None
        if self.cascade is None and self.detector is None:
            try:  # scikit-image ships an LBP frontal-face cascade
                import skimage.data
                from skimage.feature import Cascade
                self.sk_cascade = Cascade(skimage.data.lbp_frontal_face_cascade_filename())
                self.engine = "fallback-lbp(skimage)"
            except Exception as exc:
                log.warning("no fallback face detector available: %s", exc)
        self.threshold = settings.face_match_threshold if self.engine == "yunet+sface" else settings.face_fallback_threshold

    # ---------------------------------------------------------------- detection
    def detect(self, img: np.ndarray) -> list[Face]:
        if img is None:
            return []
        h, w = img.shape[:2]
        scale = 1.0
        if max(h, w) > 960:
            scale = 960 / max(h, w)
            img = cv2.resize(img, (int(w * scale), int(h * scale)))
            h, w = img.shape[:2]
        faces: list[Face] = []
        if self.detector is not None:
            self.detector.setInputSize((w, h))
            _, rows = self.detector.detect(img)
            if rows is not None:
                for r in rows:
                    x, y, bw, bh = (r[:4] / scale).astype(int)
                    lm = (r[4:14].reshape(5, 2) / scale)
                    raw = r.copy()
                    raw[:14] = raw[:14] / scale
                    faces.append(Face((int(x), int(y), int(bw), int(bh)), float(r[14]), lm, raw))
        else:
            gray = cv2.equalizeHist(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
            mn = max(40, min(w, h) // 10)
            if self.cascade is not None:
                rects = [tuple(r) for r in self.cascade.detectMultiScale(gray, 1.1, 5, minSize=(mn, mn))]
            elif self.sk_cascade is not None:
                small = 1.0
                if max(h, w) > 480:  # skimage cascade is pure Python - keep it fast
                    small = 480 / max(h, w)
                    gray = cv2.resize(gray, (int(w * small), int(h * small)))
                mn2 = max(24, int(mn * small))
                dets = self.sk_cascade.detect_multi_scale(img=gray, scale_factor=1.15, step_ratio=1, min_size=(mn2, mn2),
                                                          max_size=(min(gray.shape), min(gray.shape)), min_neighbor_number=3)
                rects = [(int(d["c"] / small), int(d["r"] / small), int(d["width"] / small), int(d["height"] / small)) for d in dets]
            else:
                rects = []
            rects.sort(key=lambda r: -r[2] * r[3])
            kept: list = []
            for r in rects:  # non-maximum suppression
                if all(_iou(r, k) < 0.3 for k in kept):
                    kept.append(r)
            for (x, y, bw, bh) in kept:
                faces.append(Face((int(x / scale), int(y / scale), int(bw / scale), int(bh / scale)), 0.9, None))
        faces.sort(key=lambda f: -f.box[2] * f.box[3])
        if faces:  # drop tiny background detections (posters, false positives) relative to the main face
            big = faces[0].box[2] * faces[0].box[3]
            faces = [f for f in faces if f.box[2] * f.box[3] >= 0.35 * big]
        return faces

    # ---------------------------------------------------------------- embedding
    def embed(self, img: np.ndarray, face: Face | None = None) -> np.ndarray | None:
        faces = [face] if face else self.detect(img)
        if not faces:
            return None
        f = faces[0]
        if self.recognizer is not None and f.raw is not None:
            aligned = self.recognizer.alignCrop(img, f.raw)
            feat = self.recognizer.feature(aligned).flatten().astype(np.float32)
            return feat / (np.linalg.norm(feat) + 1e-9)
        x, y, bw, bh = f.box
        pad = int(0.1 * bw)
        crop = img[max(0, y - pad): y + bh + pad, max(0, x - pad): x + bw + pad]
        if crop.size == 0:
            return None
        g = cv2.equalizeHist(cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (128, 128)))
        from skimage.feature import local_binary_pattern
        lbp = local_binary_pattern(g, 8, 1, "uniform")
        hists = []
        for i in range(0, 128, 16):
            for j in range(0, 128, 16):
                h, _ = np.histogram(lbp[i:i + 16, j:j + 16], bins=10, range=(0, 10))
                hists.append(h)
        v = np.sqrt(np.concatenate(hists).astype(np.float32))
        return v / (np.linalg.norm(v) + 1e-9)

    def similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))

    def crop_face(self, img: np.ndarray, margin: float = 0.35) -> np.ndarray | None:
        faces = self.detect(img)
        if not faces:
            return None
        x, y, w, h = faces[0].box
        m = int(margin * w)
        return img[max(0, y - m): y + h + m, max(0, x - m): x + w + m]

    # ---------------------------------------------------------------- liveness
    def yaw_proxy(self, img: np.ndarray, f: Face) -> float:
        if f.landmarks is not None:
            re_, le, nose = f.landmarks[0], f.landmarks[1], f.landmarks[2]
            eye_mid = (re_ + le) / 2
            eye_dist = np.linalg.norm(le - re_) + 1e-6
            return float((nose[0] - eye_mid[0]) / eye_dist)
        # fallback: horizontal position of the face box centre relative to the frame centre, plus
        # left/right brightness asymmetry of the face crop (cheek turned away is darker/narrower)
        x, y, w, h = f.box
        H, W = img.shape[:2]
        crop = cv2.cvtColor(img[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY).astype(np.float32)
        asym = (crop[:, : w // 2].mean() - crop[:, w // 2:].mean()) / 255.0 if w > 4 else 0.0
        return float(((x + w / 2) - W / 2) / W + asym)

    def liveness(self, frames: dict[str, list[str]]) -> dict:
        """frames: {"center": [b64...], "left": [...], "right": [...]} captured on prompt by the browser."""
        report: dict = {"engine": self.engine, "checks": {}, "passed": False}
        per: dict[str, list[tuple[np.ndarray, Face]]] = {}
        for k, lst in frames.items():
            per[k] = []
            for b in lst[:4]:
                img = decode_image(b)
                fs = self.detect(img) if img is not None else []
                if len(fs) > 1:
                    report["checks"]["single_face"] = False
                    report["reason"] = "More than one face in frame"
                    return report
                if fs:
                    per[k].append((img, fs[0]))
        missing = [k for k in ("center", "left", "right") if not per.get(k)]
        report["checks"]["face_in_every_pose"] = not missing
        if missing:
            report["reason"] = f"No face detected for: {', '.join(missing)}"
            return report
        precise = self.engine == "yunet+sface"
        yaw = {k: float(np.median([self.yaw_proxy(i, f) for i, f in v])) for k, v in per.items()}
        report["yaw"] = {k: round(v, 3) for k, v in yaw.items()}
        dl, dr = yaw["left"] - yaw["center"], yaw["right"] - yaw["center"]
        min_turn = 0.12 if precise else 0.02
        turned_left = abs(dl) >= min_turn
        turned_right = abs(dr) >= min_turn
        report["checks"]["head_movement"] = turned_left or turned_right     # challenge-response: the person moved
        if precise:
            report["checks"]["turned_both_ways"] = turned_left and turned_right and (dl * dr) < 0
        # anti static-photo / replay: frames must actually change
        c_img = cv2.resize(cv2.cvtColor(per["center"][0][0], cv2.COLOR_BGR2GRAY), (160, 120)).astype(np.float32)
        diffs = [float(np.abs(c_img - cv2.resize(cv2.cvtColor(per[k][0][0], cv2.COLOR_BGR2GRAY), (160, 120)).astype(np.float32)).mean())
                 for k in ("left", "right")]
        report["motion"] = round(float(np.mean(diffs)), 2)
        report["checks"]["live_motion"] = report["motion"] > 1.5             # a printed photo would not move
        # same person across all poses
        emb_c = self.embed(per["center"][0][0], per["center"][0][1])
        sims = [self.similarity(emb_c, e) for k in ("left", "right")
                if emb_c is not None and (e := self.embed(per[k][0][0], per[k][0][1])) is not None]
        report["pose_consistency"] = round(min(sims), 3) if sims else None
        report["checks"]["same_person"] = bool(sims) and min(sims) >= self.threshold * (0.9 if precise else 0.55)
        report["passed"] = all(report["checks"].values())
        if not report["passed"]:
            failed = [k for k, v in report["checks"].items() if not v]
            report["reason"] = {"head_movement": "I didn't see your head turn - please turn a little further left and right",
                                "turned_both_ways": "Please turn your head clearly to the left, then the right",
                                "live_motion": "The image didn't change between poses - please move during the check",
                                "same_person": "The face changed too much between frames - try again in even lighting"}.get(
                                failed[0], "Liveness check incomplete - please try again")
        report["best_frame"] = per["center"][0]
        return report


_ENGINE: FaceEngine | None = None


def engine() -> FaceEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = FaceEngine()
    return _ENGINE
