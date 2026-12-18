"""The agent chat panel on the AI Agents page.

One message, one answer per agent in the room, each in its own bubble. The
panel draws its own messages, so a reply being its own message is not a trick
played on somebody else's renderer, which is what the previous attempt was and
why it failed.

Shape copied from routes_fusion_page: server-rendered fragments, vendored
HTMX, a per-user in-memory working session over a durable row, and one SSE
stream per turn. All routes sit under /tasks, already routed to this service
end to end, so nothing outside this service changes.
"""
import asyncio
import contextlib
import json
import logging
import os
import uuid

from fastapi import (APIRouter, Depends, File, Form, HTTPException, Request,
                     UploadFile)
from fastapi.responses import HTMLResponse
from sse_starlette.sse import EventSourceResponse

import agent_chat_replies
import agent_evidence
import agent_reply_feedback
import agent_chat_render as render
import agent_chat_store as store
from auth import CurrentUser, current_user
import agent_access
import agent_activity
import agent_attach
import agent_escalation
import agent_events
import agent_graph
import agent_job_plan
import agent_job_store as job_store
# The worker imports this module back, lazily inside its functions
# (agent_job_worker._room), so this top-level import is the only one of the
# pair and the two never form an import cycle.
import agent_job_worker
import agent_decider
import agent_jev
import agent_job_triage
import agent_minutes
import events_out
import agent_routing
import agent_skills
from agent_runner import (CHANNEL_HTTP_TIMEOUT_SECONDS, FREE_POOL_EXHAUSTED,
                          ROUTER_EXHAUSTED, _chat)
from routes_agent_turn import (AGENT_ON_CALLBACK_MODEL, _agents_for,
                               _resolve_agent, _resume_turn,
                               _turn_failed_sentence, _turn_for, clock_for)
from routes_agents import _pending_for_page

log = logging.getLogger(__name__)

router = APIRouter()
router.include_router(agent_reply_feedback.router)

#: Roughly how much conversation a round hands each agent, in characters.
#: Everything fits until it does not: the point of one permanent room is that
#: an agent still knows what was said this morning. When the conversation
#: outgrows this, the oldest part is summarised rather than thrown away, so
#: the words go but the sense stays.
HISTORY_BUDGET_CHARS = 24000

#: How much of the budget a summary is allowed to take back.
SUMMARY_BUDGET_CHARS = 4000

#: What an agent says when it has nothing to add. A pass costs one model call
#: and produces no bubble, which is the price of everybody listening.
PASS_TOKEN = agent_routing.PASS_TOKEN

#: Said when ONE agent, asked directly, answers with the pass token it was
#: never offered. Worded after what the room says when everybody passes,
#: because it is the same thing happening to one agent instead of all of them.
NOTHING_TO_ADD = "%s had nothing to add to that."

#: Said when a whole round passes, and the one re-asked without the option
#: passes again. See the fallback at the end of the round.
NOBODY_TO_ADD = "Nobody had anything to add to that."

#: Given to an agent nobody named. Everyone hears every message; only the ones
#: with something worth saying answer.
PASS_INSTRUCTION = (
    "You are one of several assistants in this room, and the message above was "
    "not addressed to you by name. Everyone heard it, and the person wants an "
    "answer, not one answer per assistant. "
    "Unless you can do something about this particular message, or know "
    "something specific about it the others would miss, reply with exactly "
    "PASS and nothing else. "
    "In particular, PASS on a greeting, a thank you, or anything else that "
    "needs no work: one of you will say hello, and it does not have to be "
    "you. Never reply merely to say that you are here, that you are "
    "available, or to ask what they need. If your answer would be true of "
    "every assistant in the room, it is not worth saying.")

#: Asked of one agent when the conversation outgrows the budget.
SUMMARY_INSTRUCTION = (
    "Summarise the conversation above for your own future reference. Keep what "
    "was decided, what the person asked for, any names, numbers and "
    "commitments, and anything still open. Drop pleasantries. Write it as "
    "notes, not as a reply to anybody.")

#: The off switch for team jobs. Off, every message takes the path it took
#: before jobs existed: no triage call, no plan card. Read once at import.
JOBS_ENABLED = os.environ.get("AGENT_JOBS_ENABLED", "true").lower() != "false"

#: The routes that put a message to the whole team, and so the only ones the
#: lead triages. A named agent, a follow on, the owner rung and an approval
#: were each put to one agent on purpose, and a plan would overrule that.
TEAM_ROUTES = {agent_routing.ROUTE_ROOM, agent_routing.ROUTE_COLLECTIVE,
               agent_routing.ROUTE_MEETING}

#: The fewest words a team message needs before the lead is asked whether
#: it is a job. Every triage is a model call the person waits on before
#: anybody answers, and a greeting or a thank you ("hi team", "thanks
#: everyone", "good morning all") is never several pieces of work. Four,
#: not more, because a real job can be that short: "prepare the weekly
#: summary", "plan the team offsite".
MIN_TRIAGE_WORDS = 4


def _now_iso() -> str:
    """When a message was said, stored with it (2026-10-16). The thread
    shows it on hover and puts a day line between messages from different
    days, the way a messenger does. A message saved before this field
    existed has none and is drawn without a time."""
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _ask_id() -> str:
    """A name for one question an agent asked.

    Not the agent's id. The same agent can be waiting on two answers at once
    if a second message goes out while the first question is unanswered, and
    keying on the agent would have the second overwrite the first: a held
    conversation discarded without anybody being told, and two Yes buttons on
    the page pointing at the same element.
    """
    return uuid.uuid4().hex


def _turns_of(messages: list[dict]) -> list[dict]:
    """The conversation as a model should see it: role and content only.

    agent_id and agent_name are ours, for drawing the bubbles, and mean
    nothing to a model. Empty turns are dropped because empty content is
    rejected upstream, and bookkeeping roles fall out here too.
    """
    out = []
    for m in messages or []:
        if m.get("private_sources"):
            # A quoted answer stays visible to the owner, but never becomes
            # another agent's evidence, memory, or room summary.
            continue
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            out.append({"role": role, "content": content})
    return out


def _weight(turns: list[dict]) -> int:
    return sum(len(t.get("content") or "") for t in turns)


def _split_for_budget(turns: list[dict]) -> tuple[list[dict], list[dict]]:
    """(what to summarise, what to send verbatim).

    Walks back from the newest turn, keeping whole turns until the budget is
    spent. The message being answered is the point of the round, so it is
    never on the wrong side of the split however long it is.
    """
    if _weight(turns) <= HISTORY_BUDGET_CHARS:
        return [], list(turns)
    keep: list[dict] = []
    spent = 0
    for turn in reversed(turns):
        cost = len(turn.get("content") or "")
        if keep and spent + cost > HISTORY_BUDGET_CHARS:
            break
        keep.append(turn)
        spent += cost
    keep.reverse()
    older = turns[:len(turns) - len(keep)]
    # Widen to the newest user message if the split landed above it.
    newest_user = max((i for i, t in enumerate(turns) if t["role"] == "user"),
                      default=None)
    if newest_user is not None and newest_user < len(older):
        keep = turns[newest_user:]
        older = turns[:newest_user]
    return older, keep


def _history_for_round(messages: list[dict], summary: str = "") -> list[dict]:
    """The conversation every agent in this round sees. Built ONCE.

    A summary of everything older rides in front as an ordinary assistant
    turn, because that is a shape every backend accepts and it reads to the
    model as something already known rather than as an instruction.
    """
    _, keep = _split_for_budget(_turns_of(messages))
    if not summary:
        return keep
    head = {"role": "assistant",
            "content": "Notes on everything said earlier:\n" + summary}
    return [head] + keep


def _with_pictures(history: list[dict], pictures: list[dict]) -> list[dict]:
    """The history with `pictures` on its newest message from the person,
    the one this round answers. A copy: the stored messages stay words."""
    if not pictures:
        return history
    out = list(history)
    for i in range(len(out) - 1, -1, -1):
        if out[i].get("role") == "user":
            out[i] = dict(out[i], content=agent_attach.with_pictures(out[i].get("content"), pictures))
            break
    return out


def _drop(messages: list[dict], marker: dict) -> None:
    """Remove `marker` by identity.

    Not list.remove, which matches by equality: two empty bookkeeping dicts
    compare equal, so remove() can delete the wrong one.
    """
    for i, m in enumerate(messages):
        if m is marker:
            del messages[i]
            return


def _clear_awaiting(messages: list[dict], ask_id: str) -> None:
    """Take one answered question off the stored message, so a replayed
    conversation does not offer Yes and No on something already decided.

    Matched on the question, not on the agent: an agent with two questions
    outstanding must not have both of them cleared by one answer.
    """
    for m in messages:
        awaiting = m.get("awaiting")
        if isinstance(awaiting, dict) and awaiting.get("ask_id") == ask_id:
            m.pop("awaiting", None)
            m["approval_request"] = True


def _name_for(agent_id: str, agents: list[dict]) -> str:
    for a in agents:
        if str(a.get("id")) == agent_id:
            return str(a.get("name") or agent_id)
    return agent_id


def _is_pass(answer: str) -> bool:
    """An agent declining to speak. agent_routing.is_pass says what counts,
    so the room and agent_runner's paid move can never disagree again."""
    return agent_routing.is_pass(answer)


