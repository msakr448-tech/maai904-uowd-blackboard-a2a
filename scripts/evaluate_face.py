"""Face-verification evaluation on the public LFW benchmark (Labeled Faces in the Wild, 6,000 test pairs: 3,000
same-person and 3,000 different-person).

Uses exactly the engine the sign-in uses (app/models/vision/faces.py): detection, alignment, embedding and cosine
similarity. Reports ROC AUC, accuracy at the configured threshold, the best threshold, and the true-accept rate at
1% and 0.1% false-accept rate (the numbers that matter for a login: how often an impostor gets in).

    python scripts/download_models.py           # YuNet + SFace (production engine)
    python scripts/evaluate_face.py              # downloads LFW once (~230 MB) through scikit-learn

Writes docs/evaluation/face_verification.json and .md. Needs internet the first time.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402


def main() -> int:
    from sklearn.datasets import fetch_lfw_pairs
    from sklearn.metrics import roc_auc_score, roc_curve
    from app.config import settings
    from app.models.vision.faces import engine
    fe = engine()
    print(f"engine: {fe.engine}")
    data = fetch_lfw_pairs(subset="10_folds", color=True, resize=1.0, slice_=None, funneled=True)
    pairs, y = data.pairs, data.target
    scores, failed, t0 = [], 0, time.time()
    for i, (a, b) in enumerate(pairs):
        ea = fe.embed(cv2.cvtColor((a * (255 if a.max() <= 1 else 1)).astype(np.uint8), cv2.COLOR_RGB2BGR))
        eb = fe.embed(cv2.cvtColor((b * (255 if b.max() <= 1 else 1)).astype(np.uint8), cv2.COLOR_RGB2BGR))
        if ea is None or eb is None:
            failed += 1
            scores.append(-1.0)   # a failure to detect counts as a rejection
        else:
            scores.append(fe.similarity(ea, eb))
        if i % 500 == 0:
            print(f"{i}/{len(pairs)}")
    s, y = np.array(scores), np.array(y)
    fpr, tpr, thr = roc_curve(y, s)
    acc = lambda t: float(((s >= t) == (y == 1)).mean())
    best = max(thr[1:], key=acc)
    tar = lambda far: float(tpr[np.searchsorted(fpr, far, side="right") - 1])
    t_cfg = settings.face_match_threshold if fe.engine == "yunet+sface" else settings.face_fallback_threshold
    out = {"engine": fe.engine, "pairs": int(len(y)), "detection_failures": failed, "roc_auc": round(roc_auc_score(y, s), 4),
           "configured_threshold": t_cfg, "accuracy_at_configured_threshold": round(acc(t_cfg), 4),
           "false_accept_rate_at_configured": round(float(((s >= t_cfg) & (y == 0)).sum() / (y == 0).sum()), 4),
           "false_reject_rate_at_configured": round(float(((s < t_cfg) & (y == 1)).sum() / (y == 1).sum()), 4),
           "best_threshold": round(float(best), 4), "best_accuracy": round(acc(best), 4),
           "tar_at_far_1e-2": round(tar(1e-2), 4), "tar_at_far_1e-3": round(tar(1e-3), 4),
           "minutes": round((time.time() - t0) / 60, 1)}
    d = ROOT / "docs" / "evaluation"
    d.mkdir(parents=True, exist_ok=True)
    (d / "face_verification.json").write_text(json.dumps(out, indent=1))
    md = ["# Face verification - evaluation on LFW", "", f"Engine: `{out['engine']}`, {out['pairs']} pairs "
          f"({out['detection_failures']} with no face detected, counted as rejections).", "",
          "| Metric | Value |", "|---|---|"] + [f"| {k.replace('_', ' ')} | {v} |" for k, v in out.items()
                                               if k not in ("engine", "pairs")]
    md += ["", "LFW photos are uncontrolled web images; webcam sign-in in a lit room is easier, but LFW has few "
           "Middle-Eastern and South-Asian faces, so results for UOWD's population must be checked separately."]
    (d / "face_verification.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))
    return 0


if __name__ == "__main__":
    sys.exit(main())
