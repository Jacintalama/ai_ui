"""The line under a main-chat answer names only what ran (2026-12-02).

PR #313 named the shared tool server's part from the calls the turn made,
but the platform's own tools were still named from Jev's pick. So a Notion
answer with "agents" picked beside the shared server read "Used your agents
and your Notion" although no agent tool ran. Now the native tools that ran
are recorded too, and the whole line is built from what ran.
"""
import json
from unittest.mock import AsyncMock, patch

import agent_escalation
import agent_progress as P
import agent_runner
import agent_tools
from agent_tools import execute_tool_call

OWN = {"notion": "Notion"}


# --- the line ---------------------------------------------------------------

def test_the_notion_answer_no_longer_claims_your_agents():
    line = P.used_line_for(["agents", "server:mcp-proxy"],
                           ["own-notion_notion-search"], OWN, ran=set())
    assert line == "Used your Notion"


def test_a_native_tool_that_ran_is_named():
    line = P.used_line_for(["gmail", "calendar"], [], ran={"gmail"})
    assert line == "Used your email"


def test_nothing_that_ran_says_nothing():
    assert P.used_line_for(["gmail", "agents"], [], ran=set()) == ""


def test_a_caller_that_cannot_tell_still_names_what_was_picked():
    """A turn held for approval, or a lookup that failed: the line is what
    it was before, not silence."""
    assert P.used_line_for(["agents"], [], ran=None) == "Used your agents"
    assert P.used_line_for(["agents"], []) == "Used your agents"


# --- which tools defined the methods that ran --------------------------------

def test_a_method_is_traced_to_the_tool_that_defines_it():
    rows = [("gmail", "class Tools:\n    async def search_emails(self):\n"),
            ("agents", "class Tools:\n    async def list_agents(self):\n")]
    assert agent_tools.tools_defining(rows, ["search_emails"]) == {"gmail"}
    assert agent_tools.tools_defining(rows, ["list_agents", "search_emails"]) \
        == {"gmail", "agents"}


def test_a_prefix_of_a_method_name_is_not_a_match():
    rows = [("gmail", "class Tools:\n    async def search_emails_by_label(self):\n")]
    assert agent_tools.tools_defining(rows, ["search_emails"]) == set()


def test_asking_a_colleague_is_the_colleague_tool():
    assert agent_tools.tools_defining([], [agent_tools.HANDOFF_TOOL]) \
        == {agent_tools.HANDOFF_TOOL_ROW}


# --- the call says whether a native tool ran ---------------------------------

def _call(name, args=None):
    return {"id": "c1", "function": {"name": name,
                                     "arguments": json.dumps(args or {})}}


async def test_a_native_call_is_marked_native():
    source = ("class Tools:\n"
              "    async def list_agents(self, __user__=None):\n"
              "        return 'Ada'\n")
    outcome = agent_tools.ToolOutcome()
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        await execute_tool_call(_call("list_agents"), "a@x.com",
                                outcome=outcome)
    assert outcome.native is True


async def test_a_shared_server_call_is_not_native():
    class _Resp:
        status_code = 200
        text = "{}"

        @staticmethod
        def json():
            return {"result": "ok"}

    async def fake_post(url, json=None, headers=None, timeout=None):
        return _Resp()
    outcome = agent_tools.ToolOutcome()
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json", new=fake_post):
        await execute_tool_call(_call("my-trello_list_boards"), "a@x.com",
                                outcome=outcome)
    assert outcome.native is False


# --- the runner writes down the native calls that ran ------------------------

def _reply(calls=None, content=""):
    return {"choices": [{"message": {"content": content, "tool_calls": calls},
                         "finish_reason": "tool_calls" if calls else "stop"}]}


async def _run(fake_exec):
    calls = [{"id": "c1", "type": "function", "function": {
        "name": "list_agents", "arguments": "{}"}}]
    replies = [_reply(calls), _reply(content="done")]

    async def fake_post(payload, token, timeout=None):
        return replies.pop(0)
    usage = agent_escalation.TurnUsage()
    with patch.object(agent_runner, "_post_chat", new=fake_post), \
         patch("agent_runner.execute_tool_call", new=fake_exec):
        await agent_runner._chat(
            token="t", model="a",
            messages=[{"role": "user", "content": "x"}], tool_ids=["agents"],
            user_email="a@x.com", tool_mode="full", usage=usage)
    return usage


