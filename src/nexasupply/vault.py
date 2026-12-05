"""Token vault.

Replaces sensitive values with opaque references. This is not LLM tokenization and not
anonymization. A token grants nothing by itself; resolving one needs an authorized internal
principal.

Demo setup: Fernet (AES-128-CBC + HMAC-SHA256) with a local key, stored in SQLite. Production
needs KMS/HSM keys, envelope encryption, a hardened vault and key rotation.
"""
from __future__ import annotations
import hashlib
import hmac
import secrets
import time
from cryptography.fernet import Fernet
from .audit import AuditLog
from .db import Database

KIND_PREFIX = {"case": "case_", "customer": "cust_", "contract": "ctr_", "product": "prod_",
               "proposal": "prop_", "evaluation": "eval_", "document": "doc_"}

# internal principals allowed to resolve each token kind (the agent is not one of them)
RESOLVE_POLICY = {
    "svc:trusted-api": {"case", "customer", "contract", "product", "proposal", "evaluation", "document"},
    "svc:execution": {"case", "customer", "contract", "product", "proposal", "evaluation", "document"},
}


class TokenError(Exception):
    pass


class TokenVault:
    def __init__(self, db: Database, audit: AuditLog, key: str, lookup_key: str, ttl_seconds: int):
        self.db, self.audit = db, audit
        self.fernet = Fernet(key.encode() if key else Fernet.generate_key())
        self.lookup_key = lookup_key.encode()
        self.ttl = ttl_seconds

    def _lookup(self, kind: str, tenant: str, case_id: str, value: str) -> str:
        # keyed HMAC, not a plain hash, so the index can't be brute-forced
        return hmac.new(self.lookup_key, f"{kind}|{tenant}|{case_id}|{value}".encode(), hashlib.sha256).hexdigest()

    def tokenize(self, kind: str, value: str, *, tenant: str, case_id: str) -> str:
        """Return a case-scoped opaque token (stable within a case, unlinkable across cases)."""
        lk = self._lookup(kind, tenant, case_id, value)
        row = self.db.one("SELECT token, revoked, expires_at FROM vault_tokens WHERE lookup_key=?", (lk,))
        now = time.time()
        if row and not row["revoked"] and row["expires_at"] > now:
            return row["token"]
        token = KIND_PREFIX[kind] + secrets.token_urlsafe(16)  # 128 bits from a CSPRNG
        if row:  # expired or revoked: replace mapping
            self.db.execute("DELETE FROM vault_tokens WHERE lookup_key=?", (lk,))
        self.db.execute(
            "INSERT INTO vault_tokens(token,kind,tenant,case_id,lookup_key,ciphertext,created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)",
            (token, kind, tenant, case_id, lk, self.fernet.encrypt(value.encode()), now, now + self.ttl))
        return token

    def resolve(self, token: str, *, principal: str, expected_kind: str, case_id: str | None, tenant: str) -> str:
        """Resolve a token. Authorized, case-bound and audited; fails closed."""
        allowed = RESOLVE_POLICY.get(principal, set())
        row = self.db.one("SELECT * FROM vault_tokens WHERE token=?", (token,))
        reason = None
        if expected_kind not in allowed:
            reason = "PRINCIPAL_NOT_AUTHORIZED"
        elif row is None:
            reason = "UNKNOWN_TOKEN"
        elif row["kind"] != expected_kind:
            reason = "KIND_MISMATCH"
        elif row["tenant"] != tenant:
            reason = "TENANT_MISMATCH"
        elif case_id is not None and row["case_id"] != case_id:
            reason = "CASE_MISMATCH"
        elif row["revoked"]:
            reason = "REVOKED"
        elif row["expires_at"] <= time.time():
            reason = "EXPIRED"
        if reason:
            self.audit.record(principal, "vault.resolve.denied", case_id, token_prefix=token[:5], reason=reason)
            raise TokenError(reason)
        self.audit.record(principal, "vault.resolve", row["case_id"], token_prefix=token[:5], kind=expected_kind)
        return self.fernet.decrypt(row["ciphertext"]).decode()

    def case_of(self, token: str) -> str | None:
        row = self.db.one("SELECT case_id, revoked, expires_at FROM vault_tokens WHERE token=?", (token,))
        if not row or row["revoked"] or row["expires_at"] <= time.time():
            return None
        return row["case_id"]

    def revoke_case(self, case_id: str, actor: str):
        self.db.execute("UPDATE vault_tokens SET revoked=1 WHERE case_id=?", (case_id,))
        self.audit.record(actor, "vault.revoke_case", case_id)
