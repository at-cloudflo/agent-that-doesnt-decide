"""Agent runner service. The only component that holds a model credential.

Each run gets a case token and a session token scoped to that case, and can only call the
agent-facing endpoints of the trusted API. No database, no customer data.

    TRUSTED_API_URL=http://trusted-api:8080 GOOGLE_API_KEY=... \
        uvicorn --factory agent.runner_service:get_app --port 8090

mode "llm"        ADK agent (agent/adk_agent.py), needs model credentials
mode "reference"  reference planner, no credentials needed
"""
from __future__ import annotations
import os
import time

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .reference_planner import run_case
from .tools import TrustedApiClient, tool_map


class RunRequest(BaseModel):
    case_token: str = Field(pattern=r"^case_[A-Za-z0-9_-]{10,64}$")
    session_token: str = Field(min_length=20, max_length=200)
    mode: str = Field(default="llm", pattern="^(llm|reference)$")


def llm_configured() -> bool:
    e = os.environ
    if e.get("GOOGLE_API_KEY") or e.get("GEMINI_API_KEY"):
        return True
    return e.get("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true") and bool(e.get("GOOGLE_CLOUD_PROJECT"))


def model_name() -> str:
    return os.environ.get("ADK_MODEL", "gemini-2.5-flash")


def _messages(events: list) -> list[dict]:
    """Model text and tool requests, in order. Tool results are in the trace."""
    out = []
    for e in events:
        for p in (e.content.parts if e.content and e.content.parts else []):
            if p.function_call is not None:
                out.append({"type": "tool_request", "tool": p.function_call.name, "args": dict(p.function_call.args or {})})
            elif p.text:
                out.append({"type": "text", "text": p.text[:2000]})
    return out


def create_app(http_factory=None, model=None) -> FastAPI:
    """`http_factory` and `model` are for tests."""
    app = FastAPI(title="NexaSupply agent runner (PoC)", version="0.1.0")
    api_url = os.environ.get("TRUSTED_API_URL", "http://localhost:8080")
    key = os.environ.get("NEXA_AGENT_RUNNER_KEY", "")
    factory = http_factory or (lambda: httpx.Client(base_url=api_url, timeout=30))

    @app.get("/healthz")
    def health():
        return {"status": "ok", "llm_configured": llm_configured() or model is not None, "model": model_name(), "trusted_api": api_url}

    @app.post("/run")
    def run(body: RunRequest, authorization: str = Header(default="")):
        if key and authorization != f"Bearer {key}":
            raise HTTPException(status_code=403, detail="FORBIDDEN")
        trace: list = []
        client = TrustedApiClient(factory(), body.session_token, trace)
        t0 = time.perf_counter()
        out = {"mode": body.mode, "model": None, "error": None, "messages": [], "usage": None, "blocked": []}
        if body.mode == "reference":
            out["model"] = "deterministic reference planner (not an LLM)"
            try:
                res = run_case(tool_map(client), body.case_token)
                out["planner_log"] = res.get("log", [])
            except Exception as e:
                out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        else:
            if not (llm_configured() or model is not None):
                raise HTTPException(status_code=409, detail="LLM_NOT_CONFIGURED")
            from .adk_agent import build_agent, run as adk_run, usage_totals
            out["model"] = getattr(model, "model", None) or model_name()
            try:
                events = adk_run(build_agent(client, body.case_token, model=model or model_name(), blocked=out["blocked"]), body.case_token)
                out["messages"], out["usage"] = _messages(events), usage_totals(events)
                errs = [f"{e.error_code}: {(e.error_message or '')[:200]}" for e in events if getattr(e, "error_code", None)]
                out["error"] = errs[0] if errs else None
            except Exception as e:
                out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        out["trace"] = trace
        out["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        out["tool_latency_ms"] = round(sum(t["ms"] for t in trace), 1)
        return out

    return app


def get_app():  # uvicorn --factory agent.runner_service:get_app
    return create_app()
