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


# --- "make a document" is a Creations doc (2026-12-14) -------------------------------
# A doc in Creations is typed in right in the chat, keeps every version and sits
# in the Creations menu. The Word file stays for whoever asks for a file.

@pytest.mark.parametrize("text", [
    "make a document about our holiday policy",
    "write a doc for the new staff on opening the cafe",
    "can you draft a short document explaining our refund rules",
    "Create a document with the meeting notes: budget approved, launch in May",
])
def test_a_document_to_make_is_a_creations_doc(text):
    assert agent_routing.wants_creation_doc(text) and agent_routing.wants_creation(text)


@pytest.mark.parametrize("text", [
    "make a Word document about the policy",
    "make a docx of the plan",
    "create a document and save it to my drive",
    "write a google doc for the team",
    "email me a document of the plan",
    "make a document I can download",
    "summarize the document I uploaded",
    "make a summary of my documents",
    "what is in this document",
    "make slides about water",
    "",
    None,
])
def test_a_file_or_their_own_documents_is_not(text):
    assert not agent_routing.wants_creation_doc(text)


def _pick(monkeypatch, jev_says):
    async def every(email):
        return ["documents", "creations", "gdrive"]

    async def nothing(*a, **k):
        return None

    async def notes(*a, **k):
        return ""

    async def jev(*a, **k):
        return list(jev_says)

    async def named(*a, **k):
        return False
    monkeypatch.setattr(routes_agent_turn, "_assistant_on", lambda: True)
    monkeypatch.setattr(routes_agent_turn.agent_llm, "can_run", lambda agent: True)
    monkeypatch.setattr(routes_agent_turn, "_every_tool_for", every)
    monkeypatch.setattr(routes_agent_turn, "_own_notes", notes)
    monkeypatch.setattr(routes_agent_turn, "_write_tools_pin", nothing)
    monkeypatch.setattr(routes_agent_turn, "_names_a_creation", named)
    monkeypatch.setattr(routes_agent_turn.agent_jev, "pick_tools", jev)


async def _ask(text):
    body = routes_agent_turn.ChatIn(user_email="ana@example.com", chat_id="c1",
                                    messages=[{"role": "user", "content": text}])
    return await routes_agent_turn._tool_pick(body, text)


async def test_the_word_maker_is_not_offered_beside_a_creations_doc(monkeypatch):
    _pick(monkeypatch, ["documents"])
    assert await _ask("make a document about our holiday policy") == ["creations"]


async def test_asking_for_word_keeps_word(monkeypatch):
    _pick(monkeypatch, ["documents"])
    assert await _ask("make a Word document about our holiday policy") == ["documents"]


async def test_a_document_in_drive_keeps_what_jev_picked(monkeypatch):
    _pick(monkeypatch, ["documents", "gdrive"])
    assert await _ask("create a document and save it to my drive") == ["documents", "gdrive"]


# --- a skill must not bring the Word maker back (2026-12-14) -------------------------
# Live: "make a document about our holiday policy" still gave a .docx. _tool_pick
# answered ["creations"], then triage picked the write-a-document skill, whose
# tools are ["documents"], and the skill block added it back.

class _Body:
    user_email = "owner@example.com"
    chat_id = "chat-1"
    route_only = True
    first_only = False
    agent_id = None
    messages = []


def _skill_turn(monkeypatch, text, picked):
    seen = {}

    async def turn_for(user_email, agent, messages, names=(), roster=(),
                       graph="", now=None, tool_ids=None):
        seen["tool_ids"] = tool_ids
        return {"agent": agent, "answer": "Done.", "notes": []}

    async def graph_block(_email, _text):
        return ""

    async def every_tool(email):
        return ["skills", "documents", "creations", "gdrive"]

    async def write_pin(key, tools):
        seen["pinned"] = list(tools)

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(routes_agent_turn, "_turn_for", turn_for)
    monkeypatch.setattr(routes_agent_turn.agent_graph, "graph_block", graph_block)
    monkeypatch.setattr(routes_agent_turn.agent_progress, "say", lambda line: None)
    monkeypatch.setattr(routes_agent_turn, "_every_tool_for", every_tool)
    monkeypatch.setattr(routes_agent_turn, "_write_tools_pin", write_pin)
    monkeypatch.setattr(routes_agent_turn, "_write_skill_pin", nothing)
    pool = {"write-a-document": {"name": "write-a-document", "tools": ["documents"],
                                 "description": "Write a document.", "body": "Steps."}}
    triage = {"picks": [], "connected": set(), "pool": pool,
              "skills": [("write-a-document", 0.97)]}
    import asyncio
    asyncio.run(routes_agent_turn._assistant_reply(_Body(), text, [], picked=list(picked),
                                                   triage=triage))
    return seen


def test_a_document_skill_does_not_bring_the_word_maker_back(monkeypatch):
    seen = _skill_turn(monkeypatch, "make a document about our holiday policy", ["creations"])
    assert "documents" not in seen["tool_ids"] and "creations" in seen["tool_ids"]
    assert "documents" not in seen["pinned"]


def test_asking_for_word_keeps_what_the_skill_brings(monkeypatch):
    seen = _skill_turn(monkeypatch, "make a Word document about our holiday policy", ["documents"])
    assert "documents" in seen["tool_ids"] and "creations" not in seen["tool_ids"]
