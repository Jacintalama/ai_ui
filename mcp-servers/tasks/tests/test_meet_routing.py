"""Who answers in a meeting (Meet in the office, 2026-12-03).

In a meeting the agents listen and wait: the one you name answers, a
message for nobody goes to the agent that owns its subject or else to one
host, and only an explicit "everyone answer" goes round the table. Asked
for by voice, where ten agents deciding one by one whether to pass is ten
waits. Design: docs/superpowers/specs/2026-12-03-office-meet-design.md.
"""
import agent_routing as r

ADA = {"id": "agent-a", "name": "Ada", "meta": {"toolIds": ["code"]}}
KAI = {"id": "agent-k", "name": "Kai", "meta": {"toolIds": ["calendar"]}}
NORA = {"id": "agent-n", "name": "Nora", "meta": {"toolIds": ["gmail"]}}
ROOM = [ADA, KAI, NORA]


def test_nobody_named_goes_to_the_host():
    assert r.choose_speakers("what should we do next", ROOM, host=ADA) == (
        [ADA], False, r.ROUTE_HOST)


def test_a_greeting_to_the_team_goes_to_the_host():
    assert r.choose_speakers("hi team", ROOM, host=ADA) == (
        [ADA], False, r.ROUTE_HOST)


def test_everyone_answer_still_goes_round_the_table():
    assert r.choose_speakers("everyone answer: launch friday?", ROOM,
                             host=ADA) == (ROOM, False, r.ROUTE_MEETING)


def test_a_name_and_an_owner_are_unchanged_by_a_host():
    assert r.choose_speakers("Nora, any news", ROOM, host=ADA) == (
        [NORA], False, r.ROUTE_NAMED)
    assert r.choose_speakers("when is my next meeting", ROOM, host=ADA) == (
        [KAI], False, r.ROUTE_OWNER)


def test_without_a_host_nothing_changes():
    for said in ("hi team", "what should we do next"):
        assert (r.choose_speakers(said, ROOM, host=None)
                == r.choose_speakers(said, ROOM))
    assert r.choose_speakers("what should we do next", ROOM) == (
        ROOM, True, r.ROUTE_ROOM)


def test_meeting_host_is_ada_else_the_first():
    assert r.meeting_host([KAI, ADA]) is ADA
    assert r.meeting_host([KAI, NORA]) is KAI
    assert r.meeting_host([{"id": "x", "name": "ADA"}])["id"] == "x"
    assert r.meeting_host([]) is None
    assert r.meeting_host(None) is None
