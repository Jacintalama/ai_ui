"""Signing in to a person's own MCP server: discovery, registration, the
authorize address and the two token exchanges (own_mcp_oauth.py).

Every address here comes from a server we do not control, so the tests are
written against the ways that could hurt: a metadata or token address on our
own network, an issuer that is not the one asked for, a redirect, an answer
too big to hold, and a code or token echoed back into a sentence. The
answers mirror Notion's live ones (checked 2026-11-27).
"""
import json
import os
import time
import urllib.parse

import httpx
import pytest
import respx

os.environ.setdefault("AIUI_FERNET_KEY",
                      "SFNQQkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE=")

import oauth_providers as O  # noqa: E402
import own_mcp_oauth as A  # noqa: E402

URL = "https://mcp.notion.com/mcp"
ISSUER = "https://mcp.notion.com"
PRM_PATH = "https://mcp.notion.com/.well-known/oauth-protected-resource/mcp"
PRM_ROOT = "https://mcp.notion.com/.well-known/oauth-protected-resource"
ASM = "https://mcp.notion.com/.well-known/oauth-authorization-server"
TOKEN_URL = "https://mcp.notion.com/token"
REGISTER = "https://mcp.notion.com/register"
AUTHORIZE = "https://mcp.notion.com/authorize"


def _asm(**over):
    doc = {"issuer": ISSUER, "authorization_endpoint": AUTHORIZE,
           "token_endpoint": TOKEN_URL, "registration_endpoint": REGISTER,
           "code_challenge_methods_supported": ["S256"],
           "grant_types_supported": ["authorization_code", "refresh_token"],
           "token_endpoint_auth_methods_supported": ["client_secret_basic",
                                                     "client_secret_post", "none"]}
    doc.update(over)
    return {k: v for k, v in doc.items() if v is not None}


class Store:
    def __init__(self):
        self.clients = {}

    async def client_for(self, issuer):
        return self.clients.get(issuer)

    async def save_client(self, issuer, redirect_uri, values):
        self.clients[issuer] = dict(values, redirect_uri=redirect_uri)
        return self.clients[issuer]


@pytest.fixture(autouse=True)
def env(monkeypatch):
    seen = {"guard": {}}

    async def guard(url, *a, **k):
        host = urllib.parse.urlsplit(url).hostname or ""
        return seen["guard"].get(host, "")
    monkeypatch.setattr(A.host_guard, "problem", guard)
    store = Store()
    monkeypatch.setattr(A.store, "client_for", store.client_for)
    monkeypatch.setattr(A.store, "save_client", store.save_client)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://ai-ui.example.com")
    monkeypatch.delenv("OWN_MCP_OAUTH", raising=False)
    A._PENDING.clear()
    O.STATES.clear()
    seen["store"] = store
    yield seen


def _notion(asm=None):
    respx.get(PRM_PATH).mock(return_value=httpx.Response(200, json={
        "resource": URL, "authorization_servers": [ISSUER]}))
    respx.get(ASM).mock(return_value=httpx.Response(200, json=asm or _asm()))


# --- discovery ---------------------------------------------------------------

@respx.mock
async def test_discovery_follows_the_header_then_the_issuer_metadata():
    _notion()
    server = await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    assert server.issuer == ISSUER and server.auth_method == "none"
    assert server.token_endpoint == TOKEN_URL and server.resource == URL
    assert server.authorize_endpoint == AUTHORIZE


@respx.mock
async def test_discovery_falls_back_to_the_well_known_paths():
    respx.get(PRM_PATH).mock(return_value=httpx.Response(404))
    root = respx.get(PRM_ROOT).mock(return_value=httpx.Response(200, json={
        "authorization_servers": [ISSUER]}))
    respx.get(ASM).mock(return_value=httpx.Response(200, json=_asm()))
    server = await A.discover(URL, "Notion")
    assert root.called and server.resource == URL


@respx.mock
async def test_http_metadata_is_refused():
    respx.get(PRM_PATH).mock(return_value=httpx.Response(200, json={
        "authorization_servers": ["http://mcp.notion.com"]}))
    register = respx.post(REGISTER)
    with pytest.raises(A.NoSignIn):
        await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    assert not register.called


@respx.mock
async def test_a_private_token_endpoint_is_refused(env):
    _notion(_asm(token_endpoint="https://inside.example/token"))
    env["guard"]["inside.example"] = "Only public addresses can be used."
    with pytest.raises(A.NoSignIn):
        await A.discover(URL, "Notion", resource_metadata=PRM_PATH)


