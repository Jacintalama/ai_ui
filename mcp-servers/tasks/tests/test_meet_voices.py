"""Each agent's voice in a meeting, and Piper reading the answers
(Meet in the office, 2026-12-03).

Free: Piper runs in this container. The six voices are the video
generator's (video_voices), with the same preview clips. A person's choice
is kept per agent on the server, so every device sounds the same.
"""
import asyncio
import pathlib
import re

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
    with pytest.raises(ValueError):
        meet_voice.check_choice("agent-ada", "ryan")
    meet_voice.check_choice("agent-ada", "amy")
    meet_voice.check_choice("agent-ada", None)


MEETING = ["amy", "lessac", "joe", "alan", "alba",
           "cori", "kristin", "ljspeech", "bryce", "john", "norman", "sam"]


def test_the_catalogue_names_the_fast_voices_with_previews(client):
    """Ryan is the one "-high" model: 21 s for 400 characters in the
    container (measured 2026-12-03), so a meeting never waits on him. The
    seven added that day read 375 characters in 3.9 to 5.3 s."""
    r = client.get("/tasks/agents/voices", headers=HDR)
    assert r.status_code == 200
    body = r.json()
    assert [v["id"] for v in body["voices"]] == MEETING
    assert list(meet_voice.MEET_VOICES) == MEETING
    assert all(v["preview"] == "/tasks/static/voices/%s.mp3" % v["id"] for v in body["voices"])
    assert body["chosen"] == {"agent-ada": "alba"}


def test_choosing_and_clearing_a_voice(client):
    r = client.put("/tasks/agents/voices/agent-kai", json={"voice": "alan"}, headers=HDR)
    assert r.status_code == 204
    assert client.store["agent-kai"] == "alan"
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
    assert meet_voice.SPEAK_MAX_CHARS == 400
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


async def test_a_cancelled_reading_stops_piper(monkeypatch):
    """The page gave up (End meeting, or the 40 s wait): the request is
    cancelled, and Piper must not go on reading for nobody. Before, only the
    timeout killed it, so a cancelled reading held the one Piper slot and
    its memory until it finished by itself."""
    import sys
    started = []
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kwargs):
        proc = await real(*args, **kwargs)
        started.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    monkeypatch.setattr(meet_voice, "PIPER_BIN", sys.executable)
    monkeypatch.setattr(meet_voice, "_piper_args",
                        lambda model, out: ["-c", "import time; time.sleep(30)"])
    job = asyncio.ensure_future(meet_voice._run_piper("model.onnx", "hello"))
    for _ in range(100):
        if started:
            break
        await asyncio.sleep(0.05)
    assert started, "piper never started"
    await asyncio.sleep(0.2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert started[0].returncode is not None, "piper is still running"


# --- the voices load, and readings are bounded (final review, 2026-12-03) -----

def test_the_voice_files_are_pinned_to_a_release_piper_can_read():
    """Amy, Joe and Alba crashed Piper ("Phonemes must be one codepoint"):
    their settings files on the library's main branch moved to a format the
    2023 binary cannot read. v1.0.0's files work (tried in the container)."""
    root = HERE.parents[1]
    for path in (HERE / "Dockerfile", root / "scripts" / "provision_piper_voices.sh"):
        text = path.read_text(encoding="utf-8")
        assert "piper-voices/resolve/v1.0.0" in text, path
        assert "piper-voices/resolve/main" not in text, path


def _slow(seconds):
    async def run(model, text):
        await asyncio.sleep(seconds)
        return b"RIFF"
    return run


async def test_one_reading_at_a_time_per_person(monkeypatch):
    monkeypatch.setattr(meet_voice, "_run_piper", _slow(0.3))
    first = asyncio.create_task(meet_voice.speak("one", "amy", email="a@x.com"))
    await asyncio.sleep(0.05)
    with pytest.raises(meet_voice.SpeechFailed):
        await asyncio.wait_for(meet_voice.speak("two", "amy", email="a@x.com"), 0.2)
    assert await first == b"RIFF"


async def test_too_many_waiting_is_refused_at_once(monkeypatch):
    monkeypatch.setattr(meet_voice, "_run_piper", _slow(0.4))
    monkeypatch.setattr(meet_voice, "MAX_WAITING", 2)
    held = [asyncio.create_task(meet_voice.speak("x", "amy", email="p%d@x.com" % i))
            for i in range(3)]          # one reading, two waiting
    await asyncio.sleep(0.05)
    with pytest.raises(meet_voice.SpeechFailed):
        await asyncio.wait_for(meet_voice.speak("y", "amy", email="late@x.com"), 0.1)
    await asyncio.gather(*held)


async def test_a_wait_longer_than_the_timeout_is_refused(monkeypatch):
    monkeypatch.setattr(meet_voice, "_run_piper", _slow(0.6))
    monkeypatch.setattr(meet_voice, "TIMEOUT_SEC", 0.2)
    first = asyncio.create_task(meet_voice.speak("one", "amy", email="a@x.com"))
    await asyncio.sleep(0.05)
    with pytest.raises(meet_voice.SpeechFailed):
        await meet_voice.speak("two", "amy", email="b@x.com")
    await first


async def test_a_person_reading_too_often_is_refused(monkeypatch):
    monkeypatch.setattr(meet_voice, "_run_piper", _slow(0))
    monkeypatch.setattr(meet_voice, "PER_MINUTE", 2)
    monkeypatch.setattr(meet_voice, "_RECENT", {})
    await meet_voice.speak("one", "amy", email="a@x.com")
    await meet_voice.speak("two", "amy", email="a@x.com")
    with pytest.raises(meet_voice.SpeechFailed):
        await meet_voice.speak("three", "amy", email="a@x.com")
    await meet_voice.speak("other", "amy", email="b@x.com")


def test_an_automatic_voice_is_always_a_free_one():
    """With no choice made the meeting picks a voice by the agent's id
    (meet.js AUTO); only Ada keeps Amy. The page's list is this one."""
    assert list(meet_voice.FREE_VOICES) == [
        "joe", "alba", "cori", "kristin", "ljspeech", "bryce", "john", "norman", "sam"]
    js = (pathlib.Path(__file__).resolve().parent.parent
          / "static" / "office" / "js" / "meet.js").read_text(encoding="utf-8")
    m = re.search(r"var AUTO = \[([^\]]*)\];", js)
    assert m, "meet.js has no AUTO list"
    assert re.findall(r'"([a-z]+)"', m.group(1)) == list(meet_voice.FREE_VOICES)
