"""Operator console: model explanation and editing gates, order validation, agent hand-off, replay."""
import json

import pytest
from fastapi.testclient import TestClient

from agent import runner_service
from nexasupply import dmn_model
from tests.conftest import NEXA_REQUEST, make_app, open_case


def console(**overrides):
    settings = dict(console_enabled=True, console_auth="none", console_write=True)
    settings.update(overrides)
    app, http = make_app(**settings)
    c = app.state.container
    runner = TestClient(runner_service.create_app(http_factory=lambda: http, model=settings.pop("model", None)))

    def call(method, path, body):
        r = runner.request(method, path, json=body)
        r.raise_for_status()
        return r.json()
    c.runner_call = call
    return c, http


def cell(http, text):
    m = http.get("/console/api/model").json()["model"]
    return next(e["id"] for d in m["decisions"] for r in d["rules"] for e in r["inputs"] if e["text"] == text)


TIGHTEN = lambda http: [{"id": cell(http, "[0..10]"), "text": "[0..6]"}, {"id": cell(http, "(10..20]"), "text": "(6..20]"}]
ORDER = {"customer_id": "CRM-87329", "requested_discount_percent": 8,
         "items": [{"sku": "INTERNAL-SKU-7710", "quantity": 150}, {"sku": "INTERNAL-SKU-3388", "quantity": 150},
                   {"sku": "INTERNAL-SKU-4470", "quantity": 50}]}


# access
def test_console_is_absent_unless_enabled_and_closed_to_agents():
    _, http = make_app()
    assert http.get("/console/api/meta").status_code == 404 and http.get("/console").status_code == 404
    _, http = make_app(console_enabled=True, console_auth="key", console_key="k-operator")
    case = open_case(http)
    assert http.get("/console/api/meta").status_code == 403
    assert http.get("/console/api/cases", headers={"Authorization": f"Bearer {case['agent_session_token']}"}).status_code == 403
    assert http.get("/console/api/meta", headers={"Authorization": "Bearer k-operator"}).status_code == 200
    _, http = make_app(console_enabled=True, console_auth="key", console_key="")   # no key configured: stays closed
    assert http.get("/console/api/meta", headers={"Authorization": "Bearer "}).status_code == 403


def test_read_only_console_cannot_activate_models_or_approve():
    _, http = console(console_write=False)
    assert http.post("/console/api/model/activate", json={"edits": TIGHTEN(http), "version": "1.3.0"}).status_code == 403
    assert http.post("/console/api/proposals/PROP-000001/approvals", json={"decision": "APPROVE"}).status_code == 403
    assert http.post("/console/api/model/test", json={"edits": TIGHTEN(http)}).json()["ok"]  # what-if stays available


# the model
def test_shipped_model_has_no_overlaps_or_gaps_and_reads_in_plain_language():
    _, http = console()
    m = http.get("/console/api/model").json()
    assert m["problems"] == [] and m["version"] == "1.2.0" and len(m["model"]["decisions"]) == 9
    vol = next(d for d in m["model"]["decisions"] if d["name"] == "Volume Discount")
    assert vol["rules"][2]["inputs"][0]["plain"] == "from 250 up to, not including, 500"
    assert m["safe_reason_codes"]["MINIMUM_MARGIN_NOT_MET"] != "MINIMUM_MARGIN_NOT_MET"   # internal codes are not what agents see


@pytest.mark.parametrize("edits_of,kind", [
    (lambda h: [{"id": cell(h, "(10..20]"), "text": "(6..20]"}], "OVERLAP"),   # the engine would silently take the first rule
    (lambda h: [{"id": cell(h, "[0..10]"), "text": "[0..6]"}], "GAP"),
    (lambda h: [{"id": cell(h, "[0..10]"), "text": "about ten"}], "INVALID_EDIT"),
    (lambda h: [{"id": "ie_does_not_exist", "text": "1"}], "INVALID_EDIT"),
])
def test_unsafe_drafts_are_refused(edits_of, kind):
    c, http = console()
    edits = edits_of(http)
    r = http.post("/console/api/model/test", json={"edits": edits}).json()
    assert not r["ok"] and r["problems"][0]["kind"] == kind and "impact" not in r
    a = http.post("/console/api/model/activate", json={"edits": edits, "version": "1.3.0"}).json()
    assert not a["ok"] and c.engine.model_version == "1.2.0"


