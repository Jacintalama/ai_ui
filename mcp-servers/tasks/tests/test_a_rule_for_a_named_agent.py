"""Setting up a rule FOR an agent is not talking TO it (2026-12-07).

Live: "When an email with the subject X comes in, have Kai write a one line
summary of it" went to Kai, because Kai was named. Kai is read only, so he
answered that he may not create automations. The person was not asking Kai to
make anything; they were asking for a rule Kai would do the work of later.

So in the main chat a message that reads as a rule ("when ...", "every time
...", "an automation ...") with the agent's name after it is checked with Jev,
and if it is an automation the assistant sets it up. Anything else goes to
the agent named, as before.
"""
import sys
import pathlib
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import agent_jev                                             # noqa: E402
import agent_routing                                         # noqa: E402
import routes_agent_turn as rt                               # noqa: E402
import test_main_chat_named_only as named_only               # noqa: E402

chat = named_only.chat
SECRET, AGENTS, _Body = named_only.SECRET, named_only.AGENTS, named_only._Body
RULE = "When an email from Ana comes in, have Vera write a summary of it"


@pytest.fixture
def rules(chat, monkeypatch):
    """The assistant can set it up, and Jev says it is an automation."""
    made = {"turns": [{"agent": None, "answer": "Make this automation?"}]}
    monkeypatch.setattr(rt, "_assistant_on", lambda: True)
    monkeypatch.setattr(rt.agent_llm, "can_run", lambda a: True)
    monkeypatch.setattr(rt, "_every_tool_for",
                        AsyncMock(return_value=["gmail", "automations"]))
    monkeypatch.setattr(agent_jev, "pick_tools", AsyncMock(return_value=["automations"]))
    monkeypatch.setattr(rt, "_tool_pick", AsyncMock(return_value=["gmail"]))
    monkeypatch.setattr(rt, "_assistant_reply", AsyncMock(return_value=made))
    chat["made"] = made
    return chat


@pytest.mark.parametrize("text, yes", [
    (RULE, True),
    ("whenever a card lands in To Do get Vera to plan it", True),
    ("every time a lead comes in, Vera should reply", True),
    ("make an automation where Vera answers new leads", True),
    ("Vera, when an email from Ana comes in, summarise it", False),
    ("ask Vera when the meeting is", False),
    ("have Vera write a summary", False),
    ("", False),
])
def test_what_reads_as_a_rule_for_an_agent(text, yes):
    assert agent_routing.rule_for(text, AGENTS[:1]) is yes


async def test_a_rule_for_a_named_agent_is_set_up_by_the_assistant(rules):
    out = await rt._route_chat(_Body(RULE), SECRET)
    assert out is rules["made"] and rules["turn"] == 0
    # It can make one whatever else Jev picked.
    assert rt._assistant_reply.await_args.kwargs["picked"] == ["gmail", "automations"]
    # And what they say next is an answer to the assistant, not to an agent
    # this chat talked to earlier.
    rt._clear_pin.assert_awaited_once()


async def test_jev_not_sure_leaves_it_with_the_agent_named(rules, monkeypatch):
    for said in ([], None):
        monkeypatch.setattr(agent_jev, "pick_tools", AsyncMock(return_value=said))
        out = await rt._route_chat(_Body("when did Vera last run?"), SECRET)
        assert out["turns"][0]["answer"] == "Vera answered"
    rt._assistant_reply.assert_not_awaited()


async def test_a_message_that_is_no_rule_is_not_asked_about(rules):
    await rt._route_chat(_Body("Vera, look this up"), SECRET)
    assert rules["turn"] == 1
    agent_jev.pick_tools.assert_not_awaited()


async def test_sent_to_the_agents_own_model_it_is_the_agents(rules):
    body = _Body(RULE)
    body.agent_id = AGENTS[0]["id"]
    await rt._route_chat(body, SECRET)
    assert rules["turn"] == 1


async def test_outside_the_main_chat_nothing_changes(rules):
    await rt._route_chat(_Body(RULE, route_only=False), SECRET)
    assert rules["turn"] == 1


async def test_an_assistant_that_cannot_leaves_it_with_the_agent_named(rules, monkeypatch):
    monkeypatch.setattr(rt, "_assistant_reply", AsyncMock(return_value=None))
    out = await rt._route_chat(_Body(RULE), SECRET)
    assert out["turns"][0]["answer"] == "Vera answered"
    monkeypatch.setattr(rt, "_every_tool_for", AsyncMock(return_value=["gmail"]))
    rt._assistant_reply.reset_mock()
    await rt._route_chat(_Body(RULE), SECRET)
    rt._assistant_reply.assert_not_awaited()


def test_listing_automations_is_not_the_schedules_skill():
    """"show my automations" listed cron jobs: the skill's description
    claimed the word, and Jev scored it 0.91 to 0.93 at a 0.90 cut."""
    import agent_skills
    said = agent_skills.load_all()["review-my-schedules"]["description"]
    assert "Not for automations" in said and "schedules, automations" not in said
