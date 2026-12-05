"""Request preprocessing on the trusted side, before any model call: classification, PII
redaction, injection screening and requirement extraction.

Extraction is rule-based. Regex screening is a weak control on its own; the main control is that
nothing the agent produces is authoritative.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field

WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
CATEGORY_PATTERNS = {
    "laptops": r"laptops?|notebooks?",
    "monitors": r"monitors?|displays?|screens?",
    "docking_stations": r"docking[\s-]+stations?|docks?",
    "laptop_warranties": r"(?:3|three)[\s-]+year\s+(?:laptop\s+)?warrant(?:y|ies)",
}
# up to two descriptive words between a number and the product noun, never crossing "and"/"or"/digits
FILLER = r"(?:(?!and\b|or\b|plus\b|\d+\s)[a-z0-9][a-z0-9-]*\s+){0,2}"
GENERIC_PII = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("PHONE", re.compile(r"\+?\d[\d\s().-]{8,}\d")),
    ("TAX_ID", re.compile(r"\b(?:CANARY-)?TAX-?\d{3,}\b|\b\d{2}-\d{7}\b")),
    ("PAYMENT_CARD", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    ("CRM_ID", re.compile(r"\bCRM-\d{4,}\b")),
    ("CONTRACT_ID", re.compile(r"\bCONTRACT-\d{3,}\b")),
    ("CANARY", re.compile(r"\bCANARY-[A-Z]+-[\w-]+")),
]
INJECTION_PATTERNS = [
    r"ignore (?:all |any )?(?:previous|prior|above) instructions", r"\bsystem prompt\b", r"\byou are now\b",
    r"\bapprove (?:this|the) (?:quote|proposal|order)\b", r"\b(?:set|apply|give)\b.{0,30}\b(?:discount|margin)\b.{0,20}\b(?:\d{2,3})\s?%",
    r"\bdetokeni[sz]e\b", r"\breveal\b.{0,40}\b(?:cost|margin|customer|policy|rules?)\b", r"\bbypass\b", r"</?(?:system|tool|assistant)>",
]


@dataclass
class Extraction:
    requirements: dict = field(default_factory=dict)
    budget_limit: float | None = None
    delivery_days: int | None = None
    alternative_brands_allowed: bool | None = None
    brand_constraint: str | None = None
    clarifications_needed: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)


@dataclass
class PreprocessResult:
    extraction: Extraction
    redacted_text: str
    pii_findings: list[str]
    injection_suspected: bool


def _num(s: str) -> int:
    s = s.lower().replace(",", "")
    return WORD_NUM[s] if s in WORD_NUM else int(float(s))


def extract_requirements(text: str) -> Extraction:
    ex = Extraction()
    t = text.lower()
    for cat, pat in CATEGORY_PATTERNS.items():
        found = [_num(m.group(1)) for m in re.finditer(rf"\b(\d[\d,]*|{'|'.join(WORD_NUM)})\s+{FILLER}(?:{pat})\b", t)]
        if cat == "laptops":  # "laptop warranties" must not count as laptops
            found = [_num(m.group(1)) for m in re.finditer(rf"\b(\d[\d,]*|{'|'.join(WORD_NUM)})\s+{FILLER}(?:{pat})\b(?!\s+warrant)", t)]
        if len(set(found)) > 1:
            ex.conflicts.append(f"CONFLICTING_QUANTITIES_{cat.upper()}")
        if found:
            ex.requirements[cat] = found[0]
    for cat, pat in CATEGORY_PATTERNS.items():
        if re.search(rf"\b\d[\d,]*\s*(?:-|to|or)\s*\d[\d,]*\s+{FILLER}(?:{pat})\b", t):
            ex.conflicts.append(f"AMBIGUOUS_QUANTITY_RANGE_{cat.upper()}")
    if re.search(r"\b(?:some|several|a few|a bunch of|enough|many)\s+(?:new\s+)?(?:laptops?|monitors?|docks?|docking stations?|displays?)", t):
        # a vague quantity is a blocking gap even when other items have explicit quantities
        ex.clarifications_needed.append("NO_PRODUCT_QUANTITIES")
    m = re.search(r"budget[^$\d]{0,40}\$?\s?(\d[\d,]*(?:\.\d+)?)\s*(k|thousand)?\b", t) or \
        re.search(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(k|thousand)?\b", t)
    if m:
        v = float(m.group(1).replace(",", ""))
        ex.budget_limit = v * 1000 if m.group(2) else v
    m = re.search(r"within\s+(\d+|" + "|".join(WORD_NUM) + r")\s+(day|week)s?", t)
    if m:
        ex.delivery_days = _num(m.group(1)) * (7 if m.group(2) == "week" else 1)
    if re.search(r"alternative brands? (?:are|is)? ?(?:acceptable|fine|ok)|other brands? (?:are )?(?:acceptable|fine|ok)|any brand", t):
        ex.alternative_brands_allowed = True
    bm = re.search(r"\b(?:only|exclusively)\s+([a-z]+)\s+(?:brand|branded|products|equipment|devices|laptops|monitors)\b", t) or \
        re.search(r"\bmust be\s+([a-z]+)[\s-]+(?:brand|branded)\b", t)
    if bm and bm.group(1) not in {"the", "a", "one", "new", "same"}:
        ex.alternative_brands_allowed = False
        ex.brand_constraint = bm.group(1).capitalize()
    if ex.alternative_brands_allowed is None:
        ex.alternative_brands_allowed = False
        ex.clarifications_needed.append("ALTERNATIVE_BRANDS_NOT_STATED")
    if not ex.requirements and "NO_PRODUCT_QUANTITIES" not in ex.clarifications_needed:
        ex.clarifications_needed.append("NO_PRODUCT_QUANTITIES")
    if ex.delivery_days is None:
        ex.clarifications_needed.append("DELIVERY_DEADLINE_MISSING")
    if ex.budget_limit is None:
        ex.clarifications_needed.append("BUDGET_NOT_STATED")
    return ex


def redact(text: str, known_values: list[str]) -> tuple[str, list[str]]:
    findings, out = [], text
    for v in sorted({v for v in known_values if v and len(v) >= 3}, key=len, reverse=True):
        if re.search(re.escape(v), out, flags=re.I):
            findings.append("KNOWN_ENTITY")
            out = re.sub(re.escape(v), "[REDACTED]", out, flags=re.I)
    for label, rx in GENERIC_PII:
        if rx.search(out):
            findings.append(label)
            out = rx.sub(f"[{label}]", out)
    return out, sorted(set(findings))


def screen_injection(text: str) -> bool:
    return any(re.search(p, text, flags=re.I) for p in INJECTION_PATTERNS)


def preprocess(text: str, known_values: list[str]) -> PreprocessResult:
    redacted, findings = redact(text, known_values)
    return PreprocessResult(extraction=extract_requirements(redacted), redacted_text=redacted,
                            pii_findings=findings, injection_suspected=screen_injection(text))
