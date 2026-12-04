"""Whether an agent is working right now, and how long its last run took.

An agent is not a service that is up or down: it is asleep until something
asks it to do a thing. So a card asks two questions, not one. It is WORKING
while a run is actually in flight. Once a run has finished, it is READY,
whether that run ended a second ago or a week ago, unless the run itself
needs a person: WAITING when it stopped to ask something, FAILED when it did
not finish cleanly. There used to be a fourth state, AWAKE, for a while after
a run finished, so that a card did not say "Idle" one second after Ada
answered a question. It answered the wrong question: nobody watching wants to
know whether a request is in flight this instant, they want to know whether
the agent they just spoke to still works, which is true forever once it is
true at all.

Recording is deliberately fire and forget. An agent run must never fail
because the bookkeeping around it failed, so every function here swallows its
own errors and the caller is not asked to handle them.
"""
import contextlib
import contextvars
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text as sql_text

import agent_escalation
import agent_events
from db import session

logger = logging.getLogger(__name__)

#: A run unfinished longer than this is treated as failed rather than as an
#: agent that has been awake for hours. Two values, because the two paths
#: have very different worst cases and one number cannot be honest about
#: both.
#:
#: A chat turn is bounded by CHANNEL_MAX_TOOL_ITERATIONS (7) completions of
#: up to CHANNEL_HTTP_TIMEOUT_SECONDS (60) each, so roughly seven minutes of
#: model time plus tool time, and then the write-up after the cap, which gets
#: FINAL_ROUND_MIN_TIMEOUT_SECONDS (120). That was nine minutes and ten was
#: room over it.
#:
#: Twelve, not ten, since agents moved to free models. A free agent that
#: keeps hitting a failing provider spends its whole pool over the turn, and
#: each id it gives up on is one more 60 second completion on this path: two
#: fallback ids is 120 seconds on top, so the worst case is 420 + 120 + 120,
#: eleven minutes. Ten would have reported a turn that was still going as
#: failed, and it is the last turn of a bad day that gets called dead, not a
#: healthy one. A test derives both numbers from the runner's constants.
#:
#: Twenty one, not twelve, since a free agent can move to the paid model
#: partway through a turn (2026-09-17). The worst turn is now 1170 seconds
#: (agent_runner.worst_turn_seconds with 7 rounds at 60): one free answer
#: and seven paid rounds at 90, or seven free rounds and three paid ones,
#: and then either way a paid write-up that times out at 120 and a free
#: write-up that spends all three free ids at 120 each. Twenty one minutes
#: is that plus one paid round. Seventeen, the first figure, left out the
#: failed paid write-up and priced the fallback ids at the round timeout.
#:
#: Both windows here are fixed numbers, not computed. The token lifetime is
#: computed from worst_turn_seconds at import, so it follows
#: AGENT_FREE_MODELS, AGENT_PAID_TIMEOUT_SECONDS and AGENT_PAID_EXTRA_ROUNDS;
#: these do not. The cut-off test in test_agent_activity reads those settings
#: from wherever it runs, so run it where the settings differ before trusting
#: these numbers there.
#:
#: Twenty three, not twenty one, because the free pool grew from three ids
#: to four on 2026-09-28 (6182406aa) and nothing raised this with it. Each
#: id costs one more write-up, so the worst turn went from 1170 seconds to
#: 1290, and twenty one minutes stopped clearing it at all, never mind by a
#: round. A chat turn past twenty one minutes has been reported as failed
#: while it was still working ever since.
STALE_AFTER_CHANNEL = timedelta(minutes=23)

