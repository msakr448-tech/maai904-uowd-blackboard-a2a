"""SQLite persistence (WAL mode). One file holds the blackboard, users, tickets, mail, audit and metrics.

For a multi-node deployment swap this module for PostgreSQL (+pgvector) - all access goes through
`query`/`execute`, and the SQL is ANSI apart from `INSERT OR IGNORE`.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any, Iterable

from .config import settings

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,          -- student number (7 digits) or staff id
  uow_username TEXT,                      -- e.g. abc123
  email TEXT UNIQUE,                      -- abc123@uowmail.edu.au
  alt_email TEXT,                         -- recovery email given at enrolment
  full_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('student','staff','admin')),
  department TEXT,                        -- for staff: queue they work
  program TEXT,
  dob TEXT,
  password_hash TEXT NOT NULL,
  face_embedding TEXT,                    -- JSON list (registry photo template)
  photo_path TEXT,                        -- registry photo on file
  status TEXT DEFAULT 'active',
  created_at REAL
);
CREATE TABLE IF NOT EXISTS otp_codes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER, purpose TEXT, code_hash TEXT, expires_at REAL, attempts INTEGER DEFAULT 0,
  used INTEGER DEFAULT 0, verification_id TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS verifications (
  id TEXT PRIMARY KEY, user_id INTEGER, purpose TEXT, status TEXT, steps TEXT, score REAL,
  created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS reset_tokens (
  token TEXT PRIMARY KEY, user_id INTEGER, expires_at REAL, used INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tickets (
  id TEXT PRIMARY KEY, department TEXT, queue TEXT, status TEXT, priority TEXT, subject TEXT,
  description TEXT, fields TEXT, requester_user_id INTEGER, requester_name TEXT, requester_email TEXT,
  audience TEXT, problem_id TEXT, decision TEXT, assigned_to TEXT, sla_due REAL,
  created_at REAL, updated_at REAL, category TEXT DEFAULT 'enquiry'
);
CREATE TABLE IF NOT EXISTS ticket_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT, author TEXT, author_role TEXT, body TEXT,
  internal INTEGER DEFAULT 0, created_at REAL
);
CREATE TABLE IF NOT EXISTS live_presence(user_id INTEGER PRIMARY KEY, department TEXT, last_seen REAL);
CREATE TABLE IF NOT EXISTS live_sessions (
  id TEXT PRIMARY KEY, department TEXT NOT NULL, status TEXT NOT NULL,
  requester_user_id INTEGER, requester_name TEXT, requester_email TEXT,
  assigned_user_id INTEGER, ticket_id TEXT, subject TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS live_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, author_id INTEGER,
  author_name TEXT, role TEXT, body TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS knowledge_gaps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_redacted TEXT, audience TEXT, department TEXT,
  reason TEXT, problem_id TEXT, status TEXT DEFAULT 'open', resolution TEXT, created_at REAL, reviewed_at REAL
);
CREATE TABLE IF NOT EXISTS kb_overrides (
  id TEXT PRIMARY KEY, department TEXT, question TEXT, answer TEXT, audience TEXT, links TEXT,
  approved_by TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS human_reviews (
  id TEXT PRIMARY KEY, ticket_id TEXT NOT NULL, department TEXT NOT NULL,
  problem_id TEXT, draft TEXT NOT NULL, evidence TEXT NOT NULL,
  risk_level TEXT NOT NULL, reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', reviewer_id INTEGER,
  reviewed_text TEXT, decision_reason TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS governance_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, entity TEXT NOT NULL, entity_id TEXT NOT NULL,
  action TEXT NOT NULL, actor_id INTEGER, details TEXT, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kb_proposals (
  id TEXT PRIMARY KEY, department TEXT NOT NULL, question TEXT NOT NULL,
  answer TEXT NOT NULL, audience TEXT NOT NULL, source_ticket_id TEXT,
  author_id INTEGER NOT NULL, reviewer_id INTEGER, status TEXT NOT NULL DEFAULT 'pending',
  decision_reason TEXT, published_kb_id TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, problem_id TEXT, helpful INTEGER, comment TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS mail (
  id INTEGER PRIMARY KEY AUTOINCREMENT, to_addr TEXT, subject TEXT, body TEXT, html TEXT, created_at REAL, read INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS appointments (
  id TEXT PRIMARY KEY, user_id INTEGER, department TEXT, slot TEXT, reason TEXT, status TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS issued_documents (
  doc_id TEXT PRIMARY KEY, doc_type TEXT, holder_name TEXT, student_number TEXT, award TEXT,
  conferral_date TEXT, signature TEXT, status TEXT DEFAULT 'valid', created_at REAL
);

-- ===================== BLACKBOARD (owned by the Blackboard server) =====================
CREATE TABLE IF NOT EXISTS bb_problems (
  problem_id TEXT PRIMARY KEY, kind TEXT, status TEXT, owner_user_id INTEGER, audience TEXT,
  session_id TEXT, created_at REAL, updated_at REAL, cycles INTEGER DEFAULT 0, summary TEXT,
  title TEXT, epoch INTEGER DEFAULT 0, created_by TEXT, metadata TEXT, completion TEXT,
  version INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS bb_entries (
  entry_id TEXT PRIMARY KEY,      -- one row per VERSION of a contribution
  lineage_id TEXT,                -- stable id shared by every version of the same contribution
  problem_id TEXT NOT NULL,
  knowledge_type TEXT NOT NULL,   -- observation | hypothesis | knowledge | analysis | solution | request | control
  topic TEXT,                     -- finer label, e.g. "engagement", "dept_route", "answer_draft"
  source_agent TEXT NOT NULL,     -- provenance: AUTHENTICATED A2A caller, never a self-declared field
  data TEXT NOT NULL,             -- JSON payload
  confidence REAL,
  status TEXT DEFAULT 'active',   -- active|accepted|rejected|superseded|retracted (requests: open|fulfilled|cancelled)
  status_reason TEXT, status_by TEXT, status_at REAL,
  version INTEGER DEFAULT 1,      -- optimistic locking (content versions within a lineage)
  parent_id TEXT,                 -- previous version in the lineage (NULL for version 1)
  derived_from TEXT,              -- JSON list of entry ids this contribution is based on (evidence provenance)
  epoch INTEGER DEFAULT 0,        -- iteration of the problem-solving process that produced it
  sensitivity TEXT DEFAULT 'public',  -- public | restricted (read access control)
  context TEXT,                   -- JSON provenance context: a2a task/message ids, cycle, trigger, via
  claim_key TEXT, claim_value TEXT,   -- what the entry asserts (used for automatic conflict detection)
  content_hash TEXT,
  created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS ix_bb_entries_problem ON bb_entries(problem_id, knowledge_type);
CREATE TABLE IF NOT EXISTS bb_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, problem_id TEXT, entry_id TEXT, action TEXT, agent TEXT,
  detail TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS bb_conflicts (
  conflict_id TEXT PRIMARY KEY, problem_id TEXT NOT NULL, knowledge_type TEXT, claim_key TEXT,
  lineages TEXT NOT NULL,         -- JSON list of competing lineage ids (all versions stay visible)
  reason TEXT, status TEXT DEFAULT 'open',   -- open | resolved | converged | escalated | dismissed
  resolution TEXT, resolved_by TEXT, created_at REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS bb_claims (
  problem_id TEXT NOT NULL, claim_key TEXT NOT NULL, agent TEXT NOT NULL, created_at REAL,
  PRIMARY KEY (problem_id, claim_key)
);
-- ===================== A2A task tracking =====================
CREATE TABLE IF NOT EXISTS a2a_tasks (
  task_id TEXT PRIMARY KEY, context_id TEXT, agent TEXT, sender TEXT, action TEXT, state TEXT,
  blocking INTEGER, request TEXT, result TEXT, error TEXT, created_at REAL, updated_at REAL, duration_ms REAL
);
CREATE INDEX IF NOT EXISTS ix_a2a_tasks_context ON a2a_tasks(context_id);
-- ===================== Publish/Subscribe broker log =====================
CREATE TABLE IF NOT EXISTS ps_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT, topic TEXT, publisher TEXT, payload TEXT,
  problem_id TEXT, ts REAL
);
CREATE INDEX IF NOT EXISTS ix_ps_events_problem ON ps_events(problem_id);
-- ===================== BIOMETRIC SIGN-IN =====================
CREATE TABLE IF NOT EXISTS biometric_templates (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  engine TEXT NOT NULL,                   -- embedding model that produced the template (yunet+sface / fallback)
  template_enc TEXT NOT NULL,             -- Fernet-encrypted embedding; raw face images are not kept
  samples INTEGER, quality TEXT,          -- number of enrolment images averaged, quality report (JSON)
  consent_at REAL NOT NULL, consent_text TEXT,
  enrolled_by INTEGER, created_at REAL, updated_at REAL, expires_at REAL
);
CREATE TABLE IF NOT EXISTS auth_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, username TEXT, user_id INTEGER, method TEXT, success INTEGER,
  score REAL, threshold REAL, liveness INTEGER, engine TEXT, reason TEXT, ip TEXT
);
CREATE INDEX IF NOT EXISTS ix_auth_log_user ON auth_log(username, ts);
CREATE TABLE IF NOT EXISTS biometric_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor_id INTEGER, user_id INTEGER, action TEXT, note TEXT
);
-- ===================== DOCUMENT VERIFICATION DASHBOARD =====================
CREATE TABLE IF NOT EXISTS doc_submissions (
  id TEXT PRIMARY KEY, submitted_by INTEGER REFERENCES users(id), filename TEXT, mime TEXT, sha256 TEXT, pages INTEGER,
  metadata TEXT, problem_id TEXT, result TEXT, label TEXT, confidence REAL,
  status TEXT DEFAULT 'awaiting_review',  -- awaiting_review | approved | rejected | escalated
  decided_by INTEGER, decided_at REAL, created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS ix_doc_submissions_status ON doc_submissions(status, created_at);
CREATE TABLE IF NOT EXISTS doc_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, submission_id TEXT, ts REAL, actor_id INTEGER, actor_name TEXT, action TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS metrics_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, value REAL, labels TEXT, created_at REAL
);
"""


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            settings.db_path.parent.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(str(settings.db_path), check_same_thread=False, isolation_level=None)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA foreign_keys=ON")
            _migrate(_conn)
            _conn.executescript(SCHEMA)
        return _conn