async def test_the_runner_records_a_native_call_that_ran():
    async def ran(call, email, ids, model, outcome=None):
        outcome.native = True
        return outcome.ok("Ada")
    usage = await _run(ran)
    assert usage.ran == ["list_agents"]
    assert usage.called == []


async def test_a_native_call_that_failed_is_not_recorded():
    async def failed(call, email, ids, model, outcome=None):
        outcome.native = True
        return outcome.failed("could not")
    usage = await _run(failed)
    assert usage.ran == []


# --- the main chat builds its line from what ran -----------------------------

import asyncio                                              # noqa: E402

import routes_agent_turn as rt                              # noqa: E402


class _ChatBody:
    user_email = "owner@example.com"
    chat_id = "chat-1"
    route_only = True
    first_only = False
    agent_id = None

    def __init__(self, text):
        self.messages = [{"role": "user", "content": text}]


def _assistant_turn(monkeypatch, turn, ran_lookup=None):
    async def turn_for(user_email, agent, messages, names=(), roster=(),
                       graph="", now=None, tool_ids=None):
        return dict(turn, agent=agent)

    async def graph_block(_email, _text):
        return ""

    async def own_labels(_email, _called):
        return OWN

    monkeypatch.setattr(rt, "_turn_for", turn_for)
    monkeypatch.setattr(rt.agent_graph, "graph_block", graph_block)
    monkeypatch.setattr(rt, "_own_labels", own_labels)
    monkeypatch.setattr(rt, "_assistant_on", lambda: True)
    monkeypatch.setattr(rt.agent_llm, "can_run", lambda _a: True)
    if ran_lookup is not None:
        monkeypatch.setattr(rt, "tools_that_ran", ran_lookup)


def _status(picked, text="what is in my notion"):
    out = asyncio.run(rt._assistant_reply(_ChatBody(text), text, [],
                                          picked=picked))
    return out["status"]


def test_the_bug_a_notion_answer_with_agents_picked(monkeypatch):
    async def never(_m, _ids):
        raise AssertionError("nothing native ran, so nothing is looked up")
    _assistant_turn(monkeypatch, {"answer": "Three pages.", "notes": [],
                                  "used": ["own-notion_notion-search"],
                                  "ran": []}, never)
    assert _status(["agents", "server:mcp-proxy"]) == "Used your Notion"


def test_a_native_tool_that_ran_is_named_and_one_that_did_not_is_not(
        monkeypatch):
    seen = {}

    async def lookup(methods, ids):
        seen["args"] = (list(methods), list(ids))
        return {"gmail"}
    _assistant_turn(monkeypatch, {"answer": "Two unread.", "notes": [],
                                  "used": [], "ran": ["list_unread_emails"]},
                    lookup)
    assert _status(["gmail", "calendar"]) == "Used your email"
    assert seen["args"] == (["list_unread_emails"], ["gmail", "calendar"])


def test_a_failed_lookup_names_what_was_picked(monkeypatch):
    async def broken(_m, _ids):
        raise RuntimeError("database away")
    _assistant_turn(monkeypatch, {"answer": "Two unread.", "notes": [],
                                  "used": [], "ran": ["list_unread_emails"]},
                    broken)
    assert _status(["gmail", "calendar"]) == \
        "Used your email and your calendar"


def test_the_bots_answer_keeps_its_shape(monkeypatch):
    async def run_turn(email, agent_id, messages, brief=False):
        return {"answer": "hi", "notes": [], "used": ["x"], "ran": ["y"]}
    monkeypatch.setattr(rt, "_run_turn", run_turn)
    monkeypatch.setattr(rt, "_require_internal", lambda _s: None)
    body = rt.TurnIn(user_email="a@x.com", agent_id="a1",
                     messages=[{"role": "user", "content": "hi"}])
    assert asyncio.run(rt.turn(body, "s")) == {"answer": "hi", "notes": []}