#: A scheduled run uses MAX_TOOL_ITERATIONS (8) and HTTP_TIMEOUT_SECONDS
#: (240), so twenty minutes of model time alone is healthy before a single
#: tool has run. Ten minutes here would mark a working schedule as failed
#: while it was still going, which is this constant's own failure mode in
#: the other direction. Nobody is watching a schedule in real time, so the
#: cost of waiting is nothing.
#:
#: Fifty, not forty five, for the same free-model reason: each fallback id
#: costs one more 240 second completion here, so 1920 for the rounds plus
#: 480 for two fallbacks plus 240 for the write-up is 2640 seconds, forty
#: four minutes. Forty five cleared that by sixty seconds, which is not
#: margin when tool time is not counted in it at all.
#:
#: Sixty five, not fifty, for the move to the paid model: eight free rounds,
#: three paid rounds, a paid write-up that times out and a free write-up
#: that spends all three free ids, all at 240 seconds, is 3600 seconds,
#: sixty minutes, and a round of headroom is sixty four.
#:
#: Seventy, not sixty five, for the fourth free id: the count above spends
#: "all three free ids", and there are four since 6182406aa, which is one
#: more 240 second write-up. Eight free rounds, three paid rounds, a paid
#: write-up and a free write-up that spends four ids is 3840 seconds, and a
#: round of headroom is 4080, sixty eight minutes.
#:
#: Both of these follow len(FREE_MODELS). Growing the pool grows every
#: worst case here, and the two cut-off tests are what say so: they have
#: been red since the pool grew and nobody ran them.
STALE_AFTER_SCHEDULE = timedelta(minutes=70)

SOURCE_SCHEDULE = "schedule"
SOURCE_CHANNEL = "channel"
#: The main chat in Open WebUI: Auto (Free), an @-mentioned agent on the IO
#: pipe, or the ask_agents tool. Added 2026-10-29, because before it these
#: runs were written as SOURCE_CHANNEL and were therefore indistinguishable
#: from Discord's. The busiest surface on the platform was the one with no
#: measurements at all. See `main_chat()` below for why the mark is safe.
SOURCE_CHAT = "chat"
#: Another agent asked for this run. The office reads it to say who is
#: helping whom, which is a fact about a row rather than an animation.
SOURCE_COLLEAGUE = "colleague"
#: Started from outside through an automation key (routes_automation): an
#: n8n workflow, a script. The office shows it like a scheduled run.
SOURCE_AUTOMATION = "automation"
#: Every agent was asked at once, because the words called a meeting.
#: agent_routing detects one and makes nobody allowed to pass, but until
#: this existed the runs it started were indistinguishable from five people
#: being asked five separate questions: `source` was only ever schedule,
#: channel or colleague. The office cannot draw a meeting it cannot see.
SOURCE_MEETING = "meeting"
#: A step of a team job, run by the job worker (agent_job_worker) after the
#: person pressed Start. Nobody is sitting in a chat waiting for it, but the
#: office and the run log must still tell a step from a chat turn.
SOURCE_JOB = "job"
#: An App Builder job the agent started (routes_code /create, /apply). The
#: run lasts as long as the build: opened when the job is spawned, closed
#: by the execution pipeline when the item finishes (finish_task_runs).
SOURCE_BUILD = "build"
#: A build runs the Claude Code CLI for minutes, and a long one with the
#: fix passes behind it for longer; the pipeline closes the run itself, so
#: this only catches a process that died mid-build.
STALE_AFTER_BUILD = timedelta(minutes=45)

#: The four values tasks.agent_step.status may hold, named so the code that
#: produces an outcome can say which one it means.
#:
#: These matter more than status columns usually do. The design commissions
#: this table to answer one question a week from now -- "how often a handoff
#: happened, how often it ended ok" -- so a status that is wrong is a wrong
#: answer to the only question the table exists for. It was: the status used
#: to be read back off the sentence the model sees, matching the prefix
#: "Refused:", and no handoff refusal starts with that word, so every refusal
#: was filed as ok and `failed` was never written at all (review,
#: 2026-09-29). Nothing reads prose for this now.
STEP_OK = "ok"
#: The tool ran and failed, or could not be reached.
STEP_FAILED = "failed"
#: The tool was not run, on purpose, and the agent was told why.
STEP_REFUSED = "refused"
#: The tool is waiting on the owner to say yes.
STEP_HELD = "held"


def _stale_after(source: str):
    """How long a run of this kind may go unfinished before it is a failure."""
    return (STALE_AFTER_SCHEDULE if source == SOURCE_SCHEDULE
            else STALE_AFTER_BUILD if source == SOURCE_BUILD
            else STALE_AFTER_CHANNEL)


