"""Saved webhooks against a real Postgres (the database tier, 2026-12-17).

Checks the SQL the unit tests fake: an action reading its saved webhook's
address and secret through the join, "used by" counts, a stranger reading
nothing, and a delete switching the send actions that used it off. Every row
belongs to a chatbot made here with a unique owner, deleted at the end.
"""
import os
import uuid

import pytest

import site_actions as acts
import site_chatbot as bots
import site_webhooks as hooks

pytestmark = pytest.mark.skipif(
    os.environ.get("AIUI_SKIP_DB") == "1",
    reason="AIUI_SKIP_DB=1: the database tier is not run here")


async def _make_bot(email: str) -> str:
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot (user_email, name, site_url, facts, domains, daily_cap, "
        "enabled, public_key, hook_key) VALUES (:e, 'Hooks Test Bakery', 'https://hooks-test.example', "
        "'', :d, 3, true, :p, :h) RETURNING id::text AS id",
        {"e": email, "d": ["hooks-test.example"], "p": "sb_t" + uuid.uuid4().hex,
         "h": "sbh_t" + uuid.uuid4().hex})
    return rows[0]["id"]


async def test_saved_webhooks_round_trip(db_session_nondestructive, monkeypatch):
    async def problem(url):
        return ""
    monkeypatch.setattr(acts, "_problem", problem)
    owner = f"sitebot-hooks-{uuid.uuid4().hex}@test.example"
    stranger = f"sitebot-hooks-stranger-{uuid.uuid4().hex}@test.example"
    bid = await _make_bot(owner)
    other = await _make_bot(stranger)
    try:
        w = await hooks.add(owner, bid, {"name": "Orders (n8n)", "url": "https://hooks-test.example/o"})
        assert w["secret"].startswith("sbw_") and w["used_by"] == 0
        theirs = await hooks.add(stranger, other, {"name": "x", "url": "https://hooks-test.example/x"})

        send = await acts.add(owner, bid, {"kind": "webhook", "name": "Book", "webhook_id": w["id"]})
        assert send["url"] == "https://hooks-test.example/o" and send["secret"] == w["secret"]
        assert send["webhook_name"] == "Orders (n8n)"
        listed = await acts.add(owner, bid, {"kind": "list", "name": "Prices", "rows": "a",
                                             "webhook_id": w["id"], "instruction": "Be brief"})
        assert listed["instruction"] == "Be brief"
        with pytest.raises(acts.Invalid):
            await acts.add(owner, bid, {"kind": "webhook", "name": "Nope", "webhook_id": theirs["id"]})

        assert [x["used_by"] for x in await hooks.list_for(owner, bid)] == [2]
        assert await hooks.list_for(stranger, bid) == []

        renamed = await hooks.update(owner, bid, w["id"], {"name": "Orders"})
        assert renamed["name"] == "Orders" and renamed["secret"] == w["secret"]
        live = [a for a in await acts.live_for(bid) if a["id"] == send["id"]]
        assert live and live[0]["webhook_name"] == "Orders"

        with pytest.raises(LookupError):
            await hooks.delete(stranger, bid, w["id"])
        assert await hooks.delete(owner, bid, w["id"]) == 2
        after = {a["id"]: a for a in await acts.list_for(owner, bid)}
        assert after[send["id"]]["enabled"] is False and after[send["id"]]["webhook_id"] is None
        assert after[listed["id"]]["enabled"] is True and after[listed["id"]]["webhook_id"] is None
    finally:
        for e, b in ((owner, bid), (stranger, other)):
            await bots._run("DELETE FROM tasks.site_chatbot WHERE id = CAST(:b AS UUID) AND user_email = :e",
                            {"b": b, "e": e})
