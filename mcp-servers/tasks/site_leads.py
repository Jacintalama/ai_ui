"""Website chatbot phase 2: visitor chats and leads (2026-12-15, design
docs/superpowers/specs/2026-12-15-website-chatbot-leads-design.md).

What a visitor leaves behind, kept for the chatbot's owner and nobody else:

- **Chats.** Each answered turn, as the server saw and answered it (never the
  visitor's own copy of earlier turns, which a script could fake), kept
  CHAT_DAYS days and then deleted by `sweep_once`. The owner can turn keeping
  off, and delete one chat or all of them.
- **Leads.** Only what the visitor typed into the bubble's form: a name, an
  email or a phone number, a message. The model never sees a lead and cannot
  ask for one. A lead stays until the owner deletes it.
- **The day's numbers** for the owner's chart: answers, chats, leads and
  answers the chatbot was not sure of.

The owner hears of a lead three ways: the count on the chatbot page, the
`sitebot.lead` event on their Events out hooks (their own URL, so it carries
the details), and a line in their Discord thread (which may be seen by
others there, so it carries NO details, only that there is one).

Pure parts (checking a lead, the page address, CSV) do no I/O; the database
goes through `site_chatbot._run` and the owner's notice through `_tell_owner`.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

import site_chatbot as bots

logger = logging.getLogger(__name__)

CHAT_DAYS = int(os.environ.get("SITEBOT_CHAT_DAYS", "30"))
#: The chart's rows are kept a little longer than it shows.
DAY_ROWS_DAYS = 90
#: Messages kept in one chat (visitor and chatbot together). Past this the
#: chat is still answered and counted, only no longer written down.
MAX_KEPT = 60
#: Leads one chatbot takes a day. A visitor over it is told to use the
#: site's contact details; the bound on a script filling the form.
LEADS_PER_DAY = int(os.environ.get("SITEBOT_LEADS_PER_DAY", "50"))
MAX_NAME = 100
MAX_EMAIL = 254
MAX_PHONE = 30
MAX_NOTE = 1_000
MAX_PAGE = 300
SWEEP_INTERVAL_S = 3600
VISITOR_KEY = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
EMAIL = re.compile(r"^[^@\s<>\"'(),;:\\\[\]]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
PHONE = re.compile(r"^\+?[0-9 ()./-]{6,30}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class Invalid(Exception):
    """A sentence for the visitor, about what they typed."""


# --- pure --------------------------------------------------------------------------

def visitor_key(value) -> str | None:
    """The bubble's id for one browser tab, or None. It names nobody."""
    return value if isinstance(value, str) and VISITOR_KEY.match(value) else None


def clean_page(url, domains) -> str:
    """The page the visitor was on, if it is on one of the chatbot's own
    sites, without its query or fragment (which can carry tokens)."""
    if not isinstance(url, str) or len(url) > 2_000:
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or host not in {d.lower() for d in domains or []}:
        return ""
    return f"{parts.scheme}://{host}{parts.path or '/'}"[:MAX_PAGE]


def _line(value, most: int) -> str:
    return " ".join(_CONTROL.sub(" ", str(value or "")).split())[:most]


def clean_lead(body: dict) -> dict:
    """What the form sent, checked, or Invalid with a sentence for the
    visitor. A name and at least one way to reach them."""
    body = body if isinstance(body, dict) else {}
    name = _line(body.get("name"), MAX_NAME + 1)
    email = _line(body.get("email"), MAX_EMAIL + 1).replace(" ", "")
    phone = _line(body.get("phone"), MAX_PHONE + 1)
    note = _CONTROL.sub(" ", str(body.get("message") or "")).strip()
    if not name:
        raise Invalid("Please add your name.")
    if len(name) > MAX_NAME:
        raise Invalid("That name is too long.")
    if not email and not phone:
        raise Invalid("Please add an email or a phone number so they can reach you.")
    if email and (len(email) > MAX_EMAIL or not EMAIL.match(email)):
        raise Invalid("That email address does not look right.")
    if phone and (len(phone) > MAX_PHONE or not PHONE.match(phone)
                  or sum(c.isdigit() for c in phone) < 6):
        raise Invalid("That phone number does not look right.")
    if len(note) > MAX_NOTE:
        raise Invalid(f"Please keep the message under {MAX_NOTE} characters.")
    return {"name": name, "email": email.lower(), "phone": phone, "message": note}


