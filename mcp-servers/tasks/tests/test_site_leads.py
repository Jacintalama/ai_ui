"""Website chatbot phase 2: visitor chats and leads (2026-12-15, site_leads.py).

A visitor's details are personal data. What has to hold: only the form takes
them (the model is told never to ask), only the owner of THAT chatbot reads
them, the owner's Discord line carries none of them, a spreadsheet cannot
run what a visitor typed, chats go after 30 days, and the visitor's answer
never waits on, or fails because of, any of it.
"""
import asyncio
import json
import pathlib
from datetime import date, datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import events_out
import routes_site_chatbot
import site_chatbot as bots
import site_leads

@pytest.fixture(autouse=True)
def _no_actions(monkeypatch):
    """reply() reads the chatbot's actions and agent; these tests have neither."""
    async def none(bot):
        return [], None
    monkeypatch.setattr(bots, "_actions_and_voice", none)


BOT = {"id": "6f1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "name": "Rosa's Bakery",
       "site_url": "https://rosasbakery.com", "facts": "Hours\nMon to Sat 7am to 3pm",
       "greeting": "Hi!", "colour": "#0e7490",
       "domains": ["rosasbakery.com", "www.rosasbakery.com"], "daily_cap": 200,
       "enabled": True, "public_key": "sb_abc", "hook_key": "sbh_secret",
       "answers_today": 0, "user_email": "owner@example.com",
       "keep_chats": True, "collect_leads": True, "new_leads": 0}
KEY = "Q2hhdElkRm9yVGFiMTIzNDU2"
CHAT = "11111111-2222-4333-8444-555555555555"
LEAD = "99999999-8888-4777-8666-555555555555"
GOOD = {"name": "Ana Cruz", "email": "Ana@Example.com", "phone": "", "message": "Do you cater?"}


