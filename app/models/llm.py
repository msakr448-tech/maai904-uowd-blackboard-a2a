"""Local LLM access through Ollama (https://ollama.com) - no data leaves the machine.

Defaults: qwen2.5:7b-instruct for reasoning/answers (strong instruction following, JSON mode, Arabic+English),
qwen2.5:3b-instruct for fast planning, nomic-embed-text for embeddings, qwen2.5vl:7b for vision.
If Ollama is not running, every call returns None and agents fall back to deterministic logic, so the
website keeps working (answers become extractive instead of generated).
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
from typing import Any

from ..config import settings

log = logging.getLogger("llm")

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore


class LocalLLM:
    def __init__(self) -> None:
        self._health: tuple[float, bool, list[str]] = (0.0, False, [])
        self._lock = threading.Lock()
        self.calls = 0
        self.failures = 0
        self.usage = []

    # ------------------------------------------------------------- health
    def status(self, force: bool = False) -> dict:
        with self._lock:
            ts, ok, models = self._health
            if not force and time.time() - ts < 30:
                return {"available": ok, "models": models, "url": settings.ollama_url}
        ok, models = False, []
        if settings.llm_enabled and requests is not None:
            try:
                r = requests.get(f"{settings.ollama_url}/api/tags", timeout=1.5)
                if r.ok:
                    models = [m["name"] for m in r.json().get("models", [])]
                    ok = True
            except Exception:
                ok = False
        with self._lock:
            self._health = (time.time(), ok, models)
        return {"available": ok, "models": models, "url": settings.ollama_url}

    def available(self) -> bool:
        return self.status()["available"]

    def has_model(self, name: str) -> bool:
        st = self.status()
        base = name.split(":")[0]
        return st["available"] and any(m == name or m.split(":")[0] == base for m in st["models"])

    def _pick(self, fast: bool) -> str | None:
        for m in ([settings.llm_fast_model, settings.llm_model] if fast else [settings.llm_model, settings.llm_fast_model]):
            if self.has_model(m):
                return m
        st = self.status()
        return None  # do not accidentally use an embedding or unrelated model

    # ------------------------------------------------------------- chat
    def generate(self, system: str, prompt: str, *, fast: bool = False, json_mode: bool = False,
                 max_tokens: int = 600, images: list[bytes] | None = None, model: str | None = None,
                 stage: str = "legacy", problem_id: str | None = None) -> str | None:
        if not self.available():
            return None
        model = model or self._pick(fast)
        if not model:
            return None
        msg: dict[str, Any] = {"role": "user", "content": prompt}
        if images:
            msg["images"] = [base64.b64encode(b).decode() for b in images]
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, msg],
            "stream": False,
            "options": {"temperature": settings.llm_temperature, "num_predict": max_tokens, "seed": 42},
        }
        if json_mode:
            body["format"] = "json"
        with self._lock:
            self.calls += 1
        started = time.perf_counter()
        try:
            r = requests.post(f"{settings.ollama_url}/api/chat", json=body, timeout=settings.llm_timeout)
            r.raise_for_status()
            result = r.json()
            content = result["message"]["content"].strip()
            self._record(model, stage, problem_id, started, True, result.get("prompt_eval_count"), result.get("eval_count"))
            return content
        except Exception as exc:
            with self._lock:
                self.failures += 1
            self._record(model, stage, problem_id, started, False, None, None)
            log.warning("LLM call failed (%s): %s", model, exc)
            return None

    def _record(self, model, stage, problem_id, started, ok, input_tokens, output_tokens):
        with self._lock:
            self.usage.append({"model": model, "stage": stage, "problem_id": problem_id, "ok": ok,
                               "input_tokens": input_tokens, "output_tokens": output_tokens,
                               "latency_ms": round((time.perf_counter()-started)*1000), "ts": time.time()})
            self.usage = self.usage[-250:]

    def usage_snapshot(self):
        with self._lock:
            rows = list(self.usage)
            return {"calls": self.calls, "failures": self.failures, "recent": rows,
                    "input_tokens_recent": sum(r["input_tokens"] or 0 for r in rows),
                    "output_tokens_recent": sum(r["output_tokens"] or 0 for r in rows),
                    "counted_calls_recent": sum(r["input_tokens"] is not None and r["output_tokens"] is not None for r in rows)}

    def generate_json(self, system: str, prompt: str, **kw: Any) -> dict | None:
        out = self.generate(system, prompt, json_mode=True, **kw)
        if not out:
            return None
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            start, end = out.find("{"), out.rfind("}")
            if start >= 0 and end > start:
                try:
                    return json.loads(out[start:end + 1])
                except json.JSONDecodeError:
                    return None
            return None

    def vision(self, system: str, prompt: str, image: bytes, json_mode: bool = True) -> str | None:
        if not self.has_model(settings.vlm_model):
            return None
        return self.generate(system, prompt, images=[image], json_mode=json_mode, model=settings.vlm_model)

    # ------------------------------------------------------------- embeddings
    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if not self.has_model(settings.embed_model):
            return None
        try:
            r = requests.post(f"{settings.ollama_url}/api/embed", json={"model": settings.embed_model, "input": texts},
                              timeout=settings.llm_timeout)
            r.raise_for_status()
            return r.json()["embeddings"]
        except Exception as exc:
            log.warning("embedding failed: %s", exc)
            return None
