"""Start the fully distributed deployment in one command (Windows, macOS, Linux).

    python scripts/run_split.py            # broker :8002, blackboard :8001, Node agent :8010 (if node is installed), app :8000
    python scripts/run_split.py --no-node  # skip the Node.js agent

Each service gets its OWN SQLite file, which makes the ownership boundaries visible:
    runtime/pubsub.db      Pub/Sub broker event log           (app.pubsub.service)
    runtime/blackboard.db  shared knowledge, versions, audit  (app.blackboard.standalone)
    runtime/app.db         users, cases, A2A task tracking    (app.main - agents host, controller, web UI)
The agents host never opens blackboard.db: every read and write goes over HTTP A2A to the Blackboard server.
Press Ctrl+C to stop everything.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def wait(url: str, name: str, proc: subprocess.Popen, seconds: float = 60) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            raise SystemExit(f"{name} exited during start-up (code {proc.returncode})")
        try:
            with urllib.request.urlopen(url, timeout=1) as r:
                if r.status == 200:
                    print(f"   {name:<22} ready  {url.rsplit('/', 1)[0]}")
                    return
        except Exception:
            time.sleep(0.3)
    raise SystemExit(f"{name} did not become ready at {url}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-node", action="store_true", help="do not start the Node.js PatientHistoryAgent")
    ap.add_argument("--fresh", action="store_true", help="delete the three runtime databases first")
    a = ap.parse_args()
    rt = ROOT / "runtime"
    rt.mkdir(exist_ok=True)
    if a.fresh:
        for f in ("pubsub.db", "blackboard.db", "app.db"):
            for suffix in ("", "-wal", "-shm"):
                (rt / (f + suffix)).unlink(missing_ok=True)
    py = sys.executable
    base_env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    for k in ("PUBSUB_URL", "BLACKBOARD_A2A_BASE", "A2A_REMOTE_AGENTS", "DB_PATH"):
        base_env.pop(k, None)
    procs: list[tuple[str, subprocess.Popen]] = []

    def start(name, cmd, env, health):
        p = subprocess.Popen(cmd, cwd=str(ROOT), env={**base_env, **env})
        procs.append((name, p))
        wait(health, name, p)

    print(">> Starting the Blackboard-on-A2A society in split mode")
    try:
        start("Pub/Sub broker", [py, "-m", "uvicorn", "app.pubsub.service:app", "--port", "8002", "--log-level", "warning"],
              {"DB_PATH": str(rt / "pubsub.db")}, "http://127.0.0.1:8002/health")
        start("Blackboard server", [py, "-m", "uvicorn", "app.blackboard.standalone:app", "--port", "8001", "--log-level", "warning"],
              {"DB_PATH": str(rt / "blackboard.db"), "PUBSUB_URL": "http://127.0.0.1:8002", "PUBSUB_IDENTITY": "blackboard"},
              "http://127.0.0.1:8001/health")
        remote = ""
        node = shutil.which("node")
        if not a.no_node and node:
            start("Node.js agent", [node, str(ROOT / "agents_node" / "patient_history_agent.mjs")],
                  {"BLACKBOARD_URL": "http://127.0.0.1:8001", "NODE_AGENT_PORT": "8010"}, "http://127.0.0.1:8010/health")
            remote = "PatientHistoryAgent=http://127.0.0.1:8010"
        elif not a.no_node:
            print("   (node not found - skipping the Node.js agent)")
        start("Agents host + web UI", [py, "run.py", "--port", "8000"],
              {"DB_PATH": str(rt / "app.db"), "BLACKBOARD_A2A_BASE": "http://127.0.0.1:8001",
               "PUBSUB_URL": "http://127.0.0.1:8002", "A2A_REMOTE_AGENTS": remote}, "http://127.0.0.1:8000/api/health")
        print("\n   Open http://127.0.0.1:8000/console.html  (admin A00001 / Admin@12345)   Ctrl+C stops all services\n")
        while all(p.poll() is None for _, p in procs):
            time.sleep(1)
        print("a service stopped: " + ", ".join(n for n, p in procs if p.poll() is not None))
    except KeyboardInterrupt:
        pass
    finally:
        for name, p in reversed(procs):
            if p.poll() is None:
                p.terminate()
        for _, p in procs:
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
