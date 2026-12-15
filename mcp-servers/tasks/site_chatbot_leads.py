"""Website chatbots, phase 2: visitor chats and leads (2026-12-15, design
docs/superpowers/specs/2026-12-15-website-chatbot-design.md, Trello hkEz20AP).

What a visitor leaves behind on the owner's site, and only for the owner:

- **Chats.** Each answered question and its answer, kept against a random
  token the bubble makes for the browser tab. The server appends what it
  answered; it never stores the history the browser sends, so a visitor
  cannot put words in the chatbot's mouth on the owner's page. Deleted 30
  days after the last message (`cleanup_loop`).
- **Leads.** Only what the visitor typed into the bubble's form: a name, an
  email or a phone number, and a message. The model never sees or asks for
  them; they never go into the facts, a prompt or anybody's memory. Kept
  until the owner deletes them.
- **Telling the owner.** A count on the chatbot page, the `sitebot.lead`
  event in Events out, and a post to the owner's Discord schedules thread
  where they have one. Fire and forget: the visitor's form never waits on
  any of it and nothing on the way out can fail the lead.

Every owner query joins the chatbot row on `user_email`, so a chatbot id of
somebody else's reads as nothing. `_run`, `_emit`, `_discord_thread` and
`_post_discord` are seams.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
from datetime import datetime, timezone

from site_chatbot import Refused, _run as _bots_run, is_id

logger = logging.getLogger(__name__)

#: How long a chat is kept after its last message.
CHAT_DAYS = 30
#: How long the per-day answer counts are kept (the page shows 30).
DAY_ROWS_DAYS = 90
#: Questions kept in one chat; later ones are still answered, not kept.
MAX_SAVED_TURNS = 50
#: Leads one chatbot takes in a day. A script can fake a browser's Origin,
#: so this is what bounds a flood of fake leads.
LEADS_PER_DAY = 50
MAX_NAME = 80
MAX_EMAIL = 200
MAX_PHONE = 40
MAX_LEAD_MESSAGE = 1_000
CLEANUP_INTERVAL_S = 3600

TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
EMAIL = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]{2,}$")
PHONE = re.compile(r"^\+?[0-9 ().\-]{6,40}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_run = _bots_run
_TASKS: set = set()


# --- pure ----------------------------------------------------------------------------

def token_ok(token) -> bool:
    return isinstance(token, str) and bool(TOKEN.match(token))


def _line(value, cap: int) -> str:
    """One line of what a visitor typed: no control characters, spaces
    collapsed, cut to `cap`."""
    v = _CONTROL.sub("", str(value or "")).replace("\r", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", v).strip()[:cap]


def clean_lead(fields: dict) -> dict:
    """The form as it may be kept. Raises Refused with a sentence for the
    visitor."""
    name = _line(fields.get("name"), MAX_NAME)
    email = _line(fields.get("email"), MAX_EMAIL + 1)
    phone = _line(fields.get("phone"), MAX_PHONE + 1)
    message = _CONTROL.sub("", str(fields.get("message") or "")).strip()[:MAX_LEAD_MESSAGE]
    if email and (len(email) > MAX_EMAIL or not EMAIL.match(email)):
        raise Refused("That email address does not look right.")
    if phone and (len(phone) > MAX_PHONE or not PHONE.match(phone)
                  or sum(c.isdigit() for c in phone) < 6):
        raise Refused("That phone number does not look right.")
    if not email and not phone:
        raise Refused("Leave an email address or a phone number so they can get back to you.")
    return {"name": name, "email": email, "phone": phone, "message": message}


def turn(question: str, said: str, at: str | None = None) -> list[dict]:
    """The two messages one answered question adds to a kept chat."""
    at = at or datetime.now(timezone.utc).isoformat()
    return [{"role": "user", "content": str(question)[:1_000], "at": at},
            {"role": "assistant", "content": str(said)[:2_000], "at": at}]


def _cell(value) -> str:
    """A CSV cell a spreadsheet will not run: a visitor's "=HYPERLINK(...)"
    is shown as text, not obeyed. A phone number such as "+63 912 345 6789"
    is only digits and punctuation, so it stays as typed."""
    v = "" if value is None else str(value)
    if isinstance(value, datetime):
        v = value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if v[:1] in ("=", "+", "-", "@", "\t", "\r") and not PHONE.match(v):
        v = "'" + v
    return v


def leads_csv(leads: list[dict]) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Date", "Name", "Email", "Phone", "Message"])
    for lead in leads:
        w.writerow([_cell(lead.get("created_at")), _cell(lead.get("name")),
                    _cell(lead.get("email")), _cell(lead.get("phone")),
                    _cell(lead.get("message"))])
    return out.getvalue()


def _quiet(text: str) -> str:
    """A visitor's words made safe to post in Discord: they cannot ping
    @everyone, @here, a person or a role in the owner's server."""
    t = re.sub(r"@(everyone|here)", "@​\\1", str(text or ""), flags=re.I)
    return t.replace("<@", "<​@").replace("<#", "<​#")


