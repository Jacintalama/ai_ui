"""Heartbeat scheduler: cron-triggered agent runs with per-schedule memory.

Architecture:
- A background coroutine in the tasks service wakes once per minute, queries
  enabled rows from tasks.schedules, and dispatches matching ones through
  the existing remote_executor pipeline.
- Per-schedule MEMORY.md lives on the agent VM at /agent/memory/<id>.md and
  is SCP'd into/out of each run's workdir (handled by remote_executor).
- secret_scrub redacts credentials at three layers: agent-side post-run,
  orchestrator-side rsync-back, and stream-level.

Pure-function entry points (`cron_matches_now`, `should_fire`) are unit-tested.
DB integration (`_tick_once`, `_create_task_from_schedule`, `_finalize_run`,
`schedule_tick_loop`) is covered by live e2e — see plan Task 9.

A run goes one of three ways, decided in `_run_scheduled_task`: a video
schedule renders a walkthrough, a schedule naming an agent runs as that agent,
and a schedule naming nobody runs NOTHING and says so. That last case used to
build an app out of the prompt; see the comment there for what it delivered to
a real owner for months. `_create_task_from_schedule`, `_run_status_for` and
`_deliverable_result` are what that path used and are no longer reached by it.
They are kept, with their tests, because scheduling a real app build is a
reasonable thing to want back, under its own `kind` and asked for on purpose.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
from croniter import croniter

logger = logging.getLogger("tasks.scheduler")

#: Delivered, and stored on the row, when a schedule names no agent. The owner
#: reads this in Discord or Slack, so it says what is missing and what fixes
#: it rather than naming a column. Its predecessor on this path was an App
#: Builder autofix failure, which told them nothing they could act on.
NO_AGENT = ("This schedule did not run because no agent is set to answer it. "
            "Open it on the Schedules page and choose which of your agents "
            "should handle it.")


def cron_matches_now(cron_expr: str, tz: str, now_utc: datetime) -> bool:
    """True if `cron_expr` matches the current minute in `tz`.

    `croniter.match()` returns True iff the expression fires at the given
    timestamp (rounded to the minute). We convert `now_utc` into the
    schedule's local timezone so e.g. "0 20 * * *" + "Asia/Manila" fires
    at 8pm Manila time, not 8pm UTC.
    """
    local_now = now_utc.astimezone(ZoneInfo(tz))
    return croniter.match(cron_expr, local_now)


def should_fire(
    *,
    cron_expr: str,
    tz: str,
    last_run_at: datetime | None,
    now: datetime,
    enabled: bool,
) -> bool:
    """Decide whether this schedule should fire now.

    Rules (short-circuit, top-to-bottom):
      1. disabled → never fire
      2. cron does not match current minute → no
      3. last_run_at within the last 60s → no (dedupe — another tick already
         fired this minute, or a long-running tick is still racing)
      4. otherwise → fire
    """
    if not enabled:
        return False
    if not cron_matches_now(cron_expr, tz, now):
        return False
    if last_run_at is not None:
        if (now - last_run_at).total_seconds() < 60:
            return False
    return True


# ---------------------------------------------------------------------------
# DB integration. Below is *not* unit-tested locally because the tests would
# need a live Postgres connection — covered by the live e2e step (plan Task 9).
# ---------------------------------------------------------------------------
import uuid as _uuid

from sqlalchemy import select, text, update

from db import session
from models import Schedule, TaskItem
from secret_scrub import scrub
import cron_email
import cron_quiet
import events_out


# Host-local connector endpoints (published 127.0.0.1 ports) the scheduled agent
# can call with the owner's x-user-email header. (table, base_url, ops-hint)
_CONNECTOR_ACCESS = {
    "Gmail": (
        "gmail_tokens", "http://127.0.0.1:8016",
        "POST /gmail_list_emails {\"unread_only\":true,\"max_results\":20} (list inbox), "
        "/gmail_search_emails {\"query\":\"...\"}, /gmail_read_email {\"message_id\":\"...\"}, "
        "/gmail_send_email {\"to\":\"...\",\"subject\":\"...\",\"body\":\"...\"}, /gmail_list_labels {}",
    ),
    "Google Drive": (
        "gdrive_tokens", "http://127.0.0.1:8017",
        "POST /gdrive_list_files {}, /gdrive_search_files {\"query\":\"...\"}, "
        "/gdrive_read_file {\"file_id\":\"...\"}, /gdrive_get_file_info {\"file_id\":\"...\"}",
    ),
}


async def _connector_access_note(user_email: str) -> str:
    """If the owner has connected Gmail/Drive, return a prompt section telling the
    agent how to reach those connectors (host-local REST, owner-scoped header)."""
    connected: list[tuple[str, str, str]] = []
    async with session() as s:
        for name, (table, base, ops) in _CONNECTOR_ACCESS.items():
            # table is a fixed internal constant, not user input.
            row = (await s.execute(
                text(f"SELECT 1 FROM public.{table} WHERE user_email = :e LIMIT 1"),
                {"e": user_email},
            )).first()
            if row:
                connected.append((name, base, ops))
    if not connected:
        return ""
    lines = [
        "\n\n## Connector access — you ARE connected to these accounts",
        "Use the Bash tool with `curl` to call these LOCAL HTTP endpoints. ALWAYS send "
        f"headers `Content-Type: application/json` and `x-user-email: {user_email}`. "
        "Each returns JSON; if you get `{\"error\": ...}`, report it plainly.",
    ]
    for name, base, ops in connected:
        lines.append(f"- **{name}** (base `{base}`): {ops}")
    lines.append(
        "Example: `curl -s -X POST -H 'Content-Type: application/json' "
        f"-H 'x-user-email: {user_email}' "
        "-d '{\"unread_only\":true,\"max_results\":20}' http://127.0.0.1:8016/gmail_list_emails`"
    )
    return "\n".join(lines)

# Cap concurrent agent runs. Without this, if 10 schedules all fire at
# 20:00 the orchestrator spawns 10 simultaneous SSH+claude sessions and
# the 3.8GB Hetzner VM OOMs. 3 is a conservative bound; tune via env later.
_RUN_SEMAPHORE = asyncio.Semaphore(3)

# Schedule ids with a run dispatched or executing right now, in THIS process.
# The semaphore above caps concurrency but is a QUEUE, not a bound: without
# this, repeated /run-now calls pile up behind it and real cron-scheduled runs
# starve at the back. `run_now` refuses while an id is in here.
#
# Deliberately in memory rather than `Schedule.last_run_status == "running"`,
# which looks like the obvious signal. A run is an asyncio.Task that does not
# survive a restart; the row does. Gating on the row would mean a crash
# mid-run leaves the schedule refusing run-now forever with nothing to clear
# it — and permanently for a spent one-off, which no tick will fire again.
# This set has exactly the lifetime of the thing it describes.
_IN_FLIGHT: set[str] = set()


def is_run_in_flight(schedule_id) -> bool:
    return str(schedule_id) in _IN_FLIGHT


def dispatch_run(sched) -> "asyncio.Task":
    """Mark the schedule in flight and start its run.

    The marking is synchronous, and that is the point: `create_task` does not
    execute a single line of the coroutine until the event loop next yields, so
    a check made inside `_finalize_run` would let a double-click through. Both
    dispatch paths — the cron tick and /run-now — go through here, so "already
    running" means what it says regardless of who started it.
    """
    _IN_FLIGHT.add(str(sched.id))
    return asyncio.create_task(_finalize_run(sched))


VIDEO_SCHEDULE_WAIT_SECONDS = int(os.environ.get("VIDEO_SCHEDULE_WAIT_SECONDS", "900"))
VIDEO_SCHEDULE_POLL_SECONDS = 10


async def _start_video_job(user, cfg: dict, title: str, prompt: str, style: str) -> str:
    """Create + capture + queue a video job through the real route functions,
    reusing every guard (kill switches, SSRF, daily limit, disk). Returns the
    job id. Raises fastapi.HTTPException on any guard failure."""
    from routes_video import (
        CaptureUrlRequest, DraftRequest, capture_from_url, create_draft, queue_job,
    )
    draft = await create_draft(DraftRequest(title=title, prompt=prompt, style=style), user)
    job_id = str(draft["id"])
    await capture_from_url(job_id, CaptureUrlRequest(url=cfg["url"].strip()), user)
    await queue_job(job_id, user)
    return job_id


async def _check_video_job(job_id: str) -> tuple[str, str, str]:
    """One poll: (status, error, share_link). share_link only when done."""
    import uuid as _u
    from video_models import VideoJob
    async with session() as s:
        job = await s.get(VideoJob, _u.UUID(job_id))
    if job is None:
        return "missing", "the job disappeared", ""
    link = ""
    if job.status == "done":
        base = os.environ.get("VIDEO_PUBLIC_BASE", "").rstrip("/")
        if base:
            try:
                from video_capability import mint_video_capability
                tok = mint_video_capability(job.user_email, job.slug, str(job.id))
                link = f"{base}/api/video-jobs/{job.id}/download?cap={tok}"
            except RuntimeError:
                link = ""
    return job.status, (job.error or ""), link


async def _run_video_schedule(sched: Schedule) -> tuple[str, str, dict]:
    """kind='video': render the configured walkthrough directly (no LLM).
    Returns (status, result_message, delivery_extras).

    Only the _start_video_job call below is bounded by _RUN_SEMAPHORE. The
    poll loop that follows can run for up to VIDEO_SCHEDULE_WAIT_SECONDS
    (default 900s), and holding a semaphore slot for that whole span would
    let a few concurrent video schedules starve agent schedules of runners.
    """
    from fastapi import HTTPException
    from auth import CurrentUser
    from video_templates import get_template

    cfg = dict(getattr(sched, "video_config", None) or {})
    url = (cfg.get("url") or "").strip()
    if not url:
        return "failed", "This video schedule has no website URL configured.", {}
    tpl = get_template((cfg.get("template") or "").strip())
    prompt = (cfg.get("prompt") or "").strip()
    if not prompt and tpl:
        prompt = tpl["prompt"]
    style = (tpl or {}).get("style") or "clean_product_demo"
    title = ((cfg.get("title") or sched.name) or "Scheduled video")[:200]
    user = CurrentUser(email=sched.user_email, is_admin=False)
    studio_base = os.environ.get("VIDEO_PUBLIC_BASE", "").rstrip("/")
    studio_url = f"{studio_base}/video-generator" if studio_base else ""
    try:
        async with _RUN_SEMAPHORE:
            job_id = await _start_video_job(user, cfg, title, prompt, style)
    except HTTPException as exc:
        return "failed", f"Could not start the video: {exc.detail}", {}
    except Exception as exc:  # noqa: BLE001
        logger.exception("video schedule %s start failed", sched.id)
        return "failed", f"Could not start the video: {scrub(str(exc))[:300]}", {}

    polls = max(1, VIDEO_SCHEDULE_WAIT_SECONDS // max(1, VIDEO_SCHEDULE_POLL_SECONDS or 1))
    for _ in range(polls):
        await asyncio.sleep(VIDEO_SCHEDULE_POLL_SECONDS)
        try:
            status, error, link = await _check_video_job(job_id)
        except Exception:  # noqa: BLE001
            logger.exception("video schedule %s poll failed", sched.id)
            continue
        if status == "done":
            extras = {"video_job_id": job_id, "video_user_email": sched.user_email}
            if link:
                return "completed", f"\U0001f3ac {title} is ready: {link}", extras
            if studio_url:
                done_msg = (f"\U0001f3ac {title} is ready. "
                            f"Open the web Video Studio to watch it: {studio_url}")
            else:
                done_msg = (f"\U0001f3ac {title} is ready. "
                            "Open the web Video Studio to watch it.")
            return "completed", done_msg, extras
        if status in ("failed", "missing"):
            err = (error or "").strip()
            return "failed", f"Video render failed.{(' ' + err) if err else ''}", {}
    if studio_url:
        timeout_msg = (f"\U0001f3ac {title} is still rendering. "
                       f"Check the web Video Studio shortly: {studio_url}")
    else:
        timeout_msg = (f"\U0001f3ac {title} is still rendering. "
                       "Check the web Video Studio shortly.")
    return "timeout", timeout_msg, {}


async def _create_task_from_schedule(sched: Schedule) -> TaskItem:
    """Build a TaskItem row from a Schedule and persist it.

    Schedules aren't tied to a meeting; we mint a fresh random `meeting_id`
    per run. A shared sentinel would collide with the
    `(meeting_id, md5(description))` unique index on `items` and block every
    repeat run (the description is identical each run).
    The persona is prepended as the system-message-equivalent
    prefix to the prompt body. The agent is reminded to read MEMORY.md
    (which remote_executor SCP's into the workdir before the run).
    """
    desc = (
        f"{sched.persona}\n\n"
        "---\n\n"
        f"Task: {sched.prompt}\n\n"
        "This is a RECURRING scheduled task — produce fresh, complete output "
        "EVERY run. Never skip it just because it ran before.\n"
        "Protocol (IMPORTANT — follow exactly):\n"
        "- There is a file named `MEMORY.md` in your current working directory.\n"
        "- Step 1: Read `./MEMORY.md` (no path prefix) for CONTEXT — what you produced on previous runs — so you can avoid repeating yourself.\n"
        "- Step 2: Use the Write tool to append a new `## <current ISO timestamp UTC>` section to `./MEMORY.md` briefly noting what you are about to produce (no secrets). Do ALL file operations NOW, before your final message.\n"
        "- Step 3: Your FINAL message is delivered to the user verbatim — so make it your COMPLETE answer to the task. Do NOT call any tools in that final message.\n"
        "- Step 4: End that SAME final message with the single word `COMPLETED` on its own last line (your full answer first, then `COMPLETED`). The orchestrator needs that exact sentinel in the same message as your answer.\n"
        "- Constraints: Do NOT use `/home/*/.claude/*` paths. Do NOT use Bash for file IO. Only `./MEMORY.md` via the Write/Edit/Read tools.\n"
        "- OUTPUT STYLE: Your final message is delivered inside a branded card, so write clean prose/markdown and format minimally — a short bold title, then the content, then at most one brief line of context; use minimal emoji and do NOT add your own ASCII boxes, banners, or system glyphs. When the task is to send an EMAIL, compose a polished human business email: a clear Subject, a greeting, a well-organised body, and a courteous sign-off — no robotic symbols inside the email."
    )
    # Append connector access (Gmail/Drive REST) if the owner has connected them,
    # so a task like "read my unread email" can actually reach the mailbox.
    desc = desc + await _connector_access_note(sched.user_email)
    # Use a synthetic slug derived from schedule_id so the remote executor
    # has a per-schedule workdir to drop MEMORY.md into. UUIDs match the
    # _VALID_SLUG regex (lowercase hex + dashes), and prefixing with `sched-`
    # makes them obvious vs. user-built app slugs.
    sched_slug = f"sched-{str(sched.id)[:8]}"
    item = TaskItem(
        id=_uuid.uuid4(),
        meeting_id=_uuid.uuid4(),
        action_type="BUILD",
        assignee_name=sched.user_email.split("@")[0],
        assignee_email=sched.user_email,
        description=desc,
        priority="NICE_TO_HAVE",
        status="pending",
        mode="ai",
        built_app_slug=sched_slug,
    )
    async with session() as s:
        s.add(item)
        await s.commit()
        await s.refresh(item)
    return item


def _run_status_for(row) -> str:
    """What to report for a scheduled run, from the task row it left behind.

    A one-shot build that fails is parked back at `status="pending"` with the
    reason in `result`. That is deliberate and load bearing for the App
    Builder page, which offers Try again from exactly that state (see
    test_build_failure_is_visible, 2026-08-12).

    On this path it reads as a lie. The scheduler creates the row and runs it
    synchronously, so it cannot still be queued when the call returns:
    `pending` here means the run did not succeed. Passed through raw it
    reached Discord as a daily warning headed PENDING and the Cron page as the
    QUEUED badge, so two schedules sat visibly not-failing for a week while
    every run was being refused for lack of credit (2026-09-18, 14 rows).

    Only `pending` is reinterpreted. `awaiting_input` is genuinely waiting,
    and calling that a failure would be the same lie pointing the other way.
    A row that has vanished is `unknown` rather than `failed`: something else
    happened, and inventing a reason for somebody's thread is worse than
    admitting it is not known.
    """
    status = (getattr(row, "status", None) if row is not None else None) or ""
    if not status:
        return "unknown"
    return "failed" if status == "pending" else status


def _deliverable_result(raw_log: str, fallback: str = "") -> str:
    """The text to deliver for a finished scheduled run.

    Scheduled-task agents are told to write their answer FIRST and end with a
    bare ``COMPLETED`` line (see the persona in ``_create_task_from_schedule``).
    ``parse_outcome`` returns the text *after* the sentinel, which is therefore
    empty — and that empty payload is what gets persisted to ``TaskItem.result``.
    So we recover the actual answer (everything *before* the final sentinel)
    from the raw stream-json transcript via ``extract_final_body``. Falls back to
    the stored result, then an empty string, when the transcript yields nothing.
    """
    from claude_executor import extract_final_body
    body = extract_final_body(raw_log).strip() if raw_log else ""
    return body or (fallback or "")


async def _run_scheduled_task(sched: Schedule) -> tuple[str, str, dict]:
    """Dispatch to existing execution flow. Returns a (status, result, extras)
    tuple.

    Bounded by _RUN_SEMAPHORE so a burst of schedules at the same minute
    can't OOM the orchestrator. Routes through routes_execution._run_execution
    (inline import to avoid an import cycle: routes_execution imports models,
    models is imported here at module-top).

    Video schedules dispatch to _run_video_schedule BEFORE the semaphore is
    acquired: that path polls for up to VIDEO_SCHEDULE_WAIT_SECONDS, and
    holding a slot the whole time would let a few concurrent video schedules
    starve agent schedules of runners. _run_video_schedule takes the
    semaphore itself, only around the actual pipeline start.
    """
    if getattr(sched, "kind", "agent") == "video":
        return await _run_video_schedule(sched)
    # A schedule that names an AI Agent runs through the chat path as its
    # owner, with that agent's own tools.
    #
    # Checked AFTER kind: a video schedule renders a walkthrough and has no
    # agent, so the order here decides which wins if a row somehow has both.
    if getattr(sched, "agent_id", None):
        from agent_runner import run_agent
        async with _RUN_SEMAPHORE:
            return await run_agent(sched)
    # A null agent_id used to mean the App Builder: the prompt was composed
    # into a task and _run_execution spawned Claude Code to build an APP out
    # of it. That was right when a schedule was only ever an app build, and it
    # is wrong for what people actually type into the cron panel.
    #
    # What it did to the owner, measured 2026-09-23: two enabled daily
    # schedules asking for a quote and a news update had no agent, so every
    # night at 7:00pm and 9:41pm each one built against a synthetic
    # sched-<uuid8> slug, failed, and delivered "AutoFix could not resolve
    # these load errors: - http: main response status 404 -" to his Discord,
    # stored as COMPLETED. 86 items rows back to 2026-04-27 are the wreckage.
    #
    # Nothing can guess an app out of a sentence, so this says what is missing
    # and stops rather than guessing. It deliberately creates no task: a row
    # that exists is a row the App Builder page shows. If scheduling a real
    # app build is ever wanted, it needs its own `kind`, asked for on purpose,
    # not inferred from a column being empty.
    logger.warning("schedule %s has no agent, so it ran nothing",
                   getattr(sched, "id", None))
    return ("failed", NO_AGENT, {})


#: Longer than the bot's own 30 seconds for Discord, with room for a video it
#: fetches first: giving up sooner would send a slow message a second time.
DELIVER_TIMEOUT_SECONDS = 90.0

#: How long after a lost answer the second and last try is made.
DELIVER_RETRY_SECONDS = 60


async def _deliver_result(
    channel_id: str, platform: str, schedule_name: str, status: str, result: str,
    schedule_id: str = "", extras: dict | None = None,
) -> bool | None:
    """POST a finished run's result to the webhook-handler, which posts it into
    the user's Discord thread. Best-effort — never raises into the tick loop.
    Requires WEBHOOK_HANDLER_URL + INTERNAL_CALLBACK_SECRET in the env.

    True when it arrived, False when it did not, None when there is nowhere
    to send it (2026-12-07)."""
    base = os.environ.get("WEBHOOK_HANDLER_URL", "")
    secret = os.environ.get("INTERNAL_CALLBACK_SECRET", "")
    if not base or not secret or not channel_id:
        return None
    try:
        async with httpx.AsyncClient(timeout=DELIVER_TIMEOUT_SECONDS) as client:
            response = await client.post(
                f"{base.rstrip('/')}/internal/schedule-result",
                headers={"X-Internal-Secret": secret},
                json={
                    "channel_id": channel_id,
                    "platform": platform,
                    "schedule_name": schedule_name,
                    "status": status,
                    "result": scrub(result or "")[:6000],
                    "schedule_id": schedule_id,
                    **(extras or {}),
                },
            )
            if response.status_code >= 400:
                logger.warning(
                    "schedule delivery failed (%s): webhook returned %s %s",
                    channel_id,
                    response.status_code,
                    scrub(getattr(response, "text", ""))[:500],
                )
                return False
            return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("schedule delivery failed (%s): %s", channel_id, scrub(str(exc)))
        return False


#: The second tries still waiting. asyncio keeps only a weak reference to a
#: task, so one nobody holds can be collected before its minute is up.
_RETRIES: set = set()

#: Seam: the wait before the second try.
_retry_sleep = asyncio.sleep


async def _mark_delivered(run_id: str, delivered: bool) -> None:
    """Keep on the run whether its answer arrived. Never raises."""
    try:
        async with session() as s:
            await s.execute(
                text("UPDATE tasks.schedule_run SET delivered = :d "
                     "WHERE id = CAST(:id AS UUID)"),
                {"d": delivered, "id": run_id})
            await s.commit()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not record the delivery of run %s", run_id,
                       exc_info=True)


async def _deliver_and_record(run_id: str, *args, **kwargs) -> None:
    """Deliver a run's answer, keep whether it arrived, and try a lost one
    once more in a minute (2026-12-07).

    The second try runs on its own, so the run ends now and Run now works
    meanwhile. The run is marked before it, so a restart inside that minute
    leaves it saying the answer did not arrive.
    """
    arrived = await _deliver_result(*args, **kwargs)
    if arrived is None:
        return
    await _mark_delivered(run_id, arrived)
    if arrived:
        return

    async def again() -> None:
        await _retry_sleep(DELIVER_RETRY_SECONDS)
        if await _deliver_result(*args, **kwargs):
            await _mark_delivered(run_id, True)

    task = asyncio.create_task(again())
    _RETRIES.add(task)
    task.add_done_callback(_RETRIES.discard)


#: Longest run output kept on the row. Agent output is unbounded; a card and a
#: database row are not.
RESULT_LIMIT = 8000


def result_for_storage(result) -> str | None:
    """What of a run's output is worth keeping on the schedule.

    None for a run that said nothing, so a card can tell "not run yet" from "ran
    and produced an empty answer".

    Scrubbed, because a run's own prompt can hand the agent a credential and
    models repeat what they are given, and this ends up in a row and then on a
    page. Bounded, and it says so when it cuts, because silently showing the
    first 8000 characters of something longer is a lie about what happened.
    """
    text = (result or "").strip()
    if not text:
        return None
    text = scrub(text)
    if len(text) > RESULT_LIMIT:
        return text[:RESULT_LIMIT] + "\n\n[truncated: the full result was longer]"
    return text


async def _email_answer(sched, status: str, result):
    """`result`, with a line added when its email could not go.

    Its own arm: cron_email.send promises never to raise, and this makes a
    bug in it cost the email rather than the run, which nobody is watching.
    """
    try:
        problem = await cron_email.send(
            getattr(sched, "user_email", "") or "",
            getattr(sched, "name", "") or "", status, result or "")
    except Exception:                                       # noqa: BLE001
        logger.warning("emailing schedule %s failed", getattr(sched, "id", "?"),
                       exc_info=True)
        problem = cron_email.COULD_NOT
    if not problem:
        return result
    return ((result or "").rstrip() + "\n\n" + problem).strip()


async def _finalize_run(sched: Schedule) -> None:
    """Background coroutine: run, record last_run_status, deliver to Discord.

    Dispatched detached via create_task, so guard everything: an unhandled
    raise would vanish into the discarded task and leave the schedule stuck
    on the pre-dispatch last_run_status='running' (audit 2026-06-15).

    Releases the schedule's _IN_FLIGHT slot in a `finally`, not on success: a
    run that blows up must not leave run-now permanently refused, since that is
    the button a user presses precisely when a run has gone wrong."""
    started_at = datetime.now(timezone.utc)
    try:
        status, result, extras = await _run_scheduled_task(sched)
        # Which apps the run used (2026-12-02): kept on the run and shown
        # under the Discord or Slack delivery, never sent on as a field.
        extras = dict(extras or {})
        used = str(extras.pop("used", "") or "")
        # And what was refused, kept on the run so the second refusal in a
        # row can say how to fix it (2026-12-02).
        refused = [str(x) for x in (extras.pop("refused", None) or [])]
        # The agent's "nothing here needs you" mark comes out before the
        # answer is stored, shown or delivered anywhere (cron_quiet).
        result, quiet = cron_quiet.split(result)
        # Emailed before it is kept, so an email that could not go is said on
        # the output the person will open (cron_email, migration 074).
        if getattr(sched, "email_me", False) is True:
            result = await _email_answer(sched, status, result)
        run_id = await _keep_run(sched, status, result, started_at,
                                 quiet=quiet, used=used, refused=refused)
        # Said once, on the second refused run in a row, under the Discord
        # or Slack delivery (the email, if any, already went above).
        fix_note = ""
        if status == "refused" and await _refused_streak(sched.id) == 2:
            fix_note = refused_twice_line(refusal_fix(
                refused, getattr(sched, "email_me", False) is True))
        async with session() as s:
            await s.execute(
                update(Schedule).where(Schedule.id == sched.id).values(
                    last_run_status=status,
                    last_result=result_for_storage(result),
                    last_result_at=datetime.now(timezone.utc),
                )
            )
            await s.commit()
        # The outside is told (events_out, 2026-10-28): fire and forget.
        events_out.emit(getattr(sched, "user_email", "") or "", "schedule.finished", {
            "schedule_id": str(sched.id), "name": getattr(sched, "name", ""),
            "agent_id": getattr(sched, "agent_id", None), "status": status,
            "result": scrub(result or "")[:4000]})
        # Deliver the run's result into the user's Discord thread, if configured.
        delivery_channel = getattr(sched, "delivery_channel_id", None)
        if delivery_channel:
            platform = getattr(sched, "delivery_platform", "discord") or "discord"
            await _deliver_and_record(
                run_id, delivery_channel, platform, sched.name, status,
                with_note(with_used_line(result, used), fix_note),
                str(sched.id), extras=extras)
    except Exception as exc:  # noqa: BLE001
        logger.error("schedule run %s failed: %s", sched.id, scrub(str(exc)), exc_info=True)
        # The row somebody will actually go looking for. Before this, a
        # crashed run set last_run_status='failed' and left nothing else,
        # so the third crash in a row read exactly like the first.
        await _keep_run(sched, "failed", None, started_at)
        try:
            async with session() as s:
                await s.execute(
                    update(Schedule).where(Schedule.id == sched.id).values(
                        last_run_status="failed",
                    )
                )
                await s.commit()
        except Exception:  # noqa: BLE001
            logger.error("could not mark schedule %s failed", sched.id, exc_info=True)
    finally:
        _IN_FLIGHT.discard(str(sched.id))


def with_used_line(result, used: str):
    """The delivered text, with which apps the run used as its last line,
    in italics (the same `_x_` in Discord and Slack). Nothing to add to,
    or nothing used, and the result goes as it was. Pure (2026-12-02).
    """
    used = str(used or "").strip()
    if not result or not used:
        return result
    return str(result).rstrip() + "\n\n_" + used + "_"


#: Gmail methods that send or draft. Refused on a read-only cron, the fix
#: is Email me the answer: the platform sends it, no permission change.
EMAIL_SENDS = set(cron_email.SENDS)


def refusal_fix(refused, email_me: bool) -> str:
    """Which fix a cron refused twice in a row is offered: "email" when it
    was refused sending or drafting email and Email me is off, else
    "access" (let it make changes, or change what it asks). Pure."""
    if not email_me and any(str(t) in EMAIL_SENDS for t in refused or []):
        return "email"
    return "access"


def refused_twice_line(kind: str) -> str:
    """The line under the second refused run in a row (2026-12-02)."""
    if kind == "email":
        return ("This cron was refused twice in a row: it tried to send "
                "email while read only. Fix it on Cron Jobs: turn on Email "
                "me the answer.")
    return ("This cron was refused twice in a row. Fix it on Cron Jobs: "
            "let it make changes, or change what it asks.")


def with_note(result, note: str):
    """`result` with `note` as its last paragraph, or as it was. Pure."""
    note = str(note or "").strip()
    if not note:
        return result
    return (str(result).rstrip() + "\n\n" + note) if result else note


async def _refused_streak(schedule_id) -> int:
    """How many of this cron's newest runs in a row were refused, this
    one included, looking at the last three. 0 when it cannot tell: the
    note is a help, never a reason for a run to fail."""
    try:
        async with session() as s:
            rows = (await s.execute(
                text("SELECT status FROM tasks.schedule_run "
                     "WHERE schedule_id = CAST(:sid AS UUID) "
                     "ORDER BY started_at DESC LIMIT 3"),
                {"sid": str(schedule_id)})).all()
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the refusal streak", exc_info=True)
        return 0
    streak = 0
    for (status,) in rows:
        if status != "refused":
            break
        streak += 1
    return streak


#: How many runs a card shows. Seven is a week of a daily schedule, which
#: is the question people actually ask of one.
RUN_HISTORY_SHOWN = 7


def run_row(sched, status: str, result, started_at, finished_at,
            quiet: bool = False, used: str = "",
            refused=None) -> dict:
    """One finished run, as values. Pure, like `fire_values` below it.

    `running` is not a state a history row can be in: the row is written
    when the run is over, so storing it would make a crashed run
    indistinguishable from a live one. That is the defect
    `last_run_status` already had, where a run that died mid flight left
    the row saying `running` and wedged run-now permanently.

    A finish before a start is a clock, not information, so it is
    flattened rather than stored as a negative duration.
    """
    if finished_at < started_at:
        finished_at = started_at
    status = "failed" if str(status) == "running" else str(status)
    return {"schedule_id": str(getattr(sched, "id", "") or ""),
            "user_email": getattr(sched, "user_email", "") or "",
            "status": status,
            "started_at": started_at,
            "finished_at": finished_at,
            "result": result_for_storage(result),
            # Whether it rings the red number on Cron Jobs (cron_quiet).
            "unread": cron_quiet.arrives_unread(
                status, quiet, getattr(sched, "notify", None)),
            # "Used your email and your Notion", or None for a run that
            # used nothing (2026-12-02).
            "used": (str(used).strip() or None) if used else None,
            # The tools it was refused, comma separated, or None.
            "refused": ",".join(str(x) for x in refused) if refused else None}


async def _keep_run(sched, status: str, result, started_at,
                    quiet: bool = False, used: str = "",
                    refused=None) -> str:
    """Record one finished run, and never let that fail the run. Returns the
    run's id, so what happens to its answer can be kept on it.

    Same rule as `agent_activity.start_run`, which returns None rather
    than raising: the run is the thing that matters, this is not. A
    history table that is missing, locked or full must not turn a
    schedule that worked into a schedule that failed.
    """
    run_id = str(_uuid.uuid4())
    try:
        await _record_run(dict(run_row(sched, status, result, started_at,
                                       datetime.now(timezone.utc), quiet=quiet,
                                       used=used, refused=refused),
                               id=run_id))
    except Exception:                                       # noqa: BLE001
        logger.warning("could not record the run of schedule %s",
                       getattr(sched, "id", "?"), exc_info=True)
    return run_id


async def _record_run(values: dict) -> None:
    """Write one history row. A seam, so the tests above it need no DB."""
    async with session() as s:
        await s.execute(
            # `unread` is always written, never left to the column default:
            # the default is false so that runs from before migration 072
            # read as read. A new run arrives unread unless it was quiet or
            # its cron is muted (run_row, cron_quiet.arrives_unread).
            text("INSERT INTO tasks.schedule_run "
                 "(id, schedule_id, user_email, started_at, finished_at, "
                 " status, result, unread, used, refused) "
                 "VALUES (CAST(:id AS UUID), CAST(:schedule_id AS UUID), "
                 " :user_email, :started_at, :finished_at, :status, "
                 " :result, :unread, :used, :refused)"),
            {**values, "unread": bool(values.get("unread", True)),
             "used": values.get("used"),
             "refused": values.get("refused")})
        await s.commit()


def shape_run(row) -> dict:
    """One history row as a card reads it.

    A row with no finish is NOT an instant run: a process that dies mid
    run never writes one. agent_run's migration says the same thing, that
    readers must treat an unfinished row as failed rather than as
    something that has been awake for three days.
    """
    def _get(key):
        if isinstance(row, dict):
            return row.get(key)
        return getattr(row, key, None)

    started, finished = _get("started_at"), _get("finished_at")
    status = _get("status")
    seconds = None
    if started and finished:
        seconds = int((finished - started).total_seconds())
    return {"at": started,
            "status": status,
            "ok": status == "completed" and finished is not None,
            "seconds": seconds,
            "result": _get("result"),
            # Which apps the run used (2026-12-02); "" before the line
            # existed and for a run that used nothing.
            "used": _get("used") or "",
            # The tools it was refused (2026-12-02), for the card's fix.
            "refused": [t for t in str(_get("refused") or "").split(",") if t],
            # Whether the answer reached Discord or Slack (2026-12-07); None
            # when there was nowhere to send it, or it was not kept yet.
            "delivered": _get("delivered")}


async def recent_runs(schedule_id, limit: int = RUN_HISTORY_SHOWN) -> list:
    """The last runs of one schedule, newest first.

    The query itself is the DB tier's to prove; the shaping above is not,
    which is why `shape_run` is separate and pure.
    """
    try:
        async with session() as s:
            rows = await s.execute(
                text("SELECT started_at, finished_at, status, result, used, refused, "
                     "       delivered "
                     "FROM tasks.schedule_run "
                     "WHERE schedule_id = CAST(:sid AS UUID) "
                     "ORDER BY started_at DESC LIMIT :n"),
                {"sid": str(schedule_id), "n": int(limit)})
            return [shape_run(r) for r in rows.mappings().all()]
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the run history of schedule %s",
                       schedule_id, exc_info=True)
        return []


#: How much of a bad run's own words a mark carries. Long enough to name a
#: cause ("OpenRouter answered 402: no credit"), short enough that seven
#: marks on every card is a payload rather than a download.
RUN_REASON_CHARS = 240


def run_mark(run: dict) -> dict:
    """One shaped run as a card DRAWS it. Pure.

    A run that worked carries no text. `result_for_storage` keeps up to
    8000 characters, and seven runs of seven schedules would put nearly
    400KB of result text in a list payload, almost all of it for runs
    nobody is going to read. A run that did NOT work carries its reason,
    because that is the only question a mark is ever asked, and the live
    case is a daily schedule that answered `refused` every morning for
    weeks while the card showed one word and no cause.

    Trimmed here rather than in storage: the row keeps the full result
    for the card's result pane and for any later alert. The trim says
    when it cut, for the same reason `result_for_storage` says it.

    `at` leaves as a string. This goes out through a route that does its
    own serializing, where a stray datetime is a 500 at render time.
    """
    at = run.get("at")
    mark = {"at": at.isoformat() if hasattr(at, "isoformat") else at,
            "status": run.get("status"),
            "ok": bool(run.get("ok")),
            "seconds": run.get("seconds"),
            "reason": None,
            # Drawn by the card: the apps it used, what it was refused, and
            # whether its answer arrived. The first two were kept on the run
            # and dropped here until 2026-12-07, so neither ever showed.
            "used": run.get("used") or "",
            "refused": list(run.get("refused") or []),
            "delivered": run.get("delivered")}
    if not mark["ok"]:
        reason = (run.get("result") or "").strip()
        if len(reason) > RUN_REASON_CHARS:
            reason = (reason[:RUN_REASON_CHARS]
                      + " [truncated: the full result is on the card]")
        mark["reason"] = reason or None
    return mark


def group_runs(rows) -> dict:
    """History rows as `{schedule id: marks, newest first}`. Pure.

    The query orders and limits already. The cap is applied again here
    because a daily schedule a year old must not be able to put 365 marks
    in a list payload if that query is ever edited.

    Keys are strings on both sides: a row carries a UUID and a serialized
    schedule carries `str(id)`, and a dict keyed by one is not readable
    by the other.
    """
    out: dict = {}
    for row in rows:
        key = str(row["schedule_id"] if isinstance(row, dict)
                  else row.schedule_id)
        marks = out.setdefault(key, [])
        if len(marks) < RUN_HISTORY_SHOWN:
            marks.append(run_mark(shape_run(row)))
    return out


def with_runs(rows, by_id: dict) -> list:
    """Each serialized schedule with its own week attached. Pure.

    A schedule with no history gets an empty list, never a missing key:
    the page branches on `runs.length`, and `undefined.length` is a blank
    card rather than a card that says no runs yet.

    Copies, because `_serialize` output is handed around and attaching
    must not reach back into a caller's dict.
    """
    return [dict(r, runs=by_id.get(str(r.get("id")), [])) for r in rows]


async def runs_for_schedules(ids, limit: int = RUN_HISTORY_SHOWN) -> dict:
    """The recent runs of many schedules in ONE query.

    The page draws every card from one `GET /schedules`, and the marks
    have to be on screen with the card: the question is "has this been
    failing all week", and an answer that arrives after the card is read
    as "no". A route per card would be one round trip per schedule for a
    page that already made one.

    Fail open like `recent_runs`: a card with no marks is worth more than
    a schedules page that 500s.
    """
    wanted = [str(i) for i in (ids or []) if i]
    if not wanted:
        return {}
    try:
        async with session() as s:
            rows = await s.execute(
                text("SELECT schedule_id, started_at, finished_at, status, "
                     "       result, used, refused, delivered "
                     "FROM (SELECT schedule_id, started_at, finished_at, "
                     "             status, result, used, refused, delivered, "
                     "             ROW_NUMBER() OVER ("
                     "               PARTITION BY schedule_id "
                     "               ORDER BY started_at DESC) AS n "
                     "      FROM tasks.schedule_run "
                     "      WHERE schedule_id = ANY("
                     "        string_to_array(:ids, ',')::uuid[])) t "
                     "WHERE n <= :n "
                     "ORDER BY schedule_id, started_at DESC"),
                {"ids": ",".join(wanted), "n": int(limit)})
            return group_runs(rows.mappings().all())
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the run history of %d schedules",
                       len(wanted), exc_info=True)
        return {}


def fire_values(sched, now) -> dict:
    """Pre-dispatch update values for a firing schedule. A one-time (`run_once`)
    schedule also gets enabled=False so it fires exactly once, then stops."""
    v = {"last_run_at": now, "last_run_status": "running"}
    if getattr(sched, "run_once", False):
        v["enabled"] = False
    return v


async def _tick_once() -> None:
    """One pass of the scheduler. Reads enabled schedules, marks due ones
    as last_run_at=now BEFORE dispatching (so a slow run doesn't get
    re-fired by the next minute's tick), then kicks off background coros."""
    now = datetime.now(timezone.utc)
    async with session() as s:
        rows = (
            await s.execute(select(Schedule).where(Schedule.enabled.is_(True)))
        ).scalars().all()

    fire = [
        r for r in rows
        if should_fire(
            cron_expr=r.cron_expr,
            tz=r.tz,
            last_run_at=r.last_run_at,
            now=now,
            enabled=r.enabled,
        )
    ]
    if not fire:
        return

    logger.info("tick: %d schedule(s) firing", len(fire))
    for sched in fire:
        # Mark last_run_at IMMEDIATELY (pre-run) for dedupe. Even if the
        # run crashes, the next minute's tick won't double-fire the same
        # schedule. last_run_status will be updated by _finalize_run.
        async with session() as s:
            await s.execute(
                update(Schedule).where(Schedule.id == sched.id).values(
                    **fire_values(sched, now)
                )
            )
            await s.commit()
        dispatch_run(sched)


async def _sweep_prebuild_question_timeouts() -> None:
    """Auto-skip pre-build question rounds nobody answered within the
    timeout, so a forgotten Discord/Slack/web build doesn't sit parked
    forever.

    Scoped to `status == 'awaiting_input' AND questions_json IS NOT NULL`,
    the Task-4 structured pre-build questions flow. The separate Jul-13
    mid-build NEEDS_INPUT flow never sets questions_json (its question lives
    in `result`), so this sweep never touches it.
    """
    from claude_executor import questions_timed_out
    from routes_aiuibuilder import _LIVE_BUILD_STATES, _compose_questions_answer_text
    from routes_execution import resume_with_answer

    now = datetime.now(timezone.utc)
    async with session() as s:
        rows = (
            await s.execute(
                select(TaskItem).where(
                    TaskItem.status == "awaiting_input",
                    TaskItem.questions_json.isnot(None),
                )
            )
        ).scalars().all()

    due = [r for r in rows if questions_timed_out(r.questions_asked_at, now)]
    if not due:
        return

    for item in due:
        async with session() as s:
            # Serialize with build starts/answers so we can't create a
            # second concurrently-running build.
            await s.execute(text("SELECT pg_advisory_xact_lock(hashtext('aiuibuilder:build'))"))
            fresh = (
                await s.execute(select(TaskItem).where(TaskItem.id == item.id))
            ).scalar_one_or_none()
            if fresh is None or fresh.status != "awaiting_input" or not fresh.questions_json:
                continue  # already answered/changed since the read above
            other = (
                await s.execute(
                    select(TaskItem.id).where(
                        TaskItem.action_type == "BUILD",
                        TaskItem.status.in_(_LIVE_BUILD_STATES),
                        TaskItem.id != fresh.id,
                    ).limit(1)
                )
            ).scalar_one_or_none()
            if other:
                # A build is live right now, leave it parked, retry next tick.
                continue
            answer_text = _compose_questions_answer_text(fresh.questions_json, None)
            fresh.questions_json = None
            fresh.questions_asked_at = None
            await resume_with_answer(s, fresh, answer_text)
            logger.info("auto-skipped unanswered pre-build questions for task %s", fresh.id)


async def schedule_tick_loop() -> None:
    """Main loop: wake once a minute, tick, sleep. Runs forever."""
    logger.info("schedule_tick_loop started")
    while True:
        try:
            await _tick_once()
        except Exception:
            logger.exception("schedule_tick failed")
        try:
            await _sweep_prebuild_question_timeouts()
        except Exception:
            logger.exception("prebuild question timeout sweep failed")
        await asyncio.sleep(60)
