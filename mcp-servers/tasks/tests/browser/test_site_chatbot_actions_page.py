"""The owner's Actions tab on the website chatbot page, in a real browser
(2026-12-16, site_actions.py)."""
import json
import pathlib

import pytest

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")

STATIC = pathlib.Path(__file__).parents[2] / "static"
PAGE = (STATIC / "site-chatbots.html").read_text(encoding="utf8")
JS = (STATIC / "sitebot.js").read_text(encoding="utf8")
BID = "6f1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
AID = "7a1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
NASTY = '<img src=x onerror="window.owned=1">Cakes'
BOT = {"id": BID, "name": "Rosa's Bakery", "site_url": "https://rosasbakery.com",
       "facts": "Hours\nMon to Sat 7am to 3pm", "greeting": "Hi!", "colour": "#aa3300",
       "domains": ["rosasbakery.com"], "daily_cap": 200, "enabled": True, "public_key": "sb_abc",
       "hook_key": "sbh_x", "answers_today": 4, "keep_chats": True, "collect_leads": True,
       "new_leads": 0, "agent_id": "agent-mia-1", "as_agent": True}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


def _open(browser, query=""):
    page = browser.new_page()
    calls = []
    store = []

    def answer(route):
        req = route.request
        path = req.url.split("https://ai.test", 1)[-1]
        calls.append((req.method, path, req.post_data))
        if path.startswith("/tasks/static/site-chatbots.html"):
            return route.fulfill(body=PAGE, content_type="text/html")
        if path.startswith("/tasks/static/sitebot.js"):
            return route.fulfill(body=JS, content_type="application/javascript")
        api = "/api/tasks/sitebots"
        got = None
        if path == api:
            got = {"bots": [BOT]}
        elif path == f"{api}/{BID}":
            got = BOT
        elif path == f"{api}/{BID}/actions" and req.method == "GET":
            got = {"actions": store}
        elif path == f"{api}/{BID}/actions" and req.method == "POST":
            body = json.loads(req.post_data)
            if body["kind"] == "webhook" and not body.get("url", "").startswith("https://"):
                return route.fulfill(status=400, content_type="application/json",
                                     body=json.dumps({"detail": "The webhook address must start with https://."}))
            got = dict(body, id=AID, enabled=True, secret="sbw_s" if body["kind"] == "webhook" else "",
                       sent_today=0, position=len(store), rows=body.get("rows", ""), url=body.get("url", ""))
            store.append(got)
        elif path == f"{api}/{BID}/actions/{AID}" and req.method == "PATCH":
            store[0].update(json.loads(req.post_data))
            got = store[0]
        if got is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(body=json.dumps(got), content_type="application/json")
    page.route("**/*", answer)
    page.goto("https://ai.test/tasks/static/site-chatbots.html" + query)
    return page, calls, store


def test_the_office_link_opens_the_chatbot_on_its_actions(browser):
    page, calls, _ = _open(browser, f"?bot={BID}&tab=actions")
    page.get_by_text("No actions yet", exact=False).wait_for()
    assert page.get_by_role("tab", name="Actions").get_attribute("aria-selected") == "true"
    assert ("GET", f"/api/tasks/sitebots/{BID}", None) in calls
    page.close()


def test_adding_a_list_sends_its_rows_and_shows_it_as_text(browser):
    page, calls, store = _open(browser, f"?bot={BID}&tab=actions")
    page.get_by_text("No actions yet", exact=False).wait_for()
    assert page.locator("#act-url-box").is_hidden()
    page.get_by_label("Name the visitor sees").fill(NASTY)
    page.get_by_label("Use it when").fill("asks what we offer")
    page.get_by_label("The list, one row per line").fill("Wedding cakes from $300\nBirthday cakes from $60")
    page.get_by_role("button", name="Add action").click()
    page.get_by_text("Shows a list").wait_for()
    sent = json.loads([c for c in calls if c[0] == "POST"][0][2])
    assert sent == {"kind": "list", "name": NASTY, "use_when": "asks what we offer",
                    "rows": "Wedding cakes from $300\nBirthday cakes from $60"}
    card = page.locator("#actions .card")
    assert card.locator(".who").text_content() == NASTY
    assert page.evaluate("window.owned") is None and card.locator("img").count() == 0
    assert "2 rows" in card.text_content()
    page.close()


def test_a_webhook_shows_its_address_box_says_a_refusal_and_shows_the_secret(browser):
    page, _, _ = _open(browser, f"?bot={BID}&tab=actions")
    page.get_by_text("No actions yet", exact=False).wait_for()
    page.get_by_label("What it does").select_option("webhook")
    assert page.locator("#act-rows-box").is_hidden()
    page.get_by_label("Name the visitor sees").fill("Book a tasting")
    page.get_by_label("Your webhook address (https)").fill("http://example.com/x")
    page.get_by_role("button", name="Add action").click()
    page.get_by_text("must start with https://").wait_for()
    page.get_by_label("Your webhook address (https)").fill("https://hooks.example.com/x")
    page.get_by_role("button", name="Add action").click()
    page.get_by_text("Sends to your webhook").wait_for()
    assert page.locator("#actions code").text_content() == "sbw_s"
    page.close()


def test_switching_an_action_off_patches_it(browser):
    page, calls, _ = _open(browser, f"?bot={BID}&tab=actions")
    page.get_by_text("No actions yet", exact=False).wait_for()
    page.get_by_label("Name the visitor sees").fill("Our services")
    page.get_by_label("The list, one row per line").fill("Cakes")
    page.get_by_role("button", name="Add action").click()
    page.get_by_role("button", name="Switch off").click()
    page.get_by_text("Shows a list, off").wait_for()
    patch = [c for c in calls if c[0] == "PATCH"][0]
    assert patch[1].endswith(f"/actions/{AID}") and json.loads(patch[2]) == {"enabled": False}
    page.close()


def test_answer_as_the_agent_is_saved_with_the_setup(browser):
    page, calls, _ = _open(browser, f"?bot={BID}")
    page.get_by_label("Answer as this agent").wait_for()
    assert page.get_by_label("Answer as this agent").is_checked()
    page.get_by_label("Answer as this agent").uncheck()
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_timeout(300)
    sent = [c for c in calls if c[0] == "PATCH" and c[1] == f"/api/tasks/sitebots/{BID}"]
    assert sent and json.loads(sent[0][2])["as_agent"] is False
    page.close()
