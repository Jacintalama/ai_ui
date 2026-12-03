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
import weakref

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
#: The longest answer read out, as in Talk (agent-chat.js SPEAK_MAX_CHARS).
SPEAK_MAX_CHARS = 1200
#: Seconds one reading may take before it is stopped.
TIMEOUT_SEC = 20


class SpeechFailed(Exception):
    """Piper could not read this out (did not start, failed, or too slow)."""


def check_choice(agent_id, voice) -> None:
    """Raise ValueError, with a sentence for the person, on a bad choice."""
    if not isinstance(agent_id, str) or not AGENT_ID_RE.match(agent_id):
        raise ValueError("That agent cannot be given a voice.")
    if voice and not video_voices.is_valid_voice(voice):
        raise ValueError("That voice is not one of the six.")


async def chosen(email: str) -> dict[str, str]:
    """{agent id: voice} this person chose."""
    async with session() as s:
        rows = (await s.execute(
            sql_text("SELECT agent_id, voice FROM tasks.agent_voice "
                     "WHERE email = :email"), {"email": email})).all()
    return {r[0]: r[1] for r in rows if video_voices.is_valid_voice(r[1])}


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
            proc.kill()
            await proc.wait()
            raise SpeechFailed("piper took too long") from exc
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


async def speak(text, voice) -> bytes:
    """WAV bytes of `text` read in `voice` (an unknown voice reads in the
    default). ValueError when there is nothing to read; SpeechFailed when
    Piper could not."""
    words = speakable(text)
    if not words:
        raise ValueError("Nothing to read.")
    model = video_voices.resolve_model(
        voice if video_voices.is_valid_voice(voice) else None)
    async with _one_at_a_time():
        return await _run_piper(model, words)
