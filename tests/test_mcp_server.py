"""MCP layer, through a real in-memory MCP client."""

from __future__ import annotations

import json

import httpx
import pytest
from mcp.client.client import Client

from gateway.config import GatewaySettings
from gateway.core import Gateway
from gateway.playbooks import load_playbooks
from gateway.server import build_server


@pytest.fixture
def server(app, tmp_path):
    settings = GatewaySettings(api_url="http://backend.test")
    gw = Gateway(settings, transport=httpx.ASGITransport(app=app))
    return build_server(settings, gw)


def _payload(result) -> dict | list:
    sc = result.structured_content
    if sc is not None:
        return sc["result"] if set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


async def test_no_tool_accepts_an_org_id_argument_except_select_org(server):
    async with Client(server) as c:
        tools = (await c.list_tools()).tools
    for tool in tools:
        props = tool.input_schema.get("properties", {})
        assert ("org_id" in props) == (tool.name == "select_org"), tool.name


async def test_end_to_end_select_then_query(server):
    async with Client(server) as c:
        blocked = _payload(await c.call_tool("pipeline_health", {}))
        assert blocked["error"]["code"] == "ORG_NOT_SELECTED"

        selected = _payload(await c.call_tool("select_org", {"org_id": "acme-eu"}))
        assert selected["selected"] == "acme-eu"
        assert {p["name"] for p in selected["playbooks"]} >= {"triage-failing-pipelines", "pii-audit"}

        health = _payload(await c.call_tool("pipeline_health", {"status": "degraded"}))
        assert health["_rbac"]["org_id"] == "acme-eu"
        assert all(i["verdict"] == "degraded" for i in health["data"]["items"])


async def test_playbooks_are_listed_and_loadable(server):
    async with Client(server) as c:
        names = {p["name"] for p in _payload(await c.call_tool("list_playbooks", {}))}
        book = _payload(await c.call_tool("load_playbook", {"name": "pii-audit"}))
        missing = _payload(await c.call_tool("load_playbook", {"name": "nope"}))
    assert "pii-audit" in names
    assert "describe_dataset" in book["instructions"]
    assert missing["error"]["code"] == "NOT_FOUND"


def test_malformed_playbooks_are_skipped_not_fatal(tmp_path):
    (tmp_path / "good.md").write_text("---\nname: good\ndescription: fine\n---\nbody")
    (tmp_path / "no-front-matter.md").write_text("just text")
    (tmp_path / "no-description.md").write_text("---\nname: x\n---\nbody")
    assert set(load_playbooks(tmp_path)) == {"good"}
    assert load_playbooks(tmp_path / "missing") == {}
