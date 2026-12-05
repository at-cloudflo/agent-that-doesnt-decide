import json
import pathlib
import tempfile

import pytest
from fastapi.testclient import TestClient

from nexasupply.api import create_app
from nexasupply.config import reset_settings
from agent.tools import TrustedApiClient, tool_map

NEXA_REQUEST = ("We are opening three new offices. We need 150 laptops, 150 monitors and 50 docking stations. "
                "Our maximum budget is $150,000. Everything must be delivered within two weeks. Alternative brands "
                "are acceptable if the technical specifications are equivalent. Contact: buyer@example.com, +1-555-0100.")
INTAKE = {"Authorization": "Bearer intake-demo-key"}


def make_app(**overrides):
    d = pathlib.Path(tempfile.mkdtemp())
    s = reset_settings(db_path=str(d / "t.db"), document_dir=d / "docs", **overrides)
    app = create_app(s)
    return app, TestClient(app)


@pytest.fixture
def app_client():
    return make_app()


@pytest.fixture
def http(app_client):
    return app_client[1]


@pytest.fixture
def container(app_client):
    return app_client[0].state.container


def open_case(http, customer_id="CRM-87329", text=NEXA_REQUEST):
    r = http.post("/cases", json={"customer_id": customer_id, "request_text": text}, headers=INTAKE)
    assert r.status_code == 201, r.text
    return r.json()


def agent_tools(http, case, trace=None):
    return tool_map(TrustedApiClient(http, case["agent_session_token"], trace if trace is not None else []))


def agent_io_text(container, case_id=None):
    rows = container.db.all("SELECT payload_json FROM agent_io_log" + (" WHERE case_id=?" if case_id else ""),
                            (case_id,) if case_id else ())
    return "\n".join(r["payload_json"] for r in rows)