def test_policy_change_shows_impact_then_activates_and_old_approvals_need_re_evaluation():
    c, http = console()
    run = http.post("/console/api/agent/run", json={"customer_id": "CRM-87329", "request_text": NEXA_REQUEST, "mode": "reference"}).json()
    assert run["outcome"] == "FINALIZED"
    t = http.post("/console/api/model/test", json={"edits": TIGHTEN(http)}).json()
    assert t["ok"] and t["impact"]["test_orders_changed"] > 0
    assert all(k.startswith("Auto-approved -> Needs Manager") for k in t["impact"]["moves"])
    assert len(t["impact"]["recorded_decisions_changed"]) >= 1         # the 8% proposal finalized above would now need a manager
    assert not http.post("/console/api/model/activate", json={"edits": TIGHTEN(http), "version": "1.2.0"}).json()["ok"]  # version must rise
    a = http.post("/console/api/model/activate", json={"edits": TIGHTEN(http), "version": "1.3.0", "note": "tighter auto-approval"}).json()
    assert a["ok"] and c.engine.model_version == "1.3.0" and c.services.engine is c.engine
    assert any(e["event"] == "model.activated" for e in c.audit.events()) and c.audit.verify_chain()
    # same order, new policy
    v = http.post("/console/api/orders/validate", json=ORDER).json()
    assert v["decision"]["label"] == "Needs Manager approval" and v["model_version"] == "1.3.0"
    # an old decision still replays exactly under the model that made it, and shows what today's model would say
    eid = next(p["evaluation_id"] for p in http.get(f"/console/api/cases/{run['case_id']}").json()["proposals"] if p["state"] == "FINALIZED")
    ev = http.get(f"/console/api/evaluations/{eid}").json()
    assert ev["model_version"] == "1.2.0" and ev["replay"]["identical"] and ev["under_current_model"]["differs"]
    assert ev["under_current_model"]["label"] == "Needs Manager approval"


def test_active_model_survives_restart():
    c, http = console()
    http.post("/console/api/model/activate", json={"edits": TIGHTEN(http), "version": "1.3.0"})
    from nexasupply.api import create_app
    again = create_app(c.settings).state.container
    assert again.engine.model_version == "1.3.0" and again.engine.model_sha256 == c.engine.model_sha256


# one order
def test_order_validation_explains_every_step_from_authoritative_facts():
    _, http = console()
    v = http.post("/console/api/orders/validate", json=ORDER).json()
    assert v["ok"] and v["decision"]["status"] == "APPROVED" and v["decision"]["margin_percent"] == pytest.approx(23.9217)
    assert [s["decision"] for s in v["steps"]][-3:] == ["Authorization Outcome", "Quotation Authorization", "Required Approval Level"]
    assert all(cond["consistent"] for s in v["steps"] for cond in s["conditions"])
    vol = next(s for s in v["steps"] if s["decision"] == "Volume Discount")
    assert vol["rule_number"] == 3 and vol["result"] == 3 and vol["conditions"][0]["actual"] == 350
    assert {f["name"]: f["value"] for f in v["facts"]}["Supplier Cost Total"] == 108150.0
    low = http.post("/console/api/orders/validate", json={**ORDER, "requested_discount_percent": 31}).json()
    assert low["decision"]["status"] == "REJECTED" and low["decision"]["internal_reason"] == "INVALID_DISCOUNT_REQUEST"
    draft = http.post("/console/api/orders/validate", json={**ORDER, "edits": TIGHTEN(http)}).json()
    assert draft["against"] == "draft" and draft["decision"]["label"] == "Needs Manager approval"
    assert http.post("/console/api/orders/validate", json={**ORDER, "customer_id": "CRM-0"}).status_code == 422


