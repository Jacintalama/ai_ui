"""A cron run says which apps it used (2026-12-02, Trello oYvT7GjN).

The main chat has left "Used your email and your Notion" under an answer
since PR #313 and #318, built from what ran. A cron run said nothing, so
nobody reading its output in Discord or on Cron Jobs could tell an answer
built from their mailbox from one the model made up. Now the run builds the
same line, keeps it on its history row, and Discord or Slack get it as the
last line of the delivered result. Emails do not.

Design: docs/superpowers/specs/2026-12-02-cron-shows-apps-used-design.md
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import agent_escalation
import agent_runner
import routes_agent_turn

OWN = {"notion": "Notion"}


def _usage(called=(), ran=()):
    u = agent_escalation.TurnUsage()
    u.called.extend(called)
    u.ran.extend(ran)
    return u


@pytest.fixture
def labels(monkeypatch):
    async def own_labels(_email, _called):
        return OWN
    monkeypatch.setattr(routes_agent_turn, "_own_labels", own_labels)


# --- the line a run gets ------------------------------------------------------

async def test_a_shared_server_call_is_named_by_its_app(labels):
    line = await agent_runner.used_line_for_run(
        "a@x.com", ["gmail", "server:mcp-proxy"],
        _usage(called=["own-notion_notion-search"]))
    assert line == "Used your Notion"


async def test_a_native_tool_that_ran_is_named(labels, monkeypatch):
    async def ran(methods, ids):
        assert list(methods) == ["list_unread_emails"]
        return {"gmail"}
    monkeypatch.setattr(agent_runner, "tools_that_ran", ran)
    line = await agent_runner.used_line_for_run(
        "a@x.com", ["gmail", "calendar", "server:mcp-proxy"],
        _usage(ran=["list_unread_emails"]))
    assert line == "Used your email"


async def test_a_run_that_used_nothing_has_no_line(labels):
    assert await agent_runner.used_line_for_run(
        "a@x.com", ["gmail", "server:mcp-proxy"], _usage()) == ""


async def test_a_failed_lookup_is_no_line_never_every_tool(labels,
                                                           monkeypatch):
    """A schedule's tools are every tool its agent has, not a pick, so
    naming them all would be a list of what it COULD use."""
    async def broken(_m, _ids):
        raise RuntimeError("database away")
    monkeypatch.setattr(agent_runner, "tools_that_ran", broken)
    assert await agent_runner.used_line_for_run(
        "a@x.com", ["gmail", "calendar"],
        _usage(ran=["list_unread_emails"])) == ""


# --- run_agent hands it on ----------------------------------------------------

def _sched(**over):
    base = dict(id="sched-1", user_email="owner@example.com",
                agent_id="agent-1", name="Morning", prompt="Sort my mail.",
                last_result=None, last_run_status="completed",
                tool_mode=None)
    base.update(over)
    return SimpleNamespace(**base)


@pytest.fixture
def wired(monkeypatch, labels):
    row = {"id": "agent-1", "name": "Ada", "meta": {"toolIds": ["gmail"]}}
    monkeypatch.setattr(agent_runner, "_owui_user_id_for",
                        AsyncMock(return_value="owui-1"))
    monkeypatch.setattr(agent_runner, "mint_owui_token",
                        lambda *a, **k: "token")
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
                        AsyncMock(return_value=["gmail", "server:mcp-proxy"]))

    async def same(_sched, tools):
        return tools
    monkeypatch.setattr(agent_runner, "_tools_for_schedule", same)

    def chat_answering(answer):
        async def chat(**kw):
            kw["usage"].called.append("own-notion_notion-search")
            return answer, []
        monkeypatch.setattr(agent_runner, "_chat", chat)
    return chat_answering


async def test_a_completed_run_carries_its_line(wired):
    wired("Three pages changed.")
    status, result, extras = await agent_runner.run_agent(_sched())
    assert status == "completed"
    assert extras.get("used") == "Used your Notion"


async def test_a_run_that_failed_after_using_tools_still_says_so(wired):
    """The tools ran; the person should know that even when the answer
    did not come."""
    wired("")
    status, _result, extras = await agent_runner.run_agent(_sched())
    assert status == "failed"
    assert extras.get("used") == "Used your Notion"


# --- the run keeps it, and Discord or Slack show it ---------------------------

import inspect                                              # noqa: E402
from datetime import datetime, timezone                     # noqa: E402

import scheduler                                            # noqa: E402

START = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
END = datetime(2026, 12, 2, 9, 1, tzinfo=timezone.utc)


class _Sched:
    def __init__(self, **kw):
        self.id = "11111111-2222-3333-4444-555555555555"
        self.user_email = "me@example.com"
        self.name = "Inbox check"
        self.agent_id = "agent.one"
        self.delivery_channel_id = kw.get("delivery_channel_id")
        self.delivery_platform = "discord"
        self.run_once = False
        self.email_me = kw.get("email_me", False)


def test_the_history_row_keeps_the_line():
    v = scheduler.run_row(_Sched(), "completed", "x", START, END,
                          used="Used your email")
    assert v["used"] == "Used your email"
    assert scheduler.run_row(_Sched(), "completed", "x", START, END)["used"] \
        is None


def test_the_insert_writes_it():
    src = " ".join(inspect.getsource(scheduler._record_run).split())
    assert "used)" in src and ":used)" in src, src


def test_the_delivered_text_ends_with_the_line_in_italics():
    assert scheduler.with_used_line("Three headlines.", "Used your email") \
        == "Three headlines.\n\n_Used your email_"


def test_no_line_leaves_the_result_alone():
    assert scheduler.with_used_line("Three headlines.", "") == "Three headlines."
    assert scheduler.with_used_line("", "Used your email") == ""
    assert scheduler.with_used_line(None, "Used your email") is None


class _FakeSession:
    def __init__(self, writes):
        self.writes = writes

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, params=None):
        self.writes.append(stmt)

    async def commit(self):
        return None


@pytest.fixture
def finishing(monkeypatch):
    state = {"history": [], "delivered": [], "extras": [], "emailed": []}
    monkeypatch.setattr(scheduler, "session",
                        lambda: _FakeSession([]))

    async def record(values):
        state["history"].append(values)

    async def deliver(channel, platform, name, status, result, sid,
                      extras=None):
        state["delivered"].append(result)
        state["extras"].append(dict(extras or {}))

    async def email(sched, status, result):
        state["emailed"].append(result)
        return result

    async def ran(sched):
        return "completed", "Two need a reply.", {"used": "Used your email"}

    monkeypatch.setattr(scheduler, "_record_run", record)
    monkeypatch.setattr(scheduler, "_deliver_result", deliver)
    monkeypatch.setattr(scheduler, "_email_answer", email)
    monkeypatch.setattr(scheduler, "_run_scheduled_task", ran)
    monkeypatch.setattr(scheduler.events_out, "emit", lambda *a, **k: None)
    return state


async def test_a_finished_run_keeps_and_delivers_its_line(finishing):
    await scheduler._finalize_run(_Sched(delivery_channel_id="123"))
    assert finishing["history"][0]["used"] == "Used your email"
    assert finishing["delivered"][0].endswith("\n\n_Used your email_")
    assert "used" not in finishing["extras"][0], \
        "the webhook-handler payload keeps the shape it had"


async def test_an_email_gets_no_line(finishing):
    await scheduler._finalize_run(_Sched(email_me=True))
    assert finishing["emailed"] == ["Two need a reply."]
    assert finishing["history"][0]["result"] == "Two need a reply."


# --- the pages read it ---------------------------------------------------------

import routes_schedules                                     # noqa: E402


def test_a_card_run_carries_its_line():
    row = {"started_at": START, "finished_at": END, "status": "completed",
           "result": "x", "used": "Used your email"}
    assert scheduler.shape_run(row)["used"] == "Used your email"
    assert scheduler.shape_run(dict(row, used=None))["used"] == ""


def test_the_card_query_reads_it():
    src = " ".join(inspect.getsource(scheduler.recent_runs).split())
    assert "status, result, used" in src, src


def test_an_output_carries_its_line():
    row = {"id": "r1", "schedule_id": "s1", "name": "Inbox",
           "started_at": START, "finished_at": END, "status": "completed",
           "result": "x", "unread": True, "used": "Used your Notion"}
    assert routes_schedules.shape_output(row)["used"] == "Used your Notion"
    assert routes_schedules.shape_output(dict(row, used=None))["used"] == ""


def test_the_outputs_query_reads_it():
    assert "r.used" in routes_schedules._OUTPUTS_SQL