def lead_note(bot: dict, lead: dict) -> str:
    """The owner's Discord post about a new lead."""
    lines = [f"New lead from your website chatbot {bot.get('name') or ''}"]
    for label, key in (("Name", "name"), ("Email", "email"), ("Phone", "phone")):
        if lead.get(key):
            lines.append(f"{label}: {_quiet(lead[key])}")
    if lead.get("message"):
        lines.append(f"Message: {_quiet(lead['message'])[:600]}")
    lines.append("It is on the Website chatbots page under Leads.")
    return "\n".join(lines)


def _messages(value) -> list:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


# --- a visitor -----------------------------------------------------------------------

async def save_turn(bot_id: str, token: str, question: str, said: str) -> None:
    """Keep one answered question in the visitor's chat. Never raises: a
    chat that could not be kept must not cost the visitor their answer."""
    if not token_ok(token) or not is_id(bot_id):
        return
    try:
        await _run(
            "INSERT INTO tasks.site_chatbot_chat (bot_id, visitor_token, messages, turns) "
            "VALUES (CAST(:b AS uuid), :t, CAST(:m AS jsonb), 1) "
            "ON CONFLICT (bot_id, visitor_token) DO UPDATE SET messages = CASE "
            "WHEN tasks.site_chatbot_chat.turns < :most "
            "THEN tasks.site_chatbot_chat.messages || EXCLUDED.messages "
            "ELSE tasks.site_chatbot_chat.messages END, "
            "turns = tasks.site_chatbot_chat.turns + 1, updated_at = now()",
            {"b": bot_id, "t": token, "m": json.dumps(turn(question, said)),
             "most": MAX_SAVED_TURNS})
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: could not keep a chat turn", bot_id, exc_info=True)


async def add_lead(bot: dict, fields: dict, token: str = "") -> dict:
    """Keep what the visitor typed into the form and tell the owner.
    Raises Refused with a sentence for the visitor."""
    lead = clean_lead(fields)
    rows = await _run(
        "INSERT INTO tasks.site_chatbot_lead (bot_id, chat_id, name, email, phone, message) "
        "SELECT CAST(:b AS uuid), (SELECT id FROM tasks.site_chatbot_chat "
        "WHERE bot_id = CAST(:b AS uuid) AND visitor_token = :t), :n, :e, :p, :m "
        "WHERE (SELECT count(*) FROM tasks.site_chatbot_lead WHERE bot_id = CAST(:b AS uuid) "
        "AND created_at > now() - interval '1 day') < :cap "
        "RETURNING id::text AS id, chat_id::text AS chat_id, created_at",
        {"b": bot["id"], "t": token if token_ok(token) else "", "n": lead["name"],
         "e": lead["email"], "p": lead["phone"], "m": lead["message"],
         "cap": LEADS_PER_DAY})
    if not rows:
        raise Refused("Sorry, we cannot take more details here today. Please use the "
                      "contact details on this site.")
    lead.update(rows[0])
    _tell_owner(bot, lead)
    return lead


def _tell_owner(bot: dict, lead: dict) -> None:
    """Fire and forget, so the visitor's form never waits on it."""
    try:
        task = asyncio.create_task(notify(bot, lead))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: could not start the lead notice", bot.get("id"),
                       exc_info=True)


def _emit(email: str, event: str, data: dict) -> None:
    import events_out
    events_out.emit(email, event, data)


async def _discord_thread(email: str) -> str | None:
    import automation_runner
    return await automation_runner._discord_thread_for(email)


async def _post_discord(thread: str, text_: str) -> None:
    from scheduler import _deliver_result
    await _deliver_result(thread, "discord", "Website chatbot", "completed", text_)


async def notify(bot: dict, lead: dict) -> None:
    """Events out and the owner's Discord thread. Never raises."""
    owner = bot.get("user_email") or ""
    created = lead.get("created_at")
    try:
        _emit(owner, "sitebot.lead", {
            "chatbot_id": bot.get("id"), "chatbot": bot.get("name"),
            "site": bot.get("site_url"), "lead_id": lead.get("id"),
            "chat_id": lead.get("chat_id"), "name": lead.get("name"),
            "email": lead.get("email"), "phone": lead.get("phone"),
            "message": lead.get("message"),
            "at": created.isoformat() if isinstance(created, datetime) else created})
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: lead event not sent", bot.get("id"), exc_info=True)
    try:
        thread = await _discord_thread(owner)
        if thread:
            await _post_discord(thread, lead_note(bot, lead))
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: lead not posted to Discord", bot.get("id"),
                       exc_info=True)


# --- the owner -----------------------------------------------------------------------

#: Joins every owner read to the chatbot's owner: an id of somebody else's
#: chatbot, chat or lead matches no row.
_MINE = ("JOIN tasks.site_chatbot b ON b.id = {t}.bot_id "
         "WHERE {t}.bot_id = CAST(:b AS uuid) AND b.user_email = :e")