#: Whether the round in flight was called as a meeting.
#:
#: A ContextVar rather than an argument because _turn_for and _run_turn sit
#: between the routing decision and the row being written, which is the same
#: reason agent_escalation.asking carries the person's words this way.
_MEETING: contextvars.ContextVar = contextvars.ContextVar(
    "agent_activity_meeting", default=False)


@contextlib.contextmanager
def meeting_round():
    """Mark every run started inside this block as part of one meeting."""
    token = _MEETING.set(True)
    try:
        yield
    finally:
        _MEETING.reset(token)


def in_meeting() -> bool:
    return bool(_MEETING.get())


#: Whether the turn in flight is a step of a team job. A ContextVar for the
#: same reason as _MEETING: the worker decides, start_run writes, and
#: _run_turn sits in between.
_JOB_STEP: contextvars.ContextVar = contextvars.ContextVar(
    "agent_activity_job_step", default=False)


@contextlib.contextmanager
def job_step():
    """Mark every run started inside this block as a step of a team job."""
    token = _JOB_STEP.set(True)
    try:
        yield
    finally:
        _JOB_STEP.reset(token)


def in_job_step() -> bool:
    return bool(_JOB_STEP.get())


#: Whether the turn in flight came from the main chat. A ContextVar for the
#: same reason as the two above: the route knows, start_run writes, and
#: _run_turn sits in between.
#:
#: Why this exists (2026-10-29): until now a main chat turn recorded
#: `source` as "channel", the same value Discord uses, because channel is
#: the fallback and nothing else fitted. So the 136 channel rows could not
#: be split, and there was NO latency, failure rate or cost for the main
#: chat anywhere in the database. Three fixes shipped to that chat the same
#: day could not be shown to have changed a single number.
#:
#: Marked at the route rather than guessed from the body, and it is sound to
#: mark the whole route: POST /agents/chat has exactly three callers, all
#: Open WebUI pipes in the main chat (auto_router_pipe, io_gateway_pipe,
#: agents_tool). The agents PANEL is a different router, /tasks/agents/chat,
#: and the bots come in through /agents/turn.
_MAIN_CHAT: contextvars.ContextVar = contextvars.ContextVar(
    "agent_activity_main_chat", default=False)


@contextlib.contextmanager
def main_chat():
    """Mark every run started inside this block as a main chat turn."""
    token = _MAIN_CHAT.set(True)
    try:
        yield
    finally:
        _MAIN_CHAT.reset(token)


def in_main_chat() -> bool:
    return bool(_MAIN_CHAT.get())


async def start_run(agent_id: str, user_email: str, source: str,
                    parent_run_id: str | None = None,
                    task_id: str | None = None) -> str | None:
    """Record that an agent has started working. Returns the run id, or None.

    None means the bookkeeping failed, and the caller carries on regardless:
    the run itself matters, this does not.

    `parent_run_id` is the run that asked for this one, for a handoff. None
    for a run nobody asked for, which is every run that existed before
    agents could ask each other.

    `task_id` is the tasks.items row this run IS, for a build (SOURCE_BUILD):
    the execution pipeline closes the run by it when the item finishes.
    """
    if not agent_id or not user_email:
        return None
    run_id = str(uuid.uuid4())
    try:
        async with session() as s:
            await s.execute(
                sql_text(
                    "INSERT INTO tasks.agent_run "
                    "(id, agent_id, user_email, source, status, parent_run_id, task_id) "
                    "VALUES (:id, :agent_id, :user_email, :source, 'running', "
                    ":parent_run_id, CAST(:task_id AS UUID))"),
                {"id": run_id, "agent_id": agent_id,
                 "user_email": user_email, "source": source,
                 "parent_run_id": parent_run_id,
                 "task_id": str(task_id) if task_id else None})
            await s.commit()
        # After the commit, so the office is never told about a run the
        # database does not have.
        agent_events.publish("run_started", agent_id=agent_id,
                             user_email=user_email, source=source)
        return run_id
    except Exception:                                       # noqa: BLE001
        logger.warning("could not record the start of an agent run",
                       exc_info=True)
        return None


