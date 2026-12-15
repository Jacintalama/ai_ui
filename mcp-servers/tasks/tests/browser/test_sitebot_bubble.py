"""The website chatbot bubble on somebody's site, in a real browser (2026-12-15).

The page here plays the owner's website (https://rosasbakery.com); the
platform (https://ai.test) serves the script, the config and the answers.
"""
import json
import pathlib

import pytest

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")

JS = (pathlib.Path(__file__).parents[2] / "static" / "sitebot.js").read_text(encoding="utf8")
SITE = """<!doctype html><html><head><style>button{background:red!important;font-size:40px}
div{display:none}</style></head><body><h1>Rosa's Bakery</h1>
<script src="https://ai.test/tasks/static/sitebot.js" data-key="sb_abc" async></script></body></html>"""
NASTY = '<img src=x onerror="window.owned=1">We open at <b>7am</b>.'


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


def _open(browser, config_status=200):
    page = browser.new_page()
    asked = []

    def answer(route):
        url = route.request.url
        cors = {"Access-Control-Allow-Origin": "https://rosasbakery.com"}
        if url.startswith("https://rosasbakery.com"):
            return route.fulfill(body=SITE, content_type="text/html")
        if url.endswith("/sitebot.js"):
            return route.fulfill(body=JS, content_type="application/javascript")
        if url.endswith("/config"):
            return route.fulfill(status=config_status, headers=cors, content_type="application/json",
                                 body=json.dumps({"name": "Rosa's Bakery", "greeting": "Hi! Ask me anything.",
                                                  "colour": "#aa3300"}))
        if url.endswith("/ask"):
            if route.request.method == "OPTIONS":
                return route.fulfill(status=204, headers=dict(cors, **{
                    "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type"}))
            asked.append(json.loads(route.request.post_data))
            return route.fulfill(headers=cors, content_type="application/json",
                                 body=json.dumps({"answer": NASTY}))
        return route.abort()
    page.route("**/*", answer)
    page.goto("https://rosasbakery.com/")
    return page, asked


def test_a_visitor_asks_and_the_answer_is_text_never_markup(browser):
    page, asked = _open(browser)
    bubble = page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]")
    bubble.wait_for()
    bubble.click()
    page.get_by_label("Your question").fill("When do you open?")
    page.get_by_label("Your question").press("Enter")
    page.get_by_text("We open at", exact=False).wait_for()
    assert asked[0]["messages"] == [{"role": "user", "content": "When do you open?"}]
    assert page.evaluate("window.owned") is None
    shown = page.locator(".m.bot").last.text_content()
    assert shown == NASTY                       # shown as the characters it is
    assert page.locator(".m.bot img").count() == 0
    page.close()


def test_the_sites_own_css_cannot_break_it(browser):
    page, _ = _open(browser)
    bubble = page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]")
    bubble.wait_for()
    bg = bubble.evaluate("b => getComputedStyle(b).backgroundColor")
    assert bg == "rgb(170, 51, 0)"              # the owner's colour, not the site's red
    bubble.click()
    assert page.get_by_role("dialog").is_visible()
    page.keyboard.press("Escape")
    assert not page.get_by_role("dialog").is_visible()
    page.close()


def test_off_or_on_the_wrong_site_it_shows_nothing(browser):
    page, _ = _open(browser, config_status=404)
    page.wait_for_timeout(500)
    assert page.locator("button[aria-label^='Chat with']").count() == 0
    page.close()


# ---------------------------------------------------------------- phase 2: chats and leads

