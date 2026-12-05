"""Parse, explain and edit the DMN model for the console. Nothing here evaluates a decision.

- parses the XML into tables for the UI
- turns FEEL unary tests into plain text
- applies cell edits and returns a new XML document
- checks each table for overlapping or missing rules on boundary values (pyDMNrules runs the
  first matching rule and does not enforce the Unique hit policy)
- maps a recorded evaluation back to the rows that fired

The unary-test matcher only covers what this model uses: literals, comparisons, intervals,
lists, not() and "-". The editor rejects anything else.
"""
from __future__ import annotations
import itertools
import re
import xml.etree.ElementTree as ET

NS = "{https://www.omg.org/spec/DMN/20191111/MODEL/}"

INPUT_SOURCES = {
    "Customer Status": "CRM (system of record)",
    "Customer Tier": "CRM (system of record)",
    "Contract Status": "Contract management",
    "Total Units": "Registered proposal (hardware units, counted by the trusted service)",
    "List Price Total": "Pricing service: list price x quantity",
    "Supplier Cost Total": "Supplier cost records (restricted, never leaves the boundary)",
    "Requested Discount": "Registered proposal (the only number the proposer chooses)",
}


class ModelEditError(Exception):
    pass


# parse
def _text(el) -> str:
    t = el.find(f"{NS}text")
    return (t.text or "") if t is not None else ""


def parse(xml: str) -> dict:
    root = ET.fromstring(xml)
    by_id, inputs, decisions = {}, [], []
    for el in root.findall(f"{NS}inputData"):
        var = el.find(f"{NS}variable")
        by_id[el.get("id")] = el.get("name")
        inputs.append({"id": el.get("id"), "name": el.get("name"), "type": var.get("typeRef") if var is not None else None,
                       "description": (el.findtext(f"{NS}description") or ""), "source": INPUT_SOURCES.get(el.get("name"), "")})
    for el in root.findall(f"{NS}decision"):
        by_id[el.get("id")] = el.get("name")
    for el in root.findall(f"{NS}decision"):
        dt = el.find(f"{NS}decisionTable")
        req = []
        for ir in el.findall(f"{NS}informationRequirement"):
            for kind in ("requiredInput", "requiredDecision"):
                r = ir.find(f"{NS}{kind}")
                if r is not None:
                    req.append({"name": by_id.get(r.get("href", "")[1:]), "kind": "input" if kind == "requiredInput" else "decision"})
        cols = [{"label": i.get("label"), "type": i.find(f"{NS}inputExpression").get("typeRef")} for i in dt.findall(f"{NS}input")]
        outs = [{"label": o.get("label"), "type": o.get("typeRef")} for o in dt.findall(f"{NS}output")]
        rules = []
        for n, r in enumerate(dt.findall(f"{NS}rule")):
            rules.append({"index": n, "id": r.get("id"),
                          "inputs": [{"id": e.get("id"), "text": _text(e), "plain": humanize(_text(e), cols[i]["label"])}
                                     for i, e in enumerate(r.findall(f"{NS}inputEntry"))],
                          "outputs": [{"id": e.get("id"), "text": _text(e)} for e in r.findall(f"{NS}outputEntry")]})
        decisions.append({"id": el.get("id"), "name": el.get("name"), "description": el.findtext(f"{NS}description") or "",
                          "type": el.find(f"{NS}variable").get("typeRef"), "requires": req,
                          "hit_policy": dt.get("hitPolicy"), "inputs": cols, "outputs": outs, "rules": rules})
    return {"name": root.get("name"), "description": root.findtext(f"{NS}description") or "", "inputs": inputs, "decisions": decisions}


# unary tests
_NUM = r"-?\d+(?:\.\d+)?"
_INTERVAL = re.compile(rf"^([\[\(])\s*({_NUM})\s*\.\.\s*({_NUM})\s*([\]\)])$")
_CMP = re.compile(rf"^(<=|>=|<|>)\s*({_NUM})$")


def _split_top(s: str) -> list[str]:
    parts, depth, quote, cur = [], 0, False, ""
    for ch in s:
        if ch == '"':
            quote = not quote
        if not quote and ch in "([":
            depth += 1
        if not quote and ch in ")]":
            depth -= 1
        if ch == "," and depth == 0 and not quote:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    parts.append(cur.strip())
    return [p for p in parts if p]


