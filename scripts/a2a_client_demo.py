"""External A2A client demo - the exact interaction of "Project idea 2", section 3, over HTTP.

Any framework or language can join the society: it only needs HTTP, JSON-RPC and its per-agent credential.

    python run.py                      (terminal 1)
    python scripts/a2a_client_demo.py  (terminal 2; reads A2A_SHARED_KEY from .env)
    python scripts/a2a_client_demo.py --base http://127.0.0.1:8001   (talk to the standalone Blackboard server)
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import requests  # noqa: E402

from app.a2a import auth  # noqa: E402  (derives the per-agent credential from A2A_SHARED_KEY)


def send(base: str, as_agent: str, data: dict, agent: str = "blackboard") -> dict:
    rpc = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send",
           "params": {"message": {"kind": "message", "messageId": str(uuid.uuid4()), "role": "user",
                                  "contextId": data.get("problem_id"), "parts": [{"kind": "data", "data": data}]}}}
    r = requests.post(f"{base}/a2a/{agent}", json=rpc, headers=auth.headers(as_agent), timeout=60).json()
    if "error" in r:
        raise RuntimeError(r["error"])
    task = r["result"]
    out = task["artifacts"][0]["parts"][0]["data"] if task["artifacts"] else {}
    print(f"  {as_agent:>16} -> {agent}: {data.get('action')} => task {task['status']['state']}")
    if task["status"]["state"] == "failed":
        raise RuntimeError(f"{out['error']['code']}: {out['error']['message']}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    base = ap.parse_args().base.rstrip("/")
    card = requests.get(f"{base}/a2a/blackboard/.well-known/agent-card.json", timeout=10).json()
    print("Blackboard agent card:", card["name"], "- operations:", ", ".join(s["id"] for s in card["skills"]))
    pid = send(base, "console", {"action": "create_problem", "kind": "academic", "title": "External A2A client demo"})["problem_id"]
    print("Problem:", pid)
    send(base, "EngagementMonitorAgent", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "observation",
                                   "source_agent": "EngagementMonitorAgent",
                                   "data": {"attendance_pct": 58, "avg_mark": 44, "missing_assessments": 2}})
    read = send(base, "AcademicStandingAgent", {"action": "read_blackboard", "problem_id": pid, "knowledge_type": "observation"})
    print("  Standing agent reads:", json.dumps(read["entries"][0]["data"]), "contributed by", read["entries"][0]["source_agent"])
    print("  Status:", {k: v for k, v in send(base, "AcademicStandingAgent", {"action": "get_problem_status", "problem_id": pid}).items()
                       if k in ("status", "counts", "contributors")})
    for who, body, label in [
        ("AcademicStandingAgent", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "observation",
                            "source_agent": "EngagementMonitorAgent", "data": {"attendance_pct": 100}}, "impersonation"),
        ("EngagementMonitorAgent", {"action": "write_blackboard", "problem_id": pid, "knowledge_type": "solution",
                             "data": {"answer": "hacked"}}, "write outside the agent's rights"),
        ("faq_agent", {"action": "read_blackboard", "problem_id": pid}, "chatbot agent reading a student risk case")]:
        try:
            send(base, who, body)
            print(f"  !! {label} was allowed")
        except RuntimeError as exc:
            print(f"  refused ({label}): {exc}")


if __name__ == "__main__":
    main()
