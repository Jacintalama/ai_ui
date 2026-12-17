"""An action that uses one of the owner's apps, against a real Postgres
(the database tier, 2026-12-17): the row keeps its app, tool and where it
goes, an edit can change only where it goes, and the run counter stops at
TOOL_RUNS_PER_DAY. Every row belongs to a chatbot made here, deleted at the end.
"""
import os
import uuid

import pytest

import site_actions as acts
import site_chatbot as bots

pytestmark = pytest.mark.skipif(
    os.environ.get("AIUI_SKIP_DB") == "1",
    reason="AIUI_SKIP_DB=1: the database tier is not run here")


async def test_a_tool_action_round_trip(db_session_nondestructive, monkeypatch):
    owner = f"sitebot-tool-{uuid.uuid4().hex}@test.example"
    rows = await bots._run(
        "INSERT INTO tasks.site_chatbot (user_email, name, site_url, facts, domains, daily_cap, "
        "enabled, public_key, hook_key) VALUES (:e, 'Tool Test Bakery', 'https://tool-test.example', "
        "'', :d, 3, true, :p, :h) RETURNING id::text AS id",
        {"e": owner, "d": ["tool-test.example"], "p": "sb_t" + uuid.uuid4().hex,
         "h": "sbh_t" + uuid.uuid4().hex})
    bid = rows[0]["id"]
    try:
        a = await acts.add(owner, bid, {"kind": "tool", "name": "Book a tasting", "use_when": "wants one",
                                        "tool_app": "trello", "tool_name": "create_card",
                                        "tool_fixed": {"list_id": "list-123", "name": "dropped"},
                                        "instruction": "Their name"})
        assert a["kind"] == "tool" and a["tool_app"] == "trello" and a["tool_name"] == "create_card"
        assert a["tool_fixed"] == {"list_id": "list-123"}
        with pytest.raises(acts.Invalid):
            await acts.add(owner, bid, {"kind": "tool", "name": "x", "tool_app": "outlook",
                                        "tool_name": "send_mail"})

        b = await acts.update(owner, bid, a["id"], {"tool_fixed": {"list_id": "list-456"},
                                                    "tool_app": "github", "tool_name": "create_issue"})
        assert b["tool_fixed"] == {"list_id": "list-456"} and b["tool_app"] == "trello"
        live = [x for x in await acts.live_for(bid) if x["id"] == a["id"]]
        assert live and live[0]["tool_fixed"] == {"list_id": "list-456"}

        ran = [await acts._spend_run(a["id"]) for _ in range(acts.TOOL_RUNS_PER_DAY + 1)]
        assert ran.count(True) == acts.TOOL_RUNS_PER_DAY and ran[-1] is False
    finally:
        await bots._run("DELETE FROM tasks.site_chatbot WHERE id = CAST(:b AS UUID) AND user_email = :e",
                        {"b": bid, "e": owner})
