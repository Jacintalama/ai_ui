"""The Website chatbots tool and the test page (2026-12-18).

Owner: "can you test it also through chat ... main chat". Asked about their
website chatbot, the main chat had nothing for it and answered about an App
Builder app and an Airtable table."""
import importlib.util
import pathlib

import pytest

import agent_jev
import agent_tools
import site_chatbot as bots
import site_test_page

BOT = {"id": "01959bed-2cf9-43f1-afc5-dcefa0e7d6e4", "name": "Ralph Benitez",
       "site_url": "https://ralphbenitez101.vercel.app", "agent_id": "agent-nora-a102",
       "enabled": False, "answers_today": 3, "daily_cap": 200, "new_leads": 1,
       "domains": ["ralphbenitez101.vercel.app"], "public_key": "sb_pub",
       "sheet_id": "d43863a4-2d07-4db3-af06-d18ec6a24cb9", "sheet_title": "Chats with Nora",
       "facts": "Ralph Benitez, AI automation specialist.\nWhat we offer\n<b>AI agents</b>"}
AGENTS = [{"id": "agent-nora-a102", "name": "Nora"}, {"id": "agent-ada-1", "name": "Ada"}]


def _tool():
    path = pathlib.Path(__file__).resolve().parents[3] / "open-webui-functions" / "sitebots_tool.py"
    spec = importlib.util.spec_from_file_location("sitebots_tool", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Tools()


def _wire(tool, bots_=None, replies=None):
    calls = []

    async def call(method, path, email, json_body=None):
        calls.append((method, path, email, json_body))
        for key, reply in (replies or {}).items():
            if (method, path) == key:
                return reply
        if path == "/api/tasks/sitebots" and method == "GET":
            return True, {"bots": list([BOT] if bots_ is None else bots_)}
        if path == "/agents/roster":
            return True, {"agents": AGENTS}
        return True, {}
    tool._call = call
    return calls


ME = {"email": "owner@example.com"}


def test_jev_knows_the_tool():
    note = agent_jev.TOOL_NOTES["sitebots"]
    assert "website chatbot" in note and "leads" in note and "test page" in note


def test_the_changes_ask_first_and_the_reads_do_not():
    for name in ("put_agent_on_my_website", "create_website_chatbot_test_page",
                 "enable_website_chatbot", "disable_website_chatbot", "update_website_chatbot"):
        assert agent_tools.is_write_tool(name), name
    for name in ("list_my_website_chatbots", "show_my_website_chats"):
        assert not agent_tools.is_write_tool(name), name


async def test_the_listing_says_on_or_off_the_counts_and_the_sheet():
    tool = _tool()
    calls = _wire(tool)
    said = await tool.list_my_website_chatbots(__user__=ME)
    assert '"Ralph Benitez" (Nora)' in said and "off" in said and "1 new lead" in said
    assert 'sheet "Chats with Nora"' in said and "creations.html?id=d43863a4" in said
    assert all(c[2] == "owner@example.com" for c in calls)


async def test_a_chatbot_is_found_by_its_agents_name():
    tool = _tool()
    calls = _wire(tool, replies={("PATCH", "/api/tasks/sitebots/" + BOT["id"]): (True, {"enabled": True})})
    said = await tool.enable_website_chatbot("nora", __user__=ME)
    assert ("PATCH", "/api/tasks/sitebots/" + BOT["id"], "owner@example.com", {"enabled": True}) in calls
    assert "is on" in said


async def test_with_two_chatbots_and_no_name_it_asks_which():
    tool = _tool()
    other = dict(BOT, id="11111111-2222-3333-4444-555555555555", name="Bakery",
                 agent_id="agent-ada-1", site_url="https://bakery.example")
    calls = _wire(tool, bots_=[BOT, other])
    said = await tool.disable_website_chatbot(__user__=ME)
    assert "Which one?" in said and "Bakery" in said
    assert not [c for c in calls if c[0] == "PATCH"]


async def test_putting_an_agent_on_a_website_uses_its_id():
    tool = _tool()
    made = dict(BOT, pages=["a", "b"])
    calls = _wire(tool, bots_=[], replies={("POST", "/api/tasks/sitebots"): (True, made)})
    said = await tool.put_agent_on_my_website("Nora", "ralphbenitez101.vercel.app", __user__=ME)
    assert ("POST", "/api/tasks/sitebots", "owner@example.com",
            {"url": "ralphbenitez101.vercel.app", "agent_id": "agent-nora-a102"}) in calls
    assert "switched off" in said and 'data-key="sb_pub"' in said


async def test_an_unknown_agent_is_named_back():
    tool = _tool()
    _wire(tool)
    said = await tool.put_agent_on_my_website("Zed", "x.com", __user__=ME)
    assert "could not find that agent" in said and "Nora" in said


async def test_the_test_page_says_it_is_off_and_offers_to_switch_it_on():
    tool = _tool()
    _wire(tool, replies={("POST", "/api/tasks/sitebots/%s/test-page" % BOT["id"]):
                         (True, {"url": "https://chatbot-test-01959bed.io.example/", "enabled": False})})
    said = await tool.create_website_chatbot_test_page(__user__=ME)
    assert "https://chatbot-test-01959bed.io.example/" in said and "Shall I?" in said


async def test_add_site_keeps_the_sites_it_had():
    tool = _tool()
    calls = _wire(tool)
    await tool.update_website_chatbot(add_site="Shop.Example.com", __user__=ME)
    patch = [c for c in calls if c[0] == "PATCH"][0]
    assert patch[3] == {"domains": ["ralphbenitez101.vercel.app", "shop.example.com"]}


async def test_nothing_to_change_changes_nothing():
    tool = _tool()
    calls = _wire(tool)
    said = await tool.update_website_chatbot(__user__=ME)
    assert "Tell me what to change" in said and not [c for c in calls if c[0] == "PATCH"]


# --- the test page --------------------------------------------------------------------

def test_the_page_has_the_chatbots_code_and_escapes_what_the_site_said():
    html = site_test_page.page_html(BOT, "https://io.example/tasks/static/sitebot.js")
    assert '<script src="https://io.example/tasks/static/sitebot.js" data-key="sb_pub" async>' in html
    assert "&lt;b&gt;AI agents&lt;/b&gt;" in html and "<b>AI agents</b>" not in html
    assert "<li>What we offer</li>" in html


def test_the_slug_is_fixed_per_chatbot():
    assert site_test_page.slug_for(BOT["id"]) == "chatbot-test-01959bed"


class _Session:
    def __init__(self, store):
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, model, key):
        return self.store.get((model.__name__, key))

    def add(self, row):
        key = (row.slug, row.user_email) if type(row).__name__ == "ProjectMember" else row.slug
        self.store[(type(row).__name__, key)] = row

    async def commit(self):
        pass


