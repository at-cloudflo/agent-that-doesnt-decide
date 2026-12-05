"""Simulated systems of record: CRM, contracts, catalogue, pricing, inventory, suppliers.

Only trusted services read these.
"""
from __future__ import annotations
import copy
import json
from pathlib import Path


class EnterpriseSystems:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.reload()

    def reload(self):
        d = self.data_dir
        self.customers = {c["customer_id"]: c for c in json.loads((d / "customers.json").read_text())}
        self.contracts = {c["contract_id"]: c for c in json.loads((d / "contracts.json").read_text())}
        self.products = {p["sku"]: p for p in json.loads((d / "products.json").read_text())}
        inv = json.loads((d / "inventory.json").read_text())
        self.inventory_version = inv["snapshot_version"]
        self.inventory = {i["sku"]: i for i in inv["items"]}
        self.price_list_version = json.loads((d / "price_list.json").read_text())["version"]

    # CRM / contracts
    def customer(self, customer_id: str) -> dict:
        return copy.deepcopy(self.customers[customer_id])

    def contract_status(self, customer_id: str) -> str:
        cid = self.customers[customer_id].get("contract_id")
        if not cid or cid not in self.contracts:
            return "NONE"
        return self.contracts[cid]["status"]

    # catalogue / pricing / inventory
    def products_in(self, category: str) -> list[dict]:
        return [copy.deepcopy(p) for p in self.products.values() if p["category"] == category]

    def product(self, sku: str) -> dict:
        return copy.deepcopy(self.products[sku])

    def stock(self, sku: str) -> dict:
        return copy.deepcopy(self.inventory[sku])

    def facts_version(self) -> str:
        return f"{self.price_list_version}|{self.inventory_version}"

    # test hooks: change prices or stock between evaluation and execution
    def set_list_price(self, sku: str, price: float, new_version: str):
        self.products[sku]["list_price"] = price
        self.price_list_version = new_version

    def set_stock(self, sku: str, available: int, new_version: str):
        self.inventory[sku]["available"] = available
        self.inventory_version = new_version
