"""Connect your own third-party account: the HTTP and storage half.

The rules about which providers exist, what each needs, and how a credential is
checked live in connections.py and are not restated here. This file owns three
things: calling the vendor, encrypting what comes back, and never letting a
secret out again.

Connect is deliberately slow-ish. It makes a real request to ClickUp or GitHub
or Notion before it stores anything, so a card that says Connected means that
vendor confirmed the credential and named the account. The alternative, storing
whatever was pasted and finding out at first use, produces a UI that lies.
"""
import asyncio
import json
import logging
import os
import time
import urllib.parse
from typing import Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import connection_health as H
import connect_attempt as CA
import connect_lock
import host_guard
import connections as C
import crypto_utils
import oauth_refresh as F
import trello_connect as T
from auth import current_user, CurrentUser

logger = logging.getLogger("tasks.connections")

router = APIRouter(prefix="/connections")

DATABASE_URL = os.environ.get("DATABASE_URL", "")

#: A vendor that has not answered in this long is treated as unreachable. Long
#: enough for a cold API, short enough that a wedged host does not hold the
#: user's browser open.
VERIFY_TIMEOUT_SEC = 12

#: A renewal happens while somebody waits for a tool call, so it gets less
#: patience than a connect does. Failing it is cheap: the token in hand is
#: still good for another SKEW_SEC and the call goes out on that.
REFRESH_TIMEOUT_SEC = 10


def _now() -> float:
    """Seam, so a test can say what time it is without freezing the clock for
    everything else in the process."""
    return time.time()


#: One renewal at a time per credential, keyed by whose it is.
#:
#: Two tool calls arriving together would otherwise both renew, and a vendor
#: that ROTATES its refresh token retires the first answer when it issues the
#: second, so the loser of the race stores a refresh token that no longer
#: works. In process only, which is enough: there is one tasks container, and
#: the worst a second one could do is waste a renewal.
_REFRESH_LOCKS: Dict[tuple, asyncio.Lock] = {}


def _refresh_lock(email: str, provider_id: str) -> asyncio.Lock:
    key = (email, provider_id)
    lock = _REFRESH_LOCKS.get(key)
    if lock is None:
        lock = _REFRESH_LOCKS[key] = asyncio.Lock()
    return lock


async def _connect():
    import asyncpg
    return await asyncpg.connect(DATABASE_URL)


PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL",
                                 "https://ai-ui.coolestdomain.win")


#: The public shape of a callback, and the only URL of ours a person
#: connecting ever sees: it sits in the address bar while they approve, and
#: it is what gets registered with the vendor.
#:
#: /connect/<app>/callback rather than /api/tasks/connections/<app>/oauth/
#: callback (2026-11-03). The old one is not wrong and nothing about it
#: restricted anybody, but "api/tasks" is the name of a container and a
#: database schema, and a person deciding whether to trust us with their
#: Trello should not be reading our plumbing to do it.
#:
#: The old path still serves the same handler and always will: tokens were
#: issued against it, and a registered callback that stops answering is a
#: connect that fails with nothing to explain it.
PUBLIC_CALLBACK = "/connect/{provider}/callback"


def _redirect_uri(provider_id: str) -> str:
    """Where the vendor sends the browser back. Must match what was registered
    with them exactly, character for character."""
    return (PUBLIC_BASE_URL.rstrip("/")
            + PUBLIC_CALLBACK.format(provider=provider_id))


class ConnectBody(BaseModel):
    #: field name -> value, matching connections.required_fields(provider).
    values: Dict[str, str] = {}


async def _stored(conn, email: str) -> Dict[str, dict]:
    rows = await conn.fetch(
        "SELECT provider, account_label, updated_at, check_ok, checked_at "
        "FROM tasks.user_connections WHERE email = $1", email)
    return {r["provider"]: {
        "account_label": r["account_label"],
        "updated_at": r["updated_at"].isoformat(),
        # None means nothing has been learned about this one yet, which is
        # every connection made before 068 and every one nobody has used.
        "check_ok": r["check_ok"],
        "checked_at": (r["checked_at"].isoformat()
                       if r["checked_at"] else None),
    } for r in rows}


def _oauth_ready(provider_id: str) -> bool:
    """True only when the vendor can be connected in one click AND this
    deployment registered an app for it.

    Named `oauth` on the wire because that is what the card has called it
    since it existed, and renaming a field the page reads buys nothing. It
    means "offer the button rather than the paste form", which for Trello is
    true without any OAuth being involved: it has none (2026-10-30).

    Import is local so a missing module can never break the listing.
    """
    try:
        if provider_id == T.PROVIDER_ID:
            return T.configured()
        import oauth_providers as O
        return O.configured(provider_id)
    except Exception:
        return False


def _notion_by_mcp() -> bool:
    """Notion's one-click goes to its hosted MCP server's sign-in when
    OWN_MCP_OAUTH is on (it needs no Notion app). Never raises."""
    try:
        import own_mcp_oauth
        return own_mcp_oauth.ENABLED()
    except Exception:                                       # noqa: BLE001
        return False


def _describe(provider: C.Provider, stored: dict,
              stuck: dict = None, mcp_hosts=frozenset()) -> dict:
    """Everything the card needs, and nothing that could be a secret.

    ``mcp_hosts`` are the own MCP servers this person is signed in to: a
    sign-in to Notion's hosted server is Notion connected, so the chat's
    Connect button, "Connect, then carry on" and the card all agree."""
    hit = stored.get(provider.id)
    walled = (stuck or {}).get(provider.id)
    notion = provider.id == "notion"
    by_mcp = notion and "mcp.notion.com" in (mcp_hosts or ())
    card = {
        "provider": provider.id,
        "label": provider.label,
        # Stays TRUE for a rejected credential. Three states, not two:
        # something is stored, it has a name on it, and the fix is one
        # button rather than a fresh setup. Other code reads this to decide
        # which skills a person can use at all, and a dead GitHub token is
        # still a GitHub connection for that question.
        "connected": bool(hit) or by_mcp,
        # Only ever true when a vendor actually said no. `is False` rather
        # than `not ...` on purpose: None is "nobody has used it yet", and
        # silence is not evidence.
        "needs_reconnect": (hit or {}).get("check_ok") is False,
        "checked_at": (hit or {}).get("checked_at"),
        "account_label": ((hit or {}).get("account_label") if hit
                          else "Signed in with Notion" if by_mcp else None),
        "connected_at": (hit or {}).get("updated_at"),
        "where": provider.where,
        # Whether this deployment can offer click-and-approve. False keeps the
        # paste-a-token form, which is what every provider has today.
        "oauth": _oauth_ready(provider.id) or (notion and _notion_by_mcp()),
        "fields": [{"name": f.name, "label": f.label, "secret": f.secret,
                    "placeholder": f.placeholder} for f in provider.fields],
        # Started again and again and never came back. Measured
        # 2026-11-18: somebody tried Airtable eleven times in an
        # hour, the vendor never called back once, and the card
        # showed them the same button every time. None of the
        # failure stages fired, so nothing else here knows.
        "stuck": CA.stuck_line(provider.label, walled)
                 if walled else "",
    }
    if hit or by_mcp:
        card["via"] = "token" if hit else "mcp"
    return card


