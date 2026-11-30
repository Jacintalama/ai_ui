"""Keeping a person's sign-in to their own MCP server working.

Every caller that talks to an own server (the Refresh button, the proxy's
tool call, the sweep) comes through here instead of calling own_mcp_client
straight. A server with a pasted token passes straight through. For one the
person signed in to:

- a token that expires within 60 seconds is refreshed first;
- a 401 is refreshed once and the request tried once more (a 401 means the
  call was not run, so trying again cannot run a write twice);
- a refresh token the server rotated is SAVED before the request goes on,
  or the next refresh would spend a dead one;
- refreshes are one at a time per server, and a caller that waited finds
  the token another caller already refreshed instead of spending it again;
- a refresh the server refuses ends the login: ``login_ok`` goes false and
  nothing is sent until the person signs in again.

Design: docs/superpowers/specs/2026-11-27-own-mcp-sign-in-design.md, section 5.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

import own_mcp_client
import own_mcp_oauth
import own_mcp_store as store

#: Refresh this many seconds before the token expires.
REFRESH_EARLY = 60

_LOCKS: dict[str, asyncio.Lock] = {}


def _lock(server_id: str) -> asyncio.Lock:
    lock = _LOCKS.get(server_id)
    if lock is None:
        lock = _LOCKS[server_id] = asyncio.Lock()
    return lock


def _expiring(secrets: dict) -> bool:
    at = secrets.get("expires_at") or 0
    return bool(at) and float(at) - time.time() < REFRESH_EARLY


async def _refresh(email: str, row: dict, seen: dict) -> dict:
    """Fresh secrets for this row: another caller's refresh if one happened
    while we waited, else our own, saved before it is used."""
    async with _lock(row["id"]):
        current = await store.secrets_of(email, row["id"]) or seen
        if current.get("token") != seen.get("token") and not _expiring(current):
            return current
        try:
            new = await own_mcp_oauth.refresh(current, row["label"])
        except own_mcp_oauth.LoginEnded:
            await store.set_login(email, row["id"], False)
            raise
        merged = dict(current, **new)
        await store.set_secrets(email, row["id"], merged)
        # A session made with the old token may not take the new one.
        own_mcp_client.forget((email, row["id"]))
        return merged


async def _run(email: str, row: dict, secrets: dict,
               send: Callable[[str], Awaitable[Any]]) -> Any:
    if row.get("auth") != "oauth":
        return await send(secrets["token"])
    if row.get("login_ok") is False:
        raise own_mcp_client.Refused(own_mcp_oauth.ended(row["label"]))
    if _expiring(secrets):
        secrets = await _refresh(email, row, secrets)
    try:
        return await send(secrets["token"])
    except own_mcp_client.LoginNeeded:
        secrets = await _refresh(email, row, secrets)
    try:
        return await send(secrets["token"])
    except own_mcp_client.LoginNeeded:
        # Refused even with a fresh token: the token sentence would say
        # "save the server again", which a sign-in row cannot do.
        raise own_mcp_client.Refused(own_mcp_oauth.ended(row["label"])) from None


async def list_tools(email: str, row: dict, secrets: dict) -> dict:
    """The server's tools/list result. Raises own_mcp_client.Refused."""
    return await _run(email, row, secrets, lambda token: own_mcp_client.list_tools(
        secrets["url"], token, label=row["label"], key=(email, row["id"])))


async def call(email: str, row: dict, secrets: dict, tool: str,
               arguments: dict) -> str:
    """Run one tool and return its text. Raises own_mcp_client.Refused."""
    return await _run(email, row, secrets, lambda token: own_mcp_client.call(
        (email, row["id"]), secrets["url"], token, tool, arguments, row["label"]))
