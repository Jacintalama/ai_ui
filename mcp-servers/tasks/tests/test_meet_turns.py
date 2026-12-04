"""A message sent from the meeting (Meet in the office, 2026-12-03).

It carries `meet=1`, so the round that answers it routes on the person's own
words (never on an attachment's), gives a message for nobody to the host,
and asks neither Jev nor the lead's plan triage: by voice those are waits
before anybody speaks, and a plan card is never read aloud. A camera still
goes to the agents of that round and is never described or kept.
Design: docs/superpowers/specs/2026-12-03-office-meet-design.md.
"""
import asyncio
import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_attach
import agent_routing

EMAIL = "meeter@example.com"
ADA = {"id": "agent-a", "name": "Ada", "meta": {"toolIds": ["code"]}}
KAI = {"id": "agent-k", "name": "Kai", "meta": {"toolIds": ["calendar"]}}
DRU = {"id": "agent-d", "name": "Dru", "meta": {"toolIds": ["gdrive"]}}
ROOM = [ADA, KAI, DRU]
JPG = b"\xff\xd8\xff\xe0fakejpeg"
THUMB = "data:image/jpeg;base64,QUJD"
HDR = {"X-User-Email": EMAIL}


@pytest.fixture
def meet(monkeypatch):
    import agent_chat_store
    import routes_agent_chat
    importlib.reload(agent_chat_store)
    importlib.reload(routes_agent_chat)
    mod = routes_agent_chat
    heard, asked = [], {"jev": 0, "triage": 0, "described": 0}

    async def turn(email, agent, messages, names=(), **kw):
        heard.append(agent["id"])
        return {"answer": agent["name"] + " here", "notes": [],
                "agent": {"id": agent["id"], "name": agent["name"]}}

    async def agents_for(email):
        return list(ROOM)

    async def noop_create(email, title, s, agent_id=None):
        return "chat-1"

    async def noop_save(email, s):
        return None

    async def no_graph(email, question=""):
        return ""

    async def jev(email, chat_id, message, history, agents):
        asked["jev"] += 1
        return None

    async def triage(email, lead, roster, history):
        asked["triage"] += 1
        return None

    async def eyes(email, url):
        asked["described"] += 1
        return "A face."

    async def no_minutes(email, question, answers, names, when=None):
        return None

    async def no_check(email, message, reply):
        return None

    import agent_decider
    import agent_jev
    import agent_job_triage
    import agent_minutes
    monkeypatch.setattr(mod, "_agents_for", agents_for)
    monkeypatch.setattr(mod, "_turn_for", turn)
    monkeypatch.setattr(mod.store, "create_chat", noop_create)
    monkeypatch.setattr(mod.store, "save_chat", noop_save)
    monkeypatch.setattr(mod.agent_graph, "graph_block", no_graph)
    monkeypatch.setattr(agent_decider, "decide", jev)
    monkeypatch.setattr(agent_decider, "enabled", lambda: True)
    monkeypatch.setattr(agent_job_triage, "triage", triage)
    monkeypatch.setattr(agent_minutes, "take", no_minutes)
    monkeypatch.setattr(agent_jev, "reply_answers", no_check)
    monkeypatch.setattr(agent_attach, "_see", eyes)
    monkeypatch.setattr(mod, "JOBS_ENABLED", True)

    async def no_live_job(email):
        return False

    monkeypatch.setattr(mod, "_has_live_job", no_live_job)
    app = FastAPI()
    app.include_router(mod.router)
    c = TestClient(app)
    c.mod, c.heard, c.asked = mod, heard, asked
    yield c
    agent_chat_store._SESSIONS.clear()


def _say(c, text, **extra):
    data = {"message": text, "agent": ""}
    data.update({k: v for k, v in extra.items() if k != "files"})
    r = c.post("/tasks/agents/chat/send", data=data,
               files=extra.get("files"), headers=HDR)
    assert r.status_code == 200, r.text
    return r


def _answer(c):
    c.get("/tasks/agents/chat/stream", headers=HDR)


def _session(c):
    return c.mod.store.get_session(EMAIL)


def test_a_meeting_send_marks_the_turn(meet):
    _say(meet, "hi team", meet="1")
    said = _session(meet).messages[-1]
    assert said["meet"] is True and said["words"] == "hi team"


def test_an_ordinary_send_is_not_marked(meet):
    _say(meet, "hi team")
    said = _session(meet).messages[-1]
    assert "meet" not in said and "words" not in said