@router.get("")
async def list_connections(user: CurrentUser = Depends(current_user)):
    """Every provider the user can connect, and whether they have.

    Fails open to "nothing connected" rather than erroring: the dialog listing
    the apps is more useful than an error, and a wrong "connected" is the only
    answer here that would actually mislead.
    """
    stored = {}
    try:
        conn = await _connect()
        try:
            stored = await _stored(conn, user.email)
        finally:
            await conn.close()
    except Exception as e:
        logger.warning("connections: read failed: %s", e)
    # Never worth failing the listing for: a card with no notice is
    # where we already were.
    stuck = {}
    try:
        stuck = CA.stuck_for(user.email, await CA.for_email(user.email))
    except Exception as e:                                  # noqa: BLE001
        logger.warning("connections: could not read attempts (%s)",
                       type(e).__name__)
    hosts = set()
    try:
        import own_mcp_store
        hosts = await own_mcp_store.signed_in_hosts(user.email)
    except Exception as e:                                  # noqa: BLE001
        logger.warning("connections: could not read sign-ins (%s)",
                       type(e).__name__)
    return {"connections": [_describe(p, stored, stuck, hosts)
                            for p in C.PROVIDERS.values()]}


async def _ask_vendor(provider: C.Provider, values: Dict[str, str],
                      email: str = "") -> tuple:
    """(ok, account_label, error). Never raises, never echoes a credential.

    Shared by connect and test on purpose: "is this credential real" must be
    the same question both times, or a connection can pass one and fail the
    other for no reason a user could understand.

    Given an `email`, this also writes down what the vendor's answer says
    about the stored credential. That is the Test button's whole job, and
    it would be strange to ask, be told no, and leave the card saying yes.
    Optional because a CONNECT asks this before any row exists.
    """
    try:
        req = C.verify_request(provider.id, values)
    except ValueError as e:
        return False, None, str(e)

    # Every address this name resolves to has to be public, and this is the
    # one place to ask: both the connect and the Test button come through
    # here, and here somebody is waiting and can read the answer. The
    # literal half of the rule lives in `vendor_auth` instead, because that
    # runs on every tool call; this half needs DNS and `localtest.me` is a
    # real registered name whose A record is 127.0.0.1, so without it the
    # literal half is a speed bump. Asked for every provider rather than
    # only the two with a typed URL: for a fixed vendor host it can fail
    # only when the request was going to fail anyway, and a connector added
    # later is covered without anybody remembering to add it here.
    said = await host_guard.problem(req.url)
    if said:
        return False, None, said

    try:
        async with httpx.AsyncClient(timeout=VERIFY_TIMEOUT_SEC) as client:
            r = await client.request(req.method, req.url, headers=req.headers,
                                     params=req.params or None, json=req.body)
    except Exception as e:
        # The exception can carry the URL, which for n8n and Zapier is user
        # supplied and for Trello carries the credential in its query string.
        # Log the type only.
        logger.warning("connections: %s unreachable (%s)", provider.id,
                       type(e).__name__)
        return False, None, ("Could not reach " + provider.label
                             + " just now. Try again in a moment.")

    # What this answer says about the credential, if anything. A 403 says
    # nothing: it is a plan limit or a permission far more often than a bad
    # token, and PR #182 was the cost of conflating them.
    if email:
        await H.note(email, provider.id, r.status_code)

    if r.status_code in (401, 403):
        return False, None, (provider.label + " rejected that credential. It "
                             "may have expired or been revoked. Reconnect it "
                             "to fix this.")
    if r.status_code >= 400:
        # Never r.text: vendors echo the request, credential included.
        logger.warning("connections: %s verify returned %s", provider.id,
                       r.status_code)
        return False, None, (provider.label + " returned an error ("
                             + str(r.status_code) + "). The credential may not "
                             "have the right permissions.")
    try:
        payload = r.json()
    except Exception:
        payload = {}
    if C.graphql_refused(payload):
        # A GraphQL vendor (Linear, monday.com) can refuse with HTTP 200 and
        # an errors list. Read as a success, a credential that cannot even
        # say who it belongs to was saved as Connected.
        logger.warning("connections: %s verify answered 200 with errors",
                       provider.id)
        return False, None, (provider.label + " did not accept that "
                             "credential. Check it and paste it again.")
    return True, C.account_label(provider.id, payload), None


