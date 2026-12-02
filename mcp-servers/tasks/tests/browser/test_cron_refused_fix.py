"""The cron card says how to fix a cron refused twice in a row (2026-12-02).

"Daily email summary" was refused 11 mornings running: it tried to send the
summary email while read only, and the fix was one setting nobody was told
about. The card now offers it: Turn on Email me the answer (one click, no
permission change) when sending email was refused, else Let it make changes
(opens the edit form at Tool access, saved deliberately).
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


def _run(status, refused=()):
    return {"at": "2026-12-01T00:00:00Z", "status": status,
            "ok": status == "completed", "seconds": 9, "reason": None,
            "used": "", "refused": list(refused)}


def _row(i, name, runs, email_me=False):
    return {"id": str(i), "name": name, "prompt": name, "cron_expr": "0 8 * * *",
            "tz": "Asia/Manila", "enabled": True, "run_once": False,
            "delivery_platform": "discord", "delivery_channel_id": "D1",
            "email_me": email_me, "tool_mode": None,
            "last_run_at": "2026-12-02T00:00:00Z", "last_run_status": runs[0]["status"],
            "last_result": "x", "last_result_at": "2026-12-02T00:00:09Z",
            "runs": runs}


ROWS = [
    _row(1, "Daily email summary",
         [_run("refused", ["send_email"]), _run("refused", ["send_email"])]),
    _row(2, "Board tidy",
         [_run("refused", ["my-trello_move_card"]), _run("refused", ["my-trello_move_card"])]),
    _row(3, "Inbox digest", [_run("refused", ["send_email"]),
                             _run("refused", ["send_email"])], email_me=True),
    _row(4, "Once only", [_run("refused", ["send_email"]), _run("completed")]),
]


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    work = tmp_path_factory.mktemp("cronfix")
    shutil.copy(STATIC / "cron.html", work / "index.html")
    body = json.dumps(ROWS).encode()
    patched = []

    class Handler(http.server.SimpleHTTPRequestHandler):
        def _send(self, data, ctype):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):                                    # noqa: N802
            if "schedules" in self.path:
                self._send(body, "application/json")
            else:
                self._send((work / "index.html").read_bytes(), "text/html")

        def do_PATCH(self):                                  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            patched.append((self.path, json.loads(self.rfile.read(n) or b"{}")))
            self._send(b"{}", "application/json")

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
        pg.patched = patched
        yield pg
        browser.close()
    srv.shutdown()


def card(page, name):
    return page.locator(".sched-card", has_text=name).first


def test_email_refused_twice_offers_email_me(page):
    fix = card(page, "Daily email summary").locator(".sched-fix")
    assert "send email" in fix.inner_text()
    assert fix.locator('[data-act="fix-email"]').inner_text() == \
        "Turn on Email me the answer"


def test_anything_else_offers_to_let_it_make_changes(page):
    fix = card(page, "Board tidy").locator(".sched-fix")
    assert fix.locator('[data-act="fix-access"]').inner_text() == \
        "Let it make changes"
    assert fix.locator('[data-act="fix-email"]').count() == 0


def test_with_email_me_already_on_there_is_no_button(page):
    fix = card(page, "Inbox digest").locator(".sched-fix")
    assert "Email me the answer is on" in fix.inner_text()
    assert fix.locator("button").count() == 0


def test_one_refusal_says_nothing(page):
    assert card(page, "Once only").locator(".sched-fix").count() == 0


def test_let_it_make_changes_opens_the_form_at_tool_access(page):
    card(page, "Board tidy").locator('[data-act="fix-access"]').click()
    page.wait_for_function(
        "() => document.activeElement && document.activeElement.id === 'tool-mode'",
        timeout=3000)
    assert page.locator("#name").input_value() == "Board tidy"
    assert page.patched == [], "nothing is saved until the person saves it"


def test_email_me_is_one_click(page):
    card(page, "Daily email summary").locator('[data-act="fix-email"]').click()
    page.wait_for_timeout(500)
    assert page.patched == [("/api/tasks/schedules/1", {"email_me": True})], \
        page.patched
