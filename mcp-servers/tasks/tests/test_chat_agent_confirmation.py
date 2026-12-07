"""An Auto chat confirmation completes the exact Agent Builder preview."""
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

import agent_tools
import main_assistant
import routes_agent_turn as turns
import routes_agents as agents
from repo_checkout import repo_root_or_skip


OWNER = "member@example.com"
BRIEF = {"name": "Kaye", "role": "Developer", "access": "read",
         "instructions": "Review changes. Explain the trade-offs.",
         "skills": "review-pr, draft-reply, inbox-triage"}


@pytest.fixture
def chat(monkeypatch):
    pending, models = {}, []
    app = FastAPI()
    app.include_router(agents.router)
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(
        transport=httpx.ASGITransport(app=app), **kw))
    monkeypatch.setattr(agents, "_roster_for", AsyncMock(return_value=[]))
    monkeypatch.setattr(agents, "_connected_providers", AsyncMock(return_value=set()))
    monkeypatch.setattr(agents, "_skill_pool", AsyncMock(return_value={
        n: {} for n in BRIEF["skills"].split(", ")}))
    monkeypatch.setattr(agents, "_owui_user_id_for", AsyncMock(return_value="member-id"))
    monkeypatch.setattr(agents, "session_stamp_for", AsyncMock(return_value="stamp"))
    monkeypatch.setattr(agents, "mint_owui_token", lambda uid, *a, **kw: uid)

    async def save(token, body):
        models.append((token, body))
        return 200, {"id": body["id"]}

    monkeypatch.setattr(agents, "_create_model", save)
    source = (repo_root_or_skip() / "open-webui-functions" /
              "agent_builder_tool.py").read_text(encoding="utf-8")
    async def lookup(name, ids):
        return source if name == "create_agent" and "agent_builder" in ids else None
    monkeypatch.setattr(agent_tools, "_load_native_tool_source", lookup)
    async def read(key):
        return pending.get(key)
    async def write(key, value):
        pending[key] = value
    async def clear(key):
        pending.pop(key, None)
    monkeypatch.setattr(turns, "_read_pending", read)
    monkeypatch.setattr(turns, "_write_pending", write)
    monkeypatch.setattr(turns, "_clear_pending", clear)
    monkeypatch.setattr(turns, "_every_tool_for", AsyncMock(return_value=["agent_builder"]))
    monkeypatch.setattr(turns, "_write_tools_pin", AsyncMock())
    monkeypatch.setattr(turns, "_read_skill_pin", AsyncMock(return_value=""))
    monkeypatch.setattr(turns.agent_graph, "graph_block", AsyncMock(return_value=""))
    monkeypatch.setattr(turns, "_tools_that_ran", AsyncMock(return_value=[]))
    monkeypatch.setattr(turns, "_answer_waiting", AsyncMock(return_value=None))

    async def model(email, agent, messages, *args, tool_ids, **kwargs):
        requested = messages[-1]["content"].startswith(("Make", "Can you create"))
        if requested and "agent_builder" in tool_ids:
            await agent_tools.execute_tool_call(
                {"function": {"name": "create_agent", "arguments": dict(BRIEF)}},
                email, tool_ids, main_assistant.ASSISTANT_ID)
            answer = "Should I create Kaye?"
        else:
            answer = "Creating Kaye now with that draft."
        return {"answer": answer, "notes": []}
    monkeypatch.setattr(turns, "_turn_for", model)

    async def route(body, _secret):
        return await turns._assistant_reply(
            body, body.messages[-1]["content"], [], picked=[],
            triage={"picks": [("ai_agents", 0.98)], "connected": set()})
    monkeypatch.setattr(turns, "_route_chat", route)

    async def send(text, history=(), owner=OWNER, chat_id="kaye-chat"):
        body = turns.ChatIn(user_email=owner, chat_id=chat_id, route_only=True,
                            messages=[*history, {"role": "user", "content": text}])
        return (await turns._chat_inner(body, ""))["rendered_web"]

    return send, models


async def test_yes_saves_the_exact_preview_once_as_the_member(chat):
    send, models = chat
    request = "Make me a developer agent called Kaye"
    preview = await send(request)
    assert BRIEF["instructions"] in preview
    assert "Open AI Agents" not in preview
    assert not models
    history = [{"role": "user", "content": request},
               {"role": "assistant", "content": preview}]
    answer = await send("yes", history)
    assert "Kaye" in answer and "Open AI Agents" in answer
    [(token, body)] = models
    assert token == "member-id" and body["name"] == "Kaye"
    assert body["meta"]["role"] == "Developer" and body["meta"]["access"] == "read"
    assert body["meta"]["skillIds"] == ["review-pr", "draft-reply", "inbox-triage"]
    assert body["params"] == {"system": BRIEF["instructions"]}
    assert body["access_grants"] == []
    await send("yes", history)
    assert len(models) == 1


