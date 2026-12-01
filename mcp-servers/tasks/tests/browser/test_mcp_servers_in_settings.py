"""Settings has an MCP Servers tab, in a real browser (2026-12-01).

Standup 2026-12-01: people look for "add an MCP server" in Settings. Open
WebUI 0.12.0 lets only an admin add one there, and the screen it gives a
user cannot add an MCP server at all, so integrations-ui.js adds its own
tab to Open WebUI's Settings: the person's own servers and the same add
form as Connections. The whole shipped script is loaded into a page shaped
like Open WebUI's Settings dialog (the shape read off the live site); the
routes are stubs. What is pinned:

  * the tab appears in the person's part of Settings, before Data;
  * it shows the person's servers and the card to add one, and the card
    opens the same form, whose Save adds the server;
  * Open WebUI's own panel is hidden, not removed, and comes back with
    its tab selected when another tab is clicked;
  * it asks nothing about the apps (no Connections or Google checks).
"""
import json
import pathlib

import pytest

playwright_api = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed")

JS = (pathlib.Path(__file__).resolve().parents[3]
      / "gdrive" / "integrations-ui.js")

TAB = ("flex items-center gap-1.5 h-7 px-2 rounded-lg text-xs "
       "text-gray-600")
SELECTED = ("flex items-center gap-1.5 h-7 px-2 rounded-lg text-xs "
            "font-medium text-gray-900")
LABEL = "hidden md:block text-[0.625rem] text-gray-600 px-2"

# The live dialog, 2026-12-01, cut down to what the script touches.
SETTINGS = f"""
<html><body><div id=app></div>
<div class="modal" role="dialog">
 <div>
  <nav id="settings-tabs-container">
   <button>Back</button>
   <div class="tabs">
    <span class="{LABEL}">Personal</span>
    <span class="{LABEL}">Basics</span>
    <button role="tab" aria-controls="tab-general" aria-selected="true"
            class="{SELECTED}"><span>General</span></button>
    <span class="{LABEL}">Preferences</span>
    <button role="tab" aria-controls="tab-personalization"
            aria-selected="false" class="{TAB}"><span>Personalization</span></button>
    <span class="{LABEL}">Data</span>
    <button role="tab" aria-controls="tab-data-controls"
            aria-selected="false" class="{TAB}"><span>Data Controls</span></button>
    <span class="{LABEL}">Profile</span>
    <button role="tab" aria-controls="tab-account" aria-selected="false"
            class="{TAB}"><span>Account</span></button>
   </div>
  </nav>
  <div><div id="content"><div id="tab-general">Open WebUI general</div></div></div>
 </div>
</div>
</body></html>
"""

SERVER = {"id": "s1", "label": "DeepWiki", "host": "mcp.deepwiki.com",
          "tool_count": 3, "read_only_count": 3,
          "tools": ["read_wiki_structure", "read_wiki_contents", "ask_question"],
          "not_used": [], "check_ok": True,
          "checked_at": "2026-12-01T10:00:00+00:00"}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:                            # noqa: BLE001
            pytest.skip("chromium not installed: %s" % exc)
        yield b
        b.close()


@pytest.fixture
def page(browser):
    pg = browser.new_page(viewport={"width": 1200, "height": 900})
    pg.set_default_timeout(5000)
    state = {"servers": [], "asked": []}

    def handle(route, request):
        url, method = request.url, request.method
        path = url.split("app.test")[-1]
        if path == "/":
            return route.fulfill(body=SETTINGS, content_type="text/html")
        state["asked"].append((method, path))
        if path.endswith("/own-mcp/servers") and method == "GET":
            return route.fulfill(json={"servers": state["servers"]})
        if path.endswith("/own-mcp/servers") and method == "POST":
            state["servers"].append(dict(SERVER))
            return route.fulfill(json=dict(SERVER))
        return route.fulfill(json={})

    pg.route("http://app.test/**", handle)
    pg.goto("http://app.test/")
    pg.evaluate("localStorage.setItem('token', 't')")
    pg.add_script_tag(content=JS.read_text(encoding="utf-8"))
    pg.wait_for_selector("#aiui-settings-mcp-tab")
    pg.state = state
    yield pg
    pg.close()


def _tab_order(pg):
    return pg.evaluate("""() => Array.from(document.querySelector('.tabs').children)
        .map(e => e.textContent.trim())""")