def is_bot(body) -> bool:
    """The form's hidden field, which people never see and form-filling
    scripts fill. Such a post is thanked and kept nowhere."""
    return isinstance(body, dict) and bool(str(body.get("company_site") or "").strip())


def thanks(bot_name: str, name: str) -> str:
    first = (name or "").split(" ")[0][:40]
    who = f", {first}" if first else ""
    return f"Thanks{who}! {bot_name} has your details and will get back to you."


#: A spreadsheet runs a cell that starts with one of these as a formula, so a
#: visitor could type "=HYPERLINK(...)" into the owner's spreadsheet.
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _cell(value) -> str:
    v = "" if value is None else str(value)
    return "'" + v if v.startswith(_FORMULA) else v


def leads_csv(leads: list[dict]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["When", "Status", "Name", "Email", "Phone", "Message", "Page"])
    for lead in leads:
        when = lead.get("created_at")
        when = when.isoformat(timespec="minutes") if isinstance(when, datetime) else (when or "")
        w.writerow([_cell(v) for v in (when, "contacted" if lead.get("status") == "done" else "new",
                                       lead.get("name"), lead.get("email"), lead.get("phone"),
                                       lead.get("message"), lead.get("page"))])
    return out.getvalue()


def thirty_days(rows: list[dict], today: date, days: int = 30) -> list[dict]:
    """The chart's days, oldest first, a zero row for a day with nothing."""
    have = {}
    for r in rows:
        d = r.get("day")
        have[d.isoformat() if isinstance(d, date) else str(d)] = r
    out = []
    for back in range(days - 1, -1, -1):
        d = (today - timedelta(days=back)).isoformat()
        r = have.get(d, {})
        out.append({"day": d, **{k: int(r.get(k) or 0) for k in ("answers", "chats", "leads", "unsure")}})
    return out


def _iso(v):
    return v.isoformat() if isinstance(v, (datetime, date)) else v


def _shown(row: dict) -> dict:
    return {k: _iso(v) for k, v in row.items()}


# --- keeping a chat (the visitor's side) ------------------------------------------

async def record_turn(bid: str, key: str, question: str, reply: str,
                      unsure: bool, page: str) -> None:
    """One answered turn onto the visitor's chat, and the day's counts."""
    if not visitor_key(key):
        return
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    turn = [{"role": "user", "content": question[:bots.MAX_MESSAGE], "at": now},
            {"role": "assistant", "content": reply[:2_000], "at": now, "unsure": bool(unsure)}]
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot_chat AS c (bot_id, visitor_key, messages, turns, unsure, page) "
        "VALUES (CAST(:b AS UUID), :k, CAST(:m AS JSONB), 1, :u, :p) "
        "ON CONFLICT (bot_id, visitor_key) DO UPDATE SET "
        "messages = CASE WHEN jsonb_array_length(c.messages) < :most "
        "THEN c.messages || EXCLUDED.messages ELSE c.messages END, "
        "turns = c.turns + 1, unsure = c.unsure + EXCLUDED.unsure, updated_at = now() "
        "RETURNING (xmax = 0) AS fresh",
        {"b": bid, "k": key, "m": json.dumps(turn), "u": int(bool(unsure)), "p": page or "",
         "most": MAX_KEPT})
    fresh = bool(rows and rows[0].get("fresh"))
    await _tally(bid, chats=int(fresh), unsure=int(bool(unsure)))


