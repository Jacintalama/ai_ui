"""Notion through its hosted MCP server, as Connections and triage see it.

The chat's Connect Notion button, "Connect, then carry on" and the Notion
card all read /api/tasks/connections, so a sign-in has to show up THERE as
Notion being connected, and the one-click start has to lead to the sign-in
when this deployment has no Notion app of its own.

Only triage counts a sign-in as Notion. The agent form and skills read
routes_agents._connected_providers to mean "the built Notion connector
works", and it does not work without its own token.
"""
import asyncio

import pytest

import connections as C
import oauth_providers as O
import own_mcp_store
import routes_connections as R
import routes_own_mcp
from auth import CurrentUser

ME = CurrentUser(email="a@x.com")
NOTION = C.provider("notion")


@pytest.fixture
def world(monkeypatch):
    seen = {"hosts": set(), "removed": [], "rows": []}

    async def hosts(email):
        if isinstance(seen["hosts"], Exception):
            raise seen["hosts"]
        return set(seen["hosts"])

    async def list_for(email):
        return list(seen["rows"])

    async def remove(email, sid):
        seen["removed"].append((email, sid))
        return True

    monkeypatch.setattr(own_mcp_store, "signed_in_hosts", hosts)
    monkeypatch.setattr(own_mcp_store, "list_for", list_for)
    monkeypatch.setattr(own_mcp_store, "remove", remove)
    monkeypatch.delenv("OWN_MCP_OAUTH", raising=False)
    monkeypatch.setattr(O, "configured", lambda pid: False)
    return seen


def _notion_card(stored=None, hosts=frozenset()):
    return R._describe(NOTION, stored or {}, {}, mcp_hosts=hosts)


def test_notion_is_connected_via_mcp_after_a_sign_in(world):
    card = _notion_card(hosts={"mcp.notion.com"})
    assert card["connected"] is True and card["via"] == "mcp"
    assert card["account_label"] == "Signed in with Notion"


def test_a_pasted_token_stays_via_token_when_also_signed_in(world):
    stored = {"notion": {"account_label": "My workspace", "check_ok": True,
                         "checked_at": None, "updated_at": None}}
    card = _notion_card(stored, hosts={"mcp.notion.com"})
    assert card["connected"] is True and card["via"] == "token"
    assert card["account_label"] == "My workspace"


def test_nothing_connected_has_no_via(world):
    card = _notion_card()
    assert card["connected"] is False and "via" not in card


def test_notion_offers_one_click_without_a_client_id(world):
    assert _notion_card()["oauth"] is True


def test_switched_off_notion_falls_back_to_the_rest_sign_in(world, monkeypatch):
    monkeypatch.setenv("OWN_MCP_OAUTH", "0")
    assert _notion_card()["oauth"] is False


def test_other_apps_are_unchanged(world):
    card = R._describe(C.provider("github"), {}, {}, mcp_hosts={"mcp.notion.com"})
    assert card["connected"] is False and "via" not in card


def test_the_listing_reads_the_sign_ins(world, monkeypatch):
    async def no_db():
        raise RuntimeError("no db")
    monkeypatch.setattr(R, "_connect", no_db)
    world["hosts"] = {"mcp.notion.com"}
    got = asyncio.run(R.list_connections(ME))
    notion = next(c for c in got["connections"] if c["provider"] == "notion")
    assert notion["connected"] is True and notion["via"] == "mcp"


def test_a_failed_sign_in_read_still_lists(world, monkeypatch):
    async def no_db():
        raise RuntimeError("no db")
    monkeypatch.setattr(R, "_connect", no_db)
    world["hosts"] = RuntimeError("down")
    got = asyncio.run(R.list_connections(ME))
    notion = next(c for c in got["connections"] if c["provider"] == "notion")
    assert notion["connected"] is False


def test_notion_oauth_start_answers_the_own_mcp_url_without_a_client_id(
        world, monkeypatch):
    asked = []

    async def sign_in_url(email, label, url, response=None):
        asked.append((email, label, url))
        return "https://mcp.notion.com/authorize?x=1"
    monkeypatch.setattr(routes_own_mcp, "sign_in_url", sign_in_url)
    got = asyncio.run(R.oauth_start("notion", ME))
    assert got == {"url": "https://mcp.notion.com/authorize?x=1"}
    assert asked == [("a@x.com", "Notion", "https://mcp.notion.com/mcp")]


def test_with_a_client_id_it_keeps_the_rest_sign_in(world, monkeypatch):
    monkeypatch.setattr(O, "configured", lambda pid: pid == "notion")
    monkeypatch.setattr(O, "client_credentials", lambda pid: ("cid", "sec"))

    async def never(*a):
        raise AssertionError("the own-MCP sign-in must not be used")
    monkeypatch.setattr(routes_own_mcp, "sign_in_url", never)
    got = asyncio.run(R.oauth_start("notion", ME))
    assert "api.notion.com" in got["url"]


def test_disconnecting_notion_removes_the_signed_in_server(world, monkeypatch):
    class Conn:
        async def execute(self, *a):
            return "DELETE 0"

        async def close(self):
            pass

    async def connect():
        return Conn()
    monkeypatch.setattr(R, "_connect", connect)
    world["rows"] = [{"id": "n1", "host": "mcp.notion.com"},
                     {"id": "x1", "host": "mcp.example.com"}]
    asyncio.run(R.disconnect("notion", ME))
    assert world["removed"] == [("a@x.com", "n1")]


# --- triage ----------------------------------------------------------------

def test_triage_counts_a_notion_sign_in(world, monkeypatch):
    import routes_agent_turn as rt
    import routes_agents

    async def pick_apps(email, text, context=""):
        return [("notion", 0.95)]

    async def connected(email, strict=False):
        return {"gmail"}

    monkeypatch.setattr(rt, "_assistant_on", lambda: True)
    monkeypatch.setattr(rt.agent_llm, "can_run", lambda agent: True)
    monkeypatch.setattr(rt.agent_jev, "pick_apps", pick_apps)
    monkeypatch.setattr(routes_agents, "_connected_providers", connected)
    world["hosts"] = {"mcp.notion.com"}

    class Body:
        user_email = "a@x.com"
        messages = [{"role": "user", "content": "save my notes in notion"}]
    got = asyncio.run(rt._triage_pick(Body(), "save my notes in notion"))
    assert got["connected"] == {"gmail", "notion"}


def test_connected_providers_does_not_count_a_sign_in(world):
    """It is read as "the built Notion connector works", which it does not
    without its own token. A database that is not there reads as nothing."""
    import routes_agents
    world["hosts"] = {"mcp.notion.com"}
    assert "notion" not in asyncio.run(routes_agents._connected_providers("a@x.com"))
