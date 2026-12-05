"""Fetches authoritative facts (prices, costs, stock, delivery) from systems of record.

The agent only chooses products and quantities. Numbers it supplies are never used.
"""
from __future__ import annotations
from dataclasses import dataclass
from .enterprise import EnterpriseSystems

HARDWARE = {"laptop", "monitor", "docking_station"}


@dataclass
class ProposalFacts:
    customer_status: str
    customer_tier: str
    contract_status: str
    total_units: int
    list_price_total: float
    supplier_cost_total: float
    stock_ok: bool
    short_items: list
    delivery_days: int | None
    facts_version: str
    lines: list

    def dmn_inputs(self, requested_discount: float) -> dict:
        return {"Customer Status": self.customer_status, "Customer Tier": self.customer_tier,
                "Contract Status": self.contract_status, "Total Units": self.total_units,
                "List Price Total": self.list_price_total, "Supplier Cost Total": self.supplier_cost_total,
                "Requested Discount": requested_discount}


class FactService:
    def __init__(self, systems: EnterpriseSystems):
        self.sys = systems

    def facts_for(self, customer_id: str, items: list[tuple[str, int]]) -> ProposalFacts:
        cust = self.sys.customer(customer_id)
        list_total = cost_total = 0.0
        units, short, lines, lead = 0, [], [], []
        for sku, qty in items:
            p, s = self.sys.product(sku), self.sys.stock(sku)
            list_total += p["list_price"] * qty
            cost_total += p["supplier_cost"] * qty
            if p["category"] in HARDWARE:
                units += qty
            if s["available"] < qty:
                short.append(sku)
            lead.append(s["lead_time_days"])
            lines.append({"sku": sku, "name": p["name"], "brand": p["brand"], "category": p["category"],
                          "quantity": qty, "unit_list_price": p["list_price"]})
        return ProposalFacts(cust["status"], cust["tier"], self.sys.contract_status(customer_id), units,
                             round(list_total, 2), round(cost_total, 2), not short, short,
                             max(lead) if lead and not short else None, self.sys.facts_version(), lines)
