"""A schedule that runs at more than one hour reads in words (2026-12-04).

Found with Playwright on the live Cron page: a card read "0 9,15 * * 1-5".
describeCron only knew one hour, so a list of hours fell back to the raw
expression on the card and in the form's preview, where "Every weekday at
9:00 AM and 3:00 PM" says the same thing to anyone.

Each card is the real page rendering a real row, read where a person reads
it (.sched-human .human-text), and the form's preview is typed into.
"""
import http.server
import json
import pathlib
import shutil
import threading

import pytest

playwright_api = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed")

STATIC = pathlib.Path(__file__).resolve().parents[2] / "static"

#: cron expression -> what the card says. The first is the live card.
SAYS = {
    "0 9,15 * * 1-5": "Every weekday at 9:00 AM and 3:00 PM",
    "30 8,12,17 * * *": "Every day at 8:30 AM, 12:30 PM and 5:30 PM",
    # Written out of order or twice, it is still the same two times.
    "0 15,9,15 * * *": "Every day at 9:00 AM and 3:00 PM",
    "0 7,19 * * 1": "Every Monday at 7:00 AM and 7:00 PM",
    # One hour still reads as before.
    "0 9 * * 1-5": "Every weekday at 9:00 AM",
    # Nothing it cannot say for sure: the raw text, as before.
    "0 9,25 * * *": "0 9,25 * * *",
    "0,30 9,15 * * *": "0,30 9,15 * * *",
    "0 9-17 * * *": "0 9-17 * * *",
}


def _row(i, expr):
    return {"id": str(i), "name": f"schedule {i}", "prompt": f"job {i}",
            "cron_expr": expr, "tz": "Asia/Manila", "enabled": True,
            "run_once": False, "delivery_platform": "",
            "delivery_channel_id": "", "last_run_at": None,
            "last_run_status": None}


#: The page shows six cards a page (PAGE_SIZE), so the cards are the first
#: six; every expression goes through the form's preview below.
CARDS = list(SAYS)[:6]
ROWS = [_row(i, expr) for i, expr in enumerate(CARDS)]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    work = tmp_path_factory.mktemp("cron")
    shutil.copy(STATIC / "cron.html", work / "index.html")
    body = json.dumps(ROWS).encode()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):                                    # noqa: N802
            if "schedules" in self.path:
                data, ctype = body, "application/json"
            else:
                data, ctype = (work / "index.html").read_bytes(), "text/html"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with playwright_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:                             # noqa: BLE001
            srv.shutdown()
            pytest.skip(f"chromium not installed: {exc}")
        pg = browser.new_page(viewport={"width": 1600, "height": 1000})
        pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/")
        pg.wait_for_selector(".sched-card", timeout=8000)
        yield pg
        browser.close()
    srv.shutdown()


def _card_says(page, expr):
    card = page.locator(".sched-card", has_text=f"schedule {CARDS.index(expr)}")
    return card.locator(".sched-human .human-text").inner_text().strip()


@pytest.mark.parametrize("expr", CARDS)
def test_the_card_says_the_schedule_in_words(page, expr):
    assert _card_says(page, expr) == SAYS[expr]


@pytest.mark.parametrize("expr", list(SAYS))
def test_the_form_preview_says_the_same(page, expr):
    """The preview under the form's cron field reads it the same way, and
    says "Custom schedule" where it cannot."""
    # The field sits behind the custom-schedule choice, so it is set the way
    # typing sets it: the value, then the input event the page listens for.
    page.evaluate("e => { const b = document.getElementById('cron_expr');"
                  " b.value = e;"
                  " b.dispatchEvent(new Event('input', {bubbles: true})); }", expr)
    said = SAYS[expr]
    want = said if said != expr else "Custom schedule: " + expr
    assert page.locator("#cron-preview-text").inner_text().strip() == want
