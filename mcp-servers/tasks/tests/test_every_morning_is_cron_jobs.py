"""A job that runs "each morning" is the platform's Cron Jobs, not n8n or
Zapier (2026-11-30).

Live 2026-11-27, replayed 2026-11-30: "Make me a new agent called Robin that
reads my calendar each morning ..." picked calendar 0.96, AI Agents 0.91 and
n8n 0.91, and the tool pick chose agent_builder and calendar but not
schedules. Only a schedules pick counted as "on a timer", so the answer
ended "To do it automatically, pick one: n8n, Zapier or Automations" with
Connect n8n and Connect Zapier buttons. Cron Jobs needs nothing connected.
"every morning at 7am summarise my unread email" already picked schedules
and was right; the words now count as well.
"""
import pytest

import app_triage

ROBIN = ("Make me a new agent called Robin that reads my calendar each "
         "morning and tells me what my day looks like in three short lines")
HAVE = {"gmail", "calendar", "gdrive"}
TOOLS = ["agent_builder", "calendar", "server:mcp-proxy"]
PICKS = [("calendar", 0.96), ("ai_agents", 0.91), ("n8n", 0.91)]


@pytest.mark.parametrize("text", [
    "each morning tell me my day", "every day at 8am", "Every Monday",
    "every weekday at 9", "every 2 hours check it", "every 7am",
    "send it daily at 6pm", "each week summarise", "every evening",
])
def test_a_repeating_time_is_a_timer(text):
    assert app_triage.on_a_timer(text)


@pytest.mark.parametrize("text", [
    "every time someone fills in my form", "run my weekly review",
    "what is on my calendar this morning", "my daily standup notes",
    "each one of them", "",
])
def test_other_words_are_not(text):
    assert not app_triage.on_a_timer(text)


def test_each_morning_offers_cron_jobs_not_n8n_or_zapier():
    p = app_triage.plan(PICKS, HAVE, TOOLS, text=ROBIN)
    assert not [a for a in p["apps"] if a["id"] in ("n8n", "zapier")]
    assert p["choice"] == []
    assert "cron_jobs" in [x["id"] for x in p["platform"]]
    shown = app_triage.with_buttons("Here's the draft.", p)
    assert "Open Cron Jobs" in shown
    assert "Connect n8n" not in shown and "Connect Zapier" not in shown
    assert "pick one" not in shown


def test_n8n_named_is_still_their_pick():
    p = app_triage.plan(PICKS, HAVE, TOOLS, text=ROBIN + ", use n8n")
    assert "n8n" in [a["id"] for a in p["apps"]]


def test_without_a_time_the_choice_stays():
    text = "whenever someone fills in my contact form, add them to a list"
    p = app_triage.plan([("n8n", 0.95), ("airtable", 0.93)], HAVE,
                        ["server:mcp-proxy"], text=text)
    assert "n8n" in p["choice"]
    assert "cron_jobs" not in [x["id"] for x in p["platform"]]


def test_cron_jobs_is_not_added_when_nothing_was_dropped():
    # A timed job with no n8n or Zapier picked changes nothing it did not
    # change before.
    p = app_triage.plan([("gmail", 0.95)], HAVE, ["gmail", "schedules"],
                        text="every morning at 7am summarise my email")
    assert "cron_jobs" not in [x["id"] for x in p["platform"]]
