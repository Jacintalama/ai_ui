"""The rows of tasks.own_mcp_servers (migration 075).

Every read and write is by (email, ...) first: there is no way in here to
reach a row without naming whose it is. The address and token are decrypted
only by ``secrets_of``, and only the call path and the re-listing use it.
"""
from __future__ import annotations

import json
import os
from typing import Any

import crypto_utils

DATABASE_URL = os.environ.get("DATABASE_URL", "")
#: Failed checks in a row before a card says the server is not answering.
FAILS_BEFORE_DOWN = 3

_COLUMNS = ("id::text AS id, slug, label, host, tools, check_ok, fails, checked_at, "
            "auth, login_ok")


async def _connect():
    if not DATABASE_URL:
        # Fail at once rather than wait on a default local Postgres: the
        # tool pick reads this on every message and must never stall on it.
        raise RuntimeError("DATABASE_URL is not set")
    import asyncpg
    return await asyncpg.connect(DATABASE_URL, timeout=3)


def _row(record: Any) -> dict:
    row = dict(record)
    tools = row.get("tools")
    if isinstance(tools, str):
        try:
            tools = json.loads(tools)
        except ValueError:
            tools = []
    row["tools"] = tools if isinstance(tools, list) else []
    return row


def _norm(email: str) -> str:
    return (email or "").strip().lower()


async def list_for(email: str) -> list[dict]:
    """This person's servers, oldest first, never with secrets."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            f"SELECT {_COLUMNS} FROM tasks.own_mcp_servers "
            "WHERE email = $1 ORDER BY created_at", _norm(email))
    finally:
        await conn.close()
    return [_row(r) for r in rows]


async def all_rows() -> list[dict]:
    """Every server, with its owner, for the sweep. Never with secrets."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            f"SELECT email, {_COLUMNS} FROM tasks.own_mcp_servers")
    finally:
        await conn.close()
    return [_row(r) for r in rows]


async def by_slug(email: str, slug: str) -> dict | None:
    conn = await _connect()
    try:
        row = await conn.fetchrow(
            f"SELECT {_COLUMNS} FROM tasks.own_mcp_servers "
            "WHERE email = $1 AND slug = $2", _norm(email), slug)
    finally:
        await conn.close()
    return _row(row) if row else None


async def secrets_of(email: str, server_id: str) -> dict | None:
    """The whole decrypted dict for this person's server ({"url", "token"},
    plus the refresh token, expiry and issuer for one they signed in to),
    None when it is not theirs."""
    conn = await _connect()
    try:
        blob = await conn.fetchval(
            "SELECT secrets_encrypted FROM tasks.own_mcp_servers "
            "WHERE email = $1 AND id::text = $2", _norm(email), server_id)
    finally:
        await conn.close()
    if not blob:
        return None
    values = json.loads(crypto_utils.decrypt(blob))
    if not isinstance(values, dict):
        return None
    values.setdefault("url", "")
    values.setdefault("token", "")
    return values


async def add(email: str, slug: str, label: str, host: str, url: str,
              token: str, tools: list[dict], *, auth: str = "token",
              secrets: dict | None = None) -> str:
    """A new row. ``secrets`` is what is encrypted when given (a sign-in's
    tokens and where to refresh them); otherwise just the url and token."""
    values = dict(secrets) if secrets else {"url": url, "token": token}
    blob = crypto_utils.encrypt(json.dumps(values))
    conn = await _connect()
    try:
        return await conn.fetchval(
            "INSERT INTO tasks.own_mcp_servers "
            "(email, slug, label, host, secrets_encrypted, tools, auth) "
            "VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7) RETURNING id::text",
            _norm(email), slug, label, host, blob, json.dumps(tools),
            "oauth" if auth == "oauth" else "token")
    finally:
        await conn.close()


async def set_tools(email: str, server_id: str, tools: list[dict]) -> bool:
    """A fresh snapshot after a good listing; resets the failure count."""
    conn = await _connect()
    try:
        done = await conn.execute(
            "UPDATE tasks.own_mcp_servers SET tools = $3::jsonb, "
            "check_ok = TRUE, fails = 0, checked_at = now() "
            "WHERE email = $1 AND id::text = $2",
            _norm(email), server_id, json.dumps(tools))
    finally:
        await conn.close()
    return done.endswith(" 1")


async def record_check(email: str, server_id: str, ok: bool) -> None:
    """One more good or failed check. Three failures in a row mark it down."""
    conn = await _connect()
    try:
        if ok:
            await conn.execute(
                "UPDATE tasks.own_mcp_servers SET check_ok = TRUE, fails = 0, "
                "checked_at = now() WHERE email = $1 AND id::text = $2",
                _norm(email), server_id)
        else:
            await conn.execute(
                "UPDATE tasks.own_mcp_servers SET fails = fails + 1, "
                "check_ok = (fails + 1) < $3, checked_at = now() "
                "WHERE email = $1 AND id::text = $2",
                _norm(email), server_id, FAILS_BEFORE_DOWN)
    finally:
        await conn.close()


async def remove(email: str, server_id: str) -> bool:
    conn = await _connect()
    try:
        done = await conn.execute(
            "DELETE FROM tasks.own_mcp_servers "
            "WHERE email = $1 AND id::text = $2", _norm(email), server_id)
    finally:
        await conn.close()
    return done.endswith(" 1")


