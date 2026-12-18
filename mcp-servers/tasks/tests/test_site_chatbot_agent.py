"""A website chatbot looked after by an agent, and the pages it was read from
(2026-12-16, migration 089). The agent's office card shows the site, so the
link must only ever point at one of the owner's OWN agents, and the pages
listed must be on the chatbot's own site.
"""
import pytest

import site_chatbot as bots
import site_reader

ROW = {"id": "6f1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "name": "Rosa",
       "site_url": "https://rosasbakery.com", "facts": "Hours", "greeting": "Hi",
       "colour": "#0e7490", "domains": ["rosasbakery.com"], "daily_cap": 200,
       "enabled": False, "public_key": "sb_a", "hook_key": "sbh_b",
       "answers_today": 0, "agent_id": None, "pages": [], "read_at": None}


@pytest.fixture
def db(monkeypatch):
    calls = []

    async def run(sql, params):
        calls.append((sql, dict(params)))
        if sql.startswith("SELECT 1 AS ok FROM public.model"):
            return [{"ok": 1}] if params["a"] == "agent-mine" else []
        if sql.startswith("SELECT count(*)"):
            return [{"n": 0}]
        if sql.startswith("INSERT"):
            return [{"id": ROW["id"]}]
        if sql.startswith("SELECT"):
            return [dict(ROW)]
        return []
    monkeypatch.setattr(bots, "_run", run)
    return calls


async def test_a_chatbot_can_be_given_to_ones_own_agent(db):
    await bots.update("o@example.com", ROW["id"], {"agent_id": "agent-mine"})
    upd = [p for s, p in db if s.startswith("UPDATE")]
    assert upd and upd[0]["agent"] == "agent-mine"


@pytest.mark.parametrize("other", ["agent-someone-elses", "not-an-agent", "agent-x' OR 1=1"])
async def test_never_to_someone_elses_agent_or_a_made_up_id(db, other):
    with pytest.raises(bots.Refused):
        await bots.update("o@example.com", ROW["id"], {"agent_id": other})
    assert not [s for s, _ in db if s.startswith("UPDATE")]


async def test_an_empty_agent_lets_it_go(db):
    await bots.update("o@example.com", ROW["id"], {"agent_id": ""})
    upd = [p for s, p in db if s.startswith("UPDATE")]
    assert upd and upd[0]["agent"] is None


async def test_the_owner_check_names_the_owner_and_the_agent(db):
    await bots.update("o@example.com", ROW["id"], {"agent_id": "agent-mine"})
    check = [(s, p) for s, p in db if "public.model" in s][0]
    assert "lower(u.email) = lower(:e)" in check[0] and "m.id = :a" in check[0]
    assert check[1] == {"e": "o@example.com", "a": "agent-mine"}


async def test_making_one_for_an_agent_keeps_the_pages_read(db, monkeypatch):
    async def read(url):
        return [site_reader.Page("https://rosasbakery.com/", "Rosa", "x"),
                site_reader.Page("https://rosasbakery.com/hours", "Hours", "y")]

    async def complete(messages, token, timeout):
        return "Hours\nMon to Sat"

    async def token(email):
        return "t"
    monkeypatch.setattr(bots, "_read_site", read)
    monkeypatch.setattr(bots, "_complete", complete)
    monkeypatch.setattr(bots, "_token_for", token)
    bot = await bots.make("o@example.com", "rosasbakery.com", "", "agent-mine")
    ins = [p for s, p in db if s.startswith("INSERT")][0]
    assert ins["a"] == "agent-mine"
    assert ins["pg"] == ["https://rosasbakery.com/", "https://rosasbakery.com/hours"]
    assert bot["pages_read"] == 2


def test_only_pages_on_its_own_site_are_kept():
    got = bots.clean_pages(["https://rosasbakery.com/a", "https://www.rosasbakery.com/b",
                            "https://evil.com/c", "javascript:alert(1)",
                            "https://rosasbakery.com/a", 7, None],
                           "https://rosasbakery.com")
    assert got == ["https://rosasbakery.com/a", "https://www.rosasbakery.com/b"]


async def test_pages_change_only_with_the_facts_they_came_from(db):
    await bots.update("o@example.com", ROW["id"], {"pages": ["https://rosasbakery.com/x"]})
    assert not [s for s, _ in db if s.startswith("UPDATE")]
    await bots.update("o@example.com", ROW["id"],
                      {"facts": "New", "pages": ["https://rosasbakery.com/x"]})
    sql, p = [(s, p) for s, p in db if s.startswith("UPDATE")][0]
    assert "read_at = now()" in sql and p["pages"] == ["https://rosasbakery.com/x"]


async def test_the_list_for_one_agent_is_filtered_in_the_query(db):
    await bots.list_for("o@example.com", "agent-mine")
    sql, p = db[-1]
    assert "AND agent_id = :a" in sql and p == {"e": "o@example.com", "a": "agent-mine"}


# --- the agent's voice (2026-12-18) ------------------------------------------------
# Open WebUI keeps public.model.params as TEXT: `params->>'system'` raised on
# every call, so "Answer as this agent" never had the agent's instructions.

def test_the_agents_instructions_are_read_from_params_text():
    from site_chatbot import system_of
    assert system_of('{"system": "You are Nora.", "temperature": 0.2}') == "You are Nora."
    assert system_of({"system": "Dict too."}) == "Dict too."
    for bad in (None, "", "not json", "[1, 2]", '{"system": 5}', '{"other": "x"}'):
        assert system_of(bad) == ""


async def test_the_agents_voice_asks_for_params_as_text(monkeypatch):
    import site_chatbot as bots
    seen = []

    async def run(sql, params):
        seen.append(sql)
        return [{"name": "Nora", "params": '{"system": "Plan the day."}'}]

    monkeypatch.setattr(bots, "_run", run)
    got = await bots._agent_voice("owner@example.com", "agent-nora-a102")
    assert got == {"name": "Nora", "instructions": "Plan the day."}
    assert "->>" not in seen[0] and "params::text" in seen[0]