@router.get("/{provider_id}/oauth/start")
async def oauth_start(provider_id: str,
                      user: CurrentUser = Depends(current_user),
                      response: Response = None):
    """Where to send the browser to approve this connection.

    Returns a URL rather than redirecting, so the caller can open it in a popup
    and leave the dialog underneath.
    """
    import oauth_providers as O

    if not C.provider(provider_id):
        raise HTTPException(status_code=404, detail="Unknown app.")

    # Trello is one click but not OAuth 2.0: it has no code exchange, only
    # its own 1/authorize flow. Same button, same popup, different road.
    if provider_id == T.PROVIDER_ID:
        if not T.configured():
            raise HTTPException(
                status_code=503,
                detail="One-click connect is not set up for this app yet.")
        state = O.STATES.mint(user.email)
        connect_lock.arm(response, state)
        back = (_redirect_uri(provider_id) + "?state="
                + urllib.parse.quote(state, safe=""))
        return {"url": T.authorize_url(back)}

    # Notion with no app of our own: sign in to its hosted MCP server
    # instead, which registers itself and can write as well as read.
    if (provider_id == "notion" and not O.configured(provider_id)
            and _notion_by_mcp()):
        import routes_own_mcp
        return {"url": await routes_own_mcp.sign_in_url(
            user.email, "Notion", routes_own_mcp.NOTION_MCP, response)}

    if not O.configured(provider_id):
        raise HTTPException(
            status_code=503,
            detail="One-click connect is not set up for this app yet.")

    client_id, _ = O.client_credentials(provider_id)

    # A PKCE vendor needs a one-time secret minted NOW and kept beside the
    # state, because the authorize URL and the exchange are two separate
    # requests and the verifier has to survive between them without ever
    # travelling through the browser. Empty for every other vendor, and
    # `authorize_url` ignores it for them rather than appending an unknown
    # parameter to somebody else's consent screen.
    verifier = O.new_verifier() if O.PROVIDERS[provider_id].pkce else ""
    state = O.STATES.mint(user.email, verifier=verifier)
    connect_lock.arm(response, state)

    # A FIRST GitHub connect goes to the install page, where the person
    # picks their repositories and comes straight back (2026-11-04, Ralph:
    # "use the default one please like in the vercel").
    #
    # GitHub splits this in two. Authorising says who you are; installing
    # grants repository access. Our app is registered with "request user
    # authorization during installation", and GitHub's docs are explicit
    # that such an app CANNOT have a separate setup URL: the install
    # redirects to the callback as part of the authorization flow. So the
    # install page gives both in one approval, which is the whole point.
    #
    # Only for somebody with nothing stored. For an app already installed,
    # that same URL shows Configure instead, finishes on GitHub and never
    # redirects back with a code. That was measured in the log as seven
    # oauth/start calls and zero callbacks when this route pointed every
    # connect at the install page, so the two cases genuinely differ and
    # the ordinary authorize URL is what a reconnect needs.
    # Recorded the moment we send them out, because the commonest
    # failure of all is a person who never comes back, and until now that
    # left no trace whatsoever.
    await CA.record(user.email, provider_id, "started")

    if provider_id == "github" and not await _has_connection(user.email,
                                                             provider_id):
        install = O.install_url(state)
        if install:
            return {"url": install}

    return {"url": O.authorize_url(provider_id, client_id=client_id,
                                   redirect_uri=_redirect_uri(provider_id),
                                   state=state, verifier=verifier)}


async def _has_connection(email: str, provider_id: str) -> bool:
    """Whether this person already has this app connected.

    Existence only, so nothing is decrypted to answer a question about
    which page to open.

    Fails CLOSED, to False, on purpose. Unreachable means "treat them as
    new", which sends them to the install page: that page works for a
    first install and, for somebody who turns out to be installed already,
    shows them their repository selection. The other way round, a blip
    would send a first-timer to authorize and leave them connected to
    nothing.
    """
    try:
        conn = await _connect()
    except Exception:                                       # noqa: BLE001
        return False
    try:
        row = await conn.fetchrow(
            "SELECT 1 FROM tasks.user_connections "
            "WHERE email = $1 AND provider = $2", email, provider_id)
        return row is not None
    except Exception:                                       # noqa: BLE001
        logger.warning("could not check for an existing connection",
                       exc_info=True)
        return False
    finally:
        try:
            await conn.close()
        except Exception:                                   # noqa: BLE001
            pass


#: The clean public path, mounted at the root rather than under this
#: router's /connections prefix, because the point of it is the shape.
#: One handler, two paths: a second implementation would be a second thing
#: to keep correct, and this one decides who a grant belongs to.
public_router = APIRouter()


@public_router.get("/connect/{provider_id}/callback")
async def oauth_callback_public(request: Request, provider_id: str,
                                code: str = "", state: str = "",
                                error: str = ""):
    """The callback people actually see. Delegates, never duplicates."""
    return await oauth_callback(provider_id, code=code, state=state,
                                error=error, request=request)


