"""Routes for the meeting in the office (Meet, 2026-12-03).

GET  /tasks/agents/voices             the six voices and this person's choices
PUT  /tasks/agents/voices/{agent_id}  choose a voice for an agent (null: automatic)
POST /tasks/agents/speech             an answer read out by Piper, as WAV

Signed in like the chat routes. The rest of the meeting is the office chat
itself (routes_agent_chat, with meet=1 on a message from the meeting).
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

import meet_voice
import video_voices
from auth import CurrentUser, current_user

log = logging.getLogger(__name__)
router = APIRouter()


class SpeechIn(BaseModel):
    text: str = Field("", max_length=20000)
    voice: str = Field("", max_length=50)


class VoiceIn(BaseModel):
    voice: str | None = Field(None, max_length=50)


@router.get("/tasks/agents/voices", include_in_schema=False)
async def voices(user: CurrentUser = Depends(current_user)) -> dict:
    try:
        mine = await meet_voice.chosen(user.email)
    except Exception:                                       # noqa: BLE001
        # A failed read costs the choices, never the meeting: every agent
        # then speaks in its automatic voice.
        log.warning("meet: could not read the chosen voices", exc_info=True)
        mine = {}
    return {
        "voices": [{"id": v["id"], "label": v["label"], "accent": v["accent"],
                    "gender": v["gender"], "preview": v["sample_url"]}
                   for v in sorted((x for x in video_voices.voice_catalog()
                                    if x["id"] in meet_voice.MEET_VOICES),
                                   key=lambda x: meet_voice.MEET_VOICES.index(x["id"]))],
        "chosen": mine,
    }


@router.put("/tasks/agents/voices/{agent_id}", status_code=204,
            include_in_schema=False)
async def choose_voice(agent_id: str, body: VoiceIn,
                       user: CurrentUser = Depends(current_user)) -> Response:
    try:
        await meet_voice.choose(user.email, agent_id, body.voice or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:                                # noqa: BLE001
        log.warning("meet: could not save a voice", exc_info=True)
        raise HTTPException(status_code=503,
                            detail="Could not save the voice. Try again.") from exc
    return Response(status_code=204)


@router.post("/tasks/agents/speech", include_in_schema=False)
async def speech(body: SpeechIn,
                 user: CurrentUser = Depends(current_user)) -> Response:
    try:
        audio = await meet_voice.speak(body.text, body.voice, email=user.email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Nothing to read.") from exc
    except meet_voice.SpeechFailed as exc:
        log.warning("meet: speech failed (%s)", exc)
        raise HTTPException(status_code=503,
                            detail="Could not read this out.") from exc
    return Response(content=audio, media_type="audio/wav",
                    headers={"Cache-Control": "no-store"})