async def _tally(bid: str, **counts) -> None:
    cols = [k for k in ("answers", "chats", "leads", "unsure") if counts.get(k)]
    if not cols:
        return
    await bots._run(
        "INSERT INTO tasks.site_chatbot_day AS d (bot_id, day, " + ", ".join(cols) + ") "
        "VALUES (CAST(:b AS UUID), current_date, " + ", ".join(f":{c}" for c in cols) + ") "
        "ON CONFLICT (bot_id, day) DO UPDATE SET " +
        ", ".join(f"{c} = d.{c} + EXCLUDED.{c}" for c in cols),
        {"b": bid, **{c: int(counts[c]) for c in cols}})


# --- taking a lead (the visitor's side) -------------------------------------------

async def _chat_id(bid: str, key: str | None) -> str | None:
    if not key:
        return None
    rows = await bots._run("SELECT id::text AS id FROM tasks.site_chatbot_chat "
                           "WHERE bot_id = CAST(:b AS UUID) AND visitor_key = :k", {"b": bid, "k": key})
    return rows[0]["id"] if rows else None


async def take_lead(bot: dict, body: dict) -> str:
    """Keep a visitor's lead and tell the owner. Returns the thanks; raises
    Invalid with a sentence for the visitor."""
    if not bot.get("collect_leads", True):
        raise Invalid("This chat does not take details. Please use the contact "
                      "details on this site.")
    if is_bot(body):
        return thanks(bot["name"], "")
    lead = clean_lead(body)
    bid = bot["id"]
    today = await bots._run(
        "SELECT count(*)::int AS n, count(*) FILTER (WHERE (email <> '' AND email = :em) "
        "OR (phone <> '' AND phone = :ph))::int AS same FROM tasks.site_chatbot_lead "
        "WHERE bot_id = CAST(:b AS UUID) AND created_at > now() - interval '1 day'",
        {"b": bid, "em": lead["email"], "ph": lead["phone"]})
    n, same = (today[0]["n"], today[0]["same"]) if today else (0, 0)
    if same:
        # The same person pressing Send twice: one lead, and the same thanks.
        return thanks(bot["name"], lead["name"])
    if n >= LEADS_PER_DAY:
        raise Invalid("Sorry, this form is busy today. Please use the contact "
                      "details on this site.")
    key = visitor_key(body.get("chat"))
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot_lead (bot_id, chat_id, name, email, phone, message, page) "
        "VALUES (CAST(:b AS UUID), CAST(:c AS UUID), :n, :e, :p, :m, :pg) RETURNING id::text AS id",
        {"b": bid, "c": await _chat_id(bid, key), "n": lead["name"], "e": lead["email"],
         "p": lead["phone"], "m": lead["message"],
         "pg": clean_page(body.get("page"), bot.get("domains"))})
    try:
        await _tally(bid, leads=1)
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: the lead was not counted on its day", bid, exc_info=True)
    _notify(bot, dict(lead, id=rows[0]["id"] if rows else "",
                      page=clean_page(body.get("page"), bot.get("domains"))))
    import site_sheet
    site_sheet.lead(bot, key, lead, clean_page(body.get("page"), bot.get("domains")))
    return thanks(bot["name"], lead["name"])


def _page_url() -> str:
    base = os.environ.get("PUBLIC_BASE_URL", "https://ai-ui.coolestdomain.win").rstrip("/")
    return f"{base}/tasks/static/site-chatbots.html"


async def _tell_owner(bot: dict, lead: dict) -> None:
    """The owner's Events out hooks get the lead; their Discord thread gets
    only that there is one."""
    import events_out
    events_out.emit(bot["user_email"], "sitebot.lead", {
        "chatbot_id": bot["id"], "chatbot": bot["name"], "site": bot.get("site_url", ""),
        "lead_id": lead.get("id", ""), "name": lead["name"], "email": lead["email"],
        "phone": lead["phone"], "message": lead["message"], "page": lead.get("page", "")})
    try:
        import automation_runner
        from scheduler import _deliver_result
        thread = await automation_runner._discord_thread_seam(bot["user_email"])
        if thread:
            await _deliver_result(thread, "discord", bot["name"], "completed",
                                  f"New lead from your website chatbot {bot['name']}. "
                                  f"See who it is and how to reach them: {_page_url()}")
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: Discord was not told of a lead", bot["id"], exc_info=True)


