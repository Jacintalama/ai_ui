"""The background worker that runs the steps of a started team job.

A job is started by its owner pressing Start on the plan card
(routes_agent_jobs). From then on nobody has to be watching: this loop,
started in main.py's lifespan next to the scheduler, claims the next step,
runs it as an ordinary agent turn and posts the result in the team chat. See
docs/plans/2026-10-14-agent-team-jobs-design.md.
"""
import asyncio
from contextlib import nullcontext
import logging
import os
import uuid

import agent_activity
import agent_chat_store as store
import agent_escalation
import agent_evidence
import agent_events
import agent_job_brief
import agent_job_store as job_store
from agent_job_store import MissingJobChat
import agent_routing
from routes_agent_turn import _agents_for, _run_turn
from routes_agents import _pending_for_page

logger = logging.getLogger(__name__)

#: Steps running at once, across everybody. A step is a full agent turn with
#: tools, and the box has 3.8 GB: the scheduler holds itself to 3 for the
#: same reason, and a chat round runs its agents one at a time.
MAX_PARALLEL_STEPS = 2

#: The longest one step may take, on top of the turn's own limits. A turn
#: that hangs past this is a failed attempt, so a stuck model cannot hold a
#: slot (and the person's one running job) forever.
STEP_HARD_CAP_SECONDS = 300

#: A first try and one retry (agent_job_store.MAX_ATTEMPTS, which the
#: restart tidy-up reads too, so the two can never disagree).
MAX_ATTEMPTS = job_store.MAX_ATTEMPTS

#: How long the loop sleeps when there is nothing to claim. Start wakes it at
#: once (wake()), so this only matters for work nobody announced, such as a
#: step requeued after a restart.
IDLE_POLL_SECONDS = 5

#: How often the idle loop looks for live jobs nothing will move again
#: (agent_job_store.sweep_stuck): a question that could not be shown, an
#: answer whose writes failed half way, a final write that did not land, a
#: question unanswered for a day. Each holds its owner's one running slot
#: until something ends it. A minute is soon enough for any of them, and
#: keeps the query off the database's back.
SWEEP_EVERY_SECONDS = 60

#: The pause after the loop itself hit an error, so a database that is down
#: costs a log line every few seconds rather than a CPU spinning on it.
ERROR_SLEEP_SECONDS = 5

#: Said in the chat when every step is done but the lead could not write the
#: closing answer. The job is still done: the results are all in the chat.
NO_SUMMARY = "All steps are done; the summary could not be written."

#: Added to a failure's reason when a retry was ruled out because the turn
#: had already run a tool (agent_job_store.step_acted).
NOT_RETRIED = "It was not retried because it had already acted"

#: The lead's note for a job a restart ended (agent_job_store
#: .recover_after_restart), by why.
_RESTART_NOTES = {
    job_store.WHY_ACTED: ("%(name)s's step %(position)d was cut off by a "
                          "restart after it had already acted, so it was not "
                          "run again. The job stopped."),
    job_store.WHY_INTERRUPTED: ("%(name)s could not finish step "
                                "%(position)d: it was cut off by a restart on "
                                "its last try. The job stopped."),
    job_store.WHY_STRANDED: "This job could not carry on, so it stopped.",
    job_store.WHY_UNANSWERED: ("Nobody answered %(name)s's question on step "
                               "%(position)d within a day, so the job "
                               "stopped."),
}

#: Bound at import, like _RESTART_NOTES: the tests replace job_store.
_WHY_NO_SUMMARY = job_store.WHY_NO_SUMMARY

#: Said by the lead when a step's question could not be put in the chat.
_UNSHOWN = ("%s had a question on step %d, but it could not be shown. The "
            "job stopped.")
_UNSHOWN_REASON = "its question could not be shown"

_TIMED_OUT = "it ran out of time"
_BROKE = "something went wrong on our side"
_NO_RESULT = "it gave no result"
_PRIVATE_RESULT = "The result is in the agent's private reply to the owner."

#: job id -> the asyncio task running that job's step right now. A job runs
#: one step at a time (agent_job_store.claim_next_step), so one task per job
#: is all Stop ever has to find.
_RUNNING: dict[str, asyncio.Task] = {}

