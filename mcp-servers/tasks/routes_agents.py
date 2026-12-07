"""Give a new user their own copies of the starter agents, once.

Scout and Triage used to be two rows in one account, shared out with a
wildcard read grant: everybody saw the same two agents and only their owner
could change or delete them. agent_templates.TEMPLATES now holds the recipe
instead of a live row, and this module is what turns that recipe into a
private copy the first time each person is seen.

Idempotence lives in tasks.agent_seed (migration 043), one row per email,
written after the attempt. Without it, a user who deletes both agents would
get them back on the next page load and could never be rid of them. Reading
that row is the whole feature; the rest of this file is plumbing to create
the models themselves.

Nothing here may raise past seed_for_email: a broken seeding path must never
stop the Agents page from listing whatever the person already has.
"""
import json
import logging
import os
import hashlib
import time
import re
import uuid

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, field_validator

from sqlalchemy import text as sql_text
from sse_starlette.sse import EventSourceResponse

import agent_activity
import agent_avatar
import agent_llm
import agent_todo
import agent_events
import agent_memory
import agent_skills
import skill_fit
import skill_writer
import user_skills
import free_pool
from agent_runner import _owui_user_id_for
from agent_templates import TEMPLATES
from auth import AdminUser, CurrentUser, current_admin, current_user
from db import session
from owui_token import mint_owui_token, session_stamp_for
from routes_agent_turn import _agents_for, _pin_key, _turn_for, _write_pin

logger = logging.getLogger(__name__)

# Mounted twice by main.py: at /api/tasks/agents for the web, where
# api-gateway strips any client-supplied identity header before
# forwarding, and bare at /agents for operators on the backend network.
# current_user trusts X-User-Email as given, so the bare mount is safe
# only while Caddy and api-gateway keep routing /agents/* AWAY from this
# service. Neither has a rule for it today. Anyone adding one must add a
# signed-identity check here first.
router = APIRouter(prefix="/agents")

#: A chat can be long, but a turn re-posts the whole conversation on
#: every tool iteration, so a bound here is a bound on that too. Both
#: are far above any real chat and far below anything that would hurt.
SPEAK_MAX_MESSAGES = 200
SPEAK_MAX_CONTENT_CHARS = 32000
#: A pending turn's tool calls, on their way to the page to be rendered
#: as the approval question. Bounded because they are model output and
#: land in somebody's browser.
#: Ids are uuids and model ids; this is generous and still bounded, since
#: all three become part of a primary key.
SPEAK_MAX_ID_CHARS = 200
SPEAK_MAX_PENDING_CALLS = 10
SPEAK_MAX_PENDING_ARG_CHARS = 2000

#: Long enough to create two models well within one request, short enough
#: that a leaked value would not matter for long. Never logged or stored.
SEED_TOKEN_TTL_SECONDS = 60


def _base_url() -> str:
    return os.environ.get("OPENWEBUI_URL", "http://open-webui:8080").rstrip("/")


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "")


def _default_model() -> str:
    """The platform default, read at call time so tests can monkeypatch it.

    Falls back to the first model in the pool (see
    agent_runner.FREE_MODELS). It was gpt-4o-mini until 2026-09-15, when
    every agent moved to free models. 2026-10-19: the owner asked for the
    cheapest GLM; nemotron free ids replaced.
    """
    return os.environ.get("AGENT_DEFAULT_MODEL", "z-ai/glm-5.3-flash")


async def _already_seeded(email: str) -> bool:
    """Whether tasks.agent_seed already has this email.

    Raw asyncpg because this table has no ORM model in this service, the same
    approach routes_gateway._owui_user_id_for takes for public."user".
    """
    import asyncpg

    conn = await asyncpg.connect(_database_url())
    try:
        row = await conn.fetchrow(
            "SELECT 1 FROM tasks.agent_seed WHERE user_email = $1", email)
    finally:
        await conn.close()
    return row is not None


async def _mark_seeded(email: str) -> None:
    """Record the attempt. Called once per email, ever.

    ON CONFLICT DO NOTHING rather than assuming this is the only writer: two
    concurrent first requests for the same brand new user are possible, and
    the second one racing here must not raise.
    """
    import asyncpg

    conn = await asyncpg.connect(_database_url())
    try:
        await conn.execute(
            "INSERT INTO tasks.agent_seed (user_email) VALUES ($1) "
            "ON CONFLICT (user_email) DO NOTHING", email)
    finally:
        await conn.close()


async def _create_model(token: str, body: dict) -> tuple[int, object]:
    """One call to Open WebUI's /api/v1/models/create, as the given user.

    Returns (status_code, parsed_body_or_text). Split out so tests can stand
    in for it without an HTTP server.
    """
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(
            f"{_base_url()}/api/v1/models/create",
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
            json=body)
    try:
        parsed = r.json()
    except ValueError:
        parsed = r.text
    return r.status_code, parsed