@router.get("/{provider_id}/oauth/callback")
async def oauth_callback(provider_id: str, code: str = "", state: str = "",
                         error: str = "", error_description: str = "",
                         request: Request = None):
    """Where the vendor sends the browser back.

    Deliberately NOT authenticated by the session. The user this grant belongs
    to is the one named by `state`, minted for them when they started and
    spendable once. Trusting the session instead would let anyone who can make
    a signed-in browser follow this URL attach their own vendor account to
    somebody else's user, silently.
    """
    import oauth_providers as O

    provider = C.provider(provider_id)

    # Trello lands here with the token after the '#', which the browser keeps
    # to itself and never sends. So this serves a page that reads it there
    # and posts it to /oauth/token below. Nothing is decided here.
    if provider and provider_id == T.PROVIDER_ID:
        if error:
            return _oauth_done(False, "Cancelled, or Trello refused the "
                                      "request.")
        return _trello_catch_fragment(state)

    if not provider or not O.supports_oauth(provider_id):
        return _oauth_done(False, "Unknown app.")
    if error:
        # The vendor's own reason, when it gave one that is not simply
        # "they pressed Cancel". Without it a mistake in OUR authorize URL
        # and a person changing their mind produce the same sentence, and
        # the first real connect of a new provider is exactly when that
        # difference matters: `invalid_scope` means the scope string or its
        # encoding is wrong, which nobody can guess from "Cancelled".
        # Either they pressed Cancel or the vendor refused because OUR
        # authorize URL is wrong: `invalid_scope` is us, not them. No email,
        # because the state that carries it has not been opened yet, and
        # opening it here would spend a one-use value on a dead end.
        await CA.record("", provider_id, "declined")
        return _oauth_done(False, "Cancelled, or " + provider.label
                           + " refused the request." + _vendor_reason(error,
                                                                      error_description))

    started = O.STATES.take(state)
    if not started:
        # Expired, replayed or forged. All three get the same answer. The
        # email is unknown for the same reason: the state was what carried it.
        await CA.record("", provider_id, "state_bad")
        return _oauth_done(False, "That approval link has expired. Start the "
                                  "connection again.")
    email = started.email
    # The state names the person; the cookie proves this is the browser
    # they started in (connect_lock.py). A link somebody else started and
    # sent along ends here, with the state already spent.
    if not connect_lock.passes(request, state):
        await CA.record(email, provider_id, "other_browser")
        return _oauth_done(False, connect_lock.OTHER_BROWSER)
    if not code:
        await CA.record(email, provider_id, "no_code")
        return _oauth_done(False, provider.label + " did not return a code.")

    client_id, client_secret = O.client_credentials(provider_id)
    prov = O.PROVIDERS[provider_id]

    # Checked BEFORE anything is sent. A code can be spent once, so
    # exchanging one we cannot prove ownership of would burn it and earn an
    # `invalid_grant` the person has no way to act on.
    if prov.pkce and not started.verifier:
        logger.warning("oauth: %s callback had no PKCE verifier", provider_id)
        await CA.record(email, provider_id, "verifier_missing")
        return _oauth_done(False, "That approval link has expired. Start the "
                                  "connection again.")

    try:
        auth = (client_id, client_secret) if prov.token_auth == "basic" else None
        body = {"grant_type": "authorization_code", "code": code,
                "redirect_uri": _redirect_uri(provider_id)}
        if O.client_in_body(provider_id):
            body.update({"client_id": client_id,
                         "client_secret": client_secret})
        if prov.pkce:
            # The half that never went through the browser, which is what
            # makes a stolen code worthless.
            body["code_verifier"] = started.verifier
        # GitHub answers in `key=value&key=value` unless asked for JSON, and
        # every provider here is read with r.json(). Harmless to the others.
        headers = {"Accept": "application/json"}
        # Empty unless the vendor documents base64URL, which only Airtable
        # does. Notion's standard Basic still rides on httpx's `auth`.
        headers.update(O.basic_header(provider_id))
        # HubSpot and GitHub want a form; Notion and ClickUp document JSON.
        sent = ({"data": body} if prov.token_body == "form"
                else {"json": body})
        async with httpx.AsyncClient(timeout=VERIFY_TIMEOUT_SEC) as client:
            r = await client.post(prov.token_endpoint, auth=auth,
                                  headers=headers, **sent)
    except Exception as e:
        logger.warning("oauth: %s token exchange unreachable (%s)",
                       provider_id, type(e).__name__)
        await CA.record(email, provider_id, "exchange_unreachable")
        return _oauth_done(False, "Could not reach " + provider.label + ".")

    if r.status_code >= 400:
        # Never r.text: a failed exchange echoes the request, and the request
        # carries the client secret.
        logger.warning("oauth: %s token exchange returned %s",
                       provider_id, r.status_code)
        await CA.record(email, provider_id, "exchange_refused", r.status_code)
        return _oauth_done(False, provider.label + " rejected the approval.")

    try:
        values, label = O.read_token_response(provider_id, r.json())
    except Exception as e:
        logger.warning("oauth: %s token response unusable (%s)",
                       provider_id, type(e).__name__)
        await CA.record(email, provider_id, "token_unusable")
        return _oauth_done(False, provider.label
                           + " did not return a usable token.")

    # An Atlassian OAuth token does not know which Jira it is for, and
    # cannot address one until this call has been made: accessible-resources
    # names the sites the token can reach and gives each a CLOUD ID, and
    # every later call goes to api.atlassian.com/ex/jira/<cloudid>.
    #
    # So this hop runs BEFORE the usual vendor probe, because the probe
    # builds its URL from the credential and there is no URL to build yet.
    # It is also the proof the token works, being an authenticated call
    # Atlassian answered, which is why the label is taken from it.
    jira_sites = []
    if provider_id == "jira":
        jira_sites = await _jira_sites(values)
        if jira_sites is None:
            logger.warning("oauth: jira approved, could not read the sites")
            await CA.record(email, provider_id, "probe_unreachable")
            return _oauth_done(False, "Approved, but IO could not ask which "
                                      "Jira site to use. Try connecting "
                                      "again in a moment.")
        if not jira_sites:
            # Approved, token works, reaches nothing. Same shape as a
            # GitHub App installed nowhere, and the same answer: refuse,
            # rather than store a connection that passes every check and
            # does nothing.
            logger.warning("oauth: jira token reaches no site")
            await CA.record(email, provider_id, "no_site")
            return _oauth_done(
                False, "Approved, but that account can reach no Jira site. "
                       "Open Jira in your browser first, then connect again.")
        first = jira_sites[0]
        values["cloud_id"] = str(first.get("id") or "")
        values["site_url"] = str(first.get("url") or "")
        label = str(first.get("name") or first.get("url") or provider.label)

    # GitHub and ClickUp hand back a token and nothing else, so the account
    # has to be asked for by name. Doing it here also proves the token works
    # before any card claims a connection, which is the same question the
    # paste form and the Test button ask, through the same function.
    if not label:
        ok, vendor_label, why = await _ask_vendor(provider, values)
        if not ok:
            logger.warning("oauth: %s approved but the token did not work "
                           "(%s)", provider_id, why)
            await CA.record(email, provider_id, "token_rejected")
            return _oauth_done(False, provider.label + " approved the "
                               "connection, but the token it gave back did "
                               "not work.")
        label = vendor_label or provider.label

    # A GitHub App that is authorised but not INSTALLED anywhere reaches no
    # repositories at all, while /user answers perfectly and the card says
    # Connected as the right person. Measured on the first real connect
    # (2026-11-03): login right, installations 0, repositories 0.
    #
    # Refused rather than stored, because the alternative is a connection
    # that passes every check we make and does nothing, which costs an
    # afternoon to tell apart from a broken tool.
    if provider_id == "github" and O.GITHUB_APP_SLUG:
        reach = await _github_installations(values)
        if reach == 0:
            # Not a refusal with nowhere to go. Authorising and installing
            # are two acts, this is the second one, and the person has no
            # way to find that page on their own.
            logger.warning("oauth: github authorised with no installation")
            await CA.record(email, provider_id, "no_install")
            return _oauth_done(
                False, "Authorised. One more step: IO needs to be installed "
                       "on the account that holds your repositories before "
                       "it can see any code.",
                link=O.install_url(), link_text="Install IO on GitHub")

    try:
        await _store_connection(email, provider_id, values, label)
    except Exception as e:
        logger.warning("oauth: %s could not store (%s)", provider_id,
                       type(e).__name__)
        await CA.record(email, provider_id, "store_failed")
        return _oauth_done(False, "Could not save that connection.")

    logger.info("oauth: %s connected %s as %s", email, provider_id, label)
    await CA.record(email, provider_id, "connected")

    if provider_id == "github":
        # A GitHub connect ALWAYS ends with a way to choose repositories,
        # even when one is already installed (2026-11-04, Ralph: "it didnt
        # choose my repo or any of my option it just connected").
        #
        # The link used to appear only for somebody with NO installation.
        # That is the one case where it is unmissable and the only case it
        # was offered: anybody who had installed it once was shown
        # "Connected" and no way to change which repositories it covers,
        # which is the thing they came to do. GitHub's own page says
        # Configure rather than Install in that state and edits the
        # selection, so it is the right destination either way.
        return _oauth_done(
            True, _github_said(label, await _github_repos(values)),
            link=O.install_url(), link_text="Choose which repositories")

    if provider_id == "jira":
        return _oauth_done(True, _jira_said(label, jira_sites))

    # No "you can close this window" here: whether that is the right thing
    # to say depends on whether this is a popup or a tab, and only the page
    # itself knows that.
    return _oauth_done(True, "Connected to " + label + ".")


