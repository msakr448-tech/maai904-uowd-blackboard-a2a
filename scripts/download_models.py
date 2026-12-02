"""Downloads the production face models from the OpenCV Model Zoo (Apache-2.0):
  * YuNet face detector       face_detection_yunet_2023mar.onnx    (~0.2 MB)
  * SFace face recogniser     face_recognition_sface_2021dec.onnx  (~37 MB)
Without them the platform uses a demo-grade fallback (cascade + LBP).

    python scripts/download_models.py
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "models" / "face"
BASE = "https://github.com/opencv/opencv_zoo/raw/main/models"
FILES = {
    "face_detection_yunet_2023mar.onnx": f"{BASE}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": f"{BASE}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}


def main() -> int:
    DEST.mkdir(parents=True, exist_ok=True)
    for name, url in FILES.items():
        out = DEST / name
        if out.exists() and out.stat().st_size > 100_000:
            print(f"✓ {name} already present")
            continue
        print(f"↓ {name}")
        try:
            urllib.request.urlretrieve(url, out)
        except Exception as exc:
            print(f"  failed: {exc}\n  Download it manually from {url} into {DEST}")
            return 1
        print(f"  saved {out.stat().st_size / 1e6:.1f} MB")
    print("Done. Restart the server - /monitoring.html should show face engine 'yunet+sface'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