async def _update_model(token: str, model_id: str, body: dict) -> tuple[int, object]:
    """One call to Open WebUI's /api/v1/models/model/update, as the given
    user. The body is the whole ModelForm: the endpoint revalidates it all."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.post(
            f"{_base_url()}/api/v1/models/model/update",
            params={"id": model_id},
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
            json=body)
    try:
        parsed = r.json()
    except ValueError:
        parsed = r.text
    return r.status_code, parsed


def _new_agent_id(slug: str) -> str:
    return f"agent-{slug}-{uuid.uuid4().hex[:4]}"


def _body_for(template: dict, agent_id: str) -> dict:
    """The create payload for one template, scoped to nobody but its owner.

    access_grants is always empty: a copy belongs to one person, and ending
    the old wildcard-share is the reason this feature exists.
    """
    return {
        "id": agent_id,
        "name": template["name"],
        # The IO pipe, so that @mentioning the agent in the main chat runs
        # our loop; the language model is meta.llm (agent_llm, 2026-10-27).
        "base_model_id": agent_llm.base_model(),
        # role rides beside toolIds because that is where the page reads
        # it from. A template with no role writes no key rather than an
        # empty one: an empty string is a role somebody chose to clear,
        # and the card and the brief both read it as "none" anyway.
        "meta": dict(({"toolIds": template["tool_ids"], "role": template["role"]}
                      if template.get("role")
                      else {"toolIds": template["tool_ids"]}),
                     llm=_default_model(),
                     # The office robot, so the chat shows the same face.
                     profile_image_url=agent_avatar.data_uri(agent_id, template["name"])),
        "params": {"system": template["instructions"]},
        "access_grants": [],
        "is_active": True,
    }


def _is_duplicate_id_error(status: int, result: object) -> bool:
    if status != 401:
        return False
    detail = result.get("detail") if isinstance(result, dict) else result
    return "already registered" in str(detail).lower()


async def _create_one(token: str, template: dict) -> bool:
    """Create one template's copy. One retry with a fresh id suffix on a
    collision, then give up on this template and let the caller move on to
    the next one."""
    for _ in range(2):
        body = _body_for(template, _new_agent_id(template["slug"]))
        status, result = await _create_model(token, body)
        if status == 200:
            return True
        if not _is_duplicate_id_error(status, result):
            logger.warning(
                "could not create starter agent %s: status=%s",
                template["slug"], status)
            return False
    logger.warning(
        "could not create starter agent %s: id collided twice",
        template["slug"])
    return False


async def seed_for_email(email: str) -> dict:
    """Give this email its own copies of every template, once.

    Fails open: any exception anywhere in this path returns the same
    do-nothing result a caller would see if seeding had simply not run yet.
    """
    try:
        if await _already_seeded(email):
            return {"seeded": False, "created": 0}

        user_id = await _owui_user_id_for(email)
        if not user_id:
            # No account behind this email. Nothing was attempted, so there
            # is nothing to record; a real account under this address later
            # should still get seeded rather than being marked done here.
            return {"seeded": False, "created": 0}

        token = mint_owui_token(user_id, SEED_TOKEN_TTL_SECONDS,
                                session_stamp=await session_stamp_for(user_id))

        created = 0
        for template in TEMPLATES:
            if await _create_one(token, template):
                created += 1

        # Written after the attempt, whether or not every template made it,
        # so a partial failure is not retried on every page load.
        await _mark_seeded(email)
        return {"seeded": True, "created": created}
    except Exception:                                   # noqa: BLE001
        # Never surface the exception's own text: it can carry request
        # details, and this project has already leaked a token that way.
        logger.error("agent seeding failed", exc_info=True)
        return {"seeded": False, "created": 0}


@router.post("/seed")
async def seed(x_cron_secret: str = Header(default=""),
               x_user_email: str = Header(default="")) -> dict:
    """Seed the caller's own account. There is no operator path here: a copy
    belongs to one person, so there is no other user to target. x_cron_secret
    is accepted only to keep this route's shape close to
    routes_schedules._resolve_caller; it is not used to authenticate.
    """
    if not x_user_email:
        raise HTTPException(status_code=400, detail="Missing X-User-Email")
    out = await seed_for_email(x_user_email)
    # And, for any agent made before 2026-10-27, its face and its move to
    # the IO pipe: the agents page calls this once on load, so this is
    # where the backfill rides. Best effort, like the seeding itself.
    try:
        out["refresh"] = await refresh_agents(x_user_email.strip().lower())
    except Exception:                                       # noqa: BLE001
        logger.warning("refresh: backfill failed for %s", x_user_email, exc_info=True)
    return out


# ---------------------------------------------------------------------------
# What this person can actually use.
#
# The form used to offer a hardcoded list of 7 tools to every account. Nine
# users could tick the Gmail box; one of them had a Gmail token. For the
# other eight, checking it did nothing -- the box lied. Everything below
# answers, per person, what would really work.
# ---------------------------------------------------------------------------

#: Fallback labels for the tools the platform ships with today, matching the
#: names already shown on the agent form (static/agents.html). A tool with
#: no entry here falls back to its own `name` column -- see _label_for.
_LABELS = {
    "server:mcp-proxy": "Your connected apps",
    "gmail": "Gmail",
    "calendar": "Calendar",
    "gdrive": "Drive",
    "documents": "Documents",
    "excel_creator": "Excel",
    "executive_dashboard": "Dashboard",
    "remember": "Memory",
    "video": "Video",
}

#: Native tool id -> the public table that proves THIS user connected it.
#: Every other native tool (documents, excel_creator, executive_dashboard,
#: remember) needs nothing and is always available.
_TOKEN_TABLES = {
    "gmail": "gmail_tokens",
    "calendar": "calendar_tokens",
    "gdrive": "gdrive_tokens",
}

#: Where every connection in this module is made -- gmail/calendar/gdrive and
#: the Connect Your Own App providers behind server:mcp-proxy alike.
# Opens the Connections panel on the Agents page itself. The previous
# value pointed at /tasks/static/connections.html, which has never
# existed, so every Connect link went nowhere.
CONNECT_URL = "#connections"

#: id -> public.tool.name, refreshed by the most recent real call to
#: _installed_tool_ids. A test that mocks _installed_tool_ids leaves this
#: empty, which is exactly why _label_for still has to cope with an id that
#: is in neither this nor _LABELS.
_tool_names: dict = {}


async def _installed_tool_ids() -> list:
    """Every tool id installed on this platform, from public.tool.

    Not a hardcoded array: a tool an admin installs later must show up here
    on its own, with no code change to this module. Ordered by id so the
    list is stable across requests.
    """
    import asyncpg

    conn = await asyncpg.connect(_database_url())
    try:
        rows = await conn.fetch("SELECT id, name FROM public.tool ORDER BY id")
    finally:
        await conn.close()
    _tool_names.update({r["id"]: r["name"] for r in rows if r["name"]})
    return [r["id"] for r in rows]


async def _connected_providers(email: str, strict: bool = False) -> set:
    """Everything `email` has connected right now, by provider id.

    One connection, one query, covering the three token tables plus
    tasks.user_connections in a single UNION ALL, every branch scoped to
    `email` in the same WHERE clause -- there is no branch here a caller
    could leave unscoped, only whether the whole query is asked for the
    right person.

    Fails toward "nothing connected" on any read error, never toward
    "connected": a tool wrongly reported as unconnected is a nag the user
    can click through; a tool wrongly reported as connected is one an agent
    will pick and then fail to actually run.

    `strict` raises instead (2026-11-12, the triage agent): there "nothing
    connected" is not a safe reading, because it offers Connect buttons for
    apps the person already has.
    """
    import asyncpg

    query = """
        SELECT 'gmail' AS provider
          FROM public.gmail_tokens WHERE user_email = $1
        UNION ALL
        SELECT 'calendar'
          FROM public.calendar_tokens WHERE user_email = $1
        UNION ALL
        SELECT 'gdrive'
          FROM public.gdrive_tokens WHERE user_email = $1
        UNION ALL
        SELECT provider
          FROM tasks.user_connections WHERE email = $1
    """
    try:
        conn = await asyncpg.connect(_database_url())
    except Exception:
        logger.warning("could not reach the database to read connection state")
        if strict:
            raise
        return set()
    try:
        rows = await conn.fetch(query, email)
    except Exception:
        logger.warning("could not read connection state", exc_info=True)
        if strict:
            raise
        return set()
    finally:
        await conn.close()
    return {r["provider"] for r in rows}


def _label_for(tool_id: str) -> str:
    """A human label for `tool_id`: the map above, then its own DB name,
    then the bare id -- always something, never empty."""
    return _LABELS.get(tool_id) or _tool_names.get(tool_id) or tool_id


async def tools_for_email(email: str) -> dict:
    """Every tool the agent form may offer `email`, and whether ticking it
    would actually do anything right now.

    Never raises: a broken read here must not stop the Agents page from
    loading. Both halves fail toward the emptiest honest answer -- no tools,
    nothing connected -- rather than guessing a tool is ready when it might
    not be.
    """
    try:
        installed = await _installed_tool_ids()
    except Exception:
        logger.warning("could not list installed tools", exc_info=True)
        installed = []

    try:
        connected = await _connected_providers(email)
    except Exception:
        logger.warning("could not read connection state", exc_info=True)
        connected = set()

    tools = []
    for tool_id in installed:
        needs_connection = tool_id in _TOKEN_TABLES
        tools.append({
            "id": tool_id,
            "label": _label_for(tool_id),
            "connected": (tool_id in connected) if needs_connection else True,
            "connect_url": CONNECT_URL if needs_connection else None,
        })

    # server:mcp-proxy is not a row in public.tool: it fronts whatever the
    # user connected under Connect Your Own App (ClickUp, Trello, GitHub,
    # Notion, n8n).
    #
    # ALWAYS listed, exactly like Gmail, and greyed when nothing is behind
    # it. Offering it only once something was connected read as the safer
    # choice and was the more dangerous one: nobody on this platform has
    # connected a proxy app yet, so the umbrella vanished from the form
    # entirely, and the starter agent Ada uses precisely this tool. Editing
    # Ada would have saved it with the checkbox that was never rendered
    # unticked, silently stripping the only tool it has.
    tools.append({
        "id": "server:mcp-proxy",
        "label": _LABELS["server:mcp-proxy"],
        "connected": bool(connected - set(_TOKEN_TABLES)),
        "connect_url": CONNECT_URL,
    })

    return {"tools": tools}


class ChatChoiceIn(BaseModel):
    """What this conversation chose about approvals."""
    chat_id: str = Field(min_length=1)
    #: One of agent_access.CHAT_CHOICES, or "" to go back to no choice.
    #: Validated there rather than here, so the page and the service cannot
    #: drift on what the values are.
    choice: str = ""


@router.get("/chat-mode/{chat_id}")
async def read_chat_mode(chat_id: str,
                         user: CurrentUser = Depends(current_user)) -> dict:
    """What this chat chose, and what it may choose.

    The choices come from the service rather than being written into the
    page, so adding or renaming one is a change in a single place.
    """
    import agent_access
    import routes_agent_turn as rt
    chosen = await rt._choice_seam(rt._choice_key(chat_id, user.email))
    return {"choice": chosen or "",
            "default": agent_access.CHAT_AUTO,
            "choices": [
                {"value": agent_access.CHAT_MANUAL,
                 "label": "Manually approve",
                 "detail": "Ask me every time, even where a rule of mine "
                           "would have answered."},
                {"value": agent_access.CHAT_AUTO,
                 "label": "Automatically approve",
                 "detail": "My standing rules answer what they cover. "
                           "Anything else still asks."},
                {"value": agent_access.CHAT_SKIP,
                 "label": "Skip all approvals",
                 "detail": "Never ask me in this chat. An agent with a "
                           "lower access level still keeps it."},
            ]}


@router.post("/chat-mode")
async def set_chat_mode(body: ChatChoiceIn,
                        user: CurrentUser = Depends(current_user)) -> dict:
    """Remember it for this conversation, scoped to this person.

    An unrecognised value clears the choice rather than being stored, so
    the page can send "" to go back to the default and a stale page can
    never store something the service does not understand.
    """
    import agent_access
    import routes_agent_turn as rt
    key = rt._choice_key(body.chat_id, user.email)
    chosen = agent_access._chosen(body.choice)
    if chosen is None:
        await rt._clear_choice(key)
        return {"choice": ""}
    await rt._write_choice(key, chosen)
    return {"choice": chosen}


@router.get("/todo")
async def todo(user: CurrentUser = Depends(current_user)) -> dict:
    """What this person's agents still have to do, and what just finished.

    Scoped to the caller like /activity, for the same reason: an admin's
    listing carries everybody, and one person's work is not another's.

    Read from tasks.items, which has recorded all of this since migration
    001 and which nothing on this surface has ever shown.
    """
    return await agent_todo.todo_for(user.email)


@router.get("/activity")
async def activity(user: CurrentUser = Depends(current_user)) -> dict:
    """Which of the caller's agents are working right now, and how long the
    last run of each took.

    Scoped to the caller, the same way the tools route is. An admin's model
    listing carries every user's agents, and one person's agent working is
    not another person's agent working.
    """
    # Handoffs ride along rather than getting a route of their own: the floor
    # polls this every five seconds and needs both to draw one frame, and a
    # second request would let the two answers disagree about the same moment.
    # Events ride along too (2026-10-16): the last day of recorded runs and
    # handoffs as log lines, so the office's live card does not start empty
    # on every reload and can say what happened while nobody was looking.
    return {"activity": await agent_activity.activity_for(user.email),
            "handoffs": await agent_activity.handoffs_for(user.email),
            "events": await agent_activity.events_for(user.email)}


@router.get("/history")
async def history(user: CurrentUser = Depends(current_user)) -> dict:
    """Every run of the caller's agents in the last week, with cost, for
    the office's history view. Scoped to the caller like /activity."""
    return await agent_activity.history_for(user.email)


