"""Knowledge loader for the Blackboard-on-A2A demonstration.

The original department FAQ files and curated FAQ YAMLs are imported into
``data/processed/kb.jsonl``. The retrieval layer additionally reads an
allowlisted public website links catalog, and, when available, separately
fetched website page excerpts. Links are navigation aids, not evidence that
public page content was successfully retrieved.

Department source files:
  data/raw/ITTS_FAQ.docx        IT & Technical Support FAQ
  data/raw/registry_FAQ.xlsx    Registry appeals FAQ
  data/raw/Transport_FAQ.pdf    Transport FAQ
  data/curated/faq/*.yaml       additional demonstration FAQ articles
"""
from __future__ import annotations

import json
import logging
import re

import yaml

from ..config import settings

log = logging.getLogger("knowledge")
REVIEW_DEFAULT = "2027-06-30"


def _clean(t: str) -> str:
    t = re.sub(r"[ \t]+", " ", t or "")
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _steps(answer: str) -> tuple[str, list[str]]:
    lines = [l.strip() for l in answer.split("\n") if l.strip()]
    steps = [re.sub(r"^(\d+[.)]|[-•*])\s*", "", l) for l in lines if re.match(r"^(\d+[.)]|[-•*])\s+", l)]
    head = [l for l in lines if not re.match(r"^(\d+[.)]|[-•*])\s+", l)]
    return " ".join(head[:4]), steps[:10]


def _from_itts() -> list[dict]:
    try:
        import docx
    except Exception:
        return []
    p = settings.raw_dir / "ITTS_FAQ.docx"
    if not p.exists():
        return []
    d = docx.Document(str(p))
    rows = [[c.text.strip() for c in r.cells] for t in d.tables for r in t.rows]
    out = []
    for r in rows[1:]:
        if len(r) < 3 or not r[1]:
            continue
        q, a = r[1], r[2]
        source_sno = r[0]
        reply = r[6] if len(r) > 6 else ""
        ans, steps = _steps(a)
        req = ["student_number", "university_email", "student_id_photo", "subject", "description"] if "Student Number" in (reply + a) else []
        out.append({"id": f"ITS-{len(out) + 1:03d}", "department": "it_services", "question": q.strip(),
                    "paraphrases": [k.strip() for k in (r[3] if len(r) > 3 else "").split("\n") if k.strip()][:4],
                    "answer": _clean(ans or a), "steps": steps, "audience": ["student", "staff"],
                    "tags": [t for t in (r[4] if len(r) > 4 else "").split("\n") if t.strip()], "links": [],
                    "escalation": {"action": "none", "required_fields": req}, "restricted": False, "verified": True,
                    "source": f"UOWD ITTS FAQ (department file, row {source_sno})", "review_date": REVIEW_DEFAULT,
                    "owner": "IT & Technical Support (ITTS)"})
    return out


def _from_registry() -> list[dict]:
    try:
        import openpyxl
    except Exception:
        return []
    p = settings.raw_dir / "registry_FAQ.xlsx"
    if not p.exists():
        return []
    ws = openpyxl.load_workbook(str(p)).active
    out = []
    for i, row in enumerate(ws.iter_rows(values_only=True), 1):
        if not row or not row[0]:
            continue
        q, a, office, _ = (list(row) + [None] * 4)[:4]
        answer = _clean(str(a))
        if office:
            answer += "\n\n" + _clean(str(office)).replace("\n", " ")
        action = "auto_ticket" if re.search(r"rejected|appeal to the president|submit", str(q), re.I) else "none"
        out.append({"id": f"REG-{i:03d}", "department": "registry", "question": str(q).strip(), "paraphrases": [],
                    "answer": answer, "steps": [], "audience": ["student"], "tags": ["appeal", "grievance"], "links": [],
                    "escalation": {"action": action, "reason": "appeal decisions are made by committees"},
                    "restricted": action != "none", "verified": True, "source": "UOWD Registry FAQ (department file)",
                    "review_date": REVIEW_DEFAULT, "owner": "Registry & Student Services (FRED)"})
    return out


def _from_transport() -> list[dict]:
    try:
        import pdfplumber
    except Exception:
        return []
    p = settings.raw_dir / "Transport_FAQ.pdf"
    if not p.exists():
        return []
    out = []
    with pdfplumber.open(str(p)) as pdf:
        for pg in pdf.pages:
            for t in pg.extract_tables():
                for r in t:
                    if not r or not (r[0] or "").strip().isdigit():
                        continue
                    q, a, kw = r[1] or "", r[2] or "", r[3] or ""
                    out.append({"id": f"TRN-{int(r[0]):03d}", "department": "transport", "question": _clean(q.replace("\n", " ")),
                                "paraphrases": [k for k in re.split(r"\n", kw) if k.strip()][:4],
                                "answer": _clean(a.replace("\n", " ")), "steps": [], "audience": ["student", "staff", "visitor"],
                                "tags": ["transport"], "links": [], "escalation": {"action": "none"}, "restricted": False,
                                "verified": True, "source": "UOWD Transport FAQ (department file)",
                                "review_date": REVIEW_DEFAULT, "owner": "Transport & Parking"})
    return out


def _from_curated() -> list[dict]:
    out = []
    for f in sorted((settings.curated_dir / "faq").glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        for a in doc.get("articles", []):
            a = dict(a)
            a["department"] = doc["department"]
            a["answer"] = _clean(a.get("answer", ""))
            a["links"] = []  # self-contained: no external links are surfaced
            for key in ("steps", "paraphrases", "tags"):
                a.setdefault(key, [])
            a["review_date"] = str(a.get("review_date") or REVIEW_DEFAULT)
            out.append(a)
    return out


def build(force: bool = False) -> int:
    """Build data/processed/kb.jsonl from the source files. Returns the article count."""
    out = settings.processed_dir / "kb.jsonl"
    if out.exists() and not force:
        return sum(1 for line in out.read_text(encoding="utf-8").splitlines() if line.strip())
    rows = _from_itts() + _from_registry() + _from_transport() + _from_curated()
    para_p = settings.curated_dir / "paraphrases_official.yaml"
    if para_p.exists():
        extra = yaml.safe_load(para_p.read_text(encoding="utf-8")) or {}
        for a in rows:
            if a["id"] in extra:
                a["paraphrases"] = list(dict.fromkeys(a.get("paraphrases", []) + extra[a["id"]]))
    settings.processed_dir.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    log.info("knowledge base built: %d articles from department source files", len(rows))
    return len(rows)
