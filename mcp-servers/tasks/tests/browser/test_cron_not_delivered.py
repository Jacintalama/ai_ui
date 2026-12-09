"""The cron card says when the last answer did not reach Discord (2026-12-07)."""
import http.server
import json
import pathlib
import shutil
import threading

import pytest

playwright_api = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed")

STATIC = pathlib.Path(__file__).resolve().parents[2] / "static"


def _row(i, name, delivered, platform="discord", channel="D1"):
    runs = [{"at": "2026-12-07T00:00:00Z", "status": "completed", "ok": True,
             "seconds": 9, "reason": None, "used": "", "refused": [],
             "delivered": d} for d in delivered]
    return {"id": str(i), "name": name, "prompt": name, "cron_expr": "0 8 * * *",
            "tz": "Asia/Manila", "enabled": True, "run_once": False,
            "delivery_platform": platform, "delivery_channel_id": channel,
            "email_me": False, "tool_mode": None,
            "last_run_at": "2026-12-07T00:00:00Z", "last_run_status": "completed",
            "last_result": "x", "last_result_at": "2026-12-07T00:00:09Z",
            "runs": runs}


ROWS = [_row(1, "Lost one", [False, True]),
        _row(2, "Fine now", [True, False]),
        _row(3, "Before this", [None]),
        _row(4, "Lost on Slack", [False], platform="slack"),
        _row(5, "Unlinked since", [False], channel=None)]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    work = tmp_path_factory.mktemp("crondel")
    shutil.copy(STATIC / "cron.html", work / "index.html")
    body = json.dumps(ROWS).encode()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):                                    # noqa: N802
            api = "schedules" in self.path
            data = body if api else (work / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/json" if api else "text/html")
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


def card(page, name):
    return page.locator(".sched-card", has_text=name).first


def test_a_lost_answer_is_said_and_not_contradicted(page):
    c = card(page, "Lost one")
    assert "Not delivered to Discord" in c.locator(".sched-undelivered").inner_text()
    assert c.locator(".dest-text").inner_text() == "Discord"


def test_slack_is_named(page):
    assert "Not delivered to Slack" in card(
        page, "Lost on Slack").locator(".sched-undelivered").inner_text()


@pytest.mark.parametrize("name", ["Fine now", "Before this", "Unlinked since"])
def test_nothing_is_said_otherwise(page, name):
    assert card(page, name).locator(".sched-undelivered").count() == 0


def test_where_it_goes_reads_as_before_when_it_arrived(page):
    assert card(page, "Fine now").locator(".dest-text").inner_text() == \
        "Delivered to Discord"


def test_read_the_answer_opens_that_crons_output(page):
    card(page, "Lost one").locator('[data-act="read-answer"]').click()
    page.wait_for_url("**/cron-output.html")
    want = json.loads(page.evaluate("localStorage.getItem('aiuiCronOutputWant')"))
    assert want["schedule_id"] == "1"