#: Most of a vendor's refusal we will repeat. Theirs is a sentence;
#: anything longer is not a sentence, and this one lands on a page.
MAX_REASON = 200

#: The codes that mean "they pressed Cancel". Repeating a reason for these
#: turns a person changing their mind into something that reads like a
#: fault.
_CANCELLED = frozenset({"access_denied", "user_cancelled_authorize",
                        "user_denied"})


def _vendor_reason(error: str, description: str = "") -> str:
    """The vendor's own account of a refusal, when it is worth repeating.

    Safe to show: this is the BROWSER leg of OAuth, which never carries
    the client secret, and it goes onto the page through textContent like
    every other message here. The code is kept as well as the sentence,
    because `invalid_scope` is the searchable half.
    """
    code = " ".join(str(error or "").split())[:60]
    said = " ".join(str(description or "").split())[:MAX_REASON]
    if code in _CANCELLED and not said:
        return ""
    bits = [b for b in (said, "(" + code + ")" if code else "") if b]
    return (" " + " ".join(bits)) if bits else ""


async def _jira_sites(values: dict):
    """Which Jira sites this OAuth token can reach.

    `None` when the question could not be asked, which is deliberately not
    an empty list: a network blip must not read as "this account has no
    Jira", and a credential with no cloud id cannot address any Jira at
    all, so neither answer may be stored.
    """
    try:
        async with httpx.AsyncClient(timeout=VERIFY_TIMEOUT_SEC) as client:
            r = await client.get(
                "https://api.atlassian.com/oauth/token/accessible-resources",
                headers={"Authorization": "Bearer "
                                          + str((values or {}).get("token") or ""),
                         "Accept": "application/json"})
    except Exception:                                       # noqa: BLE001
        logger.warning("jira: could not ask which sites the token covers")
        return None
    if r.status_code != 200:
        logger.warning("jira: accessible-resources returned %s", r.status_code)
        return None
    try:
        got = r.json()
    except Exception:                                       # noqa: BLE001
        return None
    if not isinstance(got, list):
        return None
    return [s for s in got if isinstance(s, dict) and s.get("id")]


def _jira_said(label: str, sites: list) -> str:
    """What the done page says about a Jira connect.

    One site is the ordinary case and says what every other connect says.
    SEVERAL has to be named: accessible-resources can list more than one,
    IO uses the first, and somebody whose work is on the second has no way
    to tell from a card that only says Connected.
    """
    n = len(sites or [])
    if n <= 1:
        return "Connected to Jira as " + label + "."
    return ("Connected to Jira as " + label + ". That account can reach "
            + str(n) + " Jira sites and IO is using this one. Choosing a "
            "different site is not built yet, so say which one you need.")


def _oauth_done(ok: bool, message: str, link: str = "",
                link_text: str = "") -> HTMLResponse:
    """A tiny page for the popup: tell the opener, then say what happened.

    The message goes in through textContent, never interpolated markup: it can
    carry a vendor-supplied workspace name.

    `link` is a way forward when there is one, and a page carrying one does
    NOT close itself: a popup that vanishes before anybody can read, let
    alone click, is the same as no link at all.
    """
    import json as _json

    def _js(value):
        """JSON safe to sit inside a <script> block.

        json.dumps escapes quotes and backslashes and NOT "<", so a vendor
        workspace called "</script><script>..." would close the block it is
        embedded in and run, on our own origin.
        """
        return (_json.dumps(value)
                .replace("<", chr(92) + "u003c")
                .replace(">", chr(92) + "u003e")
                .replace("&", chr(92) + "u0026"))

    payload = _js({"aiuiOauth": True, "ok": bool(ok)})
    safe = _js(str(message))
    href = _js(str(link or ""))
    label = _js(str(link_text or "Continue"))
    back = _js(PUBLIC_BASE_URL.rstrip("/") + "/")
    style = ("font-family:-apple-system,Segoe UI,sans-serif;background:#111113;"
             "color:#ededee;display:flex;align-items:center;"
             "justify-content:center;height:100vh;margin:0;text-align:center")
    # Quotes written as quotes.
    #
    # This markup used to be assembled with "@" standing in for a double
    # quote and unescaped once at the end. Every "@" in the page became a
    # quote, INCLUDING the ones inside the message, and the message is
    # "Connected to Airtable as aiui.teams@gmail.com": that closed the JS
    # string early, the whole script was a SyntaxError, and nothing in it
    # ran. Not the text, not the postMessage, not the close. Which is
    # exactly what Ralph was looking at on 2026-11-11 while the connection
    # itself had already been stored.
    #
    # Attribute values come through _js, which is a JSON string and
    # therefore already quoted, the same way _trello_catch_fragment does
    # it. There is no placeholder left to collide with anybody's data.
    page = (
        "<!doctype html><meta charset=utf-8><title>Connection</title>"
        "<body style=" + _js(style) + ">"
        "<div><p id=m style=" + _js("font-size:15px;line-height:1.5") + "></p>"
        "<p><a id=a hidden style="
        + _js("color:#8ab4f8;font-size:15px") + "></a></p></div>"
        "<script>(function () {"
        # The function is load-bearing. At global scope `var opener = null`
        # IS `window.opener = null`: a var declaration there writes through
        # to the window object, so the page blinded itself to its own
        # opener one line before reading it, and every popup took the tab
        # branch. Found by the browser test, which is the only thing that
        # could have found it.
        "var m = document.getElementById('m'),"
        "    a = document.getElementById('a');"
        "var said = " + safe + ", href = " + href + ";"
        # The whole page turns on this. A popup has somebody to tell and
        # can close itself; a TAB has neither, and window.close() on a
        # window a script did not open is refused silently, so a page
        # written for the popup leaves a person staring at nothing.
        "var opener = null;"
        "try { opener = (window.opener && window.opener !== window)"
        "               ? window.opener : null; } catch (e) { opener = null; }"
        "m.textContent = said + (opener ? ' You can close this window.'"
        "                               : ' You can go back to IO now.');"
        "if (href) { a.href = href; a.textContent = " + label + ";"
        "            a.hidden = false; }"
        "else if (!opener) { a.href = " + back + ";"
        "                    a.textContent = 'Back to IO'; a.hidden = false; }"
        "if (!opener) { m.style.fontSize = '22px'; }"
        "if (opener) { try { opener.postMessage(" + payload + ", '*'); }"
        "              catch (e) {} }"
        # A page carrying a link does NOT close itself: a popup that
        # vanishes before anybody can read, let alone click, it is the
        # same as no link at all.
        "if (opener && !href) { setTimeout(function () "
        "{ try { window.close(); } catch (e) {} }, 2500); }"
        "})();</script></body>"
    )
    return HTMLResponse(page)


