"""Full distributed deployment: Pub/Sub broker, Blackboard server, agents host (+ Node.js agent when `node` exists)
run as separate processes with separate databases and talk only over HTTP A2A / the broker's HTTP+SSE API."""
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(url: str, proc: subprocess.Popen, name: str, seconds: float = 60) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            pytest.fail(f"{name} exited during start-up")
        try:
            if requests.get(url, timeout=0.5).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(0.2)
    pytest.fail(f"{name} did not start")


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("split")
    ports = {k: free_port() for k in ("broker", "bb", "node", "app")}
    from app.config import settings
    # same SECRET_KEY as this test process: the services share runtime/samples, whose QR codes are signed with it
    env = {**os.environ, "SECRET_KEY": settings.secret_key, "A2A_SHARED_KEY": "split-test-a2a", "LLM_ENABLED": "false",
           "LEGACY_FEATURES": "false", "PYTHONUNBUFFERED": "1"}
    for k in ("PUBSUB_URL", "BLACKBOARD_A2A_BASE", "A2A_REMOTE_AGENTS"):
        env.pop(k, None)
    procs = []

    def start(name, cmd, extra, health):
        p = subprocess.Popen(cmd, cwd=str(ROOT), env={**env, **extra}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
        wait(health, p, name)

    broker = f"http://127.0.0.1:{ports['broker']}"
    bbase = f"http://127.0.0.1:{ports['bb']}"
    try:
        start("broker", [sys.executable, "-m", "uvicorn", "app.pubsub.service:app", "--port", str(ports["broker"]), "--log-level", "warning"],
              {"DB_PATH": str(tmp / "pubsub.db")}, broker + "/health")
        start("blackboard", [sys.executable, "-m", "uvicorn", "app.blackboard.standalone:app", "--port", str(ports["bb"]), "--log-level", "warning"],
              {"DB_PATH": str(tmp / "blackboard.db"), "PUBSUB_URL": broker, "PUBSUB_IDENTITY": "blackboard"}, bbase + "/health")
        remote = ""
        node = shutil.which("node")
        if node:
            start("node agent", [node, str(ROOT / "agents_node" / "student_record_agent.mjs")],
                  {"BLACKBOARD_URL": bbase, "NODE_AGENT_PORT": str(ports["node"])}, f"http://127.0.0.1:{ports['node']}/health")
            remote = f"StudentRecordAgent=http://127.0.0.1:{ports['node']}"
        start("agents host", [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(ports["app"]), "--log-level", "warning"],
              {"DB_PATH": str(tmp / "app.db"), "BLACKBOARD_A2A_BASE": bbase, "PUBSUB_URL": broker, "A2A_REMOTE_AGENTS": remote,
               "CONSOLE_PUBLIC": "true", "PORT": str(ports["app"])}, f"http://127.0.0.1:{ports['app']}/api/health")
        yield {"app": f"http://127.0.0.1:{ports['app']}", "bb": bbase, "broker": broker, "tmp": tmp, "node": bool(node)}
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()


def solve(base: str, body: dict) -> dict:
    pid = requests.post(base + "/api/console/problems", json=body, timeout=30).json()["problem_id"]
    for _ in range(150):
        d = requests.get(f"{base}/api/console/problems/{pid}", timeout=30).json()
        if not d["running"] and d["snapshot"]["problem"]["status"] not in ("open", "solving"):
            return d
        time.sleep(0.3)
    pytest.fail("problem did not finish")


def test_reference_case_across_processes(cluster):
    d = solve(cluster["app"], {"kind": "academic", "student_id": "STUDENT-1001"})
    snap = d["snapshot"]
    assert snap["problem"]["status"] == "solved" and snap["problem"]["completion"]["epochs"] == 2
    assert {"EngagementMonitorAgent", "AcademicStandingAgent", "InterventionAgent"} <= set(snap["status"]["contributors"])
    # Pub/Sub crossed the process boundary: the broker's event woke the Standing agent in the agents host.
    # (Across processes the controller may schedule Standing first; the activation claim then lets exactly one run,
    # so we check that the event-driven activation happened, not which route won the claim.)
    assert any(e["topic"] == "academic.engagement.alert" for e in d["events"])
    assert any(t["sender"] == "AcademicStandingAgent" and t["agent"] == "AcademicStandingAgent" for t in d["tasks"])
    diag_runs = [e for e in snap["entries"] if e["topic"] == "standing_assessment"]
    assert diag_runs and {e["context"].get("via") for e in diag_runs} <= {"pubsub", "controller"}
    if cluster["node"]:  # a Node.js agent, discovered from its Agent Card, contributed through the same Blackboard
        assert "StudentRecordAgent" in snap["status"]["contributors"]
    # ownership boundaries: the agents host never stored Blackboard data, the Blackboard never stored events
    counts = {}
    for name in ("app", "blackboard", "pubsub"):
        with sqlite3.connect(cluster["tmp"] / f"{name}.db") as c:
            counts[name] = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("bb_entries", "ps_events")}
    assert counts["app"] == {"bb_entries": 0, "ps_events": 0}
    assert counts["blackboard"]["bb_entries"] > 10 and counts["blackboard"]["ps_events"] == 0
    assert counts["pubsub"]["ps_events"] > 10 and counts["pubsub"]["bb_entries"] == 0


def test_chat_and_security_across_processes(cluster):
    r = requests.post(cluster["app"] + "/api/chat", json={"message": "How can students get IT support?"}, timeout=60).json()
    assert r["status"] in ("solved", "needs_human", "needs_input") and r["problem_id"]
    # the independent Blackboard server refuses callers without a valid per-agent credential
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "message/send",
           "params": {"message": {"kind": "message", "messageId": "m", "role": "user",
                                  "parts": [{"kind": "data", "data": {"action": "list_problems"}}]}}}
    assert requests.post(cluster["bb"] + "/a2a/blackboard", json=rpc, timeout=10).status_code == 401
    assert requests.post(cluster["broker"] + "/pubsub/publish", json={"topic": "x"}, timeout=10).status_code == 401
