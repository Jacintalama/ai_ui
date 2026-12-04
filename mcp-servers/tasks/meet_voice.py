"""Voices for the meeting in the office (Meet, 2026-12-03).

The meeting reads each agent's answer out loud with Piper, free, in this
container (the binary and the six voices the video generator uses are baked
into the image). A person may choose each agent's voice; the choice is kept
here per person and agent, so every device sounds the same. With no choice
the meeting page picks the automatic voice, so this module never needs the
roster or an agent's name.

Nothing here logs what is read.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import time
import weakref
from collections import deque

from sqlalchemy import text as sql_text

import video_voices
from db import session

logger = logging.getLogger(__name__)

PIPER_BIN = "/opt/piper/piper"
#: An agent id as the office names them ("agent-..."), and nothing that could
#: be anything else.
AGENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")
#: Choices kept per person: far above any real office, low enough that a
#: script cannot fill the table.
MAX_CHOICES = 200
#: The voices a meeting offers: the video generator's, less Ryan, the one
#: "-high" model. Measured in the container 2026-12-03 on 400 characters:
#: Lessac 3.8 s, Alan 4.2 s, Ryan 21 s; the seven added that day 3.9 to
#: 5.3 s on 375. Women amy, lessac, alba, cori, kristin, ljspeech; men joe,
#: alan, bryce, john, norman; sam non-binary.
MEET_VOICES = ("amy", "lessac", "joe", "alan", "alba",
               "cori", "kristin", "ljspeech", "bryce", "john", "norman", "sam")
#: The ones free for anything (video_voices.is_free): an agent with no voice
#: chosen gets one of these (meet.js AUTO, kept equal by a test).
FREE_VOICES = tuple(v for v in MEET_VOICES if video_voices.is_free(v))
#: The longest answer read out in a meeting: about 25 seconds of speech and
#: 4 of synthesis. The whole answer is in the meeting's chat.
SPEAK_MAX_CHARS = 400
#: Seconds one reading may take, and may wait for its turn, before it fails.
TIMEOUT_SEC = 20
#: Readings allowed to wait behind the one running; more are refused at once.
MAX_WAITING = 3
#: Readings one person may ask for in a minute (a ten-agent round is ten).
PER_MINUTE = 30


class SpeechFailed(Exception):
    """Piper could not read this out (did not start, failed, or too slow)."""


def check_choice(agent_id, voice) -> None:
    """Raise ValueError, with a sentence for the person, on a bad choice."""
    if not isinstance(agent_id, str) or not AGENT_ID_RE.match(agent_id):
        raise ValueError("That agent cannot be given a voice.")
    if voice and voice not in MEET_VOICES:
        raise ValueError("That voice is not one of the meeting's voices.")


async def chosen(email: str) -> dict[str, str]:
    """{agent id: voice} this person chose."""
    async with session() as s:
        rows = (await s.execute(
            sql_text("SELECT agent_id, voice FROM tasks.agent_voice "
                     "WHERE email = :email"), {"email": email})).all()
    return {r[0]: r[1] for r in rows if r[1] in MEET_VOICES}


async def choose(email: str, agent_id: str, voice: str | None) -> None:
    """Keep `voice` for this person's agent; None or "" goes back to the
    automatic voice."""
    check_choice(agent_id, voice)
    async with session() as s:
        if not voice:
            await s.execute(
                sql_text("DELETE FROM tasks.agent_voice "
                         "WHERE email = :email AND agent_id = :agent"),
                {"email": email, "agent": agent_id})
        else:
            others = (await s.execute(
                sql_text("SELECT count(*) FROM tasks.agent_voice "
                         "WHERE email = :email AND agent_id <> :agent"),
                {"email": email, "agent": agent_id})).scalar() or 0
            if others >= MAX_CHOICES:
                raise ValueError("Too many voices are saved already.")
            await s.execute(
                sql_text("INSERT INTO tasks.agent_voice (email, agent_id, voice) "
                         "VALUES (:email, :agent, :voice) "
                         "ON CONFLICT (email, agent_id) DO UPDATE "
                         "SET voice = EXCLUDED.voice, updated_at = now()"),
                {"email": email, "agent": agent_id, "voice": voice})
        await s.commit()


def speakable(text) -> str:
    """The words to read: one line, at most SPEAK_MAX_CHARS, cut at a
    sentence end when one is past half way."""
    words = " ".join(str(text or "").split())
    if len(words) <= SPEAK_MAX_CHARS:
        return words
    cut = words[:SPEAK_MAX_CHARS]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[:end + 1] if end > SPEAK_MAX_CHARS // 2 else cut


def _piper_args(model: str, out: str) -> list[str]:
    return ["-m", model, "-f", out]


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Kill Piper if it is still running, and reap it."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


async def _run_piper(model: str, text: str) -> bytes:
    """WAV bytes of `text` in `model`'s voice. A seam: tests replace it."""
    fd, out = tempfile.mkstemp(prefix="meet-", suffix=".wav")
    os.close(fd)
    try:
        try:
            proc = await asyncio.create_subprocess_exec(
                PIPER_BIN, *_piper_args(model, out),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL)
        except OSError as exc:
            raise SpeechFailed("piper could not start") from exc
        try:
            await asyncio.wait_for(proc.communicate(text.encode("utf-8")),
                                   TIMEOUT_SEC)
        except asyncio.TimeoutError as exc:
            await _stop(proc)
            raise SpeechFailed("piper took too long") from exc
        except asyncio.CancelledError:
            # The page gave up (End meeting, its own wait): nobody will hear
            # this, so Piper must not go on holding the slot and its memory.
            await _stop(proc)
            raise
        if proc.returncode != 0:
            raise SpeechFailed("piper exited %s" % proc.returncode)
        with open(out, "rb") as f:
            data = f.read()
        if not data:
            raise SpeechFailed("piper wrote nothing")
        return data
    finally:
        try:
            os.unlink(out)
        except OSError:
            pass