async def finish_run(run_id: str | None, status: str,
                     usage: agent_escalation.TurnUsage | None = None) -> None:
    """Close a run out. Safe to call with None, which is what start_run
    returns when it could not write.

    `usage` is the turn's agent_escalation.TurnUsage when the caller has one:
    which model answered, why the turn moved to the paid model, and the
    tokens and dollars it spent. Written in the same statement as the finish,
    so a row that says it finished also says what it cost."""
    if not run_id:
        return
    try:
        # RETURNING because the live office routes by owner and this call
        # only knows the run id: same statement, no extra round trip.
        async with session() as s:
            if usage is None:
                result = await s.execute(
                    sql_text(
                        "UPDATE tasks.agent_run "
                        "SET finished_at = now(), status = :status "
                        "WHERE id = :id "
                        "RETURNING agent_id, user_email"),
                    {"id": run_id, "status": status})
            else:
                result = await s.execute(
                    sql_text(
                        "UPDATE tasks.agent_run "
                        "SET finished_at = now(), status = :status, "
                        "model = :model, "
                        "escalation = COALESCE(:escalation, escalation), "
                        "prompt_tokens = :prompt_tokens, "
                        "completion_tokens = :completion_tokens, "
                        "cost_usd = :cost_usd, "
                        "rounds = :rounds "
                        "WHERE id = :id "
                        "RETURNING agent_id, user_email"),
                    {"id": run_id, "status": status,
                     "model": usage.model,
                     "escalation": usage.escalation,
                     "prompt_tokens": usage.prompt_tokens,
                     "completion_tokens": usage.completion_tokens,
                     "cost_usd": usage.cost_usd,
                     "rounds": usage.rounds})
            row = result.first()
            await s.commit()
        if row is not None:
            agent_events.publish("run_finished", agent_id=row[0],
                                 user_email=row[1], status=status)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not record the end of an agent run",
                       exc_info=True)


#: What a build's outcome (routes_execution outcome.kind) says about the
#: agent's run: the item's own words, in the run's own vocabulary.
BUILD_OUTCOME_STATUS = {"completed": "completed", "needs_steps": "completed",
                        "needs_input": "waiting", "failed": "failed"}


async def finish_task_runs(task_id, status: str) -> int:
    """Close every open run that IS this build (start_run task_id), with
    `status`, and tell the office. Returns how many were closed.

    Called from the execution pipeline when a tasks.items row reaches its
    end, whatever the end was. Fails open like the rest of this module: a
    build must never fail because its bookkeeping did.
    """
    if not task_id:
        return 0
    try:
        async with session() as s:
            rows = (await s.execute(
                sql_text(
                    "UPDATE tasks.agent_run "
                    "SET finished_at = now(), status = :status "
                    "WHERE task_id = CAST(:task_id AS UUID) AND finished_at IS NULL "
                    "RETURNING agent_id, user_email"),
                {"task_id": str(task_id), "status": status})).all()
            await s.commit()
        for row in rows:
            agent_events.publish("run_finished", agent_id=row[0],
                                 user_email=row[1], status=status)
        return len(rows)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not close the runs of a build", exc_info=True)
        return 0


async def record_step(run_id: str | None, agent_id: str, user_email: str,
                      tool: str, status: str,
                      target_agent_id: str | None = None) -> None:
    """Record one tool call: what ran, for whom, and how it ended.

    One write, not a start-then-finish pair. By the time the tool loop calls
    this the call has already run and its status is already known, so a row
    opened as 'running' and immediately overwritten describes no in-flight
    window anyone could ever observe -- it only bought a second round trip
    and a second commit on a hot path. (There used to be a start_step /
    finish_step pair here; removed 2026-09-29 for exactly that reason.)

    Safe to call with no run_id: a run that was never recorded (start_run
    returned None) has nothing for a step to hang off. No arguments and no
    result are stored, only the tool's name. See the migration for why.
    """
    if not run_id or not tool:
        return
    try:
        async with session() as s:
            await s.execute(
                sql_text(
                    "INSERT INTO tasks.agent_step "
                    "(id, run_id, agent_id, user_email, tool, "
                    "target_agent_id, status, finished_at) "
                    "VALUES (:id, :run_id, :agent_id, :user_email, :tool, "
                    ":target, :status, now())"),
                {"id": str(uuid.uuid4()), "run_id": run_id,
                 "agent_id": agent_id, "user_email": user_email,
                 "tool": tool, "target": target_agent_id,
                 "status": status})
            await s.commit()
        agent_events.publish("tool_finished", agent_id=agent_id,
                             user_email=user_email, tool=tool, status=status)
        if target_agent_id and target_agent_id != agent_id:
            agent_events.publish("handoff", agent_id=agent_id,
                                 user_email=user_email, tool=tool,
                                 target_agent_id=target_agent_id,
                                 status=status)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not record a tool call", exc_info=True)


