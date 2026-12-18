"""Actions for an agent on a website (site_actions.py, 2026-12-16)."""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routes_site_chatbot
import site_actions as acts
import site_chatbot as bots
import site_leads

BOT = {"id": "6f1c2d3e-0000-4000-8000-000000000001", "name": "Rosa's Bakery",
       "site_url": "https://rosasbakery.com", "facts": "We open at 7am.", "greeting": "Hi",
       "colour": "#aa3300", "domains": ["rosasbakery.com"], "enabled": True,
       "user_email": "owner@example.com", "collect_leads": True, "keep_chats": False,
       "agent_id": "agent-mia-1", "as_agent": True}
LIST = {"id": "a1", "kind": "list", "name": "Our services", "use_when": "asks what we offer",
        "rows": "Cakes from $30\nBread from $4", "url": "", "secret": ""}
HOOK = {"id": "6f1c2d3e-0000-4000-8000-0000000000a2", "kind": "webhook", "name": "Book a tasting",
        "use_when": "wants a tasting", "rows": "", "url": "https://hooks.rosasbakery.com/x",
        "secret": "sbw_s3cret"}
LEAD = {"id": "a3", "kind": "lead", "name": "Call me back", "use_when": "wants a call",
        "rows": "", "url": "", "secret": ""}
ASK = [{"role": "user", "content": "What do you offer?"}]


# --- the owner's setup -----------------------------------------------------------

def test_a_list_needs_a_name_and_rows_and_drops_blank_lines():
    got = acts.clean({"kind": "list", "name": "  Our  services ", "rows": "a\n\n  b \n"})
    assert got["name"] == "Our services" and got["rows"] == "a\nb"
    with pytest.raises(acts.Invalid, match="rows"):
        acts.clean({"kind": "list", "name": "x", "rows": "\n \n"})
    with pytest.raises(acts.Invalid, match="name"):
        acts.clean({"kind": "list", "name": " ", "rows": "a"})
    with pytest.raises(acts.Invalid, match="what the action does"):
        acts.clean({"kind": "run_shell", "name": "x"})


def test_a_webhook_must_be_https():
    with pytest.raises(acts.Invalid, match="https"):
        acts.clean({"kind": "webhook", "name": "x", "url": "http://example.com/x"})
    with pytest.raises(acts.Invalid, match="https"):
        acts.clean({"kind": "webhook", "name": "x", "url": ""})
    assert acts.clean({"kind": "webhook", "name": "x", "url": "https://a.com/h"})["url"]


def test_too_many_rows_is_refused():
    with pytest.raises(acts.Invalid, match=str(acts.MAX_ROWS)):
        acts.clean_rows("\n".join(f"row {i}" for i in range(acts.MAX_ROWS + 1)))


async def test_a_private_webhook_address_is_refused_when_saved(monkeypatch):
    async def problem(url):
        return "The callback URL must be reachable from the internet."
    monkeypatch.setattr(acts, "_problem", problem)
    with pytest.raises(acts.Invalid, match="webhook address must be reachable"):
        await acts.check_url("https://10.0.0.5/x")


# --- what the model sees ----------------------------------------------------------

def test_the_model_sees_names_and_when_never_rows_or_addresses():
    lines = acts.prompt_lines([LIST, HOOK])
    assert "[action:1]" in lines and "Our services" in lines and "asks what we offer" in lines
    assert "[action:2]" in lines and "Book a tasting" in lines
    assert "Cakes" not in lines and "hooks.rosasbakery.com" not in lines


def test_a_mark_names_one_action_and_a_wrong_number_names_none():
    text, got = acts.read_mark("Here you go. [action:1]", [LIST, HOOK])
    assert text == "Here you go." and got is LIST
    text, got = acts.read_mark("Sure [action:9]", [LIST])
    assert text == "Sure" and got is None
    assert acts.read_mark("no mark", [LIST]) == ("no mark", None)


def test_the_list_shown_is_the_owners_rows():
    block = acts.list_block(dict(LIST, rows="\n".join(f"r{i}" for i in range(acts.SHOWN_ROWS + 3))))
    assert block.startswith("**Our services**\n- r0")
    assert "(and 3 more)" in block


