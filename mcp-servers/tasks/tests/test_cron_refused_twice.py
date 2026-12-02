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
