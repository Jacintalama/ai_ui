"""Saved agent-panel conversations, and the per-user working session.

Split out of routes_agent_chat so that module stays about HTTP and the round,
and so tests can swap the whole store for a dict the way
tests/test_routes_fusion_page.py does.

The in-memory session is the working copy; the row is the durable one. This
mirrors routes_fusion_page, which has run that arrangement in production since
2026-07-15.
"""
import json
import logging
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text

import agent_chat_replies
from db import session

log = logging.getLogger(__name__)

#: Drop a working session idle longer than this. Same value as the Fusion page.
SESSION_IDLE_SECONDS = 2 * 60 * 60


@dataclass
class RoomSession:
    """One person's working copy of an agent-panel conversation."""

    messages: list[dict] = field(default_factory=list)
    #: Notes standing in for the turns that no longer fit the budget. The
    #: room is permanent, so an agent has to keep knowing what was agreed
    #: this morning after the words themselves have been folded away.
    summary: str = ""
    #: How many turns the summary already covers, so the same ones are not
    #: summarised again on every message.
    summarised_upto: int = 0
    #: agent_id -> the held payload from routes_agent_turn._pending_payload.
    #: Server side only: it carries the held conversation and the owner's
    #: email, neither of which may ever reach a browser.
    pending: dict[str, dict] = field(default_factory=dict)
    streaming: bool = False
    #: Messages typed while a round was running. The round drains them when it
    #: finishes, so exactly one round ever runs, and nobody is told to wait.
    #: They are NOT in `messages` yet: the running round is appending answers
    #: as it goes, and putting an unanswered question in the middle of that
    #: would interleave it into a reply still being written.
    queued: list[str] = field(default_factory=list)
    #: One id per entry in `queued`, in the same order, popped in lockstep.
    #: A queued message's turn is drawn on the page the moment it is sent
    #: (out of band, see agent_chat_send), before the round that will answer
    #: it ever runs, so that id has to be decided at send time and carried
    #: here until the drain reaches it. Reusing a fresh id at drain time
    #: instead would answer a turn the browser never rendered with that id.
    queued_turn_ids: list[str] = field(default_factory=list)
    #: turn id -> what a queued message carried for its bubble (name, kind,
    #: preview), put on the message when the drain reaches it. Without it
    #: a queued picture lost its preview once answered (2026-10-29).
    queued_attached: dict[str, list] = field(default_factory=dict)
    #: turn id -> the pictures sent with that message ({name, url}), for the
    #: round that answers it, which hands them to its agents. Memory only,
    #: never saved, and dropped when that round ends.
    pictures: dict[str, list] = field(default_factory=dict)
    #: turn id -> {"meet": True, "words": typed} for a message sent from the
    #: meeting while a round was running; put on its turn when it is drained.
    queued_meet: dict[str, dict] = field(default_factory=dict)
    last_used: float = field(default_factory=time.time)
    #: The saved conversation this session is working on, or None before the
    #: first message has been sent.
    chat_id: str | None = None
    #: Bumped on New chat. A running round captures it and refuses to write
    #: back when it changed, so an abandoned round cannot be stapled onto a
    #: conversation the person has since replaced.
    generation: int = 0
    #: The turn the round in flight is answering. Read fresh by _run_round on
    #: every entry to its loop, and updated by whoever is about to start a
    #: new round (the send route for the first message, the drain loop for a
    #: queued one), so every streamed fragment can name the turn it belongs
    #: to instead of relying on where it happens to sit in the DOM.
    turn_id: str = ""


#: Keyed by the person AND who they are talking to: (email, agent_id), with
#: agent_id None for the shared room. One room per person as before, plus one
#: private conversation per agent they own.
_SESSIONS: dict[tuple[str, str | None], RoomSession] = {}


def sweep(now: float | None = None) -> None:
    """Drop sessions idle longer than the TTL. Called lazily on access."""
    now = time.time() if now is None else now
    stale = [k for k, s in _SESSIONS.items()
             if now - s.last_used > SESSION_IDLE_SECONDS]
    for k in stale:
        del _SESSIONS[k]


def get_session(email: str, agent_id: str | None = None) -> RoomSession:
    """This person's working copy of one conversation.

    `agent_id` None is the shared room, where every agent hears everything.
    A value is a private conversation with that one agent: nobody else reads
    it and nobody else answers in it.
    """
    sweep()
    key = (email, agent_id or None)
    s = _SESSIONS.get(key)
    if s is None:
        s = RoomSession()
        _SESSIONS[key] = s
    s.last_used = time.time()
    return s


def session_holding(email: str, ask_id: str) -> RoomSession | None:
    """Whichever of this person's conversations is waiting on `ask_id`.

    A question is asked in one conversation (the room, or a private chat)
    and answered by a click in the browser. The click says which
    conversation it was made in, but the page can be showing a different
    one than the question was asked in: Yes on a private chat used to look
    the question up in the room and tell the person it was no longer
    waiting (2026-10-16). Ask ids are unique, so the question itself says
    where it lives. Only this person's sessions are searched, so nobody can
    answer a stranger's question by guessing its id.
    """
    for (owner, _agent), s in _SESSIONS.items():
        if owner == email and ask_id in s.pending:
            return s
    return None


