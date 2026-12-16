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