def _open2(browser, offer=True, lead_status=200):
    """The owner's site again, with the answer offering the form and the
    form's route recorded."""
    page = browser.new_page()
    asked, left = [], []
    cors = {"Access-Control-Allow-Origin": "https://rosasbakery.com"}

    def answer(route):
        url = route.request.url
        if url.startswith("https://rosasbakery.com"):
            return route.fulfill(body=SITE, content_type="text/html")
        if url.endswith("/sitebot.js"):
            return route.fulfill(body=JS, content_type="application/javascript")
        if route.request.method == "OPTIONS":
            return route.fulfill(status=204, headers=dict(cors, **{
                "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type"}))
        if url.endswith("/config"):
            return route.fulfill(headers=cors, content_type="application/json",
                                 body=json.dumps({"name": "Rosa's Bakery", "greeting": "Hi!",
                                                  "colour": "#aa3300"}))
        if url.endswith("/ask"):
            asked.append(json.loads(route.request.post_data))
            return route.fulfill(headers=cors, content_type="application/json", body=json.dumps(
                {"answer": "I'm not sure about wedding cakes.", "offer_contact": offer}))
        if url.endswith("/lead"):
            left.append(json.loads(route.request.post_data))
            if lead_status != 200:
                return route.fulfill(status=lead_status, headers=cors, content_type="application/json",
                                     body=json.dumps({"detail": "That email address does not look right."}))
            return route.fulfill(headers=cors, content_type="application/json",
                                 body=json.dumps({"message": "Thanks! Rosa's Bakery will get back to you."}))
        return route.abort()
    page.route("**/*", answer)
    page.goto("https://rosasbakery.com/")
    bubble = page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]")
    bubble.wait_for()
    bubble.click()
    return page, asked, left


def _ask(page, text):
    page.get_by_label("Your question").fill(text)
    page.get_by_label("Your question").press("Enter")
    page.get_by_text("not sure about wedding cakes").last.wait_for()


def test_the_visitor_is_told_the_chat_is_shared_and_the_tab_has_one_chat(browser):
    page, asked, _ = _open2(browser)
    assert page.get_by_text("Your chat is shared with Rosa's Bakery.").is_visible()
    _ask(page, "Do you make wedding cakes?")
    _ask(page, "And birthday cakes?")
    ids = {a["chat"] for a in asked}
    assert len(ids) == 1 and len(ids.pop()) == 32           # one random name for the tab
    page.close()


def test_when_not_sure_the_form_is_offered_and_sends_only_what_was_typed(browser):
    page, asked, left = _open2(browser)
    _ask(page, "Do you make wedding cakes?")
    page.get_by_role("button", name="Leave your details for Rosa's Bakery").click()
    page.get_by_label("Name").fill("Ana Cruz")
    page.get_by_label("Email").fill("ana@cruz.ph")
    page.get_by_label("Message (optional)").fill("A cake for 80 guests")
    page.get_by_role("button", name="Send details").click()
    page.get_by_text("Thanks! Rosa's Bakery will get back to you.").wait_for()
    assert left == [{"name": "Ana Cruz", "email": "ana@cruz.ph", "phone": "",
                     "message": "A cake for 80 guests", "website": "", "chat": asked[0]["chat"]}]
    # Sent once: it is not offered again, and the visitor is back in the chat.
    assert page.get_by_role("button", name="Leave your details for Rosa's Bakery").count() == 0
    assert page.get_by_label("Your question").is_visible()
    page.close()


def test_the_form_needs_an_email_or_a_phone_and_shows_the_servers_sentence(browser):
    page, _, left = _open2(browser, lead_status=400)
    page.get_by_role("button", name="Leave your details", exact=True).click()
    page.get_by_label("Name").fill("Ana")
    page.get_by_role("button", name="Send details").click()
    assert "email address or a phone number" in page.get_by_role("alert").text_content()
    assert left == []                                        # nothing left the page
    page.get_by_label("Email").fill("ana@")
    page.get_by_role("button", name="Send details").click()
    page.get_by_text("That email address does not look right.").wait_for()
    page.get_by_role("button", name="Back to chat").click()
    assert page.get_by_label("Your question").is_visible()
    page.close()


def test_a_plain_answer_does_not_push_the_form(browser):
    page, _, _ = _open2(browser, offer=False)
    _ask(page, "Do you make wedding cakes?")
    assert page.get_by_role("button", name="Leave your details for Rosa's Bakery").count() == 0
    page.close()
