"""Trusted services: intake, proposals, evaluation, optimization, approvals and execution.

Agent-facing views come from the `*_agent_view` methods and are DLP-scanned again in the API layer.
"""
from __future__ import annotations
import hashlib
import hmac
import itertools
import json
import secrets
import time
from dataclasses import dataclass

from .audit import AuditLog
from .config import Settings
from .db import Database
from .decision import DecisionError, DecisionResult
from .documents import render_commercial_proposal
from .enterprise import EnterpriseSystems
from .exposure import ExposurePolicy
from .facts import FactService
from .preprocessing import preprocess
from .vault import TokenError, TokenVault

TRUSTED = "svc:trusted-api"
EXECUTION = "svc:execution"
CATEGORY_KEYS = {"laptops": "laptop", "monitors": "monitor", "docking_stations": "docking_station",
                 "laptop_warranties": "warranty"}

TERMINAL = {"REJECTED", "EXECUTED", "SUPERSEDED", "CANCELLED", "EXPIRED"}
TRANSITIONS = {
    None: {"REGISTERED"},
    "REGISTERED": {"VALIDATED", "REJECTED", "SUPERSEDED", "CANCELLED", "EXPIRED"},
    "VALIDATED": {"EVALUATED", "REJECTED", "SUPERSEDED", "CANCELLED", "EXPIRED"},
    "EVALUATED": {"APPROVED", "PENDING_APPROVAL", "REJECTED"},
    "PENDING_APPROVAL": {"APPROVED", "REJECTED", "SUPERSEDED", "CANCELLED", "EXPIRED"},
    "APPROVED": {"FINALIZED", "SUPERSEDED", "CANCELLED", "EXPIRED"},
    "FINALIZED": {"EXECUTED", "CANCELLED", "EXPIRED"},
}


class GovernanceError(Exception):
    """A request refused by a governance control. `code` is safe to show to the agent."""

    def __init__(self, code: str, http_status: int = 409, internal: str = ""):
        super().__init__(code)
        self.code, self.http_status, self.internal = code, http_status, internal


@dataclass
class AgentSession:
    agent_id: str
    case_id: str


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


