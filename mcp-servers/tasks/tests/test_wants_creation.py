"""The main chat reaches Creations when Jev is unsure (2026-12-10).

Jev scored "put together a whiteboard to brainstorm ideas for a team building
day" 0.61 to 0.69 at the 0.75 cut, so the free model answered in text.
"""
import inspect

import pytest

import agent_routing
import routes_agent_turn


@pytest.mark.parametrize("text", [
    "put together a whiteboard to brainstorm ideas for a team building day",
    "Make me a 5 slide presentation about how solar panels work",
    "make me a checklist for moving house",
    "create a quick quiz about world capitals",
    "build me a simple calculator for tips",
    "start a mood board for my wedding",
    "can you mock up a landing page for my coffee shop",
])
def test_asking_for_something_creations_makes(text):
    assert agent_routing.wants_creation(text)


@pytest.mark.parametrize("text", [
    "make an excel file of my monthly sales",
    "make a pdf of the slides",
    "send the presentation to bob",
    "what is a whiteboard",
    "I made a presentation yesterday, how do I share it",
    "write me a poem about rain",
    "",
    None,
])
def test_not_asking_for_one(text):
    assert not agent_routing.wants_creation(text)


def test_the_tool_pick_adds_creations_on_those_words():
    src = inspect.getsource(routes_agent_turn._tool_pick)
    assert ('if (picked is not None and "creations" in tools\n'
            '                and "creations" not in picked and agent_routing.wants_creation(text)):\n'
            '            picked = list(picked) + ["creations"]') in src
