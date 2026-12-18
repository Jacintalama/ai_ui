"""What an agent on a website can DO for a visitor (2026-12-16, design
docs/superpowers/specs/2026-12-16-agent-on-website-design.md).

The owner sets up actions on the agent's website chatbot. The model never
runs anything itself: it ends a reply with [action:N] when the visitor's
question matches the owner's "use this when" line, and this module does the
rest. So a visitor can only ever trigger what the owner set up, and never
reaches the agent's other tools.

- **list**: the owner's own rows (services and prices, opening hours) are
  shown under the reply as typed. The model is told the list's name only,
  never its rows, so it cannot get an item wrong.
- **lead**: the chat's "Leave your details" form, as site_leads takes it.
- **webhook**: the same form, and what the visitor sends is POSTed, signed,
  to the owner's https address. A `message` in the answer is shown to the
  visitor. The lead is kept too when the chatbot keeps leads.

Pure parts do no I/O; the database goes through `site_chatbot._run`, the
address check through `_problem` and the POST through `_post`.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import datetime, timezone

import httpx

import site_chatbot as bots

logger = logging.getLogger(__name__)

KINDS = ("list", "lead", "webhook", "tool")
MAX_ACTIONS = 12
MAX_NAME = 60
MAX_WHEN = 300
MAX_ROWS = 100
MAX_ROW = 300
#: Rows shown under one reply; the rest are counted, not dropped silently.
SHOWN_ROWS = 40
MAX_URL = 500
MAX_INSTRUCTION = 500
#: Sends of one webhook action a day: the bound on a script filling the form.
SENDS_PER_DAY = 50
#: Runs of one tool action a day (site_action_tool).
TOOL_RUNS_PER_DAY = 20
POST_TIMEOUT_S = 10.0
MAX_REPLY_MESSAGE = 500
MARK = re.compile(r"\s*\[action:(\d{1,2})\]\s*", re.I)
#: A model sometimes drops the word and ends with "[1]" (seen live
#: 2026-12-18). Read only at the very end, and only for an action that exists.
BARE_MARK = re.compile(r"\s*\[(\d{1,2})\]\s*$")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


PICK_WEBHOOK = "Pick one of this chatbot's webhooks."


class Invalid(ValueError):
    """A sentence for whoever sent it: the owner setting an action up, or the
    visitor sending a form."""


# --- pure --------------------------------------------------------------------------

def _line(value, most: int) -> str:
    return " ".join(_CONTROL.sub(" ", str(value or "")).split())[:most]


def clean_rows(text: str) -> str:
    """One row per line, blank lines dropped, each line capped."""
    rows = [_line(r, MAX_ROW) for r in str(text or "").splitlines()]
    rows = [r for r in rows if r]
    if len(rows) > MAX_ROWS:
        raise Invalid(f"A list can have at most {MAX_ROWS} rows.")
    return "\n".join(rows)


def clean(body: dict, *, partial: bool = False) -> dict:
    """An action as the owner set it up, checked. Raises Invalid. The webhook
    address is checked for reachability separately (`check_url`)."""
    body = body if isinstance(body, dict) else {}
    out: dict = {}
    if not partial or "kind" in body:
        kind = str(body.get("kind") or "")
        if kind not in KINDS:
            raise Invalid("Pick what the action does: show a list, take their details, "
                          "send to a webhook, or use one of my apps.")
        out["kind"] = kind
    if not partial or "name" in body:
        name = _line(body.get("name"), MAX_NAME + 1)
        if not name:
            raise Invalid("Give the action a name, like \"Our services\".")
        if len(name) > MAX_NAME:
            raise Invalid(f"Keep the name under {MAX_NAME} characters.")
        out["name"] = name
    if not partial or "use_when" in body:
        when = _line(body.get("use_when"), MAX_WHEN + 1)
        if len(when) > MAX_WHEN:
            raise Invalid(f"Keep \"use this when\" under {MAX_WHEN} characters.")
        out["use_when"] = when
    if "rows" in body:
        out["rows"] = clean_rows(body.get("rows"))
    if "url" in body:
        url = str(body.get("url") or "").strip()
        if url and (len(url) > MAX_URL or not url.lower().startswith("https://")):
            raise Invalid("The webhook address must start with https://.")
        out["url"] = url
    if "enabled" in body:
        out["enabled"] = bool(body.get("enabled"))
    if "webhook_id" in body:
        wid = str(body.get("webhook_id") or "").strip()
        if wid and not bots.is_id(wid):
            raise Invalid(PICK_WEBHOOK)
        out["webhook_id"] = wid or None
    if "instruction" in body:
        said = _line(body.get("instruction"), MAX_INSTRUCTION + 1)
        if len(said) > MAX_INSTRUCTION:
            raise Invalid(f"Keep the instruction under {MAX_INSTRUCTION} characters.")
        out["instruction"] = said
    if "tool_app" in body or "tool_name" in body or "tool_fixed" in body:
        out["tool_app"] = str(body.get("tool_app") or "").strip()[:40]
        out["tool_name"] = str(body.get("tool_name") or "").strip()[:80]
        out["tool_fixed"] = body.get("tool_fixed") if isinstance(body.get("tool_fixed"), dict) else {}
    kind = out.get("kind")
    if kind == "tool" and not partial:
        import site_action_tool
        out["tool_fixed"] = site_action_tool.check(out.get("tool_app"), out.get("tool_name"),
                                                   out.get("tool_fixed"))
    if kind == "list" and not partial and not out.get("rows"):
        raise Invalid("Add the list's rows, one per line.")
    if kind == "webhook" and not partial and not (out.get("url") or out.get("webhook_id")):
        raise Invalid("Pick the webhook the details are sent to (an https address).")
    return out


def prompt_lines(actions: list[dict]) -> str:
    """The actions as the model sees them: number, name, when. Never a list's
    rows and never a webhook's address."""
    lines = []
    for i, a in enumerate(actions, 1):
        when = a.get("use_when") or f"the visitor asks about {a['name']}"
        if a["kind"] == "list":
            what = f"shows the visitor the list \"{a['name']}\" under your reply"
        else:
            what = f"opens a short form, \"{a['name']}\", for the visitor's details"
        line = f"[action:{i}] {what}. Use it when: {when}"
        if a.get("instruction"):
            # The owner's own line for this action (2026-12-17), trusted
            # like their facts; the visitor never writes it.
            line += f". When you use it: {a['instruction']}"
        lines.append(line)
    return "\n".join(lines)


