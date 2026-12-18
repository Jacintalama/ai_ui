"""A website chatbot's chats and leads, as rows in one sheet in Creations.

Owner, 2026-12-18: "Everything in one Sheet", kept "until I delete them".
Every visitor message, every reply and every lead becomes a row of the
sheet "Chats with <agent>", which the owner opens, sorts and downloads in
Creations like any sheet they made. It is the owner's copy: the 30-day
sweep of `site_chatbot_chat` does not touch it.

A sheet holds at most MAX_ROWS rows, so a full one is left as it is and the
next row starts "Chats with <agent> from <date>". A deleted sheet is made
again on the next chat. Writing fails open: the visitor's answer and the
lead never wait for, or fail because of, the sheet.

The rows go where the editor keeps what is typed (`page.EDIT_KEY`), so the
sheet opens with them like a hand-edited one. A sheet the owner has open
and is typing into can save over a row written meanwhile; that is the
editor's own rule for every sheet, and the chat is still in Chats.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone

import creation_page as page
import creations
import site_chatbot as bots
import site_leads

logger = logging.getLogger("site_sheet")

HEAD = ["When", "Visitor", "From", "Message", "Page"]
#: The sheet editor's own limit (creation_kit/sheet.html MAXR).
MAX_ROWS = 1000
#: Below creation_page.MAX_HTML and creations.MAX_DATA, with room to spare.
MAX_CHARS = 280_000
MAX_CELL = 1_000
LEAD_FROM = "Lead form"

_locks: dict[str, asyncio.Lock] = {}
_background: set = set()


# --- the rows (no I/O) --------------------------------------------------------------

def cell(value) -> str:
    """One line of plain text, never a formula (site_leads._cell)."""
    text = " ".join(str(value or "").split())
    if len(text) > MAX_CELL:
        text = text[:MAX_CELL - 1] + "\u2026"
    return site_leads._cell(text)


def visitor(key: str) -> str:
    """The same short name for the same visitor, and nothing of the key."""
    return "Visitor " + hashlib.sha256(str(key).encode()).hexdigest()[:6].upper()


def when(at=None) -> str:
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            at = None
    at = at or datetime.now(timezone.utc)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def turn_rows(at, who: str, bot_name: str, question: str, reply: str, page_url: str) -> list[list[str]]:
    return [[cell(when(at)), cell(who), "Visitor", cell(question), cell(page_url)],
            [cell(when(at)), cell(who), cell(bot_name), cell(reply), cell(page_url)]]


def lead_row(at, who: str, lead: dict, page_url: str) -> list[str]:
    parts = [f"{label}: {lead.get(k)}" for label, k in
             (("Name", "name"), ("Email", "email"), ("Phone", "phone"), ("Note", "message"))
             if str(lead.get(k) or "").strip()]
    return [cell(when(at)), cell(who), LEAD_FROM, cell(" \u00b7 ".join(parts)), cell(page_url)]


def title(agent_name: str, at=None, continued: bool = False) -> str:
    name = " ".join(str(agent_name or "").split())[:60] or "my website"
    base = f"Chats with {name}"
    return f"{base} from {when(at)[:10]}" if continued else base


def fits(rows: list, new: list) -> bool:
    return (len(rows) + len(new) <= MAX_ROWS
            and len(json.dumps({"rows": rows + new})) <= MAX_CHARS)


def sheet_html(name: str, rows: list) -> str:
    return page._page_of(page.SHEET, name, _json(rows))


def _json(rows: list) -> str:
    return json.dumps({"rows": rows, "rowCount": max(len(rows), 1), "columnCount": len(HEAD)})


# --- reading and writing ------------------------------------------------------------

async def _rows_of(email: str, sid: str | None) -> tuple[dict | None, list]:
    """The sheet as the owner sees it, and its rows; (None, []) when gone."""
    row = await creations.get(email, sid) if sid else None
    if not row or row.get("kind") != page.SHEET:
        return None, []
    n = row["live_version"]
    html = page.with_edits(page.SHEET, await creations.html_of(row["id"], n), n, row.get("data"))
    content = page._content(page.SHEET, html)
    try:
        rows = json.loads(content)["rows"] if content else []
    except (ValueError, KeyError, TypeError):
        rows = []
    return row, rows


async def _agent_name(bot: dict) -> str:
    if bot.get("agent_id"):
        try:
            got = await bots._agent_voice(bot["user_email"], bot["agent_id"])
            if got and got.get("name"):
                return got["name"]
        except Exception:                                   # noqa: BLE001
            logger.warning("site sheet %s: no agent name", bot.get("id"), exc_info=True)
    return bot.get("name") or ""


async def _sheet_id(bid: str) -> str | None:
    got = await bots._run("SELECT sheet_id::text AS s FROM tasks.site_chatbot WHERE id = CAST(:b AS UUID)",
                          {"b": bid})
    return got[0]["s"] if got else None


async def add(bot: dict, new: list[list[str]]) -> None:
    """Put these rows at the end of the chatbot's sheet. Never raises."""
    email, bid = bot.get("user_email"), bot.get("id")
    if not (email and bid and new):
        return
    lock = _locks.setdefault(bid, asyncio.Lock())
    try:
        async with lock:
            sid = await _sheet_id(bid)
            sheet, rows = await _rows_of(email, sid)
            if sheet and fits(rows, new):
                data = dict(sheet.get("data") or {})
                data[page.EDIT_KEY % sheet["live_version"]] = _json(rows + new)
                await creations.save_data(sheet["id"], data)
                return
            name = await _agent_name(bot)
            if sheet:                                       # full: the next one goes on
                rows = [HEAD] + new
                made = title(name, continued=True)
            else:
                # The very first sheet starts from what is already kept, which
                # includes the turn or lead just recorded; after a deleted one
                # it starts afresh.
                body = (await seed(bot)) if not sid else new
                rows = [HEAD] + body[-(MAX_ROWS - 1):]
                while len(rows) > 2 and not fits(rows, []):
                    del rows[1]
                made = title(name)
            cid = await creations.keep(email, page.SHEET, made, sheet_html(made, rows))
            await bots._run("UPDATE tasks.site_chatbot SET sheet_id = CAST(:s AS UUID) "
                            "WHERE id = CAST(:b AS UUID)", {"s": cid, "b": bid})
    except Exception:                                       # noqa: BLE001
        logger.warning("site sheet %s: rows not written", bid, exc_info=True)


