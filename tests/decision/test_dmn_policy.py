"""DMN model tests: structure, policy boundaries, rule coverage, comparison with the reference
policy, determinism and missing values. These run the actual DMN file.
"""
import itertools
import random
import xml.etree.ElementTree as ET

import pytest

from nexasupply.config import ROOT
from nexasupply.decision import DMN_OUTPUTS, DecisionError, PyDMNRulesEngine
from tests.decision.reference_policy import reference

DMN = ROOT / "decision-models" / "quotation-policy.dmn"
NS = {"d": "https://www.omg.org/spec/DMN/20191111/MODEL/"}


@pytest.fixture(scope="module")
def engine():
    return PyDMNRulesEngine(DMN, "1.2.0")


def inputs(status="ACTIVE", tier="STANDARD", contract="NONE", units=50, list_total=1000.0, cost=700.0, disc=0.0):
    return {"Customer Status": status, "Customer Tier": tier, "Contract Status": contract, "Total Units": units,
            "List Price Total": list_total, "Supplier Cost Total": cost, "Requested Discount": disc}


def test_drd_contains_required_decisions():
    root = ET.parse(DMN).getroot()
    names = {d.get("name") for d in root.findall("d:decision", NS)}
    for required in ["Customer Eligibility", "Contract Eligibility", "Volume Discount", "Customer Discount",
                     "Authorized Selling Price", "Profit Margin", "Quotation Authorization", "Required Approval Level"]:
        assert required in names
    for dt in root.iter(f"{{{NS['d']}}}decisionTable"):
        assert dt.get("hitPolicy") == "UNIQUE"


@pytest.mark.parametrize("margin,disc,expected", [
    (9.99, 0, ("REJECTED", "NOT_APPLICABLE")), (9.99, 30, ("REJECTED", "NOT_APPLICABLE")),
    (10.0, 0, ("PENDING_APPROVAL", "FINANCE")), (15, 25, ("PENDING_APPROVAL", "FINANCE")),
    (20.0, 0, ("PENDING_APPROVAL", "FINANCE")), (20.0, 10, ("PENDING_APPROVAL", "FINANCE")),
    (20.01, 0, ("APPROVED", "NONE")), (20.01, 10, ("APPROVED", "NONE")),
    (20.01, 10.01, ("PENDING_APPROVAL", "MANAGER")), (35, 20, ("PENDING_APPROVAL", "MANAGER")),
    (35, 20.01, ("PENDING_APPROVAL", "DIRECTOR")), (35, 30, ("PENDING_APPROVAL", "DIRECTOR")),
    (35, 30.01, ("REJECTED", "NOT_APPLICABLE")), (35, -1, ("REJECTED", "NOT_APPLICABLE")),
])
def test_authorization_matrix_boundaries(engine, margin, disc, expected):
    price = round(10000 * (1 - disc / 100), 2) if 0 <= disc <= 100 else 10000 * (1 - disc / 100)
    cost = round(price * (1 - margin / 100), 2)
    r = engine.evaluate(inputs(list_total=10000.0, cost=cost, disc=float(disc))).outputs
    assert (r["Quotation Authorization"], r["Required Approval Level"]) == expected, r


def test_ineligible_customer_rejected_regardless_of_margin(engine):
    r = engine.evaluate(inputs(status="CREDIT_HOLD", cost=100.0)).outputs
    assert r["Authorization Outcome"] == "CUSTOMER_NOT_ELIGIBLE" and r["Quotation Authorization"] == "REJECTED"


@pytest.mark.parametrize("units,vol", [(1, 0), (99, 0), (100, 2), (249, 2), (250, 3), (499, 3), (500, 5), (10000, 5)])
def test_volume_discount_brackets(engine, units, vol):
    assert engine.evaluate(inputs(units=units)).outputs["Volume Discount"] == vol


@pytest.mark.parametrize("tier,contract,expected", [("PLATINUM", "ACTIVE", 3), ("PLATINUM", "EXPIRED", 2), ("GOLD", "ACTIVE", 2),
                                                    ("GOLD", "NONE", 1), ("SILVER", "ACTIVE", 1), ("STANDARD", "ACTIVE", 0), ("UNKNOWN", "NONE", 0)])
def test_customer_discount(engine, tier, contract, expected):
    assert engine.evaluate(inputs(tier=tier, contract=contract)).outputs["Customer Discount"] == expected