def read_mark(reply: str, actions: list[dict]) -> tuple[str, dict | None]:
    """(the reply without marks, the action it named or None). Only the first
    mark counts, and a number past the list names nothing."""
    found = MARK.findall(reply or "")
    if not found:
        bare = BARE_MARK.search(reply or "")
        if bare and 1 <= int(bare.group(1)) <= len(actions):
            return (reply or "")[:bare.start()].strip(), actions[int(bare.group(1)) - 1]
    text = re.sub(r"[ \t]{2,}", " ", MARK.sub(" ", reply or "")).strip()
    for n in found:
        i = int(n)
        if 1 <= i <= len(actions):
            return text, actions[i - 1]
    return text, None


def asks_form(action: dict) -> bool:
    """Whether naming this action opens its own form in the bubble: a send to a
    webhook, and a lead that also triggers one (the form says which action,
    so the lead can be sent on)."""
    return action["kind"] in ("webhook", "tool") or (
        action["kind"] == "lead" and bool(action.get("webhook_id")))


def list_block(action: dict) -> str:
    """The owner's rows under the reply, as bullets the bubble shows."""
    rows = [r for r in (action.get("rows") or "").splitlines() if r.strip()]
    shown = rows[:SHOWN_ROWS]
    out = [f"**{action['name']}**"] + [f"- {r}" for r in shown]
    if len(rows) > len(shown):
        out.append(f"(and {len(rows) - len(shown)} more)")
    return "\n".join(out)


def for_visitor(action: dict) -> dict:
    """What the bubble is told about a form action: never the address."""
    return {"id": action["id"], "kind": action["kind"], "name": action["name"]}


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def reply_message(data) -> str:
    """The owner's server may answer {"message": "..."}: shown as plain text."""
    if isinstance(data, dict) and isinstance(data.get("message"), str):
        return _line(data["message"], MAX_REPLY_MESSAGE)
    return ""