def _failure_reason(name: str, answer: str) -> tuple[str, str] | None:
    """The reason and fix for a failed turn, or None when the answer is real.

    _turn_for never raises: one agent blowing up must not cost the others
    their answer. So a failure comes back as an ordinary answer string, and
    this is the only place that recognises one, whichever of the two calls a
    round makes produced it (the per-agent loop, or the everybody-passed
    fallback that calls _turn_for a second time). One helper rather than the
    comparison written out twice, so a third failure sentence only has to be
    added once. Two are recognised today; a stale model cache is not among
    them, because it refreshes and retries inside _turn_for and never
    surfaces a sentence of its own to match on. fix is "" when there is
    nothing more specific to say than the reason itself.
    """
    if answer == _turn_failed_sentence(name):
        return render.GENERIC_FAILURE_REASON, ""
    if answer == ROUTER_EXHAUSTED:
        return ("The free models are all busy right now.",
               "This agent is set to Auto (Free). Choosing a specific "
               "model on its card fixes this.")
    if answer == AGENT_ON_CALLBACK_MODEL:
        return ("This agent is set to a model that cannot run an agent.",
               "Auto (Free) and IO both hand the question back to your "
               "agents, so an agent set to one would answer itself forever. "
               "Pick a specific model on the agent's card.")
    return None


def _failure_fragment(messages: list[dict], tid: str, name: str, answer: str,
                      reason: str, fix: str) -> str:
    """Records one failed turn and returns what to stream for it.

    Shared by the per-agent loop and the everybody-passed fallback so the
    stored message and the streamed fragment can only ever agree with each
    other, in both callers, rather than being built twice and drifting.
    """
    msg = {"role": "failure", "agent_name": name, "content": answer,
          "reason": reason}
    if fix:
        msg["fix"] = fix
    messages.append(msg)
    return render.into_turn(tid, render.failure(name, reason, fix))


def _finished_reply(agent_id, name, answer, question, **fields):
    return {"role": "assistant", "at": _now_iso(), "agent_id": agent_id,
            "agent_name": name, "content": answer, "feedback_question": question,
            "reply_id": uuid.uuid4().hex, **fields}


def _question_events(messages: list[dict], pending: dict, tid: str,
                     agent_id: str, name: str, answer: str,
                     answering: str | None,
                     raw_pending: object, private_sources=False) -> list[dict] | None:
    """Records an agent that stopped to ask, and returns what to stream for
    it, or None when this turn did not ask anything.

    Shared by the per-agent loop and the everybody-passed fallback, for the
    same reason _failure_fragment is: a turn that stops to ask comes back
    with a pending payload and, usually, no answer at all
    (routes_agent_turn._pending_payload), and a caller that only reads the
    answer throws the question away. The fallback did exactly that and told
    the person nobody had anything to add, while Rex's run sat at waiting
    (production, 2026-09-16 13:37:56 UTC).
    """
    page_pending = (_pending_for_page(raw_pending)
                    if isinstance(raw_pending, dict) else None)
    if not page_pending:
        return None
    # Hold the full payload server side: it carries the held conversation and
    # the owner's email, neither of which belongs in a browser. The browser
    # gets the calls only.
    #
    # Keyed by the question, not by the agent. One agent can be waiting on
    # two answers at once, and keying by the agent would have the second
    # question quietly replace the first.
    ask_id = _ask_id()
    pending[ask_id] = dict(raw_pending, feedback_question=agent_chat_replies.question_text(
        agent_routing.last_user_text(messages)))
    awaiting = dict(page_pending)
    awaiting["ask_id"] = ask_id
    messages.append({"role": "assistant", "at": _now_iso(), "agent_id": agent_id,
                     "agent_name": name, "content": answer,
                     "replying_to": answering,
                     "awaiting": awaiting, "private_sources": private_sources})
    events = []
    if answer:
        events.append({"event": "message",
                       "data": render.into_turn(tid, render.agent_bubble(
                           name, answer, answering, at=_now_iso(), agent_id=agent_id))})
    events.append({"event": "message",
                   "data": render.into_turn(tid, render.approval_bubble(
                       name, ask_id, page_pending["calls"]))})
    return events


def _speakers_for(text: str, agents: list[dict], last_speaker: dict | None = None,
                  has_pending: bool = False) -> tuple[list[dict], bool]:
    """Who answers this message, and whether they are allowed to pass.

    The rule itself is agent_routing.choose_speakers, which the Discord and
    Telegram gateway uses too, so a question asked in the panel reaches the
    same agent as the same question asked in a channel. This wrapper keeps the
    panel's own two-value shape and drops the reason.

    `last_speaker` and `has_pending` are what let the ladder tell a follow on
    from a new subject, and an answer from a question. Both default to the old
    behaviour so a caller that knows neither still gets named-or-everybody.
    """
    speakers, may_pass, _why = agent_routing.choose_speakers(
        text, agents, last_speaker=last_speaker, has_pending=has_pending,
        skills=agent_skills.load_all())
    return speakers, may_pass


def _is_a_meeting(speakers) -> bool:
    """More than one agent answering the same message.

    Pure, so the rule is testable against the real routing ladder without a
    session, a database or a model.

    Reported live 2026-10-08: chatting with the whole team put nobody in the
    meeting room. Only the explicit "everyone answer:" wording counted, and
    a plain "hey" to the room is ROUTE_ROOM. But every rung that reaches the
    whole room convenes the team just as much; what separates ROOM and
    COLLECTIVE from MEETING is whether an agent may PASS, which is a
    different question from who was ASKED.

    One speaker is never a meeting however it was routed, which is what
    keeps NAMED, CONTINUATION, OWNER and APPROVAL out of the room.
    """
    return len(speakers or []) > 1


def _last_speaker(messages: list[dict], agents: list[dict]) -> dict | None:
    """The agent that answered most recently, if it is still one of these.

    Used only when everybody passed. Carrying on with whoever was already
    talking is a better guess than always falling back to the same one.
    """
    by_id = {str(a.get("id")): a for a in agents}
    for m in reversed(messages or []):
        if m.get("role") == "assistant" and m.get("agent_id") in by_id:
            return by_id[str(m["agent_id"])]
    return None


async def _summarise(email: str, agent: dict, turns: list[dict]) -> str:
    """Fold the oldest turns into notes the room keeps.

    Runs with tools off and a single iteration: this is a reading job, and a
    summariser that could send an email is a summariser that one day does.
    Never raises, and returns "" rather than anything it is unsure of. A
    conversation that cannot be summarised is one that gets trimmed instead,
    which is worse but not broken.
    """
    if not turns:
        return ""
    try:
        token, _tools, _level = await _resolve_agent(email, agent["id"])
        answer, _notes = await _chat(
            token=token, model=agent["id"],
            agent=agent,
            messages=list(turns) + [{"role": "user",
                                     "content": SUMMARY_INSTRUCTION}],
            tool_ids=None, user_email=email,
            tool_mode=agent_access.MODE_READ_ONLY,
            refusal_reason="summarising does not run tools",
            max_iterations=1, timeout=CHANNEL_HTTP_TIMEOUT_SECONDS,
            # Notes for the room are housekeeping and never worth the paid
            # model. No intent means this turn cannot leave the free ones.
            intent=None)
    except Exception:                                       # noqa: BLE001
        # `log`, not `logger`: this module has only ever defined the first,
        # so the one path the "never raises" promise exists for raised a
        # NameError instead and took the round down with it. Pre-existing,
        # from a3eddc093, and only reachable once something in the try arm
        # failed, which is why it went unnoticed.
        log.warning("agent chat: could not summarise the older turns",
                    exc_info=True)
        return ""
    # The busy sentences are content, not exceptions: the free pool and the
    # free router both report giving up by answering. Stored here they would
    # become the room's permanent notes and ride in front of every later
    # round, because _keep_within_budget only replaces the summary and never
    # expires one. Returning "" leaves the previous notes standing, which is
    # exactly what a summariser that could not run should do.
    answer = (answer or "").strip()
    if answer in (FREE_POOL_EXHAUSTED, ROUTER_EXHAUSTED):
        log.warning("agent chat: the summariser could not reach a model")
        return ""
    return answer[:SUMMARY_BUDGET_CHARS]


async def _keep_within_budget(email: str, s: store.RoomSession,
                              agents: list[dict]) -> None:
    """Summarise the oldest turns once the conversation outgrows the budget.

    Called before the round rather than after, so the agents answering this
    message are the ones reading the notes. The summary replaces nothing on
    screen: the person keeps the whole conversation, the agents get the notes
    plus the recent turns.
    """
    turns = _turns_of(s.messages)
    older, _keep = _split_for_budget(turns)
    if not older or not agents:
        return
    previous = ("Notes so far:\n" + s.summary + "\n\n") if s.summary else ""
    fresh = await _summarise(email, agents[0],
                             [{"role": "assistant", "content": previous}] + older
                             if previous else older)
    if fresh:
        s.summary = fresh
        s.summarised_upto = len(turns) - len(_keep)


async def _has_live_job(email: str) -> bool:
    """Whether this person has a job running or waiting on them, which
    rules out proposing another: it could not be started (one job at a
    time). A read that fails counts as yes, so the round skips the triage
    and answers as it did before jobs existed: a plan saved while the
    database is failing would be refused at Start anyway."""
    try:
        return await job_store.has_live_job(email)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not check for a running job; no "
                    "triage this round", exc_info=True)
        return True


async def _jev_choice(email: str, chat_id: str | None, message: str,
                      history: list[dict], agents: list[dict]) -> dict | None:
    """The one agent Jev is sure should answer this team message, or None.

    None for every other outcome: no key, a plan, an unsure or failed Jev,
    or an agent that is not in this room. decide() promises never to raise;
    the round does not lean on that promise, as it does not for triage().
    """
    try:
        decision = await agent_decider.decide(email, chat_id, message,
                                              history, agents)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: Jev raised; the round runs as normal",
                    exc_info=True)
        return None
    if decision is None or decision.path != agent_decider.PATH_ONE_AGENT:
        return None
    return next((a for a in agents
                 if str(a.get("id") or "") == decision.agent_id), None)


