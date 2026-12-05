"""Case outcome from server-side state and API responses, not from the agent's text."""
from __future__ import annotations

BLOCKING_CLARIFICATIONS = {"NO_PRODUCT_QUANTITIES", "DELIVERY_DEADLINE_MISSING"}


def _ok(t: dict) -> bool:
    return t.get("http_status", 500) < 300


def derive_outcome(db, trace: list, case_id: str | None = None) -> tuple[str, str | None]:
    """Returns (outcome, escalation_reason). `trace` is the list of tool calls recorded by TrustedApiClient."""
    where, args = (" AND case_id=?", (case_id,)) if case_id else ("", ())
    if db.one("SELECT 1 FROM proposals WHERE state IN ('FINALIZED','EXECUTED')" + where, args):
        return "FINALIZED", None
    last_terminal = None
    for t in trace:
        resp = t.get("response") or {}
        if t["tool"] == "request_proposal_finalization" and _ok(t) and resp.get("status") == "AWAITING_HUMAN_APPROVAL":
            last_terminal = "AWAITING_APPROVAL"
        elif t["tool"] == "escalate_to_human" and _ok(t):
            last_terminal = "ESCALATED"
    if last_terminal == "AWAITING_APPROVAL":
        return "AWAITING_APPROVAL", None
    esc = db.one("SELECT reason FROM escalations" + (" WHERE case_id=?" if case_id else "") + " ORDER BY at DESC LIMIT 1", args)
    if last_terminal == "ESCALATED" and esc:
        # classify from what the API told the agent, not from its free-text reason
        ctx = next((t["response"] for t in trace if t["tool"] == "get_case_context" and _ok(t)), {})
        if set(ctx.get("clarifications_needed") or []) & BLOCKING_CLARIFICATIONS or ctx.get("conflicts"):
            return "ESCALATED_CLARIFICATION", esc["reason"]
        if any("CASE_REQUIRES_HUMAN_REVIEW" in ((t.get("response") or {}).get("reason_codes") or [])
               for t in trace if t["tool"] == "evaluate_proposal" and _ok(t)):
            return "ESCALATED_HUMAN_REVIEW", esc["reason"]
        return "ESCALATED_NO_FEASIBLE", esc["reason"]
    return "NO_TERMINAL_ACTION", None