def shown(row: dict) -> dict:
    """An action as the owner's page sees it."""
    out = {k: row.get(k) for k in ("id", "kind", "name", "use_when", "rows", "url",
                                   "secret", "enabled", "position", "webhook_id",
                                   "webhook_name", "tool_app", "tool_name")}
    fixed = row.get("tool_fixed") or {}
    if isinstance(fixed, str):
        try:
            fixed = json.loads(fixed)
        except ValueError:
            fixed = {}
    out["tool_fixed"] = fixed if isinstance(fixed, dict) else {}
    out["instruction"] = row.get("instruction") or ""
    out["sent_today"] = row.get("sent_today") or 0
    return out


# --- seams -------------------------------------------------------------------------

async def _problem(url: str) -> str:
    from routes_automation import callback_problem
    return await callback_problem(url)


async def _post_once(url: str, body: bytes, signature: str) -> tuple[int, object]:
    async with httpx.AsyncClient(timeout=POST_TIMEOUT_S, follow_redirects=False) as client:
        r = await client.post(url, content=body, headers={
            "Content-Type": "application/json", "X-IO-Signature": signature,
            "X-IO-Event": "sitebot.action", "User-Agent": "io-platform-sitebot/1"})
    try:
        data = r.json()
    except ValueError:
        data = None
    return r.status_code, data


_post = _post_once


# --- the owner's side --------------------------------------------------------------

#: A send goes to the action's saved webhook when it has one (2026-12-17),
#: else to the address typed into the action before saved webhooks existed.
_COLS = ("a.id::text AS id, a.kind, a.name, a.use_when, a.rows, "
         "COALESCE(w.url, a.url) AS url, COALESCE(w.secret, a.secret) AS secret, a.enabled, "
         "a.position, CASE WHEN a.sent_day = current_date THEN a.sent ELSE 0 END AS sent_today, "
         "a.webhook_id::text AS webhook_id, w.name AS webhook_name, a.instruction, "
         "a.tool_app, a.tool_name, a.tool_fixed")
_FROM = ("tasks.site_chatbot_action a LEFT JOIN tasks.site_chatbot_webhook w "
         "ON w.id = a.webhook_id AND w.bot_id = a.bot_id")
_MINE = "JOIN tasks.site_chatbot b ON b.id = a.bot_id AND b.user_email = :e"


async def check_url(url: str) -> None:
    if url:
        problem = await _problem(url)
        if problem:
            raise Invalid(problem.replace("callback URL", "webhook address")
                          .replace("callback host", "webhook address"))


async def list_for(email: str, bid: str) -> list[dict]:
    rows = await bots._run(
        f"SELECT {_COLS} FROM {_FROM} {_MINE} "
        "WHERE a.bot_id = CAST(:b AS UUID) ORDER BY a.position, a.created_at",
        {"e": email, "b": bid})
    return [shown(r) for r in rows]


async def _check_webhook(email: str, bid: str, a: dict) -> None:
    import site_webhooks
    if a.get("webhook_id") and not await site_webhooks.owned(email, bid, a["webhook_id"]):
        raise Invalid(PICK_WEBHOOK)


async def add(email: str, bid: str, body: dict) -> dict:
    a = clean(body)
    await _check_webhook(email, bid, a)
    await check_url(a.get("url", ""))
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot_action AS a (bot_id, kind, name, use_when, rows, url, "
        "secret, webhook_id, instruction, tool_app, tool_name, tool_fixed, position) "
        "SELECT b.id, :k, :n, :w, :r, :u, :s, CAST(:wid AS UUID), :ins, :ta, :tn, CAST(:tf AS JSONB), "
        "(SELECT count(*) FROM tasks.site_chatbot_action x WHERE x.bot_id = b.id) "
        "FROM tasks.site_chatbot b WHERE b.id = CAST(:b AS UUID) AND b.user_email = :e "
        "AND (SELECT count(*) FROM tasks.site_chatbot_action x WHERE x.bot_id = b.id) < :most "
        "RETURNING a.id::text AS id",
        {"e": email, "b": bid, "k": a["kind"], "n": a["name"], "w": a["use_when"],
         "r": a.get("rows", ""), "u": a.get("url", ""), "wid": a.get("webhook_id"),
         "ins": a.get("instruction", ""), "ta": a.get("tool_app", ""), "tn": a.get("tool_name", ""),
         "tf": json.dumps(a.get("tool_fixed") or {}),
         "s": "sbw_" + secrets.token_urlsafe(24) if a["kind"] == "webhook" else "",
         "most": MAX_ACTIONS})
    if not rows:
        if not await bots.get(email, bid):
            raise LookupError("That chatbot was not found.")
        raise Invalid(f"A chatbot can have at most {MAX_ACTIONS} actions.")
    return [x for x in await list_for(email, bid) if x["id"] == rows[0]["id"]][0]


