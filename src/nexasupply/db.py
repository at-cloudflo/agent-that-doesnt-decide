"""SQLite storage for the demo. Use PostgreSQL with row-level security in production."""
from __future__ import annotations
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  case_id TEXT PRIMARY KEY, tenant TEXT NOT NULL, customer_id TEXT NOT NULL,
  original_request TEXT NOT NULL, structured_json TEXT NOT NULL, created_at REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'OPEN', evaluations_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vault_tokens (
  token TEXT PRIMARY KEY, kind TEXT NOT NULL, tenant TEXT NOT NULL, case_id TEXT NOT NULL,
  lookup_key TEXT NOT NULL, ciphertext BLOB NOT NULL, created_at REAL NOT NULL,
  expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_vault_lookup ON vault_tokens(lookup_key);
CREATE TABLE IF NOT EXISTS agent_sessions (
  session_hash TEXT PRIMARY KEY, agent_id TEXT NOT NULL, case_id TEXT NOT NULL,
  created_at REAL NOT NULL, expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS proposals (
  proposal_id TEXT NOT NULL, revision INTEGER NOT NULL, family_id TEXT NOT NULL,
  parent_proposal_id TEXT, case_id TEXT NOT NULL, state TEXT NOT NULL,
  content_json TEXT NOT NULL, config_hash TEXT NOT NULL, item_set_hash TEXT NOT NULL,
  integrity_hash TEXT NOT NULL, agent_id TEXT NOT NULL, agent_version TEXT NOT NULL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, latest_evaluation_id TEXT,
  PRIMARY KEY (proposal_id)
);
CREATE TABLE IF NOT EXISTS proposal_transitions (
  proposal_id TEXT NOT NULL, from_state TEXT, to_state TEXT NOT NULL, actor TEXT NOT NULL,
  reason TEXT, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluations (
  evaluation_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, case_id TEXT NOT NULL,
  decision_id TEXT NOT NULL, model_version TEXT NOT NULL, facts_version TEXT NOT NULL,
  internal_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
  proposal_id TEXT NOT NULL, level TEXT NOT NULL, approver TEXT NOT NULL,
  decision TEXT NOT NULL, comment TEXT, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
  document_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL, case_id TEXT NOT NULL,
  path TEXT NOT NULL, sha256 TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
  key TEXT NOT NULL, principal TEXT NOT NULL, request_hash TEXT NOT NULL,
  response_json TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (key, principal)
);
CREATE TABLE IF NOT EXISTS escalations (
  case_id TEXT NOT NULL, reason TEXT NOT NULL, raised_by TEXT NOT NULL, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT NOT NULL,
  event TEXT NOT NULL, case_id TEXT, detail_json TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_io_log (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, case_id TEXT, direction TEXT NOT NULL,
  endpoint TEXT NOT NULL, payload_json TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)

    def execute(self, sql: str, params: tuple = ()):
        with self.lock:
            return self.conn.execute(sql, params)

    def one(self, sql: str, params: tuple = ()):
        with self.lock:
            return self.conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple = ()):
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def tx(self):
        return _Tx(self)


class _Tx:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        self.db.conn.execute("BEGIN IMMEDIATE")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        finally:
            self.db.lock.release()
        return False