_TASKS: set = set()
#: Seam: tests replace it rather than posting anywhere.
_tell = _tell_owner


def _notify(bot: dict, lead: dict) -> None:
    """In the background: the visitor's thanks never waits on the owner's
    hooks, and nothing on the way out can lose the lead, which is kept."""
    try:
        task = asyncio.get_running_loop().create_task(_tell(bot, lead))
        _TASKS.add(task)
        task.add_done_callback(_TASKS.discard)
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: the owner was not told of a lead", bot.get("id"), exc_info=True)


# --- the owner's side --------------------------------------------------------------

_MINE = "JOIN tasks.site_chatbot b ON b.id = x.bot_id AND b.user_email = :e"


async def chats(email: str, bid: str, limit: int = 100) -> list[dict]:
    if not bots.is_id(bid):
        return []
    rows = await bots._run(
        "SELECT x.id::text AS id, x.turns, x.unsure, x.page, x.started_at, x.updated_at, "
        "COALESCE((SELECT m->>'content' FROM jsonb_array_elements(x.messages) m "
        "WHERE m->>'role' = 'user' LIMIT 1), '') AS first, "
        "EXISTS (SELECT 1 FROM tasks.site_chatbot_lead l WHERE l.chat_id = x.id) AS has_lead "
        f"FROM tasks.site_chatbot_chat x {_MINE} WHERE x.bot_id = CAST(:i AS UUID) "
        "ORDER BY x.updated_at DESC LIMIT :n",
        {"e": email, "i": bid, "n": max(1, min(int(limit), 200))})
    for r in rows:
        r["first"] = (r.get("first") or "")[:160]
    return [_shown(r) for r in rows]


async def chat(email: str, bid: str, cid: str) -> dict | None:
    if not (bots.is_id(bid) and bots.is_id(cid)):
        return None
    rows = await bots._run(
        "SELECT x.id::text AS id, x.messages, x.turns, x.unsure, x.page, x.started_at, x.updated_at "
        f"FROM tasks.site_chatbot_chat x {_MINE} "
        "WHERE x.bot_id = CAST(:i AS UUID) AND x.id = CAST(:c AS UUID)",
        {"e": email, "i": bid, "c": cid})
    if not rows:
        return None
    row = rows[0]
    msgs = row.get("messages")
    row["messages"] = json.loads(msgs) if isinstance(msgs, str) else (msgs or [])
    return _shown(row)


async def delete_chats(email: str, bid: str, cid: str | None = None) -> int:
    """One chat, or with no cid every chat of this chatbot. How many went."""
    if not bots.is_id(bid) or (cid is not None and not bots.is_id(cid)):
        return 0
    where, params = "", {"e": email, "i": bid}
    if cid:
        where, params["c"] = " AND x.id = CAST(:c AS UUID)", cid
    rows = await bots._run(
        "DELETE FROM tasks.site_chatbot_chat x USING tasks.site_chatbot b "
        "WHERE b.id = x.bot_id AND b.user_email = :e AND x.bot_id = CAST(:i AS UUID)" + where +
        " RETURNING x.id", params)
    return len(rows)


async def leads(email: str, bid: str, only_new: bool = False) -> list[dict]:
    if not bots.is_id(bid):
        return []
    rows = await bots._run(
        "SELECT x.id::text AS id, x.chat_id::text AS chat_id, x.name, x.email, x.phone, "
        f"x.message, x.page, x.status, x.created_at FROM tasks.site_chatbot_lead x {_MINE} "
        "WHERE x.bot_id = CAST(:i AS UUID)" + (" AND x.status = 'new'" if only_new else "") +
        " ORDER BY x.created_at DESC LIMIT 1000", {"e": email, "i": bid})
    return rows


