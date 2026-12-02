"""ModelHub: the single place through which every agent reaches every model.

  HUB.llm        local LLM (Ollama) - reasoning, drafting, JSON tool decisions, vision-language
  HUB.kb         hybrid retrieval over the approved knowledge base + website links dataset
  HUB.router     trained department classifier + special-intent detector
  HUB.faces      face detection / embedding / liveness  (lazy)
  HUB.docs       document-type + tamper classifiers      (lazy)
  HUB.ocr        Tesseract OCR + QR decoding
"""
from __future__ import annotations

import logging
import threading

import numpy as np

log = logging.getLogger("hub")


class ModelHub:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._llm = None
        self._kb = None
        self._router = None

    @property
    def llm(self):
        if self._llm is None:
            from .llm import LocalLLM
            self._llm = LocalLLM()
        return self._llm

    @property
    def kb(self):
        with self._lock:
            if self._kb is None:
                from .retrieval import KnowledgeBase
                self._kb = KnowledgeBase()
            return self._kb

    @property
    def router(self):
        with self._lock:
            if self._router is None:
                from .router_model import DepartmentRouter
                self._router = DepartmentRouter()
            return self._router

    @property
    def faces(self):
        from .vision.faces import engine
        return engine()

    @property
    def docs(self):
        from .vision.forensics import models
        return models()

    @property
    def ocr(self):
        from .vision import ocr
        return ocr

    def query_vector(self, text: str) -> np.ndarray | None:
        if self.kb.index is None or self.kb.index.dense is None:
            return None
        v = self.llm.embed([text])
        return np.array(v[0], dtype=np.float32) if v else None

    def reload(self) -> None:
        with self._lock:
            self._kb = None
            self._router = None
        from ..config import settings
        if settings.legacy_features:
            from .vision import forensics
            forensics.reload()

    def status(self) -> dict:
        from .vision.ocr import HAS_TESS
        st = {"llm": self.llm.status(), "kb_articles": len(self.kb.articles), "kb_version": self.kb.version,
              "router": self.router.meta.get("version", "retrieval-router"), "ocr": "tesseract" if HAS_TESS else "unavailable"}
        try:
            st["face_engine"] = self.faces.engine
        except Exception as exc:
            st["face_engine"] = f"error: {exc}"
        st["doc_engine"] = "registry-signature + heuristic forensics"
        return st


HUB = ModelHub()
