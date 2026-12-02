"""Hybrid retrieval over the approved knowledge base and the website-links dataset.

Scores combine
  * BM25 (keyword)            - own implementation, no dependency
  * TF-IDF cosine (word+char) - robust to typos and short questions
  * Dense cosine (optional)   - Ollama `nomic-embed-text` vectors built by the pipeline (models/index/dense.npy)
fused with weighted sum on normalised scores, then filtered by department and audience *at query time*
(access control never depends on the model behaving well).
"""
from __future__ import annotations

import csv
import json
import logging
import math
import threading
from collections import Counter
from pathlib import Path

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import FeatureUnion

from ..config import settings
from .. import db
from .text import normalize, tokens

log = logging.getLogger("retrieval")


def _stem(t: str) -> str:
    return t[:5] if len(t) > 5 else t


def content(text: str) -> str:
    return " ".join(tokens(text))


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.4, b: float = 0.75) -> None:
        self.docs = docs
        self.k1, self.b = k1, b
        self.N = len(docs)
        self.avgdl = (sum(len(d) for d in docs) / self.N) if self.N else 0
        df: Counter = Counter()
        for d in docs:
            df.update(set(d))
        self.idf = {t: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for t, n in df.items()}
        self.tf = [Counter(d) for d in docs]

    def scores(self, q: list[str]) -> np.ndarray:
        out = np.zeros(self.N)
        for i, tf in enumerate(self.tf):
            dl = len(self.docs[i])
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1)))
            out[i] = s
        return out


class HybridIndex:
    def __init__(self, items: list[dict], text_fn, dense: np.ndarray | None = None, units_fn=None) -> None:
        self.items = items
        texts = [text_fn(it) for it in items]
        # question-level units (canonical question + each paraphrase): short queries match short questions best
        self.unit_owner: list[int] = []
        units: list[str] = []
        if units_fn:
            for i, it in enumerate(items):
                for u in units_fn(it):
                    units.append(u)
                    self.unit_owner.append(i)
        self.unit_owner_arr = np.array(self.unit_owner, dtype=int)
        self.bm25 = BM25([tokens(t) for t in texts])
        self.vec = FeatureUnion([  # content words only: function words make short questions look alike
            ("w", TfidfVectorizer(preprocessor=content, ngram_range=(1, 2), sublinear_tf=True, min_df=1)),
            ("c", TfidfVectorizer(preprocessor=content, analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)),
        ])
        self.mat = self.vec.fit_transform(texts + units) if texts else None
        self.unit_mat = self.mat[len(texts):] if units else None
        self.mat = self.mat[:len(texts)] if texts else None
        self.dense = dense if dense is not None and len(dense) == len(items) else None

    def search(self, query: str, k: int = 5, filt=None, dense_q: np.ndarray | None = None) -> list[tuple[dict, float]]:
        if not self.items:
            return []
        qv = self.vec.transform([query])
        cos = (self.mat @ qv.T).toarray().ravel() / 2.0  # union of two l2-normalised blocks -> [0,1]
        bm = self.bm25.scores(tokens(query))
        bm = bm / (bm.max() + 1e-9) if bm.max() > 0 else bm
        if self.unit_mat is not None:
            ucos = (self.unit_mat @ qv.T).toarray().ravel() / 2.0
            best_unit = np.zeros(len(self.items))
            np.maximum.at(best_unit, self.unit_owner_arr, ucos)
            score = 0.6 * best_unit + 0.25 * cos + 0.15 * bm * min(1.0, cos.max() * 3)
        else:
            score = 0.65 * cos + 0.35 * bm * min(1.0, cos.max() * 3)
        if self.dense is not None and dense_q is not None:
            dn = self.dense @ dense_q / (np.linalg.norm(self.dense, axis=1) * np.linalg.norm(dense_q) + 1e-9)
            score = 0.6 * score + 0.4 * np.clip(dn, 0, 1)
        order = np.argsort(-score)
        out = []
        for i in order:
            it = self.items[i]
            if filt and not filt(it):
                continue
            out.append((it, float(score[i])))
            if len(out) >= k:
                break
        return out


