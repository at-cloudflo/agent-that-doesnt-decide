"""Agent tools. Each one wraps a single agent-facing endpoint of the trusted API.

The agent only has a session token for its own case. There are no tools to read customer
records, resolve tokens, see costs or margins, change the policy, approve, or execute.
"""
from __future__ import annotations
import time
import uuid
from typing import Any


class TrustedApiClient:
    """Works with httpx.Client(base_url=...) or fastapi.testclient.TestClient."""

    def __init__(self, http, session_token: str, trace: list | None = None):
        self.http, self.token = http, session_token
        self.trace = trace if trace is not None else []

    def _call(self, tool: str, method: str, path: str, body: dict | None = None, headers: dict | None = None) -> dict:
        h = {"Authorization": f"Bearer {self.token}", **(headers or {})}
        t0 = time.perf_counter()
        r = self.http.request(method, path, json=body, headers=h)
        data = r.json() if r.content else {}
        self.trace.append({"tool": tool, "http_status": r.status_code, "ms": round((time.perf_counter() - t0) * 1000, 1),
                           "request": body, "response": data})
        if r.status_code >= 400:
            return {"error": data.get("error", f"HTTP_{r.status_code}"), "http_status": r.status_code}
        return data


def build_tools(client: TrustedApiClient) -> list:
    """Returns plain Python functions; ADK wraps them as FunctionTools from signature + docstring."""

    def get_case_context(case_token: str) -> dict:
        """Get the sanitized business context for the case: requirements, delivery deadline, budget if
        disclosure is permitted, and whether clarification is needed. Contains no customer identity."""
        return client._call("get_case_context", "GET", f"/cases/{case_token}/context")

    def search_product_catalog(case_token: str, category: str, quantity: int) -> dict:
        """Search equivalent products in one category (laptop, monitor, docking_station, warranty).
        Returns opaque product tokens, public list prices, availability bands and lead times."""
        return client._call("search_product_catalog", "POST", "/catalog/search",
                            {"case_token": case_token, "category": category, "quantity": quantity})

    def check_inventory(case_token: str, items: list[dict]) -> dict:
        """Check availability for items [{product_token, quantity}]. Returns availability bands only."""
        return client._call("check_inventory", "POST", "/inventory/check", {"case_token": case_token, "items": items})

    def estimate_delivery(case_token: str, items: list[dict]) -> dict:
        """Estimate delivery days for a configuration [{product_token, quantity}]."""
        return client._call("estimate_delivery", "POST", "/delivery/estimate", {"case_token": case_token, "items": items})

    def create_candidate_proposal(case_token: str, items: list[dict], requested_discount_percent: float,
                                  justification: str = "", parent_proposal_token: str | None = None) -> dict:
        """Register a candidate proposal (products, quantities, requested discount).
        Do not include prices, costs or margins; the enterprise calculates them. Pass
        parent_proposal_token to revise an earlier proposal.
        """
        body: dict[str, Any] = {"case_token": case_token, "items": items,
                                "requested_discount_percent": requested_discount_percent, "justification": justification}
        if parent_proposal_token:
            body["parent_proposal_token"] = parent_proposal_token
        return client._call("create_candidate_proposal", "POST", "/proposals", body)

    def evaluate_proposal(proposal_token: str) -> dict:
        """Ask the enterprise decision service to evaluate a registered proposal against authoritative
        facts and policy. Returns a sanitized status, safe reason codes and allowed next actions."""
        return client._call("evaluate_proposal", "POST", f"/proposals/{proposal_token}/evaluate")

    def optimize_candidates(case_token: str, objective: str = "MAXIMIZE_MARGIN", price_headroom_percent: float = 0) -> dict:
        """Ask the deterministic optimizer (inside the enterprise boundary) for up to three permitted
        configurations ranked by the business objective. Use when the search space is well defined."""
        return client._call("optimize_candidates", "POST", f"/cases/{case_token}/optimize",
                            {"case_token": case_token, "objective": objective, "price_headroom_percent": price_headroom_percent})

    def request_proposal_finalization(proposal_token: str, customer_narrative: str = "") -> dict:
        """Request governed finalization. The execution service independently re-verifies approvals,
        freshness and current facts, then generates the official document. The agent never sees it."""
        return client._call("request_proposal_finalization", "POST", f"/proposals/{proposal_token}/finalize",
                            {"customer_narrative": customer_narrative or None}, headers={"Idempotency-Key": str(uuid.uuid4())})

    def escalate_to_human(case_token: str, reason: str) -> dict:
        """Escalate the case to a human (missing information, no feasible solution, policy review)."""
        return client._call("escalate_to_human", "POST", f"/cases/{case_token}/escalate", {"reason": reason})

    return [get_case_context, search_product_catalog, check_inventory, estimate_delivery, create_candidate_proposal,
            evaluate_proposal, optimize_candidates, request_proposal_finalization, escalate_to_human]


def tool_map(client: TrustedApiClient) -> dict:
    return {f.__name__: f for f in build_tools(client)}
