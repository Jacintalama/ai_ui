import asyncio
import contextvars
"""One agent turn, run for the chat gateway.

The gateway holds the conversation and delivers the words. This holds the
tool loop, because the loop is where is_write_tool lives and that is the one
function deciding whether an agent may delete somebody's data. A second copy
of it in webhook-handler would be a second copy that can drift.

Deliberately internal only, and deliberately NOT part of routes_agents: that
router is mounted twice, bare and under /api/tasks, and the web mount is a
path an ordinary signed-in browser reaches. This one is mounted once.

The caller names the agent. It does not name the tools. tool_ids is the gate
on which native tools may execute (see execute_tool_call), so resolving it
here rather than accepting it is the difference between a permission and a
suggestion.
"""
import logging
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, HTTPException
from sse_starlette.sse import EventSourceResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text

import agent_access
import agent_attach
import agent_approvals
import agent_avatar
import agent_activity
import agent_brief
import agent_evidence
import agent_decider
import agent_escalation
import agent_graph
import agent_handoff
import agent_jev
import own_mcp
import own_mcp_store
import agent_llm
import agent_memory
import agent_progress
import agent_routing
import creation_names
import app_triage
import can_do
import connection_health
import main_assistant
import skill_fit
import agent_made
import made_files
import skill_offer
import agent_skills
import routes_prefs
from agent_runner import (CHANNEL_HTTP_TIMEOUT_SECONDS,
                          CHANNEL_MAX_TOOL_ITERATIONS,
                          CHAT_TOKEN_TTL_SECONDS, FREE_POOL_EXHAUSTED,
                          ROUTER_EXHAUSTED, _chat, _list_agents,
                          _owui_user_id_for, _post_chat)
from agent_tools import (ToolOutcome, arguments_of, called_tool_name, execute_tool_call,
                         tools_barred, tools_that_ran)
from db import session
from models import BotState
from owui_token import mint_owui_token, session_stamp_for
from routes_gateway import _require_internal

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agents")

#: A held conversation carries every tool result from its turn and lands in a
#: JSON column in the state store, so it is capped before it is handed back
#: for storage. Smaller than the loop's own excerpt cap because this one is
#: written to a row rather than passed along in memory.
PENDING_CONTENT_CHARS = 2000

#: A run that stopped to ask is neither finished nor still working. Recorded
#: as its own status so the card does not claim the agent is working until
#: agent_activity's stale window calls the run dead, waiting for a reply that
#: may never come.
STATUS_WAITING = "waiting"

#: The shape of an agent id this service mints, and the only shape the
#: turn marker will carry. See turns_marker.
_MARKER_ID_RE = re.compile(r"agent-[A-Za-z0-9_-]+")

#: A colleague's turn is shorter than a top-level one because somebody is
#: waiting mid-sentence for it, and agents run one at a time on this box.
COLLEAGUE_HTTP_TIMEOUT_SECONDS = max(30, CHANNEL_HTTP_TIMEOUT_SECONDS // 2)
COLLEAGUE_MAX_TOOL_ITERATIONS = max(1, CHANNEL_MAX_TOOL_ITERATIONS // 2)


class TurnIn(BaseModel):
    user_email: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    messages: list[dict]


class ResumeIn(BaseModel):
    user_email: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    conversation: list[dict]
    calls: list[dict]
    approved: bool


#: An agent must not reach the tool that runs agents. It is already inside a
#: turn, so calling it would start a round inside a round, and the person is
#: waiting on the outer one.
#: The agents already listed for the message being answered, set by
#: _turn_for around its turn so _resolve_agent_row reads them instead of
#: paging Open WebUI's model list a second time. A context variable rather
#: than a parameter: _run_turn is stood in for by tests and callers with
#: its own signature, and the listing is a fact about the request, not
#: about the turn.
#: What this conversation chose about approvals, read ONCE per request.
#:
#: A contextvar rather than another parameter on four call sites, one of
#: which is inside the loop that runs every named agent over one message:
#: threading it there would read the same row once per agent. _run_turn
#: takes an explicit value too, which wins, so a caller outside the chat
#: can still say.
_choice_for_turn: contextvars.ContextVar = contextvars.ContextVar(
    "chat_choice_for_turn", default=None)

_listing_for_turn: contextvars.ContextVar = contextvars.ContextVar(
    "agents_listed_for_this_message", default=None)

_TOOLS_AN_AGENT_MAY_NOT_HAVE = frozenset({"agents"})
#: The same tool by its title, because an admin names the id when pasting
#: it in: on the live box it is not "agents", and Mia asked to run
#: ask_agents on "hi team" (2026-10-28). agent_tools refuses the method by
#: name as well, whatever the row is called.
_TOOL_TITLES_AN_AGENT_MAY_NOT_HAVE = frozenset({"ask your agents"})

#: An agent limited to the tools somebody actually picked. Anything else,
#: including absent and including junk, means everything the owner can reach,
#: which is what every agent has always done.
TOOL_SCOPE_PICKED = agent_brief.TOOL_SCOPE_PICKED


async def _every_tool_for(user_email: str) -> list[str]:
    """Every tool this person can use, whatever any one agent was ticked for.

    An agent that cannot answer "which apps have I connected" guesses, and a
    guess about somebody's own account reads as a lie. The access level still
    decides what it may DO with any of them: this widens what it can reach,
    not what it may change without asking.

    Imported inside the function because routes_agents imports this module,
    and at module level that is a cycle.
    """
    try:
        from routes_agents import tools_for_email
        listed = await tools_for_email(user_email)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not list this person's tools", exc_info=True)
        return []
    items = listed.get("tools") if isinstance(listed, dict) else listed
    out = []
    for item in items if isinstance(items, list) else []:
        tool_id = item.get("id") if isinstance(item, dict) else item
        title = str(item.get("label") or "").strip().lower() if isinstance(item, dict) else ""
        if (isinstance(tool_id, str) and tool_id not in _TOOLS_AN_AGENT_MAY_NOT_HAVE
                and title not in _TOOL_TITLES_AN_AGENT_MAY_NOT_HAVE):
            out.append(tool_id)
    return out


#: Model ids that are pipes which call BACK into this service. An agent whose
#: base model is one of these cannot run at all.
#:
#: It loops: the pipe asks /agents/chat who should answer, that matches the
#: agent, and the agent runs again. The pipe's own route_only guard does not
#: help, because it only short-circuits when NO agent matches, and an agent
#: running itself always matches. Measured 2026-09-10: two agents on Auto
#: (Free) opened dozens of chats a second and restarted Open WebUI twice.
#:
#: Independently, neither pipe forwards `tools`, so an agent on one silently
#: loses every tool and skill it has. Either reason alone would be enough.
#:
#: To regenerate this list:
#:   select id from public.function
#:    where type='pipe' and content like '%/agents/chat%';
#: then map each pipe to its model id: pipe "io" registers model "io.io".
#: Kept in agent_llm since 2026-10-27, when an agent on a pipe became
#: able to run through meta.llm; this name stays for its readers.
CALLBACK_MODEL_IDS = agent_llm.CALLBACK_IDS

#: Said in place of an answer, and recognised in routes_agent_chat so it draws
#: as a failure carrying the fix rather than as something the agent said.
AGENT_ON_CALLBACK_MODEL = (
    "This agent is set to a model that cannot run an agent.")

#: Said when a message arrives for an agent id that is not one of this
#: person's agents: deleted since the chat was opened, or somebody else's.
NOT_YOUR_AGENT = ("That agent is not one of yours any more. Pick another "
                  "model, or make the agent again on the Agents page.")


async def _resolve_agent_row(user_email: str, agent_id: str,
                             listing: list[dict] | None = None
                             ) -> tuple[str, list[str], str | None, dict, list[dict]]:
    """(token, tool ids, access level, the agent row, every agent listed).

    Raises HTTPException rather than returning a sentinel: every caller here
    would have to re-raise anyway, and a sentinel that got ignored once would
    run a turn with no tools and look like a model problem.

    The row is returned as well as read because the tool loop needs it. A
    free-model agent's fallback pool and its no-reasoning payload are both
    decided from base_model_id and params, and this function was already the
    only place on the chat path that had them.

    The whole listing comes back for the same reason: the brief names the
    other assistants and their jobs, and this call has already paid for that
    list. A caller that fetched it again would page Open WebUI's model list
    twice for one Discord message, on a box where a turn already waits on
    that service's connection pool.
    """
    owner = await _owui_user_id_for(user_email)
    if not owner:
        raise HTTPException(status_code=404,
                            detail="no account for that user")
    token = mint_owui_token(owner, ttl_seconds=CHAT_TOKEN_TTL_SECONDS,
                            session_stamp=await session_stamp_for(owner))
    # `listing` is the agents the caller already fetched for this message
    # (/agents/chat lists them to route), so one message does not page Open
    # WebUI's model list twice. A caller with none, or one that may be
    # short, leaves it None and the list is read here as it always was.
    listing = listing or _listing_for_turn.get()
    if listing:
        agents, truncated = list(listing), False
    else:
        agents, truncated = await _list_agents(token)
    if main_assistant.is_assistant(agent_id):
        # The main chat's own assistant is not a row in Open WebUI. It may
        # reach everything this person can, and asks before it changes
        # anything; a turn narrows the tools to what Jev picked.
        return (token, await _every_tool_for(user_email),
                agent_access.MODE_ASK, main_assistant.agent(), agents)
    agent = next((a for a in agents
                  if isinstance(a, dict) and a.get("id") == agent_id), None)
    if agent is None:
        if truncated:
            # "Not in what we fetched" is not "does not exist". The listing
            # stopped early, so the agent may be on a page never reached.
            raise HTTPException(
                status_code=503,
                detail="could not check that agent just now")
        raise HTTPException(status_code=404, detail="no such agent")
    # Before anything is spent on the turn. Running it would not merely fail,
    # it would recurse until something upstream fell over.
    # Since 2026-10-27 an agent on a pipe runs when meta.llm names its
    # model (agent_llm): the runner posts that model, never the pipe. One
    # on a pipe with no model is the old loop, and is still refused here.
    if (agent_llm.is_callback(agent.get("base_model_id"))
            and not agent_llm.can_run(agent)):
        raise HTTPException(status_code=409,
                            detail=AGENT_ON_CALLBACK_MODEL)
    meta = agent.get("meta") if isinstance(agent.get("meta"), dict) else {}
    return (token, await tools_for_agent(user_email, meta),
            agent_access.level_of(meta), agent, agents)


async def _resolve_agent(user_email: str, agent_id: str) -> tuple[str, list[str], str | None]:
    """The three values every older caller reads. See _resolve_agent_row."""
    token, tools, level, _agent, _roster = await _resolve_agent_row(
        user_email, agent_id)
    return token, tools, level


async def tools_for_agent(user_email: str, meta: dict) -> list[str]:
    """Which tools this agent may use, from its own meta.

    Public and shared on purpose. It used to live inline in _resolve_agent,
    which meant it applied on the chat path and nowhere else, and
    agent_runner.run_agent read meta["toolIds"] verbatim instead. Measured
    2026-09-10: the same agent had twelve tools in chat and one on a
    schedule, and that one was the connected-apps umbrella with nothing
    behind it. So a scheduled agent could read nothing, wrote its report
    from nothing, and its card still said it could use every tool the owner
    had. Nothing in either file said the two surfaces disagreed.

    A schedule may still narrow what its agent may DO, through tool_mode and
    agent_access. That is a separate axis and deliberately still separate:
    what it may reach should not depend on which surface woke it.
    """
    own = meta.get("toolIds")
    own = [t for t in own if isinstance(t, str)] if isinstance(own, list) else []
    own = [t for t in own if t not in _TOOLS_AN_AGENT_MAY_NOT_HAVE]

    # A "picked" scope is no longer a limit (2026-10-28). Nobody ticks tools
    # now: each message carries what Jev picked for it (_auto_tools), and
    # a hand-ticked list saved before then would quietly keep an agent from
    # tools nobody can see it lacks any more.

    # Everything this person can reach, not only what this agent was ticked
    # for. Its own list stays in front so an explicitly granted tool is never
    # lost if the wider read comes back short.
    tools = list(own)
    for tool_id in await _every_tool_for(user_email):
        if tool_id not in tools:
            tools.append(tool_id)
    return tools


#: Kept on every agent turn whatever Jev picks: looking up its own skills,
#: saving a note, asking a colleague. A pick of "none" for "run the weekly
#: review" would otherwise leave an agent unable to read its own procedure.
AGENT_CORE_TOOLS = frozenset({"skills", "remember", "colleague"})

#: One pick per message. A room round runs every agent over the same words,
#: and each asking Jev again would pay for the same answer once per agent.
PICK_TTL_SECONDS = 120.0
_PICKS: dict[tuple, tuple[float, list[str] | None]] = {}


#: The connected-apps gateway: the tool group own MCP tools are reached by.
GATEWAY_TOOL = "server:mcp-proxy"
OWN_NOTES_SECONDS = 60.0
OWN_NOTES_PEOPLE = 500
#: email -> (when read, the note or None)
_OWN_NOTES: dict = {}


async def _tools_that_ran(methods, tool_ids) -> set | None:
    """Which of a turn's tools ran, from the native methods it called, for
    the line under the answer. None when the turn did not say (one held
    for approval) or the read failed: the line then names what was picked,
    as it did before. Never raises."""
    if methods is None:
        return None
    if not methods:
        return set()
    try:
        return await tools_that_ran(methods, tool_ids)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not tell which tools ran; the line names "
                       "what was picked", exc_info=True)
        return None


async def _own_labels(email: str, called) -> dict:
    """{slug: label} of this person's own servers, read only when a turn
    ran one of their tools. Never raises: the slug stands in."""
    if not any(str(n).startswith("own-") for n in called or []):
        return {}
    try:
        return {r["slug"]: r["label"] for r in await own_mcp_store.list_for(email)}
    except Exception:                                       # noqa: BLE001
        return {}


async def _own_notes(email: str, tools: list[str]) -> dict | None:
    """The gateway's note for a person with their own MCP servers: the usual
    note plus a line naming their servers and tools (own_mcp.jev_note).
    None for everybody else, so their question to Jev is unchanged byte for
    byte. Never raises: a store failure means the usual note."""
    if GATEWAY_TOOL not in (tools or []):
        return None
    now = time.monotonic()
    held = _OWN_NOTES.get(email)
    if held is not None and now - held[0] < OWN_NOTES_SECONDS:
        return held[1]
    try:
        rows = await own_mcp_store.list_for(email)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read own MCP servers for the tool pick",
                       exc_info=True)
        rows = []
    extra = own_mcp.jev_note(rows)
    notes = ({GATEWAY_TOOL: agent_jev.TOOL_NOTES[GATEWAY_TOOL] + extra}
             if extra else None)
    # Asked on every message, so held for a minute: a server added or
    # removed reaches Jev within that.
    _OWN_NOTES[email] = (now, notes)
    while len(_OWN_NOTES) > OWN_NOTES_PEOPLE:
        _OWN_NOTES.pop(next(iter(_OWN_NOTES)))
    return notes


async def _auto_tools(user_email: str, text: str,
                      tools: list[str]) -> list[str]:
    """The tools an agent gets for this message: what Jev is sure it needs,
    plus AGENT_CORE_TOOLS, in the order given. Every tool when Jev could
    not be asked, so an agent never does worse than before there was a pick.
    Never raises."""
    text = (text or "").strip()
    if not tools or not text:
        return list(tools)
    key = (user_email, text, tuple(tools))
    now = time.monotonic()
    hit = _PICKS.get(key)
    if hit is not None and now - hit[0] < PICK_TTL_SECONDS:
        picked = hit[1]
    else:
        try:
            notes = await _own_notes(user_email, tools)
            # Only handed over when there is one, so the call is exactly
            # what it was for everyone without their own servers.
            picked = await (agent_jev.pick_tools(user_email, text, tools,
                                                 notes=notes) if notes
                            else agent_jev.pick_tools(user_email, text, tools))
        except Exception:                                   # noqa: BLE001
            logger.warning("tool pick failed", exc_info=True)
            picked = None
        for k in [k for k, v in _PICKS.items()
                  if now - v[0] >= PICK_TTL_SECONDS]:
            _PICKS.pop(k, None)
        _PICKS[key] = (now, picked)
    if picked is None:
        return list(tools)
    keep = set(picked) | AGENT_CORE_TOOLS
    return [t for t in tools if t in keep]