@router.get("/stream")
async def stream(user: CurrentUser = Depends(current_user)) -> EventSourceResponse:
    """The office's live feed: the caller's own agents, as it happens.

    Scoped exactly like /activity. One person's agent working is not
    another person's, and an admin watching must not see anyone else's
    floor. A comment every 20 seconds keeps Cloudflare and Caddy from
    reaping a connection that is merely idle, which on this floor is most
    of the day.
    """
    return EventSourceResponse(agent_events.stream(user.email), ping=20)


@router.get("/stats")
async def stats(user: CurrentUser = Depends(current_user)) -> dict:
    """What each of the caller's agents has done: runs, average seconds,
    success rate, when it last started, what it has cost.

    Scoped to the caller, the same way activity is. Separate from that route
    because activity is polled every five seconds and this is not: these
    numbers are an aggregate over every run an agent has ever had, and
    nothing about them changes between two ticks of a clock.
    """
    return {"stats": await agent_activity.stats_for(user.email)}


# ---------------------------------------------------------------------------
# What an agent remembers, and how a person forgets it.
#
# The public paths, so the page author does not have to guess. This router
# carries the prefix /agents and main.py mounts it twice: bare for operators
# on the backend network, and under /api/tasks for the web. The browser calls
# the second set.
#
#   GET    /api/tasks/agents/memory
#   GET    /api/tasks/agents/{agent_id}/memory
#   DELETE /api/tasks/agents/{agent_id}/memory/{note_id}
#   DELETE /api/tasks/agents/{agent_id}/memory
#
# Every per-agent route is owner only, with no admin path. An admin's model
# listing carries every user's agents, and notes an agent wrote about one
# person's work are that person's business.
#
# For the page: walk the agent list and look each id up in the counts, do
# not iterate the counts. Notes outlive the agent they were written for,
# because deleting a model in Open WebUI leaves tasks.agent_memory alone, so
# the counts can carry an id that is no longer on the list and iterating
# them would draw a card for an agent that is gone.
#
# A store that cannot be reached answers 503 here, never an empty result. A
# card reading "0 notes" beside a Forget button is a lie somebody acts on.
# ---------------------------------------------------------------------------

#: Only the store call goes inside the try in each route below. HTTPException
#: is an Exception, so a 403 raised by the ownership check would otherwise be
#: swallowed and returned as "the database is down", which reads as our fault
#: rather than as a refusal.
MEMORY_READ_FAILED = "Could not read memory just now."
MEMORY_FORGET_FAILED = "Could not forget that just now."


async def _own_agent_or_403(user_email: str, agent_id: str) -> None:
    """The same rule /speak uses: not one of yours is not yours to read."""
    agents = await _agents_for(user_email)
    if not any(a.get("id") == agent_id for a in agents):
        raise HTTPException(status_code=403, detail="That is not one of your agents.")


@router.get("/memory")
async def memory_counts(user: CurrentUser = Depends(current_user)) -> dict:
    """How many notes each of the caller's agents holds, for the cards.

    No ownership check to make here: note_counts is asked for one address
    and groups only that person's rows, so it cannot answer for anybody
    else. Declared ahead of the parameterised routes below out of habit
    rather than to fix a collision: /agents/memory is one segment and
    /agents/{agent_id}/memory is two, so they cannot match the same request
    today, and a literal declared first stays safe if a shorter
    parameterised route is ever added.

    A failed read is a 503 and not an empty set of counts. Nothing else in
    this module fails this way round, because everywhere else the emptiest
    honest answer is the safe one; here it would tell the person their agent
    has forgotten them while the notes are still in the table.
    """
    try:
        counts = await agent_memory.note_counts(user.email)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read memory", exc_info=True)
        raise HTTPException(status_code=503, detail=MEMORY_READ_FAILED)
    return {"counts": counts}


@router.get("/{agent_id}/memory")
async def memory_list(agent_id: str,
                      user: CurrentUser = Depends(current_user)) -> dict:
    """This agent's notes, newest first. Owner only.

    list_notes raises on a database failure by design, because recall_block
    is the caller that decides what a failed read means there. Here it means
    503: an empty list would read as an agent that remembers nothing.
    """
    await _own_agent_or_403(user.email, agent_id)
    try:
        notes = await agent_memory.list_notes(user.email, agent_id)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read memory", exc_info=True)
        raise HTTPException(status_code=503, detail=MEMORY_READ_FAILED)
    return {"notes": notes}