def _trello_catch_fragment(state: str) -> HTMLResponse:
    """The page Trello returns to, whose only job is to hand the token back.

    A URL fragment is never sent to a server, so this is the only way to
    receive a token from Trello's 1/authorize flow. The page reads
    location.hash, posts it to /oauth/token, and then shows whatever that
    says.

    The fragment is cleared from the address bar immediately, so the token
    does not sit in history or get copied out of the bar by somebody sharing
    a link.
    """
    import json as _json

    def _js(value):
        return (_json.dumps(value)
                .replace("<", chr(92) + "u003c")
                .replace(">", chr(92) + "u003e")
                .replace("&", chr(92) + "u0026"))

    style = ("font-family:-apple-system,Segoe UI,sans-serif;background:#111113;"
             "color:#ededee;display:flex;align-items:center;"
             "justify-content:center;height:100vh;margin:0;text-align:center")
    body = (
        "<!doctype html><meta charset=utf-8>"
        "<title>Connecting Trello</title>"
        "<body style=" + _js(style) + "><div id=m>Connecting Trello...</div>"
        "<script>(function(){"
        "var state=" + _js(str(state or "")) + ";"
        "var hash=location.hash||'';"
        # Out of the address bar before anything else, token included.
        "try{history.replaceState(null,'',location.pathname);}catch(e){}"
        "var m=document.getElementById('m');"
        "function done(ok,text){"
        "  m.textContent=text;"
        "  try{if(window.opener)window.opener.postMessage("
        "    {aiuiOauth:true,ok:!!ok},location.origin);}catch(e){}"
        "  if(ok)setTimeout(function(){try{window.close();}catch(e){}},900);"
        "}"
        "fetch('/api/tasks/connections/trello/oauth/token',{method:'POST',"
        "  headers:{'Content-Type':'application/json'},"
        "  body:JSON.stringify({state:state,fragment:hash})})"
        " .then(function(r){return r.json().catch(function(){return {};});})"
        " .then(function(d){done(d&&d.ok,(d&&d.message)||'Could not connect "
        "Trello.');})"
        " .catch(function(){done(false,'Could not reach the server.');});"
        "})();</script></body>")
    return HTMLResponse(body)


async def _github_installations(values: dict) -> int:
    """How many accounts this GitHub App is installed on, for this person.

    -1 when the question could not be asked, which is deliberately NOT zero:
    a network blip must not look like "install it", and must not throw away
    a grant somebody just approved.
    """
    try:
        auth = C.vendor_auth("github", values)
        async with httpx.AsyncClient(timeout=VERIFY_TIMEOUT_SEC) as client:
            r = await client.get(auth.base_url + "/user/installations",
                                 headers=auth.headers, params=auth.params)
        if r.status_code != 200:
            return -1
        return int((r.json() or {}).get("total_count") or 0)
    except Exception:                                       # noqa: BLE001
        logger.warning("github: could not count installations", exc_info=True)
        return -1


#: How many repository names the done page will read out. Somebody with
#: forty does not need forty on a popup; they need to know it worked and
#: where to change it.
REPOS_NAMED = 4

#: Installations to ask about. Almost everybody has one. The cap is here so
#: a person who belongs to many organisations cannot turn one connect into
#: twenty vendor calls.
MAX_INSTALLATIONS_ASKED = 3


async def _github_repos(values: dict) -> Optional[List[str]]:
    """Which repositories IO can actually see, for this person.

    None when the question could not be asked, which is NOT the empty list:
    "we could not look" and "it has been given none" need different words,
    and only one of them is alarming.

    Authorisation says who you are; INSTALLATION is what grants repository
    access, and the two are chosen on different pages. So a token can be
    perfectly valid and reach nothing at all.
    """
    try:
        auth = C.vendor_auth("github", values)
        names: List[str] = []
        async with httpx.AsyncClient(timeout=VERIFY_TIMEOUT_SEC) as client:
            r = await client.get(auth.base_url + "/user/installations",
                                 headers=auth.headers, params=auth.params)
            if r.status_code != 200:
                return None
            installs = ((r.json() or {}).get("installations")
                        or [])[:MAX_INSTALLATIONS_ASKED]
            for inst in installs:
                iid = (inst or {}).get("id")
                if iid is None:
                    continue
                rr = await client.get(
                    auth.base_url + "/user/installations/%s/repositories" % iid,
                    headers=auth.headers,
                    params=dict(auth.params or {}, per_page="100"))
                if rr.status_code != 200:
                    continue
                for repo in ((rr.json() or {}).get("repositories") or []):
                    full = str((repo or {}).get("full_name") or "").strip()
                    if full and full not in names:
                        names.append(full)
        return names
    except Exception:                                       # noqa: BLE001
        logger.warning("github: could not list repositories", exc_info=True)
        return None