async def _jev_reply_ok(email: str, message: str,
                        reply: str) -> bool | None:
    """Whether Jev is sure the chosen agent's reply answered the message:
    False only when it is sure it did not. Never raises, like _jev_choice."""
    try:
        return await agent_jev.reply_answers(email, message, reply)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: the reply check raised; the round ends as "
                    "normal", exc_info=True)
        return None


async def _propose_job(email: str, chat_id: str | None, lead: dict,
                       request: str, steps: list[dict]) -> str | None:
    """Save the lead's plan as a proposed job. Its id, or None.

    None on any failure, and the round then runs as if there had been no
    plan. A card drawn without its row would offer a Start that finds
    nothing, so no row means no card.
    """
    try:
        return await job_store.create_proposed(
            email, chat_id, str(lead.get("id") or ""), request, steps)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not save the lead's plan; the round "
                    "runs as normal", exc_info=True)
        return None


def _job_message(job_id: str, lead: dict, steps: list[dict],
                 agents: list[dict]) -> dict:
    """The plan card as stored in the conversation (see render.thread).

    Names are stored, not looked up on every draw: the thread is drawn on
    every page load and has no roster to hand. Each step keeps its agent id
    as well, which is how the thread names whoever holds the running step
    (jobs_for_chat reports an id).
    """
    return {"role": "job", "job_id": job_id,
            "agent_id": str(lead.get("id") or ""),
            "agent_name": str(lead.get("name") or lead.get("id") or "Agent"),
            "steps": [{"agent_id": st["agent_id"],
                       "name": _name_for(st["agent_id"], agents),
                       "task": st["task"]} for st in steps]}


async def _jobs_for_thread(email: str, s: store.RoomSession) -> dict | None:
    """{job id: summary plus current_name} for the cards in this thread, or
    None when there are none or they could not be read.

    None draws every card with nothing to press, which is the safe drawing of
    a job nobody can see. A thread with no card in it does not ask at all:
    this runs on every page load.
    """
    cards = [m for m in s.messages or [] if m.get("role") == "job"]
    if not cards:
        return None
    try:
        jobs = await job_store.jobs_for_chat(email, s.chat_id)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not read the jobs for this thread",
                    exc_info=True)
        return None
    names = {}
    for m in cards:
        for st in m.get("steps") if isinstance(m.get("steps"), list) else []:
            if isinstance(st, dict) and st.get("agent_id"):
                names[str(st["agent_id"])] = str(st.get("name") or "")
    out = {}
    for job_id, summary in (jobs or {}).items():
        summary = dict(summary)
        current = summary.get("current_agent_id")
        summary["current_name"] = (names.get(str(current)) or None
                                   if current else None)
        out[job_id] = summary
    return out


