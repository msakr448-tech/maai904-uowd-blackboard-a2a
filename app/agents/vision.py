"""Vision knowledge sources. They work on "identity" and "document" problems and are also callable directly
over A2A (task delegation) by the workflow agents.

  ocr_agent               OCR + QR of ID cards and documents (Tesseract + OpenCV QR)
  liveness_agent          active liveness (head-turn challenge, motion, single face, identity consistency)
  face_match_agent        live face vs ID-card photo vs registry photo (YuNet + SFace / fallback)
  forensics_agent         document type + tamper probability (trained classifiers) with explanations
  registry_records_agent  checks documents and IDs against the issuing registry (HMAC-signed records)
  vlm_agent               optional vision-language second opinion (Ollama qwen2.5vl / llava)
"""
from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

from .. import db
from ..config import settings
from ..services import signing
from .base import KnowledgeSource, skill

log = logging.getLogger("agents.vision")


def load(path: str) -> np.ndarray | None:
    return cv2.imread(path) if path and Path(path).exists() else None


def save_img(img: np.ndarray, pid: str, name: str) -> str:
    d = settings.uploads_dir / pid
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    cv2.imwrite(str(p), img)
    return str(p)


def emb_pack(engine: str, v: np.ndarray) -> dict:
    return {"engine": engine, "v": [round(float(x), 6) for x in v]}


def emb_unpack(d: dict | str | None, engine: str) -> np.ndarray | None:
    if isinstance(d, str):
        d = db.loads(d, None)
    if not d or d.get("engine") != engine:
        return None
    return np.array(d["v"], dtype=np.float32)


# ===================================================================================== OCR
class OCRAgent(KnowledgeSource):
    name = "ocr_agent"
    domains = ("identity", "document")
    description = "Reads student ID cards and academic documents: text (Tesseract), QR codes and the card photo."
    role = "observation"
    priority = 10
    trigger = {"kinds": ["identity", "document"], "any_of": ["id_card_image", "document_image"],
               "absent": ["id_card_ocr", "document_ocr"], "epoch_scoped": False}
    skills = [skill("read_id_card", "Read ID card", "Student number, name, QR and card photo", ["ocr", "id"]),
              skill("read_document", "Read document", "Award, holder, verification code, QR", ["ocr", "document"])]
    uses_models = ["tesseract OCR", "OpenCV QR", "face detector (card photo)"]

    def read_card(self, img: np.ndarray, pid: str) -> dict:
        ocr = self.models.ocr
        parsed = ocr.parse_id_card(ocr.ocr_text(img))
        qr = ocr.read_qr(img)
        payload = signing.parse_payload(qr) if qr else None
        qr_valid = False
        if payload and payload["kind"] == "UOWD-ID":
            u = db.one("SELECT * FROM users WHERE username=?", (payload["id"],))
            qr_valid = bool(u) and signing.valid(payload["sig"], payload["id"], u["full_name"])
            parsed["student_number"] = parsed.get("student_number") or payload["id"]
        crop = self.models.faces.crop_face(img, 0.25)
        face_path = save_img(crop, pid, "card_face.jpg") if crop is not None and crop.size else None
        return {**parsed, "qr": qr, "qr_payload": payload, "qr_valid": qr_valid, "card_face_path": face_path,
                "card_face_found": face_path is not None, "ocr_engine": "tesseract" if ocr.HAS_TESS else "none"}

    def activate(self, pid: str, epoch: int) -> dict:
        card = self.data(pid, "id_card_image")
        if card:
            img = load(card["path"])
            res = self.read_card(img, pid) if img is not None else {"error": "unreadable image"}
            self.write(pid, "observation", "id_card_ocr", res, 0.9 if res.get("student_number") else 0.3)
            return {"note": f"student_number={res.get('student_number')} qr_valid={res.get('qr_valid')} face={res.get('card_face_found')}"}
        doc = self.data(pid, "document_image")
        img = load(doc["path"])
        ocr = self.models.ocr
        parsed = ocr.parse_document(ocr.ocr_text(img)) if img is not None else {}
        qr = ocr.read_qr(img) if img is not None else None
        parsed.update(qr=qr, qr_payload=signing.parse_payload(qr) if qr else None)
        self.write(pid, "observation", "document_ocr", parsed, 0.8)
        return {"note": f"doc_id={parsed.get('doc_id')} qr={'yes' if qr else 'no'}"}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "read_id_card":
            return self.read_card(load(data["path"]), data.get("problem_id", "adhoc"))
        return super().serve(action, data, context_id)


