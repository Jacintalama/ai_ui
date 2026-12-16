"""The owner's Leads and Chats on the website chatbot page, in a real browser
(2026-12-15, site_leads.py).

What visitors typed is a stranger's text on the owner's screen: it must show
as text, never markup. The page is served from a stand-in for the platform,
with the API answered here.
"""
import json
import pathlib

import pytest

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")

STATIC = pathlib.Path(__file__).parents[2] / "static"
PAGE = (STATIC / "site-chatbots.html").read_text(encoding="utf8")
JS = (STATIC / "sitebot.js").read_text(encoding="utf8")
BID = "6f1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"
CID = "11111111-2222-4333-8444-555555555555"
NASTY = '<img src=x onerror="window.owned=1">Ana'
BOT = {"id": BID, "name": "Rosa's Bakery", "site_url": "https://rosasbakery.com",
       "facts": "Hours\nMon to Sat 7am to 3pm", "greeting": "Hi!", "colour": "#aa3300",
       "domains": ["rosasbakery.com"], "daily_cap": 200, "enabled": True, "public_key": "sb_abc",
       "hook_key": "sbh_x", "answers_today": 4, "keep_chats": True, "collect_leads": True,
       "new_leads": 1}
LEADS = [{"id": "99999999-8888-4777-8666-555555555555", "chat_id": CID, "name": NASTY,
          "email": "ana@example.com", "phone": "+63 917 555 0101", "message": "Vegan cake for 20?",
          "page": "https://rosasbakery.com/menu", "status": "new", "created_at": "2026-12-15T09:30:00+00:00"}]
DAYS = [{"day": f"2026-11-{d:02d}", "answers": 0, "chats": 0, "leads": 0, "unsure": 0} for d in range(16, 31)] + \
       [{"day": f"2026-12-{d:02d}", "answers": d % 4, "chats": 1, "leads": int(d == 15), "unsure": 0}
        for d in range(1, 16)]
ACTIVITY = {"days": DAYS, "unsure": [{"question": "Do you make vegan cakes?", "at": "2026-12-15T09:29:00+00:00"}]}
CHATS = {"kept_days": 30, "chats": [{"id": CID, "turns": 2, "unsure": 1, "page": "", "has_lead": True,
                                     "first": "Do you make vegan cakes?", "started_at": "2026-12-15T09:28:00+00:00",
                                     "updated_at": "2026-12-15T09:29:00+00:00"}]}
ONE_CHAT = {"id": CID, "turns": 1, "unsure": 1, "page": "https://rosasbakery.com/menu",
            "started_at": "2026-12-15T09:28:00+00:00", "updated_at": "2026-12-15T09:29:00+00:00",
            "messages": [{"role": "user", "content": "<b>vegan</b>?"},
                         {"role": "assistant", "content": "Not sure.", "unsure": True}]}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


def _open(browser):
    page = browser.new_page()
    calls = []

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
        elif path.startswith(f"{api}/{BID}/leads/") and req.method == "PATCH":
            got = {"id": LEADS[0]["id"], "status": "done"}
        elif path.startswith(f"{api}/{BID}/leads"):
            got = {"leads": LEADS}
        elif path == f"{api}/{BID}/activity":
            got = ACTIVITY
        elif path == f"{api}/{BID}/chats":
            got = CHATS
        elif path == f"{api}/{BID}/chats/{CID}":
            got = ONE_CHAT
        if got is None:
            return route.fulfill(status=404, body="{}", content_type="application/json")
        return route.fulfill(body=json.dumps(got), content_type="application/json")
    page.route("**/*", answer)
    page.goto("https://ai.test/tasks/static/site-chatbots.html")
    page.get_by_role("button", name="Rosa's Bakery").click()
    return page, calls


def test_the_list_and_the_tab_say_how_many_leads_wait(browser):
    page, _ = _open(browser)
    assert page.locator("#newcount").is_visible() and page.locator("#newcount").text_content() == "1"
    page.close()


def test_a_lead_shows_what_the_visitor_typed_as_text(browser):
    page, _ = _open(browser)
    page.get_by_role("tab", name="Leads", exact=False).click()
    card = page.locator("article.card")
    card.wait_for()
    assert card.locator(".who").text_content() == NASTY
    assert page.evaluate("window.owned") is None and card.locator("img").count() == 0
    assert card.get_by_role("link", name="ana@example.com").get_attribute("href") == "mailto:ana@example.com"
    assert card.get_by_role("link", name="+63 917 555 0101").get_attribute("href") == "tel:+639175550101"
    with page.expect_request(lambda r: r.method == "PATCH") as sent:
        card.get_by_role("button", name="Mark as contacted").click()
    assert json.loads(sent.value.post_data) == {"status": "done"}
    assert sent.value.url.endswith("/leads/" + LEADS[0]["id"])
    page.close()


def test_chats_show_the_month_and_a_question_it_could_not_answer_goes_into_the_facts(browser):
    page, _ = _open(browser)
    page.get_by_role("tab", name="Chats").click()
    page.locator("#chart svg rect").first.wait_for()
    assert page.locator("#chart svg rect").count() == 30
    assert page.locator("#stats .stat b").first.text_content() == str(sum(d["answers"] for d in DAYS))
    page.get_by_role("button", name="Answer it").click()
    assert page.get_by_role("tab", name="Setup").get_attribute("aria-selected") == "true"
    assert page.locator("#facts").input_value().endswith("Q: Do you make vegan cakes?\nA: ")
    page.close()


def test_a_chat_reads_as_text(browser):
    page, _ = _open(browser)
    page.get_by_role("tab", name="Chats").click()
    page.get_by_role("button", name="Do you make vegan cakes?", exact=False).click()
    page.locator(".turn.user").wait_for()
    assert page.locator(".turn.user").text_content() == "<b>vegan</b>?"
    assert page.locator(".turn b").count() == 0
    assert "It was not sure" in page.locator(".turn.assistant").text_content()
    page.close()
