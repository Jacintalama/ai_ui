"""A 403 from the site a tool reached is a failure, not a refusal (2026-12-14).

Live, cron 21e0c300 from 2026-12-03 to 12-12: web_search ran, the first
web_scrape ran, and the second was marked REFUSED seven times. mcp-proxy's
log: web_scrape of a philstar.com article, "Response: 403", passed on from
mcp-web-search, which passes on what the site answered. The executor read
every 403 as "you do not have access", and a cron refused twice in a row is
told to "let it make changes", which can never help a site that blocks
readers. The proxy's own refusal always says "does not have access to
server" (or tenant); only that stays a refusal.
"""
import json
from unittest.mock import AsyncMock, patch

import pytest

import agent_activity
import agent_tools as T


class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.text = json.dumps(payload) if payload is not None else ""

    def json(self):
        return json.loads(self.text) if self.text else {}


async def _run(status, payload, tool="web-search_web_scrape"):
    async def post(url, json=None, headers=None, timeout=None):
        return _Resp(status, payload)
    outcome = T.ToolOutcome()
    call = {"id": "c1", "function": {"name": "call_tool", "arguments": json.dumps(
        {"tool_name": tool, "arguments": {"url": "https://news.example.com/a"}})}}
    with patch("agent_tools._load_native_tool_source", new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json", new=post):
        out = await T.execute_tool_call(call, "owner@example.com", outcome=outcome)
    return out, outcome.status


async def test_a_site_that_turns_the_scraper_away_is_a_failure():
    out, status = await _run(403, {"detail": "Server web-search returned: "
                                             '{"detail":"Failed to fetch URL: 403"}'})
    assert status == agent_activity.STEP_FAILED
    assert "web-search_web_scrape" in out and "not the person's access" in out


@pytest.mark.parametrize("detail", [
    "User owner@example.com does not have access to server 'web-search'",
    "User owner@example.com does not have access to tenant 'acme'",
])
async def test_our_own_no_access_is_still_a_refusal(detail):
    out, status = await _run(403, {"detail": detail})
    assert status == agent_activity.STEP_REFUSED
    assert "You do not have access" in out


async def test_a_403_with_nothing_to_read_stays_a_refusal():
    out, status = await _run(403, None)
    assert status == agent_activity.STEP_REFUSED


@pytest.mark.parametrize("body, ours", [
    ("User a@b.c does not have access to server 'x'", True),
    ('{"detail":"User a@b.c does not have access to tenant \'t\'"}', True),
    ('{"detail":"Failed to fetch URL: 403"}', False),
    ('{"detail":"Brave Search API error: forbidden"}', False),
    ("", True),
    (None, True),
])
def test_whose_403_it_is(body, ours):
    assert T.denied_by_us(body) is ours