async def mark_lead(email: str, bid: str, lid: str, status: str) -> bool:
    if status not in ("new", "done") or not (bots.is_id(bid) and bots.is_id(lid)):
        return False
    rows = await bots._run(
        "UPDATE tasks.site_chatbot_lead x SET status = :s FROM tasks.site_chatbot b "
        "WHERE b.id = x.bot_id AND b.user_email = :e AND x.bot_id = CAST(:i AS UUID) "
        "AND x.id = CAST(:l AS UUID) RETURNING x.id", {"s": status, "e": email, "i": bid, "l": lid})
    return bool(rows)


async def delete_lead(email: str, bid: str, lid: str) -> bool:
    if not (bots.is_id(bid) and bots.is_id(lid)):
        return False
    rows = await bots._run(
        "DELETE FROM tasks.site_chatbot_lead x USING tasks.site_chatbot b "
        "WHERE b.id = x.bot_id AND b.user_email = :e AND x.bot_id = CAST(:i AS UUID) "
        "AND x.id = CAST(:l AS UUID) RETURNING x.id", {"e": email, "i": bid, "l": lid})
    return bool(rows)


async def activity(email: str, bid: str) -> dict:
    """The last 30 days in numbers, and the latest questions it was not
    sure of: what the facts are missing."""
    if not bots.is_id(bid):
        return {"days": [], "unsure": []}
    rows = await bots._run(
        f"SELECT x.day, x.answers, x.chats, x.leads, x.unsure FROM tasks.site_chatbot_day x {_MINE} "
        "WHERE x.bot_id = CAST(:i AS UUID) AND x.day > current_date - 30", {"e": email, "i": bid})
    asked = await bots._run(
        "SELECT q.question, q.at FROM tasks.site_chatbot_chat x "
        f"{_MINE}, LATERAL (SELECT (x.messages -> (n.i - 1)) ->> 'content' AS question, "
        "(x.messages -> n.i) ->> 'at' AS at "
        "FROM generate_series(1, jsonb_array_length(x.messages) - 1) AS n(i) "
        "WHERE (x.messages -> n.i) ->> 'unsure' = 'true' "
        "AND (x.messages -> (n.i - 1)) ->> 'role' = 'user') q "
        "WHERE x.bot_id = CAST(:i AS UUID) AND x.unsure > 0 "
        "ORDER BY q.at DESC NULLS LAST LIMIT 12", {"e": email, "i": bid})
    seen, unsure = set(), []
    for r in asked:
        q = " ".join(str(r.get("question") or "").split())[:200]
        if q and q.lower() not in seen:
            seen.add(q.lower())
            unsure.append({"question": q, "at": r.get("at")})
    return {"days": thirty_days(rows, datetime.now(timezone.utc).date()), "unsure": unsure[:8]}


# --- retention ---------------------------------------------------------------------

async def sweep_once() -> int:
    """Delete chats past CHAT_DAYS and chart rows past DAY_ROWS_DAYS. Leads
    stay (their chat link goes empty). How many chats went."""
    gone = await bots._run(
        "DELETE FROM tasks.site_chatbot_chat WHERE updated_at < now() - make_interval(days => CAST(:d AS INT)) "
        "RETURNING id", {"d": CHAT_DAYS})
    await bots._run("DELETE FROM tasks.site_chatbot_day WHERE day < current_date - CAST(:d AS INT)",
                    {"d": DAY_ROWS_DAYS})
    return len(gone)


async def sweep_loop() -> None:
    """Once an hour, for the life of the process. A failed sweep is logged
    and the next one tries again."""
    while True:
        try:
            n = await sweep_once()
            if n:
                logger.info("site chatbot sweep: %d chats past %d days deleted", n, CHAT_DAYS)
        except Exception:                                   # noqa: BLE001
            logger.warning("site chatbot sweep failed", exc_info=True)
        await asyncio.sleep(SWEEP_INTERVAL_S)
