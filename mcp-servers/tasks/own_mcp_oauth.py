"""Signing in to a person's own MCP server (the MCP authorization spec).

Some servers, Notion's hosted one first, ask a person to sign in rather than
paste a token. This module does everything between "this server asks for a
sign-in" and "here are the tokens":

1. discovery: the protected-resource metadata names an authorization server,
   whose own metadata names the authorize, token and registration endpoints;
2. registration (RFC 7591): our app registers itself once per authorization
   server, shared by everybody who signs in there;
3. the authorize address, with PKCE (S256) and the resource (RFC 8707), and a
   state minted for the person who started;
4. the code exchange and the refresh.

Every address here is learned from a server we do not control, so each one
is checked (https, then ``host_guard.problem``) before anything is sent,
redirects are never followed, and no answer over 64 KB is read. No code,
token or secret is ever put in a sentence or a log line.

Design: docs/superpowers/specs/2026-11-27-own-mcp-sign-in-design.md.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import httpx

import host_guard
import oauth_providers
import own_mcp_client
import own_mcp_store as store

logger = logging.getLogger(__name__)

FETCH_TIMEOUT = 10.0
EXCHANGE_TIMEOUT = 15.0
MAX_BYTES = 64 * 1024
CALLBACK_PATH = "/connect/own-mcp/callback"

#: state -> (what the callback needs, when it expires). Beside
#: oauth_providers.STATES, with the same lifetime.
_PENDING: dict[str, tuple[dict, float]] = {}


def ENABLED() -> bool:  # noqa: N802 - reads like the switch it is
    """``OWN_MCP_OAUTH=0`` turns new sign-ins off. Read each time."""
    return os.environ.get("OWN_MCP_OAUTH", "1").strip() != "0"


def REDIRECT() -> str:  # noqa: N802
    base = os.environ.get("PUBLIC_BASE_URL", "https://ai-ui.coolestdomain.win")
    return base.rstrip("/") + CALLBACK_PATH


class NoSignIn(own_mcp_client.Refused):
    """This server's sign-in cannot be done from here. The message says why."""


class LoginEnded(own_mcp_client.Refused):
    """The refresh token was refused: the person has to sign in again."""


def cannot(label: str) -> str:
    return (f"Your {label} server needs a sign-in this platform cannot do yet "
            f"(it does not let apps register themselves).")


def ended(label: str) -> str:
    return f"Your {label} login has ended. Sign in again from Connections."


@dataclass(frozen=True)
class Server:
    issuer: str
    authorize_endpoint: str
    token_endpoint: str
    registration_endpoint: str
    auth_method: str
    resource: str
    scopes: list[str] = field(default_factory=list)


# --- talking to the server's sign-in ----------------------------------------

def _https(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)


async def _safe(url: Any) -> bool:
    return _https(url) and not await host_guard.problem(url)


async def _send(method: str, url: str, label: str, timeout: float,
                **kwargs) -> tuple[int, Any]:
    """(status, parsed JSON or None). Raises Refused for an address we will
    not use, a redirect, an answer too big, or no answer."""
    if not await _safe(url):
        raise own_mcp_client.Refused(
            f"Your {label} server's sign-in points somewhere I cannot use, "
            f"so I stopped.")
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as http:
            async with http.stream(method, url, headers={"Accept": "application/json"},
                                   **kwargs) as response:
                if response.is_redirect:
                    raise own_mcp_client.Refused(
                        f"Your {label} server's sign-in tried to send us "
                        f"somewhere else, so I did not follow it.")
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise own_mcp_client.Refused(
                            f"Your {label} server's sign-in sent too much "
                            f"back, so I stopped reading.")
                    chunks.append(chunk)
                status = response.status_code
    except own_mcp_client.Refused:
        raise
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        raise own_mcp_client.Refused(
            f"Your {label} server's sign-in could not be reached. "
            f"Try again in a minute.") from None
    try:
        return status, json.loads(b"".join(chunks).decode("utf-8"))
    except ValueError:
        return status, None


async def _get_json(url: str, label: str) -> dict | None:
    """The document at url, or None when there is none worth reading."""
    status, doc = await _send("GET", url, label, FETCH_TIMEOUT)
    return doc if status == 200 and isinstance(doc, dict) else None


# --- 1. discovery ----------------------------------------------------------

def _well_known(url: str, name: str) -> list[str]:
    """``<origin>/.well-known/<name><path>`` then ``<origin>/.well-known/<name>``."""
    parts = urllib.parse.urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    path = parts.path.rstrip("/")
    out = [f"{origin}/.well-known/{name}{path}"] if path else []
    out.append(f"{origin}/.well-known/{name}")
    return out