@router.delete("/{agent_id}/memory/{note_id}")
async def memory_forget(agent_id: str, note_id: str,
                        user: CurrentUser = Depends(current_user)) -> dict:
    """Forget one note. Owner only, and checked before anything is deleted:
    a note removed and then refused is still removed.

    A note that was not there is not an error. delete_note returns False for
    a miss and for an id that is not a uuid, and both mean the same thing to
    the person who asked, which is that it is gone. The row is theirs twice
    over, because delete_note scopes by email as well as by agent.

    Answers a count rather than that boolean, so both delete routes have one
    shape and the page reads one key the same way from either. A delete that
    could not run is a 503, never a zero: zero here means the note was not
    there, and the person must not be told that about a note that is.
    """
    await _own_agent_or_403(user.email, agent_id)
    try:
        forgotten = await agent_memory.delete_note(user.email, agent_id, note_id)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not forget a note", exc_info=True)
        raise HTTPException(status_code=503, detail=MEMORY_FORGET_FAILED)
    return {"forgotten": 1 if forgotten else 0}


@router.delete("/{agent_id}/memory")
async def memory_forget_all(agent_id: str,
                            user: CurrentUser = Depends(current_user)) -> dict:
    """Forget everything this agent remembers about the caller. Owner only.

    Returns how many notes went rather than a bare acknowledgement, so the
    page can say what happened, and an agent with nothing to forget answers
    zero rather than failing. A delete that could not run answers 503, so
    that zero keeps meaning there was nothing to forget.
    """
    await _own_agent_or_403(user.email, agent_id)
    try:
        forgotten = await agent_memory.clear_notes(user.email, agent_id)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not forget an agent's notes", exc_info=True)
        raise HTTPException(status_code=503, detail=MEMORY_FORGET_FAILED)
    return {"forgotten": forgotten}


@router.get("/skills")
async def skills() -> dict:
    """The ready-made skills an agent can be given.

    No caller identity, like /templates: these ship with the image and are the
    same list for everybody. Descriptions only, never the instructions
    themselves, which are large and are the agent's business rather than the
    browser's.
    """
    return {"skills": agent_skills.catalogue()}


@router.get("/skills/find")
async def find_skills(q: str = "", limit: int = 0) -> dict:
    """The skills that best answer a plain-language request.

    This is what the find_skills tool calls. An agent can carry about 13 of
    the 64, so without search the other 51 are unreachable unless somebody
    predicted in advance they would be needed.

    Descriptions only. Five bodies would be most of a turn.
    """
    return {"skills": agent_skills.search(q, limit or agent_skills.SEARCH_LIMIT),
            "total": len(agent_skills.load_all())}


@router.get("/skills/suggest")
async def suggest_skills(user: CurrentUser = Depends(current_user)) -> dict:
    """Which skills this person's connections make ready, and what
    connecting more would add (2026-11-04, Lukas: suggest skills from what
    the user has connected).

    For the main chat's "which skills should I use?" through the Agent
    Builder tool. `message` is the finished reply; its Connect links become
    buttons in the main chat. The rest is the same facts as data.
    """
    connected = await _connected_providers(user.email)
    own = await user_skills.mine(user.email)
    pool = user_skills.merge(agent_skills.load_all(), own)
    ov = skill_fit.overview(pool, connected)
    mine_names = sorted({str(r.get("name") or "") for r in own} - {""})
    return dict(ov, mine=mine_names,
                message=skill_fit.overview_text(ov, mine=mine_names))


@router.get("/skills/for")
async def skills_for_new_agent(role: str = "", instructions: str = "",
                               user: CurrentUser = Depends(current_user)) -> dict:
    """The skills that fit an agent described like this, for the agents
    page to tick on a new agent (2026-11-10, Lukas: new agents should pick
    the ones relevant to them from the description).

    The same picking the main chat uses when it makes an agent: Jev, then
    the keyword match, then left off when its app is not connected, with
    those returned as needs_connect for a Connect button."""
    text = " ".join([role.strip(), instructions.strip()]).strip()
    if not text:
        return {"skills": [], "needs_connect": [], "said": ""}
    connected = await _connected_providers(user.email)
    pool = await _skill_pool(user.email)
    ranked = await agent_skills.pick_for(user.email, text, pool)
    skills, _unknown, _suggested, gaps = _skills_for(None, role, instructions,
                                                     connected, pool, ranked=ranked)
    return {"skills": skills, "needs_connect": skill_fit.needs_connect(gaps),
            "said": "Suggested from the description" if skills else ""}


@router.get("/skills/needs")
async def skill_needs(skills: str = "",
                      user: CurrentUser = Depends(current_user)) -> dict:
    """Which of these skills wait on an app this person has not connected.

    For the Agents page, which shows a Connect button above the message box
    when the agent being talked to holds one (2026-11-04). Names come from
    the agent's own row, so unknown ones are ignored rather than refused.
    """
    names = [n.strip() for n in (skills or "").split(",") if n.strip()]
    if not names:
        return {"needs": []}
    pool = await _skill_pool(user.email)
    _, gaps = skill_fit.split(names, pool, await _connected_providers(user.email))
    return {"needs": skill_fit.needs_connect(gaps)}


@router.get("/skills/body")
async def skill_body(name: str = "") -> dict:
    """One skill's instructions, for an agent about to follow them.

    Addressed by name against the loaded set, never by a path built from the
    argument. The name arrives from a model, and the schedules tool grew a
    directory traversal exactly by rebuilding a path from one.
    """
    body = agent_skills.body_of(name)
    if body is None:
        raise HTTPException(status_code=404, detail="no skill by that name")
    return {"name": name, "body": body}


# --- skills a person writes for themselves (2026-11-03) ------------------
# user_skills.py keeps them, skill_writer.py drafts them. Both halves of
# docs/superpowers/specs/2026-09-09-agent-skill-writer-design.md.


class SkillDraftIn(BaseModel):
    job: str = Field(min_length=1, max_length=skill_writer.MAX_JOB_CHARS + 1)


#: A drafted skill, by code, until it is saved or forgotten. The CONTENT is
#: held here, unlike the agent proposals above which hold only a timestamp
#: and re-derive their code from what the confirm call sends back.
#:
#: The difference is the size of the thing. An agent's instructions are a
#: paragraph a model can repeat exactly; a skill body is up to 4000
#: characters, and a model asked to send it back verbatim will paraphrase
#: it. Then the person approves one text and a different one is stored,
#: which is the failure the preview exists to prevent.
#:
#: So the draft is kept and saved as drafted. Ten minutes: long enough to
#: read a skill and answer, short enough that a code in an old transcript
#: saves nothing later.
_DRAFTS: dict = {}
DRAFT_TTL_SECONDS = 600


def _remember_draft(email: str, draft: dict) -> str:
    now = time.time()
    for code, (when, _e, _d) in list(_DRAFTS.items()):
        if now - when > DRAFT_TTL_SECONDS:
            _DRAFTS.pop(code, None)
    code = hashlib.sha256(
        ("".join([email, draft.get("name", ""), draft.get("body", "")])
         + str(now)).encode("utf-8")).hexdigest()[:12]
    _DRAFTS[code] = (now, email, dict(draft))
    return code


def _held_draft(email: str, code: str) -> dict | None:
    """The draft this code stands for, for THIS person.

    Keyed by code and checked against the email, so a code seen in somebody
    else's transcript saves nothing into their account.
    """
    held = _DRAFTS.get(str(code or ""))
    if not held:
        return None
    when, owner, draft = held
    if owner != email or (time.time() - when) > DRAFT_TTL_SECONDS:
        return None
    return draft


class SkillIn(BaseModel):
    #: No min_length, on purpose. The schema would answer an empty name
    #: with "String should have at least 1 character", which is true and
    #: useless. user_skills.problem_with answers it with "Give the skill a
    #: name, like chase-invoices", which says what to do.
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=user_skills.MAX_DESCRIPTION_CHARS + 1)
    #: Capped well above what is allowed, so an oversized body is REFUSED
    #: with a sentence saying why rather than rejected by the schema with
    #: "string too long", which says nothing about prompts.
    body: str = Field(default="", max_length=agent_skills.MAX_SKILL_CHARS * 4)
    tools: list[str] = []
    #: The code a draft handed back. With it, the draft is saved exactly as
    #: it was shown and the fields above are ignored.
    confirm: str = Field(default="", max_length=64)