async def update(email: str, bid: str, aid: str, body: dict) -> dict:
    a = clean(body, partial=True)
    a.pop("kind", None)                     # an action keeps what it does
    await _check_webhook(email, bid, a)
    if "url" in a:
        await check_url(a["url"])
    current = [x for x in await list_for(email, bid) if x["id"] == aid]
    if not current:
        raise LookupError("That action was not found.")
    kind = current[0]["kind"]
    if kind == "list" and "rows" in a and not a["rows"]:
        raise Invalid("Add the list's rows, one per line.")
    if kind == "webhook" and "url" in a and not a["url"]:
        raise Invalid("Add the https address the details are sent to.")
    if kind == "webhook" and "webhook_id" in a and not a["webhook_id"]:
        raise Invalid("Pick the webhook the details are sent to.")
    if "tool_fixed" in a:
        import site_action_tool
        if kind != "tool":
            raise Invalid("Only an action that uses one of your apps has a place it goes.")
        a["tool_fixed"] = json.dumps(site_action_tool.check(
            current[0]["tool_app"], current[0]["tool_name"], a["tool_fixed"]))
    a.pop("tool_app", None)                 # a tool action keeps its tool
    a.pop("tool_name", None)
    sets = [f"{k} = CAST(:{k} AS UUID)" if k == "webhook_id"
            else f"{k} = CAST(:{k} AS JSONB)" if k == "tool_fixed" else f"{k} = :{k}" for k in a]
    if sets:
        await bots._run(
            f"UPDATE tasks.site_chatbot_action a SET {', '.join(sets)}, updated_at = now() "
            "FROM tasks.site_chatbot b WHERE a.id = CAST(:a AS UUID) AND a.bot_id = b.id "
            "AND b.id = CAST(:b AS UUID) AND b.user_email = :e",
            {"e": email, "b": bid, "a": aid, **a})
    return [x for x in await list_for(email, bid) if x["id"] == aid][0]


async def delete(email: str, bid: str, aid: str) -> bool:
    rows = await bots._run(
        "DELETE FROM tasks.site_chatbot_action a USING tasks.site_chatbot b "
        "WHERE a.id = CAST(:a AS UUID) AND a.bot_id = b.id AND b.id = CAST(:b AS UUID) "
        "AND b.user_email = :e RETURNING a.id",
        {"e": email, "b": bid, "a": aid})
    return bool(rows)


# --- the visitor's side ------------------------------------------------------------

async def live_for(bid: str) -> list[dict]:
    """The chatbot's switched-on actions, in the owner's order."""
    rows = await bots._run(
        f"SELECT {_COLS} FROM {_FROM} "
        "WHERE a.bot_id = CAST(:b AS UUID) AND a.enabled ORDER BY a.position, a.created_at",
        {"b": bid})
    return rows


async def _spend_send(aid: str) -> bool:
    rows = await bots._run(
        "UPDATE tasks.site_chatbot_action SET sent = CASE WHEN sent_day = current_date "
        "THEN sent + 1 ELSE 1 END, sent_day = current_date WHERE id = CAST(:a AS UUID) "
        "AND (sent_day IS NULL OR sent_day <> current_date OR sent < :cap) RETURNING sent",
        {"a": aid, "cap": SENDS_PER_DAY})
    return bool(rows)


async def _spend_run(aid: str) -> bool:
    rows = await bots._run(
        "UPDATE tasks.site_chatbot_action SET ran = CASE WHEN ran_day = current_date "
        "THEN ran + 1 ELSE 1 END, ran_day = current_date WHERE id = CAST(:a AS UUID) "
        "AND (ran_day IS NULL OR ran_day <> current_date OR ran < :cap) RETURNING ran",
        {"a": aid, "cap": TOOL_RUNS_PER_DAY})
    return bool(rows)


