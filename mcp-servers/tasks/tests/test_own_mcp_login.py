"""Keeping a sign-in working (own_mcp_login.py).

Notion rotates its refresh token on every use, so a new one that is not
saved before the call goes on would leave the next refresh spending a dead
token. Two calls at the moment a login expires must share one refresh, and
a login the server has ended stays ended until the person signs in again.
"""
import asyncio
import os
import time

import pytest

os.environ.setdefault("AIUI_FERNET_KEY",
                      "SFNQQkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE=")

import own_mcp_client  # noqa: E402
import own_mcp_login as L  # noqa: E402
import own_mcp_oauth  # noqa: E402

EMAIL = "a@x.com"
URL = "https://mcp.notion.com/mcp"


def _row(auth="oauth", login_ok=True):
    return {"id": "s1", "label": "Notion", "slug": "notion", "auth": auth,
            "login_ok": login_ok}


def _secrets(expires_at=None, token="AT1"):
    return {"url": URL, "token": token, "refresh_token": "RT1",
            "expires_at": time.time() + 3600 if expires_at is None else expires_at,
            "token_endpoint": "https://mcp.notion.com/token", "client_id": "cid",
            "resource": URL, "issuer": "https://mcp.notion.com"}


@pytest.fixture
def world(monkeypatch):
    seen = {"order": [], "refreshes": 0, "login": [], "stored": None,
            "answers": []}

    async def secrets_of(email, sid):
        return dict(seen["stored"]) if seen["stored"] else None

    async def set_secrets(email, sid, values):
        seen["order"].append(("save", values["token"]))
        seen["stored"] = dict(values)
        return True

    async def set_login(email, sid, ok):
        seen["login"].append(ok)

    async def refresh(secrets, label):
        seen["refreshes"] += 1
        await asyncio.sleep(0.01)
        result = seen.get("refresh_result")
        if isinstance(result, Exception):
            raise result
        return {"token": "AT2", "refresh_token": "RT2",
                "expires_at": time.time() + 3600}

    def _answer(token):
        if seen["answers"]:
            a = seen["answers"].pop(0)
            if isinstance(a, Exception):
                raise a
        return token

    async def list_tools(url, token, *, label="MCP", key=None, timeout=15.0):
        seen["order"].append(("list", token))
        return {"tools": [], "token": _answer(token)}

    async def call(key, url, token, tool, arguments, label, timeout=20.0):
        seen["order"].append(("call", token))
        return _answer(token)

    monkeypatch.setattr(L.store, "secrets_of", secrets_of)
    monkeypatch.setattr(L.store, "set_secrets", set_secrets)
    monkeypatch.setattr(L.store, "set_login", set_login)
    monkeypatch.setattr(L.own_mcp_oauth, "refresh", refresh)
    monkeypatch.setattr(L.own_mcp_client, "list_tools", list_tools)
    monkeypatch.setattr(L.own_mcp_client, "call", call)
    L._LOCKS.clear()
    return seen


async def test_a_token_row_passes_straight_through(world):
    got = await L.call(EMAIL, _row(auth="token"), {"url": URL, "token": "pasted"},
                       "search", {})
    assert got == "pasted" and world["refreshes"] == 0


async def test_refreshes_before_expiry_and_saves_first(world):
    world["stored"] = _secrets(expires_at=time.time() + 30)
    got = await L.call(EMAIL, _row(), _secrets(expires_at=time.time() + 30),
                       "search", {})
    assert got == "AT2"
    assert world["order"] == [("save", "AT2"), ("call", "AT2")]
    assert world["stored"]["refresh_token"] == "RT2"


async def test_a_fresh_login_does_not_refresh(world):
    world["stored"] = _secrets()
    assert await L.call(EMAIL, _row(), _secrets(), "search", {}) == "AT1"
    assert world["refreshes"] == 0


async def test_a_401_refreshes_once_and_retries_once(world):
    world["stored"] = _secrets()
    world["answers"] = [own_mcp_client.LoginNeeded("no")]
    got = await L.call(EMAIL, _row(), _secrets(), "search", {})
    assert got == "AT2" and world["refreshes"] == 1
    assert [t for k, t in world["order"] if k == "call"] == ["AT1", "AT2"]


async def test_two_calls_at_expiry_share_one_refresh(world):
    world["stored"] = _secrets(expires_at=time.time() + 5)
    got = await asyncio.gather(
        L.call(EMAIL, _row(), _secrets(expires_at=time.time() + 5), "a", {}),
        L.call(EMAIL, _row(), _secrets(expires_at=time.time() + 5), "b", {}))
    assert got == ["AT2", "AT2"] and world["refreshes"] == 1


async def test_invalid_grant_ends_the_login_with_the_sentence(world):
    world["stored"] = _secrets(expires_at=time.time() - 1)
    world["refresh_result"] = own_mcp_oauth.LoginEnded(own_mcp_oauth.ended("Notion"))
    with pytest.raises(own_mcp_client.Refused) as caught:
        await L.call(EMAIL, _row(), _secrets(expires_at=time.time() - 1), "a", {})
    assert str(caught.value) == ("Your Notion login has ended. Sign in again "
                                 "from Connections.")
    assert world["login"] == [False]


async def test_an_ended_login_sends_nothing(world):
    with pytest.raises(own_mcp_client.Refused) as caught:
        await L.list_tools(EMAIL, _row(login_ok=False), _secrets())
    assert "login has ended" in str(caught.value)
    assert world["order"] == [] and world["refreshes"] == 0


async def test_a_second_401_after_a_refresh_says_sign_in_again(world):
    world["stored"] = _secrets()
    world["answers"] = [own_mcp_client.LoginNeeded("save the server again"),
                        own_mcp_client.LoginNeeded("save the server again")]
    with pytest.raises(own_mcp_client.Refused) as caught:
        await L.call(EMAIL, _row(), _secrets(), "search", {})
    assert str(caught.value) == ("Your Notion login has ended. Sign in again "
                                 "from Connections.")