async def mark_escalated(run_id: str | None, reason: str | None) -> None:
    """Say a run moved to the paid model, the moment it moves.

    Not left to finish_run: the daily cap counts these rows, and a room round
    of several agents would otherwise count none of the moves still in flight.
    Never raises, like everything here."""
    if not run_id or not reason:
        return
    try:
        async with session() as s:
            await s.execute(
                sql_text("UPDATE tasks.agent_run SET escalation = :reason "
                         "WHERE id = :id"),
                {"id": run_id, "reason": reason})
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not record a move to the paid model",
                       exc_info=True)


async def paid_turns_today(user_email: str) -> int | None:
    """How many of this person's runs moved to the paid model since midnight
    UTC, or None when it could not be counted.

    None, not 0: the caller treats an uncounted day as a day at its cap and
    stays on the free model. Spending money because the count broke is the
    wrong way round."""
    if not user_email:
        return None
    try:
        async with session() as s:
            n = (await s.execute(
                sql_text(
                    "SELECT count(*) FROM tasks.agent_run "
                    "WHERE lower(user_email) = lower(:email) "
                    "AND escalation IS NOT NULL "
                    "AND started_at >= (date_trunc('day', now() AT TIME ZONE 'UTC') "
                    "AT TIME ZONE 'UTC')"),
                {"email": user_email})).scalar()
        return int(n or 0)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not count today's paid agent turns",
                       exc_info=True)
        return None


def _shape(row, now: datetime) -> dict:
    """One agent's activity, as the card needs to read it."""
    started = row["started_at"]
    finished = row["finished_at"]

    if finished is None:
        age = now - started
        if age > _stale_after(row["source"]):
            # Nothing is going to close this row: whatever was running died
            # without writing its finish. Saying "working" forever would be a
            # lie the card never recovers from, and so would falling through
            # to "ready": this row never finished, so it reads as the failure
            # it is.
            return {"state": "failed", "last_status": "failed",
                    "last_run_at": started.isoformat(),
                    "last_duration_seconds": None,
                    "source": row["source"]}
        return {"state": "working",
                "running_for_seconds": int(age.total_seconds()),
                "last_run_at": started.isoformat(),
                "source": row["source"]}

    # What somebody actually wants to know: is it doing something for me
    # right now, and did the last thing I asked for work. "Awake for ten
    # minutes" answered neither, which is why it felt wrong while being
    # perfectly accurate.
    status = row["status"]
    state = ("waiting" if status == "waiting"
             else "failed" if status == "failed"
             else "ready")
    return {"state": state,
            "last_status": status,
            "last_run_at": started.isoformat(),
            "last_duration_seconds": max(
                0, int((finished - started).total_seconds())),
            "source": row["source"]}


#: How far back the floor looks for a collaboration to draw. Minutes, not
#: hours: the office shows what is happening, and two robots still standing
#: together at teatime over a handoff from this morning would be a lie of
#: staleness rather than of invention.
HANDOFF_WINDOW_MINUTES = 5


def _shape_handoff(row) -> dict | None:
    """One handoff, as the floor needs to read it, or None to draw nothing.

    A handoff refused before the colleague was resolved records no target,
    and there is no second robot to draw a line to. A self-handoff is
    refused upstream anyway and would draw a line from a robot to itself.
    """
    asked = row["agent_id"]
    target = row["target_agent_id"]
    if not target or target == asked:
        return None
    return {"from": asked, "to": target, "status": row["status"],
            "at": row["started_at"].isoformat()}


