"""Blackboard knowledge store - used ONLY inside the Blackboard server (BlackboardAgent).

Agents never import this module; they reach the shared knowledge through A2A operations. Every function takes
the authenticated `actor` and enforces the access policy (acl.py).

Engineering considerations from section 8 of the brief:
  Version control       Each contribution is a *lineage*; every change creates a new version row
                        (version+1, parent_id -> previous row) and marks the previous row `superseded`.
                        Nothing is ever overwritten or deleted; `history()` returns the full chain.
  Concurrency control   Every mutation runs in a SQLite `BEGIN IMMEDIATE` transaction and `update_knowledge`
                        REQUIRES `expected_version` (optimistic locking): a stale writer gets VERSION_CONFLICT
                        and must re-read. Activation claims (`claim`) use a unique key so two agents cannot
                        start the same unit of work twice.
  Knowledge provenance  `source_agent` is the authenticated caller; `context` keeps the A2A task/message id,
                        cycle, epoch and trigger; `derived_from` links the evidence an entry is based on;
                        `bb_audit` records every action including denials.
  Conflict resolution   Entries may assert a claim {"key","value"}. Two live entries with the same key and
                        different values open a conflict; all competing entries stay visible. Conflicts are
                        resolved by an arbiter (winner accepted, others rejected with a rationale), escalated
                        to a human, or close automatically when revised versions converge.
  Event notifications   After each committed change the Blackboard publishes a bb.* event on the Pub/Sub broker.
  Access control        Domain scoping, per-type write rights, arbiter rights, restricted reads (acl.py).
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from .. import db
from ..a2a.protocol import iso, new_id
from ..a2a.server import AgentError
from ..pubsub import PUBSUB
from . import acl

KNOWLEDGE_TYPES = ("observation", "hypothesis", "knowledge", "analysis", "solution", "request", "control")
ALIASES = {"assessment": "analysis", "finding": "analysis", "findings": "analysis", "recommendation": "solution",
           "observations": "observation", "hypotheses": "hypothesis", "solutions": "solution"}
ENTRY_STATUSES = {"active", "accepted", "rejected", "retracted"}
REQUEST_STATUSES = {"open", "in_progress", "fulfilled", "cancelled"}
LIVE = ("active", "accepted", "open", "in_progress")
TERMINAL_PROBLEM = {"solved", "escalated", "needs_human", "needs_input", "unresolved", "partial", "closed"}
PROBLEM_STATUSES = {"open", "solving", "awaiting_input"} | TERMINAL_PROBLEM


# ------------------------------------------------------------------------------------------------ errors
class AccessDenied(AgentError):
    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__("ACCESS_DENIED", message, details)


class VersionConflict(AgentError):
    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__("VERSION_CONFLICT", message, details)


class NotFound(AgentError):
    def __init__(self, message: str) -> None:
        super().__init__("NOT_FOUND", message)


class Invalid(AgentError):
    def __init__(self, message: str, details: Any = None) -> None:
        super().__init__("VALIDATION_ERROR", message, details)


# ------------------------------------------------------------------------------------------------ helpers
def normalise_type(knowledge_type: str | None) -> str | None:
    if knowledge_type is None:
        return None
    k = ALIASES.get(str(knowledge_type).lower(), str(knowledge_type).lower())
    if k not in KNOWLEDGE_TYPES:
        raise Invalid(f"unknown knowledge_type '{knowledge_type}'", {"allowed": list(KNOWLEDGE_TYPES)})
    return k


def _audit(problem_id: str | None, entry_id: str | None, action: str, agent: str, detail: Any = None) -> None:
    db.execute("INSERT INTO bb_audit(problem_id,entry_id,action,agent,detail,created_at) VALUES (?,?,?,?,?,?)",
               (problem_id, entry_id, action, agent, db.dumps(detail) if detail is not None else None, db.now()))


def _publish(topic: str, payload: dict, actor: str) -> None:
    try:
        PUBSUB.publish(topic, payload, "blackboard")
    except Exception:  # notifications are best-effort; the committed change stands
        import logging
        logging.getLogger("blackboard").exception("event publish failed for %s", topic)


def _hash(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _row(r: dict) -> dict:
    r = dict(r)
    r["data"] = db.loads(r.get("data"), {})
    r["derived_from"] = db.loads(r.get("derived_from"), []) or []
    r["context"] = db.loads(r.get("context"), {}) or {}
    r["claim"] = {"key": r.pop("claim_key", None), "value": db.loads(r.pop("claim_value", None), None)} \
        if r.get("claim_key") else None
    r.pop("claim_key", None)
    r.pop("claim_value", None)
    r.pop("content_hash", None)
    r["created_iso"] = iso(r["created_at"]) if r.get("created_at") else None
    return r


def _summary_of(e: dict) -> dict:
    """Compact entry description carried in events (full data stays on the Blackboard)."""
    return {k: e.get(k) for k in ("entry_id", "lineage_id", "problem_id", "knowledge_type", "topic", "source_agent",
                                  "version", "status", "epoch", "confidence")}


def _problem(pid: str) -> dict:
    p = db.one("SELECT * FROM bb_problems WHERE problem_id=?", (pid,))
    if not p:
        raise NotFound(f"unknown problem '{pid}'")
    return p


def _check_domain(actor: str, p: dict) -> None:
    if not acl.can_see_domain(actor, p.get("kind")):
        _audit(p["problem_id"], None, "access_denied", actor, {"reason": "domain", "kind": p.get("kind")})
        raise AccessDenied(f"{actor} is not authorised for '{p.get('kind')}' problems")


def _visible(actor: str, row: dict) -> bool:
    return row.get("sensitivity") != "restricted" or row.get("source_agent") == actor or acl.policy(actor).read_restricted


def _problem_out(p: dict) -> dict:
    p = dict(p)
    p["metadata"] = db.loads(p.get("metadata"), {}) or {}
    p["completion"] = db.loads(p.get("completion"), None)
    p["created_iso"] = iso(p["created_at"]) if p.get("created_at") else None
    p["updated_iso"] = iso(p["updated_at"]) if p.get("updated_at") else None
    return p


# ================================================================================================ problems
def create_problem(kind: str, actor: str, *, problem_id: str | None = None, title: str = "", summary: str = "",
                   audience: str = "visitor", owner_user_id: int | None = None, session_id: str | None = None,
                   metadata: dict | None = None) -> dict:
    pol = acl.policy(actor)
    if not (pol.admin or pol.create_problems) or not acl.can_see_domain(actor, kind):
        _audit(problem_id, None, "create_denied", actor, {"kind": kind})
        raise AccessDenied(f"{actor} may not create '{kind}' problems")
    pid = problem_id or f"{kind.upper()[:4]}-{new_id()[:8].upper()}"
    now = db.now()
    try:
        db.execute("INSERT INTO bb_problems(problem_id,kind,status,owner_user_id,audience,session_id,created_at,updated_at,"
                   "summary,title,epoch,created_by,metadata,version) VALUES (?,?,?,?,?,?,?,?,?,?,0,?,?,1)",
                   (pid, kind, "open", owner_user_id, audience, session_id, now, now, (summary or "")[:300],
                    (title or summary or pid)[:160], actor, db.dumps(metadata or {})))
    except Exception as exc:
        if "UNIQUE" in str(exc):
            raise AgentError("DUPLICATE", f"problem '{pid}' already exists") from exc
        raise
    _audit(pid, None, "create_problem", actor, {"kind": kind, "audience": audience})
    _publish("bb.problem.created", {"problem_id": pid, "kind": kind, "title": title or summary, "created_by": actor}, actor)
    return _problem_out(_problem(pid))


def get_problem(pid: str) -> dict | None:
    p = db.one("SELECT * FROM bb_problems WHERE problem_id=?", (pid,))
    return _problem_out(p) if p else None


def list_problems(actor: str, *, kind: str | None = None, status: str | None = None, limit: int = 60,
                  owner_user_id: int | None = None) -> list[dict]:
    sql, params = "SELECT * FROM bb_problems WHERE 1=1", []
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    if status:
        sql += " AND status=?"
        params.append(status)
    if owner_user_id is not None:
        sql += " AND owner_user_id=?"
        params.append(owner_user_id)
    rows = db.query(sql + " ORDER BY created_at DESC LIMIT ?", params + [max(1, min(int(limit), 500))])
    return [_problem_out(r) for r in rows if acl.can_see_domain(actor, r.get("kind"))]


def set_status(pid: str, status: str, actor: str, *, cycles: int | None = None, epoch: int | None = None,
               completion: dict | None = None) -> dict:
    if status not in PROBLEM_STATUSES:
        raise Invalid(f"unknown problem status '{status}'", {"allowed": sorted(PROBLEM_STATUSES)})
    p = _problem(pid)
    pol = acl.policy(actor)
    if not pol.admin:
        _audit(pid, None, "status_denied", actor, {"status": status})
        raise AccessDenied(f"{actor} may not change problem status")
    _check_domain(actor, p)
    sets, params = ["status=?", "updated_at=?", "version=version+1"], [status, db.now()]
    if cycles is not None:
        sets.append("cycles=?")
        params.append(cycles)
    if epoch is not None:
        sets.append("epoch=?")
        params.append(epoch)
    if completion is not None:
        sets.append("completion=?")
        params.append(db.dumps(completion))
    db.execute(f"UPDATE bb_problems SET {', '.join(sets)} WHERE problem_id=?", params + [pid])
    _audit(pid, None, "set_status", actor, {"from": p["status"], "to": status, "epoch": epoch, "cycles": cycles})
    _publish("bb.problem.status", {"problem_id": pid, "status": status, "previous": p["status"], "epoch": epoch,
                                   "by": actor}, actor)
    return _problem_out(_problem(pid))


# ================================================================================================ entries
def write(pid: str, knowledge_type: str, actor: str, data: dict, *, topic: str | None = None,
          confidence: float | None = None, derived_from: list[str] | None = None, epoch: int | None = None,
          sensitivity: str = "public", context: dict | None = None, competes_with: list[str] | None = None,
          status: str | None = None) -> dict:
    ktype = normalise_type(knowledge_type)
    if not isinstance(data, dict):
        raise Invalid("data must be a JSON object")
    if sensitivity not in ("public", "restricted"):
        raise Invalid("sensitivity must be 'public' or 'restricted'")
    if confidence is not None and not (0.0 <= float(confidence) <= 1.0):
        raise Invalid("confidence must be between 0 and 1")
    p = _problem(pid)
    _check_domain(actor, p)
    if not acl.can_write(actor, ktype):
        _audit(pid, None, "write_denied", actor, {"knowledge_type": ktype, "topic": topic})
        raise AccessDenied(f"{actor} may not write '{ktype}' entries", {"allowed": sorted(acl.policy(actor).write)})
    pol = acl.policy(actor)
    if p["status"] in TERMINAL_PROBLEM and not (pol.admin or pol.arbiter):
        _audit(pid, None, "write_rejected_closed", actor, {"status": p["status"]})
        raise AgentError("PROBLEM_CLOSED", f"problem {pid} is {p['status']}; late contributions are rejected")
    if ktype == "request" and not data.get("need"):
        raise Invalid("request entries need data.need (the topic or capability requested)")
    topic = (topic or ktype)[:80]
    epoch = int(p.get("epoch") or 0) if epoch is None else int(epoch)
    status = status or ("open" if ktype == "request" else "active")
    allowed = REQUEST_STATUSES if ktype == "request" else ENTRY_STATUSES
    if status not in allowed:
        raise Invalid(f"invalid initial status '{status}'")
    claim = data.get("claim") if isinstance(data.get("claim"), dict) else None
    ckey = str(claim["key"])[:120] if claim and claim.get("key") else None
    cval = db.dumps(claim.get("value")) if ckey else None
    h = _hash([ktype, topic, data])
    derived = [str(x) for x in (derived_from or [])][:50]
    eid = new_id("E-")
    now = db.now()
    with db.transaction() as c:
        dup = c.execute("SELECT * FROM bb_entries WHERE problem_id=? AND source_agent=? AND content_hash=? AND epoch=? "
                        "AND status NOT IN ('superseded','retracted') LIMIT 1", (pid, actor, h, epoch)).fetchone()
        if dup:  # idempotent retry: the same agent re-sending the same contribution in the same epoch
            out = _row(dict(dup))
            out["duplicate"] = True
            return out
        c.execute("INSERT INTO bb_entries(entry_id,lineage_id,problem_id,knowledge_type,topic,source_agent,data,confidence,"
                  "status,version,parent_id,derived_from,epoch,sensitivity,context,claim_key,claim_value,content_hash,"
                  "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,1,NULL,?,?,?,?,?,?,?,?,?)",
                  (eid, eid, pid, ktype, topic, actor, db.dumps(data), confidence, status, db.dumps(derived), epoch,
                   sensitivity, db.dumps(context or {}), ckey, cval, h, now, now))
        c.execute("UPDATE bb_problems SET updated_at=? WHERE problem_id=?", (now, pid))
    entry = _row(db.one("SELECT * FROM bb_entries WHERE entry_id=?", (eid,)))
    _audit(pid, eid, "write", actor, {"type": ktype, "topic": topic, "epoch": epoch, "via": (context or {}).get("via")})
    _publish("bb.entry.created", {"problem_id": pid, "entry": _summary_of(entry)}, actor)
    if ktype == "request":
        _publish("bb.request.opened", {"problem_id": pid, "request_id": eid, "need": data.get("need"),
                                       "reason": data.get("reason"), "by": actor}, actor)
    else:
        _fulfil_requests(pid, topic, entry, actor)
    if ckey:
        _detect_conflicts(pid, ckey, actor)
    for other in competes_with or []:
        _open_explicit_conflict(pid, entry, other, actor)
    return entry


def _head(c, entry_id: str) -> dict:
    """Return the current head row of the lineage that contains entry_id (entry or lineage id accepted)."""
    row = c.execute("SELECT lineage_id FROM bb_entries WHERE entry_id=? OR lineage_id=? LIMIT 1",
                    (entry_id, entry_id)).fetchone()
    if not row:
        raise NotFound(f"unknown entry '{entry_id}'")
    head = c.execute("SELECT * FROM bb_entries WHERE lineage_id=? ORDER BY version DESC LIMIT 1",
                     (row["lineage_id"],)).fetchone()
    return dict(head)


def update(entry_id: str, actor: str, *, expected_version: int | None, data: dict | None = None,
           confidence: float | None = None, status: str | None = None, rationale: str | None = None,
           derived_from: list[str] | None = None, context: dict | None = None) -> dict:
    """update_knowledge: a new VERSION (data/confidence change) or a STATUS decision (accept/reject/retract,
    fulfil/cancel a request). Optimistic locking is mandatory: `expected_version` must equal the head version."""
    if expected_version is None:
        raise Invalid("expected_version is required (optimistic locking): read the entry first, then update it")
    if data is None and confidence is None and status is None:
        raise Invalid("nothing to update: provide data, confidence and/or status")
    if data is not None and not isinstance(data, dict):
        raise Invalid("data must be a JSON object")
    pol = acl.policy(actor)
    events: list[tuple[str, dict]] = []
    with db.transaction() as c:
        cur = _head(c, entry_id)
        p = dict(c.execute("SELECT * FROM bb_problems WHERE problem_id=?", (cur["problem_id"],)).fetchone())
        if not acl.can_see_domain(actor, p["kind"]):
            raise AccessDenied(f"{actor} is not authorised for '{p['kind']}' problems")
        if cur["status"] == "superseded":  # pragma: no cover - head is never superseded
            raise VersionConflict("entry was superseded")
        if int(cur["version"]) != int(expected_version):
            raise VersionConflict(f"{cur['lineage_id']} is at v{cur['version']}, you expected v{expected_version}",
                                  {"current_version": cur["version"], "head_entry_id": cur["entry_id"],
                                   "lineage_id": cur["lineage_id"]})
        is_author = cur["source_agent"] == actor
        now = db.now()
        if data is not None or confidence is not None:
            if not (is_author or pol.update_any):
                raise AccessDenied(f"{actor} may not revise {cur['source_agent']}'s {cur['knowledge_type']}; "
                                   "write a competing entry instead (competing knowledge is preserved)",
                                   {"author": cur["source_agent"]})
            if p["status"] in TERMINAL_PROBLEM and not (pol.admin or pol.arbiter or pol.update_any):
                raise AgentError("PROBLEM_CLOSED", f"problem {p['problem_id']} is {p['status']}")
            new_data = data if data is not None else db.loads(cur["data"], {})
            claim = new_data.get("claim") if isinstance(new_data.get("claim"), dict) else None
            ckey = str(claim["key"])[:120] if claim and claim.get("key") else None
            new_status = status or ("open" if cur["knowledge_type"] == "request" else
                                    ("active" if cur["status"] in ("rejected", "accepted") else cur["status"]))
            eid = new_id("E-")
            c.execute("UPDATE bb_entries SET status='superseded', updated_at=? WHERE entry_id=?", (now, cur["entry_id"]))
            c.execute("INSERT INTO bb_entries(entry_id,lineage_id,problem_id,knowledge_type,topic,source_agent,data,"
                      "confidence,status,status_reason,status_by,status_at,version,parent_id,derived_from,epoch,sensitivity,"
                      "context,claim_key,claim_value,content_hash,created_at,updated_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (eid, cur["lineage_id"], cur["problem_id"], cur["knowledge_type"], cur["topic"], actor,
                       db.dumps(new_data), confidence if confidence is not None else cur["confidence"], new_status,
                       rationale, actor if rationale else None, now if rationale else None, int(cur["version"]) + 1,
                       cur["entry_id"], db.dumps(derived_from if derived_from is not None else db.loads(cur["derived_from"], [])),
                       int(p.get("epoch") or 0), cur["sensitivity"], db.dumps(context or {}), ckey,
                       db.dumps(claim.get("value")) if ckey else None, _hash([cur["knowledge_type"], cur["topic"], new_data]),
                       now, now))
            c.execute("UPDATE bb_problems SET updated_at=? WHERE problem_id=?", (now, cur["problem_id"]))
            result_id, action = eid, "version"
            events.append(("bb.entry.versioned", {"from_version": cur["version"]}))
        else:
            allowed = REQUEST_STATUSES if cur["knowledge_type"] == "request" else ENTRY_STATUSES
            if status not in allowed:
                raise Invalid(f"invalid status '{status}' for {cur['knowledge_type']}", {"allowed": sorted(allowed)})
            self_service = is_author and status in ("retracted", "cancelled", "fulfilled", "in_progress")
            if not (pol.arbiter or self_service):
                raise AccessDenied(f"{actor} may not set status '{status}' on {cur['source_agent']}'s entry "
                                   "(arbiter rights required)")
            if status in ("accepted", "rejected") and not rationale:
                raise Invalid("a rationale is required when accepting or rejecting a contribution")
            c.execute("UPDATE bb_entries SET status=?, status_reason=?, status_by=?, status_at=?, updated_at=? "
                      "WHERE entry_id=?", (status, rationale, actor, now, now, cur["entry_id"]))
            result_id, action = cur["entry_id"], "status"
            events.append(("bb.entry.status", {"from": cur["status"], "to": status, "rationale": rationale}))
    entry = _row(db.one("SELECT * FROM bb_entries WHERE entry_id=?", (result_id,)))
    _audit(entry["problem_id"], result_id, "update_" + action, actor,
           {"from_version": cur["version"], "to_version": entry["version"], "status": entry["status"],
            "rationale": rationale})
    for topic, extra in events:
        _publish(topic, {"problem_id": entry["problem_id"], "entry": _summary_of(entry), "by": actor, **extra}, actor)
    if action == "version":
        if entry["knowledge_type"] != "request":
            _fulfil_requests(entry["problem_id"], entry["topic"], entry, actor)
        keys = {k for k in (cur.get("claim_key"), (entry.get("claim") or {}).get("key")) if k}
        for k in keys:
            _detect_conflicts(entry["problem_id"], k, actor)
    elif entry["status"] in ("rejected", "retracted") and cur.get("claim_key"):
        _detect_conflicts(entry["problem_id"], cur["claim_key"], actor)
    return entry


def read(pid: str, actor: str, *, knowledge_type: str | None = None, topic: str | None = None,
         author: str | None = None, status: str | None = None, include_history: bool = False,
         epoch: int | None = None) -> dict:
    p = _problem(pid)
    _check_domain(actor, p)
    sql, params = "SELECT * FROM bb_entries WHERE problem_id=?", [pid]
    if knowledge_type:
        sql += " AND knowledge_type=?"
        params.append(normalise_type(knowledge_type))
    if topic:
        sql += " AND topic=?"
        params.append(topic)
    if author:
        sql += " AND source_agent=?"
        params.append(author)
    if status:
        sql += " AND status=?"
        params.append(status)
    if epoch is not None:
        sql += " AND epoch=?"
        params.append(int(epoch))
    if not include_history:
        sql += " AND status!='superseded'"
    rows = db.query(sql + " ORDER BY created_at, rowid", params)
    visible = [r for r in rows if _visible(actor, r)]
    return {"entries": [_row(r) for r in visible], "withheld": len(rows) - len(visible)}


def history(entry_id: str, actor: str) -> list[dict]:
    row = db.one("SELECT lineage_id, problem_id FROM bb_entries WHERE entry_id=? OR lineage_id=? LIMIT 1",
                 (entry_id, entry_id))
    if not row:
        raise NotFound(f"unknown entry '{entry_id}'")
    _check_domain(actor, _problem(row["problem_id"]))
    rows = db.query("SELECT * FROM bb_entries WHERE lineage_id=? ORDER BY version", (row["lineage_id"],))
    return [_row(r) for r in rows if _visible(actor, r)]


# ================================================================================================ requests
def _fulfil_requests(pid: str, topic: str, entry: dict, actor: str) -> None:
    """A contribution on topic T fulfils every open request whose `need` is T (blackboard-mediated iteration)."""
    if entry["knowledge_type"] == "control":
        return
    open_reqs = db.query("SELECT * FROM bb_entries WHERE problem_id=? AND knowledge_type='request' "
                         "AND status IN ('open','in_progress')", (pid,))
    for r in open_reqs:
        need = (db.loads(r["data"], {}) or {}).get("need")
        if need != topic:
            continue
        now = db.now()
        cur = db.execute("UPDATE bb_entries SET status='fulfilled', status_reason=?, status_by=?, status_at=?, updated_at=? "
                         "WHERE entry_id=? AND status IN ('open','in_progress')",
                         (f"fulfilled by {entry['entry_id']} ({actor})", "blackboard", now, now, r["entry_id"]))
        if cur.rowcount == 0:
            continue  # fulfilled concurrently by another contribution
        _audit(pid, r["entry_id"], "request_fulfilled", "blackboard", {"by_entry": entry["entry_id"], "by_agent": actor})
        _publish("bb.request.fulfilled", {"problem_id": pid, "request_id": r["entry_id"], "need": need,
                                          "fulfilled_by": entry["entry_id"], "provider": actor,
                                          "requested_by": r["source_agent"]}, actor)


# ================================================================================================ conflicts
def _live_heads(pid: str, claim_key: str) -> list[dict]:
    return db.query("SELECT * FROM bb_entries WHERE problem_id=? AND claim_key=? AND status IN ('active','accepted')",
                    (pid, claim_key))


def _detect_conflicts(pid: str, claim_key: str, actor: str) -> None:
    """Open, extend or close (converged) the conflict set for one claim key - atomically."""
    events: list[tuple[str, dict]] = []
    with db.transaction() as c:
        heads = [dict(r) for r in c.execute("SELECT * FROM bb_entries WHERE problem_id=? AND claim_key=? "
                                            "AND status IN ('active','accepted')", (pid, claim_key)).fetchall()]
        values = {h["claim_value"] for h in heads}
        ex = c.execute("SELECT * FROM bb_conflicts WHERE problem_id=? AND claim_key=? AND status='open'",
                       (pid, claim_key)).fetchone()
        existing = dict(ex) if ex else None
        lineages = sorted({h["lineage_id"] for h in heads})
        now = db.now()
        if len(values) > 1:
            if existing:
                merged = sorted(set(db.loads(existing["lineages"], [])) | set(lineages))
                if merged != sorted(db.loads(existing["lineages"], [])):
                    c.execute("UPDATE bb_conflicts SET lineages=?, updated_at=? WHERE conflict_id=?",
                              (db.dumps(merged), now, existing["conflict_id"]))
            else:
                cid = new_id("C-")
                reason = "competing claims for '%s': %s" % (claim_key, ", ".join(
                    f"{h['source_agent']}={db.loads(h['claim_value'], None)}" for h in heads))
                c.execute("INSERT INTO bb_conflicts(conflict_id,problem_id,knowledge_type,claim_key,lineages,reason,status,"
                          "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                          (cid, pid, heads[0]["knowledge_type"], claim_key, db.dumps(lineages), reason[:500], "open",
                           now, now))
                events.append(("bb.conflict.opened", {"problem_id": pid, "conflict_id": cid, "claim_key": claim_key,
                                                      "lineages": lineages, "reason": reason[:300]}))
        elif existing:
            res = {"decision": "converged", "rationale": "revised contributions now agree" if values else
                   "competing entries withdrawn or rejected", "value": db.loads(next(iter(values)), None) if values else None}
            c.execute("UPDATE bb_conflicts SET status='converged', resolution=?, resolved_by=?, updated_at=? "
                      "WHERE conflict_id=?", (db.dumps(res), actor, now, existing["conflict_id"]))
            events.append(("bb.conflict.resolved", {"problem_id": pid, "conflict_id": existing["conflict_id"],
                                                    "decision": "converged", "by": actor}))
    for topic, payload in events:
        _audit(pid, None, topic.replace("bb.", "").replace(".", "_"), actor, payload)
        _publish(topic, payload, actor)


def _open_explicit_conflict(pid: str, entry: dict, other_id: str, actor: str) -> None:
    other = db.one("SELECT * FROM bb_entries WHERE (entry_id=? OR lineage_id=?) AND problem_id=? LIMIT 1",
                   (other_id, other_id, pid))
    if not other:
        raise NotFound(f"competes_with refers to unknown entry '{other_id}'")
    cid = new_id("C-")
    lineages = sorted({entry["lineage_id"], other["lineage_id"]})
    reason = f"{actor} declared {entry['entry_id']} as competing with {other['entry_id']} ({other['source_agent']})"
    db.execute("INSERT INTO bb_conflicts(conflict_id,problem_id,knowledge_type,claim_key,lineages,reason,status,created_at,"
               "updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
               (cid, pid, entry["knowledge_type"], f"explicit:{other['lineage_id']}", db.dumps(lineages), reason,
                "open", db.now(), db.now()))
    _audit(pid, entry["entry_id"], "conflict_opened", actor, {"conflict_id": cid, "explicit": True})
    _publish("bb.conflict.opened", {"problem_id": pid, "conflict_id": cid, "lineages": lineages, "reason": reason}, actor)


def conflicts(pid: str, actor: str, status: str | None = None) -> list[dict]:
    _check_domain(actor, _problem(pid))
    sql, params = "SELECT * FROM bb_conflicts WHERE problem_id=?", [pid]
    if status:
        sql += " AND status=?"
        params.append(status)
    out = []
    for r in db.query(sql + " ORDER BY created_at", params):
        r["lineages"] = db.loads(r["lineages"], [])
        r["resolution"] = db.loads(r["resolution"], None)
        heads = []
        for lin in r["lineages"]:
            h = db.one("SELECT * FROM bb_entries WHERE lineage_id=? ORDER BY version DESC LIMIT 1", (lin,))
            if h and _visible(actor, h):
                heads.append(_row(h))
        r["entries"] = heads
        out.append(r)
    return out


def resolve_conflict(pid: str, conflict_id: str, actor: str, *, decision: str, winner: str | None = None,
                     rationale: str = "") -> dict:
    if not acl.policy(actor).arbiter:
        _audit(pid, None, "resolve_denied", actor, {"conflict_id": conflict_id})
        raise AccessDenied(f"{actor} is not an arbiter and may not resolve conflicts")
    if decision not in ("accept", "escalate", "dismiss"):
        raise Invalid("decision must be accept | escalate | dismiss")
    if not rationale:
        raise Invalid("a rationale is required to resolve a conflict")
    c = db.one("SELECT * FROM bb_conflicts WHERE conflict_id=? AND problem_id=?", (conflict_id, pid))
    if not c:
        raise NotFound(f"unknown conflict '{conflict_id}'")
    if c["status"] != "open":
        raise AgentError("CONFLICT_CLOSED", f"conflict {conflict_id} is already {c['status']}")
    lineages = db.loads(c["lineages"], [])
    if decision == "accept":
        win = db.one("SELECT lineage_id FROM bb_entries WHERE entry_id=? OR lineage_id=? LIMIT 1", (winner, winner)) \
            if winner else None
        if not win or win["lineage_id"] not in lineages:
            raise Invalid("winner must be one of the competing entries", {"lineages": lineages})
        for lin in lineages:
            h = db.one("SELECT * FROM bb_entries WHERE lineage_id=? ORDER BY version DESC LIMIT 1", (lin,))
            status = "accepted" if lin == win["lineage_id"] else "rejected"
            db.execute("UPDATE bb_entries SET status=?, status_reason=?, status_by=?, status_at=?, updated_at=? "
                       "WHERE entry_id=?", (status, f"{rationale} [conflict {conflict_id}]", actor, db.now(), db.now(),
                                            h["entry_id"]))
            _publish("bb.entry.status", {"problem_id": pid, "entry": _summary_of(dict(h, status=status)),
                                         "to": status, "by": actor}, actor)
    new_status = {"accept": "resolved", "escalate": "escalated", "dismiss": "dismissed"}[decision]
    res = {"decision": decision, "winner": winner, "rationale": rationale}
    db.execute("UPDATE bb_conflicts SET status=?, resolution=?, resolved_by=?, updated_at=? WHERE conflict_id=?",
               (new_status, db.dumps(res), actor, db.now(), conflict_id))
    _audit(pid, winner, "conflict_" + new_status, actor, res | {"conflict_id": conflict_id})
    _publish("bb.conflict.resolved", {"problem_id": pid, "conflict_id": conflict_id, "decision": new_status,
                                      "winner": winner, "by": actor}, actor)
    return next(x for x in conflicts(pid, actor, None) if x["conflict_id"] == conflict_id)


# ================================================================================================ claims
def claim(pid: str, key: str, actor: str) -> dict:
    """Activation claim (mutual exclusion): the first agent to claim `key` gets it; later claimers are told who holds it."""
    _check_domain(actor, _problem(pid))
    try:
        db.execute("INSERT INTO bb_claims(problem_id,claim_key,agent,created_at) VALUES (?,?,?,?)",
                   (pid, key[:200], actor, db.now()))
        _audit(pid, None, "claim", actor, {"key": key})
        return {"granted": True, "holder": actor, "key": key}
    except Exception as exc:
        if "UNIQUE" not in str(exc) and "constraint" not in str(exc).lower():
            raise
        holder = db.one("SELECT agent FROM bb_claims WHERE problem_id=? AND claim_key=?", (pid, key[:200]))
        _audit(pid, None, "claim_denied", actor, {"key": key, "holder": (holder or {}).get("agent")})
        return {"granted": False, "holder": (holder or {}).get("agent"), "key": key}


# ================================================================================================ status / snapshot
def problem_status(pid: str, actor: str) -> dict:
    p = _problem(pid)
    _check_domain(actor, p)
    rows = db.query("SELECT knowledge_type, topic, status, source_agent FROM bb_entries WHERE problem_id=? "
                    "AND status!='superseded'", (pid,))
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["knowledge_type"]] = counts.get(r["knowledge_type"], 0) + 1
    open_requests = [r["topic"] for r in rows if r["knowledge_type"] == "request" and r["status"] in ("open", "in_progress")]
    open_conflicts = db.one("SELECT COUNT(*) n FROM bb_conflicts WHERE problem_id=? AND status='open'", (pid,))["n"]
    versions = db.one("SELECT COUNT(*) n FROM bb_entries WHERE problem_id=? AND version>1", (pid,))["n"]
    pp = _problem_out(p)
    return {"problem_id": pid, "kind": p["kind"], "title": p.get("title"), "status": p["status"],
            "epoch": p.get("epoch") or 0, "cycles": p.get("cycles") or 0, "audience": p.get("audience"),
            "counts": counts, "topics": sorted({r["topic"] for r in rows}),
            "entry_count": len(rows), "revisions": versions, "open_requests": open_requests,
            "open_conflicts": open_conflicts, "contributors": sorted({r["source_agent"] for r in rows}),
            "completion": pp["completion"], "updated_at": p["updated_at"], "updated_iso": pp["updated_iso"]}


def audit_log(pid: str, limit: int = 2000) -> list[dict]:
    rows = db.query("SELECT * FROM bb_audit WHERE problem_id=? ORDER BY id LIMIT ?", (pid, limit))
    for r in rows:
        r["detail"] = db.loads(r["detail"], None)
        r["created_iso"] = iso(r["created_at"])
    return rows


def snapshot(pid: str, actor: str) -> dict:
    p = _problem(pid)
    _check_domain(actor, p)
    allr = read(pid, actor, include_history=True)
    entries = allr["entries"]
    heads = [e for e in entries if e["status"] != "superseded"]
    return {
        "problem": _problem_out(p),
        "status": problem_status(pid, actor),
        "entries": entries,
        "withheld": allr["withheld"],
        "hypotheses": [e for e in heads if e["knowledge_type"] == "hypothesis"],
        "solutions": [e for e in heads if e["knowledge_type"] == "solution"],
        "requests": [e for e in heads if e["knowledge_type"] == "request"],
        "conflicts": conflicts(pid, actor),
        "claims": db.query("SELECT * FROM bb_claims WHERE problem_id=? ORDER BY created_at", (pid,)),
        "audit": audit_log(pid) if acl.policy(actor).admin else [],
        "generated_at": time.time(),
    }
