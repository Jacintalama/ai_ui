"""A person's own MCP servers: the Connections routes, and the two routes
only mcp-proxy may call.

Under its own prefix, /own-mcp, and NOT under /connections:
routes_connections has ``POST /{provider_id}`` and ``POST /{provider_id}/test``,
which would read /connections/own-mcp as a provider called "own-mcp".

The person's routes take the caller from the gateway (``current_user``).
The proxy's two routes need the internal secret AND the email: tasks shares
its network with about 30 containers, and Open WebUI and pipelines run code
admins paste in, so an email alone must not be enough to run tools on
somebody's own server with their token.

Design: docs/superpowers/specs/2026-11-26-own-mcp-servers-design.md, section 4.
"""
from __future__ import annotations

import hmac
import logging
import os
import urllib.parse
from typing import Any, Dict

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel

import connect_lock
import host_guard
import own_mcp
import own_mcp_client
import own_mcp_login
import own_mcp_oauth
import own_mcp_store as store
from auth import CurrentUser, current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/own-mcp", tags=["own-mcp"])
#: The sign-in callback, public: Notion sends the browser back with no
#: session we can trust. Included in main.py BEFORE the connections public
#: router, whose /connect/{provider}/callback would read "own-mcp" as a
#: provider.
public_router = APIRouter(tags=["own-mcp"])

EXPIRED = "That sign-in expired. Start it again from Connections."
#: Notion's hosted MCP server. Signing in to it is what the Notion card's
#: one-click does when this deployment has no Notion app of its own.
NOTION_MCP = "https://mcp.notion.com/mcp"
NOTION_HOST = "mcp.notion.com"
CANCELLED = "Sign-in was cancelled."


class ServerIn(BaseModel):
    label: str = ""
    url: str = ""
    token: str = ""


class CallIn(BaseModel):
    tool_name: str
    arguments: Dict[str, Any] = {}


# --- shared ----------------------------------------------------------------

async def _problem(body: ServerIn) -> str:
    """Why this server cannot be used, judged before anything is sent."""
    said = own_mcp.label_problem(body.label)
    if said:
        return said
    said = own_mcp.address_problem(body.url)
    if said:
        return said
    return await host_guard.problem(body.url.strip())


async def _list(url: str, token: str, label: str, slug: str,
                key: tuple[str, str] | None = None):
    """(used, not_used) from the server, or raise Refused."""
    listed = await own_mcp_client.list_tools(url, token, label=label, key=key)
    return own_mcp.snapshot(slug, listed)


def _card(row: dict, not_used: list[str] | None = None) -> dict:
    tools = row.get("tools") or []
    checked = row.get("checked_at")
    return {
        "id": row["id"],
        "label": row["label"],
        "host": row["host"],
        "tool_count": len(tools),
        "read_only_count": sum(1 for t in tools if t.get("read_only")),
        "tools": [t.get("tool") for t in tools],
        "not_used": not_used or [],
        "check_ok": bool(row.get("check_ok", True)),
        "auth": row.get("auth") or "token",
        "login_ok": row.get("login_ok") is not False,
        "checked_at": checked.isoformat() if hasattr(checked, "isoformat") else checked,
    }


async def _remember(email: str) -> list[dict]:
    """This person's rows, and the read-only memory refreshed from them."""
    rows = await store.list_for(email)
    own_mcp.remember(email, [t for r in rows for t in r.get("tools") or []])
    return rows


async def _asks_to_sign_in(body: ServerIn, e: own_mcp_client.LoginNeeded):
    """(sentence, whether to offer Sign in) for a server that answered 401.

    With a token, the token is what was refused, so that stays the answer.
    Without one, the server may be asking for a sign-in we can do."""
    if body.token.strip() or not own_mcp_oauth.ENABLED():
        return str(e), False
    label = body.label.strip()
    try:
        await own_mcp_oauth.discover(body.url.strip(), label, e.resource_metadata)
    except own_mcp_client.Refused as no:
        return str(no), False
    return f"Your {label} server asks you to sign in.", True


