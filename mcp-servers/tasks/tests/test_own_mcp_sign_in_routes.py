"""The sign-in routes: start, the public callback, and Test and Save on a
server that asks the person to sign in.

The callback is public: Notion sends the browser back with no session we can
trust. So the person is the one named by the state, minted when THEY pressed
Sign in, spendable once. Nothing in the query can name somebody else.
"""
import asyncio
import pathlib
import time

import pytest

import oauth_providers as O
import own_mcp_client
import own_mcp_oauth
import routes_own_mcp as R
from test_own_mcp_routes import A, env  # noqa: F401

NOTION = "https://mcp.notion.com/mcp"
PENDING = {"label": "Notion", "url": NOTION, "issuer": "https://mcp.notion.com",
           "token_endpoint": "https://mcp.notion.com/token", "resource": NOTION,
           "client_id": "cid", "client_secret": "", "auth_method": "none"}
ME = {"X-User-Email": A}


@pytest.fixture
def signin(env, monkeypatch):
    c, store, seen = env
    c.app.include_router(R.public_router)
    O.STATES.clear()
    own_mcp_oauth._PENDING.clear()
    monkeypatch.delenv("OWN_MCP_OAUTH", raising=False)
    seen["exchanges"] = []

    async def exchange(pending, code, verifier):
        seen["exchanges"].append((code, verifier))
        n = len(seen["exchanges"])
        return {"token": f"AT{n}", "refresh_token": f"RT{n}", "expires_at": 0}

    async def start(email, label, url, resource_metadata=""):
        seen["started"] = (email, label, url)
        return "https://mcp.notion.com/authorize?state=s"

    async def discover(url, label, resource_metadata=""):
        if seen.get("no_sign_in"):
            raise own_mcp_oauth.NoSignIn(own_mcp_oauth.cannot(label))
        return object()

    monkeypatch.setattr(R.own_mcp_oauth, "exchange", exchange)
    monkeypatch.setattr(R.own_mcp_oauth, "start", start)
    monkeypatch.setattr(R.own_mcp_oauth, "discover", discover)
    return c, store, seen


def _state(email=A):
    state = O.STATES.mint(email, verifier="VERIFIER")
    own_mcp_oauth._PENDING[state] = (dict(PENDING), time.time() + 900)
    return state


def _back(c, **params):
    return c.get("/connect/own-mcp/callback", params=params)


def test_start_returns_the_authorize_url(signin):
    c, _, seen = signin
    r = c.post("/own-mcp/oauth/start", headers=ME,
               json={"label": "Notion", "url": NOTION})
    assert r.status_code == 200
    assert r.json() == {"url": "https://mcp.notion.com/authorize?state=s"}
    assert seen["started"] == (A, "Notion", NOTION)


def test_start_is_refused_when_switched_off(signin, monkeypatch):
    c, _, seen = signin
    monkeypatch.setenv("OWN_MCP_OAUTH", "0")
    r = c.post("/own-mcp/oauth/start", headers=ME,
               json={"label": "Notion", "url": NOTION})
    assert r.status_code == 503 and "started" not in seen


def test_start_refuses_a_bad_address(signin):
    c, _, seen = signin
    r = c.post("/own-mcp/oauth/start", headers=ME,
               json={"label": "Notion", "url": "http://mcp.notion.com/mcp"})
    assert r.status_code == 400 and "started" not in seen


def test_the_callback_stores_a_row_for_the_person_in_the_state(signin):
    c, store, seen = signin
    r = _back(c, code="C1", state=_state(), email="b@x.com")
    assert r.status_code == 200 and "aiuiOauth" in r.text
    assert "Signed in to Notion" in r.text
    [row] = store.rows.values()
    assert row["email"] == A and row["auth"] == "oauth" and row["slug"] == "notion"
    assert seen["exchanges"] == [("C1", "VERIFIER")]
    secrets = asyncio.run(store.secrets_of(A, row["id"]))
    assert secrets["token"] == "AT1" and secrets["refresh_token"] == "RT1"
    assert secrets["token_endpoint"] == PENDING["token_endpoint"]
    assert secrets["client_id"] == "cid"


@pytest.mark.parametrize("which", ["spent", "expired", "missing", "forged"])
def test_a_bad_state_stores_nothing(signin, which):
    c, store, seen = signin
    state = _state()
    if which == "spent":
        own_mcp_oauth.take_pending(state)
    elif which == "expired":
        own_mcp_oauth._PENDING[state] = (dict(PENDING), time.time() - 1)
    elif which == "missing":
        state = ""
    else:
        state = "made-up"
    r = _back(c, code="C1", state=state)
    assert "That sign-in expired. Start it again from Connections." in r.text
    assert store.rows == {} and seen["exchanges"] == []


