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


# --- changing one by its name (2026-12-11) -------------------------------------------
# Live: "Change my doc called Round 2 doc test: add a section called Holidays"
# scored documents,gdrive 0.94 and never Creations; it searched Drive, found
# nothing and changed nothing.

TITLES = ["Round 2 doc test", "Staff Rota: Ana and Ben", "Untitled", "Plan"]


@pytest.mark.parametrize("text", [
    "Change my doc called Round 2 doc test: add a section called Holidays",
    "in the staff rota: ana and ben add a Sunday row",
    "update  round 2 DOC test please",
])
def test_a_creation_named_by_its_title(text):
    assert agent_routing.names_a_creation(text, TITLES)


@pytest.mark.parametrize("text", [
    "make a plan for the week",
    "the untitled one",
    "change my round 2 document",
    "",
])
def test_not_a_creation_named(text):
    """A short or default title is a word anyone says, so it never counts."""
    assert not agent_routing.names_a_creation(text, TITLES)


def test_the_tool_pick_adds_creations_when_one_is_named():
    src = inspect.getsource(routes_agent_turn._tool_pick)
    assert ('if (picked is not None and "creations" in tools\n'
            '                and "creations" not in picked\n'
            '                and await _names_a_creation(body.user_email, text)):\n'
            '            picked = list(picked) + ["creations"]') in src


async def test_a_failed_read_names_nothing(monkeypatch):
    import creations

    async def broken(email):
        raise RuntimeError("db down")
    monkeypatch.setattr(creations, "list_for", broken)
    assert await routes_agent_turn._names_a_creation("a@b.c", "Round 2 doc test") is False