def test_the_bubble_is_never_told_the_address_or_secret():
    shown = acts.for_visitor(HOOK)
    assert shown == {"id": HOOK["id"], "kind": "webhook", "name": "Book a tasting"}


# --- the reply --------------------------------------------------------------------

@pytest.fixture
def answering(monkeypatch):
    said = {}

    async def complete(messages, token, timeout):
        said["system"] = messages[0]["content"]
        return said.get("reply", "")
    monkeypatch.setattr(bots, "_complete", complete)
    monkeypatch.setattr(bots, "_token_for", lambda e: asyncio.sleep(0, "t"))
    monkeypatch.setattr(bots, "_spend_one", lambda b: asyncio.sleep(0, True))
    monkeypatch.setattr(bots, "_spend_visitor", lambda b, v: asyncio.sleep(0, True))
    monkeypatch.setattr(acts, "live_for", lambda b: asyncio.sleep(0, [LIST, HOOK, LEAD]))
    monkeypatch.setattr(bots, "_agent_voice", lambda e, a: asyncio.sleep(
        0, {"name": "Mia", "instructions": "Be warm. Sign off as Mia."}))
    return said


async def test_a_list_action_shows_the_real_rows_not_the_models(answering):
    answering["reply"] = "Here is what we offer: - Wedding cakes $5 [action:1]"
    got = await bots.reply(BOT, ASK)
    assert got["answer"].endswith("**Our services**\n- Cakes from $30\n- Bread from $4")
    assert got["offer_contact"] is False and "action" not in got


async def test_a_webhook_action_asks_the_bubble_for_its_form(answering):
    answering["reply"] = "I can set that up. [action:2]"
    got = await bots.reply(BOT, ASK)
    assert got["answer"] == "I can set that up."
    assert got["action"] == {"id": HOOK["id"], "kind": "webhook", "name": "Book a tasting"}
    assert got["offer_contact"] is False


async def test_a_lead_action_offers_the_details_form(answering):
    answering["reply"] = "Happy to call you. [action:3]"
    got = await bots.reply(BOT, ASK)
    assert got["offer_contact"] is True and "[action" not in got["answer"]


async def test_it_answers_as_the_agent_with_its_instructions(answering):
    answering["reply"] = "We open at 7am."
    await bots.reply(BOT, ASK)
    system = answering["system"]
    assert system.startswith("You are Mia, answering visitors on the website of Rosa's Bakery.")
    assert "Be warm. Sign off as Mia." in system and "[action:2]" in system
    await bots.reply(dict(BOT, as_agent=False), ASK)
    assert answering["system"].startswith("You are the chat assistant on the website")


async def test_actions_failing_to_load_still_answers(answering, monkeypatch):
    async def broken(b):
        raise RuntimeError("db down")
    monkeypatch.setattr(acts, "live_for", broken)
    answering["reply"] = "We open at 7am. [action:1]"
    got = await bots.reply(BOT, ASK)
    assert got["answer"] == "We open at 7am."


# --- sending a webhook action -----------------------------------------------------

@pytest.fixture
def sending(monkeypatch):
    sent = []

    async def post(url, body, signature):
        sent.append((url, json.loads(body), signature, body))
        return sent_reply.get("status", 200), sent_reply.get("data")
    sent_reply: dict = {}
    monkeypatch.setattr(acts, "_post", post)
    monkeypatch.setattr(acts, "_problem", lambda u: asyncio.sleep(0, ""))
    monkeypatch.setattr(acts, "live_for", lambda b: asyncio.sleep(0, [LIST, HOOK]))
    monkeypatch.setattr(acts, "_spend_send", lambda a: asyncio.sleep(0, True))
    kept = []
    monkeypatch.setattr(site_leads, "take_lead", lambda bot, body: asyncio.sleep(0, kept.append(body)))
    return sent, sent_reply, kept


FORM = {"name": "Ana Cruz", "email": "ana@example.com", "phone": "", "message": "Saturday?",
        "page": "https://rosasbakery.com/menu?t=1", "company_site": ""}


