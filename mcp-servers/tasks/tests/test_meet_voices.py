"""Each agent's voice in a meeting, and Piper reading the answers
(Meet in the office, 2026-12-03).

Free: Piper runs in this container. The six voices are the video
generator's (video_voices), with the same preview clips. A person's choice
is kept per agent on the server, so every device sounds the same.
"""
import asyncio
import pathlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import meet_voice
import video_voices

EMAIL = "voices@example.com"
HDR = {"X-User-Email": EMAIL}
HERE = pathlib.Path(meet_voice.__file__).parent


@pytest.fixture
def client(monkeypatch):
    import routes_meet
    store = {"agent-ada": "alba"}

    async def chosen(email):
        assert email == EMAIL
        return dict(store)

    async def choose(email, agent_id, voice):
        meet_voice.check_choice(agent_id, voice)
        if voice:
            store[agent_id] = voice
        else:
            store.pop(agent_id, None)

    monkeypatch.setattr(meet_voice, "chosen", chosen)
    monkeypatch.setattr(meet_voice, "choose", choose)
    app = FastAPI()
    app.include_router(routes_meet.router)
    c = TestClient(app)
    c.store = store
    return c


def test_the_migration_and_its_rollback():
    up = (HERE / "migrations" / "080_agent_voice.sql").read_text(encoding="utf-8")
    down = (HERE / "migrations" / "rollbacks" / "080_agent_voice.down.sql").read_text(encoding="utf-8")
    flat = " ".join(up.split())
    assert "CREATE TABLE IF NOT EXISTS tasks.agent_voice" in flat
    assert "PRIMARY KEY (email, agent_id)" in flat
    assert "DROP TABLE IF EXISTS tasks.agent_voice" in down


def test_choose_refuses_a_bad_id_or_voice():
    with pytest.raises(ValueError):
        meet_voice.check_choice("../x", "amy")
    with pytest.raises(ValueError):
        meet_voice.check_choice("agent-ada", "siri")
    meet_voice.check_choice("agent-ada", "amy")
    meet_voice.check_choice("agent-ada", None)


def test_the_catalogue_names_the_six_voices_with_previews(client):
    r = client.get("/tasks/agents/voices", headers=HDR)
    assert r.status_code == 200
    body = r.json()
    assert [v["id"] for v in body["voices"]] == [v.id for v in video_voices.VOICES]
    assert all(v["preview"] == "/tasks/static/voices/%s.mp3" % v["id"] for v in body["voices"])
    assert body["chosen"] == {"agent-ada": "alba"}


def test_choosing_and_clearing_a_voice(client):
    r = client.put("/tasks/agents/voices/agent-kai", json={"voice": "ryan"}, headers=HDR)
    assert r.status_code == 204
    assert client.store["agent-kai"] == "ryan"
    r = client.put("/tasks/agents/voices/agent-kai", json={"voice": None}, headers=HDR)
    assert r.status_code == 204 and "agent-kai" not in client.store
    r = client.put("/tasks/agents/voices/agent-kai", json={"voice": "siri"}, headers=HDR)
    assert r.status_code == 400 and "voice" in r.json()["detail"].lower()


def test_the_routes_need_a_signed_in_person(client):
    assert client.get("/tasks/agents/voices").status_code == 401
    assert client.post("/tasks/agents/speech", json={"text": "hi", "voice": "amy"}).status_code == 401


def test_speech_caps_the_text_and_runs_piper_with_the_voice_model(client, monkeypatch):
    got = {}

    async def fake_piper(model, text):
        got["model"], got["text"] = model, text
        return b"RIFFfake"

    monkeypatch.setattr(meet_voice, "_run_piper", fake_piper)
    long = ("This is one sentence of the answer. " * 200).strip()
    r = client.post("/tasks/agents/speech", json={"text": long, "voice": "joe"}, headers=HDR)
    assert r.status_code == 200
    assert r.headers["content-type"] == "audio/wav"
    assert r.content == b"RIFFfake"
    assert len(got["text"]) <= meet_voice.SPEAK_MAX_CHARS
    assert got["text"].endswith(".")
    assert got["model"] == video_voices.resolve_model("joe")


def test_an_unknown_voice_reads_in_the_default(client, monkeypatch):
    got = {}

    async def fake_piper(model, text):
        got["model"] = model
        return b"RIFF"

    monkeypatch.setattr(meet_voice, "_run_piper", fake_piper)
    client.post("/tasks/agents/speech", json={"text": "hello", "voice": "siri"}, headers=HDR)
    assert got["model"] == video_voices.resolve_model(video_voices.DEFAULT_VOICE_ID)


def test_empty_text_is_refused(client):
    r = client.post("/tasks/agents/speech", json={"text": "   ", "voice": "amy"}, headers=HDR)
    assert r.status_code == 400


def test_a_slow_or_failed_piper_is_a_503(client, monkeypatch):
    async def broken(model, text):
        raise meet_voice.SpeechFailed("piper exited 1")

    monkeypatch.setattr(meet_voice, "_run_piper", broken)
    r = client.post("/tasks/agents/speech", json={"text": "hello", "voice": "amy"}, headers=HDR)
    assert r.status_code == 503
    assert r.json()["detail"] == "Could not read this out."


async def test_piper_runs_one_at_a_time(monkeypatch):
    running, most = [0], [0]

    async def slow(model, text):
        running[0] += 1
        most[0] = max(most[0], running[0])
        await asyncio.sleep(0.05)
        running[0] -= 1
        return b"RIFF"

    monkeypatch.setattr(meet_voice, "_run_piper", slow)
    await asyncio.gather(meet_voice.speak("one", "amy"), meet_voice.speak("two", "amy"))
    assert most[0] == 1


async def test_a_piper_that_hangs_is_stopped_and_fails(monkeypatch, tmp_path):
    # A real subprocess that never ends: the timeout kills it and says so.
    import sys
    monkeypatch.setattr(meet_voice, "PIPER_BIN", sys.executable)
    monkeypatch.setattr(meet_voice, "TIMEOUT_SEC", 0.5)
    monkeypatch.setattr(meet_voice, "_piper_args",
                        lambda model, out: ["-c", "import time; time.sleep(30)"])
    with pytest.raises(meet_voice.SpeechFailed):
        await meet_voice._run_piper("model.onnx", "hello")
