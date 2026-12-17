"""Saved webhooks on a website chatbot (2026-12-17, design
docs/superpowers/specs/2026-12-17-website-actions-webhooks-tools-design.md).

The owner keeps a list of named outgoing webhooks per chatbot (an n8n
workflow, a Zapier hook, their own server) and any action picks one by id,
instead of typing an address into every action. Each has its own secret,
made once and never changed, that signs every POST (`site_actions.sign`).

Deleting one that a "Send to a webhook" action uses switches that action
off first. The foreign key would only set `webhook_id` to null, and the
action would then read its old address again; an owner who deleted a
webhook means it to stop.

Every owner query joins `tasks.site_chatbot` on `user_email`.
"""
from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone

import site_actions as acts
import site_chatbot as bots

logger = logging.getLogger(__name__)

MAX_WEBHOOKS = 20
MAX_NAME = 60

_COLS = ("w.id::text AS id, w.name, w.url, w.secret, "
         "(SELECT count(*) FROM tasks.site_chatbot_action x WHERE x.webhook_id = w.id) AS used_by")
_MINE = "JOIN tasks.site_chatbot b ON b.id = w.bot_id AND b.user_email = :e"


def clean(body: dict, *, partial: bool = False) -> dict:
    """A webhook as the owner typed it. Raises site_actions.Invalid."""
    body = body if isinstance(body, dict) else {}
    out: dict = {}
    if not partial or "name" in body:
        name = acts._line(body.get("name"), MAX_NAME)
        if not name:
            raise acts.Invalid("Give the webhook a name, like \"Orders (n8n)\".")
        out["name"] = name
    if not partial or "url" in body:
        url = str(body.get("url") or "").strip()
        if not url or len(url) > acts.MAX_URL or not url.lower().startswith("https://"):
            raise acts.Invalid("The webhook address must start with https://.")
        out["url"] = url
    return out


async def list_for(email: str, bid: str) -> list[dict]:
    rows = await bots._run(
        f"SELECT {_COLS} FROM tasks.site_chatbot_webhook w {_MINE} "
        "WHERE w.bot_id = CAST(:b AS UUID) ORDER BY w.created_at",
        {"e": email, "b": bid})
    return [dict(r, used_by=int(r.get("used_by") or 0)) for r in rows]


async def owned(email: str, bid: str, wid: str) -> bool:
    if not bots.is_id(wid):
        return False
    return any(w["id"] == wid for w in await list_for(email, bid))


async def add(email: str, bid: str, body: dict) -> dict:
    w = clean(body)
    await acts.check_url(w["url"])
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot_webhook AS w (bot_id, name, url, secret) "
        "SELECT b.id, :n, :u, :s FROM tasks.site_chatbot b "
        "WHERE b.id = CAST(:b AS UUID) AND b.user_email = :e "
        "AND (SELECT count(*) FROM tasks.site_chatbot_webhook x WHERE x.bot_id = b.id) < :most "
        "RETURNING w.id::text AS id, w.name, w.url, w.secret, 0 AS used_by",
        {"e": email, "b": bid, "n": w["name"], "u": w["url"],
         "s": "sbw_" + secrets.token_urlsafe(24), "most": MAX_WEBHOOKS})
    if not rows:
        if not await bots.get(email, bid):
            raise LookupError("That chatbot was not found.")
        raise acts.Invalid(f"A chatbot can have at most {MAX_WEBHOOKS} webhooks.")
    return dict(rows[0])


async def update(email: str, bid: str, wid: str, body: dict) -> dict:
    w = clean(body, partial=True)
    if "url" in w:
        await acts.check_url(w["url"])
    if w:
        sets = ", ".join(f"{k} = :{k}" for k in w)
        await bots._run(
            f"UPDATE tasks.site_chatbot_webhook w SET {sets}, updated_at = now() "
            "FROM tasks.site_chatbot b WHERE w.id = CAST(:w AS UUID) AND w.bot_id = b.id "
            "AND b.id = CAST(:b AS UUID) AND b.user_email = :e",
            {"e": email, "b": bid, "w": wid, **w})
    found = [x for x in await list_for(email, bid) if x["id"] == wid]
    if not found:
        raise LookupError("That webhook was not found.")
    return found[0]


async def delete(email: str, bid: str, wid: str) -> int:
    """How many actions used it. Its send actions are switched off first.
    Raises LookupError when it is not this owner's."""
    found = [x for x in await list_for(email, bid) if x["id"] == wid]
    if not found:
        raise LookupError("That webhook was not found.")
    await bots._run(
        "UPDATE tasks.site_chatbot_action a SET enabled = false, updated_at = now() "
        "FROM tasks.site_chatbot b WHERE a.webhook_id = CAST(:w AS UUID) AND a.kind = 'webhook' "
        "AND a.bot_id = b.id AND b.id = CAST(:b AS UUID) AND b.user_email = :e",
        {"e": email, "b": bid, "w": wid})
    await bots._run(
        "DELETE FROM tasks.site_chatbot_webhook w USING tasks.site_chatbot b "
        "WHERE w.id = CAST(:w AS UUID) AND w.bot_id = b.id AND b.id = CAST(:b AS UUID) "
        "AND b.user_email = :e",
        {"e": email, "b": bid, "w": wid})
    return found[0]["used_by"]


async def test(email: str, bid: str, wid: str) -> str:
    """POST a signed `sitebot.test` event. Returns a sentence for the owner."""
    found = [x for x in await list_for(email, bid) if x["id"] == wid]
    if not found:
        raise LookupError("That webhook was not found.")
    hook = found[0]
    problem = await acts._problem(hook["url"])
    if problem:
        return (problem.replace("callback URL", "webhook address")
                .replace("callback host", "webhook address"))
    body = json.dumps({"event": "sitebot.test", "sent_at": datetime.now(timezone.utc).isoformat(),
                       "webhook": hook["name"],
                       "message": "This is a test from your website chatbot."}).encode("utf-8")
    try:
        status, _ = await acts._post(hook["url"], body, acts.sign(hook["secret"], body))
    except Exception:                                       # noqa: BLE001
        logger.info("site webhook %s: test could not be sent", wid, exc_info=True)
        return "Could not reach that address. Check it is right and online."
    if status >= 300:
        return f"Sent, but your server answered {status}."
    return f"Sent. Your server answered {status}."