# --- signing in (migration 076) ------------------------------------------------

async def set_secrets(email: str, server_id: str, values: dict) -> bool:
    """Replace the encrypted dict, e.g. after a refresh rotated the tokens."""
    blob = crypto_utils.encrypt(json.dumps(values))
    conn = await _connect()
    try:
        done = await conn.execute(
            "UPDATE tasks.own_mcp_servers SET secrets_encrypted = $3 "
            "WHERE email = $1 AND id::text = $2", _norm(email), server_id, blob)
    finally:
        await conn.close()
    return str(done).endswith(" 1")


async def set_login(email: str, server_id: str, ok: bool) -> None:
    """Whether the sign-in still works. Only a sign-in sets it true again."""
    conn = await _connect()
    try:
        await conn.execute(
            "UPDATE tasks.own_mcp_servers SET login_ok = $3 "
            "WHERE email = $1 AND id::text = $2", _norm(email), server_id, bool(ok))
    finally:
        await conn.close()


async def signed_in_hosts(email: str) -> set[str]:
    """Hosts this person is signed in to with a login that still works."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            "SELECT host FROM tasks.own_mcp_servers WHERE email = $1 "
            "AND auth = 'oauth' AND login_ok", _norm(email))
    finally:
        await conn.close()
    return {r["host"] for r in rows or []}


async def find_by_url(email: str, url: str) -> dict | None:
    """This person's row for exactly this address, so signing in again
    repairs the row rather than adding a second one."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            f"SELECT {_COLUMNS}, secrets_encrypted FROM tasks.own_mcp_servers "
            "WHERE email = $1", _norm(email))
    finally:
        await conn.close()
    for r in rows or []:
        row = dict(r)
        try:
            values = json.loads(crypto_utils.decrypt(row.pop("secrets_encrypted")))
        except Exception:                                   # noqa: BLE001
            continue
        if isinstance(values, dict) and values.get("url") == url:
            return _row(row)
    return None


def _client(record: Any) -> dict | None:
    if not record:
        return None
    values = json.loads(crypto_utils.decrypt(record["secrets_encrypted"]))
    return {"redirect_uri": record["redirect_uri"],
            "client_id": values.get("client_id", ""),
            "client_secret": values.get("client_secret", "")}


async def client_for(issuer: str) -> dict | None:
    """Our registration with this authorization server, shared by everybody."""
    conn = await _connect()
    try:
        record = await conn.fetchrow(
            "SELECT redirect_uri, secrets_encrypted FROM tasks.own_mcp_clients "
            "WHERE issuer = $1", issuer)
    finally:
        await conn.close()
    return _client(record)


async def save_client(issuer: str, redirect_uri: str, values: dict) -> dict:
    """Keep a registration and return the one that is kept: a registration
    for an old redirect is replaced, and when two sign-ins register at once
    the second insert loses on the key and both use the winner's."""
    blob = crypto_utils.encrypt(json.dumps(
        {"client_id": values.get("client_id", ""),
         "client_secret": values.get("client_secret", "")}))
    conn = await _connect()
    try:
        await conn.execute(
            "DELETE FROM tasks.own_mcp_clients WHERE issuer = $1 "
            "AND redirect_uri <> $2", issuer, redirect_uri)
        await conn.execute(
            "INSERT INTO tasks.own_mcp_clients (issuer, redirect_uri, "
            "secrets_encrypted) VALUES ($1, $2, $3) "
            "ON CONFLICT (issuer) DO NOTHING", issuer, redirect_uri, blob)
        record = await conn.fetchrow(
            "SELECT redirect_uri, secrets_encrypted FROM tasks.own_mcp_clients "
            "WHERE issuer = $1", issuer)
    finally:
        await conn.close()
    return _client(record) or {"redirect_uri": redirect_uri,
                               "client_id": values.get("client_id", ""),
                               "client_secret": values.get("client_secret", "")}


async def forget_client(issuer: str, client_id: str) -> None:
    """Drop a registration the server no longer accepts. Only that client
    id: a registration made since by another sign-in stays."""
    if not issuer or not client_id:
        return
    conn = await _connect()
    try:
        record = await conn.fetchrow(
            "SELECT redirect_uri, secrets_encrypted FROM tasks.own_mcp_clients "
            "WHERE issuer = $1", issuer)
        known = _client(record)
        if known and known["client_id"] == client_id:
            # By the exact blob read, so a registration written in between
            # is not the one deleted.
            await conn.execute(
                "DELETE FROM tasks.own_mcp_clients WHERE issuer = $1 "
                "AND secrets_encrypted = $2", issuer, record["secrets_encrypted"])
    finally:
        await conn.close()


async def set_auth(email: str, server_id: str, auth: str) -> None:
    """'token' or 'oauth': a sign-in over a row saved with a token makes it
    a sign-in, so it is refreshed and counted as signed in."""
    conn = await _connect()
    try:
        await conn.execute(
            "UPDATE tasks.own_mcp_servers SET auth = $3 "
            "WHERE email = $1 AND id::text = $2", _norm(email), server_id,
            "oauth" if auth == "oauth" else "token")
    finally:
        await conn.close()