async def send(bot: dict, aid: str, body: dict, *, preview: bool = False) -> str:
    """A visitor's form for a webhook action. Returns what the visitor is
    told; raises Invalid with a sentence for them."""
    import site_leads
    actions = [a for a in await live_for(bot["id"]) if a["id"] == aid]
    if not actions or not asks_form(actions[0]):
        raise Invalid("Sorry, that is not available any more.")
    action = actions[0]
    if action["kind"] == "tool":
        import site_action_tool
        if preview:
            return "Preview: this would use your app. Nothing was sent."
        return await site_action_tool.run(bot, action, body)
    if site_leads.is_bot(body):
        return site_leads.thanks(bot["name"], "")
    try:
        lead = site_leads.clean_lead(body)
    except site_leads.Invalid as exc:
        raise Invalid(str(exc)) from None
    if preview:
        return f"Preview: this would be sent to {action['url']}. Nothing was sent."
    if not await _spend_send(aid):
        raise Invalid("Sorry, this form is busy today. Please use the contact details on this site.")
    page = site_leads.clean_page(body.get("page"), bot.get("domains"))
    kept = False
    # A lead action keeps the lead whatever the chatbot's leads setting: that
    # is what the owner made it for.
    if bot.get("collect_leads", True) or action["kind"] == "lead":
        try:
            await site_leads.take_lead(bot, dict(body, message=(
                f"[{action['name']}] " + lead["message"]).strip()))
            kept = True
        except Exception:                                   # noqa: BLE001
            logger.warning("site chatbot %s: the action's lead was not kept", bot["id"], exc_info=True)
    payload = json.dumps({
        "event": "sitebot.action", "sent_at": datetime.now(timezone.utc).isoformat(),
        "chatbot": bot["name"], "site": bot.get("site_url", ""), "action": action["name"],
        "name": lead["name"], "email": lead["email"], "phone": lead["phone"],
        "message": lead["message"], "page": page}, ensure_ascii=False).encode("utf-8")
    thanks = site_leads.thanks(bot["name"], lead["name"])
    # When the details were kept as a lead the owner has them either way, so
    # a failed send still thanks the visitor. When they were not, a failed
    # send must say so: thanking them would lose their details in silence.
    lost = ("Sorry, that did not go through. Please try again later, or use "
            "the contact details on this site.")
    if await _problem(action["url"]):
        logger.warning("site chatbot %s: action %s address refused", bot["id"], aid)
        return thanks if kept else _raise(lost)
    try:
        status, data = await _post(action["url"], payload, sign(action["secret"], payload))
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: action %s could not be sent", bot["id"], aid, exc_info=True)
        return thanks if kept else _raise(lost)
    if status >= 300:
        logger.warning("site chatbot %s: action %s answered %s", bot["id"], aid, status)
        return thanks if kept else _raise(lost)
    return reply_message(data) or thanks


async def also_trigger(bot: dict, action: dict, data: dict) -> None:
    """POST a signed sitebot.action event to the action's saved webhook, after
    a list was shown (2026-12-17). Never raises: the visitor already has their
    answer, and a webhook that is down must not take it away."""
    if not action.get("webhook_id") or not action.get("url"):
        return
    try:
        if not await _spend_send(action["id"]):
            return
        if await _problem(action["url"]):
            logger.warning("site chatbot %s: action %s address refused", bot["id"], action["id"])
            return
        payload = json.dumps({
            "event": "sitebot.action", "sent_at": datetime.now(timezone.utc).isoformat(),
            "chatbot": bot["name"], "site": bot.get("site_url", ""), "action": action["name"],
            "question": _line(data.get("question"), 2_000), "page": data.get("page") or ""},
            ensure_ascii=False).encode("utf-8")
        status, _ = await _post(action["url"], payload, sign(action["secret"], payload))
        if status >= 300:
            logger.warning("site chatbot %s: action %s webhook answered %s", bot["id"], action["id"], status)
    except Exception:                                       # noqa: BLE001
        logger.warning("site chatbot %s: action %s webhook not sent", bot["id"], action["id"], exc_info=True)


def _raise(sentence: str) -> str:
    raise Invalid(sentence)
