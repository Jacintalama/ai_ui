"""A Google connect finishes only in the browser that started it (2026-12-02).

The signed state (oauth_state.py) names the person a connect is for, but on
its own it does not say WHO comes back with it. Somebody could press Connect
on their own account, keep Google's approval link, and send it to anyone:
whoever approved it attached their Google account to the sender's account,
and the sender's agents then read that inbox. That is login CSRF.

So starting a connect (/auth/google/link, or /auth/google/start from the
bots) sets a cookie in that browser, named for the state and holding its
hash, and the callback saves nothing without it. HttpOnly and Secure;
SameSite=Lax, which a browser still sends when Google redirects back with a
GET; it lives as long as the state. The state itself never goes in the
cookie.

The same lock as mcp-servers/tasks/connect_lock.py (PR #312). gmail, gdrive
and calendar each build alone, so each has an identical copy of this file;
a test in gmail checks they match. CONNECT_LOCK=0 turns it off.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any

from oauth_state import _TTL_SECONDS as STATE_TTL_SEC

COOKIE_PREFIX = "aiui_connect_"

OTHER_BROWSER = ("This connect was started in a different browser, so nothing "
                 "was saved. Press Connect again in this browser.")


def ENABLED() -> bool:  # noqa: N802 - reads like the switch it is
    return os.environ.get("CONNECT_LOCK", "1").strip() != "0"


def _digest(state: str) -> str:
    return hashlib.sha256((state or "").encode("utf-8")).hexdigest()


def cookie_name(state: str) -> str:
    """One cookie per connect, so two started at once do not overwrite."""
    return COOKIE_PREFIX + _digest(state)[:16]


def arm(response: Any, state: str) -> Any:
    """Mark this browser as the one that started the connect for `state`.
    Returns the response, so a route can `return arm(redirect, state)`."""
    if state and response is not None:
        response.set_cookie(cookie_name(state), _digest(state),
                            max_age=STATE_TTL_SEC, httponly=True, secure=True,
                            samesite="lax", path="/")
    return response


def passes(request: Any, state: str) -> bool:
    """Whether this request comes from the browser that started `state`.
    No request, no state or no matching cookie is a no."""
    if not ENABLED():
        return True
    if request is None or not state:
        return False
    got = request.cookies.get(cookie_name(state), "")
    return bool(got) and hmac.compare_digest(got, _digest(state))