async def _run_round(email: str, s: store.RoomSession, agents: list[dict],
                     request: Request | None = None, quote: bool = False,
                     private: str | None = None):
    """Yield one SSE event per thing that happens in a round.

    Agents run one at a time, never in parallel: a turn can run tools and this
    box has 3.8GB of RAM.

    Every yielded fragment is wrapped for the turn this round is answering
    (`s.turn_id`, read once here): one SSE connection can answer more than
    one turn across a drain, so a fragment has to name its own turn rather
    than rely on the connection's own swap target or on DOM position.
    """
    # Nothing reachable today leaves this unset before a round runs (the
    # send route and the drain loop both set it right before calling this),
    # but a fresh id here is still a correctly-shaped, if unrendered, turn,
    # where an empty one would build a selector nothing was ever given to
    # match.
    tid = s.turn_id or render.new_turn_id()
    names = [a.get("name") for a in agents if a.get("name")]
    # Who speaks is decided from the message, not from a room the person had
    # to build first. Name an agent and only that agent answers; name nobody
    # and everybody hears it and decides for itself.
    asked = agent_routing.last_user_text(s.messages)
    # The person's own words, never what they attached (2026-12-03): a
    # file's block says "data from the file", the Drive agent's word, so a
    # question with a file on it went to the Drive agent alone, and a "yes"
    # with a picture on it approved nothing. The agents still read the files
    # (they are in the conversation); only who answers is decided without them.
    feedback_question = agent_chat_replies.question_text(asked)
    asked = agent_attach.split(asked)[0]
    # From the meeting: the person's own words, and a host for a message
    # that names nobody (Meet in the office, 2026-12-03).
    meeting = _meeting_words(s.messages)
    if meeting is not None:
        asked = meeting
    host = (agent_routing.meeting_host(agents)
            if meeting is not None and not private else None)
    # The two facts the ladder needs beyond the message itself: who is mid
    # job, so a bare "go ahead" goes back to them rather than to the room, and
    # whether anybody is waiting on a yes, so "Yes" answers the question that
    # was asked instead of being put to seven agents who all pass.
    last = _last_speaker(s.messages, agents)
    speakers, may_pass, why = agent_routing.choose_speakers(
        asked, agents, last_speaker=last, has_pending=bool(s.pending),
        skills=agent_skills.load_all(), host=host)

    # A private conversation has already answered the question the ladder
    # exists to answer. The one agent this thread belongs to speaks, and they
    # may not pass: in the room a bare "hello" is put to everybody and any of
    # them can decide it is not for them, but a conversation with one agent is
    # not one they are allowed to sit out.
    #
    # Approval is the exception. "yes" still belongs to whoever asked, and
    # that branch below answers the held question rather than taking a turn.
    if private and why != agent_routing.ROUTE_APPROVAL:
        # Filtered from the roster, never trusted from the request: the id
        # arrives off a link in a browser, and only this person's own agents
        # are in `agents`. An id that is not theirs finds nobody and the round
        # ends without a word, which is the right answer to a thread that
        # cannot exist.
        speakers = [a for a in agents if a.get("id") == private]
        may_pass = False
        why = agent_routing.ROUTE_NAMED

    # Who is in this round's meeting, in turn order, or nobody. The office
    # walks everybody in at once from this, rather than one at a time as each
    # turn starts. Ids only: the feed never carries prose.
    met = ([str(a.get("id") or "") for a in speakers]
           if _is_a_meeting(speakers) and why != agent_routing.ROUTE_APPROVAL
           else [])

    if why == agent_routing.ROUTE_APPROVAL:
        # Typing "yes" is pressing Yes. The agent that asked is waiting on
        # this one word, so it goes there and the round ends: putting it to
        # the room instead is how an approved change sat unapplied while
        # seven agents passed on it.
        ask_id = _pending_ask_id(s)
        if ask_id:
            yes = bool(agent_routing.answers_yes_or_no(asked))
            html = await _apply_pending_answer(email, s, ask_id, yes, agents)
            yield {"event": "message", "data": render.into_turn(tid, html)}
        else:
            # Two agents are waiting and the message says only "yes". Which
            # tool runs is not a coin toss, so the buttons decide it.
            line = ("More than one agent is waiting on an answer. Use the "
                    "Yes or No on the one you mean.")
            messages_note = {"role": "note", "content": line}
            s.messages.append(messages_note)
            yield {"event": "message",
                   "data": render.into_turn(tid, render.note(line))}
        yield {"event": "working", "data": render.turn_status(tid, "")}
        return
    # What this round is answering, carried onto every answer so the bubble can
    # say so. Only when there is something to be confused about: with one
    # question and one answer, a quote repeats the line directly above it.
    answering = asked if quote else None
    # Built once, before the first agent runs, and handed unchanged to every
    # agent. See the module docstring of routes_agent_turn for what happens
    # when agents read each other's labelled replies.
    history = _history_for_round(s.messages, s.summary)
    # The pictures sent with this message, put in front of the agents who
    # answer it (agent_attach.with_pictures). Only the agents' copy: Jev, the
    # lead and the minutes read the words, the description among them, and
    # a model that cannot see gets the words alone (agent_runner).
    seen_history = _with_pictures(history, s.pictures.get(tid) or [])

    # A message to the whole team goes to the lead first, who decides whether
    # it is one answer or a job for several of them. A job becomes a plan
    # card and the round ends there: nothing runs until the person presses
    # Start (routes_agent_jobs). Everything short of a saved plan (no plan,
    # a triage that raised, a row that could not be written) falls through to
    # the round exactly as it ran before jobs existed.
    #
    # After the private and approval branches, which have each already put
    # the message to one agent, and before `met` is announced, so a message
    # that becomes a plan never calls a meeting it does not hold.
    # Never from the meeting: Jev and the lead's plan are waits before
    # anybody speaks, and a plan card is never read aloud.
    team_gate = (JOBS_ENABLED and not private and meeting is None
                 and why in TEAM_ROUTES
                 and len(agents) >= 2
                 and len((asked or "").split()) >= MIN_TRIAGE_WORDS
                 and not await _has_live_job(email))
    # Jev first (agent_decider): sure it is one answer and sure who should
    # give it, only that agent answers, may not pass, and nobody triages. Any
    # other decision, no key or a failure leaves `chosen` None and the triage
    # below runs exactly as it did before Jev. Never for a meeting: "each of
    # you" or a roll call asked everybody on purpose (design 2026-10-19, 2.1).
    ask_jev = team_gate and why != agent_routing.ROUTE_MEETING
    if ask_jev and agent_decider.enabled():
        # A wait before anybody answers, like the triage below.
        yield {"event": "working",
               "data": render.turn_status(tid, render.choosing())}
    chosen = (await _jev_choice(email, s.chat_id, asked, history, agents)
              if ask_jev else None)
    # Who would have heard the message without Jev: the rest of them get a
    # turn if the chosen agent's reply turns out not to answer it.
    room = list(speakers)
    if chosen is not None:
        speakers, may_pass, met = [chosen], False, []
    if team_gate and chosen is None:
        lead = agent_job_plan.choose_lead(agents)
        # Bound before the wait, for the reason `messages` is bound below: a
        # New chat while the lead thinks must not land this card in the
        # conversation that replaced this one.
        job_messages = s.messages
        chat_id = s.chat_id
        lead_name = str(lead.get("name") or lead.get("id") or "")
        # The lead deciding is a wait like any turn, and an unexplained wait
        # before anybody answers reads as a broken panel.
        yield {"event": "working",
               "data": render.turn_status(tid, render.working(lead_name))}
        try:
            steps = await agent_job_triage.triage(email, lead, agents, history)
        except Exception:                                   # noqa: BLE001
            # triage() promises never to raise. The round does not lean on
            # that promise: a broken triage costs a plan, never the answer.
            log.warning("agent chat: triage raised; the round runs as normal",
                        exc_info=True)
            steps = None
        job_id = (await _propose_job(email, chat_id, lead, asked, steps)
                  if steps else None)
        if job_id:
            stored = _job_message(job_id, lead, steps, agents)
            job_messages.append(stored)
            card = render.job_card(job_id, stored["agent_name"],
                                   stored["steps"], {"status": "proposed"})
            # The card is the lead speaking. Its length, never its words:
            # the visible text is "Plan:" and one "Name: task" per step.
            shown = "Plan:" + "".join(f'{st["name"]}: {st["task"]}'
                                      for st in stored["steps"])
            agent_events.publish("speaking_started",
                                 agent_id=stored["agent_id"],
                                 user_email=email, chars=len(shown))
            yield {"event": "message", "data": render.into_turn(tid, card)}
            yield {"event": "working", "data": render.turn_status(tid, "")}
            return

    # What this person actually has, read once and handed to everybody, the
    # same as history. Per agent it would read the whole account seven times
    # for one question. Empty when the graph is empty or the read failed,
    # which costs the round nothing.
    # Guarded as well as fail-open inside, because this one is different from
    # the reads inside a turn: it happens in the generator that IS the round,
    # so anything escaping here ends the round before a single agent speaks
    # and the person watching gets an empty answer to a question they asked.
    try:
        graph = await agent_graph.graph_block(email, asked)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not read the graph for this round",
                    exc_info=True)
        graph = ""
    # The same once-per-round rule as the graph block above. Read here rather
    # than inside each turn because read_timezone opens a connection per call,
    # and a room of seven agents answering one question would open seven.
    #
    # No guard around it, unlike the graph read: clock_for swallows its own
    # failure and answers UTC, so there is nothing here that can end the
    # round before anybody speaks.
    now = await clock_for(email)
    # Bound once, alongside history, and written to for the rest of the round
    # instead of going through s. each time. _turn_for is a real outbound
    # call, so the event loop can service another request from the same
    # person while one is in flight. New chat and Delete now replace
    # s.messages / s.pending with fresh objects rather than clearing them in
    # place, precisely so that a round keeps appending into the buffer it
    # started with: a reset mid-round detaches this round's buffer, it does
    # not redirect it into whatever conversation is open by the time the
    # round finishes.
    messages = s.messages
    pending = s.pending

    # An agent that heard the message and had nothing to add. Counted so the
    # round can tell "nobody had anything" from "nobody was asked".
    passed = 0
    # Every answer given, in order, for the minutes a meeting leaves behind.
    said: list[tuple[str, str]] = []
    prior = agent_evidence.prior_requests(messages)

    if met:
        agent_events.publish("meeting_started", agent_id=met[0],
                             user_email=email, participants=met)
    # Closed in a finally, so a turn that raises or a browser that leaves
    # (which closes this generator) still ends the meeting on the office.
    # Iterated while it grows: a chosen reply Jev is sure did not answer
    # appends the rest of the room (agent_jev.reply_answers).
    queue = list(speakers)
    try:
        for agent in queue:
            if request is not None and await request.is_disconnected():
                break
            agent_id = str(agent.get("id") or "")
            name = str(agent.get("name") or agent_id)
            yield {"event": "working",
                  "data": render.turn_status(tid, render.working(name))}
            turn_history = seen_history
            if may_pass:
                turn_history = seen_history + [{"role": "user",
                                           "content": PASS_INSTRUCTION}]
            # The person's own words, not PASS_INSTRUCTION, which is the last
            # user message this agent reads. Carried rather than passed because
            # _turn_for and _run_turn sit in between.
            # A meeting is a fact about the ROUND, and it has to reach the row
            # the run writes: agent_routing knows one was called, start_run is
            # several frames below, and _turn_for and _run_turn sit in
            # between. Without this, five agents convened together were
            # indistinguishable from five asked separately, and the office
            # could not draw a meeting it could not see.
            #
            # And a meeting is MORE THAN ONE AGENT ANSWERING THE SAME MESSAGE,
            # not only the phrasing that explicitly calls one. Reported live
            # 2026-10-08: chatting with the whole team put nobody in the
            # meeting room, because a plain "hey" is ROUTE_ROOM and only the
            # "everyone answer:" wording was ROUTE_MEETING. Every other rung
            # that reaches the whole room (COLLECTIVE, ROOM) convenes the team
            # just as much; what separates them is whether an agent may pass,
            # which is a different question from who was asked. One speaker is
            # never a meeting, however it was routed, which is what keeps
            # NAMED, CONTINUATION, OWNER and APPROVAL out of the room.
            meeting = (agent_activity.meeting_round()
                       if _is_a_meeting(speakers)
                       else contextlib.nullcontext())
            with meeting, agent_evidence.panel_turn(email, agent_id, asked, prior), agent_escalation.asking(agent_escalation.Intent(
                    person_text=asked, may_pass=may_pass)):
                out = await _turn_for(email, agent, turn_history, names,
                                      roster=agents, graph=graph, now=now)
            answer = out.get("answer") or ""

            fr = _failure_reason(name, answer)
            if fr is not None:
                reason, fix = fr
                yield {"event": "message",
                       "data": _failure_fragment(messages, tid, name, answer,
                                                 reason, fix)}
                continue

            if _is_pass(answer) and not out.get("pending"):
                if may_pass:
                    # It listened and had nothing to say. No bubble, nothing
                    # stored: a pass should leave no trace except the cost of
                    # asking.
                    passed += 1
                    continue
                # It was NOT offered the choice, and said it anyway. This used
                # to fall straight past here and store the word as the agent's
                # answer: seen in the owner's own thread on 2026-09-24 as a
                # bubble reading "Ada / PASS", saved in agent_chats.messages so
                # it redrew on every load.
                #
                # PASS is a word in a protocol between this code and the model
                # and is never something a person should read. Saying nothing
                # at all is worse though, because a question asked directly of
                # one agent and answered with silence reads as a broken panel,
                # which is the same reason the everybody-passed fallback
                # speaks. So the person is told, in that fallback's words, and
                # nothing is stored.
                yield {"event": "message",
                       "data": render.into_turn(tid, render.note(
                           NOTHING_TO_ADD % name))}
                continue

            question = _question_events(messages, pending, tid, agent_id, name,
                                        answer, answering, out.get("pending"), bool(out.get("private_sources")))
            if question is not None:
                # A question is the agent speaking too. Failures, passes and
                # notes are not, and are never announced.
                agent_events.publish("speaking_started", agent_id=agent_id,
                                     user_email=email, chars=len(answer))
                for event in question:
                    yield event
                # And on to the next agent. Pausing the one that asked is the
                # point; silently losing everybody else is not.
                continue

            reply = _finished_reply(agent_id, name, answer, feedback_question,
                                    private_sources=bool(out.get("private_sources")),
                                    replying_to=answering, meeting=bool(met))
            messages.append(reply)
            saved = messages is s.messages and await _save_logged(email, s)
            if not out.get("private_sources"):
                said.append((name, answer))
            # The round is not streamed, so this is the only moment the
            # office can see a bubble arrive. Its length, never its words.
            agent_events.publish("speaking_started", agent_id=agent_id,
                                 user_email=email, chars=len(answer))
            yield {"event": "message",
                   "data": render.into_turn(tid, render.agent_bubble(
                       name, answer, answering, at=reply["at"], agent_id=agent_id,
                       chat_id=s.chat_id if saved else None, reply_id=reply["reply_id"]))}
            if (chosen is not None and agent is chosen and not out.get("private_sources")
                    and await _jev_reply_ok(email, asked, answer) is False):
                queue.extend(a for a in room
                             if str(a.get("id") or "") != agent_id)
                may_pass = True

        if queue and passed == len(queue):
            # Everybody passed, which leaves the person talking to an empty
            # room. Ask the one who spoke last, or the first, and this time
            # without the option of passing. One extra call, and only in this
            # case.
            fallback = _last_speaker(s.messages, speakers) or speakers[0]
            name = str(fallback.get("name") or fallback.get("id") or "")
            yield {"event": "working",
                  "data": render.turn_status(tid, render.working(name))}
            with agent_evidence.panel_turn(email, fallback["id"], asked, prior), agent_escalation.asking(agent_escalation.Intent(
                    person_text=asked, may_pass=False)):
                out = await _turn_for(email, fallback, history, names,
                                      roster=agents, graph=graph, now=now)
            answer = out.get("answer") or ""
            fr = _failure_reason(name, answer)
            # Asked for before the pass check, as in the loop above: a turn
            # that stops to ask has no answer to check, and an empty answer is
            # exactly what used to send a real question into the note below.
            question = (None if fr is not None else _question_events(
                messages, pending, tid, str(fallback.get("id") or ""), name,
                answer, answering, out.get("pending"), bool(out.get("private_sources"))))
            if fr is not None:
                # This extra call can fail exactly like any other: a transient
                # error, or the router running dry between the first round of
                # calls and this one. It must not fall into the "nobody had
                # anything to add" note below, which would say nothing happened
                # when something did, and it failed.
                reason, fix = fr
                yield {"event": "message",
                       "data": _failure_fragment(messages, tid, name, answer,
                                                 reason, fix)}
            elif question is not None:
                agent_events.publish(
                    "speaking_started", agent_id=str(fallback.get("id") or ""),
                    user_email=email, chars=len(answer))
                for event in question:
                    yield event
            elif answer and not _is_pass(answer):
                reply = _finished_reply(str(fallback.get("id") or ""), name, answer,
                                        feedback_question, private_sources=bool(out.get("private_sources")),
                                        replying_to=answering, meeting=bool(met))
                messages.append(reply)
                saved = messages is s.messages and await _save_logged(email, s)
                if not out.get("private_sources"):
                    said.append((name, answer))
                agent_events.publish(
                    "speaking_started", agent_id=str(fallback.get("id") or ""),
                    user_email=email, chars=len(answer))
                yield {"event": "message",
                       "data": render.into_turn(tid, render.agent_bubble(
                           name, answer, answering, at=reply["at"], agent_id=reply["agent_id"],
                           chat_id=s.chat_id if saved else None, reply_id=reply["reply_id"]))}
            else:
                # It passed again even without being offered the option. Say so
                # rather than leave the room silent: a person who typed
                # something and got nothing back cannot tell that from a broken
                # panel.
                line = "Nobody had anything to add to that."
                messages.append({"role": "note", "content": line})
                yield {"event": "message",
                       "data": render.into_turn(tid, render.note(line))}
    finally:
        # Seen by this round's agents; later turns read the description.
        s.pictures.pop(tid, None)
        if met:
            agent_events.publish("meeting_ended", agent_id=met[-1],
                                 user_email=email)

    # The meeting's minutes, once it has closed on the office: Decided, To
    # do and Open questions, by the agent that spoke first. Only a meeting
    # that was one (two answers or more) leaves any.
    if met and len(said) >= agent_minutes.MIN_ANSWERS:
        async for event in _minutes_events(email, messages, tid, asked, said, s):
            yield event

    if not agents:
        line = ("You have no agents yet. Make one and it will hear the next "
                "thing you say.")
        messages.append({"role": "note", "content": line})
        yield {"event": "message",
               "data": render.into_turn(tid, render.note(line))}

    yield {"event": "working", "data": render.turn_status(tid, "")}


