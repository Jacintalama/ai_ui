"""Whether a tool exists for this person, asked of mcp-proxy's describe_tools
before a write is put to them as a question (2026-12-01)."""
import httpx
import pytest
import respx

import agent_tools as T


@pytest.fixture(autouse=True)
def proxy(monkeypatch):
    monkeypatch.setattr(T, "_proxy_url", lambda: "http://proxy.test")


@respx.mock
async def test_a_described_tool_exists():
    respx.post("http://proxy.test/meta/describe_tools").mock(
        return_value=httpx.Response(200, json={"tools": [
            {"tool_name": "x", "description": "d", "request_body": {}}]}))
    assert await T.tool_exists("a@x.com", "x") is True


@pytest.mark.parametrize("error", ["Tool not found", "Access denied"])
@respx.mock
async def test_not_found_or_not_theirs_does_not_exist(error):
    route = respx.post("http://proxy.test/meta/describe_tools").mock(
        return_value=httpx.Response(200, json={"tools": [
            {"tool_name": "x", "error": error}]}))
    assert await T.tool_exists("a@x.com", "x") is False
    assert route.calls.last.request.headers["X-User-Email"] == "a@x.com"


@respx.mock
async def test_an_unreachable_proxy_is_not_an_answer():
    respx.post("http://proxy.test/meta/describe_tools").mock(
        side_effect=httpx.ConnectError("down"))
    assert await T.tool_exists("a@x.com", "x") is None
    respx.post("http://proxy.test/meta/describe_tools").mock(
        return_value=httpx.Response(500))
    assert await T.tool_exists("a@x.com", "x") is None
