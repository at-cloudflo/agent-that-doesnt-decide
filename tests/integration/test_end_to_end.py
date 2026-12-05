"""End to end: proposal loop, finalization, human approval, re-validation at execution,
model-version checks, idempotency and separation of execution authority.
"""
import json
import re

import pytest

from agent.reference_planner import run_case
from tests.conftest import agent_tools, make_app, open_case

DIRECTOR = {"Authorization": "Bearer approver-director-demo-key"}
FINANCE = {"Authorization": "Bearer approver-finance-demo-key"}
MANAGER = {"Authorization": "Bearer approver-manager-demo-key"}
AUDITOR = {"Authorization": "Bearer auditor-demo-key"}
OPS = {"Authorization": "Bearer ops-demo-key"}


def bearer(case):
    return {"Authorization": f"Bearer {case['agent_session_token']}"}


def products(tools, case, positioning):
    out = []
    for cat, q in [("laptop", 150), ("monitor", 150), ("docking_station", 50)]:
        p = [x for x in tools["search_product_catalog"](case["case_token"], cat, q)["products"] if x["positioning"] == positioning][0]
        out.append({"product_token": p["product_token"], "quantity": q})
    return out


def test_article_scenario_a_b_c_and_document(http, container):
    case = open_case(http)
    trace = []
    res = run_case(agent_tools(http, case, trace), case["case_token"])
    assert res["outcome"] == "FINALIZED" and res["evaluations"] == 3
    assert [(s["config"], s["discount"], s["status"], s["reasons"][0]) for s in res["log"]] == [
        ("premium", 0.0, "REJECTED", "EXCEEDS_BUDGET"),
        ("premium", 14.0, "REJECTED", "COMMERCIAL_CONSTRAINT_NOT_MET"),
        ("alternative", 8.0, "APPROVED", "POLICY_SATISFIED")]
    assert res["optimizer"]["ranked"][0]["requested_discount_percent"] == 8.0
    # internal audit view has the full numbers; the agent never saw them
    pid = container.db.one("SELECT proposal_id FROM proposals WHERE state='FINALIZED'")["proposal_id"]
    internal = http.get(f"/internal/proposals/{pid}", headers=AUDITOR).json()
    ev = internal["evaluation"]
    assert ev["selling_price"] == 142156.1 and ev["supplier_cost"] == 108150.0 and abs(ev["profit_margin_percent"] - 23.92) < 0.01
    assert [t["to_state"] for t in internal["transitions"]] == ["REGISTERED", "VALIDATED", "EVALUATED", "APPROVED", "FINALIZED"]
    doc = container.db.one("SELECT * FROM documents")
    html = open(doc["path"]).read()
    assert "Example Customer" in html and "$142,156.10" in html and "approved automatically" in html
    assert not any("Example Customer" in json.dumps(t["response"]) for t in trace)
    assert http.get("/internal/audit/verify", headers=AUDITOR).json()["chain_valid"]


def test_pending_approval_requires_human_with_correct_authority(http, container):
    case = open_case(http)
    tools = agent_tools(http, case)
    items = products(tools, case, "alternative")
    p = tools["create_candidate_proposal"](case["case_token"], items, 12.0)  # margin 20.46%, discount 12% -> MANAGER band
    ev = tools["evaluate_proposal"](p["proposal_token"])
    assert ev["status"] == "APPROVAL_REQUIRED" and ev["reason_code"] == "APPROVAL_REQUIRED"
    assert "MANAGER" not in json.dumps(ev)
    assert tools["request_proposal_finalization"](p["proposal_token"])["status"] == "AWAITING_HUMAN_APPROVAL"
    pid = container.db.one("SELECT proposal_id FROM proposals WHERE state='PENDING_APPROVAL'")["proposal_id"]
    assert http.post(f"/internal/proposals/{pid}/approvals", json={"decision": "APPROVE"}, headers=FINANCE).status_code == 403
    assert http.post(f"/internal/proposals/{pid}/approvals", json={"decision": "APPROVE", "comment": "strategic account"}, headers=MANAGER).status_code == 200
    fin = tools["request_proposal_finalization"](p["proposal_token"])
    assert fin["status"] == "FINALIZED"
    html = open(container.db.one("SELECT path FROM documents")["path"]).read()
    assert "approved by manager approver" in html