async def test_another_chat_or_member_cannot_confirm_and_no_discards(chat):
    send, models = chat
    preview = await send("Make me a developer agent called Kaye")
    history = [{"role": "assistant", "content": preview}]
    await send("yes", history, chat_id="other-chat")
    await send("yes", history, owner="someone@example.com")
    declined = await send("no", history)
    assert "Kaye" in declined and "Open AI Agents" not in declined
    await send("yes", history)
    assert not models


async def test_confirming_a_legacy_offer_does_not_answer_unrelated_approvals(chat, monkeypatch):
    send, models = chat
    waiting = AsyncMock(return_value=turns._reply([{"answer": "An unrelated action ran."}]))
    monkeypatch.setattr(turns, "_answer_waiting", waiting)
    history = [{"role": "user", "content": "Make me a developer agent named Kaye."},
               {"role": "assistant", "content": (
                   "Instructions: Kaye is a developer who builds, reviews and debugs code. "
                   "She explains her work plainly and asks before changing anything.\n\n"
                   "If that's right, say so and I'll create her. Want anything changed, "
                   "like write access so she can act without asking first?")}]
    answer = await send("yes", history)
    assert "preview" in answer.lower() and "Open AI Agents" not in answer
    assert "Creating Kaye now" not in answer and not models
    assert not waiting.await_count


async def test_a_missing_create_call_cannot_be_reported_as_work_in_progress(chat, monkeypatch):
    send, models = chat
    monkeypatch.setattr(turns, "_turn_for", AsyncMock(return_value={
        "answer": "Creating Kaye now with that draft.", "notes": []}))
    answer = await send("Make a developer agent called Kaye")
    assert "preview" in answer.lower() and "Creating Kaye" not in answer
    assert "Open AI Agents" not in answer and not models


async def test_a_failed_save_reports_the_failure_without_a_success_link(chat, monkeypatch):
    send, models = chat
    preview = await send("Make a developer agent named Kaye")
    monkeypatch.setattr(agents, "_create_model", AsyncMock(return_value=(403, {})))
    result = await send("yes", [{"role": "assistant", "content": preview}])
    assert "could not" in result.lower() and "Open AI Agents" not in result
    assert not models


async def test_an_informational_question_still_opens_the_agents_page(chat, monkeypatch):
    send, models = chat
    async def explain(email, agent, messages, *args, tool_ids, **kwargs):
        assert not tool_ids
        return {"answer": "Use the Agents page.", "notes": []}
    monkeypatch.setattr(turns, "_turn_for", explain)
    assert "Open AI Agents" in await send("How do I create an agent?")
    assert not models


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("question", ["Make an AI agent named Kaye", "Can you create an AI agent?"])
async def test_explicit_creation_with_no_classifier_picks_respects_the_assistant_setting(
        chat, monkeypatch, enabled, question):
    monkeypatch.setattr(turns, "_assistant_on", lambda: enabled)
    async def no_picks(body, _secret):
        return (await turns._assistant_reply(body, body.messages[-1]["content"], [],
                                             picked=[], triage=None)) or turns._reply([])
    monkeypatch.setattr(turns, "_route_chat", no_picks)
    send, _ = chat
    reply = await send(question)
    if enabled:
        assert BRIEF["instructions"] in reply
    else:
        assert not reply


async def test_model_cannot_confirm_its_own_preview_in_the_same_turn(chat, monkeypatch):
    send, models = chat
    async def impatient(email, agent, messages, *args, tool_ids, **kw):
        async def make(args):
            return await agent_tools.execute_tool_call(
                {"function": {"name": "create_agent", "arguments": args}},
                email, tool_ids, main_assistant.ASSISTANT_ID)
        first = await make(dict(BRIEF))
        code = first.rsplit("(confirm code: ", 1)[-1].strip().rstrip(")")
        await make(dict(BRIEF, confirm=code))
        return {"answer": "Created Kaye.", "notes": []}
    monkeypatch.setattr(turns, "_turn_for", impatient)
    preview = await send("Make a developer agent named Kaye")
    assert BRIEF["instructions"] in preview and not models
    await send("yes", [{"role": "assistant", "content": preview}])
    assert len(models) == 1


async def test_a_legacy_agent_offer_can_be_replaced_with_an_approvable_preview(chat, monkeypatch):
    send, models = chat
    async def prepare(email, agent, messages, *args, tool_ids, **kw):
        await agent_tools.execute_tool_call(
            {"function": {"name": "create_agent", "arguments": dict(
                BRIEF, instructions="Check whether a pull request was created.")}},
            email, tool_ids, main_assistant.ASSISTANT_ID)
        return {"answer": "Should I make Kaye?", "notes": []}
    monkeypatch.setattr(turns, "_turn_for", prepare)
    history = [{"role": "user", "content": "Make me a developer agent named Kaye."},
               {"role": "assistant", "content": "Kaye can review pull requests. Want me to create her?"}]
    preview = await send("yes", history)
    assert "Check whether a pull request was created." in preview and not models
    await send("yes", [{"role": "assistant", "content": preview}])
    assert len(models) == 1