class FakeDB:
    """Records every statement; answers from a queue, else no rows."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], list(answers or [])

    async def __call__(self, sql, params):
        self.calls.append((sql, dict(params)))
        return self.answers.pop(0) if self.answers else []


# ---------------------------------------------------------------- checking a lead

def test_a_lead_needs_a_name_and_a_way_to_reach_them():
    assert site_leads.clean_lead(GOOD) == {"name": "Ana Cruz", "email": "ana@example.com",
                                           "phone": "", "message": "Do you cater?"}
    assert site_leads.clean_lead({"name": "Ana", "phone": "+63 917 555 0101"})["phone"] == "+63 917 555 0101"
    for body, says in [({"email": "a@b.co"}, "name"),
                       ({"name": "Ana"}, "email or a phone"),
                       ({"name": "Ana", "email": "not-an-email"}, "email"),
                       ({"name": "Ana", "email": "a@b.co<script>"}, "email"),
                       ({"name": "Ana", "phone": "call me maybe"}, "phone"),
                       ({"name": "Ana", "phone": "12-34"}, "phone"),
                       ({"name": "A" * 101, "email": "a@b.co"}, "name"),
                       ({"name": "Ana", "email": "a@b.co", "message": "x" * 1001}, "1000")]:
        with pytest.raises(site_leads.Invalid, match=says):
            site_leads.clean_lead(body)


def test_control_characters_do_not_survive():
    got = site_leads.clean_lead({"name": "Ana\x00\x1b[31m  Cruz", "email": "a@b.co",
                                 "message": "line one\nline\x07 two"})
    assert got["name"] == "Ana [31m Cruz" and "\x00" not in got["name"]
    assert got["message"] == "line one\nline  two"


def test_the_hidden_field_marks_a_script():
    assert site_leads.is_bot({"company_site": "http://spam.example"})
    assert not site_leads.is_bot({"company_site": ""}) and not site_leads.is_bot(GOOD)


@pytest.mark.parametrize("url, kept", [
    ("https://rosasbakery.com/menu?session=abc#top", "https://rosasbakery.com/menu"),
    ("https://www.rosasbakery.com", "https://www.rosasbakery.com/"),
    ("https://copycat.com/menu", ""),
    ("javascript:alert(1)", ""),
    (None, ""),
    ("https://rosasbakery.com/" + "a" * 3000, ""),
])
def test_the_page_is_kept_only_on_the_owners_site_and_without_its_query(url, kept):
    assert site_leads.clean_page(url, BOT["domains"]) == kept


def test_a_visitor_key_is_a_random_id_or_nothing():
    assert site_leads.visitor_key(KEY) == KEY
    for bad in ("short", "has spaces in it here!!", "x" * 65, None, 12345678901234567):
        assert site_leads.visitor_key(bad) is None


def test_a_spreadsheet_cannot_run_what_a_visitor_typed():
    out = site_leads.leads_csv([
        {"created_at": datetime(2026, 12, 15, 9, 30, tzinfo=timezone.utc), "status": "new",
         "name": "=HYPERLINK(\"http://evil\",\"x\")", "email": "a@b.co", "phone": "+639175550101",
         "message": "@SUM(1)", "page": "https://rosasbakery.com/"}])
    lines = out.splitlines()
    assert lines[0] == "When,Status,Name,Email,Phone,Message,Page"
    assert "'=HYPERLINK" in lines[1] and "'@SUM(1)" in lines[1] and "'+639175550101" in lines[1]
    assert "2026-12-15T09:30+00:00" in lines[1]


def test_the_chart_has_thirty_days_with_the_empty_ones_as_zero():
    days = site_leads.thirty_days([{"day": date(2026, 12, 14), "answers": 5, "chats": 2,
                                    "leads": 1, "unsure": 1}], date(2026, 12, 15))
    assert len(days) == 30 and days[0]["day"] == "2026-11-16" and days[-1]["day"] == "2026-12-15"
    assert days[-2] == {"day": "2026-12-14", "answers": 5, "chats": 2, "leads": 1, "unsure": 1}
    assert days[-1]["answers"] == 0


def test_the_thanks_names_the_business_and_the_first_name_only():
    assert site_leads.thanks("Rosa's Bakery", "Ana Cruz") == \
        "Thanks, Ana! Rosa's Bakery has your details and will get back to you."


# ---------------------------------------------------------------- what the model is told

def test_the_model_is_told_never_to_ask_for_details_itself():
    p = bots.answer_prompt(BOT)
    assert "Never ask for the visitor's name, email or phone" in p
    assert "[unsure]" in p and "[contact]" in p
    off = bots.answer_prompt(dict(BOT, collect_leads=False))
    assert "leave their details" not in off and "[unsure]" in off


def test_the_marks_are_cut_before_anyone_sees_them():
    assert bots.read_marks("<think>hm</think>I am not sure about that. [unsure]") == \
        ("I am not sure about that.", True, False)
    assert bots.read_marks("You can leave your details here. [CONTACT]") == \
        ("You can leave your details here.", False, True)
    assert bots.read_marks("We open at 7am.") == ("We open at 7am.", False, False)


@pytest.mark.parametrize("q, yes", [
    ("Can you call me tomorrow?", True), ("please get back to me", True),
    ("I'd like a free quote for a wedding cake", True), ("can I talk to a person", True),
    ("When do you open?", False), ("Do you deliver?", False), ("What's your phone number?", False),
])
def test_a_visitor_asking_to_be_contacted_is_heard_even_if_the_model_forgets(q, yes):
    assert bots.wants_contact(q) is yes


def _answering(monkeypatch, reply="We open at 7am.", spent=True):
    kept = []
    monkeypatch.setattr(bots, "_spend_one", lambda i: asyncio.sleep(0, spent))
    monkeypatch.setattr(bots, "_token_for", lambda e: asyncio.sleep(0, "tok"))
    monkeypatch.setattr(bots, "_complete", lambda *a: asyncio.sleep(0, reply))

    async def record(*a):
        kept.append(a)
    monkeypatch.setattr(bots, "_record", record)
    return kept


async def test_an_unsure_answer_offers_the_form_and_is_kept_as_unsure(monkeypatch):
    kept = _answering(monkeypatch, "I'm not sure. You can leave your details here. [unsure]")
    got = await bots.reply(BOT, [{"role": "user", "content": "Do you make vegan cakes?"}], KEY,
                           "https://rosasbakery.com/menu")
    assert got == {"answer": "I'm not sure. You can leave your details here.", "offer_contact": True}
    assert kept == [(BOT["id"], KEY, "Do you make vegan cakes?",
                     "I'm not sure. You can leave your details here.", True,
                     "https://rosasbakery.com/menu")]


async def test_a_plain_answer_offers_nothing(monkeypatch):
    _answering(monkeypatch)
    got = await bots.reply(BOT, [{"role": "user", "content": "When do you open?"}], KEY)
    assert got == {"answer": "We open at 7am.", "offer_contact": False}


async def test_with_the_form_off_nothing_is_offered(monkeypatch):
    _answering(monkeypatch, "Not sure. [unsure]")
    got = await bots.reply(dict(BOT, collect_leads=False),
                           [{"role": "user", "content": "call me"}], KEY)
    assert got["offer_contact"] is False


async def test_a_resting_chat_still_offers_the_form_and_keeps_nothing(monkeypatch):
    kept = _answering(monkeypatch, spent=False)
    got = await bots.reply(BOT, [{"role": "user", "content": "hi"}], KEY)
    assert got == {"answer": bots.RESTING, "offer_contact": True} and kept == []


async def test_nothing_is_kept_without_a_tab_id_or_with_keeping_off(monkeypatch):
    kept = _answering(monkeypatch)
    await bots.reply(BOT, [{"role": "user", "content": "hi"}])            # preview, webhook
    await bots.reply(dict(BOT, keep_chats=False), [{"role": "user", "content": "hi"}], KEY)
    assert kept == []


async def test_a_chat_that_cannot_be_kept_still_gets_its_answer(monkeypatch):
    _answering(monkeypatch)

    async def boom(*a):
        raise RuntimeError("db down")
    monkeypatch.setattr(bots, "_record", boom)
    got = await bots.reply(BOT, [{"role": "user", "content": "hours?"}], KEY)
    assert got["answer"] == "We open at 7am."


async def test_what_is_kept_is_what_the_server_answered_not_the_visitors_copy(monkeypatch):
    db = FakeDB([[{"fresh": True}]])
    monkeypatch.setattr(bots, "_run", db)
    await site_leads.record_turn(BOT["id"], KEY, "hours?", "7am.", False, "")
    sql, params = db.calls[0]
    turn = json.loads(params["m"])
    assert [(t["role"], t["content"]) for t in turn] == [("user", "hours?"), ("assistant", "7am.")]
    assert "ON CONFLICT (bot_id, visitor_key)" in sql and "jsonb_array_length" in sql
    assert params["most"] == site_leads.MAX_KEPT
    # A fresh chat is counted on the day's row.
    assert "site_chatbot_day" in db.calls[1][0] and db.calls[1][1]["chats"] == 1


async def test_a_made_up_tab_id_keeps_nothing(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(bots, "_run", db)
    await site_leads.record_turn(BOT["id"], "../../etc", "q", "a", False, "")
    assert db.calls == []


# ---------------------------------------------------------------- taking a lead

@pytest.fixture
def told(monkeypatch):
    got = []

    async def tell(bot, lead):
        got.append((bot, lead))
    monkeypatch.setattr(site_leads, "_tell", tell)
    return got


async def test_a_lead_is_kept_and_the_owner_is_told(monkeypatch, told):
    db = FakeDB([[{"n": 0, "same": 0}], [{"id": CHAT}], [{"id": LEAD}]])
    monkeypatch.setattr(bots, "_run", db)
    said = await site_leads.take_lead(BOT, dict(GOOD, chat=KEY, page="https://rosasbakery.com/x?t=1"))
    await asyncio.sleep(0)
    assert said == "Thanks, Ana! Rosa's Bakery has your details and will get back to you."
    insert = next(p for s, p in db.calls if s.startswith("INSERT INTO tasks.site_chatbot_lead"))
    assert insert["c"] == CHAT and insert["e"] == "ana@example.com" and insert["pg"] == "https://rosasbakery.com/x"
    assert told and told[0][1]["name"] == "Ana Cruz" and told[0][1]["id"] == LEAD


async def test_a_script_filling_the_hidden_field_is_thanked_and_nothing_is_kept(monkeypatch, told):
    db = FakeDB()
    monkeypatch.setattr(bots, "_run", db)
    assert (await site_leads.take_lead(BOT, dict(GOOD, company_site="x"))).startswith("Thanks!")
    assert db.calls == [] and told == []


async def test_the_same_person_twice_is_one_lead(monkeypatch, told):
    db = FakeDB([[{"n": 3, "same": 1}]])
    monkeypatch.setattr(bots, "_run", db)
    assert (await site_leads.take_lead(BOT, GOOD)).startswith("Thanks, Ana")
    assert len(db.calls) == 1 and told == []


async def test_past_the_days_leads_the_visitor_is_sent_to_the_contact_details(monkeypatch, told):
    monkeypatch.setattr(bots, "_run", FakeDB([[{"n": site_leads.LEADS_PER_DAY, "same": 0}]]))
    with pytest.raises(site_leads.Invalid, match="contact details"):
        await site_leads.take_lead(BOT, GOOD)
    assert told == []


async def test_with_the_form_off_no_lead_is_taken(monkeypatch, told):
    db = FakeDB()
    monkeypatch.setattr(bots, "_run", db)
    with pytest.raises(site_leads.Invalid):
        await site_leads.take_lead(dict(BOT, collect_leads=False), GOOD)
    assert db.calls == []


async def test_the_owners_hook_gets_the_details_and_discord_gets_none(monkeypatch):
    import automation_runner
    import scheduler
    emitted, posted = [], []
    monkeypatch.setattr(events_out, "emit", lambda *a: emitted.append(a))
    monkeypatch.setattr(automation_runner, "_discord_thread_seam", lambda e: asyncio.sleep(0, "thread-1"))

    async def deliver(*a, **k):
        posted.append(a)
    monkeypatch.setattr(scheduler, "_deliver_result", deliver)
    lead = dict(site_leads.clean_lead(dict(GOOD, phone="+639175550101")), id=LEAD, page="")
    await site_leads._tell_owner(BOT, lead)
    email, event, data = emitted[0]
    assert (email, event) == ("owner@example.com", "sitebot.lead")
    assert data["email"] == "ana@example.com" and data["name"] == "Ana Cruz"
    line = posted[0][4]
    assert "New lead" in line and "Rosa's Bakery" in line
    for private in ("Ana", "ana@example.com", "917", "cater"):
        assert private not in line


def test_the_lead_event_is_one_a_hook_can_ask_for():
    assert "sitebot.lead" in events_out.EVENTS
    assert events_out.clean_events(["sitebot.lead"]) == ["sitebot.lead"]


# ---------------------------------------------------------------- only the owner reads them

@pytest.mark.parametrize("call", [
    lambda: site_leads.chats("owner@example.com", BOT["id"]),
    lambda: site_leads.chat("owner@example.com", BOT["id"], CHAT),
    lambda: site_leads.delete_chats("owner@example.com", BOT["id"]),
    lambda: site_leads.delete_chats("owner@example.com", BOT["id"], CHAT),
    lambda: site_leads.leads("owner@example.com", BOT["id"]),
    lambda: site_leads.mark_lead("owner@example.com", BOT["id"], LEAD, "done"),
    lambda: site_leads.delete_lead("owner@example.com", BOT["id"], LEAD),
    lambda: site_leads.activity("owner@example.com", BOT["id"]),
])
async def test_every_owner_read_and_change_is_scoped_to_their_own_chatbot(monkeypatch, call):
    db = FakeDB()
    monkeypatch.setattr(bots, "_run", db)
    await call()
    assert db.calls
    for sql, params in db.calls:
        assert "b.user_email = :e" in sql and params["e"] == "owner@example.com", sql
        assert "x.bot_id = CAST(:i AS UUID)" in sql


async def test_a_bad_id_reads_nothing_and_touches_nothing(monkeypatch):
    db = FakeDB()
    monkeypatch.setattr(bots, "_run", db)
    assert await site_leads.chats("o@example.com", "1 OR 1=1") == []
    assert await site_leads.chat("o@example.com", BOT["id"], "nope") is None
    assert await site_leads.mark_lead("o@example.com", BOT["id"], LEAD, "deleted") is False
    assert db.calls == []


async def test_old_chats_go_and_leads_stay(monkeypatch):
    db = FakeDB([[{"id": "a"}, {"id": "b"}]])
    monkeypatch.setattr(bots, "_run", db)
    assert await site_leads.sweep_once() == 2
    assert all("site_chatbot_lead" not in sql for sql, _ in db.calls)
    assert db.calls[0][1]["d"] == site_leads.CHAT_DAYS == 30


def test_the_tables_cascade_from_the_chatbot_and_rerun_safely():
    here = pathlib.Path(__file__).parents[1] / "migrations"
    sql = (here / "090_site_chatbot_leads.sql").read_text(encoding="utf8")
    assert sql.count("REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE") == 3
    assert "REFERENCES tasks.site_chatbot_chat (id) ON DELETE SET NULL" in sql
    assert "CREATE TABLE IF NOT EXISTS" in sql and "ADD COLUMN IF NOT EXISTS" in sql
    assert "CREATE TABLE tasks" not in sql
    assert (here / "rollbacks" / "090_site_chatbot_leads.down.sql").exists()


# ---------------------------------------------------------------- the routes

@pytest.fixture
def client(monkeypatch):
    rows = {"sb_abc": dict(BOT), "sb_quiet": dict(BOT, keep_chats=False, collect_leads=False)}
    monkeypatch.setattr(bots, "by_public_key", lambda k: asyncio.sleep(0, rows.get(k)))
    monkeypatch.setattr(bots, "get", lambda e, i: asyncio.sleep(
        0, dict(BOT) if e == "owner@example.com" and i == BOT["id"] else None))
    app = FastAPI()
    app.include_router(routes_site_chatbot.router, prefix="/api/tasks")
    return TestClient(app)


SITE = {"Origin": "https://rosasbakery.com"}
OWNER = {"X-User-Email": "owner@example.com"}


def test_the_ask_passes_the_tab_id_and_the_cleaned_page(client, monkeypatch):
    seen = []

    async def reply(bot, messages, key=None, page="", **kw):
        seen.append((key, page))
        return {"answer": "7am.", "offer_contact": False}
    monkeypatch.setattr(bots, "reply", reply)
    client.post("/api/tasks/sitebot/sb_abc/ask", headers=SITE, json={
        "messages": [{"role": "user", "content": "hours?"}], "chat": KEY,
        "page": "https://rosasbakery.com/menu?token=secret"})
    client.post("/api/tasks/sitebot/sb_abc/ask", headers=SITE, json={
        "messages": [{"role": "user", "content": "hours?"}], "chat": "bad id", "page": "https://copycat.com/"})
    assert seen == [(KEY, "https://rosasbakery.com/menu"), (None, "")]


def test_a_visitor_leaves_a_lead_from_the_owners_site(client, monkeypatch):
    got = []

    async def take(bot, body):
        got.append(body)
        return "Thanks, Ana!"
    monkeypatch.setattr(site_leads, "take_lead", take)
    r = client.post("/api/tasks/sitebot/sb_abc/lead", headers=SITE, json=dict(GOOD, chat=KEY))
    assert r.status_code == 200 and r.json() == {"thanks": "Thanks, Ana!"}
    assert r.headers["access-control-allow-origin"] == "https://rosasbakery.com"
    assert got[0]["chat"] == KEY


def test_a_lead_from_anywhere_else_reads_as_not_found(client, monkeypatch):
    monkeypatch.setattr(site_leads, "take_lead", lambda *a: pytest.fail("must not be called"))
    for key, headers in [("sb_abc", {"Origin": "https://copycat.com"}), ("sb_abc", {}),
                         ("sb_nope", SITE)]:
        r = client.post(f"/api/tasks/sitebot/{key}/lead", headers=headers, json=GOOD)
        assert r.status_code == 404 and "access-control-allow-origin" not in r.headers
    ok = client.options("/api/tasks/sitebot/sb_abc/lead", headers=dict(SITE, **{"Access-Control-Request-Method": "POST"}))
    assert ok.status_code == 204


def test_a_bad_lead_tells_the_visitor_why_and_the_browser_can_read_it(client, monkeypatch):
    monkeypatch.setattr(bots, "_run", FakeDB())
    r = client.post("/api/tasks/sitebot/sb_abc/lead", headers=SITE, json={"name": "Ana"})
    assert r.status_code == 400 and "email or a phone" in r.json()["detail"]
    assert r.headers["access-control-allow-origin"] == "https://rosasbakery.com"


def test_the_bubble_is_told_about_the_form_and_the_shared_line(client):
    on = client.get("/api/tasks/sitebot/sb_abc/config", headers=SITE).json()
    assert on["leads"] is True and on["notice"] == "This chat is shared with Rosa's Bakery."
    off = client.get("/api/tasks/sitebot/sb_quiet/config", headers=SITE).json()
    assert off["leads"] is False and off["notice"] == ""


def test_the_preview_form_is_checked_but_never_kept(client, monkeypatch):
    monkeypatch.setattr(site_leads, "take_lead", lambda *a: pytest.fail("the preview keeps nothing"))
    r = client.post(f"/api/tasks/sitebots/{BOT['id']}/lead/try", headers=OWNER, json=GOOD)
    assert r.status_code == 200 and "nothing was kept" in r.json()["thanks"]
    bad = client.post(f"/api/tasks/sitebots/{BOT['id']}/lead/try", headers=OWNER, json={"name": "Ana"})
    assert bad.status_code == 400


def test_what_visitors_left_needs_the_signed_in_owner(client):
    base = f"/api/tasks/sitebots/{BOT['id']}"
    for path in ("/chats", "/leads", "/leads.csv", "/activity", f"/chats/{CHAT}"):
        assert client.get(base + path).status_code == 401
        assert client.get(base + path, headers={"X-User-Email": "someone@else.com"}).status_code == 404


def test_the_csv_downloads_as_a_file(client, monkeypatch):
    monkeypatch.setattr(site_leads, "leads", lambda *a: asyncio.sleep(0, [
        {"created_at": datetime(2026, 12, 15, tzinfo=timezone.utc), "status": "new", "name": "Ana",
         "email": "a@b.co", "phone": "", "message": "", "page": ""}]))
    r = client.get(f"/api/tasks/sitebots/{BOT['id']}/leads.csv", headers=OWNER)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"] == 'attachment; filename="rosa-s-bakery-leads.csv"'
    assert r.headers["cache-control"] == "no-store" and "Ana" in r.text


def test_a_lead_is_only_new_or_done(client, monkeypatch):
    monkeypatch.setattr(site_leads, "mark_lead", lambda *a: asyncio.sleep(0, True))
    r = client.patch(f"/api/tasks/sitebots/{BOT['id']}/leads/{LEAD}", headers=OWNER, json={"status": "spam"})
    assert r.status_code == 400
    ok = client.patch(f"/api/tasks/sitebots/{BOT['id']}/leads/{LEAD}", headers=OWNER, json={"status": "done"})
    assert ok.json() == {"id": LEAD, "status": "done"}


def test_the_owner_turns_the_form_and_keeping_on_and_off():
    import inspect
    src = inspect.getsource(bots.update)
    assert '"keep_chats", "collect_leads"' in src
