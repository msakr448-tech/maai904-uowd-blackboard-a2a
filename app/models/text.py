"""Single text-cleaning module shared by training (pipeline) and serving (agents) to avoid train/serve skew."""
from __future__ import annotations

import re
import unicodedata

ABBREVIATIONS = {
    r"\bpwd\b": "password", r"\bpass\b": "password", r"\bwifi\b": "wi-fi", r"\bwi fi\b": "wi-fi",
    r"\bsols\b": "sols student online services", r"\buowd\b": "uowd", r"\bmyuowd\b": "my uowd",
    r"\bid\b": "id", r"\bpls\b": "please", r"\bplz\b": "please", r"\bu\b": "you", r"\bur\b": "your",
    r"\bhw\b": "how", r"\bwht\b": "what", r"\bfees\b": "fee fees", r"\bmsc\b": "master", r"\bmasters\b": "master",
    r"\bbsc\b": "bachelor", r"\bbachelors\b": "bachelor", r"\bmba\b": "mba master business administration",
    r"\bphd\b": "phd doctor research degree", r"\bta\b": "teaching assistant", r"\bexam\b": "exam exams",
    r"\bresit\b": "deferred exam", r"\bemail\b": "email e-mail", r"\bbus\b": "bus transport",
}

PII_PATTERNS = {
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "phone": re.compile(r"(?:\+?971|0)\s?\d{1,2}[\s-]?\d{3}[\s-]?\d{4}"),
    "emirates_id": re.compile(r"\b784[- ]?\d{4}[- ]?\d{7}[- ]?\d\b"),
    "card": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
    "student_number": re.compile(r"\b\d{7}\b"),
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"\bIT\b|\bITTS\b|\bITS\b", " itsupport ", text)  # "IT" would otherwise become the stopword "it"
    text = text.lower()
    text = re.sub(r"https?://\S+", " url ", text)
    text = re.sub(r"[^\w\s@.\-|']", " ", text)
    for pat, rep in ABBREVIATIONS.items():
        text = re.sub(pat, rep, text)
    return re.sub(r"\s+", " ", text).strip()


STOP = set("""a an the is are was were be been to of in on for and or with at by from as it this that these those i me my
we our you your he she they them can could would should do does did how what when where which who whom why will shall
may might must have has had please hi hello hey thanks thank there here any some about into if so not no yes am""".split())


def tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9؀-ۿ]+", normalize(text)) if t not in STOP and len(t) > 1]


def redact(text: str) -> tuple[str, list[str]]:
    """Replace personal data with placeholders. Returns (redacted_text, kinds_found)."""
    found = []
    out = text
    for kind, pat in PII_PATTERNS.items():
        if pat.search(out):
            found.append(kind)
            out = pat.sub(f"[{kind.upper()}]", out)
    return out, found