def _github_said(label: str, repos: Optional[List[str]]) -> str:
    """What the done page says after a GitHub connect.

    Pure, so every wording below is testable without a vendor.
    """
    head = "Connected to " + str(label) + "."
    if repos is None:
        # We could not look. Saying nothing about repositories is better
        # than guessing, and the link below still leads to the answer.
        return head
    if not repos:
        return (head + " It cannot see any repositories yet, because none "
                "have been given to it.")
    shown = ", ".join(repos[:REPOS_NAMED])
    more = len(repos) - REPOS_NAMED
    n = "1 repository" if len(repos) == 1 else "%d repositories" % len(repos)
    return (head + " It can see " + n + ": " + shown
            + (" and %d more." % more if more > 0 else "."))


class TrelloTokenBody(BaseModel):
    state: str = ""
    #: Whatever was after the '#'. Parsed on this side so the page stays as
    #: small and dumb as possible.
    fragment: str = ""


@router.post("/trello/oauth/token")
async def trello_oauth_token(body: TrelloTokenBody,
                             request: Request = None) -> dict:
    """Finish a Trello one-click connect.

    Deliberately NOT authenticated by the session, for the same reason the
    OAuth 2.0 callback is not: the person this grant belongs to is the one
    named by `state`, minted for them when they started and spendable once.
    Trusting the session instead would let anyone who can make a signed-in
    browser follow this URL attach their own Trello to somebody else's
    account.
    """
    import oauth_providers as O

    email = O.STATES.consume(body.state)
    if not email:
        # Expired, replayed or forged. All three get the same answer.
        return {"ok": False, "message": "That approval expired. Start the "
                                        "connection again."}
    if not connect_lock.passes(request, body.state):
        await CA.record(email, T.PROVIDER_ID, "other_browser")
        return {"ok": False, "message": connect_lock.OTHER_BROWSER}
    token = T.token_from_fragment(body.fragment)
    if not T.looks_like_token(token):
        # Never echo what ARRIVED: it is either a credential or somebody
        # else's error page, and neither belongs in a response or a log.
        # Trello's own `error` is a different thing, written to be read, and
        # it is the only account anyone gets of what went wrong.
        why = T.error_from_fragment(body.fragment)
        logger.warning("trello: no usable token in the fragment (%s) [%s]",
                       why or "and no reason given",
                       T.describe_fragment(body.fragment))
        return {"ok": False,
                "message": ("Trello refused: " + why) if why
                else "Trello did not return a token."}

    values = T.stored_values(token)
    ok, label, why = await _ask_vendor(C.provider(T.PROVIDER_ID), values)
    if not ok:
        return {"ok": False,
                "message": why or "Trello would not accept that token."}
    try:
        await _store_connection(email, T.PROVIDER_ID, values,
                                label or "Trello")
    except Exception as e:                                  # noqa: BLE001
        logger.warning("trello: could not store (%s)", type(e).__name__)
        return {"ok": False, "message": "Could not save that connection."}
    return {"ok": True, "message": "Trello connected."}


async def _store_connection(email: str, provider_id: str,
                            values, label: str) -> None:
    """Upsert an encrypted credential. Shared by the paste flow and by OAuth."""
    blob = crypto_utils.encrypt(json.dumps(values))
    conn = await _connect()
    try:
        await conn.execute(
            """
            INSERT INTO tasks.user_connections
                (email, provider, secrets_encrypted, account_label,
                 updated_at, check_ok, checked_at)
            VALUES ($1, $2, $3, $4, now(), TRUE, now())
            ON CONFLICT (email, provider) DO UPDATE
                SET secrets_encrypted = EXCLUDED.secrets_encrypted,
                    account_label = EXCLUDED.account_label,
                    updated_at = now(),
                    -- Good by construction: nothing reaches this function
                    -- until _ask_vendor has proved the credential and the
                    -- vendor has named the account.
                    check_ok = TRUE,
                    checked_at = now()
            """,
            email, provider_id, blob, label)
    finally:
        await conn.close()
    # A memo left over from the credential this one replaced would suppress
    # the next write that says the new one works.
    H.forget(email, provider_id)


@router.post("/{provider_id}/test")
async def test_connection(provider_id: str,
                          user: CurrentUser = Depends(current_user)):
    """Ask the vendor, right now, whether the stored credential still works.

    Connecting proved it once and nothing proved it again, so a revoked token
    left the card reading "Connected" until some tool call failed in a chat,
    which is the worst place to discover it.

    A failure never deletes the stored credential. A vendor having a bad minute
    must not throw away something the user pasted; they decide whether to
    replace it.
    """
    provider = C.provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Unknown app.")

    values = await secrets_for(user.email, provider_id)
    if not values:
        return {"provider": provider_id, "ok": False,
                "error": "Not connected yet. Add a credential first."}

    ok, label, error = await _ask_vendor(provider, values, email=user.email)
    return {"provider": provider_id, "ok": ok,
            "account_label": label, "error": error}


@router.post("/{provider_id}")
async def connect(provider_id: str, body: ConnectBody,
                  user: CurrentUser = Depends(current_user)):
    provider = C.provider(provider_id)
    if not provider:
        raise HTTPException(status_code=404, detail="Unknown app.")

    values = {k: v for k, v in (body.values or {}).items()
              if k in C.required_fields(provider_id)}

    missing = C.missing_fields(provider_id, values)
    if missing:
        labels = [f.label for f in provider.fields if f.name in missing]
        raise HTTPException(status_code=400,
                            detail="Still needed: " + ", ".join(labels))

    ok, label, error = await _ask_vendor(provider, values)
    if not ok:
        # 502 when the vendor could not be reached, 400 when it answered and
        # said no. Telling someone their token is wrong because ClickUp was
        # down sends them off to regenerate a perfectly good credential.
        unreachable = error and error.startswith("Could not reach")
        await CA.record(user.email, provider_id,
                        "probe_unreachable" if unreachable
                        else "token_rejected")
        raise HTTPException(status_code=502 if unreachable else 400,
                            detail=error)

    try:
        await _store_connection(user.email, provider_id, values, label)
    except Exception as e:
        logger.warning("connections: write failed: %s", e)
        await CA.record(user.email, provider_id, "store_failed")
        raise HTTPException(status_code=503, detail="Connections unavailable.")

    logger.info("connections: %s connected %s as %s",
                user.email, provider_id, label)
    await CA.record(user.email, provider_id, "connected")
    return {"provider": provider_id, "connected": True, "account_label": label}


