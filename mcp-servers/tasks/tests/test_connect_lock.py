"""A one-click sign-in finishes only in the browser that started it (2026-12-01).

Without this, the state alone named the person. Somebody could start a
Notion sign-in on their OWN account, keep the approval link, and send it to
anyone; whoever approved it attached their Notion (which can write) to the
sender's account. That person need not even use this platform.

So starting a sign-in sets a cookie in that browser, named for the state,
and the return page refuses without it. The rest of the suite runs with the
lock off (conftest), so these tests turn it on themselves.
"""
import time
import urllib.parse

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from starlette.requests import Request

import connect_attempt as CA
import connect_lock as L
import oauth_providers as O
import own_mcp_oauth
import routes_connections as R
import routes_own_mcp as ROWN

STATE = "s-" + "x" * 30


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("CONNECT_LOCK", "1")
    O.STATES.clear()
    own_mcp_oauth._PENDING.clear()


def _request(cookies: dict) -> Request:
    header = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return Request({"type": "http", "method": "GET", "path": "/",
                    "headers": [(b"cookie", header.encode())] if header else []})


# --- the lock itself --------------------------------------------------------

def test_the_lock_is_on_unless_switched_off(monkeypatch):
    monkeypatch.delenv("CONNECT_LOCK", raising=False)
    assert L.ENABLED() is True
    monkeypatch.setenv("CONNECT_LOCK", "0")
    assert L.ENABLED() is False


def test_arming_sets_a_short_lived_cookie_scripts_cannot_read(on):
    resp = Response()
    L.arm(resp, STATE)
    cookie = resp.headers["set-cookie"]
    assert cookie.startswith(L.cookie_name(STATE) + "=")
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Max-Age=900", "Path=/"):
        assert part.lower() in cookie.lower(), cookie
    assert STATE not in cookie, "the state itself never goes in the cookie"


def test_the_browser_that_started_passes(on):
    resp = Response()
    L.arm(resp, STATE)
    name, value = resp.headers["set-cookie"].split(";")[0].split("=", 1)
    assert L.passes(_request({name: value}), STATE) is True


@pytest.mark.parametrize("cookies", [
    {}, {"other": "1"}, {"aiui_connect_" + "0" * 16: "nope"}])
def test_any_other_browser_is_refused(on, cookies):
    assert L.passes(_request(cookies), STATE) is False


def test_a_cookie_for_another_sign_in_does_not_pass(on):
    resp = Response()
    L.arm(resp, "another-state")
    name, value = resp.headers["set-cookie"].split(";")[0].split("=", 1)
    assert L.passes(_request({name: value}), STATE) is False


def test_no_request_or_no_state_is_refused(on):
    assert L.passes(None, STATE) is False
    assert L.passes(_request({}), "") is False


def test_switched_off_everything_passes(monkeypatch):
    monkeypatch.setenv("CONNECT_LOCK", "0")
    assert L.passes(None, STATE) is True


# --- the routes -------------------------------------------------------------------

@pytest.fixture
def app(on, monkeypatch):
    recorded = []

    async def record(email, provider, stage, status=None):
        recorded.append((email, provider, stage))
    monkeypatch.setattr(CA, "record", record)
    monkeypatch.setattr(O, "configured", lambda pid: True)

    def creds(pid):
        recorded.append(("creds", pid))
        return ("cid", "secret")
    monkeypatch.setattr(O, "client_credentials", creds)
    a = FastAPI()
    a.include_router(R.router, prefix="/api/tasks")
    a.include_router(R.public_router)
    with TestClient(a) as c:
        yield c, recorded


def _state_of(url: str) -> str:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["state"]


def test_starting_a_connect_arms_the_browser(app):
    c, _ = app
    r = c.get("/api/tasks/connections/airtable/oauth/start",
              headers={"X-User-Email": "a@x.com"})
    assert r.status_code == 200
    state = _state_of(r.json()["url"])
    assert L.cookie_name(state) + "=" in r.headers["set-cookie"]


def test_a_callback_from_another_browser_saves_nothing(app):
    c, recorded = app
    state = O.STATES.mint("a@x.com", verifier="v")
    r = c.get("/connect/airtable/callback", params={"code": "c", "state": state})
    assert L.OTHER_BROWSER in r.text
    assert ("a@x.com", "airtable", "other_browser") in recorded
    assert ("creds", "airtable") not in recorded, "nothing was exchanged"
    assert O.STATES.take(state) is None, "and the state is spent"


def test_the_browser_that_started_gets_past_the_lock(app):
    c, recorded = app
    state = O.STATES.mint("a@x.com", verifier="v")
    resp = Response()
    L.arm(resp, state)
    name, value = resp.headers["set-cookie"].split(";")[0].split("=", 1)
    c.get("/connect/airtable/callback", params={"code": "c", "state": state},
          headers={"Cookie": f"{name}={value}"})
    assert ("creds", "airtable") in recorded


def test_trello_finishing_from_another_browser_saves_nothing(app):
    c, _ = app
    state = O.STATES.mint("a@x.com")
    r = c.post("/api/tasks/connections/trello/oauth/token",
               json={"state": state, "fragment": "token=" + "a" * 64})
    assert r.json()["ok"] is False and L.OTHER_BROWSER in r.json()["message"]


# --- your own MCP server ---------------------------------------------------------------

@pytest.fixture
def own(on, monkeypatch):
    added = []

    async def start(email, label, url, resource_metadata=""):
        state = O.STATES.mint(email, verifier="v")
        own_mcp_oauth._PENDING[state] = ({"label": label, "url": url,
                                          "issuer": "https://mcp.notion.com"},
                                         time.time() + 900)
        return "https://mcp.notion.com/authorize?state=" + urllib.parse.quote(state)

    async def problem(*a, **k):
        return ""

    async def none(*a, **k):
        return []

    async def exchange(*a, **k):
        added.append("exchanged")
        raise AssertionError("must not exchange")
    monkeypatch.setattr(ROWN.own_mcp_oauth, "start", start)
    monkeypatch.setattr(ROWN.own_mcp_oauth, "exchange", exchange)
    monkeypatch.setattr(ROWN.host_guard, "problem", problem)
    monkeypatch.setattr(ROWN.store, "list_for", none)
    a = FastAPI()
    a.include_router(ROWN.router, prefix="/api/tasks")
    a.include_router(ROWN.public_router)
    with TestClient(a) as c:
        yield c, added


def test_own_mcp_sign_in_arms_the_browser_and_refuses_another(own):
    c, added = own
    r = c.post("/api/tasks/own-mcp/oauth/start", headers={"X-User-Email": "a@x.com"},
               json={"label": "Notion", "url": "https://mcp.notion.com/mcp"})
    state = _state_of(r.json()["url"])
    assert L.cookie_name(state) + "=" in r.headers["set-cookie"]
    back = c.get("/connect/own-mcp/callback", params={"code": "c", "state": state})
    assert L.OTHER_BROWSER in back.text and added == []