def title_from(message: str) -> str:
    """A conversation's name in the list, taken from its opening message."""
    one_line = " ".join((message or "").split())
    if not one_line:
        return "New chat"
    if len(one_line) <= 48:
        return one_line
    return one_line[:47].rstrip() + "…"


async def create_chat(email: str, title: str, s: RoomSession,
                      agent_id: str | None = None) -> str:
    chat_id = str(uuid.uuid4())
    async with session() as db:
        await db.execute(
            text("INSERT INTO tasks.agent_chats "
                 "(id, user_email, agent_id, title, messages, summary, pending) "
                 "VALUES (:id, :email, :agent_id, :title, "
                 "CAST(:messages AS JSONB), :summary, CAST(:pending AS JSONB))"),
            {"id": chat_id, "email": email, "agent_id": agent_id or None,
             "title": title,
             "messages": json.dumps(s.messages), "summary": s.summary,
             "pending": json.dumps(s.pending)})
        await db.commit()
    return chat_id


def place_job_message(messages: list[dict], message: dict) -> None:
    # A user message at the tail is still waiting for its stream to start.
    at = len(messages)
    while at and messages[at - 1].get("role") == "user":
        at -= 1
    messages.insert(at, message)


async def save_chat(email: str, s: RoomSession) -> None:
    """Write the session back to its row.

    Scoped by user_email, so a known conversation id alone is never enough to
    write into somebody else's conversation.
    """
    if not s.chat_id:
        return
    for i, reply_id, _, _ in agent_chat_replies.completed(s.chat_id, s.messages):
        s.messages[i].setdefault("reply_id", reply_id)
    async with session() as db:
        messages = s.messages
        plans = {m["job_id"] for m in messages if m.get("role") == "job" and m.get("job_id")}
        if plans:
            # A worker can publish between this session's last read and save.
            # Lock the same row as finish_private_step; a clear has no plan to merge.
            posted = (await db.execute(text("""
                SELECT jsonb_path_query_array(messages,
                    '$[*] ? (@.private_sources == true && exists(@.job_id) && exists(@.reply_id))')
                FROM tasks.agent_chats WHERE id=:id AND user_email=:email FOR UPDATE
            """), {"id": s.chat_id, "email": email})).scalar_one_or_none()
            if messages is not s.messages:
                return
            present = {m.get("reply_id") for m in messages}
            for reply in posted or []:
                if reply["job_id"] in plans and reply["reply_id"] not in present:
                    place_job_message(messages, reply)
                    present.add(reply["reply_id"])
        await db.execute(
            text("UPDATE tasks.agent_chats "
                 "SET messages = CAST(:messages AS JSONB), "
                 "summary = :summary, "
                 "pending = CAST(:pending AS JSONB), updated_at = now() "
                 "WHERE id = :id AND user_email = :email"),
            {"messages": json.dumps(s.messages), "summary": s.summary,
             "pending": json.dumps(s.pending), "id": s.chat_id,
             "email": email})
        await db.commit()


async def newest_chat(email: str, agent_id: str | None = None) -> dict | None:
    """This person's conversation.

    The panel keeps one permanent room rather than a list, so there is only
    ever one row that matters. Ordered anyway, because a database that once
    held two should hand back the one still being used rather than whichever
    it happened to find.
    """
    async with session() as db:
        row = (await db.execute(
            text("SELECT id, title, messages, summary, pending "
                 "FROM tasks.agent_chats WHERE user_email = :email "
                 # NOT DISTINCT FROM rather than =: the room's agent_id is
                 # NULL and NULL = NULL is never true, so = would find no
                 # room at all.
                 "AND agent_id IS NOT DISTINCT FROM :agent_id "
                 "ORDER BY updated_at DESC LIMIT 1"),
            {"email": email, "agent_id": agent_id or None})).mappings().first()
    return dict(row) if row else None


async def list_chats(email: str) -> list[dict]:
    async with session() as db:
        rows = (await db.execute(
            text("SELECT id, title FROM tasks.agent_chats "
                 "WHERE user_email = :email ORDER BY updated_at DESC LIMIT 100"),
            {"email": email})).mappings().all()
    return [dict(r) for r in rows]


async def load_chat(email: str, chat_id: str) -> dict | None:
    async with session() as db:
        row = (await db.execute(
            text("SELECT id, title, messages, summary, pending "
                 "FROM tasks.agent_chats WHERE id = :id AND user_email = :email"),
            {"id": chat_id, "email": email})).mappings().first()
    return dict(row) if row else None


async def delete_chat(email: str, chat_id: str) -> None:
    async with session() as db:
        await db.execute(
            text("DELETE FROM tasks.agent_chats "
                 "WHERE id = :id AND user_email = :email"),
            {"id": chat_id, "email": email})
        await db.commit()