def test_the_tab_is_in_the_persons_part_before_data(page):
    order = _tab_order(page)
    i = order.index("MCP Servers")
    assert order[i - 1] == "Tools"
    assert order[i + 1] == "Data"
    assert order.index("Personalization") < i < order.index("Account")
    tab = page.locator("#aiui-settings-mcp-tab")
    assert tab.get_attribute("role") == "tab"
    assert tab.get_attribute("class") == TAB


def test_it_shows_the_servers_and_the_card_to_add_one(page):
    page.state["servers"] = [dict(SERVER)]
    page.click("#aiui-settings-mcp-tab")
    pane = page.locator("#aiui-settings-mcp-pane")
    page.wait_for_function(
        "document.querySelector('#aiui-settings-mcp-pane').textContent.includes('DeepWiki')")
    text = pane.inner_text()
    assert "MCP servers" in text
    assert "mcp.deepwiki.com" in text
    assert "Add your own MCP server" in text
    assert "in the chat, your agents, cron jobs and Discord" in text
    # Only the MCP cards: no app cards, no search, no category tabs.
    assert "Gmail" not in text and "Airtable" not in text
    assert not page.locator("#aiui-settings-mcp-pane #aiui-conn-search").is_visible()


def test_the_card_opens_the_same_form_and_save_adds_the_server(page):
    page.click("#aiui-settings-mcp-tab")
    page.get_by_text("Add your own MCP server", exact=True).click()
    page.wait_for_selector("#aiui-own-mcp-panel")
    page.fill("#aiui-own-mcp-label", "DeepWiki")
    page.fill("#aiui-own-mcp-url", "https://mcp.deepwiki.com/mcp")
    page.click("#aiui-own-mcp-save")
    page.wait_for_selector("#aiui-own-mcp-panel", state="detached")
    page.wait_for_function(
        "document.querySelector('#aiui-settings-mcp-pane').textContent.includes('mcp.deepwiki.com')")
    assert ("POST", "/api/tasks/own-mcp/servers") in page.state["asked"]


def test_open_webuis_panel_is_hidden_then_back_with_its_tab(page):
    page.click("#aiui-settings-mcp-tab")
    assert not page.locator("#tab-general").is_visible()
    assert page.locator("#tab-general").count() == 1
    assert page.locator("#aiui-settings-mcp-tab").get_attribute("aria-selected") == "true"
    general = page.locator("button[aria-controls='tab-general']")
    assert general.get_attribute("aria-selected") == "false"
    assert page.locator("#aiui-settings-mcp-tab").get_attribute("class") == SELECTED

    general.click()
    assert page.locator("#aiui-settings-mcp-pane").count() == 0
    assert page.locator("#tab-general").is_visible()
    assert general.get_attribute("aria-selected") == "true"
    assert general.get_attribute("class") == SELECTED
    assert page.locator("#aiui-settings-mcp-tab").get_attribute("class") == TAB
    assert page.locator("#aiui-settings-mcp-tab").get_attribute("aria-selected") == "false"


def test_it_asks_nothing_about_the_apps(page):
    page.state["asked"].clear()
    page.click("#aiui-settings-mcp-tab")
    page.wait_for_selector("#aiui-settings-mcp-pane .aiui-never-there",
                           state="detached")
    page.wait_for_timeout(300)
    asked = [p for _, p in page.state["asked"]]
    assert "/api/tasks/own-mcp/servers" in asked
    assert "/api/tasks/connections" not in asked
    assert not [p for p in asked if "/auth/google/status" in p]


def test_the_tab_is_added_once(page):
    page.evaluate("document.body.appendChild(document.createElement('div'))")
    page.wait_for_timeout(200)
    assert page.locator("#aiui-settings-mcp-tab").count() == 1
    assert _tab_order(page).count("Tools") == 1


def test_a_new_settings_dialog_gets_the_tab_again(page):
    page.evaluate("""() => {
        const d = document.querySelector('[role=dialog]');
        const copy = d.cloneNode(true);
        d.remove();
        copy.querySelectorAll('#aiui-settings-mcp-tab').forEach(e => e.remove());
        document.body.appendChild(copy);
    }""")
    page.wait_for_selector("#aiui-settings-mcp-tab")
    assert page.locator("#aiui-settings-mcp-tab").count() == 1
