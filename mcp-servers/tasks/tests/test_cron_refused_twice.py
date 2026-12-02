"""A cron refused twice in a row says how to fix it (2026-12-02, VI02dyga).

In 30 days, 11 of 76 cron runs were refused, all the same cron: "Daily
email summary" read the inbox, then was refused when it tried to send the
summary while running read only. It failed that way every morning and
nothing said how to fix it, although "Email me the answer" was the fix.

Design: docs/superpowers/specs/2026-12-02-cron-refused-twice-says-the-fix-design.md
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import agent_escalation
import agent_runner
import routes_agent_turn


# --- the runner writes down what was refused ----------------------------------

def _reply(calls=None, content=""):
    return {"choices": [{"message": {"content": content, "tool_calls": calls},
                         "finish_reason": "tool_calls" if calls else "stop"}]}


async def _run(name, mode, fake_exec=None):
    calls = [{"id": "c1", "type": "function",
              "function": {"name": name, "arguments": "{}"}}]
    replies = [_reply(calls), _reply(content="done")]

    async def fake_post(payload, token, timeout=None):
        return replies.pop(0)
    usage = agent_escalation.TurnUsage()
    exec_ = fake_exec or AsyncMock(return_value="ok")
    with patch.object(agent_runner, "_post_chat", new=fake_post), \
         patch("agent_runner.execute_tool_call", new=exec_):
        await agent_runner._chat(
            token="t", model="a", messages=[{"role": "user", "content": "x"}],
            tool_ids=["gmail"], user_email="a@x.com", tool_mode=mode,
            usage=usage)
    return usage


async def test_a_send_on_a_read_only_run_is_recorded_as_refused():
    usage = await _run("send_email", "read_only")
    assert usage.refused == ["send_email"]


async def test_a_tool_that_refused_by_itself_is_recorded_too():
    async def refuses(call, email, ids, model, outcome=None):
        return outcome.refused("You do not have access to that.")
    usage = await _run("list_unread_emails", "full", refuses)
    assert usage.refused == ["list_unread_emails"]


async def test_a_read_that_ran_is_not_refused():
    usage = await _run("list_unread_emails", "read_only")
    assert usage.refused == []


# --- run_agent hands them on --------------------------------------------------

@pytest.fixture
def wired(monkeypatch):
    row = {"id": "agent-1", "name": "Ada", "meta": {"toolIds": ["gmail"]}}
    monkeypatch.setattr(agent_runner, "_owui_user_id_for",
                        AsyncMock(return_value="owui-1"))
    monkeypatch.setattr(agent_runner, "mint_owui_token", lambda *a, **k: "t")
    monkeypatch.setattr(agent_runner, "session_stamp_for",
                        AsyncMock(return_value=None), raising=False)
    monkeypatch.setattr(agent_runner, "_list_agents",
                        AsyncMock(return_value=([row], False)))
    monkeypatch.setattr(agent_runner.agent_memory, "recall_block",
                        AsyncMock(return_value=""))
    monkeypatch.setattr(agent_runner.agent_graph, "graph_block",
                        AsyncMock(return_value=""))
    monkeypatch.setattr(agent_runner.agent_activity, "start_run",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(agent_runner.agent_activity, "finish_run",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(routes_agent_turn, "tools_for_agent",
                        AsyncMock(return_value=["gmail"]))

    async def same(_s, tools):
        return tools
    monkeypatch.setattr(agent_runner, "_tools_for_schedule", same)

    async def no_labels(_e, _c):
        return {}
    monkeypatch.setattr(routes_agent_turn, "_own_labels", no_labels)

    async def chat(**kw):
        kw["usage"].refused.append("send_email")
        return "Summary written.", [agent_runner.DECLINED_NOTE
                                    + "send_email, because it is read only."]
    monkeypatch.setattr(agent_runner, "_chat", chat)


async def test_a_refused_run_carries_what_was_refused(wired):
    sched = SimpleNamespace(id="s1", user_email="a@x.com", agent_id="agent-1",
                            name="Daily", prompt="email me", last_result=None,
                            last_run_status="completed", tool_mode=None)
    status, _r, extras = await agent_runner.run_agent(sched)
    assert status == "refused"
    assert extras.get("refused") == ["send_email"]


# --- the run keeps them, and the second refusal in a row says the fix --------

import inspect                                              # noqa: E402
import pathlib                                              # noqa: E402
from datetime import datetime, timezone                     # noqa: E402

import scheduler                                            # noqa: E402

START = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
END = datetime(2026, 12, 2, 0, 1, tzinfo=timezone.utc)


class _Sched:
    def __init__(self, email_me=False, channel="D1"):
        self.id = "14fdd6d2-cc14-4904-a7a3-c6078dc44e54"
        self.user_email = "me@example.com"
        self.name = "Daily email summary"
        self.agent_id = "agent-ada"
        self.delivery_channel_id = channel
        self.delivery_platform = "discord"
        self.run_once = False
        self.email_me = email_me


def test_the_history_row_keeps_what_was_refused():
    v = scheduler.run_row(_Sched(), "refused", "x", START, END,
                          refused=["send_email", "draft_email"])
    assert v["refused"] == "send_email,draft_email"
    assert scheduler.run_row(_Sched(), "completed", "x", START, END)[
        "refused"] is None


def test_the_insert_writes_it():
    src = " ".join(inspect.getsource(scheduler._record_run).split())
    assert ":refused)" in src, src


def test_the_migration_adds_the_column_and_can_be_undone():
    here = pathlib.Path(scheduler.__file__).parent / "migrations"
    up = (here / "079_schedule_run_refused.sql").read_text(encoding="utf-8")
    down = (here / "rollbacks" / "079_schedule_run_refused.down.sql"
            ).read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS refused TEXT" in up
    assert "DROP COLUMN IF EXISTS refused" in down


@pytest.mark.parametrize("refused, email_me, kind", [
    (["send_email"], False, "email"),
    (["list_unread_emails", "draft_email"], False, "email"),
    (["reply_to_email"], False, "email"),
    (["send_email"], True, "access"),
    (["my-clickup_create_task"], False, "access"),
    ([], False, "access"),
])
def test_the_fix_depends_on_what_was_refused(refused, email_me, kind):
    assert scheduler.refusal_fix(refused, email_me) == kind


def test_the_two_lines_say_where_to_fix_it():
    assert scheduler.refused_twice_line("email") == (
        "This cron was refused twice in a row: it tried to send email while "
        "read only. Fix it on Cron Jobs: turn on Email me the answer.")
    assert scheduler.refused_twice_line("access") == (
        "This cron was refused twice in a row. Fix it on Cron Jobs: let it "
        "make changes, or change what it asks.")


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
def finishing(monkeypatch):
    state = {"history": [], "delivered": [], "extras": [], "streak": 2,
             "status": "refused"}
    monkeypatch.setattr(scheduler, "session", lambda: _FakeSession())

    async def record(values):
        state["history"].append(values)

    async def deliver(channel, platform, name, status, result, sid,
                      extras=None):
        state["delivered"].append(result)
        state["extras"].append(dict(extras or {}))

    async def ran(sched):
        return (state["status"], "Read 14 emails. Could not send the summary.",
                {"refused": ["send_email"]})

    async def streak(_sid):
        return state["streak"]

    monkeypatch.setattr(scheduler, "_record_run", record)
    monkeypatch.setattr(scheduler, "_deliver_result", deliver)
    monkeypatch.setattr(scheduler, "_run_scheduled_task", ran)
    monkeypatch.setattr(scheduler, "_refused_streak", streak)
    monkeypatch.setattr(scheduler.events_out, "emit", lambda *a, **k: None)
    return state


async def test_the_second_refusal_in_a_row_says_the_fix(finishing):
    await scheduler._finalize_run(_Sched())
    assert finishing["history"][0]["refused"] == "send_email"
    assert finishing["delivered"][0].endswith(
        "\n\n" + scheduler.refused_twice_line("email"))
    assert "refused" not in finishing["extras"][0]


@pytest.mark.parametrize("streak", [1, 3, 7])
async def test_it_is_said_once_not_every_time(finishing, streak):
    finishing["streak"] = streak
    await scheduler._finalize_run(_Sched())
    assert "refused twice" not in finishing["delivered"][0]


async def test_a_completed_run_never_says_it(finishing):
    finishing["status"] = "completed"
    await scheduler._finalize_run(_Sched())
    assert "refused twice" not in finishing["delivered"][0]


def test_the_streak_is_read_newest_first():
    src = " ".join(inspect.getsource(scheduler._refused_streak).split())
    assert "ORDER BY started_at DESC" in src