@router.get("/skills/mine")
async def my_skills(user: CurrentUser = Depends(current_user)) -> dict:
    """This person's own skills, with their instructions.

    Unlike /skills, this one DOES carry the bodies. The list is small, it is
    only ever this person's, and the page that shows it is the one they edit
    them in, so withholding the text would mean a second call per skill.
    """
    return {"skills": await user_skills.mine(user.email)}


async def _connected_apps_for(email: str) -> dict:
    """The CONNECT-YOUR-OWN-APP providers this person has, id -> label.

    The ones behind `server:mcp-proxy`, which is everything connected that
    is not one of the three Google token tables. Used only to tell the
    skill writer what it may name; the agent form keeps the umbrella.

    Never raises: a skill written without knowing the apps is the old
    behaviour, which is worse but not broken.
    """
    try:
        connected = await _connected_providers(email)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read connected apps for the skill writer",
                       exc_info=True)
        return {}

    # NOT _label_for: `_LABELS` covers gmail, calendar, gdrive and the
    # umbrella, so it hands back the raw id for a proxy app. Measured
    # 2026-11-11 against the live database: _label_for("trello") is
    # "trello", which would have written "trello, your own account" into
    # the prompt. connections.PROVIDERS is where the real labels live.
    import connections as C
    out = {}
    for pid in sorted(set(connected) - set(_TOKEN_TABLES)):
        provider = C.provider(pid)
        out[pid] = (getattr(provider, "label", "") or pid) if provider else pid
    return out


@router.post("/skills/draft")
async def draft_skill(body: SkillDraftIn,
                      user: CurrentUser = Depends(current_user)) -> dict:
    """Write a skill for a job, and save nothing.

    Answered with this person's own minted token, so the request is
    attributed to them and their own model access applies, the same way
    making an agent is.
    """
    tools = {}
    try:
        tools = {t["id"]: t.get("label") or t["id"]
                 for t in (await tools_for_email(user.email)).get("tools", [])
                 if isinstance(t, dict) and t.get("id")}
    except Exception:                                       # noqa: BLE001
        # A skill written without knowing their tools is worse than one
        # written with, and far better than no skill at all.
        logger.warning("could not read tools while drafting a skill",
                       exc_info=True)
    # The umbrella names no app, so the writer could not name one either.
    # See skill_writer.with_connected_apps for the measurement.
    tools = skill_writer.with_connected_apps(
        tools, await _connected_apps_for(user.email))

    text = await _draft_seam(user.email, body.job, tools)
    draft = skill_writer.parse_draft(text)
    problem = skill_writer.draft_problem(draft)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    draft["name"] = user_skills.clean_name(draft["name"])
    draft["warning"] = user_skills.tool_warning(draft["tools"], tools)
    draft["confirm"] = _remember_draft(user.email, draft)
    return draft


async def _draft_once(email: str, job: str, tools: dict) -> str:
    """The one network call. A seam, so everything around it is testable."""
    import agent_runner
    user_id = await _owui_user_id_for(email)
    if not user_id:
        raise HTTPException(status_code=400, detail="No account was found for you.")
    token = mint_owui_token(user_id, SEED_TOKEN_TTL_SECONDS,
                            session_stamp=await session_stamp_for(user_id))
    out = await agent_runner._post_chat(
        {"model": _default_model(),
         "messages": skill_writer.prompt_for(job, tools,
                                             agent_skills.MAX_SKILL_CHARS),
         "stream": False}, token)
    choices = (out or {}).get("choices") or []
    return (((choices[0] if choices else {}).get("message") or {})
            .get("content") or "")


_draft_seam = _draft_once


@router.post("/skills/mine")
async def save_my_skill(body: SkillIn,
                        user: CurrentUser = Depends(current_user)) -> dict:
    """Keep this skill. Validated here and not at draft time, because a
    draft is allowed to be wrong and a saved skill is not."""
    fields = body
    if body.confirm:
        held = _held_draft(user.email, body.confirm)
        if held is None:
            raise HTTPException(
                status_code=422,
                detail=("That draft has expired. Ask me to write the skill "
                        "again and I will show you a fresh one."))
        # Saved as DRAFTED, not as re-sent. A model asked to repeat 4000
        # characters paraphrases them, and then the person approved one
        # text while another was stored.
        fields = SkillIn(name=held.get("name", ""),
                         description=held.get("description", ""),
                         body=held.get("body", ""),
                         tools=list(held.get("tools") or []))
        _DRAFTS.pop(body.confirm, None)

    name = user_skills.clean_name(fields.name)
    problem = user_skills.problem_with(name, fields.description, fields.body,
                                       agent_skills.MAX_SKILL_CHARS)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    try:
        saved = await user_skills.save(user.email, name, fields.description,
                                       fields.tools, fields.body)
    except user_skills.TooMany:
        raise HTTPException(
            status_code=409,
            detail="You have %d skills, which is the limit. Delete one to "
                   "make another." % user_skills.MAX_PER_PERSON)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not save a skill", exc_info=True)
        raise HTTPException(status_code=502,
                            detail="Could not save that skill. Try again in a moment.")
    tools = {}
    try:
        tools = {t["id"]: t.get("label") or t["id"]
                 for t in (await tools_for_email(user.email)).get("tools", [])
                 if isinstance(t, dict) and t.get("id")}
    except Exception:                                       # noqa: BLE001
        pass
    # Same expansion as the draft, or saving a skill that names my-trello
    # would warn that my-trello is not connected.
    tools = skill_writer.with_connected_apps(
        tools, await _connected_apps_for(user.email))
    saved["warning"] = user_skills.tool_warning(fields.tools, tools)
    return saved


@router.delete("/skills/mine/{name}")
async def delete_my_skill(name: str,
                          user: CurrentUser = Depends(current_user)) -> dict:
    """Remove one. Agents that referenced it are left alone: selected()
    already drops unknown names, and a missing skill degrades to being left
    out rather than to a turn that fails."""
    gone = await user_skills.delete(user.email, user_skills.clean_name(name))
    if not gone:
        raise HTTPException(status_code=404, detail="no skill of yours by that name")
    return {"deleted": True}


@router.get("/templates")
async def templates() -> dict:
    """The starter agents, for a user who has none.

    Deleting both agents used to be a dead end: they are seeded once and the
    record of that seeding makes sure they never come back on their own,
    which is what makes a delete stick. This is the way back, and it is a
    deliberate act rather than something that happens to you.

    No caller identity needed: these are the same two definitions for
    everybody, and creating one goes through the ordinary create form so the
    person sees what they are making.
    """
    return {"templates": [
        {"slug": t["slug"], "name": t["name"], "role": t.get("role", ""),
         "instructions": t["instructions"], "tool_ids": list(t["tool_ids"])}
        for t in TEMPLATES
    ]}


@router.get("/tools")
async def list_tools(user: CurrentUser = Depends(current_user)) -> dict:
    """What the agent form may offer the signed-in caller right now, and the
    model a new agent should start on.

    default_model rides here rather than in tools_for_email, because that
    listing also feeds every agent turn its tools and has no use for it.
    Without it the form started a new agent on whatever /api/models listed
    first, which on production is the Webhook Automation pipe.
    """
    out = await tools_for_email(user.email)
    return {**out, "default_model": _default_model()}