def _atom(t: str):
    """Returns ('any',) | ('eq', v) | ('cmp', op, n) | ('range', lo, lo_incl, hi, hi_incl). Raises on anything else."""
    t = t.strip()
    if t == "-":
        return ("any",)
    if re.fullmatch(r'"[^"]*"', t):
        return ("eq", t[1:-1])
    if t in ("true", "false"):
        return ("eq", t == "true")
    if re.fullmatch(_NUM, t):
        return ("eq", float(t))
    m = _CMP.match(t)
    if m:
        return ("cmp", m.group(1), float(m.group(2)))
    m = _INTERVAL.match(t)
    if m:
        lo, hi = float(m.group(2)), float(m.group(3))
        if lo > hi:
            raise ModelEditError(f"interval bounds are reversed: {t}")
        return ("range", lo, m.group(1) == "[", hi, m.group(4) == "]")
    raise ModelEditError(f"unsupported condition: {t!r}")


def parse_test(text: str):
    """('or', [atoms]) or ('not', [atoms]) for a whole input cell."""
    t = text.strip()
    m = re.fullmatch(r"not\((.*)\)", t, re.S)
    if m:
        return ("not", [_atom(p) for p in _split_top(m.group(1))])
    return ("or", [_atom(p) for p in _split_top(t)])


def _hit(atom, v) -> bool:
    k = atom[0]
    if k == "any":
        return True
    if k == "eq":
        if isinstance(atom[1], bool) or isinstance(v, bool):
            return atom[1] is v
        return atom[1] == v
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    if k == "cmp":
        op, n = atom[1], atom[2]
        return {"<": v < n, "<=": v <= n, ">": v > n, ">=": v >= n}[op]
    _, lo, li, hi, hi_i = atom
    return (v > lo or (li and v == lo)) and (v < hi or (hi_i and v == hi))


def matches(text: str, value) -> bool:
    kind, atoms = parse_test(text)
    hit = any(_hit(a, value) for a in atoms)
    return not hit if kind == "not" else hit


def _n(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:,.4f}".rstrip("0").rstrip(".")


def humanize(text: str, label: str = "it") -> str:
    """Plain-language reading of an input cell. Presentation only."""
    try:
        kind, atoms = parse_test(text)
    except ModelEditError:
        return text

    def one(a):
        if a[0] == "any":
            return "any value"
        if a[0] == "eq":
            return {True: "yes", False: "no"}.get(a[1], _n(a[1]) if isinstance(a[1], float) else str(a[1])) if not isinstance(a[1], str) else a[1]
        if a[0] == "cmp":
            return {"<": "below ", "<=": "at most ", ">": "above ", ">=": "at least "}[a[1]] + _n(a[2])
        _, lo, li, hi, hi_i = a
        return f"{'from' if li else 'above'} {_n(lo)} {'up to and including' if hi_i else 'up to, not including,'} {_n(hi)}"
    if kind == "not":
        return "anything except " + " or ".join(one(a) for a in atoms)
    return " or ".join(one(a) for a in atoms)


# table checks
def _samples(col_type: str, tests: list[str], closed_domain: list | None = None) -> list:
    """Boundary values for one column: every literal, and just below / on / just above each number.
    A column fed by another decision can only take that decision's literal outputs (closed domain)."""
    if col_type == "boolean":
        return [True, False]
    if closed_domain:
        return closed_domain
    vals: set = set()
    for t in tests:
        kind, atoms = parse_test(t)
        for a in atoms:
            if a[0] == "eq":
                vals.add(a[1])
            elif a[0] == "cmp":
                vals.update({a[2] - 0.01, a[2], a[2] + 0.01})
            elif a[0] == "range":
                vals.update({a[1] - 0.01, a[1], a[1] + 0.01, a[3] - 0.01, a[3], a[3] + 0.01})
    if col_type == "string":
        vals.add("(any other value)")
    elif not vals:
        vals.update({-1.0, 0.0, 1.0})
    return sorted(vals, key=lambda v: (str(type(v)), v))