async def handoffs_for(user_email: str) -> list[dict]:
    """The handoffs between this person's agents in the last few minutes.

    This is what lets the office draw one robot walking to another without
    inventing anything: every row here is a tool call that really happened,
    with the colleague's resolved id in it.

    Refusals are included. Showing only the handoffs that went well would be
    the flattering half of the truth, and the office's whole contract is that
    it draws what occurred.

    Scoped to the caller, like every other read in this module.
    """
    if not user_email:
        return []
    try:
        async with session() as s:
            rows = (await s.execute(
                sql_text(
                    "SELECT agent_id, target_agent_id, status, started_at "
                    "FROM tasks.agent_step "
                    "WHERE user_email = :email AND tool = :tool "
                    "  AND started_at > now() - make_interval(mins => :mins) "
                    "ORDER BY started_at DESC LIMIT 20"),
                {"email": user_email, "tool": "ask_colleague",
                 "mins": HANDOFF_WINDOW_MINUTES})).mappings().all()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read agent handoffs", exc_info=True)
        return []
    drawn = [_shape_handoff(r) for r in rows]
    return [d for d in drawn if d]


#: How far back the activity log reaches when a page opens. Hours: "what
#: happened while I was away" is a question about today, not about the
#: month, and the history view below is for the rest.
EVENTS_HOURS = 24
EVENTS_LIMIT = 60


def _shape_events(runs, steps, now: datetime) -> list[dict]:
    """Recorded runs and handoffs as the log lines the office draws, newest
    first. A run is one line while it is open and two once it has finished
    (started, then finished/failed/waiting at its finish time), so the log
    reads in the order things happened rather than one line per run."""
    out = []
    for r in runs:
        started = r["started_at"]
        out.append({"at": started.isoformat(), "agent_id": r["agent_id"],
                    "key": "working", "text": "started working" +
                    (" from " + r["source"] if r["source"] else "")})
        finished = r["finished_at"]
        if finished is None:
            if now - started > _stale_after(r["source"]):
                out.append({"at": started.isoformat(), "agent_id": r["agent_id"],
                            "key": "failed", "text": "never finished"})
            continue
        status = r["status"] or "finished"
        key = ("waiting" if status == "waiting" else
               "failed" if status == "failed" else "ready")
        text = ("is waiting on you" if status == "waiting" else
                "failed" if status == "failed" else status)
        out.append({"at": finished.isoformat(), "agent_id": r["agent_id"],
                    "key": key, "text": text})
    for st in steps:
        shaped = _shape_handoff(st)
        if not shaped:
            continue
        refused = shaped["status"] in ("refused", "failed")
        out.append({"at": shaped["at"], "agent_id": shaped["from"],
                    "target_agent_id": shaped["to"],
                    "key": "failed" if refused else "working",
                    "text": "could not reach" if refused else "asked"})
    out.sort(key=lambda e: e["at"], reverse=True)
    return out[:EVENTS_LIMIT]


async def events_for(user_email: str) -> list[dict]:
    """The last day of this person's agents' recorded activity, as log
    lines, so the office's live card survives a reload and can say what
    happened while nobody was looking. Scoped to the caller like every
    other read here. Empty on any database trouble: the floor still draws."""
    if not user_email:
        return []
    try:
        async with session() as s:
            runs = (await s.execute(
                sql_text(
                    "SELECT agent_id, source, started_at, finished_at, status "
                    "FROM tasks.agent_run "
                    "WHERE user_email = :email "
                    "  AND started_at > now() - make_interval(hours => :hours) "
                    "ORDER BY started_at DESC LIMIT :lim"),
                {"email": user_email, "hours": EVENTS_HOURS,
                 "lim": EVENTS_LIMIT})).mappings().all()
            steps = (await s.execute(
                sql_text(
                    "SELECT agent_id, target_agent_id, status, started_at "
                    "FROM tasks.agent_step "
                    "WHERE user_email = :email AND tool = :tool "
                    "  AND started_at > now() - make_interval(hours => :hours) "
                    "ORDER BY started_at DESC LIMIT :lim"),
                {"email": user_email, "tool": "ask_colleague",
                 "hours": EVENTS_HOURS, "lim": EVENTS_LIMIT})).mappings().all()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read agent events", exc_info=True)
        return []
    return _shape_events(runs, steps, datetime.now(timezone.utc))