# ===================================================================================== liveness
class LivenessAgent(KnowledgeSource):
    name = "liveness_agent"
    domains = ("identity",)
    description = "Active liveness detection on live-camera frames: head-turn challenge, motion and single-face checks."
    role = "assessment"
    priority = 10
    trigger = {"kinds": ["identity"], "requires": ["live_frames"], "absent": ["liveness"], "epoch_scoped": False}
    skills = [skill("liveness", "Check liveness", "Challenge-response liveness on webcam frames", ["vision", "anti-spoofing"])]
    uses_models = ["YuNet face detector + landmarks (or Haar fallback)"]

    def activate(self, pid: str, epoch: int) -> dict:
        frames = self.data(pid, "live_frames")["frames"]
        rep = self.models.faces.liveness(frames)
        best = rep.pop("best_frame", None)
        if best is not None:
            rep["live_face_path"] = save_img(best[0], pid, "live_center.jpg")
        self.write(pid, "assessment", "liveness", rep, 1.0 if rep["passed"] else 0.2)
        return {"note": f"passed={rep['passed']} engine={rep['engine']}"}


# ===================================================================================== face match
class FaceMatchAgent(KnowledgeSource):
    name = "face_match_agent"
    domains = ("identity",)
    description = "Compares the live face with the ID-card photo and the registry photo on file."
    role = "assessment"
    priority = 20
    trigger = {"kinds": ["identity"], "requires": ["liveness"], "absent": ["face_match"], "epoch_scoped": False}
    skills = [skill("match", "Face match", "1:1 verification live vs card vs registry", ["vision", "biometrics"])]
    uses_models = ["SFace embeddings (cosine) or LBP fallback"]

    def activate(self, pid: str, epoch: int) -> dict:
        fe = self.models.faces
        live = self.data(pid, "liveness")
        card = self.data(pid, "id_card_ocr") or {}
        req = self.data(pid, "id_card_image") or self.data(pid, "live_frames")
        claimed = req.get("claimed_user")
        out = {"engine": fe.engine, "threshold": round(fe.threshold, 3), "scores": {}}
        if not live.get("live_face_path"):
            out.update(error="no live face")
            self.write(pid, "assessment", "face_match", out, 0.0)
            return {"note": "no live face"}
        live_v = fe.embed(load(live["live_face_path"]))
        card_v = fe.embed(load(card["card_face_path"])) if card.get("card_face_path") else None
        reg_v = None
        if claimed:
            u = db.one("SELECT face_embedding FROM users WHERE id=?", (claimed["id"],))
            reg_v = emb_unpack(u and u["face_embedding"], fe.engine)
        if live_v is not None and card_v is not None:
            out["scores"]["live_vs_card"] = round(fe.similarity(live_v, card_v), 3)
        if live_v is not None and reg_v is not None:
            out["scores"]["live_vs_registry"] = round(fe.similarity(live_v, reg_v), 3)
        if card_v is not None and reg_v is not None:
            out["scores"]["card_vs_registry"] = round(fe.similarity(card_v, reg_v), 3)
        out["live_embedding"] = emb_pack(fe.engine, live_v) if live_v is not None else None
        sc = out["scores"]
        out["match"] = bool(sc) and all(v >= (fe.threshold * (0.9 if "card" in k else 1.0)) for k, v in sc.items())
        self.write(pid, "assessment", "face_match", out, float(np.mean(list(sc.values()))) if sc else 0.0)
        return {"note": f"scores={sc}"}


# ===================================================================================== forensics
class ForensicsAgent(KnowledgeSource):
    name = "forensics_agent"
    domains = ("document",)
    description = "Classifies the document type and estimates tampering probability from image-forensics features."
    role = "assessment"
    priority = 10
    trigger = {"kinds": ["document"], "requires": ["document_image"], "absent": ["forensics"], "epoch_scoped": False}
    skills = [skill("forensics", "Document forensics", "ELA, noise, copy-move, template features + trained classifier",
                    ["vision", "forgery"])]
    uses_models = ["doc_forensics classifier (random forest, scripts/train_doc_models.py; rule-based fallback)", "document-type heuristic"]

    def activate(self, pid: str, epoch: int) -> dict:
        img = load(self.data(pid, "document_image")["path"])
        dm = self.models.docs
        dtype, dconf = dm.classify_type(img)
        p, expl = dm.tamper_probability(img)
        # explanations: features that deviate most from genuine documents (z-score vs training statistics)
        TEXT = {"tpl_block_max": "content added or moved compared with the issuer template",
                "tpl_top5": "content added or moved compared with the issuer template",
                "tpl_anomalous_frac": "several regions differ from the issuer template",
                "tpl_block_ratio": "a localised region differs from the issuer template",
                "copy_move_ratio": "repeated image regions (possible copy-move of seal/text)",
                "copy_move_count": "repeated image regions (possible copy-move of seal/text)",
                "ela_block_maxratio": "an area compresses differently from the rest (possible pasted text)",
                "noise_block_maxratio": "inconsistent print/sensor noise between regions",
                "template_corr": "layout differs from the official template",
                "var_edge_step": "background step around the name/award (possible pasted patch)",
                "var_stroke_ratio": "text lines use inconsistent fonts/stroke widths"}
        stats = (getattr(dm, "meta", {}) or {}).get("genuine_stats", {})
        reasons = []
        if p is not None and p >= 0.5 and stats:
            zs = sorted(((abs((expl[n] - m) / sd), n) for n, (m, sd) in stats.items() if n in TEXT), reverse=True)
            for z, n in zs[:4]:
                if z > 2.5 and TEXT[n] not in reasons:
                    reasons.append(TEXT[n])
        res = {"doc_type": dtype, "doc_type_conf": round(dconf, 3), "tamper_probability": None if p is None else round(p, 3),
               "features": expl, "signals": reasons, "model_available": p is not None}
        self.write(pid, "assessment", "forensics", res, 1 - (p or 0.5))
        return {"note": f"type={dtype} tamper_p={p}"}