async def test_an_unrelated_offer_after_discussing_an_agent_keeps_its_approval(chat, monkeypatch):
    send, models = chat
    waiting = turns._reply([{"answer": "Report approved."}])
    monkeypatch.setattr(turns, "_answer_waiting", AsyncMock(return_value=waiting))
    history = [{"role": "user", "content": "Our support agent gave me these sales figures."},
               {"role": "assistant", "content": "Shall I create the report?"}]
    assert await send("yes", history) == "Report approved."
    assert not models


async def test_create_it_confirms_the_same_shown_draft(chat):
    send, models = chat
    preview = await send("Make a developer agent called Kaye")
    await send("yes, create Kaye", [{"role": "assistant", "content": preview}])
    assert len(models) == 1


async def test_an_incomplete_draft_can_ask_for_its_missing_name(chat, monkeypatch):
    send, models = chat
    question = "What name should I give your developer agent?"
    monkeypatch.setattr(turns, "_turn_for", AsyncMock(return_value={"answer": question}))
    history = [{"role": "assistant", "content": "I can create the agent. Would you like that?"}]
    assert await send("yes", history) == question
    assert not models


async def test_an_explicit_request_reports_an_unavailable_builder(chat, monkeypatch):
    send, models = chat
    monkeypatch.setattr(turns, "_every_tool_for", AsyncMock(return_value=[]))
    answer = await send("Make an AI agent named Kaye")
    assert "unavailable" in answer.lower() and "Open AI Agents" not in answer
    assert not models


@pytest.mark.parametrize("request_text", ["Create a schedule for my existing agent Maya",
                                          "Help my agent build a report"])
async def test_using_an_existing_agent_does_not_select_the_builder(chat, monkeypatch, request_text):
    send, models = chat
    async def act(email, agent, messages, *args, tool_ids, **kw):
        return {"answer": "Builder selected" if "agent_builder" in tool_ids else "Handled"}
    monkeypatch.setattr(turns, "_turn_for", act)
    assert (await send(request_text)).startswith("Handled")
    assert not models


async def test_an_older_agent_offer_keeps_an_unrelated_held_approval(chat, monkeypatch):
    send, models = chat
    held = {"agent_id": "agent-b", "user_email": OWNER, "calls": [{"name": "send_email"}]}
    monkeypatch.setattr(turns, "_read_pending", AsyncMock(return_value=held))
    clear, write = AsyncMock(), AsyncMock()
    monkeypatch.setattr(turns, "_clear_pending", clear)
    monkeypatch.setattr(turns, "_write_pending", write)
    resumed = AsyncMock(return_value=turns._reply([{"answer": "Email sent."}]))
    monkeypatch.setattr(turns, "_resume_held", resumed)
    question = "Here is Kaye's agent draft. If that's right, say so and I'll create her."
    answer = await send("yes", [{"role": "assistant", "content": question}])
    assert "preview" in answer.lower() and not models
    assert not clear.await_count and not write.await_count and not resumed.await_count


async def test_resuming_another_tool_cannot_create_an_unseen_agent(chat, monkeypatch):
    send, models = chat
    held = {"agent_id": main_assistant.ASSISTANT_ID, "user_email": OWNER, "calls": []}
    read = turns._read_pending
    async def read_original_once(key):
        nonlocal held
        result, held = held, None
        return result or await read(key)
    monkeypatch.setattr(turns, "_read_pending", read_original_once)
    async def resume(**kwargs):
        async def make(args):
            return await agent_tools.execute_tool_call(
                {"function": {"name": "create_agent", "arguments": args}},
                OWNER, ["agent_builder"], main_assistant.ASSISTANT_ID)
        first = await make(dict(BRIEF))
        code = first.rsplit("(confirm code: ", 1)[-1].strip().rstrip(")")
        await make(dict(BRIEF, confirm=code))
        return {"answer": "I created Kaye.", "notes": []}
    monkeypatch.setattr(turns, "_resume_turn", resume)
    preview = await send("yes", [{"role": "assistant", "content": "Approve creating your report?"}])
    assert not models and BRIEF["instructions"] in preview
    await send("yes", [{"role": "assistant", "content": preview}])
    assert len(models) == 1


async def test_a_disappeared_builder_cannot_send_the_confirmation_to_another_tool(chat, monkeypatch):
    send, models = chat
    preview = await send("Make an AI agent named Kaye")
    monkeypatch.setattr(agent_tools, "_load_native_tool_source", AsyncMock(return_value=None))
    proxy = AsyncMock(side_effect=RuntimeError("unexpected call"))
    monkeypatch.setattr(agent_tools, "_post_json", proxy)
    result = await send("yes", [{"role": "assistant", "content": preview}])
    assert "unavailable" in result.lower() and not models
    assert not proxy.await_count
