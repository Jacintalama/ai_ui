"""The line under an answer names the app that was actually used (2026-12-01).

Live 2026-11-30: the main chat answered from my Notion (through my own
sign-in) and the line underneath said "Used the web". It was built from the
tools Jev picked, and the whole shared tool server is labelled "the web".
Now the shared server's part is named from the calls the turn made.
"""
import json
from unittest.mock import AsyncMock, patch

import agent_escalation
import agent_progress as P
import agent_runner

OWN = {"notion": "Notion"}


def test_an_own_server_is_named_by_its_label():
    assert P.proxy_places(["own-notion_notion-search"], OWN) == ["your Notion"]


def test_a_built_connector_is_named_by_its_app():
    assert P.proxy_places(["my-trello_list_boards"]) == ["your Trello"]


def test_anything_else_on_the_shared_server_is_the_web():
    assert P.proxy_places(["brave_web_search"]) == ["the web"]


def test_an_own_server_with_no_label_known_still_reads_as_a_name():
    assert P.proxy_places(["own-acme_list"], {}) == ["your acme"]


def test_the_line_mixes_picked_tools_and_what_the_server_was_used_for():
    line = P.used_line_for(["gmail", "server:mcp-proxy"],
                           ["own-notion_notion-search", "my-trello_list_boards",
                            "own-notion_notion-fetch"], OWN)
    assert line == "Used your email, your Notion and your Trello"


def test_the_notion_answer_from_the_bug_no_longer_says_the_web():
    line = P.used_line_for(["server:mcp-proxy"],
                           ["own-notion_notion-list-private-pages",
                            "own-notion_notion-list-shared-pages"], OWN)
    assert line == "Used your Notion"


def test_a_shared_server_nobody_called_is_not_claimed():
    assert P.used_line_for(["server:mcp-proxy"], [], OWN) == ""
    assert P.used_line_for(["gmail", "server:mcp-proxy"], [], OWN) == "Used your email"


def test_nothing_picked_says_nothing():
    assert P.used_line_for([], ["own-notion_notion-search"], OWN) == ""


# --- the runner writes down what it called ----------------------------------------

async def test_the_runner_records_the_shared_servers_calls():
    def reply(calls=None, content=""):
        return {"choices": [{"message": {"content": content, "tool_calls": calls},
                             "finish_reason": "tool_calls" if calls else "stop"}]}
    calls = [{"id": "c1", "type": "function", "function": {
        "name": "call_tool", "arguments": json.dumps(
            {"tool_name": "own-notion_notion-search", "arguments": {}})}}]
    replies = [reply(calls), reply(content="done")]

    async def fake_post(payload, token, timeout=None):
        return replies.pop(0)
    usage = agent_escalation.TurnUsage()
    with patch.object(agent_runner, "_post_chat", new=fake_post), \
         patch("agent_runner.execute_tool_call", new=AsyncMock(return_value="ok")):
        await agent_runner._chat(token="t", model="a", messages=[{"role": "user", "content": "x"}],
                                 tool_ids=[], user_email="a@x.com", tool_mode="full",
                                 usage=usage)
    assert usage.called == ["own-notion_notion-search"]