class SpeakIn(BaseModel):
    chat_id: str = Field(min_length=1, max_length=SPEAK_MAX_ID_CHARS)
    agent_id: str = Field(min_length=1, max_length=SPEAK_MAX_ID_CHARS)
    #: The message this turn answers: the tail the page claimed against. Part
    #: of the claim key, so the same agent can speak many times in one chat
    #: but never twice for the same preceding message.
    after_id: str = Field(min_length=1, max_length=SPEAK_MAX_ID_CHARS)
    messages: list[dict] = Field(max_length=SPEAK_MAX_MESSAGES)

    @field_validator("messages")
    @classmethod
    def _content_is_bounded(cls, messages):
        for m in messages:
            content = m.get("content") if isinstance(m, dict) else None
            if isinstance(content, str) and len(content) > SPEAK_MAX_CONTENT_CHARS:
                raise ValueError("a message is too long")
        return messages


async def _claim_turn(user_email: str, chat_id: str, agent_id: str,
                      after_id: str) -> bool:
    """Take ownership of one agent's turn. True if we got it.

    False means somebody else already ran, or is running, this exact turn.
    The primary key on tasks.agent_turn_claim is what decides that: the
    INSERT is resolved by Postgres under a unique index, so exactly one
    caller can win and no lock or transaction level is involved.

    This is the ONLY place that can settle it. The page claims a turn by
    rewriting the marker on the stored chat, but reading and writing that
    chat are two separate calls against an endpoint with no If-Match, so two
    tabs both read before either writes and both proceed. Measured, not
    theorised.

    Raises on a database failure rather than swallowing it, unlike the
    fire-and-forget bookkeeping in agent_activity. Not knowing whether we own
    the turn is not the same as owning it, and the cost of guessing wrong is
    a second email nobody can unsend.

    A claim is never released. See migration 046 for why.
    """
    async with session() as s:
        # Same statement path as the write, so the table cannot grow without
        # bound and the sweep can never be forgotten.
        await s.execute(sql_text(
            "DELETE FROM tasks.agent_turn_claim "
            "WHERE claimed_at < now() - INTERVAL '24 hours'"))
        got = (await s.execute(sql_text(
            "INSERT INTO tasks.agent_turn_claim "
            "(user_email, chat_id, agent_id, after_id) "
            "VALUES (:user_email, :chat_id, :agent_id, :after_id) "
            "ON CONFLICT DO NOTHING RETURNING 1"),
            {"user_email": user_email, "chat_id": chat_id,
             "agent_id": agent_id, "after_id": after_id})).first()
        await s.commit()
    return got is not None


def _pending_for_page(pending) -> dict | None:
    """Just enough for the page to ask the same question the pipe asks.

    Deliberately NOT the stored conversation or the user_email the pending
    payload also carries: those are the gateway's own resume state and have
    no business in a browser. Only the tool names and arguments the person
    is being asked to approve, bounded, because they are model output.
    """
    calls = pending.get("calls") if isinstance(pending, dict) else None
    if not isinstance(calls, list) or not calls:
        return None
    out = []
    for call in calls[:SPEAK_MAX_PENDING_CALLS]:
        call = call if isinstance(call, dict) else {}
        fn = call.get("function")
        fn = fn if isinstance(fn, dict) else {}
        name = fn.get("name")
        args = fn.get("arguments")
        if not isinstance(args, str):
            try:
                args = json.dumps(args if args is not None else {})
            except (TypeError, ValueError):
                args = "{}"
        out.append({"function": {
            "name": name if isinstance(name, str) else "",
            "arguments": args[:SPEAK_MAX_PENDING_ARG_CHARS]}})
    return {"calls": out} if out else None


@router.post("/speak")
async def speak(body: SpeakIn, user: CurrentUser = Depends(current_user)) -> dict:
    """Make one of this person's agents answer, for the page that takes
    turns.

    The page cannot hold the internal secret, so this is the one door it
    uses. It opens onto _turn_for, which already applies the agent's access
    level, cleans the speaker labels out of history and records the run;
    all this route adds is proof of who is asking and the rule that they
    may run only their own agents. Not /agents/turn, which is internal and
    must stay so.

    The pin is normally not written here: the first_only reply already
    pinned the last agent in the full list, and a turn for an earlier one
    must not move it back. The one exception is an agent that stops to ask
    permission, below.
    """
    agents = await _agents_for(user.email)
    agent = next((a for a in agents if a.get("id") == body.agent_id), None)
    if agent is None:
        raise HTTPException(status_code=403, detail="That is not one of your agents.")
    # Claimed BEFORE the agent runs, and nothing below this line is reached
    # without winning it. A turn can send an email, so the question "has this
    # already been run" has to be answered before the tool fires, not after.
    try:
        claimed = await _claim_turn(user.email, body.chat_id, body.agent_id,
                                    body.after_id)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not claim the agent turn", exc_info=True)
        # Fail closed. Not knowing whether somebody else owns this turn is
        # not permission to run it. 503 rather than 409 so the page treats it
        # as a real failure and tells the person, instead of stopping quietly
        # the way it does when another tab legitimately owns the turn.
        raise HTTPException(
            status_code=503,
            detail="Could not check whether this turn had already been taken.")
    if not claimed:
        raise HTTPException(
            status_code=409,
            detail="Another tab is already running this turn.")

    names = [a.get("name") for a in agents if a.get("name")]
    out = await _turn_for(user.email, agent, body.messages, names)
    result = {"answer": out.get("answer") or "",
              "notes": [n for n in (out.get("notes") or []) if isinstance(n, str)],
              "agent": out.get("agent") or {"id": agent["id"], "name": agent.get("name")}}

    pending = _pending_for_page(out.get("pending"))
    if pending:
        # An agent that stopped to ask is the one the person's "yes" has to
        # reach, and a yes is routed by this chat's pin. Without this the
        # question is asked by an agent nobody can answer. This is what
        # chat_id is for: it was required and read by nothing before, which
        # read like an ownership check that did not exist.
        await _write_pin(_pin_key(body.chat_id, user.email), agent["id"])
        result["pending"] = pending
    return result


@router.get("/free-models")
async def free_models(user: AdminUser = Depends(current_admin)) -> dict:
    """Whether the free pool this platform is configured with still exists.

    Admin only: it names the ids and the environment variable, which is
    operational detail rather than anything a person using an agent needs.

    Reports, never enforces. The router already skips a withdrawn id on its
    own, so nothing here changes what a turn does; the point is that a pool
    which has quietly shrunk to nothing is something somebody finds out
    rather than something a user discovers when their agent says every free
    model is busy.
    """
    return await free_pool.check()

# --- an agent made for the person by a model in the chat (2026-10-22) ----------
# "can any models create the agents by itself inside instead of user doing
# it manually". The Agent Builder tool (open-webui-functions/agent_builder_tool.py) calls
# these as the signed-in person, so a model in the main chat can make an
# agent, list them, and put them in rooms. The body is the one the agents
# page writes (agents.html buildAgentBody), so an agent made this way is an
# ordinary agent the page can open and edit.

AGENT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,23}$")
MAX_INSTRUCTIONS = 4000
MAX_AGENTS = 25
ACCESS_LEVELS = ("read", "ask", "all")


class MakeAgentIn(BaseModel):
    name: str
    instructions: str
    role: str | None = None
    #: read (looks things up), ask (acts, asks first), all (acts). Default
    #: read: a model should not hand out tools nobody chose.
    access: str = "read"
    #: The code the preview handed back. Absent means "show me what you
    #: would make"; present and matching means "make it".
    confirm: str | None = None
    #: Skill names from the catalogue. None means "suggest ones that fit the
    #: role" (2026-11-03); [] means none.
    skills: list[str] | None = None


#: A proposed agent, by owner, until it is confirmed or forgotten. Ten
#: minutes is long enough to read a brief and answer, short enough that a
#: code found later is useless.
_PROPOSALS: dict = {}
PROPOSAL_TTL_SECONDS = 600