def test_a_queued_meeting_send_keeps_its_mark(meet):
    _say(meet, "first", meet="1")
    _say(meet, "what should we do next", meet="1")
    s = _session(meet)
    assert s.queued and s.queued_meet
    _answer(meet)
    turns = [m for m in s.messages if m.get("role") == "user"]
    assert turns[-1]["meet"] is True
    assert turns[-1]["words"] == "what should we do next"
    # Both rounds went to the host alone.
    assert meet.heard == ["agent-a", "agent-a"]


def test_the_round_uses_the_host_and_skips_jev_and_triage(meet):
    _say(meet, "what should we do next with the launch", meet="1")
    _answer(meet)
    assert meet.heard == ["agent-a"]
    assert meet.asked["jev"] == 0 and meet.asked["triage"] == 0


def test_outside_a_meeting_the_round_is_unchanged(meet):
    _say(meet, "what should we do next with the launch")
    _answer(meet)
    assert meet.asked["jev"] == 1


def test_the_round_routes_on_the_persons_words(meet):
    # The camera still's block says "file"; the Drive agent must not hear it.
    _say(meet, "what should we do next with the launch", meet="1", camera="1",
         files={"files": (agent_attach.CAMERA_NAME, JPG, "image/jpeg")})
    _answer(meet)
    assert meet.heard == ["agent-a"]
    words = agent_routing.last_user_text(_session(meet).messages)
    assert "file" in words.lower()          # the block is in the stored text


def test_a_camera_still_is_never_described_or_kept(meet):
    _say(meet, "how do I look", meet="1", camera="1",
         thumbs='{"%s": "%s"}' % (agent_attach.CAMERA_NAME, THUMB),
         files={"files": (agent_attach.CAMERA_NAME, JPG, "image/jpeg")})
    s = _session(meet)
    said = s.messages[-1]
    assert agent_attach.CAMERA_SEEN in said["content"]
    assert agent_attach.PENDING not in said["content"]
    assert all("thumb" not in a for a in said.get("attached", []))
    assert s.pictures.get(said["turn_id"]), "the round still sees it"
    asyncio.run(asyncio.sleep(0.05))
    assert meet.asked["described"] == 0


def test_a_camera_named_file_outside_the_camera_flag_is_an_ordinary_picture(meet):
    _say(meet, "look", meet="1",
         files={"files": (agent_attach.CAMERA_NAME, JPG, "image/jpeg")})
    said = _session(meet).messages[-1]
    assert agent_attach.CAMERA_SEEN not in said["content"]


# --- leftovers from the review (2026-12-04) --------------------------------------

STILL = {"files": (agent_attach.CAMERA_NAME, JPG, "image/jpeg")}


def test_a_yes_with_a_camera_still_answers_the_waiting_agent(meet, monkeypatch):
    """With the camera on, every message carries a still. A spoken "yes"
    to an agent waiting on it must still be a yes: the still's block says
    "file", and routed on the whole text it went to the room instead."""
    answered = []

    async def apply(email, s, ask_id, yes, agents):
        answered.append((ask_id, yes))
        return "<div>done</div>"

    monkeypatch.setattr(meet.mod, "_apply_pending_answer", apply)
    s = _session(meet)
    s.pending["agent-k"] = {"calls": [{"function": {"name": "create_event"}}]}
    _say(meet, "yes", meet="1", camera="1", files=STILL)
    _answer(meet)
    assert answered == [("agent-k", True)]
    assert meet.heard == [], "nobody took a turn on it"


def test_a_queued_meeting_send_with_a_still_is_seen_and_never_described(meet):
    _say(meet, "first", meet="1")
    _say(meet, "and how do I look", meet="1", camera="1",
         thumbs='{"%s": "%s"}' % (agent_attach.CAMERA_NAME, THUMB), files=STILL)
    s = _session(meet)
    assert len(s.queued) == 1
    tid = s.queued_turn_ids[0]
    assert agent_attach.CAMERA_SEEN in s.queued[0]
    assert agent_attach.PENDING not in s.queued[0]
    assert all("thumb" not in a for a in s.queued_attached.get(tid, []))
    assert s.pictures.get(tid), "the round that answers it still sees it"
    _answer(meet)
    said = [m for m in s.messages if m.get("turn_id") == tid and m.get("role") == "user"]
    assert said and said[0]["meet"] is True and said[0]["words"] == "and how do I look"
    asyncio.run(asyncio.sleep(0.05))
    assert meet.asked["described"] == 0