async def seed(bot: dict) -> list[list[str]]:
    """The chats and leads already kept, oldest first, for a first sheet."""
    bid, name = bot["id"], bot.get("name") or ""
    chats = await bots._run(
        "SELECT visitor_key, messages, page FROM tasks.site_chatbot_chat "
        "WHERE bot_id = CAST(:b AS UUID) ORDER BY started_at", {"b": bid})
    leads = await bots._run(
        "SELECT l.name, l.email, l.phone, l.message, l.page, l.created_at, c.visitor_key "
        "FROM tasks.site_chatbot_lead l LEFT JOIN tasks.site_chatbot_chat c ON c.id = l.chat_id "
        "WHERE l.bot_id = CAST(:b AS UUID) ORDER BY l.created_at", {"b": bid})
    timed: list[tuple[str, list[str]]] = []
    for c in chats:
        msgs = c.get("messages")
        msgs = json.loads(msgs) if isinstance(msgs, str) else (msgs or [])
        who = visitor(c.get("visitor_key") or "")
        for m in msgs:
            at = when(m.get("at"))
            frm = "Visitor" if m.get("role") == "user" else cell(name)
            timed.append((at, [cell(at), cell(who), frm, cell(m.get("content")), cell(c.get("page"))]))
    for lead in leads:
        who = visitor(lead["visitor_key"]) if lead.get("visitor_key") else "Visitor"
        at = when(lead.get("created_at"))
        timed.append((at, lead_row(lead.get("created_at"), who, lead, lead.get("page") or "")))
    timed.sort(key=lambda t: t[0])
    return [r for _, r in timed]


# --- called from the visitor's side -------------------------------------------------

def later(bot: dict, rows: list[list[str]]) -> None:
    """After the visitor has their answer."""
    task = asyncio.ensure_future(add(bot, rows))
    _background.add(task)
    task.add_done_callback(_background.discard)


def turn(bot: dict, key: str, question: str, reply: str, page_url: str) -> None:
    later(bot, turn_rows(None, visitor(key), bot.get("name") or "", question, reply, page_url))


def lead(bot: dict, key: str | None, lead_: dict, page_url: str) -> None:
    later(bot, [lead_row(None, visitor(key) if key else "Visitor", lead_, page_url)])