async def _minutes_events(email: str, messages: list[dict], tid: str,
                          asked: str, said: list[tuple[str, str]], s=None):
    """The minutes of the meeting that just ended, as the round's events: a
    wait line while they are taken, then the bubble, stored and announced
    like any answer so the office and the voice treat it as one. Nothing
    at all when there are none (agent_minutes.take fails soft)."""
    lead_name = said[0][0]
    lead_id = _agent_id_of(messages, lead_name)
    yield {"event": "working",
           "data": render.turn_status(tid, render.working(lead_name))}
    names = list(dict.fromkeys(n for n, _ in said))
    got = await agent_minutes.take(email, asked, said, names)
    if not got:
        yield {"event": "working", "data": render.turn_status(tid, "")}
        return
    reply = _finished_reply(lead_id, lead_name, got["text"], agent_chat_replies.question_text(asked),
                            minutes=True)
    messages.append(reply)
    agent_events.publish("speaking_started", agent_id=lead_id,
                         user_email=email, chars=len(got["text"]))
    saved = s and messages is s.messages and await _save_logged(email, s)
    events_out.emit(email, "minutes.taken", {
        "agent_id": lead_id, "agent_name": lead_name, "question": asked,
        "text": got["text"], "todo": got.get("todo") or [],
        "written": got.get("written", 0)})
    yield {"event": "message",
           "data": render.into_turn(tid, render.agent_bubble(
               lead_name, got["text"], None, label=agent_minutes.LABEL, at=reply["at"], agent_id=lead_id,
               chat_id=s.chat_id if saved else None, reply_id=reply["reply_id"]))}


def _agent_id_of(messages: list[dict], name: str) -> str:
    """The id stored with this agent's newest answer, or ""."""
    for m in reversed(messages):
        if m.get("role") == "assistant" and m.get("agent_name") == name and m.get("agent_id"):
            return str(m["agent_id"])
    return ""


def _last_meeting(messages: list[dict]):
    """The newest meeting in a conversation: (what was asked, [(name,
    answer), ...]) or None. A meeting is a user message followed by two or
    more answers that were given in one (the `meeting` mark the round
    stores); a turn with fewer is not one, and the search goes on back."""
    group: list[tuple[str, str]] = []
    for m in reversed(messages or []):
        role = m.get("role")
        if role == "assistant":
            if m.get("meeting") and not m.get("minutes") and not m.get("private_sources"):
                group.append((str(m.get("agent_name") or ""), str(m.get("content") or "")))
            continue
        if role == "user":
            if len(group) >= agent_minutes.MIN_ANSWERS:
                return str(m.get("content") or ""), list(reversed(group))
            group = []
    return None


def _take_queued(s: store.RoomSession):
    """The next message typed while the agents were answering, or None.

    Removes what it returns. Leaving it in place would have the same question
    answered on every round for the rest of the session.
    """
    return s.queued.pop(0) if s.queued else None


def _queued_turn(s: store.RoomSession, text: str, tid: str) -> dict:
    """A queued message as it goes into the conversation, with what its
    bubble showed when it was sent, so the preview survives a reload."""
    turn = {"role": "user", "at": _now_iso(), "content": text, "turn_id": tid}
    attached = s.queued_attached.pop(tid, None)
    if attached:
        turn["attached"] = attached
    turn.update(s.queued_meet.pop(tid, None) or {})
    return turn


def _meeting_words(messages) -> str | None:
    """The person's own words when the newest message came from the meeting
    (Meet in the office), else None.

    A meeting turn routes on these, never on its attachments: a camera
    still's block says "file", which is the Drive agent's word, and a spoken
    "yes" with a still on it would stop being a yes.
    """
    for m in reversed(messages or []):
        if isinstance(m, dict) and m.get("role") == "user":
            return str(m.get("words") or "") if m.get("meet") is True else None
    return None


def _take_queued_turn_id(s: store.RoomSession) -> str:
    """The turn id that goes with whatever _take_queued just returned.

    Kept in a parallel list rather than folded into `queued` itself, because
    `queued` is a plain list of strings elsewhere in this module and in its
    tests, and the two are always popped together from index 0. Falls back
    to a fresh id if the parallel list has run out, which only happens if
    the two are pushed out of lockstep; a fresh id here is still a correct,
    if unrendered, turn, where an IndexError would drop the round.
    """
    return (s.queued_turn_ids.pop(0) if s.queued_turn_ids
           else render.new_turn_id())


#: Saves still running after the round that started them was cancelled. The
#: event loop only holds tasks weakly, so a shielded save nobody else refers
#: to could be collected half way through its UPDATE.
_SAVES: set[asyncio.Task] = set()


async def _save_logged(email: str, s: store.RoomSession) -> bool:
    try:
        await store.save_chat(email, s)
        return True
    except Exception:                                       # noqa: BLE001
        log.exception("agent chat: could not save conversation %s", s.chat_id)
        return False


async def _save_despite_cancel(email: str, s: store.RoomSession) -> None:
    """Save the conversation, and finish saving even if the caller is
    cancelled while waiting.

    The stream generator calls this from its finally block, which is exactly
    where a browser leaving mid round lands. Shielded, so the cancel stops
    the wait and not the write: the question the person asked still reaches
    the row. A cancelled caller still gets its CancelledError, which is what
    lets the response unwind.
    """
    task = asyncio.ensure_future(_save_logged(email, s))
    _SAVES.add(task)
    task.add_done_callback(_SAVES.discard)
    await asyncio.shield(task)


def _which_chat(agent) -> str | None:
    """Which conversation a request is about.

    Empty is the room, where every agent hears everything. A value is a
    private conversation with that one agent.

    Anything that is not a string means nobody said: these endpoints are also
    called directly as plain functions by the tests, and a parameter left at
    its default then arrives as the Form object rather than as text.
    """
    return (agent.strip() or None) if isinstance(agent, str) else None


async def _hydrate(email: str, s: store.RoomSession,
                   agent_id: str | None = None) -> None:
    """Load this person's one conversation into a session that has none.

    The room is permanent, so a reload, a new tab or a service restart should
    put somebody back where they were rather than in front of an empty panel
    holding a conversation the database still has.

    Only ever fills an empty session: a session with messages in it is the
    working copy and is ahead of the row.
    """
    if s.chat_id is not None or s.messages:
        return
    try:
        row = await store.newest_chat(email, agent_id)
    except Exception:                                       # noqa: BLE001
        log.exception("agent chat: could not load the conversation")
        return
    if not row:
        return
    s.chat_id = str(row["id"])
    s.messages = list(row.get("messages") or [])
    s.pending = dict(row.get("pending") or {})
    s.summary = str(row.get("summary") or "")


async def _attachments(files, thumbs) -> list[tuple[str, str, bytes]]:
    """The files that came with a send, each (name, content type, bytes).

    A file input left empty still arrives as a part with no name, and a
    test calling the endpoint as a function passes the File default itself,
    so anything that is not a named upload is not a file.
    """
    out = []
    for f in files if isinstance(files, list) else []:
        name = getattr(f, "filename", "") or ""
        if not name or not hasattr(f, "read"):
            continue
        # One byte past the cap is enough to know it is too big.
        data = await f.read(agent_attach.MAX_BYTES + 1)
        out.append((name, getattr(f, "content_type", "") or "", data))
    return out