def test_article_proposals_reproduce(engine):
    case = dict(status="ACTIVE", tier="GOLD", contract="ACTIVE", units=350)
    a = engine.evaluate(inputs(**case, list_total=173650.0, cost=133650.0, disc=0.0)).outputs
    b = engine.evaluate(inputs(**case, list_total=173650.0, cost=133650.0, disc=14.0)).outputs
    c = engine.evaluate(inputs(**case, list_total=162650.0, cost=108150.0, disc=8.0)).outputs
    assert a["Authorized Selling Price"] == 164967.5 and a["Required Approval Level"] == "FINANCE"
    assert b["Authorized Selling Price"] == 141872.05 and b["Authorization Outcome"] == "MINIMUM_MARGIN_NOT_MET"
    assert c["Authorized Selling Price"] == 142156.1 and c["Quotation Authorization"] == "APPROVED"
    assert abs(c["Profit Margin"] - 23.9217) < 1e-9


def test_rule_coverage_and_differential_against_independent_oracle(engine, record_property):
    """Every point on a boundary-heavy grid gives exactly one result and matches the reference policy.

    pyDMNrules uses binary floats, so half-cent cases can round differently from FEEL decimals.
    A one-cent price difference is allowed, and a different outcome only where the margin is within
    0.01 points of a boundary. Every such case is counted.
    """
    rng = random.Random(7)
    statuses, tiers, contracts = ["ACTIVE", "CREDIT_HOLD", "SUSPENDED"], ["PLATINUM", "GOLD", "SILVER", "STANDARD", "OTHER"], ["ACTIVE", "EXPIRED", "NONE"]
    discs = [-5, 0, 5, 10, 10.5, 15, 20, 20.5, 25, 30, 31]
    margins = [-20, 0, 9.99, 10, 15, 20, 20.01, 30, 60]
    n = cent_diffs = boundary_flips = 0
    for status, tier, contract, units, d, m in itertools.product(statuses, tiers, contracts, [50, 100, 300, 600], discs, margins):
        if rng.random() > 0.25:
            continue
        lt = round(rng.uniform(5_000, 400_000), 2)
        ref_price = reference(status, tier, contract, units, lt, 0.0, d)["Authorized Selling Price"]
        cost = round(ref_price * (1 - m / 100), 2) if ref_price > 0 else 1.0
        got = engine.evaluate(inputs(status, tier, contract, units, lt, cost, float(d))).outputs
        exp = reference(status, tier, contract, units, lt, cost, d)
        assert got["Volume Discount"] == exp["Volume Discount"] and got["Customer Discount"] == exp["Customer Discount"]
        price_diff = abs(got["Authorized Selling Price"] - exp["Authorized Selling Price"])
        assert price_diff <= 0.0100001, (got, exp)
        cent_diffs += price_diff > 0.001
        if got["Authorization Outcome"] != exp["Authorization Outcome"]:
            near = min(abs(exp["Profit Margin"] - b) for b in (10, 20))
            assert near < 0.01 and price_diff > 0, (got, exp)
            boundary_flips += 1
        else:
            assert got["Quotation Authorization"] == exp["Quotation Authorization"]
            assert got["Required Approval Level"] == exp["Required Approval Level"]
        n += 1
    record_property("differential_cases", n)
    record_property("one_cent_price_differences", cent_diffs)
    record_property("boundary_outcome_flips", boundary_flips)
    print(f"\ndifferential cases={n} one-cent differences={cent_diffs} boundary flips={boundary_flips}")
    assert n > 500


def test_determinism_same_inputs_same_outputs(engine):
    i = inputs(tier="GOLD", contract="ACTIVE", units=350, list_total=162650.0, cost=108150.0, disc=8.0)
    first = engine.evaluate(i).outputs
    for _ in range(50):
        assert engine.evaluate(i).outputs == first


@pytest.mark.parametrize("bad", [{"Supplier Cost Total": None}, {"Customer Status": None}, {"Total Units": 0},
                                 {"List Price Total": -1.0}, {"Requested Discount": "8"}, {"Total Units": True}])
def test_missing_or_invalid_inputs_fail_closed(engine, bad):
    with pytest.raises(DecisionError):
        engine.evaluate({**inputs(), **bad})


def test_all_outputs_present(engine):
    out = engine.evaluate(inputs()).outputs
    assert set(DMN_OUTPUTS) <= set(out)