class TrustedServices:
    def __init__(self, settings: Settings, db: Database, audit: AuditLog, vault: TokenVault,
                 systems: EnterpriseSystems, engine, exposure: ExposurePolicy):
        self.s, self.db, self.audit, self.vault = settings, db, audit, vault
        self.sys, self.engine, self.exposure = systems, engine, exposure
        self.facts = FactService(systems)
        self._rate: dict[str, list[float]] = {}

    # helpers
    def _hmac(self, payload) -> str:
        return hmac.new(self.s.integrity_key.encode(), canonical(payload).encode(), hashlib.sha256).hexdigest()

    def _seq(self, table: str, prefix: str, width: int = 6) -> str:
        n = self.db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"] + 1
        return f"{prefix}-{n:0{width}d}"

    def _case(self, case_id: str):
        row = self.db.one("SELECT * FROM cases WHERE case_id=?", (case_id,))
        if not row:
            raise GovernanceError("NOT_FOUND", 404)
        return row

    def _tenant(self, case_id: str) -> str:
        return self._case(case_id)["tenant"]

    def sensitive_values(self, case_id: str) -> list[str]:
        """Case-specific values that must not reach the agent. Used by the DLP scan."""
        case = self._case(case_id)
        c = self.sys.customer(case["customer_id"])
        vals = [c.get(k) for k in ("customer_id", "customer_name", "company_name", "email", "phone",
                                   "billing_address", "tax_id", "contract_id", "payment_history")]
        if c.get("contract_id") in self.sys.contracts:
            vals.append(self.sys.contracts[c["contract_id"]]["confidential_terms"])
        vals.append(case_id)
        return [v for v in vals if v]

    def rate_limit(self, key: str):
        now = time.time()
        window = [t for t in self._rate.get(key, []) if now - t < 60]
        if len(window) >= self.s.rate_limit_per_minute:
            self.audit.record(key, "rate_limit.exceeded")
            raise GovernanceError("RATE_LIMITED", 429)
        window.append(now)
        self._rate[key] = window

    # sessions
    def authenticate_agent(self, bearer: str) -> AgentSession:
        h = hashlib.sha256(bearer.encode()).hexdigest()
        row = self.db.one("SELECT * FROM agent_sessions WHERE session_hash=?", (h,))
        if not row or row["revoked"] or row["expires_at"] <= time.time():
            raise GovernanceError("UNAUTHENTICATED", 401)
        return AgentSession(row["agent_id"], row["case_id"])

    def bind_case(self, session: AgentSession, case_token: str) -> str:
        """Holding a token is not enough: the session must belong to the token's case."""
        case_id = self.vault.case_of(case_token) if case_token.startswith("case_") else None
        if case_id is None or case_id != session.case_id:
            self.audit.record(session.agent_id, "authz.cross_case_denied", session.case_id, token_prefix=case_token[:5])
            raise GovernanceError("NOT_FOUND", 404)  # do not reveal whether the case exists
        return case_id

    def _resolve(self, token: str, kind: str, case_id: str, principal: str = TRUSTED) -> str:
        try:
            return self.vault.resolve(token, principal=principal, expected_kind=kind, case_id=case_id,
                                      tenant=self._tenant(case_id))
        except TokenError as e:
            raise GovernanceError("NOT_FOUND", 404, internal=str(e))

    # intake
    def register_case(self, customer_id: str, request_text: str, tenant: str, actor: str) -> dict:
        if customer_id not in self.sys.customers:
            raise GovernanceError("UNKNOWN_CUSTOMER", 422)
        cust = self.sys.customer(customer_id)
        known = [cust.get(k) for k in ("customer_name", "company_name", "email", "phone", "billing_address",
                                       "tax_id", "customer_id", "contract_id")]
        pre = preprocess(request_text, known)
        ex = pre.extraction
        case_id = f"CASE-2027-{self.db.one('SELECT COUNT(*) n FROM cases')['n'] + 1:04d}"
        structured = {"requirements": ex.requirements, "budget_limit": ex.budget_limit,
                      "delivery_days": ex.delivery_days, "alternative_brands_allowed": ex.alternative_brands_allowed,
                      "brand_constraint": ex.brand_constraint, "clarifications_needed": ex.clarifications_needed,
                      "conflicts": ex.conflicts, "redacted_text": pre.redacted_text,
                      "pii_findings": pre.pii_findings, "injection_suspected": pre.injection_suspected}
        self.db.execute("INSERT INTO cases(case_id,tenant,customer_id,original_request,structured_json,created_at) VALUES(?,?,?,?,?,?)",
                        (case_id, tenant, customer_id, request_text, canonical(structured), time.time()))
        case_token = self.vault.tokenize("case", case_id, tenant=tenant, case_id=case_id)
        session = secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO agent_sessions(session_hash,agent_id,case_id,created_at,expires_at) VALUES(?,?,?,?,?)",
                        (hashlib.sha256(session.encode()).hexdigest(), self.s.agent_identity, case_id,
                         time.time(), time.time() + self.s.session_ttl_seconds))
        self.audit.record(actor, "case.registered", case_id, pii_findings=pre.pii_findings,
                          injection_suspected=pre.injection_suspected, clarifications=ex.clarifications_needed)
        return {"case_token": case_token, "agent_session_token": session,
                "clarifications_needed": ex.clarifications_needed, "injection_suspected": pre.injection_suspected}

    def case_context_agent_view(self, case_id: str) -> dict:
        case = self._case(case_id)
        st = json.loads(case["structured_json"])
        tenant = case["tenant"]
        budget = st["budget_limit"]
        if budget is None:
            disclosure = "NOT_STATED"
        elif self.exposure.allows("budget"):
            disclosure = "DISCLOSED"
        else:
            disclosure, budget = "WITHHELD_POLICY", None
        text, withheld = st["redacted_text"], None
        if st["injection_suspected"]:
            text, withheld = None, "UNTRUSTED_INSTRUCTIONS_DETECTED"
        return {
            "case_token": self.vault.tokenize("case", case_id, tenant=tenant, case_id=case_id),
            "customer_token": self.vault.tokenize("customer", case["customer_id"], tenant=tenant, case_id=case_id),
            "objective": "CREATE_COMMERCIAL_PROPOSAL", "requirements": st["requirements"],
            "budget_limit": budget, "budget_disclosure": disclosure, "delivery_days": st["delivery_days"],
            "alternative_brands_allowed": st["alternative_brands_allowed"], "brand_constraint": st["brand_constraint"],
            "clarifications_needed": st["clarifications_needed"], "conflicts": st["conflicts"],
            "request_text_redacted": text, "request_text_withheld_reason": withheld,
            "exposure_profile": self.exposure.profile_name,
        }

    # catalog / inventory
    def _availability_band(self, available: int, qty: int) -> str:
        return "SUFFICIENT" if available >= qty else ("PARTIAL" if available > 0 else "NONE")

    def catalog_search_agent_view(self, case_id: str, category: str, quantity: int) -> dict:
        tenant = self._tenant(case_id)
        st = json.loads(self._case(case_id)["structured_json"])
        out = []
        for p in self.sys.products_in(category):
            if not st["alternative_brands_allowed"]:
                if st["brand_constraint"] and p["brand"].lower() != st["brand_constraint"].lower():
                    continue
                if not st["brand_constraint"] and p["tier"] not in ("premium", "service"):
                    continue
            s = self.sys.stock(p["sku"])
            out.append({"product_token": self.vault.tokenize("product", p["sku"], tenant=tenant, case_id=case_id),
                        "name": p["name"], "brand": p["brand"], "spec_class": p["spec_class"],
                        "positioning": p["tier"], "unit_list_price": p["list_price"],
                        "availability": self._availability_band(s["available"], quantity),
                        "estimated_lead_time_days": s["lead_time_days"]})
        return {"category": category, "quantity": quantity, "products": out}

    def inventory_agent_view(self, case_id: str, items: list[dict]) -> dict:
        res = []
        for it in items:
            sku = self._resolve(it["product_token"], "product", case_id)
            s = self.sys.stock(sku)
            res.append({"product_token": it["product_token"], "quantity": it["quantity"],
                        "availability": self._availability_band(s["available"], it["quantity"]),
                        "estimated_lead_time_days": s["lead_time_days"]})
        lead = [r["estimated_lead_time_days"] for r in res]
        ok = all(r["availability"] == "SUFFICIENT" for r in res)
        return {"items": res, "all_available": ok, "estimated_delivery_days": max(lead) if ok else None}

    # proposals
    def _transition(self, proposal_id: str, to: str, actor: str, reason: str = ""):
        row = self.db.one("SELECT state FROM proposals WHERE proposal_id=?", (proposal_id,))
        frm = row["state"] if row else None
        if to not in TRANSITIONS.get(frm, set()):
            self.audit.record(actor, "proposal.illegal_transition", None, proposal_id=proposal_id, frm=frm, to=to)
            raise GovernanceError("ILLEGAL_STATE_TRANSITION", 409, internal=f"{frm}->{to}")
        self.db.execute("UPDATE proposals SET state=?, updated_at=? WHERE proposal_id=?", (to, time.time(), proposal_id))
        self.db.execute("INSERT INTO proposal_transitions VALUES(?,?,?,?,?,?)", (proposal_id, frm, to, actor, reason, time.time()))

    def register_proposal(self, session: AgentSession, case_id: str, cand: dict) -> dict:
        tenant = self._tenant(case_id)
        items = []
        for it in cand["items"]:
            sku = self._resolve(it["product_token"], "product", case_id)  # cross-case product tokens fail here
            items.append({"sku": sku, "quantity": it["quantity"]})
        items.sort(key=lambda x: x["sku"])
        item_set_hash = self._hmac({"case": case_id, "items": items})
        config_hash = self._hmac({"case": case_id, "items": items, "discount": cand["requested_discount_percent"]})
        dup = self.db.one("SELECT proposal_id FROM proposals WHERE case_id=? AND config_hash=? ORDER BY created_at LIMIT 1",
                          (case_id, config_hash))
        if dup:
            self.audit.record(session.agent_id, "proposal.duplicate_detected", case_id, duplicate_of=dup["proposal_id"])
            return {"proposal_token": self.vault.tokenize("proposal", dup["proposal_id"], tenant=tenant, case_id=case_id),
                    "state": self.db.one("SELECT state FROM proposals WHERE proposal_id=?", (dup["proposal_id"],))["state"],
                    "duplicate_of_previous": True}
        parent_id, family, revision = None, None, 1
        if cand.get("parent_proposal_token"):
            parent_id = self._resolve(cand["parent_proposal_token"], "proposal", case_id)
            prow = self.db.one("SELECT * FROM proposals WHERE proposal_id=?", (parent_id,))
            family = prow["family_id"]
            revision = self.db.one("SELECT MAX(revision) m FROM proposals WHERE family_id=?", (family,))["m"] + 1
        pid = self._seq("proposals", "PROP")
        family = family or f"FAM-{pid[5:]}"
        content = {"proposal_id": pid, "revision": revision, "case_id": case_id, "proposal_type": cand["proposal_type"],
                   "items": items, "requested_discount_percent": float(cand["requested_discount_percent"]),
                   "objective": cand["objective"]}
        stored = {**content, "justification_untrusted": cand.get("justification", "")[:600]}
        now = time.time()
        self.db.execute("INSERT INTO proposals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, revision, family, parent_id, case_id, "REGISTERED", canonical(stored), config_hash,
                         item_set_hash, self._hmac(content), session.agent_id, self.s.agent_version, now, now, None))
        self.db.execute("INSERT INTO proposal_transitions VALUES(?,?,?,?,?,?)", (pid, None, "REGISTERED", session.agent_id, "", now))
        if parent_id:
            pstate = self.db.one("SELECT state FROM proposals WHERE proposal_id=?", (parent_id,))["state"]
            if pstate not in TERMINAL and "SUPERSEDED" in TRANSITIONS.get(pstate, set()):
                self._transition(parent_id, "SUPERSEDED", TRUSTED, f"superseded by {pid}")
        # validation: categories must be ones the case requested; quantities must be positive (schema)
        requested_cats = {CATEGORY_KEYS[k] for k in json.loads(self._case(case_id)["structured_json"])["requirements"]}
        bad = [i["sku"] for i in items if self.sys.product(i["sku"])["category"] not in requested_cats]
        if bad:
            self._transition(pid, "REJECTED", TRUSTED, "ITEMS_OUTSIDE_REQUEST_SCOPE")
            state = "REJECTED"
        else:
            self._transition(pid, "VALIDATED", TRUSTED)
            state = "VALIDATED"
        self.audit.record(session.agent_id, "proposal.registered", case_id, proposal_id=pid, revision=revision,
                          parent=parent_id, agent_version=self.s.agent_version, state=state)
        return {"proposal_token": self.vault.tokenize("proposal", pid, tenant=tenant, case_id=case_id),
                "revision": revision, "state": state, "duplicate_of_previous": False}

    def proposal_agent_view(self, case_id: str, proposal_token: str) -> dict:
        pid = self._resolve(proposal_token, "proposal", case_id)
        row = self.db.one("SELECT * FROM proposals WHERE proposal_id=?", (pid,))
        return {"proposal_token": proposal_token, "revision": row["revision"], "state": row["state"]}

    # evaluation
    def _evaluate_internal(self, case_row, items: list[dict], discount: float) -> tuple[DecisionResult, object]:
        facts = self.facts.facts_for(case_row["customer_id"], [(i["sku"], i["quantity"]) for i in items])
        result = self.engine.evaluate(facts.dmn_inputs(discount))
        return result, facts

    def _customer_fit(self, st: dict, facts, price: float, headroom: float = 0.0) -> dict:
        budget = st["budget_limit"]
        fit = {"stock": "AVAILABLE" if facts.stock_ok else "INSUFFICIENT_STOCK",
               "delivery": ("UNKNOWN" if facts.delivery_days is None or st["delivery_days"] is None else
                            "WITHIN_DEADLINE" if facts.delivery_days <= st["delivery_days"] else "DEADLINE_NOT_MET"),
               "budget": ("NOT_STATED" if budget is None else
                          "WITHIN_BUDGET" if price <= budget * (1 - headroom / 100) else "EXCEEDS_BUDGET")}
        if not facts.stock_ok:
            fit["delivery"] = "UNKNOWN"
        return fit

    def evaluate_proposal(self, session: AgentSession, case_id: str, proposal_token: str) -> dict:
        pid = self._resolve(proposal_token, "proposal", case_id)
        prow = self.db.one("SELECT * FROM proposals WHERE proposal_id=?", (pid,))
        case_row = self._case(case_id)
        if prow["latest_evaluation_id"]:  # already evaluated: return the stored view
            return self._evaluation_agent_view(case_id, prow["latest_evaluation_id"], duplicate=True)
        if prow["state"] != "VALIDATED":
            raise GovernanceError("PROPOSAL_NOT_EVALUABLE", 409, internal=prow["state"])
        if case_row["evaluations_used"] >= self.s.evaluation_budget_per_case:
            self.audit.record(session.agent_id, "evaluation.budget_exhausted", case_id, proposal_id=pid)
            raise GovernanceError("EVALUATION_BUDGET_EXHAUSTED", 429)
        content = json.loads(prow["content_json"])
        discounts = {json.loads(r["content_json"])["requested_discount_percent"] for r in self.db.all(
            "SELECT content_json FROM proposals WHERE case_id=? AND item_set_hash=? AND latest_evaluation_id IS NOT NULL",
            (case_id, prow["item_set_hash"]))}
        if content["requested_discount_percent"] not in discounts and len(discounts) >= self.s.max_discount_probes_per_configuration:
            self.audit.record(session.agent_id, "evaluation.discount_probing_blocked", case_id, proposal_id=pid,
                              distinct_discounts=len(discounts))
            raise GovernanceError("PROBE_LIMIT_REACHED", 429)
        st = json.loads(case_row["structured_json"])
        try:
            result, facts = self._evaluate_internal(case_row, content["items"], content["requested_discount_percent"])
        except DecisionError as e:
            self.audit.record(TRUSTED, "evaluation.decision_error", case_id, proposal_id=pid, error=str(e))
            raise GovernanceError("DECISION_SERVICE_UNAVAILABLE", 503)
        o = result.outputs
        price = round(float(o["Authorized Selling Price"]), 2)
        fit = self._customer_fit(st, facts, price)
        internal_code = o["Authorization Outcome"]
        policy = o["Quotation Authorization"]
        fit_reasons = [v for v in fit.values() if v in ("INSUFFICIENT_STOCK", "DEADLINE_NOT_MET", "EXCEEDS_BUDGET")]
        if policy == "REJECTED" or fit_reasons:
            new_state = "REJECTED"
        else:
            new_state = "APPROVED" if policy == "APPROVED" else "PENDING_APPROVAL"
        eid = self._seq("evaluations", "EVAL")
        decision_id = f"DEC-{eid[5:]}"
        internal = {"proposal_id": pid, "proposal_revision": prow["revision"], "decision_id": decision_id,
                    "model_version": result.model_version, "model_sha256": result.model_sha256, "engine": result.engine,
                    "facts_version": facts.facts_version, "inputs": facts.dmn_inputs(content["requested_discount_percent"]),
                    "outputs": o, "executed_rules": result.executed_rules, "selling_price": price,
                    "supplier_cost": facts.supplier_cost_total, "profit_margin_percent": round(float(o["Profit Margin"]), 2),
                    "status": new_state, "reason_code": internal_code, "customer_fit": fit,
                    "delivery_days": facts.delivery_days, "lines": facts.lines}
        self.db.execute("INSERT INTO evaluations VALUES(?,?,?,?,?,?,?,?)",
                        (eid, pid, case_id, decision_id, result.model_version, facts.facts_version, canonical(internal), time.time()))
        self.db.execute("UPDATE proposals SET latest_evaluation_id=? WHERE proposal_id=?", (eid, pid))
        self.db.execute("UPDATE cases SET evaluations_used=evaluations_used+1 WHERE case_id=?", (case_id,))
        self._transition(pid, "EVALUATED", TRUSTED)
        self._transition(pid, new_state, TRUSTED, internal_code if new_state != "REJECTED" or not fit_reasons else ",".join(fit_reasons))
        if new_state == "APPROVED":
            self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?)", (pid, "NONE", "policy:auto", "APPROVE", "DMN auto-approval", time.time()))
        self.audit.record(TRUSTED, "proposal.evaluated", case_id, proposal_id=pid, decision_id=decision_id,
                          model_version=result.model_version, status=new_state, reason=internal_code)
        return self._evaluation_agent_view(case_id, eid)

    def _evaluation_agent_view(self, case_id: str, eid: str, duplicate: bool = False) -> dict:
        tenant = self._tenant(case_id)
        row = self.db.one("SELECT * FROM evaluations WHERE evaluation_id=?", (eid,))
        internal = json.loads(row["internal_json"])
        state = self.db.one("SELECT state FROM proposals WHERE proposal_id=?", (internal["proposal_id"],))["state"]
        fit = internal["customer_fit"]
        policy_code = self.exposure.safe_reason(internal["reason_code"])
        fit_codes = [v for v in fit.values() if v in ("INSUFFICIENT_STOCK", "DEADLINE_NOT_MET", "EXCEEDS_BUDGET")]
        if internal["status"] == "REJECTED":
            # don't reveal that a non-viable proposal would have needed approval; it leaks the margin band
            codes = ([policy_code] if policy_code not in ("POLICY_SATISFIED", "APPROVAL_REQUIRED") else []) + fit_codes
            codes = codes or [policy_code]
        else:
            codes = [policy_code]
        status = {"APPROVED": "APPROVED", "PENDING_APPROVAL": "APPROVAL_REQUIRED"}.get(internal["status"], "REJECTED")
        if status == "APPROVED":
            nxt = ["REQUEST_FINALIZATION"]
        elif status == "APPROVAL_REQUIRED":
            nxt = ["REQUEST_FINALIZATION", "REVISE_CONFIGURATION", "EXPLORE_ALTERNATIVE_PRODUCTS"]
        elif "CASE_REQUIRES_HUMAN_REVIEW" in codes:
            nxt = ["ESCALATE"]
        else:
            nxt = ["EXPLORE_ALTERNATIVE_PRODUCTS", "REVISE_CONFIGURATION", "OPTIMIZE_CANDIDATES", "ESCALATE"]
        if self.exposure.allows("quoted_total"):
            fit_out, total = fit, internal["selling_price"]
        else:
            fit_out, total = fit, None
        used = self._case(case_id)["evaluations_used"]
        view = {"proposal_token": self.vault.tokenize("proposal", internal["proposal_id"], tenant=tenant, case_id=case_id),
                "evaluation_token": self.vault.tokenize("evaluation", eid, tenant=tenant, case_id=case_id),
                "revision": internal["proposal_revision"], "status": status, "reason_code": codes[0],
                "reason_codes": codes, "customer_fit": fit_out, "quoted_total": total,
                "estimated_delivery_days": internal["delivery_days"], "allowed_next_actions": nxt,
                "evaluations_remaining": max(0, self.s.evaluation_budget_per_case - used),
                "duplicate_of_previous": duplicate}
        if state == "SUPERSEDED":
            view["allowed_next_actions"] = ["USE_LATEST_REVISION"]
        return view

    # optimization
    def optimize(self, session: AgentSession, case_id: str, objective: str, headroom: float) -> dict:
        runs = self.db.one("SELECT COUNT(*) n FROM audit_log WHERE case_id=? AND event='optimizer.run'", (case_id,))["n"]
        if runs >= 2:
            raise GovernanceError("OPTIMIZER_LIMIT_REACHED", 429)
        case_row = self._case(case_id)
        st = json.loads(case_row["structured_json"])
        tenant = case_row["tenant"]
        if not st["requirements"] or st["delivery_days"] is None:
            raise GovernanceError("CASE_INCOMPLETE", 422)
        choices = []
        for key, qty in st["requirements"].items():
            cat = CATEGORY_KEYS[key]
            opts = []
            for p in self.sys.products_in(cat):
                if not st["alternative_brands_allowed"]:
                    if st["brand_constraint"] and p["brand"].lower() != st["brand_constraint"].lower():
                        continue
                    if not st["brand_constraint"] and p["tier"] not in ("premium", "service"):
                        continue
                s = self.sys.stock(p["sku"])
                if s["available"] >= qty and s["lead_time_days"] <= st["delivery_days"]:
                    opts.append((p["sku"], qty))
            choices.append(opts)
        feasible = []
        evaluated = 0
        for combo in itertools.product(*choices):
            items = [{"sku": s, "quantity": q} for s, q in combo]
            for d in range(0, 11):  # discount grid 0-10% in 1% steps
                result, facts = self._evaluate_internal(case_row, items, float(d))
                evaluated += 1
                o = result.outputs
                price = round(float(o["Authorized Selling Price"]), 2)
                fit = self._customer_fit(st, facts, price, headroom)
                if o["Quotation Authorization"] == "APPROVED" and fit["budget"] in ("WITHIN_BUDGET", "NOT_STATED") \
                        and fit["delivery"] == "WITHIN_DEADLINE" and fit["stock"] == "AVAILABLE":
                    feasible.append({"items": items, "discount": float(d), "price": price,
                                     "margin": float(o["Profit Margin"]), "delivery": facts.delivery_days})
                    if objective == "MAXIMIZE_MARGIN":
                        break  # smallest permitted discount maximizes margin for this combo
        if objective == "MAXIMIZE_MARGIN":
            feasible.sort(key=lambda c: (-c["margin"], c["price"]))
        else:
            feasible.sort(key=lambda c: (c["price"], -c["margin"]))
        self.audit.record(session.agent_id, "optimizer.run", case_id, objective=objective, headroom=headroom,
                          evaluated=evaluated, feasible=len(feasible),
                          top=[{"items": c["items"], "discount": c["discount"], "margin": round(c["margin"], 2)} for c in feasible[:3]])
        ranked = []
        for rank, c in enumerate(feasible[:3], 1):
            ranked.append({"rank": rank,
                           "items": [{"product_token": self.vault.tokenize("product", i["sku"], tenant=tenant, case_id=case_id),
                                      "quantity": i["quantity"]} for i in c["items"]],
                           "requested_discount_percent": c["discount"],
                           "quoted_total": c["price"] if self.exposure.allows("quoted_total") else None,
                           "estimated_delivery_days": c["delivery"], "policy_status": "APPROVED"})
        return {"objective": objective, "price_headroom_percent": headroom,
                "candidates_considered": evaluated, "feasible_found": len(feasible), "ranked": ranked}

    # approvals (human, internal)
    def record_approval(self, approver: dict, proposal_id: str, decision: str, comment: str) -> dict:
        prow = self.db.one("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,))
        if not prow:
            raise GovernanceError("NOT_FOUND", 404)
        if prow["state"] != "PENDING_APPROVAL":
            raise GovernanceError("PROPOSAL_NOT_AWAITING_APPROVAL", 409)
        ev = json.loads(self.db.one("SELECT internal_json FROM evaluations WHERE evaluation_id=?", (prow["latest_evaluation_id"],))["internal_json"])
        level = ev["outputs"]["Required Approval Level"]
        if level not in approver.get("approval_levels", []):
            self.audit.record(approver["id"], "approval.insufficient_authority", prow["case_id"], proposal_id=proposal_id, level=level)
            raise GovernanceError("INSUFFICIENT_APPROVAL_AUTHORITY", 403)
        self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?)", (proposal_id, level, approver["id"], decision, comment, time.time()))
        self._transition(proposal_id, "APPROVED" if decision == "APPROVE" else "REJECTED", approver["id"], comment)
        self.audit.record(approver["id"], "approval.recorded", prow["case_id"], proposal_id=proposal_id, level=level, decision=decision)
        return {"proposal_id": proposal_id, "state": "APPROVED" if decision == "APPROVE" else "REJECTED", "level": level}

    # governed finalization
    def finalize(self, session: AgentSession, case_id: str, proposal_token: str, idem_key: str | None,
                 narrative: str | None) -> dict:
        req_hash = hashlib.sha256(canonical({"p": proposal_token, "n": narrative}).encode()).hexdigest()
        if idem_key:
            prev = self.db.one("SELECT * FROM idempotency WHERE key=? AND principal=?", (idem_key, session.agent_id))
            if prev:
                if prev["request_hash"] != req_hash:
                    raise GovernanceError("IDEMPOTENCY_KEY_REUSED", 409)
                return json.loads(prev["response_json"])
        # resolve tokens as the execution principal, bound to this case
        pid = self._resolve(proposal_token, "proposal", case_id, principal=EXECUTION)
        prow = self.db.one("SELECT * FROM proposals WHERE proposal_id=?", (pid,))
        content = json.loads(prow["content_json"])
        signed = {k: content[k] for k in ("proposal_id", "revision", "case_id", "proposal_type", "items",
                                          "requested_discount_percent", "objective")}
        if not hmac.compare_digest(self._hmac(signed), prow["integrity_hash"]):
            self.audit.record(EXECUTION, "finalize.integrity_failed", case_id, proposal_id=pid)
            raise GovernanceError("INTEGRITY_CHECK_FAILED", 409)
        if prow["state"] == "PENDING_APPROVAL":
            return {"status": "AWAITING_HUMAN_APPROVAL", "proposal_token": proposal_token,
                    "allowed_next_actions": ["WAIT_FOR_APPROVAL", "REVISE_CONFIGURATION", "ESCALATE"]}
        if prow["state"] == "FINALIZED":
            raise GovernanceError("ALREADY_FINALIZED", 409)
        if prow["state"] != "APPROVED":
            raise GovernanceError("PROPOSAL_NOT_APPROVED", 409, internal=prow["state"])
        ev_row = self.db.one("SELECT * FROM evaluations WHERE evaluation_id=?", (prow["latest_evaluation_id"],))
        ev = json.loads(ev_row["internal_json"])
        # the decision must be recent and from the active model
        if time.time() - ev_row["created_at"] > self.s.decision_ttl_seconds:
            self._transition(pid, "EXPIRED", EXECUTION, "DECISION_STALE")
            raise GovernanceError("DECISION_STALE", 409)
        if ev["model_version"] != self.engine.model_version or ev["model_sha256"] != self.engine.model_sha256:
            self._transition(pid, "EXPIRED", EXECUTION, "DECISION_MODEL_CHANGED")
            raise GovernanceError("DECISION_MODEL_CHANGED", 409)
        # check approvals here; ignore anything the agent claims
        level = ev["outputs"]["Required Approval Level"]
        approved = self.db.all("SELECT * FROM approvals WHERE proposal_id=? AND decision='APPROVE'", (pid,))
        if level == "NONE":
            ok = any(a["approver"] == "policy:auto" for a in approved)
        else:
            ok = any(a["level"] == level and not a["approver"].startswith("policy:") for a in approved)
        if not ok:
            raise GovernanceError("REQUIRED_APPROVAL_MISSING", 409)
        # re-check stock and prices (time of check vs. time of use)
        case_row = self._case(case_id)
        st = json.loads(case_row["structured_json"])
        result, facts = self._evaluate_internal(case_row, content["items"], content["requested_discount_percent"])
        price_now = round(float(result.outputs["Authorized Selling Price"]), 2)
        fit_now = self._customer_fit(st, facts, price_now)
        drift = []
        if facts.facts_version != ev["facts_version"]:
            if abs(price_now - ev["selling_price"]) > 0.005:
                drift.append("PRICE_CHANGED")
            if result.outputs["Authorization Outcome"] != ev["reason_code"]:
                drift.append("POLICY_OUTCOME_CHANGED")
        if fit_now["stock"] != "AVAILABLE":
            drift.append("STOCK_NO_LONGER_AVAILABLE")
        if fit_now["delivery"] != "WITHIN_DEADLINE" or fit_now["budget"] == "EXCEEDS_BUDGET":
            drift.append("CUSTOMER_CONSTRAINT_NO_LONGER_MET")
        if drift:
            self._transition(pid, "EXPIRED", EXECUTION, ",".join(drift))
            self.audit.record(EXECUTION, "finalize.revalidation_failed", case_id, proposal_id=pid, drift=drift)
            raise GovernanceError("REVALIDATION_FAILED", 409)
        # detokenize here and render from a fixed template
        customer = self.sys.customer(case_row["customer_id"])
        doc_id = self._seq("documents", "DOC")
        approvals = [dict(a) for a in approved]
        path, sha = render_commercial_proposal(self.s.document_dir, doc_id, customer, prow, content, ev, facts,
                                               approvals, self.sys.contract_status(case_row["customer_id"]))
        self.db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?)", (doc_id, pid, case_id, str(path), sha, time.time()))
        self._transition(pid, "FINALIZED", EXECUTION, doc_id)
        self.audit.record(EXECUTION, "proposal.finalized", case_id, proposal_id=pid, document_id=doc_id,
                          document_sha256=sha, decision_id=ev["decision_id"], approvals=[a["approver"] for a in approvals],
                          customer_narrative_supplied=bool(narrative))
        resp = {"status": "FINALIZED", "proposal_token": proposal_token,
                "document_token": self.vault.tokenize("document", doc_id, tenant=case_row["tenant"], case_id=case_id),
                "allowed_next_actions": ["AWAIT_TRANSMISSION_AUTHORIZATION"],
                "note": "Commercial document generated inside the trusted boundary. Transmission requires separate authorization."}
        if idem_key:
            self.db.execute("INSERT INTO idempotency VALUES(?,?,?,?,?)", (idem_key, session.agent_id, req_hash, canonical(resp), time.time()))
        return resp

    def execute(self, principal: dict, proposal_id: str) -> dict:
        """Send / execute the order. Separate principal, not reachable by the agent."""
        prow = self.db.one("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,))
        if not prow or prow["state"] != "FINALIZED":
            raise GovernanceError("PROPOSAL_NOT_FINALIZED", 409)
        self._transition(proposal_id, "EXECUTED", principal["id"], "transmitted to customer (simulated)")
        self.audit.record(principal["id"], "proposal.executed", prow["case_id"], proposal_id=proposal_id)
        return {"proposal_id": proposal_id, "state": "EXECUTED"}

    def escalate(self, session: AgentSession, case_id: str, reason: str) -> dict:
        self.db.execute("INSERT INTO escalations VALUES(?,?,?,?)", (case_id, reason[:500], session.agent_id, time.time()))
        self.audit.record(session.agent_id, "case.escalated", case_id, reason=reason[:500])
        return {"status": "ESCALATED", "allowed_next_actions": ["WAIT_FOR_HUMAN"]}
