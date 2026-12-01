"""A one-click sign-in finishes only in the browser that started it (2026-12-01).

The state names the person a sign-in is for and is spendable once, but on
its own it does not say WHO comes back with it. Somebody could start a
sign-in on their own account, keep the approval link, and send it to anyone:
whoever approved it attached their own vendor account (Notion, which can
write) to the sender's account, without even using this platform. That is
login CSRF, and every connect callback had it.

So starting a sign-in sets a cookie in that browser, named for the state and
holding its hash, and the return page refuses without it. HttpOnly and
Secure; SameSite=Lax, which a browser still sends when the vendor redirects
back to us with a GET; 15 minutes, the life of the state. The state itself
never goes in the cookie.

``CONNECT_LOCK=0`` turns it off, for a browser that will not keep the
cookie. The test suite runs with it off; tests/test_connect_lock.py turns it
on.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any

from oauth_providers import STATE_TTL_SEC

COOKIE_PREFIX = "aiui_connect_"

OTHER_BROWSER = ("This sign-in was started in a different browser, so nothing "
                 "was saved. Start it again from Connections in this browser.")


def ENABLED() -> bool:  # noqa: N802 - reads like the switch it is
    return os.environ.get("CONNECT_LOCK", "1").strip() != "0"


def _digest(state: str) -> str:
    return hashlib.sha256((state or "").encode("utf-8")).hexdigest()


def cookie_name(state: str) -> str:
    """One cookie per sign-in, so two started at once do not overwrite."""
    return COOKIE_PREFIX + _digest(state)[:16]


def arm(response: Any, state: str) -> None:
    """Mark this browser as the one that started the sign-in for `state`."""
    if not state or response is None:
        return
    response.set_cookie(cookie_name(state), _digest(state),
                        max_age=STATE_TTL_SEC, httponly=True, secure=True,
                        samesite="lax", path="/")


def passes(request: Any, state: str) -> bool:
    """Whether this request comes from the browser that started `state`.
    No request, no state or no matching cookie is a no."""
    if not ENABLED():
        return True
    if request is None or not state:
        return False
    got = request.cookies.get(cookie_name(state), "")
    return bool(got) and hmac.compare_digest(got, _digest(state))