@router.delete("/{provider_id}")
async def disconnect(provider_id: str,
                     user: CurrentUser = Depends(current_user)):
    if not C.provider(provider_id):
        raise HTTPException(status_code=404, detail="Unknown app.")
    try:
        conn = await _connect()
    except Exception as e:
        logger.warning("connections: connect failed: %s", e)
        raise HTTPException(status_code=503, detail="Connections unavailable.")
    try:
        await conn.execute(
            "DELETE FROM tasks.user_connections "
            "WHERE email = $1 AND provider = $2", user.email, provider_id)
    finally:
        await conn.close()
    if provider_id == "notion":
        # Disconnect means disconnected: a sign-in to Notion's hosted server
        # shows on this card too, so it goes as well.
        try:
            import own_mcp_client
            import own_mcp_store
            for row in await own_mcp_store.list_for(user.email):
                if row.get("host") == "mcp.notion.com":
                    await own_mcp_store.remove(user.email, row["id"])
                    own_mcp_client.forget((user.email, row["id"]))
        except Exception as e:                              # noqa: BLE001
            logger.warning("connections: could not remove the Notion sign-in "
                           "(%s)", type(e).__name__)
    return {"provider": provider_id, "connected": False}


async def _stored_credential(email: str, provider_id: str) -> Dict[str, str]:
    """What is in the row, decrypted, with nothing decided about it."""
    try:
        conn = await _connect()
    except Exception:
        return {}
    try:
        row = await conn.fetchrow(
            "SELECT secrets_encrypted FROM tasks.user_connections "
            "WHERE email = $1 AND provider = $2", email, provider_id)
    except Exception:
        return {}
    finally:
        await conn.close()
    if not row:
        return {}
    try:
        return json.loads(crypto_utils.decrypt(row["secrets_encrypted"]))
    except Exception as e:
        logger.warning("connections: could not decrypt %s for a user (%s)",
                       provider_id, type(e).__name__)
        return {}


async def _replace_secrets(email: str, provider_id: str,
                           values: Dict[str, str]) -> None:
    """Write a renewed credential, and nothing else.

    Deliberately NOT `_store_connection`, which also writes `account_label`
    and moves `updated_at`. The card shows `updated_at` as when the person
    connected and the label as which account it is; a renewal is neither of
    those things and must not read as one.
    """
    blob = crypto_utils.encrypt(json.dumps(values))
    conn = await _connect()
    try:
        await conn.execute(
            "UPDATE tasks.user_connections SET secrets_encrypted = $1 "
            "WHERE email = $2 AND provider = $3", blob, email, provider_id)
    finally:
        await conn.close()


async def _renewed(email: str, provider_id: str,
                   values: Dict[str, str]) -> Dict[str, str]:
    """Ask the vendor for a new access token, store it, and hand it back.

    EVERY failure path returns the credential we already have, never {}.
    Returning nothing would make every tool say "You have not connected your
    X account yet", which is false and sends somebody off to connect an
    account they already connected. Handing the old token to the vendor gets
    a 401 instead, and `mytools._refusal` already turns that into "Your X
    credential was rejected. It may have expired. Reconnect it from
    Connections." The right words exist; a renewal must not talk over them.

    It also means a vendor having a bad minute costs nothing, because the
    renewal runs SKEW_SEC early and the token in hand still works.
    """
    try:
        # The same redirect the connect used, which HubSpot's refresh asks
        # for and nobody else's does.
        post = F.refresh_post(provider_id, values,
                              redirect_uri=_redirect_uri(provider_id))
    except ValueError:
        return values

    try:
        async with httpx.AsyncClient(timeout=REFRESH_TIMEOUT_SEC) as client:
            resp = await client.post(post["url"],
                                     headers=post.get("headers"),
                                     json=post.get("json"),
                                     data=post.get("data"),
                                     auth=post.get("auth"))
    except Exception as e:
        logger.warning("connections: could not reach %s to renew a token (%s)",
                       provider_id, type(e).__name__)
        return values

    if resp.status_code >= 400:
        # Never the body: a token endpoint's error echoes what was sent to
        # it, and what was sent to it is a credential.
        logger.warning("connections: %s refused to renew a token (HTTP %s)",
                       provider_id, resp.status_code)
        return values

    try:
        fresh = F.after_refresh(values, resp.json(), now=_now())
    except Exception as e:
        logger.warning("connections: %s answered a renewal with no token (%s)",
                       provider_id, type(e).__name__)
        return values

    try:
        await _replace_secrets(email, provider_id, fresh)
    except Exception as e:
        # Usable for this call even though the next one will renew again.
        logger.warning("connections: renewed %s but could not store it (%s)",
                       provider_id, type(e).__name__)
        return fresh

    logger.info("connections: renewed a %s token", provider_id)
    return fresh


async def secrets_for(email: str, provider_id: str) -> Dict[str, str]:
    """The user's decrypted credential, for the code that will eventually call
    the vendor on their behalf. Returns {} when they have not connected.

    Renews it first when it is about to expire, because this is the one place
    a stored credential is decrypted: every per-user tool call, every
    automation and the Trello poller come through here, and none of them has
    to know. A credential with no expiry, which is every one stored today, is
    handed straight back and asks no vendor anything.

    Not exposed as a route, and never will be. The only reason to decrypt is
    to make a request as that user.
    """
    values = await _stored_credential(email, provider_id)
    if not values:
        return {}
    if not (F.expired(values, now=_now())
            and F.refreshable(provider_id, values)):
        return values

    async with _refresh_lock(email, provider_id):
        # Read again under the lock. Whoever got here first has renewed and
        # written by now, and asking the vendor a second time would retire
        # the token they just stored.
        values = await _stored_credential(email, provider_id) or values
        if not (F.expired(values, now=_now())
                and F.refreshable(provider_id, values)):
            return values
        return await _renewed(email, provider_id, values)
