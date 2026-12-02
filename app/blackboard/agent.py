"""The Blackboard exposed as an INDEPENDENT A2A server (the design decision recommended in the brief).

Agents never touch the database: every read and write is an A2A `message/send` whose DataPart carries one of the
operations in schemas.OPERATIONS. The server
  * authenticates the caller (A2A per-agent credential) and uses that identity as provenance,
  * rejects a `source_agent` field that does not match the authenticated caller (no impersonation),
  * validates the request against the operation schema,
  * enforces the access policy, versioning and optimistic locking (store.py),
  * returns a structured response envelope: {"ok", "operation", "problem_id", "timestamp", "caller", ...},
  * publishes bb.* change notifications to the Pub/Sub broker after each committed change.
"""
from __future__ import annotations

from pydantic import ValidationError

from ..a2a.protocol import Skill, iso
from ..a2a.server import A2AAgent, AgentError, current_call
from . import acl, store
from .schemas import OPERATIONS


class BlackboardAgent(A2AAgent):
    name = "blackboard"
    version = "2.0.0"
    description = ("Independent shared-knowledge server. Validates, versions, access-controls and audits every "
                   "contribution, preserves competing hypotheses and notifies subscribers through Pub/Sub.")
    skills = [Skill(op, op.replace("_", " ").capitalize(), desc, ["blackboard"],
                    ['{"action":"%s","problem_id":"PATIENT-1001"}' % op]) for op, (_, desc) in OPERATIONS.items()]

    def card_extra(self) -> dict:
        return {"x-blackboard": {
            "role": "blackboard",
            "knowledge_types": list(store.KNOWLEDGE_TYPES), "aliases": store.ALIASES,
            "operations": {op: {"description": d, "schema": m.model_json_schema()} for op, (m, d) in OPERATIONS.items()},
            "acl": acl.describe(),
        }}

    def handle(self, data: dict, context_id: str) -> dict:
        call = current_call()
        caller = call.sender if call and call.authenticated else None
        action = data.get("action")
        if action not in OPERATIONS:
            raise AgentError("UNKNOWN_OPERATION", f"unknown blackboard action '{action}'",
                             {"supported": list(OPERATIONS)})
        if not caller:
            raise store.AccessDenied("Blackboard access requires an authenticated A2A caller")
        model, _ = OPERATIONS[action]
        try:
            req = model.model_validate(data)
        except ValidationError as exc:
            raise store.Invalid(f"invalid '{action}' request",
                                [{"field": ".".join(str(x) for x in e["loc"]), "error": e["msg"]} for e in exc.errors()])
        if req.source_agent and req.source_agent != caller:
            store._audit(getattr(req, "problem_id", None), None, "impersonation_denied", caller,
                         {"claimed_source_agent": req.source_agent})
            raise store.AccessDenied(f"source_agent '{req.source_agent}' does not match the authenticated caller "
                                     f"'{caller}' - provenance cannot be self-declared")
        result = getattr(self, "_" + action)(req, caller, call)
        return {"ok": True, "operation": action, "problem_id": getattr(req, "problem_id", None) or result.get("problem_id"),
                "timestamp": iso(), "caller": caller, **result}

    # ------------------------------------------------------------------ the six operations of the brief
    def _read_blackboard(self, r, caller, call):
        out = store.read(r.problem_id, caller, knowledge_type=r.knowledge_type, topic=r.topic, author=r.author,
                         status=r.status, include_history=r.include_history, epoch=r.epoch)
        return {"entries": out["entries"], "count": len(out["entries"]), "withheld": out["withheld"]}

    def _write_blackboard(self, r, caller, call):
        context = dict(r.context or {})
        context.update(call.provenance())
        e = store.write(r.problem_id, r.knowledge_type, caller, r.data, topic=r.topic, confidence=r.confidence,
                        derived_from=r.derived_from, epoch=r.epoch, sensitivity=r.sensitivity, context=context,
                        competes_with=r.competes_with, status=r.status)
        return {"entry": e, "entry_id": e["entry_id"], "version": e["version"], "duplicate": e.get("duplicate", False)}

    def _update_knowledge(self, r, caller, call):
        if r.problem_id:
            head = store.history(r.entry_id, caller)
            if head and head[0]["problem_id"] != r.problem_id:
                raise store.Invalid("entry does not belong to problem_id")
        context = dict(r.context or {})
        context.update(call.provenance())
        e = store.update(r.entry_id, caller, expected_version=r.expected_version, data=r.data, confidence=r.confidence,
                         status=r.status, rationale=r.rationale, derived_from=r.derived_from, context=context)
        return {"entry": e, "entry_id": e["entry_id"], "version": e["version"], "problem_id": e["problem_id"]}

    def _get_hypotheses(self, r, caller, call):
        rows = store.read(r.problem_id, caller, knowledge_type="hypothesis", topic=r.topic)["entries"]
        if not r.include_rejected:
            rows = [e for e in rows if e["status"] != "rejected"]
        groups: dict[str, list] = {}
        for e in rows:
            if e.get("claim"):
                groups.setdefault(e["claim"]["key"], []).append(
                    {"entry_id": e["entry_id"], "agent": e["source_agent"], "value": e["claim"]["value"],
                     "status": e["status"], "confidence": e["confidence"], "version": e["version"]})
        competing = [{"claim_key": k, "proposals": v} for k, v in groups.items()
                     if len({str(x["value"]) for x in v if x["status"] in ("active", "accepted")}) > 1]
        return {"hypotheses": rows, "count": len(rows), "competing": competing}

    def _get_solutions(self, r, caller, call):
        rows = store.read(r.problem_id, caller, knowledge_type="solution", topic=r.topic)["entries"]
        final = next((e for e in reversed(rows) if e["topic"] == "final" or e["status"] == "accepted"), None)
        if r.final_only:
            rows = [final] if final else []
        return {"solutions": rows, "count": len(rows), "final": final}

    def _get_problem_status(self, r, caller, call):
        return store.problem_status(r.problem_id, caller)

    # ------------------------------------------------------------------ supporting operations
    def _create_problem(self, r, caller, call):
        p = store.create_problem(r.kind, caller, problem_id=r.problem_id, title=r.title, summary=r.summary,
                                 audience=r.audience, owner_user_id=r.owner_user_id, session_id=r.session_id,
                                 metadata=r.metadata)
        return {"problem": p, "problem_id": p["problem_id"]}

    def _list_problems(self, r, caller, call):
        rows = store.list_problems(caller, kind=r.kind, status=r.status, limit=r.limit, owner_user_id=r.owner_user_id)
        return {"problems": rows, "count": len(rows)}

    def _get_history(self, r, caller, call):
        versions = store.history(r.entry_id, caller)
        return {"lineage_id": versions[0]["lineage_id"] if versions else None, "versions": versions,
                "problem_id": versions[0]["problem_id"] if versions else r.problem_id}

    def _get_conflicts(self, r, caller, call):
        rows = store.conflicts(r.problem_id, caller, r.status)
        return {"conflicts": rows, "count": len(rows)}

    def _resolve_conflict(self, r, caller, call):
        c = store.resolve_conflict(r.problem_id, r.conflict_id, caller, decision=r.decision, winner=r.winner_entry_id,
                                   rationale=r.rationale)
        return {"conflict": c}

    def _set_problem_status(self, r, caller, call):
        p = store.set_status(r.problem_id, r.status, caller, cycles=r.cycles, epoch=r.epoch, completion=r.completion)
        return {"problem": p, "status": p["status"]}

    def _claim_activation(self, r, caller, call):
        return store.claim(r.problem_id, r.key, caller)

    def _get_snapshot(self, r, caller, call):
        return store.snapshot(r.problem_id, caller)
