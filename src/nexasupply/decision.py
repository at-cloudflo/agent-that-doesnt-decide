"""Runs the DMN model (decision-models/quotation-policy.dmn).

The policy lives in the DMN file. This module validates inputs, calls a DMN runtime and records
which model and rules produced the result.

Runtimes:
  PyDMNRulesEngine  in-process, pyDMNrules. Used by the demo and tests.
  RemoteDMNEngine   HTTP adapter for a Drools/Kogito DMN service. Not tested yet.
"""
from __future__ import annotations
import hashlib
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

DMN_INPUTS = ["Customer Status", "Customer Tier", "Contract Status", "Total Units",
              "List Price Total", "Supplier Cost Total", "Requested Discount"]
DMN_OUTPUTS = ["Customer Eligibility", "Contract Eligibility", "Volume Discount", "Customer Discount",
               "Authorized Selling Price", "Profit Margin", "Authorization Outcome",
               "Quotation Authorization", "Required Approval Level"]


class DecisionError(Exception):
    pass


@dataclass
class DecisionResult:
    outputs: dict
    executed_rules: list
    model_version: str
    model_sha256: str
    engine: str
    evaluated_at: float = field(default_factory=time.time)


def validate_inputs(inputs: dict) -> None:
    missing = [k for k in DMN_INPUTS if inputs.get(k) is None]
    if missing:
        raise DecisionError(f"missing decision inputs: {missing}")
    for k in ["Total Units", "List Price Total", "Supplier Cost Total", "Requested Discount"]:
        if not isinstance(inputs[k], (int, float)) or isinstance(inputs[k], bool):
            raise DecisionError(f"{k} must be numeric")
    if inputs["Total Units"] <= 0 or inputs["List Price Total"] < 0 or inputs["Supplier Cost Total"] < 0:
        raise DecisionError("decision inputs out of domain")
    for k in ["Customer Status", "Customer Tier", "Contract Status"]:
        if not isinstance(inputs[k], str):
            raise DecisionError(f"{k} must be a string")


class PyDMNRulesEngine:
    name = "pyDMNrules"

    def __init__(self, dmn_path: Path, model_version: str):
        import pyDMNrules  # local import: optional dependency
        self.dmn_path = Path(dmn_path)
        xml = self.dmn_path.read_text()
        self.model_sha256 = hashlib.sha256(xml.encode()).hexdigest()
        self.model_version = model_version
        self._dmn = pyDMNrules.DMN()
        status = self._dmn.useXML(xml)
        if status.get("errors"):
            raise DecisionError(f"DMN load failed: {status['errors']}")
        self._lock = threading.Lock()  # pyDMNrules holds per-instance state

    def evaluate(self, inputs: dict) -> DecisionResult:
        validate_inputs(inputs)
        with self._lock:
            status, results = self._dmn.decide(dict(inputs))
        if status.get("errors"):
            raise DecisionError(f"DMN evaluation failed: {status['errors']}")
        results = results if isinstance(results, list) else [results]
        final = results[-1]["Result"]
        outputs = {k: final.get(k) for k in DMN_OUTPUTS}
        if any(outputs[k] is None for k in DMN_OUTPUTS):
            raise DecisionError(f"incomplete DMN result: {[k for k, v in outputs.items() if v is None]}")
        rules = [r.get("Executed Rule") for r in results]
        return DecisionResult(outputs, rules, self.model_version, self.model_sha256, self.name)


class RemoteDMNEngine:
    """Adapter for a DMN model deployed on Drools/Kogito.

    Kogito exposes one REST endpoint per model; the URL depends on the deployment. Not tested yet.
    """
    name = "remote-dmn"

    def __init__(self, url: str, model_version: str, model_sha256: str, timeout: float = 5.0):
        self.url, self.model_version, self.model_sha256, self.timeout = url, model_version, model_sha256, timeout

    def evaluate(self, inputs: dict) -> DecisionResult:
        import httpx
        validate_inputs(inputs)
        r = httpx.post(self.url, json=inputs, timeout=self.timeout)
        if r.status_code != 200:
            raise DecisionError(f"remote DMN HTTP {r.status_code}")
        body = r.json()
        outputs = {k: body.get(k) for k in DMN_OUTPUTS}
        if any(v is None for v in outputs.values()):
            raise DecisionError("incomplete remote DMN result")
        return DecisionResult(outputs, [], self.model_version, self.model_sha256, self.name)