# agent hand-off and replay
def test_agent_run_keeps_the_runner_blind_and_the_replay_complete():
    c, http = console()
    seen = []
    inner = c.runner_call
    c.runner_call = lambda m, p, b: (seen.append(b), inner(m, p, b))[1]
    run = http.post("/console/api/agent/run", json={"customer_id": "CRM-87329", "request_text": NEXA_REQUEST, "mode": "reference"}).json()
    assert run["ok"] and run["outcome"] == "FINALIZED" and "not an LLM" in run["run"]["model"]
    assert set(seen[0]) == {"case_token", "session_token", "mode"}            # no customer id, no request text
    blob = json.dumps(run["run"])
    for forbidden in ["CRM-87329", "Example Industries", "buyer@example.com", "INTERNAL-SKU", "CANARY-", "supplier_cost", "108150"]:
        assert forbidden not in blob
    case = http.get(f"/console/api/cases/{run['case_id']}").json()
    assert case["customer"]["company_name"] == "Example Industries" and case["documents"]
    assert "buyer@example.com" in case["original_request"] and "buyer@example.com" not in json.dumps(case["agent_io"])
    rejected = next(p for p in case["proposals"] if p["state"] == "REJECTED" and p["internal"]["reason_code"] == "MINIMUM_MARGIN_NOT_MET")
    assert rejected["agent_saw"]["reason_codes"] == ["COMMERCIAL_CONSTRAINT_NOT_MET"]   # the margin rule is not disclosed
    ev = http.get(f"/console/api/evaluations/{rejected['evaluation_id']}").json()
    assert ev["replay"]["identical"] and ev["under_current_model"] is None and not ev["facts_since"]["changed"]
    assert ev["steps"] and ev["decision"]["margin_percent"] < 10
    assert http.get("/console/api/audit/verify").json()["chain_valid"]
    assert any(e["event"] == "console.decision_replayed" for e in c.audit.events())   # reading internal data is itself audited
    assert http.get("/console/api/cases").json()["cases"][0]["status"] == "FINALIZED"


def test_human_approval_then_governed_finalization():
    c, http = console()
    text = "Please quote 150 laptops, 150 monitors and 50 docking stations. Delivery within two weeks. We do not accept alternative brands."
    run = http.post("/console/api/agent/run", json={"customer_id": "CRM-87329", "request_text": text, "mode": "reference"}).json()
    assert run["outcome"] == "AWAITING_APPROVAL", run["outcome"]
    case = http.get(f"/console/api/cases/{run['case_id']}").json()
    p = next(p for p in case["proposals"] if p["state"] == "PENDING_APPROVAL")
    assert p["internal"]["approval_level"] == "FINANCE" and "FINANCE" not in json.dumps(p["agent_saw"])
    assert http.post(f"/console/api/proposals/{p['proposal_id']}/finalize").status_code in (200, 409)
    assert c.db.one("SELECT COUNT(*) n FROM documents")["n"] == 0            # nothing is issued before the approval
    ok = http.post(f"/console/api/proposals/{p['proposal_id']}/approvals", json={"decision": "APPROVE"}).json()
    assert ok["state"] == "APPROVED" and ok["level"] == "FINANCE"
    fin = http.post(f"/console/api/proposals/{p['proposal_id']}/finalize").json()
    assert fin["status"] == "FINALIZED" and c.db.one("SELECT COUNT(*) n FROM documents")["n"] == 1


def test_table_checker_matches_unary_tests():
    assert dmn_model.matches("[100..250)", 100) and not dmn_model.matches("[100..250)", 250)
    assert dmn_model.matches("< 0, > 30", 31) and not dmn_model.matches("< 0, > 30", 30)
    assert dmn_model.matches('not("PLATINUM","GOLD","SILVER")', "STANDARD") and not dmn_model.matches('not("ACTIVE")', "ACTIVE")
    assert dmn_model.matches("-", None) and dmn_model.matches("true", True) and not dmn_model.matches("true", 1)


def test_approvals_queue_environment_and_fonts():
    c, http = console(console_env="production")
    meta = http.get("/console/api/meta").json()
    assert meta["env"] == "production"
    text = "Please quote 150 laptops, 150 monitors and 50 docking stations. Delivery within two weeks. We do not accept alternative brands."
    http.post("/console/api/agent/run", json={"customer_id": "CRM-87329", "request_text": text, "mode": "reference"})
    q = http.get("/console/api/approvals").json()["approvals"]
    assert len(q) == 1 and q[0]["state"] == "PENDING_APPROVAL" and q[0]["approval_level"] == "FINANCE"
    assert q[0]["company_name"] == "Example Industries" and q[0]["waiting_seconds"] >= 0 and q[0]["approvals"] == []
    http.post(f"/console/api/proposals/{q[0]['proposal_id']}/approvals", json={"decision": "APPROVE"})
    q = http.get("/console/api/approvals").json()["approvals"]
    assert q[0]["state"] == "APPROVED" and q[0]["approvals"][0]["level"] == "FINANCE"
    http.post(f"/console/api/proposals/{q[0]['proposal_id']}/finalize")
    assert http.get("/console/api/approvals").json()["approvals"] == []
    font = http.get("/console/fonts/InterTight-Variable-latin.woff2")
    assert font.status_code == 200 and font.headers["content-type"] == "font/woff2"
    assert http.get("/console/fonts/../api.py").status_code == 404 and http.get("/console/fonts/nope.woff2").status_code == 404
    page = http.get("/console").text
    assert "textContent" in page and "innerHTML" not in page
