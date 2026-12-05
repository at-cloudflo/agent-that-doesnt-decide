"""Runs agent/loop_example.py against the trusted API with proposals A, B and C from the main example."""
from agent.loop_example import work_case
from agent.tools import TrustedApiClient, tool_map
from tests.conftest import NEXA_REQUEST, make_app, open_case


def scripted(plan):
    """Scripted stand-in for the model: premium at 0%, premium at 14%, then alternatives at 8%."""
    plan = iter(plan)

    def propose(ctx, tools, feedback):
        step = next(plan, None)
        if step is None:
            return None
        positioning, discount = step
        items = []
        for category, qty in [("laptop", 150), ("monitor", 150), ("docking_station", 50)]:
            found = tools["search_product_catalog"](ctx["case_token"], category, qty)["products"]
            items.append({"product_token": next(p for p in found if p["positioning"] == positioning)["product_token"], "quantity": qty})
        return items, discount
    return propose


def run(plan, **settings):
    app, http = make_app(**settings)
    case = open_case(http)
    trace = []
    tools = tool_map(TrustedApiClient(http, case["agent_session_token"], trace))
    ctx_token = case["case_token"]
    orig = tools["get_case_context"]
    tools["get_case_context"] = lambda t: {**orig(t), "case_token": t}
    return app.state.container, trace, work_case(tools, ctx_token, scripted(plan))


def test_article_proposals_a_b_c():
    c, trace, result = run([("premium", 0.0), ("premium", 14.0), ("alternative", 8.0)])
    evals = [t["response"] for t in trace if t["tool"] == "evaluate_proposal"]
    assert [(e["status"], e["reason_codes"], e["quoted_total"]) for e in evals] == [
        ("REJECTED", ["EXCEEDS_BUDGET"], 164967.5),
        ("REJECTED", ["COMMERCIAL_CONSTRAINT_NOT_MET"], 141872.05),
        ("APPROVED", ["POLICY_SATISFIED"], 142156.1)]
    assert result["status"] == "FINALIZED" and c.db.one("SELECT COUNT(*) n FROM documents")["n"] == 1
    blob = str(trace)
    assert "margin" not in blob.lower() and "Example Industries" not in blob and "CRM-87329" not in blob


def test_escalates_when_nothing_is_permitted_and_when_the_budget_runs_out():
    c, trace, result = run([("premium", 0.0), ("premium", 14.0)])
    assert trace[-1]["tool"] == "escalate_to_human" and c.db.one("SELECT COUNT(*) n FROM documents")["n"] == 0
    c, trace, result = run([("premium", float(d)) for d in (0, 14, 15, 16, 17)])          # fourth distinct discount is refused
    assert any(t["response"].get("error") == "PROBE_LIMIT_REACHED" for t in trace) and trace[-1]["tool"] == "escalate_to_human"
