"""The conversation box on the agents page shows the conversation its header
names, after a reload and after fast switching (2026-12-04).

Found with Playwright on the live page: a reload while a private agent was
open drew that agent's header ("Only Kai hears this conversation") over the
TEAM conversation, while the composer still sent to Kai. The box loaded the
room by itself (hx-trigger="load") and the restore loaded Kai's thread into
the same box; the room's answer came second and won.

The thread route here is a real server that says which conversation it
served, and can be told to answer one of them late, so a race between two
loads always ends the same way instead of depending on timing.
"""
import http.server
import json
import pathlib
import threading
import time
import urllib.parse

import pytest

playwright_api = pytest.importorskip(
    "playwright.sync_api", reason="playwright not installed")

STATIC = pathlib.Path(__file__).resolve().parents[2] / "static"
KINDS = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}

IRIS = {"id": "agent-iris-a103", "name": "Iris",
        "meta": {"role": "Drive librarian", "toolIds": []},
        "params": {}, "user_id": "me", "created_at": 1, "updated_at": 1}
BO = {"id": "agent-bo-0002", "name": "Bo",
      "meta": {"role": "Researcher", "toolIds": []},
      "params": {}, "user_id": "me", "created_at": 2, "updated_at": 2}
ROSTER = [IRIS, BO]
IRIS_ROW = '#roster-list .roster-row[data-agent-id="agent-iris-a103"]'
BO_ROW = '#roster-list .roster-row[data-agent-id="agent-bo-0002"]'
SHOWN = "#agent-thread .probe"
TEAM = "team"

#: Which conversation each thread request asked for, in order ("team" for
#: the room). Reset by every test.
ASKED: list[str] = []
#: Seconds the thread route waits before answering, per conversation.
LATE: dict[str, float] = {}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:                            # noqa: BLE001
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


@pytest.fixture(scope="module")
def server():
    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):                                    # noqa: N802
            path, _, query = self.path.partition("?")
            kind = "text/html"
            rel = path[len("/tasks/static/"):]
            if path == "/tasks/agents/chat/thread":
                who = urllib.parse.parse_qs(query).get("agent", [""])[0] or TEAM
                ASKED.append(who)
                time.sleep(LATE.get(who, 0))
                body = f'<p class="probe" data-who="{who}">{who}</p>'.encode()
            elif path.startswith("/tasks/agents/"):
                body = b""
            elif path.startswith("/tasks/static/") and (STATIC / rel).is_file():
                body = (STATIC / rel).read_bytes()
                kind = KINDS.get((STATIC / rel).suffix, kind)
            else:
                body = (STATIC / "agents.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture(autouse=True)
def _fresh():
    ASKED.clear()
    LATE.clear()
    yield
    LATE.clear()


def _open(browser, server):
    pg = browser.new_page(viewport={"width": 1500, "height": 1000})
    pg.set_default_timeout(6000)

    def route(r):
        u = r.request.url
        if "/api/v1/auths/" in u:
            body = {"id": "me", "email": "me@example.test"}
        elif "/models/list" in u:
            body = {"items": ROSTER, "total": len(ROSTER)}
        elif "/agents/activity" in u:
            body = {"activity": {}, "handoffs": []}
        else:
            body = {"items": [], "total": 0}
        r.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body))

    pg.route("**/api/**", route)
    pg.goto("http://127.0.0.1:%d/agents.html" % server.server_address[1])
    pg.locator("#my-agents .card").first.wait_for(state="attached")
    return pg


def _shown(pg, settle_ms):
    """Which conversation the box holds once every load has had time to land."""
    pg.locator(SHOWN).wait_for(state="attached")
    pg.wait_for_timeout(settle_ms)
    return pg.locator(SHOWN).get_attribute("data-who")


def test_a_first_visit_shows_the_rooms_conversation(browser, server):
    pg = _open(browser, server)
    try:
        assert _shown(pg, 300) == TEAM
        assert ASKED == [TEAM]
    finally:
        pg.close()


def test_a_reload_on_a_private_agent_shows_that_agents_conversation(browser, server):
    """The live bug. The room answers late, so if it is asked for at all it
    lands after Iris's thread and covers it."""
    pg = _open(browser, server)
    try:
        pg.evaluate("() => localStorage.setItem('aiuiTalkingTo',"
                    " JSON.stringify({id: 'agent-iris-a103', name: 'Iris'}))")
        ASKED.clear()
        LATE[TEAM] = 0.8
        pg.reload()
        pg.locator("#my-agents .card").first.wait_for(state="attached")
        assert _shown(pg, 1500) == "agent-iris-a103"
        assert pg.locator("#ap-who").inner_text() == "Iris"
        assert pg.locator("#ap-agent").input_value() == "agent-iris-a103"
        assert ASKED == ["agent-iris-a103"], ASKED
    finally:
        pg.close()


def test_the_last_conversation_picked_is_the_one_shown(browser, server):
    """Iris answers late and Bo at once: the box ends on Bo, the one the
    header names, not on whichever answer came last."""
    pg = _open(browser, server)
    try:
        assert _shown(pg, 300) == TEAM
        LATE["agent-iris-a103"] = 0.8
        pg.locator(IRIS_ROW).click()
        pg.locator(BO_ROW).click()
        assert pg.locator("#ap-who").inner_text() == "Bo"
        pg.wait_for_function(
            "() => { const p = document.querySelector('#agent-thread .probe');"
            " return p && p.dataset.who !== 'team'; }")
        assert _shown(pg, 1500) == "agent-bo-0002"
    finally:
        pg.close()


def test_a_team_redraw_in_flight_does_not_cover_a_private_conversation(browser, server):
    """A job moving redraws the open team chat. If that redraw is still on
    its way when the person opens Iris, Iris's thread is what stays."""
    pg = _open(browser, server)
    try:
        assert _shown(pg, 300) == TEAM
        LATE[TEAM] = 0.8
        # What the live feed's redrawTeamChat sends when a job moves.
        pg.evaluate("() => htmx.ajax('GET', '/tasks/agents/chat/thread',"
                    " '#agent-thread')")
        pg.wait_for_timeout(100)
        pg.locator(IRIS_ROW).click()
        assert pg.locator("#ap-who").inner_text() == "Iris"
        assert _shown(pg, 1500) == "agent-iris-a103"
    finally:
        pg.close()
