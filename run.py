"""One-command start:  python run.py   ->  http://localhost:8000

This is a self-contained Blackboard-on-A2A agent society. There is no training step and no pipeline:
the knowledge base is built from the department source files the first time the server starts.

Options:  --port 8000   --host 127.0.0.1   --reload
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    ap.add_argument("--reload", action="store_true")
    a = ap.parse_args()
    os.chdir(ROOT)
    os.environ["PORT"] = str(a.port)
    print(f">> Starting UOWD SmartAssist (Blackboard-on-A2A) on http://localhost:{a.port}")
    import uvicorn
    uvicorn.run("app.main:app", host=a.host, port=a.port, reload=a.reload, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