@pytest.fixture
def page_env(monkeypatch, tmp_path):
    import db
    store, updates = {}, []
    monkeypatch.setattr(site_test_page, "APPS_ROOT", str(tmp_path))
    monkeypatch.setattr(db, "session", lambda: _Session(store))

    async def get(email, bid):
        return dict(BOT) if email == "owner@example.com" and bid == BOT["id"] else None

    async def update(email, bid, changes):
        updates.append(changes)
        return dict(BOT, **changes)
    monkeypatch.setattr(bots, "get", get)
    monkeypatch.setattr(bots, "update", update)
    return tmp_path, store, updates


async def test_the_test_page_is_an_app_of_the_owners_and_its_host_is_added(page_env):
    root, store, updates = page_env
    got = await site_test_page.make("owner@example.com", BOT["id"])
    assert got["slug"] == "chatbot-test-01959bed" and got["url"].startswith("https://chatbot-test-01959bed.")
    assert (root / "chatbot-test-01959bed" / "index.html").read_text(encoding="utf-8").count("sb_pub") == 1
    assert ("ProjectMember", ("chatbot-test-01959bed", "owner@example.com")) in store
    assert ("PublishedApp", "chatbot-test-01959bed") in store
    assert updates == [{"domains": ["ralphbenitez101.vercel.app", got["host"]]}]
    assert got["enabled"] is False


async def test_making_it_again_rewrites_the_page_only(page_env):
    root, store, updates = page_env
    await site_test_page.make("owner@example.com", BOT["id"])
    n = len(store)
    await site_test_page.make("owner@example.com", BOT["id"])
    assert len(store) == n


async def test_someone_elses_folder_is_refused(page_env):
    root, store, updates = page_env
    (root / "chatbot-test-01959bed").mkdir()
    with pytest.raises(bots.Refused):
        await site_test_page.make("owner@example.com", BOT["id"])
    assert updates == []


async def test_another_persons_chatbot_is_not_found(page_env):
    with pytest.raises(bots.Refused):
        await site_test_page.make("someone@example.com", BOT["id"])
