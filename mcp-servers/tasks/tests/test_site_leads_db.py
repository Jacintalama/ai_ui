"""Website chatbot leads against a real Postgres (the database tier).

The unit tests fake the database, so this is where the SQL itself is
checked: the cap with the day's count in one statement, a chat kept as one
row however many turns, a lead tied to its chat, another person's chatbot
read as nothing, the 30-day sweep keeping leads, and the cascade. Every row
belongs to a chatbot made here with a unique owner, deleted at the end.
"""
import asyncio
import os
import uuid

import pytest

import site_chatbot as bots
import site_leads

# The unit job runs with no database; the other *_db.py files are left out
# of it in ci.yml, this one skips itself instead.
pytestmark = pytest.mark.skipif(
    os.environ.get("AIUI_SKIP_DB") == "1",
    reason="AIUI_SKIP_DB=1: the database tier is not run here")

KEY = "dGVzdC10YWItaWQtZm9yLWxlYWRz"


async def _make_bot(email: str) -> dict:
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot (user_email, name, site_url, facts, domains, daily_cap, "
        "enabled, public_key, hook_key) VALUES (:e, 'Leads Test Bakery', 'https://leads-test.example', "
        "'Hours: 7am', :d, 3, true, :p, :h) RETURNING id::text AS id",
        {"e": email, "d": ["leads-test.example"], "p": "sb_t" + uuid.uuid4().hex,
         "h": "sbh_t" + uuid.uuid4().hex})
    return dict(await bots.get(email, rows[0]["id"]), user_email=email)


async def test_chats_and_leads_round_trip(db_session_nondestructive, monkeypatch):
    owner = f"sitebot-leads-{uuid.uuid4().hex}@test.example"
    stranger = f"sitebot-stranger-{uuid.uuid4().hex}@test.example"
    told = []

    async def tell(bot, lead):
        told.append(lead)
    monkeypatch.setattr(site_leads, "_tell", tell)
    bot = await _make_bot(owner)
    try:
        assert bot["keep_chats"] is True and bot["collect_leads"] is True and bot["new_leads"] == 0

        # The cap is 3: three answers spend, the fourth does not, and the
        # day's row counted exactly the three.
        assert [await bots._spend_one(bot["id"]) for _ in range(4)] == [True, True, True, False]

        await site_leads.record_turn(bot["id"], KEY, "Do you make vegan cakes?", "Not sure.", True,
                                     "https://leads-test.example/menu")
        await site_leads.record_turn(bot["id"], KEY, "Gluten free?", "Yes.", False, "")
        chats = await site_leads.chats(owner, bot["id"])
        assert len(chats) == 1 and chats[0]["turns"] == 2 and chats[0]["unsure"] == 1
        assert chats[0]["first"] == "Do you make vegan cakes?" and chats[0]["has_lead"] is False
        one = await site_leads.chat(owner, bot["id"], chats[0]["id"])
        assert [m["role"] for m in one["messages"]] == ["user", "assistant", "user", "assistant"]
        assert one["messages"][1]["unsure"] is True

        said = await site_leads.take_lead(bot, {"name": "Ana Cruz", "email": "ana@leads-test.example",
                                                "message": "Vegan cake for 20?", "chat": KEY,
                                                "page": "https://leads-test.example/menu?x=1"})
        await asyncio.sleep(0)
        assert said.startswith("Thanks, Ana!") and len(told) == 1
        # The same person again is the same lead.
        await site_leads.take_lead(bot, {"name": "Ana Cruz", "email": "ANA@leads-test.example"})
        leads = await site_leads.leads(owner, bot["id"])
        assert len(leads) == 1 and leads[0]["chat_id"] == chats[0]["id"]
        assert leads[0]["page"] == "https://leads-test.example/menu"
        assert (await bots.get(owner, bot["id"]))["new_leads"] == 1
        assert (await site_leads.chats(owner, bot["id"]))[0]["has_lead"] is True

        act = await site_leads.activity(owner, bot["id"])
        today = act["days"][-1]
        assert (today["answers"], today["chats"], today["leads"], today["unsure"]) == (3, 1, 1, 1)
        assert act["unsure"][0]["question"] == "Do you make vegan cakes?"

        # Someone else reads nothing and changes nothing.
        assert await site_leads.chats(stranger, bot["id"]) == []
        assert await site_leads.chat(stranger, bot["id"], chats[0]["id"]) is None
        assert await site_leads.leads(stranger, bot["id"]) == []
        assert await site_leads.mark_lead(stranger, bot["id"], leads[0]["id"], "done") is False
        assert await site_leads.delete_lead(stranger, bot["id"], leads[0]["id"]) is False
        assert await site_leads.delete_chats(stranger, bot["id"]) == 0

        assert await site_leads.mark_lead(owner, bot["id"], leads[0]["id"], "done") is True
        assert await site_leads.leads(owner, bot["id"], only_new=True) == []

        # Past 30 days the chat goes and the lead stays, without its chat.
        await bots._run("UPDATE tasks.site_chatbot_chat SET updated_at = now() - interval '31 days' "
                        "WHERE bot_id = CAST(:b AS UUID)", {"b": bot["id"]})
        assert await site_leads.sweep_once() >= 1
        assert await site_leads.chats(owner, bot["id"]) == []
        kept = await site_leads.leads(owner, bot["id"])
        assert len(kept) == 1 and kept[0]["chat_id"] is None
    finally:
        assert await bots.delete(owner, bot["id"])
    # Deleting the chatbot took its leads and day rows with it.
    left = await bots._run("SELECT (SELECT count(*) FROM tasks.site_chatbot_lead WHERE bot_id = CAST(:b AS UUID)) "
                           "+ (SELECT count(*) FROM tasks.site_chatbot_day WHERE bot_id = CAST(:b AS UUID)) AS n",
                           {"b": bot["id"]})
    assert left[0]["n"] == 0