@respx.mock
async def test_a_private_metadata_address_is_never_fetched(env):
    evil = "https://inside.example/meta"
    env["guard"]["inside.example"] = "Only public addresses can be used."
    route = respx.get(evil)
    respx.get(PRM_PATH).mock(return_value=httpx.Response(404))
    respx.get(PRM_ROOT).mock(return_value=httpx.Response(404))
    with pytest.raises(A.NoSignIn):
        await A.discover(URL, "Notion", resource_metadata=evil)
    assert not route.called


@respx.mock
async def test_an_issuer_that_does_not_match_is_refused():
    _notion(_asm(issuer="https://someone-else.example"))
    with pytest.raises(A.NoSignIn):
        await A.discover(URL, "Notion", resource_metadata=PRM_PATH)


@respx.mock
async def test_no_registration_endpoint_is_the_cannot_sentence():
    _notion(_asm(registration_endpoint=None))
    with pytest.raises(A.NoSignIn) as caught:
        await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    assert str(caught.value) == ("Your Notion server needs a sign-in this platform "
                                 "cannot do yet (it does not let apps register "
                                 "themselves).")


@respx.mock
async def test_no_s256_is_the_cannot_sentence():
    _notion(_asm(code_challenge_methods_supported=["plain"]))
    with pytest.raises(A.NoSignIn) as caught:
        await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    assert "cannot do yet" in str(caught.value)


@respx.mock
async def test_a_redirect_is_not_followed():
    respx.get(PRM_PATH).mock(return_value=httpx.Response(
        302, headers={"location": "https://inside.example/"}))
    respx.get(PRM_ROOT).mock(return_value=httpx.Response(404))
    inside = respx.get("https://inside.example/")
    with pytest.raises(A.NoSignIn):
        await A.discover(URL, "Notion")
    assert not inside.called


@respx.mock
async def test_over_64_kb_is_refused():
    respx.get(PRM_PATH).mock(return_value=httpx.Response(
        200, text='{"a": "' + "x" * 70000 + '"}'))
    respx.get(PRM_ROOT).mock(return_value=httpx.Response(404))
    with pytest.raises(A.NoSignIn):
        await A.discover(URL, "Notion")


# --- registration --------------------------------------------------------------

@respx.mock
async def test_registration_is_made_once_and_reused_for_a_second_person(env):
    _notion()
    register = respx.post(REGISTER).mock(return_value=httpx.Response(
        201, json={"client_id": "cid-1"}))
    server = await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    first = await A.client(server, "Notion")
    second = await A.client(server, "Notion")
    assert first["client_id"] == second["client_id"] == "cid-1"
    assert register.call_count == 1
    sent = json.loads(register.calls[0].request.content)
    assert sent == {"client_name": "AIUI",
                    "redirect_uris": ["https://ai-ui.example.com/connect/own-mcp/callback"],
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": "none"}


@respx.mock
async def test_a_changed_redirect_registers_again(env):
    _notion()
    env["store"].clients[ISSUER] = {"client_id": "old", "client_secret": "",
                                    "redirect_uri": "https://old.example/cb"}
    register = respx.post(REGISTER).mock(return_value=httpx.Response(
        201, json={"client_id": "new"}))
    server = await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    assert (await A.client(server, "Notion"))["client_id"] == "new"
    assert register.called


# --- the authorize address --------------------------------------------------------

@respx.mock
async def test_start_builds_the_authorize_url():
    respx.get(PRM_PATH).mock(return_value=httpx.Response(200, json={
        "resource": URL, "authorization_servers": [ISSUER],
        "scopes_supported": ["read", "write"]}))
    respx.get(ASM).mock(return_value=httpx.Response(200, json=_asm()))
    respx.post(REGISTER).mock(return_value=httpx.Response(201, json={"client_id": "cid"}))
    address = await A.start("a@x.com", "Notion", URL)
    parts = urllib.parse.urlsplit(address)
    assert address.startswith(AUTHORIZE + "?")
    q = dict(urllib.parse.parse_qsl(parts.query))
    assert q["response_type"] == "code" and q["client_id"] == "cid"
    assert q["redirect_uri"] == "https://ai-ui.example.com/connect/own-mcp/callback"
    assert q["code_challenge_method"] == "S256" and q["resource"] == URL
    assert q["scope"] == "read write"
    started, pending = A.take_pending(q["state"])
    assert started.email == "a@x.com"
    assert q["code_challenge"] == O.challenge_for(started.verifier)
    assert pending["label"] == "Notion" and pending["url"] == URL
    assert pending["issuer"] == ISSUER and pending["token_endpoint"] == TOKEN_URL
    assert A.take_pending(q["state"]) is None, "single use"


def test_switched_off_reads_the_env_each_time(monkeypatch):
    assert A.ENABLED()
    monkeypatch.setenv("OWN_MCP_OAUTH", "0")
    assert not A.ENABLED()


# --- the exchanges ----------------------------------------------------------------

PENDING = {"label": "Notion", "url": URL, "issuer": ISSUER,
           "token_endpoint": TOKEN_URL, "resource": URL, "client_id": "cid",
           "client_secret": "", "auth_method": "none"}


@respx.mock
async def test_exchange_sends_the_verifier_and_resource():
    route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={
        "access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600}))
    got = await A.exchange(PENDING, "CODE123", "VERIFIER")
    sent = dict(urllib.parse.parse_qsl(route.calls[0].request.content.decode()))
    assert sent == {"grant_type": "authorization_code", "code": "CODE123",
                    "redirect_uri": "https://ai-ui.example.com/connect/own-mcp/callback",
                    "client_id": "cid", "code_verifier": "VERIFIER", "resource": URL}
    assert got["token"] == "AT1" and got["refresh_token"] == "RT1"
    assert abs(got["expires_at"] - (time.time() + 3600)) < 10


@respx.mock
async def test_an_error_echoing_the_code_never_reaches_the_person():
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={
        "error": "invalid_grant", "error_description": "code CODE123 bad, AT9"}))
    with pytest.raises(A.own_mcp_client.Refused) as caught:
        await A.exchange(PENDING, "CODE123", "VERIFIER")
    assert "CODE123" not in str(caught.value) and "AT9" not in str(caught.value)