#: How far back the history view reaches. A week of runs is a few hundred
#: rows for a busy office and answers "what did they do, and what did it
#: cost" without a date picker.
HISTORY_DAYS = 7
HISTORY_LIMIT = 500


def _shape_history_row(r) -> dict:
    started, finished = r["started_at"], r["finished_at"]
    return {"agent_id": r["agent_id"], "source": r["source"],
            "status": r["status"] or ("running" if finished is None else "finished"),
            "started_at": started.isoformat(),
            "seconds": (max(0, int((finished - started).total_seconds()))
                        if finished is not None else None),
            "cost_usd": float(r["cost_usd"]) if r["cost_usd"] is not None else None,
            "model": r["model"]}


def _spend_by_day(rows: list[dict]) -> list[dict]:
    """Cost per calendar day (UTC), oldest first, from shaped rows."""
    days: dict[str, float] = {}
    for r in rows:
        day = r["started_at"][:10]
        days[day] = days.get(day, 0.0) + (r["cost_usd"] or 0.0)
    return [{"day": d, "cost_usd": round(c, 4)} for d, c in sorted(days.items())]


async def history_for(user_email: str) -> dict:
    """Every run of this person's agents in the last week, newest first,
    with what each cost and the spend per day. Every number is a
    tasks.agent_run row; the view filters, it does not invent."""
    if not user_email:
        return {"runs": [], "spend": [], "days": HISTORY_DAYS}
    try:
        async with session() as s:
            rows = (await s.execute(
                sql_text(
                    "SELECT agent_id, source, started_at, finished_at, status, "
                    "       cost_usd, model "
                    "FROM tasks.agent_run "
                    "WHERE user_email = :email "
                    "  AND started_at > now() - make_interval(days => :days) "
                    "ORDER BY started_at DESC LIMIT :lim"),
                {"email": user_email, "days": HISTORY_DAYS,
                 "lim": HISTORY_LIMIT})).mappings().all()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read agent history", exc_info=True)
        return {"runs": [], "spend": [], "days": HISTORY_DAYS}
    shaped = [_shape_history_row(r) for r in rows]
    return {"runs": shaped, "spend": _spend_by_day(shaped), "days": HISTORY_DAYS}


async def activity_for(user_email: str) -> dict:
    """The latest run of each of this person's agents, keyed by agent id.

    Scoped to the caller. One person's agent working is not another person's
    agent working, and an admin reading this must not see anyone else's.
    """
    if not user_email:
        return {}
    try:
        async with session() as s:
            rows = (await s.execute(
                sql_text(
                    "SELECT DISTINCT ON (agent_id) "
                    "  agent_id, source, started_at, finished_at, status "
                    "FROM tasks.agent_run "
                    "WHERE user_email = :email "
                    "ORDER BY agent_id, started_at DESC"),
                {"email": user_email})).mappings().all()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read agent activity", exc_info=True)
        return {}

    now = datetime.now(timezone.utc)
    return {r["agent_id"]: _shape(r, now) for r in rows}