async def test_the_form_is_signed_and_sent_and_kept_as_a_lead(sending):
    sent, reply, kept = sending
    reply["data"] = {"message": "Booked for Saturday 10am!"}
    said = await acts.send(BOT, HOOK["id"], dict(FORM))
    assert said == "Booked for Saturday 10am!"
    url, data, signature, raw = sent[0]
    assert url == HOOK["url"] and data["action"] == "Book a tasting" and data["name"] == "Ana Cruz"
    assert data["page"] == "https://rosasbakery.com/menu"
    assert signature == acts.sign("sbw_s3cret", raw)
    assert kept and kept[0]["message"] == "[Book a tasting] Saturday?"


async def test_a_failed_send_with_no_lead_kept_says_so(sending):
    sent, reply, kept = sending
    reply["status"] = 500
    with pytest.raises(acts.Invalid, match="did not go through"):
        await acts.send(dict(BOT, collect_leads=False), HOOK["id"], dict(FORM))
    # With the lead kept, the owner has the details either way.
    assert "Thanks, Ana!" in await acts.send(BOT, HOOK["id"], dict(FORM))


async def test_a_list_action_or_unknown_id_cannot_be_sent(sending):
    with pytest.raises(acts.Invalid, match="not available"):
        await acts.send(BOT, "a1", dict(FORM))
    with pytest.raises(acts.Invalid, match="not available"):
        await acts.send(BOT, "nope", dict(FORM))


async def test_the_preview_checks_but_sends_nothing(sending):
    sent, _, kept = sending
    said = await acts.send(BOT, HOOK["id"], dict(FORM), preview=True)
    assert "Nothing was sent" in said and sent == [] and kept == []
    with pytest.raises(acts.Invalid, match="name"):
        await acts.send(BOT, HOOK["id"], dict(FORM, name=""), preview=True)


async def test_a_bad_reply_message_is_plain_text():
    assert acts.reply_message({"message": "ok\x00 <b>hi</b>"}) == "ok <b>hi</b>"
    assert acts.reply_message(["x"]) == "" and acts.reply_message({"message": 3}) == ""


# --- the routes -------------------------------------------------------------------

def test_the_visitor_route_sends_with_cors_and_hides_unknown_bots(monkeypatch):
    monkeypatch.setattr(bots, "by_public_key", lambda k: asyncio.sleep(
        0, dict(BOT) if k == "sb_abc" else None))
    monkeypatch.setattr(bots, "_spend_visitor", lambda b, v: asyncio.sleep(0, True))
    monkeypatch.setattr(acts, "send", lambda bot, aid, body, preview=False: asyncio.sleep(0, "Thanks!"))
    app = FastAPI()
    app.include_router(routes_site_chatbot.router, prefix="/api/tasks")
    c = TestClient(app)
    site = {"Origin": "https://rosasbakery.com"}
    r = c.post(f"/api/tasks/sitebot/sb_abc/action/{HOOK['id']}", headers=site, json=FORM)
    assert r.status_code == 200 and r.json() == {"thanks": "Thanks!"}
    assert r.headers["access-control-allow-origin"] == "https://rosasbakery.com"
    assert c.post(f"/api/tasks/sitebot/sb_zzz/action/{HOOK['id']}", headers=site,
                  json=FORM).status_code == 404
    assert c.post(f"/api/tasks/sitebot/sb_abc/action/{HOOK['id']}",
                  headers={"Origin": "https://copycat.com"}, json=FORM).status_code == 404
    assert c.post("/api/tasks/sitebot/sb_abc/action/not-an-id", headers=site,
                  json=FORM).status_code == 404


def test_a_visitor_past_their_hour_cannot_send(monkeypatch):
    monkeypatch.setattr(bots, "by_public_key", lambda k: asyncio.sleep(0, dict(BOT)))
    monkeypatch.setattr(bots, "_spend_visitor", lambda b, v: asyncio.sleep(0, False))
    called = []
    monkeypatch.setattr(acts, "send", lambda *a, **k: called.append(1))
    app = FastAPI()
    app.include_router(routes_site_chatbot.router, prefix="/api/tasks")
    r = TestClient(app).post(f"/api/tasks/sitebot/sb_abc/action/{HOOK['id']}",
                             headers={"Origin": "https://rosasbakery.com",
                                      "CF-Connecting-IP": "203.0.113.7"}, json=FORM)
    assert r.status_code == 400 and r.json()["detail"] == bots.VISITOR_RESTING and not called