def _last_user_text(messages: list[dict]) -> str:
    """What the person actually typed this turn, for the reflection.

    The last user message rather than the first or the whole list: by the
    time a turn reaches here the messages carry the identity line, the
    recall block and the earlier turns of the conversation, and reflecting
    on all of that would write down again what was settled days ago.

    One implementation, in agent_routing, because this had the same blind
    spot the ladder had: a turn with something attached arrives as a list of
    parts, and both read "" from it. The agent would then reflect on nothing
    for every message the person attached a file to.
    """
    return agent_routing.last_user_text(messages or [])


def _trim_for_storage(conversation: list[dict]) -> list[dict]:
    """Cap what goes into the state store, without dropping any message.

    Dropping a message would break the turn: every tool_call in the assistant
    message needs a matching tool message before the next completion. So the
    contents shrink and the shape stays.
    """
    out = []
    for msg in conversation:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            # A message with a picture in it. The picture is up to five MB
            # of base64 and the description is in the words, so the words
            # are what is kept (2026-10-29).
            msg = agent_attach.words_only([msg])[0]
            content = msg["content"]
        if isinstance(content, str) and len(content) > PENDING_CONTENT_CHARS:
            msg = dict(msg)
            msg["content"] = (content[:PENDING_CONTENT_CHARS]
                              + "\n\n[shortened]")
        out.append(msg)
    return out


def _pending_payload(user_email: str, agent_id: str,
                     err: agent_access.ApprovalRequired, evidence=None) -> dict:
    return {"pending": {
        "agent_id": agent_id,
        # Carried so the resume can check the person answering is the person
        # who was asked: the gateway's state key is per chat, not per person.
        "user_email": user_email,
        "calls": err.calls,
        "conversation": _trim_for_storage(err.conversation),
        **({"evidence_request": evidence.pending()} if evidence else {}),
    }}


def _source_for(surface: str) -> str:
    """What to record as the reason this run exists.

    Pulled out of the start_run call so it can be tested without running a
    turn, which needs a database and a model (the repo's testing-seams
    pattern). The order is the point of it, most specific first:

    Colleague before anything else, because a handoff inside a meeting is
    still a handoff, and "who asked this agent" is the more specific fact.
    A job step next: it is why this run exists, more specifically than the
    meeting it may sit in. Then the meeting. Then the main chat, because a
    meeting called FROM the main chat is still a meeting.

    Channel is last and is a fallback, and that is what hid the main chat:
    its turns were written as "channel", the same value Discord uses, so
    the busiest surface on the platform was the one with no measurements.
    """
    if surface == agent_access.SURFACE_COLLEAGUE:
        return agent_activity.SOURCE_COLLEAGUE
    if surface == agent_access.SURFACE_AUTOMATION:
        return agent_activity.SOURCE_AUTOMATION
    if agent_activity.in_job_step():
        return agent_activity.SOURCE_JOB
    if agent_activity.in_meeting():
        return agent_activity.SOURCE_MEETING
    if agent_activity.in_main_chat():
        return agent_activity.SOURCE_CHAT
    return agent_activity.SOURCE_CHANNEL


async def _run_turn(user_email: str, agent_id: str, messages: list[dict],
                    brief: bool = False,
                    surface: str = agent_access.SURFACE_CHANNEL,
                    parent_run_id: str | None = None,
                    tool_ids: list[str] | None = None,
                    chat_choice: str | None = None) -> dict:
    """Run one turn as this user's agent, tools and all.

    Split out of the endpoint so /agents/chat can reuse it without going back
    out over HTTP to ourselves. Returns the same two shapes the endpoint does.

    `brief` is for callers that have not built one. _turn_for builds its own
    and passes it in front of the history, because it runs several agents
    over one message and reads the account once for all of them. The bot
    gateway has no such round, and the row and roster a brief needs are
    resolved here anyway, so asking for it here is what stops that endpoint
    fetching the same listing a second time.

    `surface` is where this turn is running, which decides what its tools
    may do. A handoff passes SURFACE_COLLEAGUE, which narrows `ask` to read
    only: the owner is in a conversation with the agent that ASKED, so a
    prompt raised here would ask them about a conversation they are not in.

    `parent_run_id` is the run that asked for this one, so the office can
    say who is helping whom as a fact rather than an animation.

    `tool_ids` replaces the resolved tools for this turn: the main chat's
    assistant gets only what Jev picked for the message (main_assistant).
    An empty list is no tools at all; None keeps the resolved list.
    """
    token, tools, level, agent, roster = await _resolve_agent_row(
        user_email, agent_id)
    evidence = (await agent_evidence.for_turn(user_email, agent_id)
                if surface == agent_access.SURFACE_CHANNEL and not tools_barred() else None)
    if evidence is not None:
        evidence.read_user_input(messages)
    # Who is asking. The room says so through agent_escalation.asking,
    # because only it can tell the person's words from its own PASS
    # instruction; every other chat surface hands this the person's own
    # messages, so the last user message is what they typed.
    intent = (agent_escalation.current_intent()
              or agent_escalation.Intent(person_text=_last_user_text(messages)))
    if tool_ids is not None:
        tools = list(tool_ids)
    else:
        # Nobody picks an agent's tools: Jev does, per message (2026-10-28).
        # A colleague is picked for the question it was asked, not for the
        # person's words to the agent that asked it.
        tools = await _auto_tools(
            user_email,
            (_last_user_text(messages)
             if surface == agent_access.SURFACE_COLLEAGUE
             else intent.person_text),
            tools)
    if brief:
        made = await _brief_for(user_email, agent, roster, messages)
        messages = [made] + messages
    # What this conversation chose about approvals, if anything. An
    # explicit value wins; otherwise the one the request read once.
    chat_choice = (chat_choice if chat_choice is not None
                   else _choice_for_turn.get())
    #
    # `ceiling` is the agent's own level, EXCEPT for the main chat's own
    # assistant, which has none: main_assistant.agent() writes
    # meta.access = MODE_ASK in code, and MODE_ASK and LEVEL_ASK are both
    # the string "ask", so the level alone cannot tell a default from a
    # choice somebody made. The id can. Everything else keeps its ceiling,
    # which is the rule this module exists for: a menu in a chat window
    # does not overrule a level its owner set.
    ceiling = (None if (agent or {}).get("id") == main_assistant.ASSISTANT_ID
               else level)
    mode = agent_access.with_chat_choice(
        agent_access.effective_mode(level, None, surface),
        chat_choice, ceiling)

    run_id = await agent_activity.start_run(
        agent_id, user_email, _source_for(surface),
        parent_run_id=parent_run_id)
    usage = agent_escalation.TurnUsage(run_id=run_id)
    outcome = "failed"
    # Sets this turn's run on every turn, nested included, and opens the
    # handoff budget only when none is open, so a colleague's turn spends
    # its caller's budget rather than getting a fresh one of its own.
    async with agent_handoff.began(run_id):
        try:
            answer, notes = await _chat(
                token=token, model=agent_id, messages=messages,
                agent=agent,
                tool_ids=tools or None, user_email=user_email,
                tool_mode=mode,
                use_rules=agent_access.rules_apply(chat_choice),
                refusal_reason=agent_access.refusal_reason(
                    level, None, surface),
                max_iterations=(COLLEAGUE_MAX_TOOL_ITERATIONS
                                if surface == agent_access.SURFACE_COLLEAGUE
                                else CHANNEL_MAX_TOOL_ITERATIONS),
                timeout=(COLLEAGUE_HTTP_TIMEOUT_SECONDS
                         if surface == agent_access.SURFACE_COLLEAGUE
                         else CHANNEL_HTTP_TIMEOUT_SECONDS),
                intent=intent, usage=usage, **({"evidence": evidence} if evidence else {}))
            outcome = "completed"
            if not answer and notes:
                # The loop writes a note when it stops at the iteration cap or
                # refuses a write, and this path used to throw it away and
                # return an empty string. An empty bubble tells the person
                # nothing and reads as the agent ignoring them; the note says
                # what happened. The schedule path has always done this; the
                # chat path did not, which only surfaced once agents used
                # enough rounds to hit the cap by looking a skill up first.
                answer = "\n".join(notes)
                notes = []
            # The subconscious: after a real answer, one detached completion
            # writes down what was settled. Fire and forget, never awaited
            # here.
            # Not on a turn with no tools (teach.py): those words are a
            # stranger's email, and must not become what an agent remembers.
            private = bool(evidence and (evidence.private_answer or evidence.bound_action))
            if not tools_barred() and not private:
                agent_memory.schedule_reflection(
                    user_email, agent, token, _last_user_text(messages), answer)
            return {"answer": answer, "notes": notes,
                    **({"private_sources": True} if private else {}),
                    "used": list(usage.called), "ran": list(usage.ran)}
        except agent_access.ApprovalRequired as err:
            outcome = STATUS_WAITING
            return _pending_payload(user_email, agent_id, err, evidence)
        finally:
            await agent_activity.finish_run(run_id, outcome, usage=usage)


@router.post("/turn")
async def turn(body: TurnIn,
               x_internal_secret: str = Header(default="")) -> dict:
    """Run one turn as this user's agent, tools and all."""
    _require_internal(x_internal_secret)
    # Discord, Slack and Telegram arrive here, not through _turn_for, so the
    # brief has to be built on this path too. It used to be the recall block
    # alone, on the grounds that this endpoint has neither the agent row nor
    # the other agents' names: _run_turn resolves both to run the turn at
    # all, so asking it for a brief costs nothing, and doing without one left
    # every bot turn with no skills, no account context and no idea what its
    # own job was.
    out = await _run_turn(body.user_email, body.agent_id,
                          list(body.messages), brief=True)
    # `used` and `ran` are for the main chat's line under an answer; the
    # bots' answer keeps the shape it always had.
    if isinstance(out, dict):
        out.pop("used", None)
        out.pop("ran", None)
    return out


#: Fed back as the tool result when the owner said no, so the agent can say
#: what happened in its own words instead of going quiet.
REFUSED_BY_OWNER = "Refused: the owner did not approve this action"

#: Levels that may still act when a held turn is picked back up. `ask` is
#: here because that is the level the question was asked under; `all` because
#: an agent moved up in the meantime is more permitted, not less.
_RESUMABLE = frozenset({agent_access.MODE_ASK, agent_access.MODE_FULL})


async def _resume_turn(user_email: str, agent_id: str, conversation: list[dict],
                       calls: list[dict], approved: bool) -> dict:
    """Continue a turn that stopped to ask.

    Split out of the route so callers inside this process (the agent chat
    panel) can resume without an HTTP hop and without holding the internal
    secret, the same way the Fusion page calls fusion_engine directly.

    The access level is READ AGAIN here rather than trusted from when the
    question was asked. Between the two there is a window in which the agent
    can be edited or deleted, and somebody who has second thoughts and turns
    an agent down to read only has turned it down.
    """
    token, tools, level, agent, _roster = await _resolve_agent_row(
        user_email, agent_id)
    mode = agent_access.effective_mode(level, None, agent_access.SURFACE_CHANNEL)
    if mode not in _RESUMABLE:
        return {"answer": "This agent is set to read only now, so I did not "
                          "run that.", "notes": []}

    convo = list(conversation)
    evidence = await agent_evidence.for_turn(user_email, agent_id)
    if evidence:
        evidence.read_user_input(convo)
    # Check the whole batch before doing any work. A newly published
    # correction invalidates the old approval even if its original passage
    # still exists. Running a new planner here could silently retry a write.
    if approved and any(isinstance(c, dict) and "_knowledge_bindings" in c and
                        (not evidence or not evidence.current_bindings(c["_knowledge_bindings"]))
                        for c in calls):
        answer = ("I couldn't verify the same Knowledge sources used for this approval. "
                  "I did not run the pending actions. Ask again to review the current values.")
        if evidence and evidence.unavailable:
            answer = agent_evidence.LOOKUP_FAILED + " " + answer
        return {"answer": answer, "notes": []}
    for call in calls:
        call = call if isinstance(call, dict) else {}
        fn = call.get("function")
        fn = fn if isinstance(fn, dict) else {}
        raw_name = fn.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        receipt = ToolOutcome() if evidence else None
        bindings = call.get("_knowledge_bindings")
        if bindings and evidence:
            evidence.bound_action = True
        if approved:
            # tools, not anything the caller sent: same rule as the turn
            # endpoint, and the reason execute_tool_call takes this argument.
            # agent_id goes with it so a tool that acts as the agent still
            # knows which agent this is on the resumed half of the turn.
            result = await execute_tool_call(call, user_email, tools or None,
                                             agent_id, **({"outcome": receipt} if receipt else {}))
        else:
            result = (REFUSED_BY_OWNER + ", so " + (name or "that tool")
                      + " was not run.")
        if evidence:
            label = called_tool_name(name, arguments_of(call)) or name
            evidence.record(label, receipt.status if approved else "refused", result)
        # Every tool_call in the held assistant message needs a matching tool
        # message before the next completion, approved or not.
        planner_result = ("The requested operation returned status: " + receipt.status
                          if bindings and receipt and approved else result)
        convo.append({"role": "tool", "tool_call_id": call.get("id"),
                      "name": name, "content": planner_result})

    run_id = await agent_activity.start_run(
        agent_id, user_email, agent_activity.SOURCE_CHANNEL)
    # An approval is the same job carrying on, so it stays on whichever
    # model this agent was on for this person, for as long as that lasts.
    usage = agent_escalation.TurnUsage(run_id=run_id)
    outcome = "failed"
    # Sets this turn's run on every turn and opens the handoff budget
    # only when none is open. A resumed turn runs a full tool
    # loop of its own (ask_colleague included), so it has to open this
    # itself the same way _run_turn does, or a colleague asked from a
    # resumed turn would get no parent_run_id and spend()/spent() would
    # stay no-ops here, leaving the MAX_PER_TURN arm of refusal() unable
    # to fire on this path.
    async with agent_handoff.began(run_id):
        try:
            answer, notes = await _chat(
                token=token, model=agent_id, messages=convo,
                agent=agent,
                tool_ids=tools or None, user_email=user_email,
                tool_mode=mode,
                refusal_reason=agent_access.refusal_reason(
                    level, None, agent_access.SURFACE_CHANNEL),
                max_iterations=CHANNEL_MAX_TOOL_ITERATIONS,
                timeout=CHANNEL_HTTP_TIMEOUT_SECONDS,
                intent=agent_escalation.Intent(follow_up=True), usage=usage,
                **({"evidence": evidence} if evidence else {}))
            outcome = "completed"
            if not answer and notes:
                # The loop writes a note when it stops at the iteration cap or
                # refuses a write, and this path used to throw it away and return
                # an empty string. An empty bubble tells the person nothing and
                # reads as the agent ignoring them; the note says what happened.
                # The schedule path has always done this; the chat path did not,
                # which only surfaced once agents used enough rounds to hit the
                # cap by looking a skill up first.
                answer = "\n".join(notes)
                notes = []
            # This path returns straight to the approval handler without passing
            # through _turn_for, and it is where "Done, I added the page" style
            # replies come from, so it scrubs the same way.
            return {"answer": answer if evidence else agent_routing.scrub_long_dashes(answer),
                    **({"private_sources": True}
                       if evidence and (evidence.private_answer or evidence.bound_action) else {}),
                    "notes": notes}
        except agent_access.ApprovalRequired as err:
            outcome = STATUS_WAITING
            return _pending_payload(user_email, agent_id, err, evidence)
        finally:
            await agent_activity.finish_run(run_id, outcome, usage=usage)


