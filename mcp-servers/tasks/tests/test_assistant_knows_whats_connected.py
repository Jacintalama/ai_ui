"""The main chat's assistant is told which apps are connected, every turn
(2026-11-30).

Live 2026-11-27, replayed 2026-11-30: after "use n8n" the answer said "Your
n8n is connected" (and on the 27th "HubSpot and ClickUp are connected").
Only Gmail, Calendar and Drive were. On a follow-up the triage picks no app,
so the brief had no list of apps at all, while the build-a-workflow steps
say "look at n8n in the list of apps". The model had n8n tools, which
everyone has, and old memories of n8n workflows from the 19 Nov tests, and
guessed. Now the brief says what is connected, read from the account, and
nothing when that read fails, because a guess either way is the same lie.
"""
import asyncio

import app_triage
import routes_agent_turn as rt


def test_the_line_names_what_is_connected_and_rules_out_the_rest():
    line = app_triage.connected_line({"gmail", "calendar", "gdrive"})
    assert "Gmail, Google Calendar and Google Drive" in line
    assert "No other app is connected" in line


def test_the_line_says_a_tool_is_not_a_connection():
    """Live 2026-11-30: one answer of two still said "your n8n is connected"
    from the n8n tools everyone has."""
    for have in ({"gmail"}, set()):
        assert "having a tool never means the app is connected" in \
            app_triage.connected_line(have)


def test_the_workflow_skill_does_not_count_tools_as_connected():
    import agent_skills
    body = agent_skills.load_all()["build-a-workflow"]["body"]
    assert "or you\nhave no n8n tools" not in body
    assert "Having\nn8n tools does not count: everyone has them." in body


def test_nothing_connected_is_said_as_nothing():
    line = app_triage.connected_line(set())
    assert "No app is connected" in line


def test_an_unknown_reading_says_nothing():
    assert app_triage.connected_line(None) == ""


def test_an_unknown_provider_keeps_its_id():
    assert "acme" in app_triage.connected_line({"acme"})


class _Body:
    user_email = "owner@example.com"
    chat_id = "chat-1"
    route_only = True
    first_only = False
    agent_id = None

    def __init__(self, text):
        self.messages = [{"role": "user", "content": text}]


def _wire(monkeypatch, connected):
    seen = {}

    async def turn_for(user_email, agent, messages, names=(), roster=(),
                       graph="", now=None, tool_ids=None):
        seen["graph"] = graph
        return {"agent": agent, "answer": "Sure.", "notes": []}

    async def graph_block(_email, _text):
        return "GRAPH"

    async def providers(email, strict=False):
        seen["read"] = seen.get("read", 0) + 1
        if isinstance(connected, Exception):
            raise connected
        return set(connected)

    async def nothing(*a, **k):
        return ""

    monkeypatch.setattr(rt, "_turn_for", turn_for)
    monkeypatch.setattr(rt.agent_graph, "graph_block", graph_block)
    monkeypatch.setattr(rt.agent_progress, "say", lambda line: None)
    monkeypatch.setattr(rt, "_read_skill_pin", nothing)
    import routes_agents
    monkeypatch.setattr(routes_agents, "_connected_providers", providers)
    return seen


def _reply(text, picked, triage=None):
    return asyncio.run(rt._assistant_reply(_Body(text), text, [],
                                           picked=picked, triage=triage))


def test_a_tool_turn_is_told_what_is_connected(monkeypatch):
    seen = _wire(monkeypatch, {"gmail", "calendar", "gdrive"})
    triage = {"picks": [], "connected": set(), "skills": [], "pool": {}}
    assert _reply("use n8n", ["automations"], triage) is not None
    assert "Gmail, Google Calendar and Google Drive" in seen["graph"]
    assert "No other app is connected" in seen["graph"]
    # The triage's empty set was never read (no app picked): not trusted.
    assert seen["read"] == 1


def test_a_reading_the_triage_already_made_is_used(monkeypatch):
    seen = _wire(monkeypatch, {"gmail"})
    triage = {"picks": [("airtable", 0.95)], "connected": {"gmail", "n8n"},
              "skills": [], "pool": {}}
    _reply("save my leads", ["automations"], triage)
    assert "Gmail and n8n" in seen["graph"]
    assert "read" not in seen


def test_a_failed_reading_says_nothing_about_connections(monkeypatch):
    seen = _wire(monkeypatch, RuntimeError("db down"))
    assert _reply("use n8n", ["automations"], None) is not None
    assert "connected in AIUI" not in seen["graph"]
    assert "No app is connected" not in seen["graph"]