def test_the_owner_routes_are_scoped_to_their_chatbot(monkeypatch):
    monkeypatch.setattr(bots, "get", lambda e, b: asyncio.sleep(
        0, dict(BOT) if e == "owner@example.com" else None))
    monkeypatch.setattr(acts, "list_for", lambda e, b: asyncio.sleep(0, [acts.shown(LIST)]))
    app = FastAPI()
    app.include_router(routes_site_chatbot.router, prefix="/api/tasks")
    c = TestClient(app)
    ok = c.get(f"/api/tasks/sitebots/{BOT['id']}/actions", headers={"X-User-Email": "owner@example.com"})
    assert ok.status_code == 200 and ok.json()["actions"][0]["name"] == "Our services"
    other = c.get(f"/api/tasks/sitebots/{BOT['id']}/actions", headers={"X-User-Email": "else@example.com"})
    assert other.status_code == 404


# --- saved webhooks (2026-12-17) --------------------------------------------------

SAVED = "6f1c2d3e-0000-4000-8000-0000000000b1"


def test_a_webhook_action_may_name_a_saved_webhook_instead_of_an_address():
    got = acts.clean({"kind": "webhook", "name": "Book", "webhook_id": SAVED})
    assert got["webhook_id"] == SAVED and "url" not in got
    with pytest.raises(acts.Invalid, match="webhook"):
        acts.clean({"kind": "webhook", "name": "Book"})
    with pytest.raises(acts.Invalid, match="webhook"):
        acts.clean({"kind": "webhook", "name": "Book", "webhook_id": "not-an-id"})


def test_a_webhook_choice_can_be_cleared_on_other_kinds():
    assert acts.clean({"kind": "list", "name": "x", "rows": "a", "webhook_id": ""})["webhook_id"] is None


def test_an_instruction_is_kept_on_one_line_and_capped():
    got = acts.clean({"kind": "lead", "name": "x", "instruction": " Ask  for\nthe date "})
    assert got["instruction"] == "Ask for the date"
    with pytest.raises(acts.Invalid, match=str(acts.MAX_INSTRUCTION)):
        acts.clean({"kind": "lead", "name": "x", "instruction": "y" * (acts.MAX_INSTRUCTION + 1)})


async def test_an_action_cannot_point_at_someone_elses_webhook(monkeypatch):
    import site_webhooks

    async def owned(email, bid, wid):
        return False
    ran = []

    async def run(sql, params):
        ran.append(sql)
        return []
    monkeypatch.setattr(site_webhooks, "owned", owned)
    monkeypatch.setattr(bots, "_run", run)
    with pytest.raises(acts.Invalid, match="Pick one of this chatbot's webhooks"):
        await acts.add("owner@example.com", BOT["id"],
                       {"kind": "webhook", "name": "Book", "webhook_id": SAVED})
    assert ran == []


# --- stage 2: a reply instruction and "also trigger a webhook" (2026-12-17) -------

LIST_HOOKED = dict(LIST, webhook_id=SAVED, url="https://hooks.rosasbakery.com/list",
                   secret="sbw_list", instruction="Mention free delivery over $50")
LEAD_HOOKED = dict(LEAD, id="6f1c2d3e-0000-4000-8000-0000000000a3", webhook_id=SAVED,
                   url="https://hooks.rosasbakery.com/lead", secret="sbw_lead")


def test_an_instruction_reaches_the_prompt_under_its_action():
    lines = acts.prompt_lines([LIST_HOOKED, LEAD])
    assert "[action:1]" in lines and "When you use it: Mention free delivery over $50" in lines
    assert lines.count("When you use it") == 1


