"""A cron's answer that did not reach Discord is known about (2026-12-07).

The bot answered "delivered" whether or not Discord took the message, so a
lost answer looked exactly like one that arrived. Now the run says so, it is
tried once more a minute later, and the card shows it.

Design: docs/superpowers/specs/2026-12-07-discord-delivery-known-design.md
"""
import asyncio
import inspect
import pathlib
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

import scheduler

START = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)


# --- what one try says ---------------------------------------------------

class _Client:
    status = 200
    boom = False
    waits = []

    def __init__(self, timeout):
        _Client.waits.append(timeout)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers, json):
        if _Client.boom:
            raise RuntimeError("no route to host")
        return type("R", (), {"status_code": _Client.status, "text": "x"})()


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setenv("WEBHOOK_HANDLER_URL", "http://bot")
    monkeypatch.setenv("INTERNAL_CALLBACK_SECRET", "s")
    monkeypatch.setattr(scheduler.httpx, "AsyncClient", _Client)
    _Client.status, _Client.boom, _Client.waits = 200, False, []
    return _Client


async def _try():
    return await scheduler._deliver_result("D1", "discord", "n", "completed", "hi")


async def test_one_that_arrived_says_so(bot):
    assert await _try() is True


async def test_one_the_bot_could_not_post_says_so(bot):
    bot.status = 502
    assert await _try() is False


async def test_a_bot_that_is_not_there_says_so(bot):
    bot.boom = True
    assert await _try() is False


async def test_nowhere_to_deliver_is_neither(bot, monkeypatch):
    monkeypatch.delenv("WEBHOOK_HANDLER_URL")
    assert await _try() is None


async def test_it_waits_longer_than_the_bot_waits_for_discord(bot):
    """The bot gives Discord 30 seconds. Giving up sooner would send a slow
    message a second time."""
    await _try()
    assert bot.waits[0] > 30


# --- the run ---------------------------------------------------------------

class _Sched:
    id = "14fdd6d2-cc14-4904-a7a3-c6078dc44e54"
    user_email, name, agent_id = "me@example.com", "Daily", "agent-ada"
    delivery_channel_id, delivery_platform = "D1", "discord"
    run_once = email_me = False


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, *a, **k):
        return None

    async def commit(self):
        return None


@pytest.fixture
def run(monkeypatch):
    state = {"tries": [], "says": [], "marked": [], "rows": [], "gate": None}

    async def record(values):
        state["rows"].append(values)

    async def deliver(*a, **k):
        state["tries"].append((a, k))
        return state["says"].pop(0)

    async def mark(run_id, delivered):
        state["marked"].append((run_id, delivered))

    async def sleep(seconds):
        state["slept"] = seconds
        if state["gate"]:
            await state["gate"].wait()

    monkeypatch.setattr(scheduler, "session", lambda: _FakeSession())
    monkeypatch.setattr(scheduler, "_record_run", record)
    monkeypatch.setattr(scheduler, "_deliver_result", deliver)
    monkeypatch.setattr(scheduler, "_mark_delivered", mark)
    monkeypatch.setattr(scheduler, "_retry_sleep", sleep)
    monkeypatch.setattr(scheduler, "_run_scheduled_task",
                        AsyncMock(return_value=("completed", "Three headlines.", {})))
    monkeypatch.setattr(scheduler.events_out, "emit", lambda *a, **k: None)
    return state


async def _finish():
    await scheduler._finalize_run(_Sched())
    await asyncio.gather(*list(scheduler._RETRIES))


async def test_an_answer_that_arrived_is_marked_and_not_sent_again(run):
    run["says"] = [True]
    await _finish()
    assert len(run["tries"]) == 1
    assert run["marked"] == [(run["rows"][0]["id"], True)]


async def test_a_lost_answer_is_tried_once_more_and_arrives(run):
    run["says"] = [False, True]
    await _finish()
    rid = run["rows"][0]["id"]
    assert run["marked"] == [(rid, False), (rid, True)]
    assert run["tries"][0] == run["tries"][1] and run["slept"] == 60


async def test_twice_lost_stays_not_delivered_and_is_not_tried_again(run):
    run["says"] = [False, False]
    await _finish()
    assert len(run["tries"]) == 2
    assert run["marked"] == [(run["rows"][0]["id"], False)]


async def test_no_delivery_set_up_marks_nothing(run):
    run["says"] = [None]
    await _finish()
    assert run["marked"] == [] and len(run["tries"]) == 1


async def test_run_now_is_not_held_up_by_the_wait(run):
    run["says"], run["gate"] = [False, True], asyncio.Event()
    scheduler._IN_FLIGHT.add(_Sched.id)
    await scheduler._finalize_run(_Sched())
    assert _Sched.id not in scheduler._IN_FLIGHT and len(run["tries"]) == 1
    run["gate"].set()
    await asyncio.gather(*list(scheduler._RETRIES))
    assert len(run["tries"]) == 2


async def test_a_mark_that_cannot_be_written_does_not_fail_the_run(monkeypatch):
    def down():
        raise RuntimeError("db down")
    monkeypatch.setattr(scheduler, "session", down)
    await scheduler._mark_delivered("x", False)


# --- what the card is sent -------------------------------------------------

def _row(**over):
    return {"schedule_id": "s1", "started_at": START, "finished_at": START,
            "status": "completed", "result": "x", **over}


@pytest.mark.parametrize("stored", [True, False, None])
def test_a_mark_says_whether_the_answer_arrived(stored):
    got = scheduler.group_runs([_row(delivered=stored)])["s1"][0]
    assert got["delivered"] is stored


def test_a_mark_carries_what_was_used_and_refused():
    """Both were kept on the run and drawn by the card, and dropped between:
    the card's own tests hand it runs the service never sent."""
    got = scheduler.group_runs([_row(used="Used your email",
                                     refused="send_email,draft_email")])["s1"][0]
    assert got["used"] == "Used your email"
    assert got["refused"] == ["send_email", "draft_email"]


def test_the_cards_query_reads_all_three():
    src = " ".join(inspect.getsource(scheduler.runs_for_schedules).split())
    # Once in the outer select and once in the inner one.
    assert src.count("used, refused, delivered") == 2


def test_the_insert_names_the_run():
    src = " ".join(inspect.getsource(scheduler._record_run).split())
    assert "CAST(:id AS UUID)" in src


def test_the_migration_adds_the_column_and_can_be_undone():
    here = pathlib.Path(scheduler.__file__).parent / "migrations"
    up = (here / "081_schedule_run_delivered.sql").read_text(encoding="utf-8")
    down = (here / "rollbacks" / "081_schedule_run_delivered.down.sql"
            ).read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS delivered BOOLEAN" in up
    assert "DROP COLUMN IF EXISTS delivered" in down
