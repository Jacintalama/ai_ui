"""Feedback through the same chat and authenticated endpoints as the agent panel."""
import asyncio
import os
import re
from uuid import uuid4
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

import agent_chat_render
import agent_chat_replies
import agent_chat_store
import agent_knowledge
import agent_reply_feedback
import routes_agent_chat
import routes_agents


def test_old_replies_have_distinct_ids_and_pending_questions_have_none():
    msgs = [{"role": "user", "content": "Mileage?"},
            {"role": "assistant", "agent_id": "ada", "content": "20 cents"},
            {"role": "assistant", "agent_id": "ada", "content": "20 cents"},
            {"role": "assistant", "agent_id": "ada", "content": "Approval?",
             "awaiting": {"ask_id": "ask"}}, {"role": "assistant", "content": "PASS"}]
    chat = "legacy-chat"
    rendered = agent_chat_render.thread(msgs, chat_id=chat)
    ids = re.findall(r'data-reply-id="([^"]+)"', rendered)
    assert len(ids) == len(set(ids)) == 2
    assert ids == [r for _, r, _, _ in agent_chat_replies.completed(chat, msgs)]
    assert ids[0] not in agent_chat_render.thread(msgs, chat_id="different")


@pytest.mark.skipif(os.getenv('AIUI_SKIP_DB') == '1', reason='PostgreSQL tier disabled')
@pytest.mark.asyncio
async def test_feedback_saved_reply_and_atomic_correction(db_session_nondestructive, monkeypatch):
    s = db_session_nondestructive
    email = "feedback-" + uuid4().hex + "@example.com"
    headers = {"X-User-Email": email}
    agent = "agent-feedback"
    other_agent = "agent-other"
    roster = [{"id": agent, "name": "Ada"}, {"id": other_agent, "name": "Mia"}]
    for mod in (routes_agent_chat, routes_agents):
        monkeypatch.setattr(mod, "_agents_for", AsyncMock(return_value=roster))
    monkeypatch.setattr(routes_agent_chat, "_turn_for", AsyncMock(return_value={"answer": "20 cents"}))
    monkeypatch.setattr(routes_agent_chat.agent_graph, "graph_block", AsyncMock(return_value=""))
    app = FastAPI()
    app.include_router(routes_agent_chat.router)
    transport = httpx.ASGITransport(app=app)
    path = "/tasks/agents/chat"
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
            sent = await client.post(path + "/send", data={"message": "Mileage rate?", "agent": agent})
            assert sent.status_code == 200
            live = await client.get(path + "/stream", params={"agent": agent})
            rid = re.search(r'data-reply-id="([^"]+)"', live.text).group(1)
            cid = re.search(r'data-chat-id="([^"]+)"', live.text).group(1)
            url = path + f"/{cid}/replies/{rid}/feedback"
            assert rid in (await client.get(path + "/thread", params={"agent": agent})).text
            assert (await client.get(url)).json()["question"] == "Mileage rate?"
            assert (await client.get(url, headers={"X-User-Email": "other@example.com"})).status_code == 404
            assert (await client.post(url.replace(rid, uuid4().hex), json={"rating": "helpful"})).status_code == 404
            assert (await client.post(url, json={"agent_id": other_agent, "rating": "helpful"})).status_code == 422
            assert (await client.post(url, json={"rating": "unhelpful"})).json()["rating"] == "unhelpful"
            assert not await agent_knowledge.search(email, agent, "mileage")
            create = {"rating": "helpful", "correction": "55 cents per mile", "scope": "Mileage",
                      "expected_version": 0}
            results = await asyncio.gather(client.post(url, json=create), client.post(url, json=create))
            assert [r.json()["version"] for r in results] == [1, 1]
            edit = dict(create, expected_version=1, correction="60 cents per mile")
            assert (await client.post(url, json=edit)).json()["version"] == 2
            stale = await client.post(url, json=dict(edit, correction="1 cent", rating="unhelpful"))
            assert stale.status_code == 409
            assert (await client.get(url)).json()["rating"] == "helpful"
            assert not await agent_knowledge.search(email, other_agent, "mileage")
            assert not await agent_knowledge.search("other@example.com", agent, "mileage")
            patch = {"expected_version": 2, "correction": ""}
            assert (await client.post(url, json=patch)).json()["version"] == 3
            assert (await client.post(url, json=patch)).json()["version"] == 3
            assert (await client.get(url)).json()["correction"] == ""
            assert (await client.post(url, json=create)).status_code == 409
            assert not await agent_knowledge.search(email, agent, "mileage")
            create_again = dict(create, expected_version=3)
            assert (await client.post(url, json=create_again)).json()["version"] == 4
            assert (await client.post(url, json=create)).status_code == 409
            assert (await client.post(url, json=edit)).status_code == 409
            assert (await client.post(url, json=patch)).status_code == 409
            await client.post(path + "/clear", data={"agent": agent})
            assert (await client.post(url, json={"rating": "helpful"})).status_code == 404
            hits = await agent_knowledge.search(email, agent, "mileage")
            assert [hit["excerpt"] for hit in hits] == ["55 cents per mile"]
    finally:
        for table in ("agent_chats", "agent_knowledge_source"):
            await s.execute(text(f"DELETE FROM tasks.{table} WHERE user_email=:email"), {"email": email})
        await s.commit()


@pytest.mark.skipif(os.getenv('AIUI_SKIP_DB') == '1', reason='PostgreSQL tier disabled')
@pytest.mark.asyncio
async def test_legacy_binding_comes_from_saved_chat_and_current_owner(db_session_nondestructive, monkeypatch):
    email = "legacy-" + uuid4().hex + "@example.com"
    messages = [{"role": "user", "content": "Lunch?"},
                {"role": "assistant", "agent_id": "agent-a", "content": "Noon."}]
    chat = await agent_chat_store.create_chat(email, "Lunch", agent_chat_store.RoomSession(messages=messages))
    reply = next(agent_chat_replies.completed(chat, messages))[1]
    try:
        monkeypatch.setattr(routes_agents, "_agents_for", AsyncMock(return_value=[]))
        app = FastAPI()
        app.include_router(agent_reply_feedback.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers={"X-User-Email": email}) as client:
            url = f"/tasks/agents/chat/{chat}/replies/{reply}/feedback"
            assert (await client.post(url, json={"rating": "helpful"})).status_code == 403
            monkeypatch.setattr(routes_agents, "_agents_for", AsyncMock(return_value=[{"id": "agent-a"}]))
            assert (await client.post(url, json={"rating": "helpful"})).json()["question"] == "Lunch?"
    finally:
        await agent_chat_store.delete_chat(email, chat)
