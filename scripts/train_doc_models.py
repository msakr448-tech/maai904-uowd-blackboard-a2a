"""Trains the document-forensics classifier used by the forensics_agent (models/vision/doc_forensics.joblib).

Without it the agent falls back to a conservative rule that misses some manipulations (for example a seal copied
and pasted elsewhere on the certificate). Training needs no internet: it generates synthetic UOWD-style
certificates - genuine ones and three kinds of forgery (edited text, copy-move, fake template) - with scanner-like
variation (JPEG quality, scale, blur, brightness), extracts the forensic features and fits a classifier.

    python scripts/train_doc_models.py            # ~1-3 minutes
    python scripts/train_doc_models.py --n 120    # samples per class

The demo certificates in runtime/samples are generated with other seeds, so they are never part of training.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

import cv2
import joblib
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.models.vision import forensics  # noqa: E402
from app.services import cards  # noqa: E402
from app.services.doc_samples import forged_template, rand_record, tamper_copy_move, tamper_text  # noqa: E402

SEED_OFFSET = 1000   # keeps training seeds away from the demo samples (seeds 3, 5, 7)


def scan(img: np.ndarray, rnd: random.Random) -> np.ndarray:
    """Scanner / phone-photo variation."""
    s = rnd.uniform(0.75, 1.1)
    img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    if rnd.random() < 0.4:
        img = cv2.GaussianBlur(img, (3, 3), rnd.uniform(0.3, 0.9))
    img = cv2.convertScaleAbs(img, alpha=rnd.uniform(0.92, 1.06), beta=rnd.uniform(-8, 8))
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, rnd.randint(78, 95)])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def make(kind: str, i: int) -> np.ndarray:
    rnd = random.Random(SEED_OFFSET + i * 7 + hash(kind) % 97)
    rec = rand_record(rnd)
    base = cards.render_certificate(rec)
    if kind == "genuine":
        img = base
    elif kind == "edited":
        img = tamper_text(base, rec, seed=SEED_OFFSET + i)
    elif kind == "copy_move":
        img = tamper_copy_move(base, seed=SEED_OFFSET + i)
    else:
        img = forged_template(seed=SEED_OFFSET + i)
    return scan(img, rnd)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=90, help="samples per class")
    args = ap.parse_args()
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import classification_report
    from sklearn.model_selection import train_test_split

    t0 = time.time()
    kinds = {"genuine": 0, "edited": 1, "copy_move": 1, "fake_template": 1}
    X, y, tag = [], [], []
    for kind, label in kinds.items():
        n = args.n * (3 if kind == "genuine" else 1)        # balance genuine against the three forgery kinds
        for i in range(n):
            X.append(forensics.features(make(kind, i)))
            y.append(label)
            tag.append(kind)
        print(f"  {kind:14} {n} samples")
    X, y, tag = np.array(X), np.array(y), np.array(tag)
    Xtr, Xte, ytr, yte, _, tte = train_test_split(X, y, tag, test_size=0.25, random_state=0, stratify=tag)
    clf = RandomForestClassifier(n_estimators=300, min_samples_leaf=2, class_weight="balanced", random_state=0, n_jobs=-1)
    clf.fit(Xtr, ytr)
    p = clf.predict_proba(Xte)[:, 1]
    # threshold: the lowest that keeps genuine false alarms at or under 2% on the held-out set
    gen = np.sort(p[yte == 0])
    threshold = float(max(0.5, gen[int(0.98 * (len(gen) - 1))] + 1e-3)) if len(gen) else 0.5
    pred = (p >= threshold).astype(int)
    report = classification_report(yte, pred, target_names=["genuine", "tampered"], output_dict=True)
    per_kind = {k: float((pred[tte == k] == (0 if k == "genuine" else 1)).mean()) for k in kinds}
    print(classification_report(yte, pred, target_names=["genuine", "tampered"]))
    print("held-out accuracy by kind:", {k: f"{v:.0%}" for k, v in per_kind.items()})
    clf.fit(X, y)   # final model on all data
    forensics.VDIR.mkdir(parents=True, exist_ok=True)
    joblib.dump(clf, forensics.VDIR / "doc_forensics.joblib")
    meta = {"threshold": round(threshold, 4), "trained_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "samples": int(len(y)), "features": forensics.FEATURE_NAMES, "model": "RandomForestClassifier(300)",
            "held_out": {"accuracy": round(report["accuracy"], 4), "by_kind": per_kind,
                         "genuine_recall": round(report["genuine"]["recall"], 4),
                         "tampered_recall": round(report["tampered"]["recall"], 4)},
            "data": "synthetic certificates (genuine, edited text, copy-move, fake template) with scan variation"}
    (forensics.VDIR / "doc_models.json").write_text(json.dumps(meta, indent=2))
    print(f"saved {forensics.VDIR / 'doc_forensics.joblib'} (threshold {threshold:.3f}) in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
