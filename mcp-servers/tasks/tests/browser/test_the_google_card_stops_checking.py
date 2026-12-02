"""The Google card in Connections stops saying "Checking..." (2026-12-02).

Seen on 2026-12-01 in a browser where Open WebUI showed its sign-in screen:
the Google card said "Checking..." and never stopped. The dialog asks about
Google only once it knows WHOSE account to ask about (Calendar's status
route takes the address), and with no address it never asked, so the card
was never marked checked. It now asks Open WebUI who is signed in when the
page does not know yet, and when nobody is, the card says so.

The whole shipped script runs on a stub page; only the routes are fakes.
"""
import pathlib

import pytest

playwright_api = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed")

JS = (pathlib.Path(__file__).resolve().parents[3]
      / "gdrive" / "integrations-ui.js")

ME = "me@example.com"
GOOGLE_SUB = "Gmail, Calendar, Drive"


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
def open_dialog(browser):
    pages = []

    def opener(*, token: bool, who_status: int = 200,
               user_in_storage: bool = False, google: bool = True):
        pg = browser.new_page(viewport={"width": 1200, "height": 900})
        pg.set_default_timeout(5000)
        asked = []

        def handle(route, request):
            path = request.url.split("app.test")[-1]
            if path == "/":
                return route.fulfill(body="<html><body><div id=app></div>"
                                     "</body></html>", content_type="text/html")
            asked.append(path)
            if path.startswith("/api/v1/auths/"):
                if who_status != 200:
                    return route.fulfill(status=who_status,
                                         json={"detail": "Not authenticated"})
                return route.fulfill(json={"id": "u1", "email": ME})
            if "/auth/google/status" in path or path.endswith("/auth/status"):
                return route.fulfill(json={"connected": google, "account": ME})
            if path.startswith("/api/tasks/connections"):
                return route.fulfill(json={"connections": []})
            return route.fulfill(json={})

        pg.route("http://app.test/**", handle)
        pg.goto("http://app.test/")
        if token:
            pg.evaluate("localStorage.setItem('token', 't')")
        if user_in_storage:
            pg.evaluate("localStorage.setItem('user', JSON.stringify("
                        "{email: '%s'}))" % ME)
        pg.add_script_tag(content=JS.read_text(encoding="utf-8"))
        pg.evaluate("window.aiuiOpenConnections()")
        pg.wait_for_selector("#aiui-conn-grid")
        pg.asked = asked
        pages.append(pg)
        return pg

    yield opener
    for pg in pages:
        pg.close()


_SETTLED = """(sub) => {
  const card = [...document.querySelectorAll('#aiui-conn-grid > *')]
    .find(c => c.textContent.includes(sub));
  return !!card && !card.textContent.includes('Checking');
}"""


def _google_says(pg) -> str:
    """What the Google card says once it stops checking, or after 3 s."""
    try:
        pg.wait_for_function(_SETTLED, arg=GOOGLE_SUB, timeout=3000)
    except playwright_api.TimeoutError:
        pass
    return pg.locator("#aiui-conn-grid > *", has_text=GOOGLE_SUB).first \
        .inner_text()


def test_signed_out_it_says_so_instead_of_checking_for_ever(open_dialog):
    pg = open_dialog(token=False)
    said = _google_says(pg)
    assert "Checking" not in said, said
    assert "Sign in to see status" in said
    assert "Connected" not in said


def test_a_token_open_webui_refuses_is_signed_out_too(open_dialog):
    pg = open_dialog(token=True, who_status=401)
    said = _google_says(pg)
    assert "Checking" not in said, said
    assert "Sign in to see status" in said


def test_signed_out_it_never_asks_about_the_placeholder(open_dialog):
    """Asking about default@local answers a confident "not connected"
    about a live account, which is why it was never asked; that stays."""
    pg = open_dialog(token=False)
    _google_says(pg)
    assert not [p for p in pg.asked if "default%40local" in p], pg.asked


def test_the_address_is_asked_for_when_the_page_does_not_have_it(open_dialog):
    """Signed in, but Open WebUI has not written the user into storage yet:
    the dialog asks who it is and then asks Google about that account."""
    pg = open_dialog(token=True, user_in_storage=False)
    said = _google_says(pg)
    assert "Connected" in said, said
    assert any("user_email=me%40example.com" in p for p in pg.asked), pg.asked


def test_an_address_the_page_has_works_as_before(open_dialog):
    pg = open_dialog(token=True, user_in_storage=True)
    assert "Connected" in _google_says(pg)


def test_not_connected_still_offers_connect(open_dialog):
    pg = open_dialog(token=True, user_in_storage=True, google=False)
    said = _google_says(pg)
    assert "Connect" in said and "Connected" not in said, said
