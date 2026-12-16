"""The owner's preview has its own daily count, against a real database
(site_chatbot._spend_preview, migration 091, 2026-12-15).

Uses db_session_nondestructive: it truncates nothing, and every row here is
made under a synthetic email and deleted in a finally.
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


async def _bot(s, email: str, daily_cap: int) -> str:
    tag = uuid.uuid4().hex[:10]
    row = await s.execute(text(
        "INSERT INTO tasks.site_chatbot (user_email, name, site_url, facts, domains, "
        "daily_cap, public_key, hook_key) VALUES (:e, 'Test', 'https://t.example', 'f', "
        "'{t.example}', :c, :p, :h) RETURNING id::text"),
        {"e": email, "c": daily_cap, "p": "sb_pytest_" + tag, "h": "sbh_pytest_" + tag})
    await s.commit()
    return row.scalar_one()


async def test_previews_and_visitors_count_apart_and_each_stops_at_its_own_limit(
        db_session_nondestructive, monkeypatch):
    s = db_session_nondestructive
    email = f"pytest-preview-{uuid.uuid4().hex[:8]}@example.invalid"
    monkeypatch.setattr(bots, "PREVIEW_CAP", 3)
    try:
        bid = await _bot(s, email, daily_cap=2)
        assert [await bots._spend_preview(bid) for _ in range(4)] == [True, True, True, False]
        # The visitors' day is untouched by three previews.
        assert [await bots._spend_one(bid) for _ in range(3)] == [True, True, False]
        got = (await bots.get(email, bid))
        assert got["answers_today"] == 2
        # Yesterday's previews do not count today.
        await bots._run("UPDATE tasks.site_chatbot SET preview_day = current_date - 1 "
                        "WHERE id = :i", {"i": bid})
        assert await bots._spend_preview(bid) is True
        row = await bots._run("SELECT preview_answers FROM tasks.site_chatbot WHERE id = :i",
                              {"i": bid})
        assert row[0]["preview_answers"] == 1
    finally:
        await s.execute(text("DELETE FROM tasks.site_chatbot WHERE user_email = :e"), {"e": email})
        await s.commit()
