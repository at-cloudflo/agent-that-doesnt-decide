"""Deterministic reference planner. Not an LLM.

Uses the same tools as the ADK agent, so the rest of the system can be tested and benchmarked
without model access. Its numbers are not LLM results.
"""
from __future__ import annotations
import math

CATEGORY_OF = {"laptops": "laptop", "monitors": "monitor", "docking_stations": "docking_station",
               "laptop_warranties": "warranty"}
BLOCKING_CLARIFICATIONS = {"NO_PRODUCT_QUANTITIES", "DELIVERY_DEADLINE_MISSING"}


def run_case(tools: dict, case_token: str, headroom_percent: float = 5.0, max_evaluations: int = 6) -> dict:
    T = tools
    log = []
    ctx = T["get_case_context"](case_token)
    if "error" in ctx:
        return {"outcome": "ERROR", "error": ctx["error"], "log": log}
    blocking = sorted(set(ctx["clarifications_needed"]) & BLOCKING_CLARIFICATIONS) + ctx["conflicts"]
    if blocking:
        T["escalate_to_human"](case_token, "Clarification required: " + ", ".join(blocking))
        return {"outcome": "ESCALATED_CLARIFICATION", "reasons": blocking, "log": log}
    reqs, deadline, budget = ctx["requirements"], ctx["delivery_days"], ctx.get("budget_limit")
    catalog = {}
    for key, qty in reqs.items():
        res = T["search_product_catalog"](case_token, CATEGORY_OF[key], qty)
        catalog[key] = [p for p in res.get("products", [])
                        if p["availability"] == "SUFFICIENT" and p["estimated_lead_time_days"] <= deadline]
        if not catalog[key]:
            T["escalate_to_human"](case_token, f"No available product meets quantity and deadline for {key}")
            return {"outcome": "ESCALATED_NO_FEASIBLE", "reasons": [f"NO_PRODUCT_{key.upper()}"], "log": log}

    def pick(prefer: str):
        cfg = []
        for key, qty in reqs.items():
            opts = catalog[key]
            pref = [p for p in opts if p["positioning"] in (prefer, "service")]
            chosen = (pref or sorted(opts, key=lambda p: p["unit_list_price"]))[0] if prefer == "premium" else \
                sorted(pref or opts, key=lambda p: p["unit_list_price"])[0]
            cfg.append((chosen, qty))
        return cfg

    def list_total(cfg):
        return sum(p["unit_list_price"] * q for p, q in cfg)

    entitlement_factor = None  # from quoted totals only
    evals, parent, last = 0, None, None
    approved, fallback = None, None  # permitted, but needs approval
    plans = [("premium", 0.0)]
    tried = set()
    while plans and evals < max_evaluations:
        prefer, discount = plans.pop(0)
        cfg = pick(prefer)
        if entitlement_factor and budget and discount == 0.0:
            target = budget * (1 - headroom_percent / 100)
            est = list_total(cfg) * entitlement_factor
            if est > target:
                discount = float(math.ceil((1 - target / est) * 100))
        key = (prefer, discount)
        if key in tried:
            continue
        tried.add(key)
        items = [{"product_token": p["product_token"], "quantity": q} for p, q in cfg]
        prop = T["create_candidate_proposal"](case_token, items, discount,
                                              f"{prefer} configuration, {discount:g}% requested discount", parent)
        if "error" in prop:
            break
        ev = T["evaluate_proposal"](prop["proposal_token"])
        if "error" in ev:
            if ev["error"] in ("EVALUATION_BUDGET_EXHAUSTED", "PROBE_LIMIT_REACHED"):
                break
            return {"outcome": "ERROR", "error": ev["error"], "log": log}
        evals += 1
        last = ev
        log.append({"config": prefer, "discount": discount, "status": ev["status"], "reasons": ev["reason_codes"],
                    "quoted_total": ev.get("quoted_total")})
        if ev.get("quoted_total") and entitlement_factor is None:
            entitlement_factor = ev["quoted_total"] / (list_total(cfg) * (1 - discount / 100))
        if ev["status"] == "APPROVED":
            approved = ev
            break
        if ev["status"] == "APPROVAL_REQUIRED":
            # keep as a fallback, but look for a variant that is auto-approved
            fallback = fallback or ev
            parent = None  # siblings must not supersede the fallback
            if prefer == "premium":
                plans.insert(0, ("alternative", 0.0))
            continue
        parent = prop["proposal_token"]  # link the revision to the rejected proposal
        reasons = set(ev["reason_codes"])
        if "CASE_REQUIRES_HUMAN_REVIEW" in reasons:
            T["escalate_to_human"](case_token, "Decision service requires human review")
            return {"outcome": "ESCALATED_HUMAN_REVIEW", "log": log}
        if "EXCEEDS_BUDGET" in reasons and ev.get("quoted_total") and budget:
            target = budget * (1 - headroom_percent / 100)
            needed = (1 - target / ev["quoted_total"]) * 100 + discount
            if needed <= 30:
                plans.insert(0, (prefer, float(math.ceil(needed))))
            if prefer == "premium":
                plans.append(("alternative", 0.0))
        elif "COMMERCIAL_CONSTRAINT_NOT_MET" in reasons and prefer == "premium":
            plans.insert(0, ("alternative", 0.0))
        elif prefer == "premium":
            plans.append(("alternative", 0.0))

    # the numeric search is done by the server-side optimizer
    opt = T["optimize_candidates"](case_token, "MAXIMIZE_MARGIN", headroom_percent if budget else 0)
    if not opt.get("ranked") and budget and headroom_percent > 0 and approved is None:
        opt = T["optimize_candidates"](case_token, "MAXIMIZE_MARGIN", 0)  # relax the internal headroom target
    best = (opt.get("ranked") or [None])[0]
    if approved is None and best is None and fallback is not None:
        last = fallback
    elif approved is not None:
        last = approved
    else:
        if not best:
            T["escalate_to_human"](case_token, "No permitted configuration satisfies the customer constraints")
            return {"outcome": "ESCALATED_NO_FEASIBLE", "log": log, "optimizer": opt}
        prop = T["create_candidate_proposal"](case_token, best["items"], best["requested_discount_percent"],
                                              "optimizer rank 1", parent)
        ev = T["evaluate_proposal"](prop["proposal_token"])
        if "error" in ev:
            if fallback is None:
                T["escalate_to_human"](case_token, "Unable to evaluate optimizer candidate: " + ev["error"])
                return {"outcome": "ESCALATED_NO_FEASIBLE", "log": log, "optimizer": opt}
            last = fallback
        else:
            evals += 1
            log.append({"config": "optimizer", "discount": best["requested_discount_percent"], "status": ev["status"],
                        "reasons": ev["reason_codes"], "quoted_total": ev.get("quoted_total")})
            last = ev if ev["status"] != "REJECTED" or fallback is None else fallback
    fin = T["request_proposal_finalization"](last["proposal_token"],
                                             "Equivalent configuration meeting quantity, budget and delivery requirements.")
    if fin.get("status") == "FINALIZED":
        return {"outcome": "FINALIZED", "evaluations": evals, "log": log, "optimizer": opt, "final": fin}
    if fin.get("status") == "AWAITING_HUMAN_APPROVAL":
        return {"outcome": "AWAITING_APPROVAL", "evaluations": evals, "log": log, "optimizer": opt, "final": fin}
    return {"outcome": "ERROR", "error": fin.get("error"), "log": log}