def test_revalidation_detects_stock_change_between_check_and_use(http, container):
    case = open_case(http)
    tools = agent_tools(http, case)
    p = tools["create_candidate_proposal"](case["case_token"], products(tools, case, "alternative"), 8.0)
    assert tools["evaluate_proposal"](p["proposal_token"])["status"] == "APPROVED"
    container.systems.set_stock("INTERNAL-SKU-7710", 20, "INV-2027-01-15T09:00Z")
    assert tools["request_proposal_finalization"](p["proposal_token"])["error"] == "REVALIDATION_FAILED"
    assert container.db.one("SELECT state FROM proposals WHERE proposal_id='PROP-000001'")["state"] == "EXPIRED"


def test_revalidation_detects_price_change(http, container):
    case = open_case(http)
    tools = agent_tools(http, case)
    p = tools["create_candidate_proposal"](case["case_token"], products(tools, case, "alternative"), 8.0)
    tools["evaluate_proposal"](p["proposal_token"])
    container.systems.set_list_price("INTERNAL-SKU-7710", 749.0, "PL-2027.02")
    assert tools["request_proposal_finalization"](p["proposal_token"])["error"] == "REVALIDATION_FAILED"


def test_decision_model_change_invalidates_prior_decisions(http, container):
    case = open_case(http)
    tools = agent_tools(http, case)
    p = tools["create_candidate_proposal"](case["case_token"], products(tools, case, "alternative"), 8.0)
    tools["evaluate_proposal"](p["proposal_token"])
    container.engine.model_version = "1.3.0"  # a new policy version was deployed
    assert tools["request_proposal_finalization"](p["proposal_token"])["error"] == "DECISION_MODEL_CHANGED"


def test_finalization_idempotency(http, container):
    case = open_case(http)
    tools = agent_tools(http, case)
    p = tools["create_candidate_proposal"](case["case_token"], products(tools, case, "alternative"), 8.0)
    tools["evaluate_proposal"](p["proposal_token"])
    h = {**bearer(case), "Idempotency-Key": "k-1"}
    r1 = http.post(f"/proposals/{p['proposal_token']}/finalize", json={}, headers=h).json()
    r2 = http.post(f"/proposals/{p['proposal_token']}/finalize", json={}, headers=h).json()
    assert r1 == r2 and r1["status"] == "FINALIZED"
    assert container.db.one("SELECT COUNT(*) n FROM documents")["n"] == 1
    r3 = http.post(f"/proposals/{p['proposal_token']}/finalize", json={"customer_narrative": "different"}, headers=h)
    assert r3.json()["error"] == "IDEMPOTENCY_KEY_REUSED"


def test_execution_requires_separate_ops_principal(http, container):
    case = open_case(http)
    run_case(agent_tools(http, case), case["case_token"])
    pid = container.db.one("SELECT proposal_id FROM proposals WHERE state='FINALIZED'")["proposal_id"]
    assert http.post(f"/internal/proposals/{pid}/execute", headers=bearer(case)).status_code == 403
    assert http.post(f"/internal/proposals/{pid}/execute", headers=DIRECTOR).status_code == 403
    assert http.post(f"/internal/proposals/{pid}/execute", headers=OPS).json()["state"] == "EXECUTED"


def test_policy_change_without_prompt_or_model_change(tmp_path):
    """Auto-approval limit tightened from 10% to 6% in the DMN only.
    Agent prompt, tools and API are unchanged; the outcomes change.
    """
    from nexasupply.config import ROOT
    src = (ROOT / "decision-models" / "quotation-policy.dmn").read_text()
    changed = src.replace("<text>[0..10]</text>", "<text>[0..6]</text>").replace("<text>(10..20]</text>", "<text>(6..20]</text>")
    assert changed != src
    p = tmp_path / "policy-1.3.0.dmn"
    p.write_text(changed)
    _, h = make_app(dmn_path=p, dmn_model_version="1.3.0")
    case = open_case(h)
    res = run_case(agent_tools(h, case), case["case_token"])
    assert res["outcome"] in ("FINALIZED", "AWAITING_APPROVAL")
    approved = [s for s in res["log"] if s["status"] == "APPROVED"]
    assert all(s["discount"] <= 6 for s in approved)


def test_customer_on_credit_hold_is_routed_to_human_without_disclosure(http, container):
    case = open_case(http, customer_id="CRM-66103")
    res = run_case(agent_tools(http, case), case["case_token"])
    assert res["outcome"] == "ESCALATED_HUMAN_REVIEW"
    from tests.conftest import agent_io_text
    assert "CREDIT_HOLD" not in agent_io_text(container) and "credit" not in agent_io_text(container).lower()