def _proposal_key(email: str, name: str, instructions: str,
                  role: str, access: str, skills: list | None = None) -> str:
    """A code that stands for THIS exact proposal.

    Derived from the content rather than random, so confirming a proposal
    whose wording was quietly altered between the preview and the create
    does not match: the person approved a brief, not a name.
    """
    raw = "\x1f".join([email, name, instructions, role or "", access,
                      ",".join(skills or [])])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


#: The skills each live proposal showed. Picked skills come from Jev, asked
#: once for the preview and again for the confirm, and an answer near the cut
#: can differ between the two; the person approved what they were shown.
_PROPOSAL_SKILLS: dict = {}

#: Jev's skill ranking for a brief, by the brief WITHOUT its skills, with
#: when (2026-11-27). The model rarely copies the confirm code into its
#: reply, so on "yes" it asks for the preview again and confirms with the
#: code that comes back. Asking Jev afresh for that repeat changed the
#: skills live (none, then two), so the code changed and the person was
#: asked again, in a loop, and nothing was made. A repeat preview of the
#: same brief is the same proposal. The RANKING is kept, not the result,
#: so an app connected in between still changes what is offered.
_BRIEF_SKILLS: dict = {}


def _brief_key(email: str, name: str, instructions: str,
               role: str, access: str) -> str:
    raw = "\x1f".join([email, name, instructions, role or "", access])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _brief_ranking(key: str) -> list | None:
    """Jev's ranking for this brief, while still live; None if not held."""
    held = _BRIEF_SKILLS.get(key)
    if not held or time.time() - held[1] > PROPOSAL_TTL_SECONDS:
        return None
    return list(held[0])


def _remember_brief(key: str, ranked: list | None) -> None:
    now = time.time()
    for old, (_, when) in list(_BRIEF_SKILLS.items()):
        if now - when > PROPOSAL_TTL_SECONDS:
            _BRIEF_SKILLS.pop(old, None)
    if ranked is not None:
        _BRIEF_SKILLS[key] = (list(ranked), now)


def _remember_proposal(code: str, skills: list | None = None) -> None:
    now = time.time()
    for old, when in list(_PROPOSALS.items()):
        if now - when > PROPOSAL_TTL_SECONDS:
            _PROPOSALS.pop(old, None)
            _PROPOSAL_SKILLS.pop(old, None)
    _PROPOSALS[code] = now
    if skills is not None:
        _PROPOSAL_SKILLS[code] = list(skills)


def _proposal_is_live(code: str) -> bool:
    when = _PROPOSALS.get(code)
    return bool(when) and (time.time() - when) <= PROPOSAL_TTL_SECONDS


def proposal_text(name: str, role: str, access: str, instructions: str,
                  code: str, skills: list | None = None,
                  unknown: list | None = None, suggested: bool = False,
                  gaps: dict | None = None) -> str:
    """What the person is asked to approve, in full.

    The instructions are shown WHOLE and never summarised. They are what the
    agent will be, and approving a summary of them is approving something
    nobody read.
    """
    words = {"read": "Read only. It looks things up and answers, and changes "
                     "nothing.",
             "ask": "Can act, but asks you first every time.",
             "all": "Acts on its own, without asking."}
    skill_lines = ["Skills: %s%s" % (
        ", ".join(skills or []) or "none",
        " (suggested from its role; tell me to add or drop any)"
        if suggested and skills else "")]
    if unknown:
        skill_lines.append("Not skills here, so left out: %s" % ", ".join(unknown))
    # A skill whose app is not connected (2026-11-04). Suggested ones were
    # left off and are offered; named ones stay and say what they need. The
    # link becomes a Connect button in the main chat.
    skill_lines += skill_fit.connect_lines(gaps or {}, kept=not suggested)
    return "\n".join([
        "Here is the agent I would create. Nothing has been made yet.",
        "",
        "Name: %s" % name,
        "Role: %s" % (role or "(none)"),
        "Access: %s" % words.get(access, access),
    ] + skill_lines + [
        "",
        "Instructions:",
        instructions,
        "",
        "If that is right, say so and I will create it. Tell me what to "
        "change and I will show you the new version first.",
        "",
        "(confirm code: %s)" % code,
    ])


def _make_agent_body(agent_id: str, name: str, role: str | None,
                     instructions: str, access: str,
                     skills: list | None = None) -> dict:
    meta = {"description": instructions[:120], "toolIds": ["server:mcp-proxy"],
            "agent_instructions": instructions, "access": access,
            "llm": _default_model(),
            "profile_image_url": agent_avatar.data_uri(agent_id, name)}
    if role:
        meta["role"] = role
    # Only when there are some, the way the Agents page writes it.
    if skills:
        meta["skillIds"] = list(skills)
    return {"id": agent_id, "name": name, "base_model_id": agent_llm.base_model(),
            "meta": meta, "params": {"system": instructions},
            "access_grants": [], "is_active": True}


def _agent_problem(name: str, instructions: str, access: str, mine: int) -> str:
    if not name:
        return "Give the agent a name."
    if not AGENT_NAME_RE.match(name):
        return ("A name is one word, 2 to 24 characters, starts with a letter "
                "and uses only letters and numbers: 'Jack' works, 'Research Agent' does not.")
    if not instructions:
        return "Tell the agent what to do."
    if len(instructions) > MAX_INSTRUCTIONS:
        return f"Instructions are {len(instructions)} characters. The limit is {MAX_INSTRUCTIONS}."
    if access not in ACCESS_LEVELS:
        return "Access is one of read, ask or all."
    if mine >= MAX_AGENTS:
        return f"You have {MAX_AGENTS} agents, which is the limit. Delete one to make another."
    return ""


def _skills_for(asked, role: str, instructions: str, connected=None,
                pool: dict | None = None,
                ranked: list | None = None) -> tuple[list, list, bool, dict]:
    """(kept, unknown, suggested, gaps) for an agent being made.

    Nothing named means suggest from what the agent is for (Lukas,
    2026-10-31: it should know which skills that agent needs from what the
    person said). Named ones are checked against the catalogue, never
    trusted: a model names skills from memory, and one that does not exist
    is left out and said, not saved as a name nothing answers to.

    Connections (2026-11-04, Lukas: suggest from what the person has
    connected). A suggested skill whose app is not connected is left off,
    where it would fail on every turn, and returned in `gaps` so the preview
    can offer to connect it; ready ones further down the ranking take its
    place. A named skill is kept either way, because the person asked for
    it, and its gaps are said.

    `connected` None means "not read", which is treated as nothing
    connected: a Connect button nobody needed is a nag, a skill that cannot
    run is the failure being fixed.
    """
    known = agent_skills.load_all() if pool is None else pool
    if asked is None:
        # `ranked` is agent_skills.pick_for's answer (Jev, then keywords),
        # worked out by the caller because it is a network call and this is
        # not async. Absent, the keyword match, as before.
        if ranked is None:
            text = " ".join([role or "", instructions])
            ranked = agent_skills.suggest(text, limit=10, pool=known)
        ranked = [name for name in ranked if name in known]
        ready, _ = skill_fit.split(ranked, known, connected)
        _, gaps = skill_fit.split(ranked[:agent_skills.SUGGEST_LIMIT], known, connected)
        return ready[:agent_skills.SUGGEST_LIMIT], [], True, gaps
    kept, unknown = [], []
    for raw in asked:
        name = str(raw or "").strip()
        if not name or name in kept or name in unknown:
            continue
        (kept if name in known else unknown).append(name)
    _, gaps = skill_fit.split(kept, known, connected)
    return kept, unknown, False, gaps


async def _skill_pool(email: str) -> dict:
    """Every skill this person can be given: the built-in ones and their
    own (user_skills, which win on a name clash). Never raises: mine()
    already falls back to none of their own."""
    return user_skills.merge(agent_skills.load_all(), await user_skills.mine(email))