class KnowledgeBase:
    """Loads data/processed/kb.jsonl (+ staff-approved overrides) and links.csv; rebuilds on reload()."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.articles: list[dict] = []
        self.links: list[dict] = []
        self.pages: list[dict] = []
        self.page_index: HybridIndex | None = None
        self.version = "unbuilt"
        self.index: HybridIndex | None = None
        self.link_index: HybridIndex | None = None
        self.reload()

    def _load_articles(self) -> list[dict]:
        path = settings.processed_dir / "kb.jsonl"
        arts: list[dict] = []
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    arts.append(json.loads(line))
        try:
            for o in db.query("SELECT * FROM kb_overrides"):
                arts.append({"id": o["id"], "department": o["department"], "question": o["question"],
                             "paraphrases": [], "answer": o["answer"], "steps": [],
                             "audience": db.loads(o["audience"], ["student"]), "links": db.loads(o["links"], []),
                             "escalation": {"action": "none"}, "verified": True, "restricted": False,
                             "source": f"Approved by {o['approved_by']} (knowledge-gap loop)",
                             "review_date": "2099-12-31", "owner": o["department"], "tags": []})
        except Exception:
            pass
        return arts

    def _load_links(self) -> list[dict]:
        links = []
        source = settings.curated_dir / "links.csv"
        if source.exists():
            with source.open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if row.get("url", "").startswith("https://"):
                        row["audience"] = [a.strip() for a in row.get("audience", "visitor").split("|")]
                        row["verified"] = row.get("verified", "").lower() == "true"
                        links.append(row)
        return links

    def _load_pages(self) -> list[dict]:
        """Only externally fetched pages, never fabricate page text from catalog links."""
        path = settings.processed_dir / "website_pages.jsonl"
        result = []
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    p = json.loads(line)
                except ValueError:
                    continue
                if (p.get("url", "").startswith("https://www.uowdubai.ac.ae/")
                        and p.get("text") and p.get("verified") is True
                        and p.get("audience") == ["visitor", "student", "staff"]):
                    result.append(p)
        return result

    def reload(self) -> None:
        with self._lock:
            self.articles = self._load_articles()
            self.links = self._load_links()
            self.pages = self._load_pages()
            self.page_index = HybridIndex(self.pages, lambda p: f"{p['title']} {p['text']} {p['department']}")
            dense = None
            dpath = settings.models_dir / "index" / "dense.npy"
            if dpath.exists():
                try:
                    dense = np.load(dpath)
                except Exception:
                    dense = None
            self.index = HybridIndex(
                self.articles,
                lambda a: " ".join([a["question"]] * 2 + a.get("paraphrases", []) + [a["answer"], " ".join(map(str, a.get("tags", [])))]),
                dense, units_fn=lambda a: [a["question"]] + list(a.get("paraphrases", [])))
            self._prepare_coverage()
            self.link_index = HybridIndex(self.links, lambda l: f"{l['title']} {l['keywords']} {l['department']}")
            meta = settings.models_dir / "index" / "meta.json"
            self.version = json.loads(meta.read_text())["kb_version"] if meta.exists() else f"live-{len(self.articles)}"
            log.info("knowledge base loaded: %d articles, %d links", len(self.articles), len(self.links))

    def _prepare_coverage(self) -> None:
        idf = self.index.bm25.idf if self.index else {}
        self._idf = {}
        for t, v in idf.items():
            st = _stem(t)
            self._idf[st] = max(v, self._idf.get(st, 0))
        self._maxidf = max(self._idf.values()) if self._idf else 1.0
        self._art_tokens = {a["id"]: {_stem(t) for t in tokens(" ".join(
            [a["question"]] + list(a.get("paraphrases", [])) + [a["answer"], " ".join(map(str, a.get("tags", [])))]))}
            for a in self.articles}

    def coverage(self, query: str, art: dict) -> float:
        """IDF-weighted share of the query's content words that the article actually talks about."""
        qt = [_stem(t) for t in tokens(query)]
        if not qt:
            return 0.0
        w = [self._idf.get(t, self._maxidf) for t in qt]
        at = self._art_tokens.get(art["id"], set())
        return sum(wi for t, wi in zip(qt, w) if t in at) / (sum(w) + 1e-9)

    def search(self, query: str, *, department: str | None = None, audience: str = "visitor", k: int = 4,
               dense_q: np.ndarray | None = None) -> list[tuple[dict, float]]:
        """Hybrid candidate generation (top 15) then relevance reranking: 0.5 * hybrid + 0.5 * query coverage."""
        def ok(a: dict) -> bool:
            if department and a["department"] != department:
                return False
            return audience in a.get("audience", []) or audience == "admin"
        with self._lock:
            if not self.index:
                return []
            cands = self.index.search(query, 15, ok, dense_q)
            scored = [(a, round(0.5 * s + 0.5 * self.coverage(query, a), 4)) for a, s in cands]
            scored.sort(key=lambda x: -x[1])
            return scored[:k]

    def search_links(self, query: str, *, departments: list[str] | None = None, audience: str = "visitor",
                     k: int = 3) -> list[tuple[dict, float]]:
        def ok(l: dict) -> bool:
            if departments and l["department"] not in departments:
                return False
            return audience in l["audience"] or audience == "admin"
        with self._lock:
            return self.link_index.search(query, k, ok) if self.link_index else []

    def search_pages(self, query: str, *, audience: str = "visitor", k: int = 3) -> list[tuple[dict, float]]:
        with self._lock:
            if not self.page_index:
                return []
            return self.page_index.search(query, k, lambda p: audience in p.get("audience", []))

    def by_id(self, aid: str) -> dict | None:
        return next((a for a in self.articles if a["id"] == aid), None)


def load_yaml(path: Path):
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8"))