async def chats(email: str, bid: str) -> list[dict]:
    if not is_id(bid):
        return []
    rows = await _run(
        "SELECT c.id::text AS id, c.created_at, c.updated_at, c.turns, "
        "c.messages->0->>'content' AS first, "
        "EXISTS (SELECT 1 FROM tasks.site_chatbot_lead l WHERE l.chat_id = c.id) AS has_lead "
        "FROM tasks.site_chatbot_chat c " + _MINE.format(t="c") +
        " ORDER BY c.updated_at DESC LIMIT 200", {"b": bid, "e": email})
    return rows


async def chat(email: str, bid: str, cid: str) -> dict | None:
    if not (is_id(bid) and is_id(cid)):
        return None
    rows = await _run(
        "SELECT c.id::text AS id, c.created_at, c.updated_at, c.turns, c.messages "
        "FROM tasks.site_chatbot_chat c " + _MINE.format(t="c") +
        " AND c.id = CAST(:c AS uuid)", {"b": bid, "e": email, "c": cid})
    if not rows:
        return None
    row = rows[0]
    row["messages"] = [{"role": m.get("role"), "content": m.get("content"), "at": m.get("at")}
                       for m in _messages(row.get("messages")) if isinstance(m, dict)]
    return row


async def delete_chat(email: str, bid: str, cid: str) -> bool:
    if not (is_id(bid) and is_id(cid)):
        return False
    rows = await _run(
        "DELETE FROM tasks.site_chatbot_chat c USING tasks.site_chatbot b "
        "WHERE b.id = c.bot_id AND c.bot_id = CAST(:b AS uuid) AND b.user_email = :e "
        "AND c.id = CAST(:c AS uuid) RETURNING c.id", {"b": bid, "e": email, "c": cid})
    return bool(rows)


async def leads(email: str, bid: str) -> list[dict]:
    if not is_id(bid):
        return []
    return await _run(
        "SELECT l.id::text AS id, l.chat_id::text AS chat_id, l.name, l.email, l.phone, "
        "l.message, l.created_at, (l.seen_at IS NULL) AS new "
        "FROM tasks.site_chatbot_lead l " + _MINE.format(t="l") +
        " ORDER BY l.created_at DESC LIMIT 1000", {"b": bid, "e": email})


async def mark_seen(email: str, bid: str) -> int:
    if not is_id(bid):
        return 0
    rows = await _run(
        "UPDATE tasks.site_chatbot_lead l SET seen_at = now() FROM tasks.site_chatbot b "
        "WHERE b.id = l.bot_id AND l.bot_id = CAST(:b AS uuid) AND b.user_email = :e "
        "AND l.seen_at IS NULL RETURNING l.id", {"b": bid, "e": email})
    return len(rows)


async def delete_lead(email: str, bid: str, lid: str) -> bool:
    if not (is_id(bid) and is_id(lid)):
        return False
    rows = await _run(
        "DELETE FROM tasks.site_chatbot_lead l USING tasks.site_chatbot b "
        "WHERE b.id = l.bot_id AND l.bot_id = CAST(:b AS uuid) AND b.user_email = :e "
        "AND l.id = CAST(:l AS uuid) RETURNING l.id", {"b": bid, "e": email, "l": lid})
    return bool(rows)


async def days(email: str, bid: str) -> list[dict]:
    """Answers per day for the last 30 days, oldest first, a zero for a day
    with none."""
    if not is_id(bid):
        return []
    return await _run(
        "SELECT d.day::date::text AS day, COALESCE(x.answers, 0) AS answers "
        "FROM generate_series(current_date - 29, current_date, interval '1 day') AS d(day) "
        "LEFT JOIN (SELECT s.day, s.answers FROM tasks.site_chatbot_day s "
        "JOIN tasks.site_chatbot b ON b.id = s.bot_id "
        "WHERE s.bot_id = CAST(:b AS uuid) AND b.user_email = :e) x ON x.day = d.day::date "
        "ORDER BY d.day", {"b": bid, "e": email})


# --- keeping it small ----------------------------------------------------------------

async def cleanup_once() -> int:
    """Delete chats CHAT_DAYS after their last message, and old day counts.
    A lead keeps its own message; its link to the chat goes (SET NULL)."""
    rows = await _run(
        "DELETE FROM tasks.site_chatbot_chat WHERE updated_at < now() - make_interval(days => :d) "
        "RETURNING id", {"d": CHAT_DAYS})
    await _run("DELETE FROM tasks.site_chatbot_day WHERE day < current_date - CAST(:d AS int)",
               {"d": DAY_ROWS_DAYS})
    return len(rows)


async def cleanup_loop() -> None:
    """Once an hour, for the life of the service. Never raises."""
    while True:
        try:
            gone = await cleanup_once()
            if gone:
                logger.info("site chatbots: deleted %d chat(s) older than %d days",
                            gone, CHAT_DAYS)
        except Exception:                                   # noqa: BLE001
            logger.warning("site chatbot clean-up failed", exc_info=True)
        await asyncio.sleep(CLEANUP_INTERVAL_S)
