"""One visitor's hourly limit, against a real database
(site_chatbot._spend_visitor, migration 088, 2026-12-15).

Uses db_session_nondestructive: it truncates nothing, and every row here is
made under a synthetic email and deleted in a finally (the visitor counts go
with the chatbot, ON DELETE CASCADE).
"""
import os
import uuid

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.skipif(
    "test" not in os.environ.get("DATABASE_URL", "")
    and not os.environ.get("AIUI_CONTAINER_DB"),
    reason="needs a real database; run inside the tasks container",
)

import site_chatbot as bots


async def _bot(s, email: str) -> str:
    tag = uuid.uuid4().hex[:10]
    row = await s.execute(text(
        "INSERT INTO tasks.site_chatbot (user_email, name, site_url, facts, domains, "
        "public_key, hook_key) VALUES (:e, 'Test', 'https://t.example', 'f', "
        "'{t.example}', :p, :h) RETURNING id::text"),
        {"e": email, "p": "sb_pytest_" + tag, "h": "sbh_pytest_" + tag})
    await s.commit()
    return row.scalar_one()


async def test_each_visitor_stops_at_their_own_hourly_limit_and_a_new_hour_resets(
        db_session_nondestructive, monkeypatch):
    s = db_session_nondestructive
    email = f"pytest-visitor-{uuid.uuid4().hex[:8]}@example.invalid"
    monkeypatch.setattr(bots, "VISITOR_HOURLY", 3)
    monkeypatch.setattr(bots.random, "random", lambda: 1.0)   # no clean-up in this part
    try:
        bid = await _bot(s, email)
        a = bots.visitor_key(bid, "203.0.113.7")
        b = bots.visitor_key(bid, "198.51.100.9")
        assert [await bots._spend_visitor(bid, a) for _ in range(4)] == [True, True, True, False]
        # Somebody else on the same chatbot still has their own three.
        assert [await bots._spend_visitor(bid, b) for _ in range(4)] == [True, True, True, False]
        # Last hour's count does not hold the visitor back now.
        await bots._run("UPDATE tasks.site_chatbot_visitor SET hour = hour - interval '1 hour' "
                        "WHERE bot_id = CAST(:i AS uuid) AND visitor = :v", {"i": bid, "v": a})
        assert await bots._spend_visitor(bid, a) is True
        # The address itself is never stored.
        rows = await bots._run("SELECT visitor FROM tasks.site_chatbot_visitor "
                               "WHERE bot_id = CAST(:i AS uuid)", {"i": bid})
        assert rows and all("203.0.113.7" not in r["visitor"] for r in rows)
        # Counts older than a day are cleared as new ones are written.
        await bots._run("UPDATE tasks.site_chatbot_visitor SET hour = hour - interval '2 days' "
                        "WHERE bot_id = CAST(:i AS uuid) AND visitor = :v", {"i": bid, "v": b})
        monkeypatch.setattr(bots.random, "random", lambda: 0.0)
        assert await bots._spend_visitor(bid, a) is True
        left = await bots._run("SELECT count(*) AS n FROM tasks.site_chatbot_visitor "
                               "WHERE bot_id = CAST(:i AS uuid) AND visitor = :v", {"i": bid, "v": b})
        assert left[0]["n"] == 0
    finally:
        await s.execute(text("DELETE FROM tasks.site_chatbot WHERE user_email = :e"), {"e": email})
        await s.commit()
    left = await bots._run("SELECT count(*) AS n FROM tasks.site_chatbot_visitor "
                           "WHERE bot_id = CAST(:i AS uuid)", {"i": bid})
    assert left[0]["n"] == 0   # gone with the chatbot