async def _roster_for(email: str) -> list[dict]:
    """This person's agents, as the chat sees them: id, name, role."""
    from routes_agent_chat import _agents_for
    agents = await _agents_for(email)
    out = []
    for a in agents or []:
        if not isinstance(a, dict):
            continue
        meta = a.get("meta") if isinstance(a.get("meta"), dict) else {}
        out.append({"id": str(a.get("id") or ""), "name": str(a.get("name") or ""),
                    "role": str(meta.get("role") or "")})
    return out


@router.get("/roster")
async def roster(user: CurrentUser = Depends(current_user)) -> dict:
    return {"agents": await _roster_for(user.email)}


@router.post("/make")
async def make_agent(body: MakeAgentIn, user: CurrentUser = Depends(current_user)) -> dict:
    name = (body.name or "").strip()
    instructions = (body.instructions or "").strip()
    role = (body.role or "").strip() or None
    access = (body.access or "read").strip().lower()
    mine = await _roster_for(user.email)
    problem = _agent_problem(name, instructions, access, len(mine))
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if any(a["name"].lower() == name.lower() for a in mine):
        raise HTTPException(status_code=400, detail=f"You already have an agent called {name}.")

    # Show the brief before writing it (2026-10-29, Lukas). A person should
    # read what their agent will be told to do before it exists, and the
    # preview is enforced HERE rather than asked for in a tool docstring,
    # because a docstring is an instruction to a model and this codebase has
    # been burned by treating those as guarantees. The code is derived from
    # the brief, so a proposal whose wording changed between the preview and
    # the confirm does not match: what was approved was the brief, not the
    # name.
    #
    # It also matters more than it used to: the main chat's assistant runs on
    # Ask and its writes are held, but a model calling this tool natively
    # through Open WebUI has no such brake. This is that brake.
    connected = await _connected_providers(user.email)
    pool = await _skill_pool(user.email)
    asked, ranked = body.skills, None
    confirming = (body.confirm or "").strip()
    brief = _brief_key(user.email, name, instructions, role or "", access)
    if asked is None and confirming in _PROPOSAL_SKILLS and _proposal_is_live(confirming):
        asked = list(_PROPOSAL_SKILLS[confirming])
    elif asked is None:
        # The same brief previewed again keeps the skills it was shown
        # (_BRIEF_SKILLS); only a new brief asks Jev.
        ranked = _brief_ranking(brief)
        if ranked is None:
            ranked = await agent_skills.pick_for(
                user.email, " ".join([role or "", instructions]), pool)
            _remember_brief(brief, ranked)
    skills, unknown, suggested, gaps = _skills_for(asked, role or "", instructions,
                                                   connected, pool, ranked=ranked)
    code = _proposal_key(user.email, name, instructions, role or "", access, skills)
    if confirming != code:
        if confirming:
            # Names only, never the brief: a code that does not match is
            # how the 2026-11-27 loop looked from the outside.
            logger.info("agent confirm did not match for %s (code %s, live %s)",
                        user.email, confirming, _proposal_is_live(confirming))
        _remember_proposal(code, skills)
        return {"created": False, "confirm": code, "name": name, "role": role,
                "access": access, "instructions": instructions, "skills": skills,
                "needs_connect": skill_fit.needs_connect(gaps),
                "message": proposal_text(name, role or "", access,
                                         instructions, code, skills, unknown,
                                         suggested, gaps)}
    if not _proposal_is_live(code):
        raise HTTPException(status_code=400, detail=(
            "That confirmation has expired. Ask me to show you the agent "
            "again and I will write it out fresh."))
    _PROPOSALS.pop(code, None)
    _PROPOSAL_SKILLS.pop(code, None)
    _BRIEF_SKILLS.pop(brief, None)

    user_id = await _owui_user_id_for(user.email)
    if not user_id:
        raise HTTPException(status_code=400, detail="No account was found for you.")
    token = mint_owui_token(user_id, SEED_TOKEN_TTL_SECONDS,
                            session_stamp=await session_stamp_for(user_id))
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "agent"
    status, result = 0, None
    for _ in range(2):
        agent_id = _new_agent_id(slug)
        status, result = await _create_model(
            token, _make_agent_body(agent_id, name, role, instructions, access,
                                    skills))
        if status == 200 and isinstance(result, dict) and result.get("id") == agent_id:
            return {"id": agent_id, "name": name, "role": role, "access": access,
                    "skills": skills}
        if not _is_duplicate_id_error(status, result):
            break
    logger.warning("could not make an agent for %s: status=%s", user.email, status)
    raise HTTPException(status_code=502, detail="Could not save that agent. Try again in a moment.")


# --- faces (2026-10-27) ---------------------------------------------------------
# The office robot as the agent's profile picture, so the main chat shows
# who answered. Set when an agent is made (above); these give the agents
# page the picture for its own saves and put one on every agent that
# predates this.

@router.get("/avatar")
async def avatar(id: str = "", name: str = "",
                 user: CurrentUser = Depends(current_user)) -> dict:
    """The robot for this id and name, as a data: URL."""
    if not id.strip():
        raise HTTPException(status_code=400, detail="which agent?")
    return {"data_uri": agent_avatar.data_uri(id.strip(), name.strip() or id.strip())}


def _refreshed(agent: dict) -> dict | None:
    """The row this agent should have today, or None when it has it.

    Two things an agent made before 2026-10-27 lacks: its face, and the IO
    pipe as its base with its model kept in meta.llm, so that @mentioning
    it in the main chat runs our loop (agent_llm). An agent on a pipe with
    no model at all is given the platform default: it could not run before,
    and now it can."""
    agent_id, name = str(agent.get("id") or ""), str(agent.get("name") or "")
    meta = dict(agent.get("meta") or {}) if isinstance(agent.get("meta"), dict) else {}
    base = agent.get("base_model_id")
    changed = False
    if not meta.get("profile_image_url"):
        meta["profile_image_url"] = agent_avatar.data_uri(agent_id, name or agent_id)
        changed = True
    if not agent_llm.is_callback(base):
        if isinstance(base, str) and base:
            meta["llm"] = base
        base = agent_llm.base_model()
        changed = True
    if not agent_llm.llm_of({"base_model_id": base, "meta": meta}):
        meta["llm"] = _default_model()
        changed = True
    if not changed:
        return None
    return {"id": agent_id, "name": name, "base_model_id": base,
            "meta": meta, "params": agent.get("params") or {},
            "access_grants": agent.get("access_grants") or [],
            "is_active": agent.get("is_active", True)}


async def refresh_agents(email: str) -> dict:
    """Bring every agent of this person up to date: a face, and the IO
    pipe as its base with the model in meta.llm. See _refreshed.

    Idempotent and best effort: an agent that cannot be updated is counted
    and left as it was. Rides on the seed call the agents page makes."""
    from routes_agent_chat import _agents_for
    agents = await _agents_for(email)
    todo = [(a, _refreshed(a)) for a in agents or [] if isinstance(a, dict)]
    todo = [(a, body) for a, body in todo if body is not None]
    if not todo:
        return {"updated": 0, "failed": 0}
    user_id = await _owui_user_id_for(email)
    if not user_id:
        return {"updated": 0, "failed": len(todo)}
    token = mint_owui_token(user_id, SEED_TOKEN_TTL_SECONDS,
                            session_stamp=await session_stamp_for(user_id))
    updated = failed = 0
    for agent, body in todo:
        try:
            status, _ = await _update_model(token, body["id"], body)
        except Exception:                                   # noqa: BLE001
            logger.warning("refresh: could not update %s", body["id"], exc_info=True)
            status = 0
        if status == 200:
            updated += 1
        else:
            failed += 1
    return {"updated": updated, "failed": failed}


#: The name the first backfill had (faces alone, 2026-10-27 morning).
give_faces = refresh_agents


@router.post("/refresh")
async def refresh(user: CurrentUser = Depends(current_user)) -> dict:
    """The backfill on request, for an operator or a script."""
    return await refresh_agents(user.email)
