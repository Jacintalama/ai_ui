"""The website chatbot bubble on somebody's site, in a real browser (2026-12-15).

The page here plays the owner's website (https://rosasbakery.com); the
platform (https://ai.test) serves the script, the config and the answers.
"""
import json
import pathlib
import re

import pytest

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")

JS = (pathlib.Path(__file__).parents[2] / "static" / "sitebot.js").read_text(encoding="utf8")
SITE = """<!doctype html><html><head><style>button{background:red!important;font-size:40px}
div{display:none}</style></head><body><h1>Rosa's Bakery</h1>
<script src="https://ai.test/tasks/static/sitebot.js" data-key="sb_abc" async></script></body></html>"""
NASTY = '<img src=x onerror="window.owned=1">We open at <b>7am</b>.'


class Calls(list):
    """The asks a page made, with the leads it sent as .leads."""


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


def _open(browser, config_status=200, config=None, reply=None, lead_status=200):
    page = browser.new_page()
    asked = Calls()
    leads = asked.leads = []

    def answer(route):
        url = route.request.url
        cors = {"Access-Control-Allow-Origin": "https://rosasbakery.com"}
        if url.startswith("https://rosasbakery.com"):
            return route.fulfill(body=SITE, content_type="text/html")
        if url.endswith("/sitebot.js"):
            return route.fulfill(body=JS, content_type="application/javascript")
        if url.endswith("/config"):
            return route.fulfill(status=config_status, headers=cors, content_type="application/json",
                                 body=json.dumps(config or {"name": "Rosa's Bakery", "greeting": "Hi! Ask me anything.",
                                                            "colour": "#aa3300"}))
        if url.endswith("/lead") or "/action/" in url:
            if route.request.method == "OPTIONS":
                return route.fulfill(status=204, headers=dict(cors, **{
                    "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type"}))
            leads.append(dict(json.loads(route.request.post_data), _to=url.rsplit("/", 2)[-2:]))
            body = ({"thanks": "Thanks, Ana! Rosa's Bakery has your details and will get back to you."}
                    if lead_status == 200 else {"detail": "That email address does not look right."})
            return route.fulfill(status=lead_status, headers=cors, content_type="application/json",
                                 body=json.dumps(body))
        if url.endswith("/ask"):
            if route.request.method == "OPTIONS":
                return route.fulfill(status=204, headers=dict(cors, **{
                    "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type"}))
            asked.append(json.loads(route.request.post_data))
            return route.fulfill(headers=cors, content_type="application/json",
                                 body=json.dumps(reply or {"answer": NASTY}))
        return route.abort()
    page.route("**/*", answer)
    page.goto("https://rosasbakery.com/menu?session=abc123")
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
    assert asked[0]["page"] == "https://rosasbakery.com/menu"      # no query: it can carry tokens
    assert re.fullmatch(r"[A-Za-z0-9_-]{24}", asked[0]["chat"])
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


def test_bold_and_bullets_show_as_such_and_markup_stays_text(browser):
    """2026-12-16: the first live answer was a price list full of ** and - ."""
    page = browser.new_page()
    page.route("**/*", lambda r: r.fulfill(body="<!doctype html><body></body>",
                                           content_type="text/html"))
    page.goto("https://rosasbakery.com/")
    page.add_script_tag(content=JS)
    got = page.evaluate("""() => {
        const d = document.createElement('div');
        window.IOSiteBot.fill(d, '- **Personal:** free\\n* <img src=x onerror="window.owned=1"> **x**');
        document.body.appendChild(d);
        return {text: d.textContent, bold: [...d.querySelectorAll('b')].map(b => b.textContent),
                imgs: d.querySelectorAll('img').length};
    }""")
    assert got["text"] == '• Personal: free\n• <img src=x onerror="window.owned=1"> x'
    assert got["bold"] == ["Personal:", "x"]
    assert got["imgs"] == 0 and page.evaluate("window.owned") is None
    page.close()


LEADS_ON = {"name": "Rosa's Bakery", "greeting": "Hi!", "colour": "#aa3300", "leads": True,
            "notice": "This chat is shared with Rosa's Bakery."}
UNSURE = {"answer": "I'm not sure about vegan cakes. You can leave your details here.",
          "offer_contact": True}


def _ask(page, q):
    page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]").click()
    page.get_by_label("Your question").fill(q)
    page.get_by_label("Your question").press("Enter")