#: One reading at a time per process, per event loop (a semaphore belongs to
#: the loop that first waits on it). Piper loads a voice model per call, and
#: this box has 3.8 GB.
_ONE: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary())


def _one_at_a_time() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _ONE.get(loop)
    if sem is None:
        sem = _ONE[loop] = asyncio.Semaphore(1)
    return sem


#: Who has a reading running now, when each person last asked, and how many
#: readings are waiting for their turn. One process, one event loop.
_BUSY: set = set()
_RECENT: dict = {}
_WAITING = 0


def _admit(email: str) -> None:
    """Refuse at once, rather than queue for ever: one reading at a time per
    person, PER_MINUTE a minute, MAX_WAITING waiting in all."""
    if email:
        now = time.monotonic()
        recent = _RECENT.setdefault(email, deque())
        while recent and now - recent[0] > 60:
            recent.popleft()
        if len(recent) >= PER_MINUTE:
            raise SpeechFailed("too many readings this minute")
        if email in _BUSY:
            raise SpeechFailed("one reading at a time")
    if _WAITING >= MAX_WAITING:
        raise SpeechFailed("too many readings waiting")
    if email:
        recent.append(now)


async def speak(text, voice, email: str = "") -> bytes:
    """WAV bytes of `text` read in `voice` (a voice the meeting does not offer
    reads in the default). ValueError when there is nothing to read;
    SpeechFailed when Piper could not, or the reading was refused or waited
    longer than TIMEOUT_SEC."""
    global _WAITING
    words = speakable(text)
    if not words:
        raise ValueError("Nothing to read.")
    model = video_voices.resolve_model(voice if voice in MEET_VOICES else None)
    _admit(email)
    if email:
        _BUSY.add(email)
    try:
        sem = _one_at_a_time()
        _WAITING += 1
        try:
            await asyncio.wait_for(sem.acquire(), TIMEOUT_SEC)
        except asyncio.TimeoutError as exc:
            raise SpeechFailed("waited too long for a turn") from exc
        finally:
            _WAITING -= 1
        try:
            return await _run_piper(model, words)
        finally:
            sem.release()
    finally:
        _BUSY.discard(email)
