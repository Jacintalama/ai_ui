"""Authenticated feedback on a completed answer in the owner's saved chat."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

import agent_chat_replies
from auth import CurrentUser, current_user
from db import session
from routes_agents import _own_agent_or_403

router = APIRouter()
_URL = "/tasks/agents/chat/{chat_id}/replies/{reply_id}/feedback"


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rating: Literal["helpful", "unhelpful"] | None = None
    correction: str | None = Field(default=None, max_length=8000)
    scope: str = Field(default="", max_length=240)
    expected_version: int | None = Field(default=None, ge=0)


async def _feedback(email, chat_id, reply_id, change=None):
    import agent_knowledge

    async with session() as db, db.begin():
        # Keep the reply in its conversation throughout the write, even if
        # another tab clears the conversation while this request is in flight.
        row = (await db.execute(text(
            "SELECT agent_id, messages FROM tasks.agent_chats "
            "WHERE id=:chat AND user_email=:email FOR UPDATE"
        ), {"chat": chat_id, "email": email})).mappings().first()
        matches = [] if not row else [
            (agent, question)
            for _, rid, agent, question in agent_chat_replies.completed(chat_id, row["messages"])
            if rid == reply_id and (row["agent_id"] is None or row["agent_id"] == agent)
        ]
        if len(matches) != 1:
            raise HTTPException(404, "This reply is no longer available in your saved chat.")
        agent, question = matches[0]
        await _own_agent_or_403(email, agent)
        keys = {"email": email, "agent": agent, "chat": chat_id, "reply": reply_id}
        if change and change.rating:
            await db.execute(text(
                "INSERT INTO tasks.agent_reply_rating "
                "(user_email, agent_id, chat_id, reply_id, rating) "
                "VALUES (:email, :agent, :chat, :reply, :rating) "
                "ON CONFLICT (user_email, chat_id, reply_id, agent_id) "
                "DO UPDATE SET rating=excluded.rating"
            ), dict(keys, rating=change.rating))
        rating = (await db.execute(text(
            "SELECT rating FROM tasks.agent_reply_rating "
            "WHERE user_email=:email AND agent_id=:agent AND chat_id=:chat AND reply_id=:reply"
        ), keys)).scalar_one_or_none()
        source = await agent_knowledge.get_correction(db, email, agent, reply_id)
        version = source["version"] if source else await agent_knowledge.correction_version(
            db, email, agent, reply_id)
        if change and change.correction is not None:
            correction = change.correction.strip()
            scope = change.scope.strip() or question[:240]
            # An identical retry is acknowledged even if its version has since
            # advanced by one because the first submission already committed.
            identical = (source["text"] == correction and source["scope"] == scope
                         if source else not correction)
            retry = identical and change.expected_version in {version, version - 1}
            if not retry:
                try:
                    source = await agent_knowledge.set_correction(
                        db, email, agent, reply_id, question, scope, correction,
                        expected_version=change.expected_version)
                    version = source["version"] if source else await agent_knowledge.correction_version(
                        db, email, agent, reply_id)
                except agent_knowledge.StaleSource as exc:
                    raise HTTPException(409, "Correction changed. Reopen feedback to load it.") from exc
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
        return {"rating": rating, "question": question,
                "scope": source["scope"] if source else question[:240],
                "correction": source["text"] if source else "",
                "version": version}


@router.get(_URL, include_in_schema=False)
async def get_feedback(chat_id: str, reply_id: str, user: CurrentUser = Depends(current_user)):
    return await _feedback(user.email, chat_id, reply_id)


@router.post(_URL, include_in_schema=False)
async def save_feedback(chat_id: str, reply_id: str, body: Feedback,
                        user: CurrentUser = Depends(current_user)):
    if body.correction is not None and body.expected_version is None:
        raise HTTPException(422, "A correction requires its saved version.")
    if body.rating is None and body.correction is None:
        raise HTTPException(422, "Choose a rating or enter a correction.")
    return await _feedback(user.email, chat_id, reply_id, body)