@router.post("/turn/resume")
async def resume(body: ResumeIn,
                 x_internal_secret: str = Header(default="")) -> dict:
    """Continue a turn that stopped to ask. Internal only.

    The work is in _resume_turn so in-process callers can reach it without
    holding the internal secret.
    """
    _require_internal(x_internal_secret)
    return await _resume_turn(user_email=body.user_email,
                              agent_id=body.agent_id,
                              conversation=body.conversation,
                              calls=body.calls, approved=body.approved)


#: A woken agent stays awake for a week of chatting unless released. Long
#: because a pin is a preference, not a lock. Five minutes of quiet, refreshed
#: on every reply the agent gives: long enough that a person reading and
#: typing a follow up never loses their agent, short enough that walking
#: away and coming back does not hand a new topic to an agent nobody named.
#: Ralph asked for exactly this on 2026-09-04, after a pinned agent kept
#: answering a conversation it was no longer part of.
PIN_TTL_SECONDS = 60 * 5


class ChatIn(BaseModel):
    user_email: str = Field(min_length=1)
    chat_id: str = Field(min_length=1)
    messages: list[dict]
    #: A caller that has its own way of answering when no agent is involved
    #: sets this, and gets an empty turn list back instead of IO's answer.
    #: The Auto (Free) pipe needs it: IO answers for itself THROUGH that
    #: pipe, so without this flag Auto asking here would recurse into
    #: itself. With it, Auto asks "is anyone named or awake", renders them
    #: if so, and otherwise carries on to its free model as before.
    route_only: bool = False
    #: The web page takes turns: the pipe shows the first agent's reply and
    #: the page fetches each further agent itself, so they arrive one after
    #: another as separate messages. With this set, only the first matched
    #: agent runs here and the rest come back as `queue`. Discord and
    #: Telegram send one message per turn already and never set it.
    first_only: bool = False
    #: The agent this message is for, decided by the caller: the IO pipe
    #: sets it when Open WebUI sent the message to an agent's own model
    #: (@Ada in the main chat, 2026-10-27). That agent answers, whatever
    #: the words say: no name matching, no release, no Jev. An id that is
    #: not one of this person's agents is answered with a sentence saying so.
    agent_id: str | None = None


def _pin_key(chat_id: str, user_email: str) -> str:
    """state_key is the primary key, so the pin must be scoped per PERSON,
    not just per chat_id. Two real values collapse chat_id across everybody
    on the box: the pipe's own "web" default for a caller with no chat
    metadata, and "local", which open-webui-functions/langfuse_filter.py
    already special-cases for temporary chats. Without the email, one
    person naming an agent in a temporary chat would answer a different
    person's temporary chat with it, and one person's stale-pin cleanup
    would delete another person's live pin.
    """
    return "agentpin:web:%s:%s" % (user_email, chat_id)


async def _read_pin(key: str) -> str | None:
    """The pinned agent id for this chat, or None. Never raises.

    Fails open the way the channel pin does: a state outage must not stop
    somebody chatting, and the cost of a missed pin is that they say the name
    again.
    """
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
        if row is None:
            return None
        if row.expires_at is not None and row.expires_at < datetime.now(timezone.utc):
            return None
        value = row.value
        return value.get("agent_id") if isinstance(value, dict) else None
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the agent pin", exc_info=True)
        return None


async def _write_pin(key: str, agent_id: str) -> None:
    """Remember which agent is awake. Never raises."""
    expires = datetime.now(timezone.utc) + timedelta(seconds=PIN_TTL_SECONDS)
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row:
                row.value = {"agent_id": agent_id}
                row.updated_at = datetime.now(timezone.utc)
                row.expires_at = expires
            else:
                s.add(BotState(state_key=key, value={"agent_id": agent_id},
                               updated_at=datetime.now(timezone.utc),
                               expires_at=expires))
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not write the agent pin", exc_info=True)


def _choice_key(chat_id: str, user_email: str) -> str:
    """Scoped per PERSON as well as per chat, for the same reason the pin
    is: two real chat_id values ("web" and "local") collapse across
    everybody on the box, and without the email one person's choice would
    govern another person's chat."""
    return "chatmode:web:%s:%s" % (user_email, chat_id)


async def _read_choice(key: str) -> str | None:
    """What this chat chose about approvals, or None. Never raises.

    No expiry, unlike the pin. A pin is "who is awake right now" and goes
    stale in minutes; this is a preference the person set deliberately and
    would be surprised to find reset.

    Fails toward None, which is today's behaviour, never toward the widest
    option: a state outage must not quietly stop a chat asking.
    """
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
        if row is None or not isinstance(row.value, dict):
            return None
        return agent_access._chosen(row.value.get("choice"))
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the chat's approval choice",
                       exc_info=True)
        return None


async def _write_choice(key: str, choice: str) -> None:
    """Remember it. Never raises."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            now = datetime.now(timezone.utc)
            if row:
                row.value = {"choice": choice}
                row.updated_at = now
                row.expires_at = None
            else:
                s.add(BotState(state_key=key, value={"choice": choice},
                               updated_at=now, expires_at=None))
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not write the chat's approval choice",
                       exc_info=True)


async def _clear_choice(key: str) -> None:
    """Back to no choice at all, which is the default behaviour. Never
    raises."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row is not None:
                await s.delete(row)
                await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not clear the chat's approval choice",
                       exc_info=True)


#: Seam, so a turn can be driven without a database.
_choice_seam = _read_choice


#: Open WebUI's composer menu writes the person's pick onto the CHAT, in
#: `params.tool_approval_mode` (Chat.svelte, handleToolApprovalModeChange
#: -> updateChatById). public."chat" is its own table and has no model
#: here, which is why this is SQL; routes_knowledge_graph reads the same
#: table the same way.
_COMPOSER_MODE_SQL = text(
    "SELECT chat->'params'->>'tool_approval_mode' AS mode "
    'FROM public."chat" WHERE id = :chat_id')


async def _read_composer_choice(chat_id: str) -> str | None:
    """What this chat picked in Open WebUI's own composer menu, as one of
    our choices, or None when nobody has picked. Never raises.

    Read from the chat row rather than from the turn's metadata on
    purpose. The metadata carries `full` whenever the platform has
    nothing to say, so taking it at face value would have stopped every
    main chat asking the moment this deployed. See
    agent_access.choice_from_approval_mode.

    Fails toward None, which is today's behaviour, never toward the
    widest option: a database that will not answer must not quietly stop
    a chat asking.
    """
    try:
        async with session() as s:
            mode = (await s.execute(
                _COMPOSER_MODE_SQL, {"chat_id": chat_id})).scalar_one_or_none()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the composer's approval mode",
                       exc_info=True)
        return None
    return agent_access.choice_from_approval_mode(mode)


#: Seam, as above.
_composer_seam = _read_composer_choice


#: The same menu writes the pick onto the PERSON as well as onto the chat
#: (Chat.svelte's handleToolApprovalModeChange calls updateUserSettings
#: right after updateChatById), and `settings` is a JSON column on Open
#: WebUI's own user table.
_ACCOUNT_MODE_SQL = text(
    "SELECT settings->'ui'->'params'->>'tool_approval_mode' AS mode "
    'FROM public."user" WHERE email = :email')


async def _read_account_choice(user_email: str | None) -> str | None:
    """What this person picked for themselves, or None. Never raises.

    Why this exists, found 2026-11-10: `InputMenu.svelte` declares
    `export let toolApprovalMode = 'full'` and Chat.svelte resolves it to
    `full` unless something says `ask`, so the menu reads "Full access"
    the moment the feature is on, while only a CLICK ever writes the chat
    row. Ralph's account said `full` and his chat row said nothing, so the
    control on his screen said one thing and the platform did another. The
    module this feeds calls that class of thing a bug in its own
    docstring, and it is the same bug read from the other side.

    Deliberately NOT a platform default. It answers for one address, from
    a value that person's own click wrote, so somebody who has never
    touched the menu is still asked. The turn's metadata stays unread,
    for the reason `_read_composer_choice` gives.

    Fails toward None, like the chat row: a database that will not answer
    must never be the reason a chat stops asking.
    """
    if not user_email:
        return None
    try:
        async with session() as s:
            mode = (await s.execute(
                _ACCOUNT_MODE_SQL, {"email": user_email})).scalar_one_or_none()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the account's approval mode",
                       exc_info=True)
        return None
    return agent_access.choice_from_approval_mode(mode)


#: Seam, as above.
_account_seam = _read_account_choice


async def _choice_for(body: "ChatIn") -> str | None:
    """How much this chat asks before it acts.

    The composer's menu first, because it is the control the person can
    SEE: a visible control that an invisible one overrules is a bug, not
    a preference. Our own route answers when the composer has nothing to
    say, which is how `manual` stays reachable at all, their menu having
    only two items, and how a surface that has no composer keeps a
    choice.

    The person's own account setting answers last, and only when neither
    of those has anything to say. That order is the point: a pick made in
    THIS chat, by either control, is specific to this chat and must beat a
    default that applies to all of them. It is read at all because the
    composer shows the account value while only a click writes the chat
    row, so without this the menu says "Full access" and the platform
    asks anyway.

    One function because BOTH chat routes need it, and the alternative is
    what this codebase has done twice before: the same decision written
    in two places, where fixing one leaves the other open. It was already
    that way for a day: the streamed route, which is the one the main
    chat actually calls, read no choice at all.
    """
    return (await _composer_seam(body.chat_id)
            or await _choice_seam(_choice_key(body.chat_id,
                                              body.user_email))
            or await _account_seam(body.user_email))


async def _clear_pin(key: str) -> None:
    """Send the agent back to sleep. Never raises."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row:
                await s.delete(row)
                await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not clear the agent pin", exc_info=True)


#: _list_agents returns every workspace model this person owns, agents and
#: plain derived models alike. Every other consumer of that same listing
#: filters on this prefix (webhook-handler/gateway/agent_router.py,
#: static/cron.html), and this one must too, for two reasons: a non-agent
#: model getting matched and woken as though it were an agent, and this
#: branch's own pipe registering a model whose id is "io" - unfiltered, a
#: message that merely mentions "socket.io" could match it and _chat(model=
#: "io") would re-enter the pipe and recurse until timeout.
AGENT_PREFIX = "agent-"


#: How long a question the main chat asked stays answerable. Longer than a
#: pin: somebody may read the question, check something and come back.
PENDING_TTL_SECONDS = 60 * 30


def _pending_key(pin_key: str) -> str:
    """The held call for one chat sits beside its pin, per person too."""
    return pin_key.replace("agentpin:", "agentpending:", 1)


async def _read_pending(key: str) -> dict | None:
    """The call this chat is waiting on a yes or no for, or None. Never
    raises: a state outage costs the person one re-ask, nothing more."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
        if row is None:
            return None
        if row.expires_at is not None and row.expires_at < datetime.now(timezone.utc):
            return None
        return row.value if isinstance(row.value, dict) else None
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the held approval", exc_info=True)
        return None


async def _write_pending(key: str, pending: dict) -> None:
    """Hold a turn's question until the next message. Never raises."""
    expires = datetime.now(timezone.utc) + timedelta(seconds=PENDING_TTL_SECONDS)
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row:
                row.value = pending
                row.updated_at = datetime.now(timezone.utc)
                row.expires_at = expires
            else:
                s.add(BotState(state_key=key, value=pending,
                               updated_at=datetime.now(timezone.utc),
                               expires_at=expires))
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not hold the approval", exc_info=True)


