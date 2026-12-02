"""Supervisor agent - the direct-A2A delegation leg of the hybrid architecture.

Activated by the Controller when the router hypothesises a multi-department question. It decomposes the question
into two research tasks (deterministic plan, optionally refined by a schema-validated LLM proposal), DELEGATES
each task to a department / website agent with a direct A2A request (in parallel), and writes the joined outcome
back to the Blackboard. In a later epoch (after a query rewrite was requested) it reconsiders: tasks that already
produced verified evidence are kept, only the missing ones are re-delegated with a refined query.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from ..a2a.client import A2AError
from ..services import evidence as ev
from .base import KnowledgeSource, skill

_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="supervisor")


class SupervisorAgent(KnowledgeSource):
    name = "supervisor_agent"
    description = ("Diagnosis-role planner: splits a multi-department question into two research tasks, delegates them "
                   "to specialist agents with direct A2A requests and joins their findings on the Blackboard.")
    role = "planner/delegator"
    priority = 30
    trigger = {"requires": ["dept_route"], "absent": ["supervisor_plan", "faq_match"], "epoch_scoped": True,
               "contains": {"topic": "dept_route", "path": "mode", "value": "multi"}}
    skills = [skill("plan", "Plan two tasks", "Validate a two-task plan with department and website routing", ["planning", "a2a"]),
              skill("delegate", "Delegate research", "Parallel A2A delegation to specialist agents", ["a2a", "delegation"])]
    uses_models = ["deterministic clause split", "llm(fast): schema-validated span planning (optional)"]

    def activate(self, pid: str, epoch: int) -> dict:
        ctx = self.data(pid, "context")
        text, aud = ctx["text"], ctx["audience"]
        previous = self.latest(pid, "supervisor_plan")
        if previous and epoch > 0:
            plan = previous["data"]["tasks"]
            method = previous["data"].get("planning_method", "deterministic")
            todo = []
            for t in plan:
                res = self.data(pid, f"task_{t['id']}_result") or {}
                if not ev.safe_passage(res.get("passages", []), aud, text):
                    refined = re.sub(r"^(how|can|could|what|when|where|please|i want to know)\s+", "", t["query"], flags=re.I).strip()
                    topic = t["agent"].split("_")[0] if t["agent"] != "website_knowledge_agent" else "public website"
                    t = dict(t, query=f"{topic} policy FAQ: {refined}", retry=True)
                    todo.append(t)
            plan = [next((x for x in todo if x["id"] == t["id"]), t) for t in plan]
        else:
            planned = ev.plan_tasks(text, aud, pid)
            plan, method = planned["tasks"], planned["planning_method"]
            todo = list(plan)
        self.revise(pid, "control", "supervisor_plan", {"tasks": plan, "planning_method": method, "epoch": epoch,
                                                        "strategy": "two parallel A2A delegations, joined on the Blackboard",
                                                        "delegated": [t["id"] for t in todo]})
        futures = [(t, _POOL.submit(self._delegate, pid, t, aud)) for t in todo]
        outcomes = {}
        for t, f in futures:
            try:
                outcomes[t["id"]] = f.result(timeout=120)
            except Exception as exc:
                outcomes[t["id"]] = {"error": str(exc), "passages": []}
        joined = []
        for t in plan:
            res = outcomes.get(t["id"]) or (self.data(pid, f"task_{t['id']}_result") or {})
            ok = bool(ev.safe_passage(res.get("passages", []), aud, text))
            joined.append({"task": t["id"], "agent": t["agent"], "query": t["query"], "delegated": t["id"] in outcomes,
                           "verified_evidence": ok, "passages": len(res.get("passages", [])), "error": res.get("error")})
        self.revise(pid, "analysis", "supervisor_join", {"epoch": epoch, "tasks": joined,
                                                         "missing": [j["task"] for j in joined if not j["verified_evidence"]]})
        return {"note": f"delegated {[t['agent'] for t in todo]} via A2A; verified "
                        f"{sum(j['verified_evidence'] for j in joined)}/{len(joined)}"}

    def _delegate(self, pid: str, task: dict, aud: str) -> dict:
        try:
            return self.delegate(task["agent"], {"action": "research", "problem_id": pid, "task_id": task["id"],
                                                 "query": task["query"], "audience": aud}, pid)
        except A2AError as exc:
            return {"task_id": task["id"], "agent": task["agent"], "error": str(exc), "passages": []}

    def serve(self, action: str, data: dict, context_id: str) -> dict:
        if action == "plan":
            return ev.plan_tasks(data["question"], data.get("audience", "visitor"), data.get("problem_id", context_id))
        return super().serve(action, data, context_id)