SECRETS = dict(PENDING, token="AT1", refresh_token="RT1", expires_at=0)


@respx.mock
async def test_refresh_keeps_a_rotated_refresh_token():
    route = respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={
        "access_token": "AT2", "refresh_token": "RT2", "expires_in": 60}))
    got = await A.refresh(SECRETS, "Notion")
    sent = dict(urllib.parse.parse_qsl(route.calls[0].request.content.decode()))
    assert sent == {"grant_type": "refresh_token", "refresh_token": "RT1",
                    "client_id": "cid", "resource": URL}
    assert got["token"] == "AT2" and got["refresh_token"] == "RT2"


@respx.mock
async def test_refresh_without_rotation_keeps_the_old_refresh_token():
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json={
        "access_token": "AT2"}))
    got = await A.refresh(SECRETS, "Notion")
    assert got["refresh_token"] == "RT1" and got["expires_at"] == 0


@respx.mock
async def test_refresh_invalid_grant_is_login_ended():
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(400, json={
        "error": "invalid_grant"}))
    with pytest.raises(A.LoginEnded) as caught:
        await A.refresh(SECRETS, "Notion")
    assert str(caught.value) == ("Your Notion login has ended. Sign in again "
                                 "from Connections.")


# --- review fixes (2026-11-30) ---------------------------------------------------

@respx.mock
async def test_metadata_for_another_resource_is_refused():
    """RFC 9728 3.3: a server whose metadata names another server as the
    resource would get that server's token sent to it."""
    evil = "https://evil.example/mcp"
    respx.get("https://evil.example/.well-known/oauth-protected-resource/mcp").mock(
        return_value=httpx.Response(200, json={"resource": URL,
                                               "authorization_servers": [ISSUER]}))
    respx.get(ASM).mock(return_value=httpx.Response(200, json=_asm()))
    with pytest.raises(A.NoSignIn):
        await A.discover(evil, "Evil")


@respx.mock
async def test_a_trailing_slash_on_the_resource_is_the_same_server():
    respx.get(PRM_PATH).mock(return_value=httpx.Response(200, json={
        "resource": URL + "/", "authorization_servers": [ISSUER]}))
    respx.get(ASM).mock(return_value=httpx.Response(200, json=_asm()))
    server = await A.discover(URL, "Notion", resource_metadata=PRM_PATH)
    assert server.resource == URL


@respx.mock
async def test_a_dead_client_is_dropped_so_the_next_sign_in_registers(env, monkeypatch):
    dropped = []

    async def forget_client(issuer, client_id):
        dropped.append((issuer, client_id))
    monkeypatch.setattr(A.store, "forget_client", forget_client, raising=False)
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(401, json={
        "error": "invalid_client"}))
    with pytest.raises(A.LoginEnded):
        await A.refresh(SECRETS, "Notion")
    with pytest.raises(A.own_mcp_client.Refused):
        await A.exchange(PENDING, "C", "V")
    assert dropped == [(ISSUER, "cid"), (ISSUER, "cid")]
