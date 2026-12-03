"""Who answers a message with something attached (2026-12-03).

The stored message is the person's words followed by each file's block
(agent_attach.message_for), and the round used to route on all of it. The
block says "data from the file", "file" is the Drive agent's word, so a
plain question with a file attached went to the Drive agent alone, and a
"yes" with a picture on it was no longer a bare yes, so an approval sent
with a picture did not approve anything. The round routes on the person's
own words now (agent_attach.split); the agents still read the files.
Found by the builder check on the Meet design, which already did this for a
meeting; this is the office's team chat and the agents page.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_meet_turns import JPG, _answer, _say, _session, meet  # noqa: E402,F401

NOTES = ("notes.txt", b"launch plan", "text/plain")


def test_a_question_with_a_file_attached_is_not_taken_by_the_drive_agent(meet):
    _say(meet, "what should we do next with the launch", files={"files": NOTES})
    _answer(meet)
    assert meet.heard == ["agent-a", "agent-k", "agent-d"], meet.heard
    assert meet.asked["jev"] == 1


def test_the_agents_still_read_the_file(meet):
    _say(meet, "what should we do next with the launch", files={"files": NOTES})
    said = _session(meet).messages[-1]
    assert "launch plan" in said["content"]


def test_a_file_with_no_words_is_put_to_the_room(meet):
    """Nothing typed names anybody, so nobody is picked for the file's
    sake; before, every file went to the Drive agent."""
    _say(meet, "", files={"files": NOTES})
    _answer(meet)
    assert meet.heard == ["agent-a", "agent-k", "agent-d"], meet.heard


def test_a_yes_with_a_picture_attached_still_answers_the_question(meet, monkeypatch):
    mod = meet.mod
    _say(meet, "Ada, can you deploy it")
    _answer(meet)
    answered = []

    async def apply(email, s, ask_id, yes, agents):
        answered.append((ask_id, yes))
        return "<div class='am note'>done</div>"

    monkeypatch.setattr(mod, "_apply_pending_answer", apply)
    monkeypatch.setattr(mod, "_pending_ask_id", lambda s: "ask-1")
    _session(meet).pending = {"ask-1": {"agent_id": "agent-a"}}
    _say(meet, "yes", files={"files": ("shot.jpg", JPG, "image/jpeg")})
    _answer(meet)
    assert answered == [("ask-1", True)]