async def _clear_pending(key: str) -> None:
    """Forget a held question. Never raises."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row:
                await s.delete(row)
                await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not clear the held approval", exc_info=True)


def own_agents(rows: "list | None", owner_id: str) -> list[dict]:
    """The rows of an Open WebUI model listing that are this person's agents.

    Two filters, and both matter.

    The PREFIX is why this function exists at all; see AGENT_PREFIX above.

    The OWNER is the one that was missing. For an admin, /api/v1/models/list
    carries every user's agents whatever their grants, so a name matched
    against that listing could reach somebody else's agent. It always could,
    but it took the admin typing the name; now the name can arrive inside text
    an agent read somewhere, which is exactly the case agent_access's
    docstring says the levels exist to protect against. The colleague still
    runs as the admin's own email, so what leaks is another person's persona
    and its answer rather than their account, and it is worth closing before
    untrusted text can reach it.

    `user_id` is the field because `/api/v1/models/list` is the only listing
    that still carries it on the row, which is why every surface needing
    ownership reads that endpoint: static/agents.html filters
    `m.user_id === state.me` for the same reason and with the same comparison.

    Compared strictly. A row with no `user_id` is a row whose owner we do not
    know, and treating unknown as "yours" is how this hole was dug.
    """
    return [a for a in rows or [] if isinstance(a, dict)
            and isinstance(a.get("id"), str)
            and a["id"].startswith(AGENT_PREFIX)
            and a.get("user_id") == owner_id]


async def _agents_for(user_email: str) -> list[dict]:
    """This person's own agents, or an empty list.

    Empty on ANY doubt, including a listing that was cut short: matching a
    name against a partial list could wake a different agent whose name
    happens to be similar, and waking the wrong agent is worse than waking
    none.
    """
    try:
        owner = await _owui_user_id_for(user_email)
        if not owner:
            return []
        token = mint_owui_token(owner, ttl_seconds=CHAT_TOKEN_TTL_SECONDS,
                                session_stamp=await session_stamp_for(owner))
        agents, truncated = await _list_agents(token)
        if truncated:
            return []
        return own_agents(agents, owner)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not list agents for routing", exc_info=True)
        return []


#: What IO answers with when no agent was named. Read from the environment so
#: it can be changed without editing this file, and defaulting to the model the
#: channel gateway already uses so the assistant sounds the same in both places.
#: Must stay "auto_router.auto" to match webhook-handler/config.py's default
#: and the compose fallback for this service's own GATEWAY_MODEL var:
#: "gpt-4o-mini" is not a model id on this platform, so that fallback firing
#: would fail every base-model turn.
IO_BASE_MODEL = os.environ.get("GATEWAY_MODEL", "auto_router.auto")

IO_DOWN = ("I could not reach the model just now. Try again in a moment.")

#: Said when somebody releases the agent they were talking to. A fixed
#: sentence rather than a model call: they asked for something specific and
#: cheap, and spending a completion to say "ok" is waste.
RELEASED = "Back to normal. I will answer from here."

#: Shown when a turn's answer came back empty.
EMPTY_TURN = "There was nothing to answer."


#: One argument value in an approval question: enough to recognise a
#: recipient or a subject, not enough for a message body to bury the question.
MAX_ARG_CHARS = 120
MAX_ARGS_SHOWN = 5


#: How much of a description a plain question shows: all of a normal one,
#: while a pasted essay still cannot bury the question under it.
MAX_PLAIN_CHARS = 600
REPLY_YES_OR_NO = "Reply yes to let it, or no to skip."


def _plain_question(agent_name: str, calls) -> str | None:
    """Starting a build or a video, or making an automation, asked in plain
    words, or None.

    The first two spend money and are what most people are asked first, and
    their raw form read "create_app / description: Tip calculator ... number
    of people to s". Only ever one call, because a sentence about one of two
    would hide the other, and every word past the opening comes from the
    call's own arguments, so it cannot describe something else.
    """
    if not isinstance(calls, list) or len(calls) != 1:
        return None
    call = calls[0] if isinstance(calls[0], dict) else {}
    fn = call.get("function")
    fn = fn if isinstance(fn, dict) else {}
    raw = fn.get("arguments")
    try:
        args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except (ValueError, TypeError):
        return None
    if not isinstance(args, dict):
        return None

    def said(key: str) -> str:
        return " ".join(str(args.get(key) or "").split())[:MAX_PLAIN_CHARS]

    tool = fn.get("name")
    if tool == "create_app" and said("description"):
        opening = ("%s wants to build this app." % agent_name) if agent_name             else "Build this app?"
        details = [said("name"), said("description")]
    elif tool == "make_video" and said("url"):
        opening = (("%s wants to make a video of %s." % (agent_name, said("url")))
                   if agent_name else "Make a video of %s?" % said("url"))
        details = [said("title"), said("description")]
    elif tool == "create_automation" and said("instructions"):
        # Seven arguments, and the list below stops at MAX_ARGS_SHOWN, which
        # could hide the one that says what it watches (2026-12-07).
        opening = (("%s wants to make this automation." % agent_name)
                   if agent_name else "Make this automation?")
        trigger = said("trigger").lower() or "webhook"
        if trigger == "email":
            starts = "an email matching %s arrives" % (said("watch") or "(nothing given)")
        elif trigger == "trello":
            starts = "a card arrives or changes on the Trello list %s%s" % (
                said("watch") or "(none given)",
                (" on " + said("board")) if said("board") else "")
        elif trigger == "webhook":
            starts = "something posts to its own URL"
        else:
            starts = trigger
        to = said("deliver_to").lower() or "chat"
        details = ["Name: " + said("name"), "Starts when: " + starts,
                   "Agent: " + said("agent"), "Does: " + said("instructions"),
                   "Answer goes to: " + {
                       "chat": "the agent's chat", "discord": "your Discord thread",
                       "none": "whoever calls the URL"}.get(to, to)]
    elif tool == "create_automation_from_my_reply":
        opening = (("%s wants to learn from a reply you sent." % agent_name)
                   if agent_name else "Learn from a reply you sent?")
        details = ["Answer: " + (said("about") or "emails like it"),
                   ("The way you answered: " + said("who")) if said("who") else "",
                   "Emails matching: " + (said("watch") or "(nothing given)"),
                   "Each reply is saved as a draft in your Gmail. It never sends."]
    else:
        return None
    lines = [opening, ""] + [d for d in details if d]
    if lines[-1]:
        lines.append("")
    lines.append(REPLY_YES_OR_NO)
    return "\n".join(lines)


def approval_question(agent_name: str, calls) -> str:
    """What the agent wants to do, in its own terms: the tool's name and
    arguments, not a phrase written per tool, which would be wrong somewhere
    and be wrong exactly where somebody approves the wrong thing. The IO
    pipe's wording, here since Auto renders what this service sends.

    `_plain_question` is the exception, for the two calls that start paid
    work and the one that makes a rule, and it is built from the arguments rather than written per case."""
    plain = _plain_question(agent_name, calls)
    if plain is not None:
        return plain
    # No name means the assistant asking for itself in the main chat, where
    # the person named nobody. "This agent wants to run" is as wrong there as
    # a robot and a bold IO over the answer: it invents a third party out of
    # the free model's own tool call.
    lines = [("%s wants to run:" % agent_name) if agent_name
             else "This will run:"]
    for call in calls if isinstance(calls, list) else []:
        call = call if isinstance(call, dict) else {}
        fn = call.get("function")
        fn = fn if isinstance(fn, dict) else {}
        name = fn.get("name")
        name = name.strip() if isinstance(name, str) and name.strip() else "an unnamed tool"
        raw = fn.get("arguments")
        try:
            args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (ValueError, TypeError):
            args = {}
        # Every proxy tool arrives wrapped in call_tool, so unwrapped this
        # question read "Vera wants to run: call_tool", with what she
        # actually wanted a line below under a key called tool_name and the
        # real arguments collapsed into one truncated dict. The name here is
        # the whole point of the question.
        if isinstance(args, dict):
            inner_name = args.get("tool_name")
            if name == "call_tool" and isinstance(inner_name, str) and inner_name.strip():
                name = inner_name.strip()
                inner_args = args.get("arguments")
                if isinstance(inner_args, str):
                    try:
                        inner_args = json.loads(inner_args)
                    except (ValueError, TypeError):
                        inner_args = {}
                args = inner_args if isinstance(inner_args, dict) else {}
        lines.append("  " + name)
        if isinstance(args, dict):
            for k, v in list(args.items())[:MAX_ARGS_SHOWN]:
                lines.append("     %s: %s" % (k, str(v)[:MAX_ARG_CHARS]))
    if len(lines) == 1:
        lines.append("  something it did not name")
    lines.append("")
    lines.append(REPLY_YES_OR_NO)
    return "\n".join(lines)


def _held(turn) -> bool:
    return (isinstance(turn, dict) and isinstance(turn.get("pending"), dict)
            and bool(turn["pending"].get("calls")))


def render_turns(turns, faces: bool = False) -> str:
    """The reply as a person reads it: each agent's answer under its name,
    a blank line between agents, a turn with no agent shown bare.

    The name is bold markdown on its own line rather than "Ada:" in plain
    text. Open WebUI renders one tool reply as exactly one message and
    nothing can change that, so when two agents answer, the only thing left
    to fix is whether that one message READS as two speakers. Flat text did
    not; a bold heading above each answer does.

    Whatever this emits, agent_routing must be able to strip back out: the
    same lines fed to an agent as history taught it to invent whole
    exchanges between agents. See _label_line_re, which matches this shape
    and the older one.
    """
    parts = []
    for turn in turns if isinstance(turns, list) else []:
        if not isinstance(turn, dict):
            continue
        agent = turn.get("agent")
        agent = agent if isinstance(agent, dict) else None
        answer = (turn.get("answer") or "").strip()
        notes = [n for n in (turn.get("notes") or []) if isinstance(n, str)]
        if notes:
            joined = "\n".join(notes)
            answer = (answer + "\n\n" + joined) if answer else joined
        if _held(turn):
            answer = approval_question(
                (agent or {}).get("name") or (agent or {}).get("id"),
                turn["pending"]["calls"])
        answer = answer or EMPTY_TURN
        if agent is None:
            parts.append(answer)
        else:
            name = agent.get("name") or agent.get("id") or "Agent"
            # With faces, the office robot stands before the name (the web
            # chat asks for this; Discord and Telegram keep the bold name).
            head = (agent_avatar.reply_face(str(agent.get("id") or ""), name)
                    if faces else "**%s**" % name)
            parts.append("%s\n\n%s" % (head, answer))
    return "\n\n".join(parts)


def _faces_of(turns) -> dict:
    """agent id -> the robot, for every agent that spoke, so a caller that
    renders turns itself (the IO pipe) can show the face too."""
    out = {}
    for turn in turns if isinstance(turns, list) else []:
        agent = turn.get("agent") if isinstance(turn, dict) else None
        if isinstance(agent, dict) and agent.get("id"):
            out[str(agent["id"])] = agent_avatar.data_uri(
                str(agent["id"]), str(agent.get("name") or agent["id"]), agent_avatar.REPLY_SIZE)
    return out


def _reply(turns, queue=None, marker: str = "", status: str = "") -> dict:
    """The /chat response: the turns, two renderings of them (plain, and
    with the agents' faces for the web), the faces by id, and the queue
    and marker the older shape carried.

    `status` is the one line to leave on the person's screen afterwards:
    "Answered by Mia", or "Used your email" when the assistant read
    something, or "" when the free model answered and nothing happened
    worth reporting. Decided here rather than in the pipe because this is
    where it is known whether a real agent spoke or the assistant did, and
    getting that wrong is what put "Answered by your agent" over an answer
    with no agent in it (2026-10-28).
    """
    return {"turns": turns, "rendered": render_turns(turns),
            "rendered_web": render_turns(turns, faces=True),
            "faces": _faces_of(turns), "queue": queue or [], "marker": marker,
            "status": status}


def turns_marker(ids) -> str:
    """The hidden line that tells the page who answers and in what order.

    Empty unless at least two agents answer, because a single reply needs
    nothing from the page. Model ids, never names: a name can be renamed
    under a stored message and an id cannot, and the page hands these ids
    straight back to /agents/speak. An HTML comment renders as nothing and
    survives the round trip through the chat's own storage, which is what
    lets the page find it again after a reload.
    """
    # Only ids of the shape this service mints. A model id in Open WebUI is
    # free text set by whoever created the model, and this string lands
    # inside an HTML comment: "-->" in an id would end the comment early
    # and put the rest into the page as markup, and a comma would mis-split
    # on the page's parse. Refusing the id is safer than escaping it, since
    # a refused agent still answered; it just does not get a turn here.
    ids = [i for i in (ids if isinstance(ids, list) else [])
           if isinstance(i, str) and _MARKER_ID_RE.fullmatch(i)]
    if len(ids) < 2:
        return ""
    return "<!-- aiui:turns %s -->" % ",".join(ids)


async def _answer_as_io(user_email: str, messages: list[dict]) -> str:
    """IO speaking for itself, on the base model, as this user.

    Uses the same per-user minted token every agent turn uses, so the answer
    is attributed to the right person and their own model access applies.
    """
    owner = await _owui_user_id_for(user_email)
    if not owner:
        return IO_DOWN
    token = mint_owui_token(owner, ttl_seconds=CHAT_TOKEN_TTL_SECONDS,
                            session_stamp=await session_stamp_for(owner))
    data = await _post_chat(
        {"model": IO_BASE_MODEL, "messages": messages, "stream": False},
        token, CHANNEL_HTTP_TIMEOUT_SECONDS)
    choices = data.get("choices") or []
    if not choices:
        return IO_DOWN
    return ((choices[0].get("message") or {}).get("content") or "").strip() or IO_DOWN


#: Said in place of an answer when a named agent's own turn blew up. One
#: agent failing must not cost the others theirs: Ada's answer must not be
#: lost because Mia's tool timed out.
def _turn_failed_sentence(name: str) -> str:
    return "%s could not answer just now. Try again in a moment." % (name or "That agent")


#: The brief lives in agent_brief so every surface can build the same one.
#: Kept as a name here because this module's own callers, and the tests that
#: pin what the brief says, have always reached it through this one.
async def _own_skills(user_email: str, agent: dict) -> dict:
    """This person's own skills, but only when this agent holds one.

    A seam as well as a guard: the tests replace it, so no test of a turn
    needs a database for a feature it is not exercising.
    """
    import user_skills
    return await user_skills.overlay_for(user_email,
                                         (agent or {}).get("meta"))


_identity_line = agent_brief.build


async def clock_for(user_email: str) -> datetime:
    """The time on this person's own clock, for a brief.

    Public because a caller running several agents over one message reads it
    once and passes it to each of them. read_timezone opens a connection per
    call, and the clock does not move between two agents answering the same
    question.
    """
    try:
        tz, _source = await routes_prefs.read_timezone(user_email)
    except Exception:                                       # noqa: BLE001
        # read_timezone says it never raises. If that stops being true, the
        # turn loses the right clock, not the answer.
        logger.warning("could not read the timezone for %s", user_email,
                       exc_info=True)
        tz = ""
    return agent_brief.now_in(tz or "")


async def _brief_for(user_email: str, agent: dict, roster: list[dict],
                     messages: list[dict]) -> dict:
    """The brief for a turn nobody else built one for.

    Every part of it is optional and every part fails open on its own, which
    is the whole reason this is not one try block: a bot turn answering
    without its skills is worse than one with them and far better than none.
    The identity, the role and the tools sentence come off the row this was
    handed, so those are there whatever else fails.
    """
    agent_id = agent.get("id")
    try:
        memory = await agent_memory.recall_block(user_email, agent_id)
    except Exception:                                       # noqa: BLE001
        # recall_block already fails open, so this only catches a bug in it,
        # and a bug there must cost the memory, not the bot's answer.
        logger.warning("could not read agent memory for %s", agent_id,
                       exc_info=True)
        memory = ""
    names = [a.get("name") for a in roster
             if isinstance(a, dict) and a.get("name")]
    graph = await agent_graph.graph_block(
        user_email, agent_routing.last_user_text(messages))
    return agent_brief.build(agent, names, memory=memory, roster=roster,
                             graph=graph, now=await clock_for(user_email),
                             own_skills=await _own_skills(user_email, agent))


async def _turn_for(user_email: str, agent: dict, messages: list[dict],
                    names=(), roster=(), graph: str = "",
                    now: datetime | None = None,
                    tool_ids: list[str] | None = None) -> dict:
    """One rendered turn for a single named agent. Never raises.

    Wraps _run_turn so a blown-up tool call in one agent's turn cannot take
    the rest of the message down with it.

    `names` is every agent name this person has. The rendered history
    carries "Ada:" and "Mia:" lines so a person can see who spoke, and fed
    back verbatim those lines taught the model the format: it began
    prefixing its own answers with a name and then inventing whole
    exchanges between the agents. So the agent sees history with the labels
    removed, and any label it still echoes at the top of its answer is
    removed before the real one is added.
    """
    async def _memory() -> str:
        try:
            return await agent_memory.recall_block(user_email, agent["id"])
        except Exception:                                   # noqa: BLE001
            # Its own arm, not the one below. Sharing that one would answer
            # a broken memory read with the sentence that says the turn
            # failed, spending the whole answer on the one optional part.
            logger.warning("could not read agent memory for %s", agent.get("id"),
                           exc_info=True)
            return ""

    # A caller running a round reads the clock once and hands the same one
    # to everybody, the way it does with the graph block: read_timezone
    # opens its own Postgres connection and closes it, so a per-agent read
    # would cost a connection per agent per message. Only a caller running
    # one agent leaves it out, and then this is the one read. The memory
    # and the clock are two independent reads, so they run side by side
    # (2026-10-28, "smooth and fast"): neither waits for the other.
    if now is None:
        memory, now = await asyncio.gather(_memory(), clock_for(user_email))
    else:
        memory = await _memory()
    try:
        history = ([_identity_line(agent, names, memory=memory,
                                   roster=roster, graph=graph, now=now)]
                   + agent_routing.clean_history_for_agent(messages, names))
        # The roster is this person's own agents, already listed to route
        # the message; handing it on saves the turn a second listing.
        reset = _listing_for_turn.set([a for a in roster if isinstance(a, dict)] or None)
        try:
            out = (await _run_turn(user_email, agent["id"], history,
                                   tool_ids=tool_ids)
                   if tool_ids is not None
                   else await _run_turn(user_email, agent["id"], history))
        finally:
            _listing_for_turn.reset(reset)
    except Exception as exc:                                # noqa: BLE001
        # One failure is worth naming rather than generalising: an agent on a
        # callback pipe cannot run at all, and the person fixes it in one
        # click. It is also not a surprise, so it is not logged as one.
        if getattr(exc, "detail", None) == AGENT_ON_CALLBACK_MODEL:
            out = {"answer": AGENT_ON_CALLBACK_MODEL, "notes": []}
        else:
            logger.warning("agent turn failed for %s", agent.get("id"),
                           exc_info=True)
            out = {"answer": _turn_failed_sentence(agent.get("name")),
                   "notes": []}
    out = dict(out)  # Defensive copy: caller must never get a shared dict modified
    # Scrubbed, not requested: the brief forbids long dashes and the model
    # used one in 25 of 36 replies anyway.
    # The answer renderer has already selected verbatim source text here.
    # Cleaning punctuation would also change quotes from an attachment or
    # tool when this turn happened to have no durable library match.
    if not agent_evidence.in_panel(user_email, agent["id"]):
        out["answer"] = agent_routing.scrub_long_dashes(
            agent_routing.strip_leading_labels(out.get("answer"), names))
    out["agent"] = {"id": agent["id"], "name": agent.get("name") or agent["id"]}
    return out


#: The longest message Jev is asked to read as a goodbye. "ok thanks, I'm
#: done with Dev for now" is eight words; longer is a request to the agent.
RELEASE_MAX_WORDS = 8


async def _jev_release(key: str, email: str, text: str) -> bool:
    """Whether Jev is sure a short message to an awake agent sends it back
    to sleep. Asked only with a key, about a message of at most
    RELEASE_MAX_WORDS words, in a chat with an agent pinned: everything else
    costs no call and no wait. Never raises."""
    try:
        words = len((text or "").split())
        if not (0 < words <= RELEASE_MAX_WORDS and agent_decider.enabled()):
            return False
        if await _read_pin(key) is None:
            return False
        return await agent_jev.wants_release(email, text) is True
    except Exception:                                       # noqa: BLE001
        logger.warning("could not ask Jev about a release", exc_info=True)
        return False


#: Words that are a greeting or a pleasantry and nothing else. A message made
#: up only of these has no subject in it to hand anyone and no tool to pick
#: for it, so Jev is not asked and the free model answers, which it does well.
#:
#: This replaces a word count of four, changed 2026-10-29. The count was
#: aimed at "hi" and "thanks" but it caught the shortest REAL requests along
#: with them: "check my inbox" is three words, "any new email" is three, "read
#: my emails" is three. Every one of them skipped the tool pick and went to a
#: model with no mailbox, which is the single thing this chat is most often
#: asked to do. Length was never what distinguished a greeting from a request;
#: the words are.
_PLEASANTRIES = frozenset({
    "hi", "hey", "hello", "heya", "hiya", "yo", "sup", "greetings",
    "morning", "afternoon", "evening", "night", "good", "day",
    "thanks", "thank", "thankyou", "thx", "ty", "ta", "cheers", "appreciate",
    "ok", "okay", "k", "kk", "cool", "nice", "great", "perfect", "awesome",
    "lovely", "lol", "haha", "hah", "yay",
    "bye", "goodbye", "later", "cya", "ciao",
    "yes", "yeah", "yep", "yup", "no", "nope", "nah", "sure", "fine",
    "please", "pls", "sorry", "welcome",
    # "all", "it", "that", "my", "me", "your" and "and" were here and are
    # gone (2026-10-29). They are content words, not pleasantries, and a
    # one-word ANSWER is not small talk: asked "monitor only or manage?",
    # somebody replies "all", and that was being thrown away as a greeting.
    "you", "u", "there",
    "mate", "man", "buddy", "friend", "team", "everyone",
})


def is_small_talk(text: str) -> bool:
    """A greeting or a pleasantry with no request in it.

    True only when EVERY word is a pleasantry, so "thanks" and "good morning
    everyone" skip Jev while "thanks, check my inbox" does not: one word that
    is not on the list is enough to make it a message about something.
    """
    words = re.findall(r"[a-z']+", (text or "").lower())
    return bool(words) and all(w in _PLEASANTRIES for w in words)

#: In the MAIN CHAT, an agent answers only when the person named it.
#:
#: Asked for on 2026-10-28, with a screenshot: "what is the richest man in the
#: world" was handed to Vera. That was not a bug in the routing, it was the
#: routing working as built. The row is in tasks.agent_decision: Jev read it as
#: a research question and picked Vera (the Researcher) at 0.92 confidence,
#: path=one_agent. Reasonable from Jev's side; wrong from the person's, who had
#: named nobody and wanted the free model.
#:
#: So in the main chat the three rungs that reach an agent WITHOUT a mention
#: are off: Jev's pick, the skill owner, and the subject owner. Naming an agent
#: still does everything it did, and so does a follow-up to one just named
#: (the pin), because "yes, do that" has to reach whoever was asked.
#:
#: The PANEL and the office are untouched. Asking the room is what that surface
#: is for, and nobody there is surprised to hear from an agent.
#:
#: One switch, so it is one line to put back: AGENTS_ANSWER_UNNAMED=1.
def _agents_may_take_unnamed() -> bool:
    return os.environ.get("AGENTS_ANSWER_UNNAMED", "0").strip().lower() in (
        "1", "true", "yes", "on")


async def _none():
    """Nothing, as an awaitable, so the gather above keeps one shape."""
    return None


def _mentioned(text, agents, route_only: bool) -> list[dict]:
    """The agents this message actually addresses BY NAME.

    `match_agents` returns every agent when a collective word appears
    anywhere in the sentence, and in the main chat that is not a mention.
    On 2026-11-06 Ralph typed "name the space aiui team", named nobody,
    and nine agents answered, each running seven rounds of tool calls
    before declining because they are read only.

    Same complaint as 2026-10-28, when a general question was handed to
    the Researcher. The fix then turned off the three rungs that reach an
    agent without a mention and left this one on, because a collective
    word looked like a mention. It is not one.

    So in the main chat a collective word ALONE reaches nobody. A real
    name still does everything it did, including "Ada and everyone",
    which is a mention and keeps its meaning. The panel and the office are
    untouched: asking the room is what those surfaces are for, and
    `route_only` is what marks the main chat.

    AGENTS_ANSWER_UNNAMED=1 puts the old behaviour back, the same one
    switch as the earlier guard.
    """
    hay = text if isinstance(text, str) else ""
    found = agent_routing.match_agents(hay, agents)
    if not found or not route_only or _agents_may_take_unnamed():
        return found
    if not agent_routing.addresses_everyone(hay):
        return found
    # A collective word was used. It only counts when a real name was used
    # too, which is what tells "Ada and everyone" from "aiui team".
    return found if _named_outright(hay, agents) else []


def _named_outright(text: str, agents) -> bool:
    """True when an agent's own name appears, ignoring collective words.

    Asked separately rather than by stripping the sentence, because a name
    can sit anywhere and a stripped sentence changes the word boundaries
    the matcher relies on.
    """
    for a in agents or []:
        if not isinstance(a, dict):
            continue
        name = a.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        if agent_routing.match_agents(name.strip(), [a]):
            if agent_routing._whole_word_hit(str(text).lower(),
                                             name.strip().lower()):
                return True
    return False


async def _jev_decision(body: ChatIn, text: str, agents: list[dict]) -> dict | None:
    """The agent Jev is sure should take this message, or None. Never
    raises: Jev is a bonus on top of a working chat."""
    try:
        if not agent_decider.enabled():
            return None
        if is_small_talk(text):
            return None
        decision = await agent_decider.decide(body.user_email, body.chat_id, text,
                                              body.messages, agents)
        if decision is None or decision.path != agent_decider.PATH_ONE_AGENT:
            return None
        return next((a for a in agents
                     if str(a.get("id") or "") == decision.agent_id), None)
    except Exception:                                       # noqa: BLE001
        logger.warning("Jev could not pick an agent for the chat; answering as "
                       "before", exc_info=True)
        return None


async def _jev_pick(body: ChatIn, text: str, agents: list[dict]) -> dict | None:
    """The finished response when Jev is sure one agent should take this
    message and that agent's reply answers it, else None."""
    agent = await _jev_decision(body, text, agents)
    if agent is None:
        return None
    return await _jev_answer(body, text, agents, agent)


async def _jev_answer(body: ChatIn, text: str, agents: list[dict],
                      agent: dict) -> dict | None:
    """The agent Jev chose answering, when its reply holds up, else None.
    Never raises."""
    try:
        names = [a.get("name") for a in agents if a.get("name")]
        # Said before the turn, not after: the turn is the slow part, and
        # the whole point is that the wait stops being silent. Jev's pick
        # is a real fact about this message, so naming the agent here is
        # honest even though the reply may still be discarded below.
        agent_progress.say(agent_progress.answering_line([agent.get("name")]))
        turn = await _turn_for(body.user_email, agent, body.messages, names,
                               roster=agents,
                               graph=await agent_graph.graph_block(
                                   body.user_email, text))
        # A reply that did not answer is not shown: the general model gets
        # the message instead, as it would have without Jev. A question the
        # agent stopped to ask (pending) is an answer in progress and stays.
        pending = isinstance(turn.get("pending"), dict) and bool(turn["pending"].get("calls"))
        if not pending:
            ok = await agent_jev.reply_answers(body.user_email, text,
                                               str(turn.get("answer") or ""))
            if ok is False:
                return None
        await _write_pin(_pin_key(body.chat_id, body.user_email), agent["id"])
        return _reply([turn], queue=[], marker="",
                      status=agent_progress.answered_by([agent.get("name")]))
    except Exception:                                       # noqa: BLE001
        logger.warning("Jev could not pick an agent for the chat; answering as "
                       "before", exc_info=True)
        return None


#: Turns of the conversation Jev is shown behind the latest message. Enough
#: for a follow-up to inherit its subject, few enough that an old topic
#: cannot outweigh the current one.
CONTEXT_TURNS = 6


def _tools_pin_key(chat_id: str, user_email: str) -> str:
    """Which tools this chat was last working with, per person."""
    return "agenttools:web:%s:%s" % (user_email, chat_id)


async def _read_tools_pin(key: str) -> list:
    """The tools this chat used a moment ago, or []. Never raises."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
        if row is None:
            return []
        if row.expires_at is not None and row.expires_at < datetime.now(timezone.utc):
            return []
        value = row.value if isinstance(row.value, dict) else {}
        tools = value.get("tools")
        return [t for t in tools if isinstance(t, str)] if isinstance(tools, list) else []
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the tool pin", exc_info=True)
        return []


async def _write_tools_pin(key: str, tools: list) -> None:
    """Remember what this chat is working with. Never raises."""
    expires = datetime.now(timezone.utc) + timedelta(seconds=PIN_TTL_SECONDS)
    value = {"tools": [t for t in (tools or []) if isinstance(t, str)]}
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row:
                row.value = value
                row.updated_at = datetime.now(timezone.utc)
                row.expires_at = expires
            else:
                s.add(BotState(state_key=key, value=value,
                               updated_at=datetime.now(timezone.utc),
                               expires_at=expires))
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not write the tool pin", exc_info=True)


def _skill_pin_key(chat_id: str, user_email: str) -> str:
    """Which ready-made skill this chat is following, per person
    (2026-11-27). Its own row beside the tool pin, same life."""
    return "agentskill:web:%s:%s" % (user_email, chat_id)


async def _read_skill_pin(key: str) -> str:
    """The skill this chat was following a moment ago, or "". Never raises."""
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
        if row is None or (row.expires_at is not None
                           and row.expires_at < datetime.now(timezone.utc)):
            return ""
        value = row.value if isinstance(row.value, dict) else {}
        name = value.get("skill")
        return name if isinstance(name, str) else ""
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the skill pin", exc_info=True)
        return ""


async def _write_skill_pin(key: str, name: str) -> None:
    """Remember the skill this chat is following. Never raises."""
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=PIN_TTL_SECONDS)
    value = {"skill": str(name or "")}
    try:
        async with session() as s:
            row = (await s.execute(
                select(BotState).where(BotState.state_key == key)
            )).scalar_one_or_none()
            if row:
                row.value, row.updated_at, row.expires_at = value, now, expires
            else:
                s.add(BotState(state_key=key, value=value, updated_at=now,
                               expires_at=expires))
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not write the skill pin", exc_info=True)


def recent_exchange(messages, turns: int = CONTEXT_TURNS) -> str:
    """What was said just before the latest message, as plain lines.

    Jev used to be shown one orphan sentence, so "create it please" carried
    no subject and no tool was picked. Measured live on 2026-10-29: the same
    person's "make a daily quote agent" picked agent_builder and schedules
    at 0.89, and their very next message, "create it please", picked nothing
    at 0.34. The assistant never ran and the free model answered "I can't
    actually create agents or scheduled cron jobs inside your platform",
    which is the product denying its own feature at the moment it was asked
    for. Agreement is always the shortest message, so this failed hardest
    exactly when somebody said go.

    The latest message is EXCLUDED: the caller passes that separately as the
    thing being judged, and repeating it would weight it twice.
    """
    out = []
    for m in list(messages or [])[-(turns + 1):-1]:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        said = agent_routing.last_user_text([dict(m, role="user")])
        said = " ".join(str(said or "").split())
        if said:
            out.append("%s: %s" % ("person" if role == "user" else "reply",
                                   said[:400]))
    return "\n".join(out)


def _assistant_on() -> bool:
    """MAIN_ASSISTANT=0 switches the assistant off; anything else is on."""
    return os.environ.get("MAIN_ASSISTANT", "1").strip() != "0"


#: Answers that mean the assistant's turn did not work. The pipe's own free
#: model answers instead, which is what happened before the assistant.
def _assistant_failed(answer: str) -> bool:
    answer = (answer or "").strip()
    return (not answer
            or answer == _turn_failed_sentence(main_assistant.NAME)
            or answer in (FREE_POOL_EXHAUSTED, ROUTER_EXHAUSTED,
                          AGENT_ON_CALLBACK_MODEL))


async def _names_a_creation(email: str, text: str) -> bool:
    """The message names one of this person's creations by its title. A
    failed read names nothing: the turn goes on as Jev picked it."""
    try:
        import creations
        rows = await creations.list_for(email)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read creations for the tool pick", exc_info=True)
        return False
    return agent_routing.names_a_creation(text, [r.get("title") for r in rows])


async def _tool_pick(body: ChatIn, text: str) -> list[str] | None:
    """The tools Jev is sure this message needs for the assistant: a list
    (maybe empty) or None when the assistant is off, the message is a
    greeting, the assistant cannot run, or Jev could not be asked. Never
    raises."""
    try:
        if not _assistant_on():
            return None
        context = recent_exchange(body.messages)
        # Small talk skips Jev only at the START of a conversation. Once
        # something has been said, a short message is an ANSWER, not a
        # greeting: asked "monitor only or manage?", somebody replies
        # "all", and the word list cannot tell that from "hi all". With
        # context in hand Jev can, so let it decide. The gate exists to
        # save a call on an opening hello, and that is all it now does.
        if is_small_talk(text) and not context:
            return None
        if not agent_llm.can_run(main_assistant.agent()):
            return None
        tools = await _every_tool_for(body.user_email)
        if not tools:
            return None
        # This source and output are both explicit. Keep the ordinary Excel
        # generator and app builder from competing for a connected report.
        if "creations" in tools and agent_routing.wants_creation(text):
            from creations import Refused
            from github_pr_reports import from_ask
            try:
                report = from_ask(text, "page")
            except Refused:
                report = None
            if report:
                await _write_tools_pin(_tools_pin_key(body.chat_id, body.user_email), ["creations"])
                return ["creations"]
        notes = await _own_notes(body.user_email, tools)
        picked = await (agent_jev.pick_tools(body.user_email, text, tools,
                                             context, notes=notes) if notes
                        else agent_jev.pick_tools(body.user_email, text, tools,
                                                  context))
        if (picked is not None and "automations" in tools
                and "automations" not in picked and agent_routing.wants_teaching(text)):
            # "answer price questions the way I answered Ana": 0.64 at the
            # 0.75 cut, and every note that lifted it lowered another.
            picked = list(picked) + ["automations"]
        if (picked is not None and "creations" in tools
                and "creations" not in picked and agent_routing.wants_creation(text)):
            picked = list(picked) + ["creations"]
        if (picked is not None and "creations" in tools
                and agent_routing.wants_creation_doc(text)):
            # A document to make is a Creations doc, so the Word maker is not
            # offered beside it (2026-12-14); asking for Word keeps Word.
            picked = [t for t in picked if t != "documents"]
        if (picked is not None and "creations" in tools
                and "creations" not in picked
                and await _names_a_creation(body.user_email, text)):
            picked = list(picked) + ["creations"]
        pin_key = _tools_pin_key(body.chat_id, body.user_email)
        if picked:
            # Working on something: remember what with, so the next message
            # does not have to earn it again.
            await _write_tools_pin(pin_key, picked)
            return picked
        # Jev picked nothing. If this chat was working with tools a moment
        # ago, keep them, because a confirmation is not a change of subject.
        #
        # Measured on the live box 2026-10-29, one person creating an agent:
        #
        #   15:40:32  agent_builder,calendar,schedules  0.93  the brief
        #   15:40:45  none                              0.72  "create it"
        #
        # The cut is 0.75. The step that COMPLETES a task is the shortest
        # message in it, so it scores lowest, and the tools were dropped at
        # the one moment they were needed. The free model then answered and
        # said "Crane is now active" about an agent that was never made.
        #
        # Only ever tools this person still has, in case one was removed
        # since, and only while the pin is fresh (PIN_TTL_SECONDS).
        if picked is not None and not is_small_talk(text):
            held = [t for t in await _read_tools_pin(pin_key) if t in tools]
            if held:
                logger.info("tool pick was empty; keeping %s from this chat",
                            ",".join(held))
                return held
        return picked
    except Exception:                                       # noqa: BLE001
        logger.warning("the main chat's tool pick failed; the free model "
                       "answers instead", exc_info=True)
        return None


def _triage_on() -> bool:
    """MAIN_CHAT_TRIAGE=0 switches the triage agent off; anything else is on."""
    return os.environ.get("MAIN_CHAT_TRIAGE", "1").strip() != "0"


#: Tools through which a turn reaches, or talks about, apps beyond the ones
#: it was picked for: the shared tool server (every app's tools, n8n's
#: included, whether connected or not), Automations and Skills. A turn with
#: one of these, or with a triage brief, is told what is connected
#: (app_triage.connected_line); "every 8am read my email" with Gmail
#: connected keeps exactly the input it had.
_SEES_OTHER_APPS = frozenset({"server:mcp-proxy", "automations", "skills"})


async def _connected_now(email: str, triage: dict | None) -> set | None:
    """The providers `email` has connected, for the assistant's brief; None
    when they could not be read. Never raises.

    The triage's set is only a reading when it picked an app or a skill:
    with nothing picked it returns an empty set WITHOUT reading, and that
    must not be told to the model as "nothing connected"."""
    if triage and (triage.get("picks") or triage.get("skills")):
        return set(triage.get("connected") or ())
    try:
        import routes_agents                   # it imports this module
        return set(await routes_agents._connected_providers(email,
                                                            strict=True))
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read what this person has connected; the "
                       "brief says nothing about it", exc_info=True)
        return None


async def _triage_pick(body: ChatIn, text: str) -> dict | None:
    """The triage agent (Lukas, 2026-11-12): which apps fit this message,
    connected or not, as {"picks": [(app id, score)], "connected": {provider
    ids}}, the connections read only once an app was picked. None when
    triage is off, the assistant cannot answer, the message opens with a
    greeting, or Jev could not be asked. Never raises.

    The same gates as _tool_pick, because what it decides is only ever said
    by the assistant. Design: docs/plans/2026-11-12-triage-agent-design.md.
    """
    try:
        if not _triage_on() or not _assistant_on():
            return None
        context = recent_exchange(body.messages)
        if is_small_talk(text) and not context:
            return None
        if not agent_llm.can_run(main_assistant.agent()):
            return None
        # Apps and the platform's own features, and beside them the skills
        # (2026-11-13, Lukas: "it should see all the different skills").
        picks, (pool, skills) = await asyncio.gather(
            agent_jev.pick_apps(body.user_email, text, context),
            _skills_for(body.user_email, text, context))
        if picks is None and not skills:
            return None
        # Offered once per conversation: with the exchange as context,
        # "thanks!" after an Airtable recommendation scored Airtable 0.94
        # (measured live 2026-11-12), and the button would follow every reply.
        offered = app_triage.already_offered(
            body.messages, CONTEXT_TURNS, skill_names=[n for n, _s in skills])
        picks = [(a, s) for a, s in picks or [] if a not in offered]
        skills = [(n, s) for n, s in skills if n not in offered]
        if not picks and not skills:
            # Nothing fits, which is most messages: no database read.
            return {"picks": [], "connected": set(), "skills": [], "pool": pool}
        import routes_agents                   # it imports this module
        # Strict: a failed read must not pass for "nothing connected", which
        # would offer Connect buttons for apps the person already has. On a
        # failure the except below recommends nothing.
        connected = await routes_agents._connected_providers(body.user_email,
                                                             strict=True)
        connected = set(connected or ())
        # A sign-in to Notion's hosted MCP server is Notion for THIS question
        # only, so it is not offered again. _connected_providers stays as it
        # is: the agent form and skills read it as "the built Notion
        # connector works", and that needs its own token.
        import routes_own_mcp
        if await routes_own_mcp.signed_in_to_notion(body.user_email):
            connected.add("notion")
        return {"picks": list(picks), "connected": connected,
                "skills": list(skills), "pool": pool}
    except Exception:                                       # noqa: BLE001
        logger.warning("the triage pick failed; nothing is recommended",
                       exc_info=True)
        return None


def _remember_on() -> bool:
    """MAIN_CHAT_REMEMBER=0 stops remembering what is said to the free
    model; anything else, and the assistant on, leaves it on."""
    return (os.environ.get("MAIN_CHAT_REMEMBER", "1").strip() != "0"
            and _assistant_on())


def _remember_free_turn(body: ChatIn, text: str):
    """Remember, in the background, a fact the person states in a message
    the free model answers, so it reaches their memories (public.memory),
    which the knowledge graph puts in front of every chat. Lukas,
    2026-11-13: something "mentioned 10 chats ago ... it should still be
    able to find it".

    agent_memory.schedule_stated_facts holds every gate: 40 characters, a
    slot of its own taken only when a completion is spent, a SURE yes from
    Jev first, and a token minted only after that. Returns the task, or
    None. Never raises.
    """
    try:
        if not _remember_on() or is_small_talk(text):
            return None
        email = body.user_email
        return agent_memory.schedule_stated_facts(
            email, text, lambda: _free_turn_token(email))
    except Exception:                                       # noqa: BLE001
        logger.warning("could not schedule remembering a free turn",
                       exc_info=True)
        return None


async def _free_turn_token(email: str) -> str:
    """A short-lived token for the person, for the one completion that
    writes their facts down. Only this: no tool listing, no agent row."""
    uid = await agent_memory._owui_user_id(email)
    if not uid:
        raise RuntimeError("no Open WebUI user for this email")
    return mint_owui_token(uid, ttl_seconds=FREE_TURN_TOKEN_SECONDS,
                           session_stamp=await session_stamp_for(uid))


#: Long enough for agent_memory.REFLECT_TIMEOUT_SECONDS with room to spare.
FREE_TURN_TOKEN_SECONDS = 300

#: The skill pick may not keep the message waiting longer than this. Measured
#: live 2026-11-13: 244 ms at the median, 362 ms at most, beside the app
#: pick's 222 and 562; the ceiling only guards a slow day.
SKILL_PICK_SECONDS = 2.0


async def _skills_for(email: str, text: str, context: str) -> tuple:
    """(the skill pool, [(skill name, score)] Jev is sure fit the message).
    ({}, []) when Jev cannot be asked, is slow, or anything fails: the app
    pick beside it stands on its own.

    The BUILT-IN skills only (agent_skills.load_all, read from disk through
    a cache). They are the ones the 0.90 cut was measured on; a person's own
    skill with a broad description ("helps with anything") would clear it on
    every message and send all of their chat through the assistant. It also
    keeps a database read off every message.
    """
    try:
        if not agent_decider._key():
            return {}, []
        pool = agent_skills.load_all() or {}
        pairs = [(name, (s or {}).get("description"))
                 for name, s in pool.items() if isinstance(s, dict)]
        got = await asyncio.wait_for(
            agent_jev.pick_skills_for_message(email, text, pairs, context),
            timeout=SKILL_PICK_SECONDS)
        return pool, list(got or [])
    except Exception:                                       # noqa: BLE001
        logger.warning("the skill pick failed or was slow; no skill is "
                       "suggested", exc_info=True)
        return {}, []


async def _skill_connect_needs(email: str) -> list:
    """The apps this person has not connected that some skill needs, as
    skill_fit.needs_connect gives them. The same reading as
    /agents/skills/suggest, so the answer and the buttons agree."""
    import routes_agents                       # it imports this module
    pool = await routes_agents._skill_pool(email)
    connected = await routes_agents._connected_providers(email)
    return skill_fit.overview(pool, connected)["connect"]


async def _can_do_facts(email: str, asked) -> tuple:
    """What IO can do for this person, for a question about its abilities,
    as (the block for the model, the plan the buttons are drawn from).

    The connections are read HERE rather than taken from the triage pick,
    which carries an empty set whenever it recommends nothing: treating
    that as "nothing connected" would be the same lie with its sign
    flipped. Strict, for the same reason.

    Fails open to ("", None): a database that will not answer must not
    cost a turn that had tools to run anyway. See can_do.
    """
    try:
        import routes_agents                   # it imports this module
        connected = await routes_agents._connected_providers(email,
                                                             strict=True)
        # Connected is not the same as usable. A credential that answers
        # 401 is a row in the table and nothing in practice, and this is
        # the column that already knows (connection_health, PR #197).
        # It fails toward "nothing is rejected" on its own, so it can
        # never accuse a credential that works.
        bad = await connection_health.rejected(email)
        plan = can_do.plan(asked, set(connected or ()), bad)
        return can_do.brief(plan), plan
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read what this person has connected; the "
                       "capability question is left to the model",
                       exc_info=True)
        return "", None


async def _with_connect_links(email: str, turn: dict) -> dict:
    """An answer about skills with the Connect links it talks about and left
    out put back underneath, each a button in the main chat
    (integrations-ui.js). Measured live 2026-11-04: the model read
    suggest_skills, wrote "There's a Connect button above if you want that",
    and dropped the link, so nothing was on screen. A link is never added
    twice, never for an app the answer does not mention, and never at all
    when the answer does not talk about connecting. Fails open: the answer
    as it was."""
    try:
        answer = str(turn.get("answer") or "")
        links = skill_fit.missing_links(answer, await _skill_connect_needs(email))
        if not links:
            return turn
        return dict(turn, answer=answer.rstrip() + "\n\n" + "\n".join(links))
    except Exception:                                       # noqa: BLE001
        logger.warning("could not add the Connect links to a skills answer",
                       exc_info=True)
        return turn


async def _assistant_reply(body: ChatIn, text: str, agents: list[dict],
                           picked: list[str] | None = None,
                           triage: dict | None = None, *, draft_only=False) -> dict | None:
    """The main chat's assistant answering a message nobody took, with the
    tools Jev picked for it, or None to leave it to the caller's own model.
    Never raises.

    Only with a tool to use (2026-10-28, "if nothing is mentioned, just
    answer"): an ordinary question is the free model's, at once, with no
    brief, no graph read and no tool loop in front of it. Jev sure that no
    tool is needed, or Jev unavailable, both mean the free model answers;
    an agent named by the person still has everything it has.

    Or with an app to recommend (2026-11-12, the triage agent): `triage` is
    what _triage_pick found. When it names an app this person has not
    connected, the assistant answers even with no tool, with the plan in
    front of it (app_triage.brief), and the Connect buttons are added under
    its answer by the service, not left to the model.
    """
    try:
        if picked is None:
            picked = await _tool_pick(body, text)
        # The two Jev picks are independent. A request to make an agent
        # can select the AI Agents page without selecting its builder.
        making_agent = (agent_made.creation_request(text)
                        and _assistant_on() and agent_llm.can_run(main_assistant.agent()))
        if making_agent and "agent_builder" not in (picked or []):
            if "agent_builder" not in await _every_tool_for(body.user_email):
                return _reply([{"agent": None, "answer": agent_made.UNAVAILABLE}])
            picked = [*(picked or []), "agent_builder"]
            await _write_tools_pin(_tools_pin_key(body.chat_id, body.user_email), picked)
        # The Save as your skill button (2026-11-26) sends skill_offer.ASK,
        # and write_skill is in the skills tool. Jev's pick on that sentence
        # is not reliable, and with nothing picked the chat's pin (n8n or
        # automations, from making the thing) came back without skills, so
        # the draft was never written. Same shape as a ready-made skill
        # below: skills on top of whatever was picked, and pinned so the
        # "yes, save it" that follows still has it.
        if (skill_offer.is_ask(text) and _assistant_on()
                and agent_llm.can_run(main_assistant.agent())):
            picked = list(picked or [])
            if "skills" not in picked:            # a core tool, everyone's
                picked.append("skills")
            await _write_tools_pin(
                _tools_pin_key(body.chat_id, body.user_email), picked)
        plan = None
        if triage:
            plan = app_triage.plan(triage.get("picks"),
                                   triage.get("connected"), picked or [],
                                   text=text, skills=triage.get("skills"),
                                   pool=triage.get("pool"))
        # The skill this chat was following carries on (2026-11-27): "use
        # n8n" after a build-a-workflow answer scored under the cut, the
        # steps were gone and the answer said "webhook". Only inside a turn
        # that runs anyway (tools in play) and only when no skill was picked
        # for this message, which then wins.
        chat_id = getattr(body, "chat_id", "") or ""
        if picked and chat_id and not draft_only and not (plan and plan.get("skills")):
            carried = app_triage.carried_skill(
                await _read_skill_pin(_skill_pin_key(chat_id,
                                                     body.user_email)),
                (triage or {}).get("pool") or agent_skills.load_all())
            if carried:
                plan = dict(plan or {}, skills=[carried])
        # Only a recommendation to make changes anything: with every fitting
        # app already connected, the tool path is exactly what it was.
        if not app_triage.needs_assistant(plan):
            plan = None
        # A question about what IO can do is answered from the person's own
        # connections (can_do). Nothing is fetched to answer "can you", so
        # Jev picks no tool and the free model used to answer out of its own
        # head: "I don't have Airtable access in this chat" while Airtable
        # was connected and working (2026-11-11).
        asked = can_do.question(text)
        facts, can_plan = "", None
        if asked is not None:
            # Before the read, which is what the line is about.
            if not agent_progress.reading_line(picked):
                agent_progress.say(can_do.CHECKING_LINE)
            facts, can_plan = await _can_do_facts(body.user_email, asked)
            # The same message may be a deploy the triage recommended; then
            # can_do's "Vercel cannot deploy" contradicts it (live
            # 2026-11-18), in the brief and under the answer.
            if app_triage.share_deploy(plan, can_plan):
                facts = can_do.brief(can_plan)
        if not picked and plan is None and not facts:
            return None
        picked = list(picked or [])
        # A ready-made skill fits: the assistant reads it with the skills
        # tool and follows its steps, so it needs that tool for this turn,
        # and the tools the skill itself works with that this person has
        # (review 2026-11-13: "summarise my week" ran weekly-review with no
        # tracker and no mailbox, and a free model told to follow its steps
        # makes the summary up). Kept for the follow-up as well, so "yes,
        # do that" does not lose them.
        shown_tools = list(picked)
        if plan and plan.get("skills"):
            if "skills" not in picked:            # a core tool, everyone's
                picked.append("skills")
            have = await _every_tool_for(body.user_email)
            best = next((s for s in plan["skills"] if s.get("body")), None)
            if best and chat_id:
                await _write_skill_pin(
                    _skill_pin_key(chat_id, body.user_email), best["name"])
            for s in plan["skills"]:
                wanted = ((triage or {}).get("pool") or agent_skills.load_all()
                          ).get(s["name"], {})
                for tool in list(wanted.get("tools") or []):
                    if tool in have and tool not in picked:
                        picked.append(tool)
            # A skill such as write-a-document lists the Word maker and
            # brought it back after _tool_pick took it out: live 2026-12-14,
            # "make a document about our holiday policy" still gave a .docx.
            if agent_routing.wants_creation_doc(text) and "creations" in have:
                picked = [t for t in picked if t != "documents"]
                if "creations" not in picked:
                    picked.append("creations")
            await _write_tools_pin(
                _tools_pin_key(body.chat_id, body.user_email), picked)
        assistant = main_assistant.agent()
        names = [a.get("name") for a in agents if a.get("name")]
        # The slowest thing the main chat does, and until now the most
        # silent: "check my inbox" took 9.5s on the live box with nothing
        # on screen. Said before the turn, naming the place rather than the
        # tool id, and no agent's name, because no agent is involved.
        reading = agent_progress.reading_line(picked) or (
            app_triage.CHOOSING_LINE if plan else "")
        if reading:
            agent_progress.say(reading)
        graph = await agent_graph.graph_block(body.user_email, text)
        connected = ""
        if plan or set(picked) & _SEES_OTHER_APPS:
            connected = app_triage.connected_line(
                await _connected_now(body.user_email, triage))
        for block in (app_triage.brief(plan), facts, connected):
            if block:
                graph = (str(graph or "") + "\n\n" + block).strip()
        if draft_only or (making_agent and "agent_builder" in picked):
            graph = (str(graph or "") + "\nFor this agent creation request, use create_agent to preview "
                     "the draft from this conversation, with its exact instructions, role, "
                     "access and skills. The chat displays the preview and handles approval.")
        turn = await _turn_for(
            body.user_email, assistant, body.messages, names, roster=agents,
            graph=graph, tool_ids=picked)
        pending = (isinstance(turn.get("pending"), dict)
                   and bool(turn["pending"].get("calls")))
        if not pending and (draft_only or making_agent):
            said = str(turn.get("answer") or "").strip()
            if agent_made.claims_creating(said) or (draft_only and (
                    not said.endswith("?") or agent_made.offered_draft(said, text))):
                return _reply([{"agent": None, "answer": agent_made.NO_DRAFT}])
        if not pending and _assistant_failed(str(turn.get("answer") or "")):
            return None
        if not pending and "skills" in picked:
            turn = await _with_connect_links(body.user_email, turn)
        if not pending and (plan or can_plan):
            # Both, when both exist: a skill or Publish pick must not cost a
            # can_do answer its Connect button (review 2026-11-13).
            # with_buttons never repeats a link already in the answer.
            for p in (plan, can_plan):
                if p:
                    turn = dict(turn, answer=app_triage.with_buttons(
                        turn.get("answer"), p))
            # Its own pass, because the rules are different: a
            # recommendation offers an app NOBODY has connected, and this
            # offers one whose credential stopped working, which is
            # connected and would be skipped there.
            if can_plan:
                turn = dict(turn, answer=can_do.reconnect_buttons(
                    turn.get("answer"), can_plan))
        # IO speaking for itself: no name and no face over the answer, and
        # that holds whether it answered or stopped to ask.
        #
        # It used to hold only when it answered, so a turn that stopped for
        # approval kept the assistant's agent row and the chat drew the
        # office robot and a bold "IO" above it. Reported 2026-10-29 with a
        # screenshot: "i havnet mention any agent why is this". Exactly the
        # complaint from 2026-10-28 that put this line here in the first
        # place, surviving in the one branch it was never applied to. The
        # assistant is the free model with the tools Jev picked; nobody was
        # named, so nobody is shown.
        #
        # Safe for the approval itself: what resumes a held call is
        # pending["agent_id"], never turn["agent"], which is only ever a
        # display name.
        turn = dict(turn, agent=None)
        # What it read, left on screen. An answer built from the person's
        # own mailbox used to be indistinguishable from one the model made
        # up, which is the difference between information and a guess. The
        # shared tool server is named by what it ran (2026-12-01: a Notion
        # answer said "Used the web").
        used = turn.pop("used", None) or []
        # And the platform's own tools by which of them ran (2026-12-02: a
        # Notion answer said "Used your agents and your Notion").
        ran = await _tools_that_ran(turn.pop("ran", None), picked)
        return _reply([turn], queue=[], marker="",
                      status=agent_progress.used_line_for(
                          shown_tools if plan and plan.get("skills")
                          else picked, used,
                          await _own_labels(body.user_email, used), ran))
    except Exception:                                       # noqa: BLE001
        logger.warning("the main chat's assistant could not answer; the free "
                       "model answers instead", exc_info=True)
        return None


@router.post("/chat")
async def chat(body: ChatIn,
               x_internal_secret: str = Header(default="")) -> dict:
    """Who should answer this message (_route_chat), plus Yes/No in the
    main chat: on Auto (route_only), a turn that stops to ask is held, and
    the next message, if it is a bare yes or no from the same person,
    resumes exactly that call (2026-10-27). Anything else drops it.

    Only on Auto. Discord, Slack and Telegram hold their own questions and
    resume them from their own buttons; holding it here as well could run
    one approved call twice.
    """
    _require_internal(x_internal_secret)
    # Every caller of this route is the main chat, so the mark goes here
    # rather than being inferred from the body further in. It makes the run
    # rows say "chat" instead of "channel", which is what makes the main
    # chat measurable at all (agent_activity.main_chat).
    with agent_activity.main_chat():
        # Read once here, not per agent: a room round runs every
        # named agent over the same message.
        token = _choice_for_turn.set(await _choice_for(body))
        try:
            return await _chat_inner(body, x_internal_secret)
        finally:
            _choice_for_turn.reset(token)


async def _chat_events(body: ChatIn, x_internal_secret: str):
    """The same work as `chat`, as a stream: each progress line as it
    happens, then the reply `chat` would have returned.

    Why a second route rather than a flag on the first: /agents/chat has
    three callers and two of them (io_gateway_pipe, agents_tool) want one
    JSON object and nothing else. A streaming response is a different
    contract, so it gets a different path, and a caller that has not been
    taught about it is unaffected.

    The turn runs as a task and the queue is drained beside it, which is
    what lets a line reach the person while the tool loop it describes is
    still going. A failure here must cost the status lines and never the
    answer, so the task's exception is re-raised to the caller exactly as
    the plain route would raise it.
    """
    queue: asyncio.Queue = asyncio.Queue()
    done = object()

    async def work():
        # Read here rather than in the caller: a task gets its own copy of
        # the context, so a token set outside it could not be reset from
        # in here, and this is the context _chat_inner actually runs in.
        token = _choice_for_turn.set(await _choice_for(body))
        try:
            with agent_activity.main_chat(), \
                    agent_progress.reporting_to(queue.put_nowait):
                return await _chat_inner(body, x_internal_secret)
        finally:
            _choice_for_turn.reset(token)
            queue.put_nowait(done)

    task = asyncio.create_task(work())
    # If the person closes the tab mid-turn, sse_starlette closes this
    # generator and nobody is left to await the task. The turn is NOT
    # cancelled, deliberately: it may be halfway through sending an email,
    # and a half-done tool call is worse than an answer nobody reads. This
    # just collects the result so a failure after the reader has gone does
    # not surface as "Task exception was never retrieved".
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    try:
        while True:
            item = await queue.get()
            if item is done:
                break
            if isinstance(item, agent_progress.Shown):
                yield {"event": "artifact", "data": json.dumps({"line": str(item)})}
                continue
            yield {"event": "status", "data": json.dumps({"line": str(item)})}
        reply = await task
    except Exception:                                       # noqa: BLE001
        logger.warning("the main chat's streamed turn failed", exc_info=True)
        yield {"event": "error", "data": "{}"}
        return
    yield {"event": "reply", "data": json.dumps(reply)}


@router.post("/chat/stream")
async def chat_stream(body: ChatIn,
                      x_internal_secret: str = Header(default="")
                      ) -> EventSourceResponse:
    """`chat`, with the progress lines sent as they happen.

    The main chat used to go silent for the whole turn: 9.5s for "check my
    inbox" and 12.3s for an attachment an agent took, measured live on
    2026-10-29, with nothing on screen. This is how the pipe learns what to
    say during that wait.

    It does NOT stream the answer, on purpose. `agent_jev.reply_answers` can
    decide an agent's reply did not answer the question, and then it is
    discarded and the free model answers instead; `_assistant_failed` does
    the same for the assistant. Text that might still be thrown away must
    not already be on the person's screen.
    """
    _require_internal(x_internal_secret)
    # sse_starlette rather than a hand-rolled StreamingResponse, to match
    # the panel's stream (routes_agent_chat) and to get its ping, which is
    # what keeps a long tool loop from looking like a dead connection.
    # X-Accel-Buffering because a buffered event stream arrives all at once
    # at the end, which is exactly the silence this route exists to remove.
    return EventSourceResponse(
        _chat_events(body, x_internal_secret),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _chat_inner(body: ChatIn, x_internal_secret: str) -> dict:
    """The body of `chat`, so the main chat mark wraps all of it.

    On Auto (route_only) every tool call of the turn is collected, and a
    turn that really made a workflow or an automation gets the "Save as
    your skill" link under its answer (skill_offer). The panel and the
    other surfaces (route_only False) are untouched.
    """
    # What the person typed, so a creation can tell their own words from a
    # name the chat model added to the brief (creation_names, 2026-12-14).
    creation_names.heard(getattr(body, "user_email", ""), getattr(body, "messages", None))
    if not getattr(body, "route_only", False):
        return await _chat_turns(body, x_internal_secret)
    with (skill_offer.collecting() as made, agent_made.collecting() as agents,
          agent_made.collecting_drafts() as drafts, made_files.collecting() as files):
        out = await _chat_turns(body, x_internal_secret)
    out = _with_file_links(out, files)
    if drafts and not any(_held(t) for t in out.get("turns") or []):
        # Revisions of the same agent replace its earlier draft. This also
        # covers a preview produced while another approved action resumes.
        latest = {d["arguments"]["name"].strip().lower(): d for d in drafts}
        out = await _hold_agent_drafts(body, list(latest.values()))
    if out.pop("_agent_preview", False):
        # This is the service's exact approval question. Its instructions
        # can themselves mention something created or contain a skill link.
        return out
    return _with_skill_offer(_with_true_agent_claims(out, agents), made)


def _with_file_links(out: dict, files: list) -> dict:
    """`out` with a Download link under the last answer for each file a tool
    made in this turn (made_files, 2026-12-10). A held question gets none:
    nothing has run. Fails open: `out` as it came."""
    try:
        turns = out.get("turns")
        if not files or not isinstance(turns, list) or not turns:
            return out
        last = turns[-1]
        if not isinstance(last, dict) or _held(last) or not isinstance(last.get("answer"), str):
            return out
        new = turns[:-1] + [dict(last, answer=made_files.with_links(last["answer"], files))]
        return {**out, **_reply(new, out.get("queue"), out.get("marker", ""),
                                out.get("status", ""))}
    except Exception:                                       # noqa: BLE001
        logger.warning("could not add the Download links", exc_info=True)
        return out


def _with_true_agent_claims(out: dict, seen: list) -> dict:
    """`out` with an answer that says an agent was made, when this turn's
    create_agent calls only previewed one, replaced by the service's own
    preview (agent_made.checked, 2026-11-27: "Wren is created" after five
    previews and nothing made). Fails open: `out` as it came."""
    try:
        turns = out.get("turns")
        if not seen or not isinstance(turns, list) or not turns:
            return out
        new = [dict(t, answer=agent_made.without_agents_button(
                    agent_made.checked(t["answer"], seen), seen))
               if isinstance(t, dict) and isinstance(t.get("answer"), str)
               else t for t in turns]
        if new == turns:
            return out
        logger.info("an answer said an agent was made when none was; "
                    "the preview is shown instead")
        return {**out, **_reply(new, out.get("queue"), out.get("marker", ""),
                                out.get("status", ""))}
    except Exception:                                       # noqa: BLE001
        logger.warning("could not check the answer's agent claim",
                       exc_info=True)
        return out


def _with_skill_offer(out: dict, made: list[str]) -> dict:
    """`out` with skill_offer.LINK under the last turn's answer, when
    something was made, and with no other copy of it anywhere.

    The service owns the link. After one offer it is in the chat history,
    and a model can copy it into a later reply where nothing was made, so
    every copy a model wrote is taken out of every turn first
    (skill_offer.without_link), and the link is put back only under the
    last answer, only when `made` is not empty and that turn is not a held
    question (the call has not run yet, the person is being asked) and
    has an answer.

    `out` itself comes back when nothing changes, so a reply with no link
    and nothing made is untouched. Every key `_reply` does not rebuild is
    kept, and the caller's dict is not changed. Fails open: any surprise
    returns `out` as it came."""
    try:
        turns = out.get("turns")
        if not isinstance(turns, list) or not turns:
            return out
        new = [dict(t, answer=skill_offer.without_link(t["answer"]))
               if isinstance(t, dict) and isinstance(t.get("answer"), str)
               else t for t in turns]
        last = new[-1]
        answer = last.get("answer") if isinstance(last, dict) else None
        if (made and not _held(last) and isinstance(answer, str)
                and answer.strip()):
            new[-1] = dict(last, answer=skill_offer.with_link(answer))
        if new == turns:            # only answers can differ, so: no change
            return out
        return {**out, **_reply(new, out.get("queue"), out.get("marker", ""),
                                out.get("status", ""))}
    except Exception:                                       # noqa: BLE001
        logger.warning("could not add the Save as your skill link",
                       exc_info=True)
        return out


async def _chat_turns(body: ChatIn, x_internal_secret: str) -> dict:
    """Everything `_chat_inner` does, before the skill offer."""
    if not getattr(body, "route_only", False):
        return await _route_chat(body, x_internal_secret)
    key = _pending_key(_pin_key(body.chat_id, body.user_email))
    held = await _read_pending(key)
    text = agent_routing.last_user_text(body.messages)
    answer = agent_routing.answers_yes_or_no(text)
    previous = (body.messages[-2] if len(body.messages) >= 2
                and body.messages[-1].get("role") == "user" else {})
    previous_text = (agent_routing.last_user_text([dict(previous, role="user")])
                     if previous.get("role") == "assistant" else "")
    if held and held.get("agent_drafts"):
        if answer is None and agent_made.explicitly_confirms(text, held["agent_drafts"]):
            answer = True
        if answer is not None and previous_text.strip() == held.get("question"):
            await _clear_pending(key)
            if answer is False:
                names = ", ".join(d["arguments"]["name"] for d in held["agent_drafts"])
                return _reply([{"agent": None, "answer": "Cancelled creation of " + names + "."}])
            return await _confirm_agent_drafts(body, held["agent_drafts"])
        if answer is not None:
            return _reply([{"agent": None, "answer":
                "This reply does not match the pending agent preview. Ask to preview the draft again."}])
        await _clear_pending(key)
        held = None
    if answer is not None and previous_text.startswith(agent_made.PREVIEW_START):
        return _reply([{"agent": None, "answer":
            "That draft is no longer awaiting confirmation in this chat. Ask to preview it again."}])
    if answer is not None and agent_made.offered_draft(previous_text, recent_exchange(body.messages)):
        if held:
            return _reply([{"agent": None, "answer":
                "A different approval is pending in this chat. Ask to preview the agent again."}])
        if not answer:
            return _reply([{"agent": None, "answer": "Cancelled the agent draft."}])
        if _assistant_on() and "agent_builder" in await _every_tool_for(body.user_email):
            preview = await _assistant_reply(body, text, [], picked=["agent_builder"], draft_only=True)
            if preview is not None:
                return preview
        return _reply([{"agent": None, "answer": agent_made.NO_DRAFT}])
    if held is not None:
        await _clear_pending(key)
        same_person = (str(held.get("user_email") or "").lower()
                       == (body.user_email or "").lower())
        if answer is not None and same_person and held.get("agent_id"):
            # The question has a row too (agent_approvals): settled first,
            # so an answer already given on the Agents page is not run a
            # second time here.
            row_id = str(held.get("approval_id") or "")
            if row_id and not await agent_approvals.settle(
                    body.user_email, row_id, answer, agent_approvals.VIA_CHAT):
                return _reply([{"agent": None, "answer": ALREADY_ANSWERED,
                                "notes": []}], queue=[], marker="")
            out = await _resume_held(body, held, answer)
            if out is not None:
                return out
    elif answer is not None:
        # Nothing held in this chat, but a bare yes or no may be for a
        # question asked somewhere else: an automation's agent, or another
        # chat. One waiting question is answered; more than one is listed,
        # since "yes" says nothing about which.
        out = await _answer_waiting(body, answer)
        if out is not None:
            return out
    out = await _route_chat(body, x_internal_secret)
    for turn in out.get("turns") or []:
        if _held(turn):
            pending = dict(turn["pending"])
            who = turn.get("agent") if isinstance(turn.get("agent"), dict) else {}
            # The assistant carries no agent row by design, so without this
            # both the Agents page and the stored question would fall back
            # to its raw id and read "io-assistant wants to run:". The page
            # still needs to say where the question came from, and the
            # honest answer is the main chat rather than any agent.
            held_by = str(pending.get("agent_id") or "")
            asked_by = who.get("name")
            shown_as = (asked_by or ("Main chat"
                                     if main_assistant.is_assistant(held_by)
                                     else held_by))
            row = await agent_approvals.hold(
                body.user_email, held_by, shown_as, pending,
                agent_approvals.ORIGIN_CHAT, key,
                approval_question(asked_by if asked_by
                                  else (None if main_assistant.is_assistant(held_by)
                                        else held_by),
                                  pending.get("calls") or []))
            if row:
                pending["approval_id"] = row["id"]
            await _write_pending(key, pending)
            break
    return out


async def _hold_agent_drafts(body: ChatIn, drafts: list) -> dict:
    question = "\n\n".join(d["preview"] for d in drafts)
    if len(drafts) > 1:
        question += "\n\nCreate all of these agents?"
    key = _pending_key(_pin_key(body.chat_id, body.user_email))
    await _write_pending(key, {"agent_drafts": drafts, "question": question})
    return dict(_reply([{"agent": None, "answer": question}]), _agent_preview=True)


async def _confirm_agent_drafts(body: ChatIn, drafts: list) -> dict:
    if "agent_builder" not in await _every_tool_for(body.user_email):
        return _reply([{"agent": None, "answer": agent_made.UNAVAILABLE}])
    replies, revised = [], []
    for draft in drafts:
        args = draft["arguments"]
        # The user approved these exact arguments. No model participates
        # in this call, and the native tool gets only the user's identity.
        result = await execute_tool_call(
            {"function": {"name": "create_agent", "arguments": args}},
            body.user_email, ["agent_builder"])
        changed = agent_made.draft_from_result(args, result)
        if changed:
            revised.append(changed)
        else:
            replies.append(result)
    if revised:
        # A changed skill catalogue can produce a fresh service preview.
        # Ask for that version before saving anything it describes.
        if replies:
            revised[0] = dict(revised[0], preview="\n\n".join(replies + [revised[0]["preview"]]))
        return await _hold_agent_drafts(body, revised)
    if any(result.startswith("Made ") for result in replies):
        replies.append("[Open AI Agents](#aiui-open:ai-agents)")
    return _reply([{"agent": None, "answer": "\n\n".join(replies)}])


#: Said when a yes or no arrives for a question answered elsewhere already.
ALREADY_ANSWERED = "That was already answered, so nothing more was done."


async def _answer_waiting(body: ChatIn, approved: bool) -> dict | None:
    """A bare yes or no with nothing held in this chat: the one question
    waiting elsewhere, or a list of them. None when nothing waits and the
    message goes on to be routed as usual."""
    waiting = await agent_approvals.pending_for(body.user_email)
    if not waiting:
        return None
    if len(waiting) > 1:
        lines = ["More than one question is waiting, so I did not guess which "
                 "you meant:"]
        for w in waiting:
            lines.append("- %s: %s" % (w.get("agent_name") or w.get("agent_id"),
                                       (w.get("question") or "").split("\n")[0]))
        lines.append("Answer them on the Agents page under Automation.")
        return _reply([{"agent": None, "answer": "\n".join(lines), "notes": []}],
                      queue=[], marker="")
    import routes_approvals
    out = await routes_approvals.decide(body.user_email, waiting[0]["id"], approved,
                                        agent_approvals.VIA_CHAT)
    turn = {"agent": out.get("agent"), "answer": out.get("answer") or "",
            "notes": out.get("notes") or []}
    return _reply([turn], queue=[], marker="")


async def _resume_held(body: ChatIn, held: dict, approved: bool) -> dict | None:
    """The held call, run or refused as the person said, as a reply. None
    when it could not be resumed, and the message is routed as usual."""
    agent_id = str(held.get("agent_id"))
    try:
        result = await _resume_turn(
            user_email=body.user_email, agent_id=agent_id,
            conversation=held.get("conversation") or [],
            calls=held.get("calls") or [], approved=approved)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not resume the held approval", exc_info=True)
        return None
    if main_assistant.is_assistant(agent_id):
        who = {"id": agent_id, "name": main_assistant.NAME}
    else:
        agents = await _agents_for(body.user_email)
        row = next((a for a in agents if str(a.get("id") or "") == agent_id), {})
        who = {"id": agent_id, "name": row.get("name") or agent_id}
    turn = dict(result, agent=who)
    if not _held(turn) and main_assistant.is_assistant(agent_id):
        turn["agent"] = None
    return _reply([turn], queue=[], marker="")


async def _rule_for_agent(body: ChatIn, text: str, agents: list[dict],
                          named: list[dict]) -> dict | None:
    """The assistant setting up an automation for an agent this message
    names, or None to let that agent answer. Never raises.

    "When an email from Ana comes in, have Kai summarise it" names Kai and is
    not for him: it asks for a rule he does the work of later. Sent to him, a
    read only agent answered that it may not create automations (live,
    2026-12-07). Jev is asked only when the words already read like a rule,
    and only about this one tool: _tool_pick falls back to the tools this
    chat used a moment ago, which would make every later question a rule.
    """
    try:
        if not agent_routing.rule_for(text, named):
            return None
        if not _assistant_on() or not agent_llm.can_run(main_assistant.agent()):
            return None
        if "automations" not in await _every_tool_for(body.user_email):
            return None
        if not await agent_jev.pick_tools(body.user_email, text, ["automations"]):
            return None
        picked = list(await _tool_pick(body, text) or [])
        if "automations" not in picked:
            picked.append("automations")
        return await _assistant_reply(body, text, agents, picked=picked)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not check for a rule; the named agent answers",
                       exc_info=True)
        return None


async def _route_chat(body: ChatIn, x_internal_secret: str = "") -> dict:
    """Who should answer this message, one turn each.

    Returns {"turns": [...]}. A turn with agent=None is the caller's cue that
    IO answered for itself. Naming more than one agent runs them in spoken
    order, one at a time never in parallel, because each turn can run tools
    and this box has 3.8GB of RAM. The caller holds no routing logic so that
    Discord, Telegram and the web chat all decide this the same way.
    """
    _require_internal(x_internal_secret)
    key = _pin_key(body.chat_id, body.user_email)
    text = agent_routing.last_user_text(body.messages)
    forced = str(getattr(body, "agent_id", None) or "").strip()

    if not forced and (agent_routing.wants_release(text)
                       or await _jev_release(key, body.user_email, text)):
        await _clear_pin(key)
        turns = [{"agent": None, "answer": RELEASED, "notes": []}]
        return _reply(turns, queue=[], marker="")

    agents = await _agents_for(body.user_email)
    if forced:
        # The message was sent to this agent's own model: it is the one
        # addressed, as surely as a name at the start of the sentence.
        named = [a for a in agents if str(a.get("id") or "") == forced]
        if not named:
            turns = [{"agent": None, "answer": NOT_YOUR_AGENT, "notes": []}]
            return _reply(turns, queue=[], marker="")
    else:
        named = _mentioned(text, agents,
                           route_only=bool(getattr(body, "route_only", False)))

    if named and not forced and getattr(body, "route_only", False):
        ruled = await _rule_for_agent(body, text, agents, named)
        if ruled is not None:
            # Their next message answers the assistant, not an agent this
            # chat was talking to before.
            await _clear_pin(key)
            return ruled

    if named:
        # Naming agents switches rather than stacking: the LAST one named is
        # who a follow up with no name goes to, so "actually ada, you take
        # this" hands over cleanly even when Mia was also named.
        names = [a.get("name") for a in agents if a.get("name")]
        # Once for the message, not once per agent: naming two agents runs two
        # turns about one question, and the account has not changed between
        # them.
        graph, now = await asyncio.gather(
            agent_graph.graph_block(body.user_email, text),
            clock_for(body.user_email))
        speakers = named[:1] if getattr(body, "first_only", False) else named
        # Each agent is announced as its own turn starts, not all at once
        # up front: they run one at a time (3.8GB box), so saying all three
        # names immediately would claim work that has not begun.
        turns = []
        for agent in speakers:
            agent_progress.say(
                agent_progress.answering_line([agent.get("name")]))
            turns.append(await _turn_for(body.user_email, agent, body.messages,
                                         names, roster=agents, graph=graph,
                                         now=now))
        # An approval interrupts the round for the agent that asked: the
        # pin goes to the one who is waiting, not to the last one named,
        # so the person's yes or no reaches them.
        #
        # Everybody else still speaks. Withholding the marker here as
        # well used to drop every other addressed agent for good: "hi
        # team, delete the stale rows" with Ada on Ask had Ada ask, and
        # Mia never spoke and was never mentioned. Pausing Ada is the
        # point; silently losing Mia was not.
        first_pending = bool(turns) and isinstance(turns[0].get("pending"), dict) \
            and bool(turns[0]["pending"].get("calls"))
        first_only = bool(getattr(body, "first_only", False))
        queue = [a["id"] for a in named[1:]] if first_only else []
        ids = [a["id"] for a in named] if queue else []
        spoke = agent_progress.answered_by([a.get("name") for a in speakers])
        if first_pending:
            await _write_pin(key, named[0]["id"])
            return _reply(turns, queue=queue, marker=turns_marker(ids),
                          status=spoke)
        await _write_pin(key, named[-1]["id"])
        return _reply(turns, queue=queue, marker=turns_marker(ids),
                      status=spoke)

    pinned_id = await _read_pin(key)
    agent = next((a for a in agents if a.get("id") == pinned_id), None)
    if pinned_id and agent is None:
        # Deleted, or renamed out from under the pin. Fail closed to no
        # agent rather than erroring on every message from here on. Falls
        # through to IO below rather than returning here: a stale pin is
        # an accident the person did not cause, so they get a real answer
        # to what they actually typed, not silence.
        await _clear_pin(key)

    if agent is None:
        # A skill asked for by name ("run the weekly review") is a job for
        # the one agent that was given it: its steps are in that agent's
        # brief and in nobody else's. Two agents with the skill leave it to
        # Jev below. Above the subject rung, as in the ladder:
        # "weekly" is also a schedules word. Read from disk through a cache, so this costs nothing.
        # Not in the main chat unless the owner turned it back on: a skill
        # name is still not a mention.
        if not (getattr(body, "route_only", False)
                and not _agents_may_take_unnamed()):
            skilled = agent_routing.skill_owner(text, agents,
                                                agent_skills.load_all())
            if skilled is not None:
                agent = skilled

    if agent is None:
        # Nobody named and nobody pinned. Before handing this to IO, the same
        # ladder the panel uses gets a look: if exactly one agent owns the
        # subject, "anything unread in my inbox" is a question for the one
        # agent with the mailbox, not a question for a general model that
        # cannot see it. Only when it is unambiguous, so a room where two
        # agents read email still falls through.
        # Same in the main chat. This is the rung with a real cost: "anything
        # unread in my inbox" now goes to a model that cannot read the inbox.
        # Naming the agent still works, and so does AGENTS_ANSWER_UNNAMED=1.
        if not (getattr(body, "route_only", False)
                and not _agents_may_take_unnamed()):
            owner = agent_routing.domain_owner(text, agents)
            if owner is not None:
                agent = owner

    if agent is None:
        # Nobody named, pinned or obviously owning the subject. Before the
        # general model answers, Jev (agent_decider) is asked whether this
        # is one agent's to take, and which: "chase the overdue invoices"
        # with a Finance agent on the team goes to Finance rather than to a
        # free model that cannot see the books. Only when Jev is sure, and
        # only when the reply then answers the message (agent_jev): a pick
        # that did not pan out costs the person nothing but a moment, and
        # the message goes on exactly as before. This is what puts Jev in
        # the main chat (2026-10-26): the Auto pipe asks here first.
        if getattr(body, "route_only", False):
            # On Auto the two questions Jev is asked, "is this one agent's"
            # and "which tools would the assistant need", do not depend on
            # each other, so they are asked side by side (2026-10-28): one
            # wait, not two. Nothing picked either way means the free model
            # answers at once, which is what an ordinary question deserves.
            # _tool_pick still runs: it picks TOOLS for the assistant, which
            # is the free model with hands, not an agent speaking as itself.
            #
            # The third, "which apps fit, connected or not", is the triage
            # agent (2026-11-12): independent of both, so asked beside them.
            chosen, picked, triage = await asyncio.gather(
                (_jev_decision(body, text, agents)
                 if _agents_may_take_unnamed() and not skill_offer.is_ask(text)
                 else _none()),
                _tool_pick(body, text),
                _triage_pick(body, text))
            if chosen is not None:
                answered = await _jev_answer(body, text, agents, chosen)
                if answered is not None:
                    return answered
            helped = await _assistant_reply(body, text, agents, picked=picked,
                                            triage=triage)
            if helped is not None:
                return helped
        else:
            picked = await _jev_pick(body, text, agents)
            if picked is not None:
                return picked

    if agent is None and getattr(body, "route_only", False):
        # The caller will answer for itself. Saying so with an empty list
        # rather than an IO answer is what keeps the Auto pipe from asking
        # IO, which would ask Auto, which would ask here again.
        #
        # What the person said here is still worth remembering (2026-11-13,
        # Lukas: "something we mentioned 10 chats ago ... it should still be
        # able to find it"). Detached, never awaited.
        _remember_free_turn(body, text)
        return _reply([], queue=[], marker="")

    if agent is None:
        # IO speaking for itself. Done here rather than in the pipe because
        # the pipe holds no Open WebUI credentials, and this service already
        # mints a per-user token for every agent turn.
        try:
            answer = await _answer_as_io(body.user_email, body.messages)
        except Exception:                                   # noqa: BLE001
            logger.warning("the base model did not answer", exc_info=True)
            answer = IO_DOWN
        turns = [{"agent": None, "answer": answer, "notes": []}]
        return _reply(turns, queue=[], marker="")

    # A follow up keeps the agent awake. Without this the pin would run out
    # five minutes after the agent was last NAMED, mid conversation.
    names = [a.get("name") for a in agents if a.get("name")]
    # The pinned agent, the skill owner or the subject owner: the person
    # did not name anybody this time, so saying who picked the message up
    # matters more here than where they did.
    agent_progress.say(agent_progress.answering_line([agent.get("name")]))
    turn = await _turn_for(body.user_email, agent, body.messages, names,
                           roster=agents,
                           graph=await agent_graph.graph_block(
                               body.user_email, text))
    await _write_pin(key, agent["id"])
    return _reply([turn], queue=[], marker="",
                  status=agent_progress.answered_by([agent.get("name")]))