# ===================================================================================== registry records
class RegistryRecordsAgent(KnowledgeSource):
    name = "registry_records_agent"
    domains = ("document",)
    description = "Checks a document's verification code / QR against the Registry's issued-documents records."
    role = "assessment"
    priority = 20
    trigger = {"kinds": ["document"], "requires": ["document_ocr"], "absent": ["registry_match"], "epoch_scoped": False}
    skills = [skill("lookup", "Registry lookup", "HMAC-signed issued-document record check", ["registry", "verification"])]

    def activate(self, pid: str, epoch: int) -> dict:
        ocr = self.data(pid, "document_ocr")
        req = self.data(pid, "document_image")
        code = (req.get("verification_code") or "").strip().upper()
        payload = ocr.get("qr_payload")
        doc_id, sig, via = None, None, None
        if payload and payload["kind"] == "UOWD-VERIFY":
            doc_id, sig, via = payload["id"], payload["sig"], "qr"
        elif code and "|" in code:
            doc_id, sig = code.split("|", 1)
            via = "code"
        elif ocr.get("doc_id"):
            doc_id, via = ocr["doc_id"], "ocr"
        res: dict = {"doc_id": doc_id, "via": via, "found": False, "signature_valid": False}
        if doc_id:
            rec = db.one("SELECT * FROM issued_documents WHERE doc_id=?", (doc_id,))
            if rec:
                res.update(found=True, record={k: rec[k] for k in ("doc_id", "doc_type", "holder_name", "award",
                                                                     "conferral_date", "status")})
                expect = signing.sign(rec["doc_id"], rec["student_number"], rec["holder_name"], rec["award"],
                                      rec["conferral_date"])
                res["signature_valid"] = bool(sig) and sig.upper() == expect
                res["revoked"] = rec["status"] != "valid"
                from difflib import SequenceMatcher
                raw = (ocr.get("raw_text") or "").lower()
                if ocr.get("holder_name"):
                    res["name_similarity"] = round(SequenceMatcher(None, ocr["holder_name"].lower(),
                                                                   rec["holder_name"].lower()).ratio(), 2)
                elif raw:
                    res["name_similarity"] = 1.0 if rec["holder_name"].lower() in raw else 0.0
                if raw and ocr.get("award"):
                    res["award_similarity"] = round(SequenceMatcher(None, ocr["award"].lower(), rec["award"].lower()).ratio(), 2)
        self.write(pid, "assessment", "registry_match", res, 1.0 if res["signature_valid"] else 0.3)
        return {"note": f"found={res['found']} sig={res['signature_valid']}"}


# ===================================================================================== VLM second opinion
class VLMAgent(KnowledgeSource):
    name = "vlm_agent"
    domains = ("document",)
    description = "Optional vision-language model second opinion on a document (runs only when a local VLM is installed)."
    role = "assessment"
    priority = 15
    trigger = {"kinds": ["document"], "requires": ["document_image"], "absent": ["vlm_opinion"], "epoch_scoped": False}
    skills = [skill("inspect", "VLM inspection", "Describes visual anomalies on a document", ["vlm", "vision"])]
    uses_models = ["Ollama qwen2.5vl:7b (or llava)"]

    def activate(self, pid: str, epoch: int) -> dict:
        if not self.models.llm.has_model(settings.vlm_model):
            self.write(pid, "assessment", "vlm_opinion", {"available": False}, 0.0)
            return {"note": "no VLM installed"}
        path = self.data(pid, "document_image")["path"]
        out = self.models.llm.vision(
            "You are a document examiner. Reply JSON {\"document_type\": str, \"anomalies\": [str], \"looks_authentic\": bool}.",
            "Inspect this academic document image for signs of editing: mismatched fonts, misaligned text, "
            "pasted areas, missing seal or signature.", Path(path).read_bytes())
        try:
            import json
            op = json.loads(out) if out else None
        except Exception:
            op = None
        self.write(pid, "assessment", "vlm_opinion", {"available": True, "opinion": op, "raw": (out or "")[:500]}, 0.5)
        return {"note": "vlm done"}