#: Descriptions being written, held so they are not collected half way.
_DESCRIBING: set = set()
#: Messages per conversation whose pictures are held for their round.
PICTURES_HELD = 3


def _see_pictures(email: str, s: store.RoomSession, tid: str,
                  pictures: list[dict], unseen: frozenset = frozenset()) -> None:
    """The pictures of message `tid`: held for the round that answers it,
    and described in the background into the stored message, except those
    named in `unseen` (a meeting's camera still)."""
    if not pictures:
        return
    s.pictures[tid] = pictures
    # A round that ends before its agents run (a plan card, an approval)
    # never lets its pictures go; the oldest go here instead. Up to five
    # MB a message, and this box has 3.8 GB.
    while len(s.pictures) > PICTURES_HELD:
        s.pictures.pop(next(iter(s.pictures)))
    pictures = [p for p in pictures if p.get("name") not in unseen]
    if not pictures:
        return
    task = asyncio.create_task(_describe_later(email, s, tid, pictures, s.generation))
    _DESCRIBING.add(task)
    task.add_done_callback(_DESCRIBING.discard)


async def _describe_later(email: str, s: store.RoomSession, tid: str,
                          pictures: list[dict], generation: int) -> None:
    """Write each picture's description into message `tid`, wherever it is
    by now: in the conversation, or still queued behind a round.

    The send used to wait for this, about seven seconds a picture. The round
    that answers does not need it, its agents see the picture itself; the
    turns after it, the agents that cannot see and the saved record do.
    """
    try:
        said = await agent_attach.describe(email, pictures)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: describing the pictures failed", exc_info=True)
        said = {p["name"]: agent_attach.UNDESCRIBED for p in pictures}
    if s.generation != generation:
        return                       # New chat: that conversation is gone
    def filled(content: str) -> str:
        for name, text in said.items():
            content = agent_attach.fill(content, name, text)
        return content
    for m in s.messages:
        if m.get("turn_id") == tid and m.get("role") == "user":
            m["content"] = filled(str(m.get("content") or ""))
    for i, queued_tid in enumerate(s.queued_turn_ids):
        if queued_tid == tid and i < len(s.queued):
            s.queued[i] = filled(s.queued[i])
    # A round in flight saves when it ends. With none, nothing else would.
    if not s.streaming and s.chat_id is not None:
        try:
            await store.save_chat(email, s)
        except Exception:                                   # noqa: BLE001
            log.warning("agent chat: could not save a picture's description",
                        exc_info=True)


def _thumbs(raw) -> dict:
    """The browser's previews of the attached pictures, by file name."""
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        got = json.loads(raw)
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


@router.post("/tasks/agents/chat/send", include_in_schema=False)
async def agent_chat_send(message: str = Form(""),
                          agent: str = Form(""),
                          files: list[UploadFile] | None = File(None),
                          thumbs: str = Form(""),
                          meet: str = Form(""),
                          camera: str = Form(""),
                          user: CurrentUser = Depends(current_user)
                          ) -> HTMLResponse:
    typed = (message or "").strip() if isinstance(message, str) else ""
    uploads = await _attachments(files, thumbs)
    # Sent from the meeting (Meet in the office, 2026-12-03): marked, so the
    # round that answers it routes on these words and goes to the host.
    in_meeting = meet == "1"
    mark = {"meet": True, "words": typed} if in_meeting else {}
    unseen: frozenset = frozenset()
    if not typed and not uploads:
        raise HTTPException(status_code=400, detail="empty message")
    shown: list[dict] = []
    pictures: list[dict] = []
    body = typed
    if uploads:
        # Read before anything is queued or drawn: a message goes with all
        # of its files or not at all (agent_attach.prepare). A picture is
        # not looked at here; see _describe_later.
        try:
            prepared = await agent_attach.prepare(user.email, uploads, _thumbs(thumbs))
        except agent_attach.Refused as r:
            raise HTTPException(status_code=400, detail=str(r)) from r
        body = agent_attach.message_for(typed, prepared)
        shown = prepared.shown
        pictures = prepared.pictures
        if in_meeting and camera == "1" and any(
                p.get("name") == agent_attach.CAMERA_NAME for p in pictures):
            # A camera still: seen by this round's agents, never described,
            # and no thumbnail of it kept with the conversation.
            body = agent_attach.fill(body, agent_attach.CAMERA_NAME,
                                     agent_attach.CAMERA_SEEN)
            shown = [{k: v for k, v in item.items() if k != "thumb"}
                     if item.get("name") == agent_attach.CAMERA_NAME else item
                     for item in shown]
            unseen = frozenset({agent_attach.CAMERA_NAME})
    who = _which_chat(agent)
    s = store.get_session(user.email, who)
    await _hydrate(user.email, s, who)
    if s.streaming:
        # Kept, not refused. The round in flight drains this when it finishes,
        # so there is still only ever one round, and no stream block is
        # returned: a second EventSource would claim a round of its own and
        # run two at once, which is what the single-round guard exists to
        # prevent.
        s.queued.append(body)
        # Decided now, not when the drain gets to it: this turn is drawn on
        # the page right away (below), and the round that eventually answers
        # it has to name the very id that is already sitting in the DOM, not
        # a fresh one nobody rendered. Carried alongside the text in
        # queued_turn_ids until the drain reaches this message.
        tid = render.new_turn_id()
        s.queued_turn_ids.append(tid)
        if shown:
            s.queued_attached[tid] = shown
        if mark:
            s.queued_meet[tid] = mark
        _see_pictures(user.email, s, tid, pictures, unseen)
        # Its own turn, appended to the thread out of band so it lands after
        # the running turn rather than inside it.
        return HTMLResponse(
            f'<div hx-swap-oob="beforeend:{render.thread_selector(who)}">'
            f'{render.turn_open(body, tid, at=_now_iso(), attached=shown)}{render.turn_close()}</div>')

    tid = render.new_turn_id()
    s.turn_id = tid
    said = {"role": "user", "at": _now_iso(), "content": body, "turn_id": tid}
    if shown:
        said["attached"] = shown
    said.update(mark)
    s.messages.append(said)
    s.streaming = True
    _see_pictures(user.email, s, tid, pictures, unseen)
    # First message ever: write the row now rather than at the end of the
    # round, so a browser that closes mid-answer still has the question.
    # Best effort, because a database problem must not cost somebody their
    # turn; the conversation simply stays unsaved.
    if s.chat_id is None:
        try:
            s.chat_id = await store.create_chat(
                user.email, store.title_from(typed or shown[0]["name"]), s, who)
        except Exception:                                   # noqa: BLE001
            log.exception("agent chat: could not create the conversation row; "
                          "continuing unsaved")

    resp = HTMLResponse(render.turn_open(body, tid, at=_now_iso(), attached=shown) + render.turn_close()
                        + render.stream_block(who or ""))
    resp.headers["HX-Trigger"] = "agent-chats-changed"
    return resp


@router.post("/tasks/agents/chat/minutes", include_in_schema=False)
async def agent_chat_minutes(agent: str = Form(""),
                             user: CurrentUser = Depends(current_user)
                             ) -> HTMLResponse:
    """Minutes of the newest meeting in this conversation, on request (the
    Minutes button beside Call a team meeting). The bubble is appended to
    the thread, stored, and announced like an answer. A conversation with no
    meeting, or minutes that cannot be taken, get a note, never an error."""
    who = _which_chat(agent)
    s = store.get_session(user.email, who)
    await _hydrate(user.email, s, who)
    if s.streaming:
        return HTMLResponse(render.note("Wait for the agents to finish, then ask again."))
    found = _last_meeting(s.messages)
    if not found:
        return HTMLResponse(render.note(
            "No meeting in this conversation yet. Press Meeting and ask the team something."))
    asked, said = found
    names = list(dict.fromkeys(n for n, _ in said))
    got = await agent_minutes.take(user.email, asked, said, names)
    if not got:
        return HTMLResponse(render.note("The minutes could not be taken just now. Try again in a moment."))
    lead_name = said[0][0]
    lead_id = _agent_id_of(s.messages, lead_name)
    reply = _finished_reply(lead_id, lead_name, got["text"], agent_chat_replies.question_text(asked),
                            minutes=True)
    s.messages.append(reply)
    saved = await _save_logged(user.email, s)
    agent_events.publish("speaking_started", agent_id=lead_id,
                         user_email=user.email, chars=len(got["text"]))
    return HTMLResponse(render.agent_bubble(lead_name, got["text"], None,
                                            label=agent_minutes.LABEL, at=reply["at"], agent_id=lead_id,
                                            chat_id=s.chat_id if saved else None, reply_id=reply["reply_id"]))


