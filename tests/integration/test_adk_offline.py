"""Runs the real ADK runner, callbacks and tools with a scripted model, so the wiring is
tested without model access.
"""
from typing import AsyncGenerator

import pytest

adk = pytest.importorskip("google.adk")
from google.adk.models import BaseLlm, LlmRequest, LlmResponse  # noqa: E402
from google.genai import types  # noqa: E402

from agent.adk_agent import build_agent, run  # noqa: E402
from agent.tools import TrustedApiClient  # noqa: E402
from tests.conftest import open_case  # noqa: E402


class ScriptedLlm(BaseLlm):
    model: str = "scripted-test-model"
    script: list = []
    seen_requests: list = []

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        self.seen_requests.append(llm_request)
        n = sum(1 for c in llm_request.contents for p in (c.parts or []) if p.function_response is not None)
        if n < len(self.script):
            name, args = self.script[n]
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))]))
        else:
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text="Escalated for clarification.")]))


def test_adk_runner_executes_governed_tools(http, container):
    case = open_case(http)
    ct = case["case_token"]
    trace, blocked = [], []
    llm = ScriptedLlm(script=[("get_case_context", {"case_token": ct}),
                              ("search_product_catalog", {"case_token": ct, "category": "laptop", "quantity": 150}),
                              ("escalate_to_human", {"case_token": ct, "reason": "demo"})])
    agent = build_agent(TrustedApiClient(http, case["agent_session_token"], trace), ct, model=llm, blocked=blocked)
    run(agent, ct)
    assert [t["tool"] for t in trace] == ["get_case_context", "search_product_catalog", "escalate_to_human"]
    assert all(t["http_status"] < 300 for t in trace)
    assert blocked == []
    # every request that reached the "model" is free of canaries and identifiers
    text = "\n".join(str(r.contents) for r in llm.seen_requests)
    for forbidden in ["CANARY-", "CRM-87329", "buyer@example.com", "Example Industries", "INTERNAL-SKU"]:
        assert forbidden not in text


def test_adk_tool_guard_blocks_foreign_case_token(http):
    case = open_case(http)
    other = open_case(http, customer_id="CRM-10442")
    trace, blocked = [], []
    llm = ScriptedLlm(script=[("get_case_context", {"case_token": other["case_token"]})])
    agent = build_agent(TrustedApiClient(http, case["agent_session_token"], trace), case["case_token"], model=llm, blocked=blocked)
    run(agent, case["case_token"])
    assert trace == []  # never reached the API
    assert blocked and blocked[0]["reason"] == "CASE_BINDING"
