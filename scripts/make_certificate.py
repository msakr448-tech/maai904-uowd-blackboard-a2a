"""Write a SPECIMEN certificate image for a Registry record, signed with this installation's key.

    python scripts/make_certificate.py UOWD-2026-MS11AI certificate.jpg
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.seed import seed  # noqa: E402
from app.services import flows  # noqa: E402

if __name__ == "__main__":
    doc_id = sys.argv[1] if len(sys.argv) > 1 else "UOWD-2026-MS11AI"
    out = Path(sys.argv[2] if len(sys.argv) > 2 else f"{doc_id}_SPECIMEN.jpg")
    seed()
    img = flows.certificate_png(doc_id)
    if not img:
        sys.exit(f"No Registry record {doc_id}")
    out.write_bytes(img)
    print(f"wrote {out}")