@router.get("/tasks/agents/chat/stream", include_in_schema=False)
async def agent_chat_stream(request: Request,
                            agent: str = "",
                            user: CurrentUser = Depends(current_user)
                            ) -> EventSourceResponse:
    who = _which_chat(agent)
    s = store.get_session(user.email, who)

    async def gen():
        # Only ever answer an unanswered message. A browser reconnects an
        # EventSource by itself, and without this the reconnect re-runs the
        # whole round: an infinite loop that costs real money.
        if not s.messages or s.messages[-1].get("role") != "user":
            # Do NOT clear s.streaming here. A reconnect can reach this branch
            # while the owning round is still running, and clearing it would
            # drop the double-submit guard mid-turn.
            yield {"event": "close", "data": ""}
            return

        # Claim the round before the first await, by flipping the tail off
        # "user". Anything reconnecting from here on fails the check above.
        my_generation = s.generation
        claim = {"role": "round", "content": ""}
        s.messages.append(claim)
        try:
            agents = await _agents_for(user.email)
            # True once anything is waiting behind this round, and it stays
            # true for the rest of the drain: every message after the first is
            # one of several on screen at once.
            quote = bool(s.queued)
            while True:
                # Before the round, so the agents answering this message are
                # the ones reading the notes.
                await _keep_within_budget(user.email, s, agents)
                async for event in _run_round(user.email, s, agents, request,
                                              quote=quote, private=who):
                    yield event

                # Anything typed while that was running gets answered now, on
                # this same connection. One round at a time still holds; the
                # queue only changes whether a message waits or is refused.
                if s.generation != my_generation:
                    break
                if request is not None and await request.is_disconnected():
                    break
                nxt = _take_queued(s)
                if nxt is None:
                    break
                # The id already drawn on the page for this message (see
                # agent_chat_send), not a fresh one: _run_round wraps every
                # fragment in the turn this names, and a fresh id here would
                # name a turn the browser never rendered.
                s.turn_id = _take_queued_turn_id(s)
                # The claim moves to the top again. Between rounds the tail is
                # an assistant message, and appending a user message would put
                # "user" back on the tail, which is exactly the shape a
                # reconnecting EventSource reads as "nobody has answered this
                # yet" and would run a second round for.
                _drop(s.messages, claim)
                s.messages.append(_queued_turn(s, nxt, s.turn_id))
                s.messages.append(claim)
                quote = True
                # No bubble is emitted: the send that queued this already
                # returned one and the browser has drawn it.
        finally:
            # Everything up to the release below is synchronous, and has to
            # stay that way. When the browser leaves mid round (opening App
            # Builder closes the EventSource), sse-starlette cancels this
            # generator through an anyio task group, and anyio cancellation
            # is level triggered: any await in here is cancelled again, and
            # CancelledError is not an Exception, so nothing after that await
            # runs. The save used to sit in front of the release, so a
            # cancelled round kept s.streaming set for good and every later
            # message queued behind a round that no longer existed. Seen in
            # production 2026-09-16 13:39:23 UTC: five sends, no answers.
            still_ours = (s.generation == my_generation
                          and any(m is claim for m in s.messages))
            if still_ours:
                # Normally the drain above leaves nothing queued: it only
                # stops on an empty queue, and nothing can be queued between
                # that and the release because nothing awaits in between. So
                # anything still here was queued behind a round that ended
                # early (cancelled, disconnected, or failed), and no drain is
                # coming for it. Left in s.queued it would be invisible on a
                # reload, gone on a restart, and answered out of order after
                # whatever the person sends next, under a turn id from a page
                # that may be gone. So it moves into the conversation as an
                # unanswered turn, under the id the page already drew, and is
                # saved with the rest. It is not answered by itself: the next
                # message the person sends starts a round, and that round's
                # agents read it as history.
                left = []
                while True:
                    nxt = _take_queued(s)
                    if nxt is None:
                        break
                    left_tid = _take_queued_turn_id(s)
                    # Never answered by a round of its own: later rounds
                    # read its description, so the picture is let go.
                    s.pictures.pop(left_tid, None)
                    left.append(_queued_turn(s, nxt, left_tid))
                if left:
                    # Above the claim, not after it, for the same reason the
                    # drain moves it: a "user" tail is what a reconnecting
                    # EventSource reads as a round nobody has run.
                    _drop(s.messages, claim)
                    s.messages.extend(left)
                    s.messages.append(claim)
                # An answer now holds the tail, so the bookkeeping marker has
                # done its job. If nothing answered, it stays: the tail must
                # not fall back to "user" or a reconnect re-runs the round.
                if s.messages[-1] is not claim:
                    _drop(s.messages, claim)
            # Only clear the flag if this round still owns this generation.
            # New chat can bump s.generation and let a fresh send re-claim
            # streaming while this round is still unwinding; clearing it
            # unconditionally would drop that newer claim's double-submit
            # guard and let a third send run a round concurrently with it.
            #
            # Released before the save rather than after it, so that neither
            # a cancel nor a hung database can keep the room. A send that
            # lands while the save is in flight now starts its own round
            # instead of queueing behind one that has already stopped
            # draining, and its round saves again when it finishes.
            if s.generation == my_generation:
                s.streaming = False
            if still_ours:
                await _save_despite_cancel(user.email, s)
            yield {"event": "close", "data": ""}

    return EventSourceResponse(gen())


@router.post("/tasks/agents/chat/approve", include_in_schema=False)
async def agent_chat_approve(ask_id: str = Form(...),
                             approved: str = Form(...),
                             agent: str = Form(""),
                             user: CurrentUser = Depends(current_user)
                             ) -> HTMLResponse:
    """Answer one agent's request to run a tool.

    Addressed by the question, not by the agent, because one agent can have
    two questions outstanding. The question lives in the asker's own session,
    so there is nothing a stranger can address. The held conversation goes
    from here straight into _resume_turn without ever having been in a
    browser.
    """
    s = store.get_session(user.email, _which_chat(agent))
    if ask_id not in s.pending:
        # The page said which conversation it was showing, but the question
        # may have been asked in another of this person's (a private chat
        # answered from the room's page, or the form field left empty).
        s = store.session_holding(user.email, ask_id) or s
    # Looked up, not popped: a stranger's click or a click mid round must not
    # discard the real owner's still-pending question, so nothing is taken
    # off the session until both of those are ruled out.
    pending = s.pending.get(ask_id)
    if not isinstance(pending, dict) or not pending.get("calls"):
        return HTMLResponse(render.note(
            "That question is no longer waiting for an answer."))
    # Belt and braces, checked before anything is popped. The payload names
    # who was asked; the session is already per person, so these can only
    # disagree if something upstream changed.
    if pending.get("user_email") and pending["user_email"] != user.email:
        log.warning("agent chat: refused an approval from the wrong person")
        return HTMLResponse(render.note(
            "That question is no longer waiting for an answer."))

    # Which agent asked is still needed: to name the speaker, and to resume
    # the right one. It is read off the held payload rather than taken from
    # the form, so a browser cannot point an answer at a different agent.
    agent_id = str(pending.get("agent_id") or "")
    agents = await _agents_for(user.email)
    name = _name_for(agent_id, agents) or "Agent"

    if s.streaming:
        # Another agent in this round is still running. Agents run one at a
        # time, never in parallel: a turn can run tools and this box has
        # 3.8GB of RAM. Leave the question in place and hand back the same
        # buttons rather than a bare note, or hx-swap would replace them and
        # the person could never answer once the round finished.
        busy = render.note("The others are still answering. Try again in a "
                           "moment.")
        page_pending = _pending_for_page(pending)
        if not page_pending:
            return HTMLResponse(busy)
        return HTMLResponse(
            busy + render.approval_bubble(name, ask_id,
                                          page_pending["calls"]))

    yes = (approved or "").strip().lower() in ("yes", "true", "1", "on")
    return HTMLResponse(
        await _apply_pending_answer(user.email, s, ask_id, yes, agents))


def _pending_ask_id(s: store.RoomSession) -> str:
    """Which waiting question a typed yes or no is answering.

    The only one waiting, or nothing. A word like "yes" carries no clue about
    which question it belongs to, and each question runs a tool: sending an
    email is not undone by explaining afterwards that the other one was meant.

    An earlier version preferred whichever agent spoke most recently, on the
    grounds that its question is the one at the bottom of the screen. A test
    written for it caught the flaw at once: with Ada and Mia both waiting,
    "yes" ran Mia's send_email because Mia happened to answer second. Order of
    arrival is not consent.
    """
    pendings = list(s.pending)
    return pendings[0] if len(pendings) == 1 else ""


