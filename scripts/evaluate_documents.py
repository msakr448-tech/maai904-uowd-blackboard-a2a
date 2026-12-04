"""End-to-end evaluation of the document-verification pipeline on a held-out synthetic test set.

Every document goes through the same path as an upload on the dashboard (validation, preprocessing, the Blackboard
agents, assessment). The test set is generated with seeds that never appear in training (train_doc_models.py uses
1000+), and each image gets scanner/phone variation (scale, blur, brightness, JPEG quality).

Classes and the outcome a careful reviewer would expect:
  genuine_registered    real record in the Registry, untouched image        -> likely_authentic
  edited_text           name/award re-typed over the original                -> potentially_fraudulent
  copy_move             seal or text block copied and pasted                 -> potentially_fraudulent
  fake_template         invented layout, no Registry record                  -> potentially_fraudulent
  unregistered          correct layout but no record in the Registry         -> inconclusive (or fraudulent)

    python scripts/evaluate_documents.py --n 20
Writes docs/evaluation/document_verification.json and .md.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DB_PATH", str(Path(tempfile.mkdtemp()) / "eval.db"))
os.environ.setdefault("LLM_ENABLED", "false")
os.environ.setdefault("A2A_MODE", "inproc")
os.environ["BLACKBOARD_A2A_BASE"] = ""

import cv2  # noqa: E402
import numpy as np  # noqa: E402

SEED = 50_000
CLASSES = ["genuine_registered", "edited_text", "copy_move", "fake_template", "unregistered"]
EXPECTED = {"genuine_registered": {"likely_authentic"}, "edited_text": {"potentially_fraudulent"},
            "copy_move": {"potentially_fraudulent"}, "fake_template": {"potentially_fraudulent"},
            "unregistered": {"inconclusive", "potentially_fraudulent"}}
LABELS = ["likely_authentic", "inconclusive", "potentially_fraudulent"]


def scan(img, rnd):
    s = rnd.uniform(0.8, 1.1)
    img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    if rnd.random() < 0.4:
        img = cv2.GaussianBlur(img, (3, 3), rnd.uniform(0.3, 0.9))
    img = cv2.convertScaleAbs(img, alpha=rnd.uniform(0.94, 1.05), beta=rnd.uniform(-6, 6))
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, rnd.randint(80, 95)])[1].tobytes()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20, help="documents per class")
    args = ap.parse_args()
    from app import db
    from app.agents.registry import build
    from app.seed import seed
    from app.services import cards, docverify, signing
    from app.services.doc_samples import forged_template, rand_record, tamper_copy_move, tamper_text
    build()
    seed()
    staff = db.one("SELECT * FROM users WHERE username='S10001'")
    rows, t0 = [], time.time()
    for cls in CLASSES:
        for i in range(args.n):
            rnd = random.Random(SEED + i * 31 + CLASSES.index(cls) * 7919)
            rec = rand_record(rnd)
            if cls != "unregistered":
                db.execute("INSERT OR IGNORE INTO issued_documents(doc_id,doc_type,holder_name,student_number,award,"
                           "conferral_date,signature,status,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (rec["doc_id"], "degree", rec["holder_name"], rec["student_number"], rec["award"],
                            rec["conferral_date"], signing.sign(rec["doc_id"], rec["student_number"], rec["holder_name"],
                                                               rec["award"], rec["conferral_date"]), "valid", db.now()))
            base = cards.render_certificate(rec)
            img = {"genuine_registered": base, "unregistered": base,
                   "edited_text": tamper_text(base, rec, seed=SEED + i),
                   "copy_move": tamper_copy_move(base, seed=SEED + i),
                   "fake_template": forged_template(seed=SEED + i)}[cls]
            meta = {"student_name": rec["holder_name"], "university": "University of Wollongong in Dubai",
                    "degree_title": rec["award"], "graduation_date": rec["conferral_date"],
                    "reference_number": rec["doc_id"]}
            t = time.time()
            s = docverify.submit(base64.b64encode(scan(img, rnd)).decode(), f"{cls}_{i}.jpg", meta, staff)
            rows.append({"class": cls, "label": s["label"], "confidence": s["confidence"],
                         "correct": s["label"] in EXPECTED[cls], "seconds": round(time.time() - t, 2),
                         "tamper_probability": s["result"]["forensics"]["tamper_probability"]})
            print(f"{cls:20s} {i:3d} -> {s['label']:24s} {s['confidence']:.2f} {'ok' if rows[-1]['correct'] else 'WRONG'}")
    conf = {c: {l: sum(1 for r in rows if r["class"] == c and r["label"] == l) for l in LABELS} for c in CLASSES}
    per_class = {c: round(np.mean([r["correct"] for r in rows if r["class"] == c]), 3) for c in CLASSES}
    # binary view: does the system let a manipulated document through as "likely authentic"?
    manip = [r for r in rows if r["class"] in ("edited_text", "copy_move", "fake_template")]
    genuine = [r for r in rows if r["class"] == "genuine_registered"]
    tp = sum(r["label"] == "potentially_fraudulent" for r in manip)
    fp = sum(r["label"] == "potentially_fraudulent" for r in rows if r["class"] == "genuine_registered")
    out = {"n_per_class": args.n, "total": len(rows), "accuracy": round(np.mean([r["correct"] for r in rows]), 3),
           "per_class_accuracy": per_class, "confusion": conf,
           "fraud_detection": {"recall": round(tp / max(1, len(manip)), 3),
                               "precision": round(tp / max(1, tp + fp), 3),
                               "manipulated_accepted_as_authentic": sum(r["label"] == "likely_authentic" for r in manip),
                               "genuine_accepted": sum(r["label"] == "likely_authentic" for r in genuine),
                               "genuine_total": len(genuine)},
           "mean_seconds_per_document": round(np.mean([r["seconds"] for r in rows]), 2),
           "total_minutes": round((time.time() - t0) / 60, 1), "rows": rows}
    d = ROOT / "docs" / "evaluation"
    d.mkdir(parents=True, exist_ok=True)
    (d / "document_verification.json").write_text(json.dumps(out, indent=1))
    md = ["# Document verification - evaluation", "",
          f"Held-out synthetic test set, {args.n} documents per class ({len(rows)} in total), each with scanner/phone "
          "variation. Generated by `python scripts/evaluate_documents.py`.", "",
          f"* Overall accuracy (outcome a reviewer would expect): **{out['accuracy']:.1%}**",
          f"* Fraud detection recall: **{out['fraud_detection']['recall']:.1%}**, precision "
          f"**{out['fraud_detection']['precision']:.1%}**",
          f"* Manipulated documents labelled likely authentic: **{out['fraud_detection']['manipulated_accepted_as_authentic']}**",
          f"* Genuine documents labelled likely authentic: **{out['fraud_detection']['genuine_accepted']}/"
          f"{out['fraud_detection']['genuine_total']}**",
          f"* Mean processing time: {out['mean_seconds_per_document']} s per document", "",
          "| True class | Accuracy | likely authentic | inconclusive | potentially fraudulent |", "|---|---|---|---|---|"]
    md += [f"| {c} | {per_class[c]:.0%} | " + " | ".join(str(conf[c][l]) for l in LABELS) + " |" for c in CLASSES]
    md += ["", "Limitations: the documents are synthetic SPECIMEN certificates produced by the same generator family as "
           "the training data (different seeds). Real scans, other issuers and skilled forgeries will be harder; the "
           "numbers show the pipeline works end to end, not production accuracy."]
    (d / "document_verification.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