# Columns added after the first release. Existing runtime databases are upgraded in place.
_MIGRATIONS = {
    "tickets": ["category TEXT DEFAULT 'enquiry'"],
    "bb_problems": ["title TEXT", "epoch INTEGER DEFAULT 0", "created_by TEXT", "metadata TEXT", "completion TEXT",
                    "version INTEGER DEFAULT 1"],
    "bb_entries": ["lineage_id TEXT", "status_reason TEXT", "status_by TEXT", "status_at REAL", "derived_from TEXT",
                   "epoch INTEGER DEFAULT 0", "sensitivity TEXT DEFAULT 'public'", "context TEXT", "claim_key TEXT",
                   "claim_value TEXT", "content_hash TEXT"],
}


def _migrate(c: sqlite3.Connection) -> None:
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
        if not have:
            continue  # fresh database: CREATE TABLE below creates the full schema
        for col in cols:
            if col.split()[0] not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
        if table == "bb_entries":
            c.execute("UPDATE bb_entries SET lineage_id=entry_id WHERE lineage_id IS NULL")


def execute(sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
    with _lock:
        return conn().execute(sql, tuple(params))


def query(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    with _lock:
        return [dict(r) for r in conn().execute(sql, tuple(params)).fetchall()]


def one(sql: str, params: Iterable[Any] = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


class transaction:
    """`with transaction():` - serialises writers and wraps statements in BEGIN IMMEDIATE/COMMIT."""

    def __enter__(self):
        _lock.acquire()
        conn().execute("BEGIN IMMEDIATE")
        return conn()

    def __exit__(self, exc_type, exc, tb):
        try:
            conn().execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            _lock.release()
        return False


def now() -> float:
    return time.time()


def dumps(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)


def loads(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


def metric(name: str, value: float = 1.0, **labels: Any) -> None:
    execute("INSERT INTO metrics_events(name,value,labels,created_at) VALUES (?,?,?,?)",
            (name, value, dumps(labels), now()))
