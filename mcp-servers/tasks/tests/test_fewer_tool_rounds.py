"""Every run records how many rounds it took (2026-12-02).

A round is one completion that answered. Each resends the brief and every
earlier result, so rounds are what made a cron run with tools cost 20k
prompt tokens against 3.8k without. The brief now asks for independent
tools in one step (test_agent_brief); this column is how we see whether
models do it.
"""
import inspect
import pathlib

import agent_activity
import agent_escalation


def test_each_completion_that_answered_is_a_round():
    u = agent_escalation.TurnUsage()
    assert u.rounds == 0
    u.add("z-ai/glm-4.5-air:free", {"prompt_tokens": 4000,
                                    "completion_tokens": 50})
    u.add("z-ai/glm-4.5-air:free", None)
    assert u.rounds == 2


def test_the_run_row_gets_its_rounds():
    src = " ".join(inspect.getsource(agent_activity.finish_run).split())
    assert "rounds = :rounds" in src
    assert '"rounds": usage.rounds' in src


def test_the_migration_adds_the_column_and_can_be_undone():
    here = pathlib.Path(agent_activity.__file__).parent / "migrations"
    up = (here / "078_agent_run_rounds.sql").read_text(encoding="utf-8")
    down = (here / "rollbacks" / "078_agent_run_rounds.down.sql").read_text(
        encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS rounds INTEGER" in up
    assert "DROP COLUMN IF EXISTS rounds" in down


# --- asked only on turns that have tools --------------------------------------
#
# Not in the brief: the brief rides on every turn, most of which have no
# tools, and its length is capped for that reason
# (test_agent_label_echo.test_the_brief_stays_short_enough_to_send_every_turn).
# Here it costs only the turns where it can save a round.

import json                                                 # noqa: E402
from unittest.mock import AsyncMock, patch                  # noqa: E402

import agent_runner                                         # noqa: E402

BRIEF = {"role": "system", "content": "You are Ada."}
ASK = {"role": "user", "content": "summarise my inbox"}


def test_a_turn_with_tools_is_asked_to_call_independent_ones_together():
    out = agent_runner.with_tools_together([BRIEF, ASK], ["gmail"])
    assert out == [BRIEF, {"role": "system",
                           "content": agent_runner.TOOLS_TOGETHER}, ASK]
    assert agent_runner.TOOLS_TOGETHER == (
        "When you need several things that do not depend on each other, "
        "ask for all of those tools in the same step, not one after "
        "another.")
    assert BRIEF["content"] == "You are Ada.", "the caller's list is not changed"


def test_a_turn_with_no_tools_is_left_alone():
    assert agent_runner.with_tools_together([BRIEF, ASK], None) == [BRIEF, ASK]
    assert agent_runner.with_tools_together([BRIEF, ASK], []) == [BRIEF, ASK]


def test_a_resumed_turn_is_not_told_twice():
    once = agent_runner.with_tools_together([BRIEF, ASK], ["gmail"])
    assert agent_runner.with_tools_together(once, ["gmail"]) == once


def test_with_no_brief_in_front_nothing_is_added():
    """An agent on a pipe gets its own instructions put in front later, and
    they must stay first (test_agent_on_pipe). Every real caller sends a
    brief, so this costs nothing real."""
    assert agent_runner.with_tools_together([ASK], ["gmail"]) == [ASK]


def test_the_brief_itself_is_not_changed():
    """The brief is pinned elsewhere (test_agent_free_fallback): the line
    goes right after the leading system lines, as its own line."""
    two = [BRIEF, {"role": "system", "content": "Recall."}, ASK]
    out = agent_runner.with_tools_together(two, ["gmail"])
    assert out[:2] == two[:2]
    assert out[2] == {"role": "system", "content": agent_runner.TOOLS_TOGETHER}
    assert out[3] == ASK


async def test_the_loop_sends_it():
    sent = []

    async def fake_post(payload, token, timeout=None):
        sent.append(payload)
        return {"choices": [{"message": {"content": "done"},
                             "finish_reason": "stop"}]}
    with patch.object(agent_runner, "_post_chat", new=fake_post):
        await agent_runner._chat(token="t", model="a", messages=[BRIEF, ASK],
                                 tool_ids=["gmail"], user_email="a@x.com",
                                 tool_mode="full")
    assert agent_runner.TOOLS_TOGETHER in json.dumps(sent[0]["messages"])
