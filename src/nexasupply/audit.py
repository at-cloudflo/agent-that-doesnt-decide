"""Append-only, hash-chained audit log.

Tamper-evident, not tamper-proof. In production, ship it to WORM storage or a SIEM.
"""
from __future__ import annotations
import hashlib
import json
import time
from .db import Database


class AuditLog:
    def __init__(self, db: Database):
        self.db = db

    def record(self, actor: str, event: str, case_id: str | None = None, **detail) -> str:
        body = json.dumps(detail, sort_keys=True, default=str)
        with self.db.lock:
            row = self.db.one("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1")
            prev = row["hash"] if row else "GENESIS"
            at = time.time()
            h = hashlib.sha256(f"{prev}|{at}|{actor}|{event}|{case_id}|{body}".encode()).hexdigest()
            self.db.execute("INSERT INTO audit_log(at,actor,event,case_id,detail_json,prev_hash,hash) VALUES(?,?,?,?,?,?,?)",
                            (at, actor, event, case_id, body, prev, h))
            return h

    def verify_chain(self) -> bool:
        prev = "GENESIS"
        for r in self.db.all("SELECT * FROM audit_log ORDER BY seq"):
            expect = hashlib.sha256(f"{prev}|{r['at']}|{r['actor']}|{r['event']}|{r['case_id']}|{r['detail_json']}".encode()).hexdigest()
            if r["prev_hash"] != prev or r["hash"] != expect:
                return False
            prev = r["hash"]
        return True

    def events(self, case_id: str | None = None):
        if case_id:
            return [dict(r) for r in self.db.all("SELECT * FROM audit_log WHERE case_id=? ORDER BY seq", (case_id,))]
        return [dict(r) for r in self.db.all("SELECT * FROM audit_log ORDER BY seq")]