def _same_resource(named: Any, url: str) -> bool:
    """Whether metadata's ``resource`` is the server at url (scheme, host,
    port and path; a trailing slash and the case of the host ignored)."""
    if not isinstance(named, str):
        return False
    try:
        a, b = urllib.parse.urlsplit(named), urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return ((a.scheme.lower(), (a.netloc or "").lower(), a.path.rstrip("/"))
            == (b.scheme.lower(), (b.netloc or "").lower(), b.path.rstrip("/")))


async def discover(url: str, label: str, resource_metadata: str = "") -> Server:
    """Everything needed to sign in to the server at url. Raises NoSignIn."""
    try:
        return await _discover(url, label, resource_metadata)
    except NoSignIn:
        raise
    except own_mcp_client.Refused as e:
        raise NoSignIn(str(e)) from None


async def _discover(url: str, label: str, resource_metadata: str) -> Server:
    prm = None
    candidates = ([resource_metadata] if resource_metadata else []) + \
        _well_known(url, "oauth-protected-resource")
    for candidate in dict.fromkeys(candidates):
        if not await _safe(candidate):
            continue
        prm = await _get_json(candidate, label)
        if prm and isinstance(prm.get("authorization_servers"), list):
            break
        prm = None
    if not prm or not prm["authorization_servers"]:
        raise NoSignIn(f"Your {label} server asks for a sign-in but does not "
                       f"say where to sign in.")
    issuer = prm["authorization_servers"][0]
    if not await _safe(issuer):
        raise NoSignIn(f"Your {label} server's sign-in points somewhere I "
                       f"cannot use, so I stopped.")
    asm = None
    for candidate in dict.fromkeys(
            _well_known(issuer, "oauth-authorization-server")[:1]
            + _well_known(issuer, "openid-configuration")[:1]
            + [issuer.rstrip("/") + "/.well-known/openid-configuration"]):
        asm = await _get_json(candidate, label)
        if asm:
            break
    if not asm:
        raise NoSignIn(cannot(label))
    if str(asm.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
        raise NoSignIn(f"Your {label} server's sign-in did not identify itself "
                       f"properly, so I stopped.")
    authorize = asm.get("authorization_endpoint")
    token = asm.get("token_endpoint")
    register = asm.get("registration_endpoint")
    methods = asm.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    auth_method = ("none" if "none" in methods
                   else "client_secret_post" if "client_secret_post" in methods else "")
    if (not register or not authorize or not token or not auth_method
            or "S256" not in (asm.get("code_challenge_methods_supported") or [])):
        raise NoSignIn(cannot(label))
    if not _https(authorize) or not await _safe(token) or not await _safe(register):
        raise NoSignIn(f"Your {label} server's sign-in points somewhere I "
                       f"cannot use, so I stopped.")
    # RFC 9728 3.3: metadata naming another server as the resource would
    # have that server's token sent here. The resource is always this server.
    named = prm.get("resource")
    if named is not None and _same_resource(named, url) is False:
        raise NoSignIn(f"Your {label} server's sign-in is for a different "
                       f"server, so I stopped.")
    resource = url
    scopes = [s for s in prm.get("scopes_supported") or [] if isinstance(s, str)]
    return Server(issuer=issuer, authorize_endpoint=authorize, token_endpoint=token,
                  registration_endpoint=register, auth_method=auth_method,
                  resource=resource, scopes=scopes)


# --- 2. registration -------------------------------------------------------

async def client(server: Server, label: str) -> dict:
    """{"client_id", "client_secret"}: ours with this authorization server,
    registering when there is none for today's redirect."""
    redirect = REDIRECT()
    known = await store.client_for(server.issuer)
    if known and known.get("redirect_uri") == redirect and known.get("client_id"):
        return {"client_id": known["client_id"],
                "client_secret": known.get("client_secret", "")}
    status, doc = await _send("POST", server.registration_endpoint, label,
                              FETCH_TIMEOUT, json={
                                  "client_name": "AIUI",
                                  "redirect_uris": [redirect],
                                  "grant_types": ["authorization_code", "refresh_token"],
                                  "response_types": ["code"],
                                  "token_endpoint_auth_method": server.auth_method})
    if status not in (200, 201) or not isinstance(doc, dict) or not doc.get("client_id"):
        raise NoSignIn(f"Your {label} server did not let this platform register "
                       f"for a sign-in. Try again later.")
    kept = await store.save_client(server.issuer, redirect, {
        "client_id": str(doc["client_id"]),
        "client_secret": str(doc.get("client_secret") or "")})
    logger.info("own mcp: registered with %s", server.issuer)
    return {"client_id": kept["client_id"], "client_secret": kept.get("client_secret", "")}


# --- 3. the authorize address ----------------------------------------------

async def start(email: str, label: str, url: str, resource_metadata: str = "") -> str:
    """Where to send the person's browser. Raises NoSignIn."""
    server = await discover(url, label, resource_metadata)
    registered = await client(server, label)
    verifier = oauth_providers.new_verifier()
    state = oauth_providers.STATES.mint(email, verifier=verifier)
    now = time.time()
    for key in [k for k, (_p, exp) in _PENDING.items() if exp < now]:
        _PENDING.pop(key, None)
    _PENDING[state] = ({
        "label": label, "url": url, "issuer": server.issuer,
        "token_endpoint": server.token_endpoint, "resource": server.resource,
        "client_id": registered["client_id"],
        "client_secret": registered["client_secret"],
        "auth_method": server.auth_method,
    }, now + oauth_providers.STATE_TTL_SEC)
    params = {"response_type": "code", "client_id": registered["client_id"],
              "redirect_uri": REDIRECT(),
              "code_challenge": oauth_providers.challenge_for(verifier),
              "code_challenge_method": "S256", "state": state,
              "resource": server.resource}
    if server.scopes:
        params["scope"] = " ".join(server.scopes)
    joiner = "&" if "?" in server.authorize_endpoint else "?"
    return server.authorize_endpoint + joiner + urllib.parse.urlencode(params)


def take_pending(state: str):
    """(who started, what the callback needs), or None. Spends the state
    either way, so a replayed callback is inert."""
    started = oauth_providers.STATES.take(state)
    item = _PENDING.pop((state or "").strip(), None)
    if not started or not item or item[1] < time.time():
        return None
    return started, item[0]


# --- 4. the exchanges --------------------------------------------------------

def _tokens(doc: dict, old_refresh: str = "") -> dict:
    expires_in = doc.get("expires_in")
    expires_at = (int(time.time() + float(expires_in))
                  if isinstance(expires_in, (int, float)) and expires_in > 0 else 0)
    return {"token": str(doc["access_token"]),
            "refresh_token": str(doc.get("refresh_token") or old_refresh or ""),
            "expires_at": expires_at}


DEAD_CLIENT = ("invalid_client", "unauthorized_client")


async def _drop_dead_client(values: dict, doc: Any) -> None:
    """The server no longer knows our registration: forget the shared one,
    so the next sign-in registers again instead of failing for everybody.
    Only that client id, so a newer registration is never thrown away."""
    if not isinstance(doc, dict) or doc.get("error") not in DEAD_CLIENT:
        return
    try:
        await store.forget_client(values.get("issuer", ""), values.get("client_id", ""))
        logger.info("own mcp: dropped a registration %s no longer accepts",
                    values.get("issuer"))
    except Exception as err:                                # noqa: BLE001
        logger.warning("own mcp: could not drop a dead registration (%s)",
                       type(err).__name__)


def _with_client(data: dict, values: dict) -> dict:
    if values.get("client_secret") and values.get("auth_method") == "client_secret_post":
        data["client_secret"] = values["client_secret"]
    return data


async def exchange(pending: dict, code: str, verifier: str) -> dict:
    """{"token", "refresh_token", "expires_at"} for the code. Raises Refused."""
    label = pending.get("label") or "MCP"
    data = _with_client({"grant_type": "authorization_code", "code": code,
                         "redirect_uri": REDIRECT(),
                         "client_id": pending["client_id"],
                         "code_verifier": verifier,
                         "resource": pending["resource"]}, pending)
    status, doc = await _send("POST", pending["token_endpoint"], label,
                              EXCHANGE_TIMEOUT, data=data)
    if status != 200 or not isinstance(doc, dict) or not doc.get("access_token"):
        logger.info("own mcp: %s refused a code exchange (%s)", pending.get("issuer"),
                    status)
        await _drop_dead_client(pending, doc)
        raise own_mcp_client.Refused(f"{label} did not accept the sign-in. "
                                     f"Start it again from Connections.")
    return _tokens(doc)


async def refresh(secrets: dict, label: str) -> dict:
    """New tokens from the refresh token. Raises LoginEnded when the server
    says the login is over, Refused when it could not be asked."""
    if not secrets.get("refresh_token") or not secrets.get("token_endpoint"):
        raise LoginEnded(ended(label))
    data = _with_client({"grant_type": "refresh_token",
                         "refresh_token": secrets["refresh_token"],
                         "client_id": secrets.get("client_id", ""),
                         "resource": secrets.get("resource") or secrets.get("url", "")},
                        secrets)
    status, doc = await _send("POST", secrets["token_endpoint"], label,
                              EXCHANGE_TIMEOUT, data=data)
    if status == 200 and isinstance(doc, dict) and doc.get("access_token"):
        return _tokens(doc, secrets["refresh_token"])
    if (isinstance(doc, dict) and doc.get("error") in ("invalid_grant", "invalid_client",
                                                       "unauthorized_client")):
        await _drop_dead_client(secrets, doc)
        raise LoginEnded(ended(label))
    raise own_mcp_client.Refused(f"Your {label} server's sign-in did not answer. "
                                 f"Try again in a minute.")