def test_an_unsure_answer_offers_the_form_and_a_lead_goes_with_its_chat(browser):
    page, asked = _open(browser, config=LEADS_ON, reply=UNSURE)
    page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]").wait_for()
    _ask(page, "Do you make vegan cakes?")
    assert page.get_by_text("This chat is shared with Rosa's Bakery.").is_visible()
    offer = page.locator(".offer").get_by_role("button", name="Leave your details")
    offer.wait_for()
    offer.click()
    form = page.get_by_role("form", name="Leave your details")
    assert form.is_visible()
    assert page.get_by_label("Message (optional)").input_value() == "Do you make vegan cakes?"
    # Neither a name nor a way to reach them: said here, nothing sent.
    page.locator(".lead .send").click()
    assert page.get_by_role("alert").text_content() == "Please add your name."
    page.get_by_label("Name").fill("Ana Cruz")
    page.locator(".lead .send").click()
    assert "email or a phone" in page.get_by_role("alert").text_content()
    assert asked.leads == []
    page.get_by_label("Email").fill("ana@example.com")
    page.locator(".lead .send").click()
    page.get_by_text("Thanks, Ana!", exact=False).wait_for()
    sent = asked.leads[0]
    assert sent["name"] == "Ana Cruz" and sent["email"] == "ana@example.com"
    assert sent["chat"] == asked[0]["chat"] and sent["page"] == "https://rosasbakery.com/menu"
    assert sent["company_site"] == ""
    assert not form.is_visible() and page.locator(".offer").count() == 0
    # Once sent, it is not offered again in this tab.
    assert page.get_by_role("button", name="Leave your details").count() == 0
    page.close()


def test_a_refused_lead_says_why_and_keeps_what_was_typed(browser):
    page, _ = _open(browser, config=LEADS_ON, lead_status=400)
    page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]").click()
    page.get_by_role("button", name="Leave your details").click()
    page.get_by_label("Name").fill("Ana")
    page.get_by_label("Email").fill("ana@example")
    page.locator(".lead .send").click()
    page.get_by_text("That email address does not look right.").wait_for()
    assert page.get_by_label("Name").input_value() == "Ana"
    page.keyboard.press("Escape")                  # back to the chat, not closed
    assert page.get_by_label("Your question").is_visible()
    page.close()


def test_the_hidden_field_is_out_of_sight_and_out_of_reach(browser):
    page, _ = _open(browser, config=LEADS_ON)
    page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]").click()
    page.get_by_role("button", name="Leave your details").click()
    hp = page.locator(".hp input")
    assert hp.evaluate("i => i.tabIndex") == -1
    box = hp.bounding_box()
    assert box is None or box["x"] < 0
    page.close()


def test_with_the_form_off_there_is_no_form_and_no_line(browser):
    page, _ = _open(browser, config=dict(LEADS_ON, leads=False, notice=""), reply=UNSURE)
    page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]").wait_for()
    _ask(page, "vegan?")
    page.get_by_text("I'm not sure", exact=False).wait_for()
    assert page.get_by_role("button", name="Leave your details").count() == 0
    assert page.get_by_text("This chat is shared").count() == 0
    page.close()


ACTION_REPLY = {"answer": "I can set up a tasting.", "offer_contact": False,
                "action": {"id": "6f1c2d3e-0000-4000-8000-0000000000a2", "kind": "webhook",
                           "name": "Book a tasting"}}


def test_an_owners_webhook_action_opens_its_own_form_and_sends_to_it(browser):
    """2026-12-16: an action the owner set up (here, send to their webhook)
    opens the details form under the action's name, and what is typed goes
    to that action, not to the plain leads."""
    page, asked = _open(browser, config=LEADS_ON, reply=ACTION_REPLY)
    page.locator("button[aria-label=\"Chat with Rosa's Bakery\"]").wait_for()
    _ask(page, "Can I book a tasting?")
    go = page.locator(".offer").get_by_role("button", name="Book a tasting")
    go.wait_for()
    go.click()
    form = page.get_by_role("form", name="Book a tasting")
    assert form.is_visible()
    page.get_by_label("Name").fill("Ana Cruz")
    page.get_by_label("Email").fill("ana@example.com")
    page.locator(".lead .send").click()
    page.get_by_text("Thanks, Ana!", exact=False).wait_for()
    sent = asked.leads[0]
    assert sent["_to"] == ["action", "6f1c2d3e-0000-4000-8000-0000000000a2"]
    assert sent["name"] == "Ana Cruz" and sent["page"] == "https://rosasbakery.com/menu"
    # The plain "Leave your details" link is still there: an action is not a lead.
    assert page.get_by_role("button", name="Leave your details").count() == 1
    page.close()
