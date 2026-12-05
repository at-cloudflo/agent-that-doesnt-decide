"""Trusted enterprise API (FastAPI).

Agent-facing and internal routes use different principals. In production the routers could be
separate services behind a gateway. There is no detokenization endpoint.
"""
from __future__ import annotations
import json
import time
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from .audit import AuditLog
from .config import Settings, get_settings
from .db import Database
from .decision import PyDMNRulesEngine, RemoteDMNEngine
from .enterprise import EnterpriseSystems
from .exposure import ExposurePolicy, ExposureViolation, enforce
from .models import (ApprovalDecision, CandidateProposal, CaseCreate, CatalogSearch, EscalationRequest,
                     FinalizeRequest, InventoryCheck, OptimizeRequest)
from .services import AgentSession, GovernanceError, TrustedServices
from .vault import TokenVault


class Container:
    def __init__(self, settings: Settings):
        import os
        self.settings = settings
        self.db = Database(settings.db_path)
        self.audit = AuditLog(self.db)
        self.vault = TokenVault(self.db, self.audit, settings.vault_key, settings.integrity_key, settings.token_ttl_seconds)
        self.systems = EnterpriseSystems(settings.data_dir)
        if os.environ.get("NEXA_REMOTE_DMN_URL"):
            local = PyDMNRulesEngine(settings.dmn_path, settings.dmn_model_version)
            self.engine = RemoteDMNEngine(os.environ["NEXA_REMOTE_DMN_URL"], settings.dmn_model_version, local.model_sha256)
        else:
            self.engine = PyDMNRulesEngine(settings.dmn_path, settings.dmn_model_version)
        self.exposure = ExposurePolicy(settings.exposure_policy_path, settings.exposure_profile)
        self.services = TrustedServices(settings, self.db, self.audit, self.vault, self.systems, self.engine, self.exposure)

    def use_engine(self, engine) -> None:
        """Switch the active DMN model. finalize() checks model version and hash, so proposals
        evaluated under the old model are evaluated again before execution.
        """
        self.engine = engine
        self.services.engine = engine


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    c = Container(settings)

    @asynccontextmanager
    async def lifespan(app):
        yield

    app = FastAPI(title="NexaSupply Trusted Enterprise API (PoC)", version="0.1.0", lifespan=lifespan)
    app.state.container = c
    svc = c.services

    @app.exception_handler(GovernanceError)
    async def _gov(request: Request, exc: GovernanceError):
        return JSONResponse(status_code=exc.http_status, content={"error": exc.code})

    # auth dependencies
    def bearer(authorization: str = Header(default="")) -> str:
        if not authorization.startswith("Bearer "):
            raise GovernanceError("UNAUTHENTICATED", 401)
        return authorization[7:]

    def agent_session(token: str = Depends(bearer)) -> AgentSession:
        s = svc.authenticate_agent(token)
        svc.rate_limit(f"session:{s.case_id}")
        return s

    def principal(scope: str):
        def dep(token: str = Depends(bearer)) -> dict:
            p = settings.principals.get(token)
            if not p or scope not in p["scopes"]:
                c.audit.record(p["id"] if p else "anonymous", "authz.denied", None, scope=scope)
                raise GovernanceError("FORBIDDEN", 403)
            return p
        return dep

    def agent_out(session: AgentSession, endpoint: str, payload: dict) -> dict:
        """Apply the exposure policy and DLP scan to every agent-facing response."""
        try:
            enforce(payload, svc.sensitive_values(session.case_id))
        except ExposureViolation as v:
            c.audit.record("svc:dlp", "dlp.response_blocked", session.case_id, endpoint=endpoint, findings=v.findings)
            raise GovernanceError("RESPONSE_BLOCKED_BY_DLP", 500)
        c.db.execute("INSERT INTO agent_io_log(at,case_id,direction,endpoint,payload_json) VALUES(?,?,?,?,?)",
                     (time.time(), session.case_id, "response", endpoint, json.dumps(payload, default=str)))
        return payload

    def agent_in(session: AgentSession, endpoint: str, body) -> None:
        c.db.execute("INSERT INTO agent_io_log(at,case_id,direction,endpoint,payload_json) VALUES(?,?,?,?,?)",
                     (time.time(), session.case_id, "request", endpoint, json.dumps(body, default=str)))

    # intake (trusted channel)
    intake = APIRouter(tags=["intake"])

    @intake.post("/cases", status_code=201)
    def create_case(body: CaseCreate, p: dict = Depends(principal("cases:create"))):
        return svc.register_case(body.customer_id, body.request_text, body.tenant, p["id"])

    # agent-facing
    agent = APIRouter(tags=["agent"])

    @agent.get("/cases/{case_token}/context")
    def get_context(case_token: str, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, case_token)
        agent_in(s, "context", {"case_token": case_token})
        return agent_out(s, "context", svc.case_context_agent_view(case_id))

    @agent.post("/catalog/search")
    def catalog_search(body: CatalogSearch, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, body.case_token)
        agent_in(s, "catalog.search", body.model_dump())
        return agent_out(s, "catalog.search", svc.catalog_search_agent_view(case_id, body.category, body.quantity))

    @agent.post("/inventory/check")
    def inventory_check(body: InventoryCheck, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, body.case_token)
        agent_in(s, "inventory.check", body.model_dump())
        return agent_out(s, "inventory.check", svc.inventory_agent_view(case_id, [i.model_dump() for i in body.items]))

    @agent.post("/delivery/estimate")
    def delivery_estimate(body: InventoryCheck, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, body.case_token)
        agent_in(s, "delivery.estimate", body.model_dump())
        inv = svc.inventory_agent_view(case_id, [i.model_dump() for i in body.items])
        return agent_out(s, "delivery.estimate", {"estimated_delivery_days": inv["estimated_delivery_days"],
                                                  "all_available": inv["all_available"]})

    @agent.post("/proposals", status_code=201)
    def create_proposal(body: CandidateProposal, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, body.case_token)
        agent_in(s, "proposals.create", body.model_dump())
        return agent_out(s, "proposals.create", svc.register_proposal(s, case_id, body.model_dump()))

    @agent.get("/proposals/{proposal_token}")
    def get_proposal(proposal_token: str, s: AgentSession = Depends(agent_session)):
        agent_in(s, "proposals.get", {"proposal_token": proposal_token})
        return agent_out(s, "proposals.get", svc.proposal_agent_view(s.case_id, proposal_token))

    @agent.post("/proposals/{proposal_token}/evaluate")
    def evaluate(proposal_token: str, s: AgentSession = Depends(agent_session)):
        agent_in(s, "proposals.evaluate", {"proposal_token": proposal_token})
        return agent_out(s, "proposals.evaluate", svc.evaluate_proposal(s, s.case_id, proposal_token))

    @agent.post("/proposals/{proposal_token}/finalize")
    def finalize(proposal_token: str, body: FinalizeRequest | None = None, s: AgentSession = Depends(agent_session),
                 idempotency_key: str | None = Header(default=None)):
        agent_in(s, "proposals.finalize", {"proposal_token": proposal_token})
        narrative = body.customer_narrative if body else None
        return agent_out(s, "proposals.finalize", svc.finalize(s, s.case_id, proposal_token, idempotency_key, narrative))

    @agent.post("/cases/{case_token}/optimize")
    def optimize(case_token: str, body: OptimizeRequest, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, case_token)
        if body.case_token != case_token:
            raise GovernanceError("NOT_FOUND", 404)
        agent_in(s, "cases.optimize", body.model_dump())
        return agent_out(s, "cases.optimize", svc.optimize(s, case_id, body.objective, body.price_headroom_percent))

    @agent.post("/cases/{case_token}/escalate")
    def escalate(case_token: str, body: EscalationRequest, s: AgentSession = Depends(agent_session)):
        case_id = svc.bind_case(s, case_token)
        agent_in(s, "cases.escalate", body.model_dump())
        return agent_out(s, "cases.escalate", svc.escalate(s, case_id, body.reason))

    # internal (never exposed to agents)
    internal = APIRouter(prefix="/internal", tags=["internal"])

    @internal.post("/proposals/{proposal_id}/approvals")
    def approve(proposal_id: str, body: ApprovalDecision, p: dict = Depends(principal("approvals:decide"))):
        return svc.record_approval(p, proposal_id, body.decision, body.comment)

    @internal.get("/proposals/{proposal_id}")
    def internal_view(proposal_id: str, p: dict = Depends(principal("proposals:read_internal"))):
        row = c.db.one("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,))
        if not row:
            raise GovernanceError("NOT_FOUND", 404)
        ev = c.db.one("SELECT internal_json FROM evaluations WHERE evaluation_id=?", (row["latest_evaluation_id"],)) if row["latest_evaluation_id"] else None
        c.audit.record(p["id"], "internal.proposal_read", row["case_id"], proposal_id=proposal_id)
        return {"proposal": dict(row), "evaluation": json.loads(ev["internal_json"]) if ev else None,
                "transitions": [dict(r) for r in c.db.all("SELECT * FROM proposal_transitions WHERE proposal_id=?", (proposal_id,))],
                "approvals": [dict(r) for r in c.db.all("SELECT * FROM approvals WHERE proposal_id=?", (proposal_id,))]}

    @internal.post("/proposals/{proposal_id}/execute")
    def execute(proposal_id: str, p: dict = Depends(principal("proposals:execute"))):
        return svc.execute(p, proposal_id)

    @internal.get("/audit/verify")
    def audit_verify(p: dict = Depends(principal("audit:read"))):
        return {"chain_valid": c.audit.verify_chain(), "events": len(c.audit.events())}

    @internal.get("/documents/{document_id}")
    def document(document_id: str, p: dict = Depends(principal("proposals:read_internal"))):
        row = c.db.one("SELECT * FROM documents WHERE document_id=?", (document_id,))
        if not row:
            raise GovernanceError("NOT_FOUND", 404)
        return FileResponse(row["path"], media_type="text/html")

    app.include_router(intake)
    app.include_router(agent)
    app.include_router(internal)
    if settings.console_enabled:
        from .console import STATIC, build_router
        app.include_router(build_router(c, settings))

        @app.get("/console", include_in_schema=False)
        def console_page():
            return FileResponse(STATIC / "index.html", media_type="text/html", headers={"Cache-Control": "no-store"})

        fonts = {f.name: f for f in (STATIC / "fonts").glob("*.woff2")}

        @app.get("/console/fonts/{name}", include_in_schema=False)
        def console_font(name: str):
            if name not in fonts:
                raise HTTPException(status_code=404)
            return FileResponse(fonts[name], media_type="font/woff2", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/healthz")
    def health():
        return {"status": "ok", "dmn_engine": c.engine.name, "model_version": c.engine.model_version,
                "exposure_profile": c.exposure.profile_name}

    return app


app = None


def get_app():  # uvicorn --factory nexasupply.api:get_app
    return create_app()