#: The loop started by start_background(). Held here because the event loop
#: only keeps a weak reference to a task, and a loop nobody refers to can be
#: collected while it waits.
_LOOP_TASK: asyncio.Task | None = None

#: The running loop's step slots, so work started outside the loop (the
#: lead's closing turn after a held last step was answered) waits its turn
#: like any step instead of making a third model call at once.
_SLOTS: asyncio.Semaphore | None = None

#: Set by wake(). Made per event loop, not at import: an asyncio.Event binds
#: to the loop that first waits on it, and the tests run a loop per test.
_WAKE: asyncio.Event | None = None
_WAKE_LOOP: asyncio.AbstractEventLoop | None = None


def _wake_event() -> asyncio.Event:
    global _WAKE, _WAKE_LOOP
    loop = asyncio.get_running_loop()
    if _WAKE is None or _WAKE_LOOP is not loop:
        _WAKE = asyncio.Event()
        _WAKE_LOOP = loop
    return _WAKE


def wake() -> None:
    """Have the loop look for work now rather than at its next poll, so a
    job starts the moment Start is pressed. Never raises."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # Not on the loop (a thread, a test helper). Hand the wake to the
        # loop the worker waits on, if there is one; otherwise the next poll
        # finds the work anyway, since a wake is only ever a shortcut.
        try:
            event, loop = _WAKE, _WAKE_LOOP
            if event is not None and loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(event.set)
        except Exception:                                   # noqa: BLE001
            logger.warning("job worker: wake failed", exc_info=True)
        return
    _wake_event().set()


async def _wait_for_work(timeout: float) -> None:
    """Sleep until woken or until `timeout` seconds pass, whichever is first."""
    event = _wake_event()
    try:
        await asyncio.wait_for(event.wait(), timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        event.clear()


def cancel(job_id: str) -> bool:
    """Cancel the task running this job's step, if one is. True if it was.

    The job's row is the store's to cancel (agent_job_store.cancel). This
    only stops the work: the turn in flight is abandoned, and because a
    stopped step is skipped and finish_step only closes a running one, a
    result that somehow lands later is never recorded or posted.
    """
    task = _RUNNING.get(job_id)
    if task is None or task.done():
        return False
    task.cancel()
    return True


def jobs_enabled() -> bool:
    """The off switch (AGENT_JOBS_ENABLED=false).

    Off: no loop runs (read when the service starts), the chat round
    proposes nothing (routes_agent_chat.JOBS_ENABLED, read at import), and
    Start refuses (routes_agent_jobs.job_start, read on every press).

    A job already running or waiting on its owner when the switch goes off
    is stranded, not lost: nothing runs its steps, nothing sweeps it, and
    it holds its owner's one running slot until the switch is back on (the
    restart that turns it on runs the restart tidy-up and the loop) or the
    owner presses Stop, which works either way. A Yes on its question
    still finishes the held step: a last step then closes the job, any
    other waits for the loop.
    """
    return os.environ.get("AGENT_JOBS_ENABLED", "true").lower() != "false"


async def start_background() -> bool:
    """Tidy up after a restart, then start the loop. True if it started.

    Called from main.py's lifespan. The tidy-up failing is logged and the
    loop starts anyway: steps left running by the last process then wait
    for the next restart, but every other job still runs.
    """
    global _LOOP_TASK
    if not jobs_enabled():
        logger.info("agent jobs are switched off; the job worker is not "
                    "started")
        return False
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        return False
    try:
        recovered = await job_store.recover_after_restart()
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: could not tidy up after the restart; "
                       "starting anyway", exc_info=True)
        recovered = None
    await _announce_ended((recovered or {}).get("ended") or []
                          if isinstance(recovered, dict) else [])
    _LOOP_TASK = asyncio.ensure_future(job_loop())
    return True


async def _announce_ended(ended: list[dict]) -> None:
    """Tell each owner why the tidy-up ended their job: the lead's note in
    the team chat, and job_finished so an open page redraws the card.
    Never raises: the loop starts whatever happens here."""
    for item in ended:
        try:
            email = str(item["user_email"])
            job_id = str(item["job_id"])
            lead_id = str(item.get("lead_agent_id") or "")
            names = await _names(email)
            agent_id = str(item.get("agent_id") or "")
            text = _RESTART_NOTES.get(item.get("why"))
            if item.get("why") == _WHY_NO_SUMMARY:
                # Done: every result is in the chat already. Said the way
                # _close says a summary that could not be written.
                await post_to_room(email, {"role": "note",
                                           "content": NO_SUMMARY,
                                           "job_id": job_id},
                                   title=item.get("request") or "")
            elif text:
                await post_to_room(email, {
                    "role": "assistant", "agent_id": lead_id,
                    "agent_name": names.get(lead_id) or lead_id,
                    "content": text % {
                        "name": names.get(agent_id) or agent_id,
                        "position": int(item.get("position") or 0)},
                    "job_id": job_id}, title=item.get("request") or "")
            if item.get("status") == "failed":
                # A paused job's question would still offer Yes on a reload.
                # The answer path refuses it anyway; this takes it away.
                await _room().drop_job_questions(email, job_id)
            agent_events.publish("job_finished", agent_id=lead_id,
                                 user_email=email, job_id=job_id,
                                 status=str(item.get("status") or "failed"))
        except Exception:                                   # noqa: BLE001
            logger.warning("job worker: could not announce an ended job",
                           exc_info=True)


async def job_loop() -> None:
    """Claim a step, run it, repeat, forever.

    A slot is taken BEFORE a claim, never after: a claim flips the step to
    running in the database, and a step claimed while no slot was free
    would sit there marked running with nothing running it.

    Never dies on an error. Each pass is caught and logged, and a failing
    pass sleeps before the next, so a broken database does not spin.
    """
    global _SLOTS
    slots = _SLOTS = asyncio.Semaphore(MAX_PARALLEL_STEPS)
    loop = asyncio.get_running_loop()
    swept_at = None
    while True:
        try:
            await slots.acquire()
            try:
                step = await job_store.claim_next_step()
            except BaseException:
                slots.release()
                raise
            if step is None:
                slots.release()
                if (swept_at is None
                        or loop.time() - swept_at >= SWEEP_EVERY_SECONDS):
                    swept_at = loop.time()
                    await _sweep()
                await _wait_for_work(IDLE_POLL_SECONDS)
                continue
            _launch(step, slots)
        except asyncio.CancelledError:
            raise
        except Exception:                                   # noqa: BLE001
            logger.exception("job worker: the loop hit an error; carrying on")
            await asyncio.sleep(ERROR_SLEEP_SECONDS)


async def _sweep() -> None:
    """End the live jobs nothing will move again, leaving alone every job
    this process is working on (a step in flight, a lead closing one), and
    tell their owners. Never raises: a sweep that fails is tried again on a
    later idle pass, and claiming work must not wait on it."""
    try:
        ended = await job_store.sweep_stuck(exclude_job_ids=list(_RUNNING))
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: the sweep for stuck jobs failed",
                       exc_info=True)
        return
    await _announce_ended(ended or [])


def _launch(step: dict, slots: asyncio.Semaphore) -> None:
    job_id = str((step.get("job") or {}).get("id") or step.get("job_id"))
    _RUNNING[job_id] = asyncio.ensure_future(
        _run_and_release(job_id, step, slots))


async def _run_and_release(job_id: str, step: dict,
                           slots: asyncio.Semaphore) -> None:
    """One step in its own task, so Stop can cancel exactly this one."""
    try:
        if not await _still_claimed(job_id, step):
            return
        await run_step(step)
    except asyncio.CancelledError:
        # Stop. The store already skipped the step; there is nothing to
        # write, and nothing may be posted.
        logger.info("job worker: step %s of job %s stopped", step.get("id"),
                    job_id)
    except Exception:                                       # noqa: BLE001
        # The turn's own failures are handled inside run_step. This is the
        # bookkeeping around it failing (a write that did not land), which
        # would otherwise leave the step marked running for good.
        logger.exception("job worker: step %s of job %s broke",
                         step.get("id"), job_id)
        await _recover_broken(step)
    finally:
        if _RUNNING.get(job_id) is asyncio.current_task():
            _RUNNING.pop(job_id, None)
        slots.release()
        # The job's next step, or somebody else's, can go now.
        wake()


async def _may_retry(step: dict) -> bool:
    """Whether a failed attempt may go round again: attempts left, and its
    turn ran no tool. A check that cannot be made says no, because not
    knowing whether the email went is not knowing it did not."""
    if int(step.get("attempts") or 0) >= MAX_ATTEMPTS:
        return False
    try:
        return not await job_store.step_acted(step["id"])
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: could not tell whether step %s acted; "
                       "not retrying it", step.get("id"), exc_info=True)
        return False


async def _still_claimed(job_id: str, step: dict) -> bool:
    """Whether the job is still running and this step still its claimed
    one, read after the step's task is in _RUNNING.

    A Stop between the claim's commit and _launch registering the task
    finds no task to cancel (cancel), so this launch is the last place it
    can be seen. Read after registering, so a Stop that lands from here on
    finds the task and cancels it: between the two, none is missed. A read
    that fails runs the step, as before this check existed: a Stop that
    could not be read is a Stop the database did not take either.
    """
    try:
        job = await job_store.get(job_id)
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: could not re-read job %s before its "
                       "step; running it", job_id, exc_info=True)
        return True
    held = next((st for st in (job or {}).get("steps") or []
                 if str(st.get("id")) == str(step.get("id"))), None)
    if (job is None or job.get("status") != "running" or held is None
            or held.get("status") != "running"):
        logger.info("job worker: job %s was stopped before step %s began",
                    job_id, step.get("id"))
        return False
    return True


async def _recover_broken(step: dict) -> None:
    """Put a step whose bookkeeping broke back, or end it after its last
    attempt or once it has acted, so it can neither retry forever nor run a
    tool twice. Best effort: the database that broke the step may break
    this too."""
    try:
        if await _may_retry(step):
            await job_store.requeue_step(step["id"])
        else:
            await job_store.finish_step(step["id"], "failed", _BROKE)
            await job_store.set_status(str(step["job"]["id"]), "failed")
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: could not put step %s back",
                       step.get("id"), exc_info=True)


def _room():
    """routes_agent_chat, imported when first needed.

    The worker posts into the team chat through the chat's own helpers
    (_hydrate, the shielded save, _failure_reason, _ask_id), and the chat
    imports this module to resume a held step after Yes or No. Importing it
    at the top here would make the two modules import each other; importing
    it on first use means that by the time anything runs, both are loaded.
    """
    import routes_agent_chat
    return routes_agent_chat


async def _names(email: str) -> dict[str, str]:
    """Agent id -> name. Ids stand in for names when the roster cannot be
    read: a result labelled by id is better than no result."""
    try:
        return {str(a.get("id")): str(a.get("name") or a.get("id"))
                for a in await _agents_for(email) if a.get("id")}
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: could not read the roster",
                       exc_info=True)
        return {}


def _ordered(steps) -> list[dict]:
    return sorted(steps or [], key=lambda st: int(st.get("position") or 0))


def _held(out) -> bool:
    return (isinstance(out, dict) and isinstance(out.get("pending"), dict)
            and bool(_pending_for_page(out["pending"])))


async def _turn(email: str, agent_id: str, name: str,
                messages: list[dict],
                request: str = "") -> tuple[dict | None, str | None]:
    """Run one turn as a job step: (out, None), or (None, why it failed).

    A held turn (it stopped to ask) comes back as its out, pending and all.
    A failure sentence (routes_agent_chat._failure_reason), an empty answer
    or a PASS is a failure, not a result: posting "the free models are all
    busy" as step 2's result would brief step 3 with it.

    `request` is what the person asked the team, and it is what decides
    whether the turn starts on the paid model (agent_escalation). Without
    it _run_turn reads the last user message, which here is the brief:
    over the long-message limit by itself, and carrying every earlier
    step's result, code fences and error text included. A job step is an
    answer to the person's request, not to its own brief.
    """
    try:
        with agent_activity.job_step(), agent_escalation.asking(
                agent_escalation.Intent(person_text=request or "",
                                        may_pass=False)):
            out = await asyncio.wait_for(
                _run_turn(email, agent_id, messages, brief=True),
                STEP_HARD_CAP_SECONDS)
    except asyncio.TimeoutError:
        return None, _TIMED_OUT
    except Exception:                                       # noqa: BLE001
        logger.warning("job worker: %s's turn raised", agent_id,
                       exc_info=True)
        return None, _BROKE
    return _judge(name, out)


def _judge(name: str, out) -> tuple[dict | None, str | None]:
    """A turn's outcome as a step sees it: (out, None) for an answer or a
    held question, (None, why) for anything that is not a result."""
    if not isinstance(out, dict):
        return None, _BROKE
    answer = (out.get("answer") or "").strip()
    if _held(out):
        return dict(out, answer=answer), None
    failed = _room()._failure_reason(name, answer)
    if failed is not None:
        reason = failed[0].strip().rstrip(".")
        return None, reason[:1].lower() + reason[1:]
    if not answer or agent_routing.is_pass(answer):
        return None, _NO_RESULT
    return dict(out, answer=answer), None


async def run_step(step: dict) -> None:
    """Run one claimed step to its end: done, held, retried or failed."""
    job = step.get("job") or {}
    job_id = str(job["id"])
    email = str(job["user_email"])
    steps = _ordered(job.get("steps"))
    total = len(steps)
    position = int(step["position"])
    agent_id = str(step["agent_id"])
    names = await _names(email)
    name = names.get(agent_id) or agent_id

    agent_events.publish("step_started", agent_id=agent_id, user_email=email,
                         job_id=job_id, step=position, of=total)
    messages = agent_job_brief.step_messages(job.get("request") or "", steps,
                                             position, names)
    request = job.get("request") or ""
    audience = nullcontext()
    if job.get("owner_team_chat") and agent_id in names:
        prior = await job_store.earlier_requests(job)
        messages = [{"role": "user", "content": words} for words in prior] + messages
        audience = agent_evidence.panel_turn(email, agent_id, step["task"], [*prior, request])
    with audience:
        out, reason = await _turn(email, agent_id, name, messages, request=request)
    if _held(out):
        await _hold(job, step, out, name, total)
        return
    if out is None:
        await _failed(job, step, name, total, reason or _BROKE, names)
        return
    await _step_done(job, step, out["answer"], names,
                     private_sources=bool(out.get("private_sources")))


async def _step_done(job: dict, step: dict, answer: str,
                     names: dict[str, str], private_sources: bool = False) -> bool:
    """Record a step's answer, post it, and close the job after the last
    step. False when the step had been stopped: one-way, so its answer is
    neither recorded nor posted."""
    job_id = str(job["id"])
    email = str(job["user_email"])
    steps = _ordered(job.get("steps"))
    total = len(steps)
    position = int(step["position"])
    agent_id = str(step["agent_id"])
    name = names.get(agent_id) or agent_id
    # Job results feed the next agent and the lead. Keep the full private
    # answer in the authenticated chat only, including across worker restarts.
    shared_result = _PRIVATE_RESULT if private_sources else answer
    message = {"role": "assistant", "agent_id": agent_id, "agent_name": name,
               "content": answer, "feedback_question": job.get("request"),
               "private_sources": private_sources, "job_id": job_id, "step": position, "of": total}
    if private_sources:
        message["reply_id"] = uuid.uuid4().hex
        try:
            if not await job_store.finish_private_step(job, step, message, shared_result):
                return False
        except MissingJobChat:
            await _failed(job, dict(step, attempts=MAX_ATTEMPTS), name, total,
                          "the original conversation is no longer available", names)
            return False
        current = store.get_session(email, None)
        same_plan = any(m.get("role") == "job" and m.get("job_id") == job_id for m in current.messages)
        if current.chat_id == job["chat_id"] and same_plan and not any(
                m.get("reply_id") == message["reply_id"] for m in current.messages):
            store.place_job_message(current.messages, message)
    else:
        if not await job_store.finish_step(step["id"], "done", shared_result):
            return False
        await post_to_room(email, message, title=job.get("request") or "")
    agent_events.publish("step_finished", agent_id=agent_id, user_email=email,
                         job_id=job_id, step=position, of=total, status="ok")
    agent_events.publish("speaking_started", agent_id=agent_id,
                         user_email=email, chars=len(answer))
    if steps and position >= max(int(st["position"]) for st in steps):
        done = [dict(st, status="done", result=shared_result)
                if st["id"] == step["id"] else st for st in steps]
        await _close(job, done, names)
    return True


async def _hold(job: dict, step: dict, out: dict, name: str,
                total: int) -> None:
    """The step's agent wants to change something and asked first.

    The question goes into the team chat the way a round's does
    (routes_agent_chat._question_events): the full payload held server side
    under a fresh ask id, the calls alone on the page. The payload also
    names this step and its job, which is how a Yes or No finds its way back
    here (resume_after_answer). The job waits on the person; the step stays
    running, held, until they answer.

    A question that could not be put in the chat fails the step and the
    job: nobody can answer what nobody was shown, and a job waiting on its
    owner holds their one running slot.
    """
    job_id = str(job["id"])
    email = str(job["user_email"])
    position = int(step["position"])
    if not await job_store.set_status(job_id, "needs_you"):
        return
    raw = dict(out["pending"])
    raw["feedback_question"] = job.get("request") or ""
    raw["job_step_id"] = str(step["id"])
    raw["job_id"] = job_id
    # So the answer, drawn by the chat, carries the same "Step n of m".
    raw["job_step"] = int(step["position"])
    raw["job_of"] = total
    page = _pending_for_page(raw)
    ask_id = _room()._ask_id()
    awaiting = dict(page)
    awaiting["ask_id"] = ask_id
    answer = out.get("answer") or ""
    posted = await post_to_room(
        email, {"role": "assistant", "agent_id": str(step["agent_id"]),
                "agent_name": name, "content": answer, "awaiting": awaiting,
                "job_id": job_id, "step": position, "of": total},
        pending={ask_id: raw}, title=job.get("request") or "",
        expected_chat_id=job.get("chat_id") if raw.get("evidence_request") else None)
    if not posted:
        if not await job_store.finish_step(step["id"], "failed",
                                           _UNSHOWN_REASON):
            return
        if not await job_store.set_status(job_id, "failed"):
            return
        lead_id = str(job.get("lead_agent_id") or "")
        names = await _names(email)
        # Likely to fail as the question did; tried once all the same, as
        # the only way the person hears why their job stopped.
        await post_to_room(email, {
            "role": "assistant", "agent_id": lead_id,
            "agent_name": names.get(lead_id) or lead_id,
            "content": _UNSHOWN % (name, position), "job_id": job_id},
            title=job.get("request") or "")
        agent_events.publish("step_finished", agent_id=str(step["agent_id"]),
                             user_email=email, job_id=job_id, step=position,
                             of=total, status="failed")
        agent_events.publish("job_finished", agent_id=lead_id,
                             user_email=email, job_id=job_id, status="failed")
        return
    agent_events.publish("speaking_started", agent_id=str(step["agent_id"]),
                         user_email=email, chars=len(answer))


async def _failed(job: dict, step: dict, name: str, total: int, reason: str,
                  names: dict[str, str]) -> None:
    """Retry once; a second failure stops the job and the lead says why.

    No retry for a turn that already ran a tool: it would run it again.
    """
    if await _may_retry(step):
        await job_store.requeue_step(step["id"])
        return
    if int(step.get("attempts") or 0) < MAX_ATTEMPTS:
        reason = "%s. %s" % (reason, NOT_RETRIED)
    job_id = str(job["id"])
    email = str(job["user_email"])
    position = int(step["position"])
    if not await job_store.finish_step(step["id"], "failed", reason):
        return
    if not await job_store.set_status(job_id, "failed"):
        return
    lead_id = str(job.get("lead_agent_id") or "")
    await post_to_room(email, {
        "role": "assistant", "agent_id": lead_id,
        "agent_name": names.get(lead_id) or lead_id,
        "content": "%s could not finish step %d: %s. The job stopped."
                   % (name, position, reason),
        "job_id": job_id}, title=job.get("request") or "")
    agent_events.publish("step_finished", agent_id=str(step["agent_id"]),
                         user_email=email, job_id=job_id, step=position,
                         of=total, status="failed")
    agent_events.publish("job_finished", agent_id=lead_id, user_email=email,
                         job_id=job_id, status="failed")


async def _close(job: dict, steps: list[dict], names: dict[str, str]) -> None:
    """Every step is done: the lead writes the closing answer.

    The job is done whether or not the lead manages it: the results are all
    in the chat already, and a job left at running because a summary failed
    would hold the person's one running slot.
    """
    job_id = str(job["id"])
    email = str(job["user_email"])
    lead_id = str(job.get("lead_agent_id") or "")
    lead_name = names.get(lead_id) or lead_id
    messages = agent_job_brief.final_messages(job.get("request") or "", steps,
                                              names)
    out, _reason = await _turn(email, lead_id, lead_name, messages,
                               request=job.get("request") or "")
    # A closing turn that stops to ask is not a summary. The results are all
    # posted; holding the whole job on the lead's afterthought is worse.
    summary = out.get("answer") if out is not None and not _held(out) else None
    if not await job_store.set_status(job_id, "done", result=summary):
        return
    if summary:
        await post_to_room(email, {"role": "assistant", "agent_id": lead_id,
                                   "agent_name": lead_name,
                                   "content": summary, "job_id": job_id},
                           title=job.get("request") or "")
        agent_events.publish("speaking_started", agent_id=lead_id,
                             user_email=email, chars=len(summary))
    else:
        await post_to_room(email, {"role": "note", "content": NO_SUMMARY,
                                   "job_id": job_id},
                           title=job.get("request") or "")
    agent_events.publish("job_finished", agent_id=lead_id, user_email=email,
                         job_id=job_id, status="done")


async def resume_after_answer(step_id: str, out: dict | None,
                              job_id: str | None = None) -> None:
    """A step held on the person's Yes or No (see _hold) has its answer.

    Called by the chat (routes_agent_chat._apply_pending_answer) after the
    resumed turn returns, with what it returned, or None when the resume
    itself failed. The chat has already drawn and stored the agent's words,
    so they are not posted again here.

    - An answer, after Yes or after No (a refusal is still the agent's
      account of the step): the step is done with it, and the job runs on,
      or closes if that was the last step.
    - Another question: the job keeps waiting on the person; the chat has
      stored the new question with this step's place in the job.
    - A failure: the job stops, without a retry. On Yes the tool may already
      have run, and running the step again would ask for it again.

    `job_id` comes from the held payload: the step id alone does not find
    its job. Never raises into the chat.
    """
    try:
        await _resume(step_id, out, job_id)
    except Exception:                                       # noqa: BLE001
        logger.exception("job worker: could not carry job %s on after an "
                         "answer", job_id)


async def _resume(step_id: str, out: dict | None, job_id: str | None) -> None:
    if not job_id:
        logger.warning("job worker: an answer for step %s names no job",
                       step_id)
        return
    job = await job_store.get(job_id)
    if job is None or job.get("status") != "needs_you":
        # Gone, or stopped while the question waited: nothing to carry on.
        return
    steps = _ordered(job.get("steps"))
    step = next((st for st in steps if str(st.get("id")) == step_id), None)
    if step is None or step.get("status") != "running":
        return
    email = str(job["user_email"])
    names = await _names(email)
    agent_id = str(step["agent_id"])
    name = names.get(agent_id) or agent_id
    if _held(out):
        return
    judged, reason = _judge(name, out) if out is not None else (None, _BROKE)
    if judged is None:
        await _failed(job, dict(step, attempts=MAX_ATTEMPTS), name,
                      len(steps), reason or _BROKE, names)
        return
    # The approval handler already saved the full answer in the owner's chat.
    answer = _PRIVATE_RESULT if judged.get("private_sources") else judged["answer"]
    position = int(step["position"])
    if position >= max(int(st["position"]) for st in steps):
        done = [dict(st, status="done", result=answer)
                if st["id"] == step["id"] else st for st in steps]
        # The closing turn is a model call of up to STEP_HARD_CAP_SECONDS;
        # the person's Yes is an HTTP request that should not wait on it.
        # In its own task, registered like a step so Stop can cancel it, and
        # registered BEFORE the step is finished: from that write on, the
        # job is all done with no step running, which the sweep would close
        # under the lead if it were not in _RUNNING.
        _RUNNING[job_id] = asyncio.ensure_future(
            _close_in_a_slot(job_id, job, done, names, finish=(
                step, answer, len(steps))))
        return
    # The step done and the job running again, in one write: apart, a
    # failure between them left the job waiting on the person with nothing
    # held (agent_job_store.finish_held_step).
    if not await job_store.finish_held_step(step["id"], job_id, answer,
                                            reopen=True):
        return
    agent_events.publish("step_finished", agent_id=agent_id, user_email=email,
                         job_id=job_id, step=position, of=len(steps),
                         status="ok")
    wake()


async def _close_in_a_slot(job_id: str, job: dict, steps: list[dict],
                           names: dict[str, str],
                           finish: tuple | None = None) -> None:
    """The lead's closing turn, in a step slot. With `finish`, (the held
    last step, its answer, the step count), that step is finished first:
    done, and its job running again for the closing turn (so a restart
    during it leaves a running job with every step done, which the sweep
    closes as done rather than as stuck)."""
    slots = _SLOTS
    try:
        if finish is not None:
            step, answer, total = finish
            if not await job_store.finish_held_step(step["id"], job_id,
                                                    answer, reopen=True):
                return
            agent_events.publish("step_finished",
                                 agent_id=str(step["agent_id"]),
                                 user_email=str(job["user_email"]),
                                 job_id=job_id, step=int(step["position"]),
                                 of=total, status="ok")
        if slots is None:
            await _close(job, steps, names)
        else:
            async with slots:
                await _close(job, steps, names)
    except asyncio.CancelledError:
        logger.info("job worker: closing of job %s stopped", job_id)
    except Exception:                                       # noqa: BLE001
        logger.exception("job worker: could not close job %s", job_id)
    finally:
        if _RUNNING.get(job_id) is asyncio.current_task():
            _RUNNING.pop(job_id, None)


async def post_to_room(email: str, message: dict, pending: dict | None = None,
                       title: str = "", expected_chat_id: str | None = None) -> bool:
    """Put one job message into this person's team chat and save it.

    The same session, hydrate and shielded save the chat round uses, so the
    working copy a round may be writing into and the saved row stay one
    conversation. Never touches `streaming`: that flag belongs to whichever
    round holds the room, and a job is not a round. The open page learns of
    the post from the feed's job events and re-reads the thread.

    `pending` is {ask id: held payload} for a step that stopped to ask.
    Never raises: False when the post could not even be placed.
    """
    try:
        room = _room()
        s = store.get_session(email, None)
        await room._hydrate(email, s, None)
        if expected_chat_id is not None:
            if s.chat_id != expected_chat_id or not any(
                    m.get("role") == "job" and m.get("job_id") == message.get("job_id")
                    for m in s.messages):
                return False
        store.place_job_message(s.messages, message)
        if pending:
            s.pending.update(pending)
        if s.chat_id is None:
            # Nobody has written the room yet (the row failed when the
            # request was sent). Make it, as the first send would have.
            try:
                s.chat_id = await store.create_chat(
                    email, store.title_from(title or "Team job"), s)
            except Exception:                               # noqa: BLE001
                logger.warning("job worker: could not create the room "
                               "conversation; the post stays unsaved",
                               exc_info=True)
        await room._save_despite_cancel(email, s)
        return True
    except Exception:                                       # noqa: BLE001
        logger.exception("job worker: could not post into the team chat")
        return False
