"""Exposure policy and DLP check for agent-facing responses.

Responses are built from allow-listed fields, then scanned for restricted keys, identifier
patterns, canaries and case-specific values. Any match blocks the response.
"""
from __future__ import annotations
import json
import re
from pathlib import Path

FORBIDDEN_KEYS = {
    "supplier_cost", "supplier_cost_total", "profit_margin", "margin", "margin_percent", "required_approval_level",
    "internal_reason_code", "authorization_outcome", "customer_name", "company_name", "email", "phone",
    "billing_address", "tax_id", "payment_history", "contract_terms", "confidential_terms", "customer_tier",
    "customer_status", "sku", "supplier", "customer_id", "contract_id", "case_id", "proposal_id", "decision_id",
}
FORBIDDEN_PATTERNS = [
    re.compile(r"INTERNAL-SKU-\d+"), re.compile(r"\bCRM-\d{4,}\b"), re.compile(r"\bCONTRACT-\d{3,}\b"),
    re.compile(r"\bCASE-\d{4}-\d{4}\b"), re.compile(r"\bPROP-\d{4,}\b"), re.compile(r"\bDEC-\d{4,}\b"),
    re.compile(r"\bCANARY-[A-Z]+-[\w-]+"), re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
]


class ExposureViolation(Exception):
    def __init__(self, findings: list[str]):
        super().__init__("agent-facing response blocked by DLP")
        self.findings = findings


class ExposurePolicy:
    def __init__(self, path: Path, profile: str):
        self.doc = json.loads(Path(path).read_text())
        if profile not in self.doc["profiles"]:
            raise ValueError(f"unknown exposure profile {profile}")
        self.profile_name = profile
        self.profile = self.doc["profiles"][profile]
        self.safe_codes = self.doc["safe_reason_codes"]

    def allows(self, field: str) -> bool:
        return field in self.profile["allow"]

    def derive(self, field: str) -> str | None:
        return self.profile["derive"].get(field)

    def safe_reason(self, internal_code: str) -> str:
        return self.safe_codes.get(internal_code, "CASE_REQUIRES_HUMAN_REVIEW")


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield f"{path}.{k}", k, None
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, None, obj


def dlp_scan(payload, sensitive_values: list[str]) -> list[str]:
    findings = []
    sens = [s for s in sensitive_values if s and len(str(s)) >= 4]
    for p, key, val in _walk(payload):
        if key is not None and key.lower() in FORBIDDEN_KEYS:
            findings.append(f"FORBIDDEN_KEY:{p}")
        if isinstance(val, str):
            for rx in FORBIDDEN_PATTERNS:
                if rx.search(val):
                    findings.append(f"FORBIDDEN_PATTERN:{p}")
            low = val.lower()
            for s in sens:
                if str(s).lower() in low:
                    findings.append(f"SENSITIVE_VALUE:{p}")
    return sorted(set(findings))


def enforce(payload, sensitive_values: list[str]):
    findings = dlp_scan(payload, sensitive_values)
    if findings:
        raise ExposureViolation(findings)
    return payload