def test_cancel_stores_nothing_and_says_so(signin):
    c, store, seen = signin
    state = _state()
    r = _back(c, error="access_denied", state=state)
    assert "Sign-in was cancelled." in r.text and store.rows == {}
    assert own_mcp_oauth.take_pending(state) is None, "the state is spent"


def test_a_wrong_iss_stores_nothing(signin):
    c, store, seen = signin
    _back(c, code="C1", state=_state(), iss="https://evil.example")
    assert store.rows == {} and seen["exchanges"] == []


def test_signing_in_again_replaces_the_tokens_on_the_same_row(signin):
    c, store, seen = signin
    _back(c, code="C1", state=_state())
    _back(c, code="C2", state=_state())
    assert len(store.rows) == 1
    sid = next(iter(store.rows))
    assert asyncio.run(store.secrets_of(A, sid))["token"] == "AT2"


def test_signing_in_again_brings_an_ended_login_back(signin):
    c, store, seen = signin
    _back(c, code="C1", state=_state())
    row = next(iter(store.rows.values()))
    row["login_ok"] = False
    _back(c, code="C2", state=_state())
    assert row["login_ok"] is True


def test_the_card_never_carries_a_token(signin):
    c, store, seen = signin
    _back(c, code="C1", state=_state())
    body = c.get("/own-mcp/servers", headers=ME).text
    assert "AT1" not in body and "RT1" not in body
    card = c.get("/own-mcp/servers", headers=ME).json()["servers"][0]
    assert card["auth"] == "oauth" and card["login_ok"] is True


def test_test_and_save_answer_sign_in_on_a_401_with_metadata(signin):
    c, store, seen = signin
    seen["list_result"] = own_mcp_client.LoginNeeded("no", "https://x/meta")
    body = {"label": "Notion", "url": NOTION}
    r = c.post("/own-mcp/servers/test", headers=ME, json=body)
    assert r.json() == {"ok": False, "sign_in": True,
                        "problem": "Your Notion server asks you to sign in."}
    r = c.post("/own-mcp/servers", headers=ME, json=body)
    assert r.status_code == 400
    assert r.json()["detail"] == "Your Notion server asks you to sign in."
    assert store.rows == {}


def test_a_server_that_cannot_be_signed_in_to_says_so(signin):
    c, store, seen = signin
    seen["list_result"] = own_mcp_client.LoginNeeded("no")
    seen["no_sign_in"] = True
    r = c.post("/own-mcp/servers/test", headers=ME,
               json={"label": "Rovo", "url": "https://mcp.example.com/mcp"})
    assert r.json()["ok"] is False and "sign_in" not in r.json()
    assert "cannot do yet" in r.json()["problem"]


def test_with_a_token_a_401_stays_the_token_sentence(signin):
    c, store, seen = signin
    seen["list_result"] = own_mcp_client.LoginNeeded(
        "Your Notion server did not accept the token. Check it and save the "
        "server again.")
    r = c.post("/own-mcp/servers/test", headers=ME,
               json={"label": "Notion", "url": NOTION, "token": "wrong"})
    assert "did not accept the token" in r.json()["problem"]
    assert "sign_in" not in r.json()


def test_the_real_callback_path_reaches_this_handler():
    """/connect/{provider}/callback would read "own-mcp" as a provider, so the
    own-MCP router must be included first."""
    src = (pathlib.Path(__file__).resolve().parents[1] / "main.py").read_text(
        encoding="utf-8")
    ours = src.index("app.include_router(own_mcp_public_router)")
    theirs = src.index("app.include_router(connect_public_router)")
    assert ours < theirs
    assert src.count("app.include_router(own_mcp_public_router)") == 1


def test_signing_in_over_a_token_row_makes_it_a_sign_in(signin):
    c, store, seen = signin
    c.post("/own-mcp/servers", headers=ME,
           json={"label": "Notion", "url": NOTION, "token": "pasted"})
    row = next(iter(store.rows.values()))
    assert row["auth"] == "token"
    _back(c, code="C1", state=_state())
    assert len(store.rows) == 1 and row["auth"] == "oauth"


def test_a_database_blip_after_the_exchange_is_a_sentence(signin, monkeypatch):
    c, store, seen = signin

    async def down(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(R.store, "find_by_url", down)
    r = _back(c, code="C1", state=_state())
    assert r.status_code == 200 and "aiuiOauth" in r.text
    assert "could not be saved" in r.text