# --- the person's routes ---------------------------------------------------

@router.get("/servers")
async def list_servers(user: CurrentUser = Depends(current_user)):
    rows = await _remember(user.email)
    return {"servers": [_card(r) for r in rows]}


@router.post("/servers/test")
async def test_server(body: ServerIn, user: CurrentUser = Depends(current_user)):
    said = await _problem(body)
    if said:
        return {"ok": False, "problem": said}
    label = body.label.strip()
    try:
        used, not_used = await _list(body.url.strip(), body.token.strip(),
                                     label, own_mcp.slug_for(label, set()) or "x")
    except own_mcp_client.LoginNeeded as e:
        said, sign_in = await _asks_to_sign_in(body, e)
        return ({"ok": False, "sign_in": True, "problem": said} if sign_in
                else {"ok": False, "problem": said})
    except own_mcp_client.Refused as e:
        return {"ok": False, "problem": str(e)}
    if not used:
        return {"ok": False, "not_used": not_used,
                "problem": f"Your {label} server answered, but offers no tools I can use."}
    return {"ok": True, "not_used": not_used,
            "tools": [{"name": t["tool"], "read_only": t["read_only"]} for t in used]}


@router.post("/servers")
async def add_server(body: ServerIn, user: CurrentUser = Depends(current_user)):
    rows = await store.list_for(user.email)
    if len(rows) >= own_mcp.MAX_SERVERS:
        raise HTTPException(400, f"You can add up to {own_mcp.MAX_SERVERS} of your "
                                 f"own servers. Remove one to add another.")
    said = await _problem(body)
    if said:
        raise HTTPException(400, said)
    label, url, token = body.label.strip(), body.url.strip(), body.token.strip()
    slug = own_mcp.slug_for(label, {r["slug"] for r in rows})
    try:
        used, not_used = await _list(url, token, label, slug)
    except own_mcp_client.LoginNeeded as e:
        said, _sign_in = await _asks_to_sign_in(body, e)
        raise HTTPException(400, said) from None
    except own_mcp_client.Refused as e:
        raise HTTPException(400, str(e)) from None
    if not used:
        raise HTTPException(400, f"Your {label} server answered, but offers no "
                                 f"tools I can use, so it was not saved.")
    host = urllib.parse.urlsplit(url).hostname or ""
    server_id = await store.add(user.email, slug, label, host, url, token, used)
    logger.info("own mcp server added: %s for %s (%d tools)",
                server_id, user.email, len(used))
    rows = await _remember(user.email)
    row = next((r for r in rows if r["id"] == server_id), None)
    return _card(row or {"id": server_id, "label": label, "host": host,
                         "tools": used}, not_used)


@router.post("/servers/{server_id}/refresh")
async def refresh_server(server_id: str, user: CurrentUser = Depends(current_user)):
    row = next((r for r in await store.list_for(user.email)
                if r["id"] == server_id), None)
    secrets = await store.secrets_of(user.email, server_id) if row else None
    if not row or not secrets:
        raise HTTPException(404, "Server not found")
    try:
        listed = await own_mcp_login.list_tools(user.email, row, secrets)
        used, not_used = own_mcp.snapshot(row["slug"], listed)
    except own_mcp_client.Refused as e:
        await store.record_check(user.email, server_id, False)
        fresh = next((r for r in await _remember(user.email) if r["id"] == server_id), row)
        return dict(_card(fresh), problem=str(e))
    if used:
        await store.set_tools(user.email, server_id, used)
    else:
        await store.record_check(user.email, server_id, False)
    fresh = next((r for r in await _remember(user.email) if r["id"] == server_id), row)
    card = _card(fresh, not_used)
    if not used:
        card["problem"] = (f"Your {row['label']} server answered, but offers no "
                           f"tools I can use. The tools it had are kept.")
    return card