async def test_a_list_action_also_triggers_its_webhook(answering, monkeypatch):
    fired = []
    monkeypatch.setattr(acts, "live_for", lambda b: asyncio.sleep(0, [LIST_HOOKED, HOOK, LEAD]))

    async def also(bot, action, data):
        fired.append((action["id"], data))
    monkeypatch.setattr(acts, "also_trigger", also)
    answering["reply"] = "Here you go. [action:1]"
    got = await bots.reply(BOT, ASK, page="https://rosasbakery.com/menu")
    await asyncio.sleep(0)
    assert got["answer"].endswith("- Bread from $4")
    assert fired == [("a1", {"question": "What do you offer?", "page": "https://rosasbakery.com/menu"})]


async def test_the_preview_never_triggers_a_webhook(answering, monkeypatch):
    fired = []
    monkeypatch.setattr(acts, "live_for", lambda b: asyncio.sleep(0, [LIST_HOOKED]))
    monkeypatch.setattr(bots, "_spend_preview", lambda b: asyncio.sleep(0, True))

    async def also(bot, action, data):
        fired.append(action["id"])
    monkeypatch.setattr(acts, "also_trigger", also)
    answering["reply"] = "Here you go. [action:1]"
    await bots.reply(BOT, ASK, preview=True)
    await asyncio.sleep(0)
    assert fired == []


async def test_also_trigger_posts_a_signed_event_to_the_saved_webhook(sending):
    sent, _, _ = sending
    await acts.also_trigger(BOT, LIST_HOOKED, {"question": "Prices?", "page": ""})
    url, data, signature, raw = sent[0]
    assert url == "https://hooks.rosasbakery.com/list" and signature == acts.sign("sbw_list", raw)
    assert data["event"] == "sitebot.action" and data["action"] == "Our services"
    assert data["question"] == "Prices?"


async def test_a_failed_also_trigger_never_reaches_the_visitor(sending):
    sent, reply, _ = sending
    reply["status"] = 500
    await acts.also_trigger(BOT, LIST_HOOKED, {"question": "Prices?", "page": ""})   # no raise

    async def boom(url, body, signature):
        raise RuntimeError("down")
    acts._post = boom
    try:
        await acts.also_trigger(BOT, LIST_HOOKED, {"question": "Prices?", "page": ""})
    finally:
        pass


async def test_an_action_with_no_webhook_triggers_nothing(sending):
    sent, _, _ = sending
    await acts.also_trigger(BOT, LIST, {"question": "Prices?", "page": ""})
    assert sent == []


async def test_a_lead_action_with_a_webhook_asks_for_its_form(answering, monkeypatch):
    monkeypatch.setattr(acts, "live_for", lambda b: asyncio.sleep(0, [LEAD_HOOKED]))
    answering["reply"] = "Happy to call you. [action:1]"
    got = await bots.reply(BOT, ASK)
    assert got["action"] == {"id": LEAD_HOOKED["id"], "kind": "lead", "name": "Call me back"}


async def test_a_lead_action_form_keeps_the_lead_and_sends_it(sending, monkeypatch):
    sent, reply, kept = sending
    monkeypatch.setattr(acts, "live_for", lambda b: asyncio.sleep(0, [LEAD_HOOKED]))
    reply["status"] = 500                     # the lead is kept, so the visitor is still thanked
    said = await acts.send(dict(BOT, collect_leads=False), LEAD_HOOKED["id"], dict(FORM))
    assert "Thanks, Ana!" in said and kept and sent[0][0] == "https://hooks.rosasbakery.com/lead"


def test_a_bare_number_at_the_end_is_read_as_the_mark():
    """Seen live 2026-12-18: the model ended a prices answer with "[1]", so
    the owner's list never showed and the visitor saw a stray "[1]"."""
    text, got = acts.read_mark("You can see all our plans and prices below. [1]", [LIST, HOOK])
    assert got is LIST and text == "You can see all our plans and prices below."
    text, got = acts.read_mark("Send it here [2]\n", [LIST, HOOK])
    assert got is HOOK and text == "Send it here"


def test_a_bare_number_elsewhere_or_past_the_list_is_not_a_mark():
    assert acts.read_mark("Step [1] then step 2.", [LIST]) == ("Step [1] then step 2.", None)
    assert acts.read_mark("See below [3]", [LIST]) == ("See below [3]", None)
    assert acts.read_mark("See below [1]", []) == ("See below [1]", None)