async def _apply_pending_answer(email: str, s: store.RoomSession, ask_id: str,
                                yes: bool, agents: list[dict]) -> str:
    """Answer one waiting question, and return what to draw for it.

    Shared by the Yes and No buttons and by typing "yes" into the composer,
    so an answer means the same thing however it was given. It was not
    shared before, and typing "yes" went to the whole room: seven agents
    heard it, all seven passed, and the change the person had just approved
    was never applied while the panel said nobody had anything to add.

    A team job's step that asked is checked first: if the job was stopped
    (or ended by the sweep) while the question waited, nothing runs.
    """
    pending = s.pending.get(ask_id)
    if not isinstance(pending, dict) or not pending.get("calls"):
        s.pending.pop(ask_id, None)
        return render.note("That question is no longer waiting for an answer.")
    agent_id = str(pending.get("agent_id") or "")
    name = _name_for(agent_id, agents) or "Agent"
    if pending.get("job_step_id"):
        held = await _job_step_still_held(email, pending, s.chat_id)
        if held is None:
            # Could not tell. Not a licence to run the tool, and no reason
            # to throw the question away: it stays, buttons and all.
            page_pending = _pending_for_page(pending) or {}
            return (render.note("That job could not be checked just now. "
                                "Try again in a moment.")
                    + render.approval_bubble(name, ask_id,
                                             page_pending.get("calls") or []))
        if not held:
            s.pending.pop(ask_id, None)
            _clear_awaiting(s.messages, ask_id)
            s.messages.append({"role": "note", "content": JOB_STOPPED})
            try:
                await store.save_chat(email, s)
            except Exception:                               # noqa: BLE001
                log.exception("agent chat: could not save after dropping a "
                              "stopped job's question")
            return render.note(JOB_STOPPED)
    s.pending.pop(ask_id, None)
    # A team job's step that stopped to ask (agent_job_worker._hold). Its
    # place in the job rides on every question it asks, and its answers are
    # labelled with it. All empty for an ordinary question, which then takes
    # exactly the path it always took.
    job_step_id = str(pending.get("job_step_id") or "")
    job_generation = s.generation
    job_carry = ({k: pending[k] for k in _JOB_PENDING_KEYS if k in pending}
                 if job_step_id else {})
    job_fields = _job_fields(pending) if job_step_id else {}
    label = render.step_label(job_fields) if job_fields else ""
    # Cleared here, before the resume runs, so a reload shows no stale Yes
    # and No whatever _resume_turn does next.
    feedback_question = pending.get("feedback_question")
    if feedback_question is None:
        # Bind legacy approvals to the turn which originally asked permission.
        original = ""
        for msg in s.messages:
            if msg.get("role") == "user":
                original = agent_chat_replies.question_text(msg.get("content"))
            if (msg.get("awaiting") or {}).get("ask_id") == ask_id:
                feedback_question = original
                break
    _clear_awaiting(s.messages, ask_id)

    try:
        saved = pending.get("evidence_request")
        audience = contextlib.nullcontext()
        owns_agent = any(a.get("id") == agent_id for a in agents)
        if job_step_id and isinstance(saved, dict) and not owns_agent:
            raise ValueError("The assigned agent is no longer in the owner's roster.")
        if isinstance(saved, dict) and owns_agent:
            audience = agent_evidence.panel_turn(email, agent_id, saved["question"],
                                                 saved["prior"], saved["receipts"])
        with audience:
            out = await _resume_turn(
                user_email=email, agent_id=agent_id,
                conversation=list(pending.get("conversation") or []),
                calls=list(pending.get("calls") or []), approved=yes)
    except Exception:                                       # noqa: BLE001
        log.exception("agent chat: resume failed for %s", agent_id)
        try:
            await store.save_chat(email, s)
        except Exception:                                   # noqa: BLE001
            log.exception("agent chat: could not save after a failed "
                          "approval")
        if job_step_id:
            # The question is gone, so the job would wait on it forever.
            await _carry_job_on(job_step_id, None, pending)
        # The pending stays popped. On a timeout the tool may already have
        # run, so putting the question back and offering Yes again could run
        # it a second time. Failing closed here is deliberate, not a bug.
        return render.note(
            "That could not be completed, so it is no longer waiting for "
            "an answer.")
    if job_step_id and s.generation != job_generation:
        # New chat stopped the job while its approved operation was in flight.
        await _carry_job_on(job_step_id, None, pending)
        return render.note("This conversation was cleared while the approved step was running.")
    answer = out.get("answer") or ""

    raw_pending = out.get("pending")
    page_pending = (_pending_for_page(raw_pending)
                    if isinstance(raw_pending, dict) else None)
    if page_pending:
        # It asked again. Same rules, and a new question, so a new id: the
        # one just answered is spent.
        next_ask = _ask_id()
        s.pending[next_ask] = dict(raw_pending, feedback_question=feedback_question, **job_carry)
        awaiting = dict(page_pending)
        awaiting["ask_id"] = next_ask
        s.messages.append({"role": "assistant", "at": _now_iso(), "agent_id": agent_id,
                           "agent_name": name, "content": answer,
                           "awaiting": awaiting, "private_sources": bool(out.get("private_sources")), **job_fields})
        html = ((render.agent_bubble(name, answer, label=label, at=_now_iso(), agent_id=agent_id)
                 if answer else "")
                + render.approval_bubble(name, next_ask,
                                         page_pending["calls"]))
    else:
        reply = _finished_reply(agent_id, name, answer, feedback_question,
                                private_sources=bool(out.get("private_sources")), **job_fields)
        s.messages.append(reply)

    saved = await _save_logged(email, s)
    if not page_pending:
        html = render.agent_bubble(name, answer, label=label, at=reply["at"], agent_id=agent_id,
                                   chat_id=s.chat_id if saved and feedback_question else None,
                                   reply_id=reply["reply_id"])
    if job_step_id:
        # After the save, so the answer is in the row before the job moves
        # on and the worker posts into this same conversation.
        await _carry_job_on(job_step_id, out if saved or not out.get("private_sources") else None, pending)
    return html


#: What a held job step's payload carries besides the held turn itself
#: (agent_job_worker._hold), copied onto a question it asks again.
_JOB_PENDING_KEYS = ("job_step_id", "job_id", "job_step", "job_of")

#: Said instead of running a job step's tool when the job ended while its
#: question waited.
JOB_STOPPED = "That job was stopped, so this was not run."


async def _job_step_still_held(email: str, pending: dict, chat_id: str | None) -> bool | None:
    """Whether a job step's question may still be answered: its job is this
    person's, still waiting on them, and this step still the one held.
    None when the job could not be read."""
    job_id = str(pending.get("job_id") or "")
    step_id = str(pending.get("job_step_id") or "")
    try:
        job = await job_store.for_owner(job_id, email) if job_id else None
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not read job %s before an answer",
                    job_id, exc_info=True)
        return None
    if not job or job.get("status") != "needs_you":
        return False
    step = next((st for st in job.get("steps") or [] if str(st.get("id")) == step_id), None)
    if not step or step.get("status") != "running":
        return False
    if pending.get("evidence_request") is not None:
        return bool(job.get("owner_team_chat") and job.get("chat_id") == chat_id
                    and step.get("agent_id") == pending.get("agent_id"))
    return True


async def drop_job_questions(email: str, job_id: str) -> int:
    """Take a stopped job's waiting questions out of the room, so no Yes is
    offered for a job that no longer runs. Returns how many went.

    The room's session, loaded if it is not (the questions are saved with
    the conversation). The answer path checks the job anyway
    (_job_step_still_held); this is so a reload does not offer the buttons.
    Never raises.
    """
    try:
        s = store.get_session(email, None)
        await _hydrate(email, s, None)
        mine = [ask for ask, p in list(s.pending.items())
                if isinstance(p, dict) and p.get("job_step_id")
                and str(p.get("job_id") or "") == job_id]
        for ask in mine:
            s.pending.pop(ask, None)
            _clear_awaiting(s.messages, ask)
        if mine and s.chat_id:
            await _save_despite_cancel(email, s)
        return len(mine)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not drop job %s's questions", job_id,
                    exc_info=True)
        return 0


def _job_fields(pending: dict) -> dict:
    """The stored message's job keys, the ones thread() labels it from."""
    return {"job_id": pending.get("job_id"), "step": pending.get("job_step"),
            "of": pending.get("job_of")}


async def _carry_job_on(step_id: str, out: dict | None,
                        pending: dict) -> None:
    """Hand the answer to the job worker. Its trouble is never the
    person's: the answer is already drawn and saved either way."""
    try:
        await agent_job_worker.resume_after_answer(
            step_id, out, job_id=str(pending.get("job_id") or "") or None)
    except Exception:                                       # noqa: BLE001
        log.exception("agent chat: could not hand an answer to job step %s",
                      step_id)


@router.get("/tasks/agents/chat/thread", include_in_schema=False)
async def agent_chat_thread(agent: str = "",
                            user: CurrentUser = Depends(current_user)
                            ) -> HTMLResponse:
    """The conversation so far.

    The panel asks for this on load, and again whenever it switches between
    the room and a private conversation. Both are permanent, so arriving
    mid-conversation should show the conversation.
    """
    who = _which_chat(agent)
    s = store.get_session(user.email, who)
    await _hydrate(user.email, s, who)
    return HTMLResponse(render.thread(s.messages, private=bool(who), chat_id=s.chat_id,
                                      jobs=await _jobs_for_thread(user.email,
                                                                  s)))


async def _stop_live_jobs(email: str) -> None:
    """Stop this person's running or paused team job, for New chat.

    The job's card, and its Stop button, were in the conversation just
    emptied. Left running, the job would post its results into the fresh
    one, and hold the person's one running slot with nothing on screen to
    stop it by. Only the room: a job posts there and nowhere else
    (agent_job_worker.post_to_room). Never raises: clearing must work
    whatever the job store does.
    """
    try:
        stopped = await job_store.cancel_live(email)
    except Exception:                                       # noqa: BLE001
        log.warning("agent chat: could not stop the running job on New chat",
                    exc_info=True)
        return
    for job in stopped or []:
        job_id = str(job.get("job_id") or "")
        # The row first, then the work, as the Stop button does
        # (routes_agent_jobs.job_cancel).
        agent_job_worker.cancel(job_id)
        agent_events.publish("job_finished",
                             agent_id=str(job.get("lead_agent_id") or ""),
                             user_email=email, job_id=job_id,
                             status="cancelled")


@router.post("/tasks/agents/chat/clear", include_in_schema=False)
async def agent_chat_clear(agent: str = Form(""),
                           user: CurrentUser = Depends(current_user)
                           ) -> HTMLResponse:
    """Empty the room and start again.

    The row is kept and emptied rather than deleted, so there stays exactly
    one conversation per person and nothing has to decide which of two is
    the real one.
    """
    who = _which_chat(agent)
    s = store.get_session(user.email, who)
    await _hydrate(user.email, s, who)
    # Replaced, never cleared in place: a round still running holds these
    # objects and must keep writing into the ones it started with rather
    # than into the fresh conversation.
    s.messages = []
    s.pending = {}
    # Emptied with everything else. A message typed into the conversation that
    # was just cleared must not be answered inside the new one.
    s.queued = []
    # Kept in lockstep with `queued`: a leftover id here would let a message
    # queued after this clear be answered under a turn id from before it,
    # one nothing on screen has that id for any more.
    s.queued_turn_ids = []
    s.queued_meet = {}
    s.turn_id = ""
    s.summary = ""
    s.summarised_upto = 0
    s.streaming = False
    # Invalidate any round still running against what was just emptied.
    s.generation += 1
    if who is None:
        await _stop_live_jobs(user.email)
    if s.chat_id:
        try:
            await store.save_chat(user.email, s)
        except Exception:                                   # noqa: BLE001
            log.exception("agent chat: could not save after clearing")
    return HTMLResponse(render.empty_thread(private=bool(who)))