@router.delete("/servers/{server_id}")
async def remove_server(server_id: str, user: CurrentUser = Depends(current_user)):
    if not await store.remove(user.email, server_id):
        raise HTTPException(404, "Server not found")
    own_mcp_client.forget((user.email, server_id))
    await _remember(user.email)
    logger.info("own mcp server removed: %s for %s", server_id, user.email)
    return {"removed": True}


# --- mcp-proxy only ----------------------------------------------------------

def _require_proxy(secret: str | None) -> None:
    """Both routes below need the internal secret; missing config denies."""
    expected = os.environ.get("INTERNAL_CALLBACK_SECRET", "")
    if not expected or not hmac.compare_digest(
            (secret or "").encode(), expected.encode()):
        raise HTTPException(403, "invalid internal secret")


def _caller(email: str | None) -> str:
    email = (email or "").strip().lower()
    if not email:
        raise HTTPException(401, "Missing X-User-Email")
    return email


@router.get("/tools")
async def own_tools(x_internal_secret: str | None = Header(default=None),
                    x_user_email: str | None = Header(default=None)):
    _require_proxy(x_internal_secret)
    email = _caller(x_user_email)
    rows = await _remember(email)
    tools = []
    for r in rows:
        tools.extend(own_mcp.catalogue(r["slug"], r["label"], r.get("tools") or []))
    return {"tools": tools}


@router.post("/call")
async def own_call(body: CallIn,
                   x_internal_secret: str | None = Header(default=None),
                   x_user_email: str | None = Header(default=None)):
    _require_proxy(x_internal_secret)
    email = _caller(x_user_email)
    not_found = HTTPException(404, f"Tool '{body.tool_name}' not found")
    slug = own_mcp.slug_of(body.tool_name)
    row = await store.by_slug(email, slug) if slug else None
    tool = next((t for t in (row or {}).get("tools") or []
                 if t.get("name") == body.tool_name), None)
    if not row or not tool:
        raise not_found
    secrets = await store.secrets_of(email, row["id"])
    if not secrets:
        raise not_found
    # Checked here as well as in the client: a name that answered public at
    # the connect can be repointed since.
    said = (own_mcp.address_problem(secrets["url"])
            or await host_guard.problem(secrets["url"]))
    if said:
        logger.info("own mcp call refused by the address check: %s for %s",
                    row["id"], email)
        return {"result": said, "failed": True}
    try:
        result = await own_mcp_login.call(email, row, secrets, tool["tool"],
                                          body.arguments)
    except own_mcp_client.Refused as e:
        await store.record_check(email, row["id"], False)
        return {"result": str(e), "failed": True}
    return {"result": result}


# --- signing in (2026-11-30) ---------------------------------------------------

class SignInIn(BaseModel):
    label: str = ""
    url: str = ""


async def sign_in_url(email: str, label: str, url: str,
                      response: Response = None) -> str:
    """Where to send this person's browser to sign in to the server at url.
    Raises HTTPException with a sentence. Also used by the Notion card."""
    if not own_mcp_oauth.ENABLED():
        raise HTTPException(503, "One-click sign-in is turned off.")
    label, url = (label or "").strip(), (url or "").strip()
    said = await _problem(ServerIn(label=label, url=url))
    if said:
        raise HTTPException(400, said)
    rows = await store.list_for(email)
    if len(rows) >= own_mcp.MAX_SERVERS and not await store.find_by_url(email, url):
        raise HTTPException(400, f"You can add up to {own_mcp.MAX_SERVERS} of your "
                                 f"own servers. Remove one to add another.")
    try:
        address = await own_mcp_oauth.start(email, label, url)
    except own_mcp_client.Refused as e:
        raise HTTPException(400, str(e)) from None
    # The browser that asked is the only one that may finish it.
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(address).query))
    connect_lock.arm(response, query.get("state", ""))
    return address


@router.post("/oauth/start")
async def oauth_start(body: SignInIn, response: Response,
                      user: CurrentUser = Depends(current_user)):
    return {"url": await sign_in_url(user.email, body.label, body.url, response)}