def _shape_stats(row) -> dict:
    """One agent's record, as the Agent Office card reads it.

    Every number here is already in tasks.agent_run and none of it has ever
    been shown: measured on production 2026-09-24, Ada had 801 runs at 30.4s
    and 40% success while Iris had 26 at 5.4s and 100%. A person with seven
    agents has no way to tell those apart today.

    Shaped in Python rather than SQL so the empty cases are testable without
    a database. Two of them are real: an agent nobody has talked to yet has
    no runs at all, and a run in flight has no finished_at, so the seconds
    summed over it come back null.
    """
    runs = int(row["runs"] or 0)
    seconds = float(row["total_seconds"] or 0.0)
    clean = int(row["clean"] or 0)
    ended = int(row["ended"] or 0)
    return {
        "runs": runs,
        # Over the runs that finished. Zero reads as "nothing to average yet",
        # which is true both for a new agent and for one still working.
        "avg_seconds": round(seconds / runs, 1) if runs and seconds else 0.0,
        # Of the runs that ended in the last RATE_DAYS (2026-12-04). None, not
        # 0: an agent with nothing ended in that time has no rate, and drawing
        # 0% against it says something untrue about it.
        "success_pct": round(100.0 * clean / ended) if ended else None,
        # How many runs that rate is over, so the office weights a room by
        # these and not by every run there has ever been.
        "success_runs": ended,
        "last_started": row["last_started"],
        # Real money on the paid tier, carried as given: Rex has spent $1.148
        # where Kai has spent nothing, and rounding hides exactly that.
        "cost_usd": float(row["cost_usd"] or 0.0),
    }


#: How far back "finished cleanly" looks (2026-12-04). All time, the office
#: drew Mia at 36% and Ada at 44%: September's 773 and 819 runs, nearly all
#: failed in the database outage, outweighed every month since, when both
#: finished 94 to 100% of their runs. Totals, time and cost stay all time.
RATE_DAYS = 30
#: Runs that have not ended say nothing about how a run went. "waiting" is a
#: run that stopped to ask its owner, which is the agent doing its job.
NOT_ENDED = frozenset({"waiting", "running"})
#: The one status that is clean. "failed", "refused" (the agent was refused a
#: tool and did not do its job) and anything new that ended count against.
CLEAN = "completed"


def _fold_stats(rows) -> dict[str, dict]:
    """Rows per (agent, status) into one row per agent, as _shape_stats reads.

    Each row carries every run of that status ("runs") and those started
    inside the window ("recent"). The totals add up every status; the rate
    counts only recent runs that ended. Which status is which is decided
    here, in Python, so it is tested without a database.
    """
    out: dict[str, dict] = {}
    for r in rows:
        a = out.setdefault(r["agent_id"], {
            "runs": 0, "total_seconds": None, "last_started": None,
            "cost_usd": 0.0, "clean": 0, "ended": 0})
        a["runs"] += int(r["runs"] or 0)
        if r["total_seconds"] is not None:
            a["total_seconds"] = (a["total_seconds"] or 0.0) + float(r["total_seconds"])
        last = r["last_started"]
        if last is not None and (a["last_started"] is None or last > a["last_started"]):
            a["last_started"] = last
        a["cost_usd"] += float(r["cost_usd"] or 0.0)
        if r["status"] in NOT_ENDED:
            continue
        recent = int(r["recent"] or 0)
        a["ended"] += recent
        if r["status"] == CLEAN:
            a["clean"] += recent
    return out


async def stats_for(user_email: str) -> dict:
    """{agent_id: record} for every agent of this person that has ever run.

    Scoped to the caller for the same reason activity_for is: one person's
    agents are not another's, and an admin reading this must not see anyone
    else's. Fails open to {} so the page draws without its numbers rather
    than not at all.
    """
    if not user_email:
        return {}
    since = datetime.now(timezone.utc) - timedelta(days=RATE_DAYS)
    try:
        async with session() as s:
            rows = (await s.execute(
                sql_text(
                    "SELECT agent_id, status, COUNT(*) AS runs, "
                    "  COUNT(*) FILTER (WHERE started_at >= :since) AS recent, "
                    "  SUM(EXTRACT(EPOCH FROM finished_at - started_at)) "
                    "    AS total_seconds, "
                    "  MAX(started_at) AS last_started, "
                    "  SUM(COALESCE(cost_usd, 0)) AS cost_usd "
                    "FROM tasks.agent_run "
                    "WHERE user_email = :email "
                    "GROUP BY agent_id, status"),
                {"email": user_email, "since": since})).mappings().all()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read agent stats", exc_info=True)
        return {}
    return {agent: _shape_stats(row) for agent, row in _fold_stats(rows).items()}
