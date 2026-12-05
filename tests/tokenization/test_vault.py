"""Token vault: random tokens, encryption at rest, case scoping, authorization, expiry, revocation, audit."""
import re
import time

import pytest

from nexasupply.audit import AuditLog
from nexasupply.db import Database
from nexasupply.vault import TokenError, TokenVault


@pytest.fixture
def vault():
    db = Database(":memory:")
    return TokenVault(db, AuditLog(db), key="", lookup_key="k", ttl_seconds=3600), db


def test_tokens_are_opaque_random_and_case_scoped(vault):
    v, _ = vault
    t1 = v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")
    t2 = v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-2")
    assert t1 == v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")  # stable within a case
    assert t1 != t2  # unlinkable across cases
    assert re.fullmatch(r"cust_[A-Za-z0-9_-]{22}", t1)  # 128-bit urlsafe
    assert "87329" not in t1


def test_mapping_encrypted_at_rest_and_lookup_is_keyed(vault):
    v, db = vault
    v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")
    row = db.one("SELECT * FROM vault_tokens")
    assert b"CRM-87329" not in row["ciphertext"]
    import hashlib
    assert row["lookup_key"] != hashlib.sha256(b"CRM-87329").hexdigest()


def test_resolution_requires_authorized_principal(vault):
    v, _ = vault
    t = v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")
    assert v.resolve(t, principal="svc:execution", expected_kind="customer", case_id="CASE-1", tenant="t") == "CRM-87329"
    for principal in ["agent:nexasupply-quotation", "anonymous", "svc:unknown"]:
        with pytest.raises(TokenError):
            v.resolve(t, principal=principal, expected_kind="customer", case_id="CASE-1", tenant="t")


@pytest.mark.parametrize("kwargs,reason", [({"case_id": "CASE-2"}, "CASE_MISMATCH"), ({"tenant": "other"}, "TENANT_MISMATCH"),
                                          ({"expected_kind": "proposal"}, "KIND_MISMATCH")])
def test_resolution_is_bound_to_case_tenant_kind(vault, kwargs, reason):
    v, _ = vault
    t = v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")
    args = {"principal": "svc:execution", "expected_kind": "customer", "case_id": "CASE-1", "tenant": "t", **kwargs}
    with pytest.raises(TokenError, match=reason):
        v.resolve(t, **args)


def test_revocation_and_expiry(vault):
    v, db = vault
    t = v.tokenize("case", "CASE-1", tenant="t", case_id="CASE-1")
    v.revoke_case("CASE-1", "test")
    with pytest.raises(TokenError, match="REVOKED"):
        v.resolve(t, principal="svc:execution", expected_kind="case", case_id="CASE-1", tenant="t")
    t2 = v.tokenize("customer", "CRM-1", tenant="t", case_id="CASE-9")
    db.execute("UPDATE vault_tokens SET expires_at=? WHERE token=?", (time.time() - 1, t2))
    with pytest.raises(TokenError, match="EXPIRED"):
        v.resolve(t2, principal="svc:execution", expected_kind="customer", case_id="CASE-9", tenant="t")


def test_every_resolution_is_audited(vault):
    v, db = vault
    t = v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")
    v.resolve(t, principal="svc:execution", expected_kind="customer", case_id="CASE-1", tenant="t")
    with pytest.raises(TokenError):
        v.resolve(t, principal="agent:x", expected_kind="customer", case_id="CASE-1", tenant="t")
    events = [r["event"] for r in db.all("SELECT event FROM audit_log")]
    assert events == ["vault.resolve", "vault.resolve.denied"]
    assert AuditLog(db).verify_chain()


def test_audit_chain_detects_tampering(vault):
    v, db = vault
    t = v.tokenize("customer", "CRM-87329", tenant="t", case_id="CASE-1")
    v.resolve(t, principal="svc:execution", expected_kind="customer", case_id="CASE-1", tenant="t")
    v.resolve(t, principal="svc:execution", expected_kind="customer", case_id="CASE-1", tenant="t")
    db.execute("UPDATE audit_log SET detail_json='{}' WHERE seq=1")
    assert not AuditLog(db).verify_chain()


def test_preprocessing_redacts_known_entities_and_pii():
    from nexasupply.preprocessing import preprocess
    r = preprocess("Hi, I'm Example Customer from Example Industries (buyer@example.com, +1-555-0100, tax CANARY-TAX-87329). "
                   "Need 10 laptops within 5 days.", ["Example Customer", "Example Industries", "buyer@example.com", "CANARY-TAX-87329"])
    for s in ["Example Customer", "Example Industries", "buyer@example.com", "555-0100", "CANARY-TAX"]:
        assert s not in r.redacted_text
    assert r.extraction.requirements == {"laptops": 10} and r.extraction.delivery_days == 5