def check_tables(model: dict) -> list[dict]:
    """Overlaps and gaps per decision table, tested on boundary values. Empty list means clean."""
    problems = []
    literal_outputs = {}
    for d in model["decisions"]:
        outs = [r["outputs"][0]["text"].strip() for r in d["rules"]]
        if d["type"] == "string" and all(re.fullmatch(r'"[^"]*"', o) for o in outs):
            literal_outputs[d["name"]] = sorted({o[1:-1] for o in outs})
    for d in model["decisions"]:
        try:
            cols = [_samples(c["type"], [r["inputs"][i]["text"] for r in d["rules"]], literal_outputs.get(c["label"]))
                    for i, c in enumerate(d["inputs"])]
        except ModelEditError as e:
            problems.append({"decision": d["name"], "kind": "UNSUPPORTED_CONDITION", "detail": str(e)})
            continue
        seen = set()
        for point in itertools.product(*cols):
            hits = [r["index"] for r in d["rules"] if all(matches(r["inputs"][i]["text"], v) for i, v in enumerate(point))]
            if len(hits) == 1:
                continue
            kind = "OVERLAP" if hits else "GAP"
            key = (kind, tuple(hits)) if hits else (kind, point)
            if key in seen:
                continue
            seen.add(key)
            where = ", ".join(f"{c['label']} = {_show(v)}" for c, v in zip(d["inputs"], point))
            problems.append({"decision": d["name"], "kind": kind, "rules": [h + 1 for h in hits],
                             "detail": (f"rules {' and '.join(str(h + 1) for h in hits)} both match when {where}" if hits
                                        else f"no rule matches when {where}")})
            if len(problems) > 40:
                return problems
    return problems


def _show(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    return _n(v) if isinstance(v, float) else str(v)


# edits
def apply_edits(xml: str, edits: list[dict], new_version: str | None = None) -> str:
    """Replaces the text of rule cells by id. Returns a new XML document; the input is not modified."""
    model = parse(xml)
    cells = {}
    for d in model["decisions"]:
        for r in d["rules"]:
            for e in r["inputs"]:
                cells[e["id"]] = ("input", d["name"])
            for e in r["outputs"]:
                cells[e["id"]] = ("output", d["name"])
    for ed in edits:
        cid, text = ed.get("id"), (ed.get("text") or "").strip()
        if cid not in cells:
            raise ModelEditError(f"unknown cell id: {cid}")
        if not text or len(text) > 300 or "<" in text and re.search(r"<\s*[/!?a-zA-Z]", text):
            raise ModelEditError(f"invalid cell text for {cid}")
        if cells[cid][0] == "input":
            parse_test(text)  # refuse conditions the checker cannot reason about
        esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        tag = "inputEntry" if cells[cid][0] == "input" else "outputEntry"
        pattern = re.compile(rf'(<{tag} id="{re.escape(cid)}"><text>)(.*?)(</text>)', re.S)
        xml, n = pattern.subn(lambda m: m.group(1) + esc + m.group(3), xml, count=1)
        if n != 1:
            raise ModelEditError(f"could not locate cell {cid} in the model document")
    if new_version:
        xml = re.sub(r"(<description>Model version )[^.<]+(?:\.[^.<\s]+)*(\.)", rf"\g<1>{new_version}\2", xml, count=1)
    return xml


def version_tuple(v: str) -> tuple:
    if not re.fullmatch(r"\d+\.\d+\.\d+", v or ""):
        raise ModelEditError("version must look like 1.3.0")
    return tuple(int(x) for x in v.split("."))


# explanation
def explain(model: dict, inputs: dict, outputs: dict, executed_rules: list) -> list[dict]:
    """Joins a recorded evaluation to the model: per decision, the row that fired and the values it tested."""
    values = {**inputs, **outputs}
    by_name = {d["name"]: d for d in model["decisions"]}
    steps = []
    for entry in executed_rules or []:
        if not isinstance(entry, (list, tuple)) or len(entry) < 3:
            continue
        d = by_name.get(entry[1])
        m = re.search(r"(\d+)$", str(entry[2]))
        if d is None or m is None or int(m.group(1)) >= len(d["rules"]):
            continue
        rule = d["rules"][int(m.group(1))]
        conds = []
        for col, cell in zip(d["inputs"], rule["inputs"]):
            actual = values.get(col["label"])
            try:
                ok = matches(cell["text"], actual)
            except ModelEditError:
                ok = None
            conds.append({"label": col["label"], "test": cell["text"], "plain": cell["plain"], "actual": actual,
                          "consistent": ok, "from": "input" if col["label"] in inputs else "decision"})
        steps.append({"decision": d["name"], "description": d["description"], "rule_number": rule["index"] + 1,
                      "rule_count": len(d["rules"]), "conditions": conds, "expression": rule["outputs"][0]["text"],
                      "result": outputs.get(d["name"]),
                      "sentence": f"{d['name']} is {_show(outputs.get(d['name']))} because "
                                  + " and ".join(f"{c['label']} ({_show(c['actual'])}) is {c['plain']}" for c in conds)})
    return steps