@public_router.get("/connect/own-mcp/callback")
async def sign_in_callback(request: Request, code: str = "", state: str = "",
                           iss: str = "", error: str = ""):
    """Where the server's sign-in sends the browser back. The person is the
    one the state names; nothing in the query can say otherwise."""
    from routes_connections import _oauth_done   # it may import this module

    if error:
        if state:
            own_mcp_oauth.take_pending(state)      # spent either way
        return _oauth_done(False, CANCELLED)
    taken = own_mcp_oauth.take_pending(state)
    if not taken:
        return _oauth_done(False, EXPIRED)
    started, pending = taken
    email, label, url = started.email, pending["label"], pending["url"]
    if not connect_lock.passes(request, state):
        logger.info("own mcp sign-in: finished in another browser for %s", email)
        return _oauth_done(False, connect_lock.OTHER_BROWSER)
    if iss and iss.rstrip("/") != pending["issuer"].rstrip("/"):
        logger.info("own mcp sign-in: iss did not match for %s", email)
        return _oauth_done(False, f"{label} answered from somewhere unexpected, so "
                                  f"nothing was saved. Start it again from "
                                  f"Connections.")
    if not code:
        return _oauth_done(False, f"{label} did not return a code. Start it again "
                                  f"from Connections.")
    try:
        tokens = await own_mcp_oauth.exchange(pending, code, started.verifier)
        said = own_mcp.address_problem(url) or await host_guard.problem(url)
        if said:
            return _oauth_done(False, said)
        listed = await own_mcp_client.list_tools(url, tokens["token"], label=label)
    except own_mcp_client.Refused as e:
        return _oauth_done(False, str(e))
    secrets = {"url": url, **tokens,
               **{k: pending.get(k, "") for k in (
                   "issuer", "token_endpoint", "resource", "client_id",
                   "client_secret", "auth_method")}}
    try:
        rows = await store.list_for(email)
        existing = await store.find_by_url(email, url)
        slug = (existing["slug"] if existing
                else own_mcp.slug_for(label, {r["slug"] for r in rows}))
        used, _not_used = own_mcp.snapshot(slug, listed)
        if not used:
            return _oauth_done(False, f"Your {label} server answered, but offers "
                                      f"no tools I can use, so it was not saved.")
        if existing:
            await store.set_secrets(email, existing["id"], secrets)
            await store.set_auth(email, existing["id"], "oauth")
            await store.set_tools(email, existing["id"], used)
            await store.set_login(email, existing["id"], True)
            own_mcp_client.forget((email, existing["id"]))
            server_id = existing["id"]
        else:
            if len(rows) >= own_mcp.MAX_SERVERS:
                return _oauth_done(False, f"You can add up to {own_mcp.MAX_SERVERS} "
                                          f"of your own servers. Remove one to add "
                                          f"another.")
            host = urllib.parse.urlsplit(url).hostname or ""
            server_id = await store.add(email, slug, label, host, url,
                                        tokens["token"], used, auth="oauth",
                                        secrets=secrets)
        await _remember(email)
    except Exception as err:                                # noqa: BLE001
        logger.warning("own mcp sign-in: could not save for %s (%s)", email,
                       type(err).__name__)
        return _oauth_done(False, f"Your {label} sign-in worked but could not be "
                                  f"saved. Try again from Connections.")
    logger.info("own mcp sign-in: %s for %s (%d tools)", server_id, email, len(used))
    return _oauth_done(True, f"Signed in to {label}.")


async def signed_in_to_notion(email: str) -> bool:
    """True when this person has a working sign-in to Notion's hosted server.
    False on any read error: a wrong "connected" is the misleading answer."""
    try:
        return NOTION_HOST in await store.signed_in_hosts(email)
    except Exception as err:                                # noqa: BLE001
        logger.info("own mcp: could not read sign-ins (%s)", type(err).__name__)
        return False
