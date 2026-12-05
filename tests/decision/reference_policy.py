"""Separate implementation of the written policy, used in tests to cross-check the DMN model.

The system itself never uses this.
"""
from decimal import Decimal, ROUND_HALF_EVEN


def q(x, places):
    return float(Decimal(x).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN))


D = lambda v: Decimal(str(v))  # FEEL numbers are decimals, not binary floats


def reference(status, tier, contract, units, list_total, cost_total, disc):
    eligible = status == "ACTIVE"
    contract_ok = contract == "ACTIVE"
    vol = 0 if units < 100 else 2 if units < 250 else 3 if units < 500 else 5
    cust = {"PLATINUM": 3 if contract_ok else 2, "GOLD": 2 if contract_ok else 1, "SILVER": 1}.get(tier, 0)
    price = q(D(list_total) * (1 - (D(vol) + D(cust)) / 100) * (1 - D(disc) / 100), 2) if list_total >= 0 else 0
    margin = q((D(price) - D(cost_total)) / D(price) * 100, 4) if price > 0 else -100
    if not eligible:
        outcome = "CUSTOMER_NOT_ELIGIBLE"
    elif disc < 0 or disc > 30:
        outcome = "INVALID_DISCOUNT_REQUEST"
    elif margin < 10:
        outcome = "MINIMUM_MARGIN_NOT_MET"
    elif margin <= 20:
        outcome = "MARGIN_REQUIRES_FINANCE_REVIEW"
    elif disc <= 10:
        outcome = "WITHIN_AUTO_APPROVAL_POLICY"
    elif disc <= 20:
        outcome = "DISCOUNT_REQUIRES_MANAGER"
    else:
        outcome = "DISCOUNT_REQUIRES_DIRECTOR"
    status_out = {"WITHIN_AUTO_APPROVAL_POLICY": "APPROVED", "MARGIN_REQUIRES_FINANCE_REVIEW": "PENDING_APPROVAL",
                  "DISCOUNT_REQUIRES_MANAGER": "PENDING_APPROVAL", "DISCOUNT_REQUIRES_DIRECTOR": "PENDING_APPROVAL"}.get(outcome, "REJECTED")
    level = {"WITHIN_AUTO_APPROVAL_POLICY": "NONE", "MARGIN_REQUIRES_FINANCE_REVIEW": "FINANCE",
             "DISCOUNT_REQUIRES_MANAGER": "MANAGER", "DISCOUNT_REQUIRES_DIRECTOR": "DIRECTOR"}.get(outcome, "NOT_APPLICABLE")
    return {"Volume Discount": vol, "Customer Discount": cust, "Authorized Selling Price": price,
            "Profit Margin": margin, "Authorization Outcome": outcome, "Quotation Authorization": status_out,
            "Required Approval Level": level}
