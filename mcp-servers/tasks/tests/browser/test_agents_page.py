"""What the Agents page shows and what it sends.

An agent is an Open WebUI model row, so almost every bug here is a shape bug:
the wrong toolIds, instructions in the wrong place, or somebody else's agent
appearing in your list. Those are invisible to a test that reads copy, so the
page is rendered and driven.

The API is stubbed. That is a known blind spot and it is why the plan also
requires a real create-and-delete round trip during verification: a stub
answers whatever it is asked, which is exactly how a card requesting thumb.png
from a route serving thumb.jpg passed a full round of tests.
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

ME = "user-me"
OTHER = "user-someone-else"

# A name that runs script if the page ever stops escaping. Owned by ME: the
# page no longer lists anything belonging to anyone else, and an agent that is
# never rendered cannot prove the name was escaped.
HOSTILE_NAME = '<img src=x onerror="window.__pwned=1">'

# Flat rows, which is the shape GET /api/v1/models/list returns. gpt-4o-mini is
# a plain base model: it has no base_model_id, so /list never returns it, while
# /api/models does. Both envelopes below are derived from this one list so the
# stub cannot drift away from what the server actually sends.
MODELS = [
    {"id": "gpt-4o-mini", "name": "gpt-4o-mini", "user_id": None,
     "base_model_id": None, "params": {}, "meta": {},
     "access_grants": [], "is_active": True, "write_access": False,
     "created_at": 1, "updated_at": 1, "user": None},
    # The free-model router. Selectable, and the reason Ada failed 409 times
    # in forty hours, so the form has to say something about it.
    {"id": "auto_router.auto", "name": "Auto (Free)", "user_id": None,
     "base_model_id": None, "params": {}, "meta": {},
     "access_grants": [], "is_active": True, "write_access": False,
     "created_at": 7, "updated_at": 7, "user": None},
    {"id": "agent-mine-a1b2", "name": "Researcher",
     "user_id": ME, "base_model_id": "gpt-4o-mini",
     "params": {"system": "You research things carefully."},
     "meta": {"description": "mine", "toolIds": ["server:mcp-proxy"],
              "role": "Project manager", "skillIds": ["daily-standup"]},
     "access_grants": [], "is_active": True, "write_access": True,
     "created_at": 2, "updated_at": 2,
     "user": {"id": ME, "name": "Me", "email": "me@example.com"}},
    # A second agent owned by ME. Without it, "delete the agent that was
    # clicked" and "delete the first agent in the list" are indistinguishable,
    # and a mutant that always deletes state.agents[0] passes.
    {"id": "agent-mine-second-c5d6", "name": "Secondagent",
     "user_id": ME, "base_model_id": "gpt-4o-mini",
     "params": {"system": "You do the second thing."},
     "meta": {"description": "mine too", "toolIds": []},
     "access_grants": [], "is_active": True, "write_access": True,
     "created_at": 6, "updated_at": 6,
     "user": {"id": ME, "name": "Me", "email": "me@example.com"}},
    {"id": "agent-shared-c3d4", "name": "Summariser",
     "user_id": OTHER, "base_model_id": "gpt-4o-mini",
     "params": {"system": "You summarise meetings."},
     # A wildcard read grant is what actually makes an agent visible to
     # everybody, and it is what the page reads to show the shared badge.
     # A ready-made agent also stores its instructions in meta, because the
     # list endpoint blanks params for anyone without write access and that is
     # every user except its owner. Task 8 writes both.
     "meta": {"description": "platform", "toolIds": [],
              "role": "Meeting notes",
              "agent_instructions": "You summarise meetings."},
     "access_grants": [{"principal_type": "user", "principal_id": "*",
                        "permission": "read"}],
     "is_active": True, "write_access": False,
     "created_at": 3, "updated_at": 3,
     "user": {"id": OTHER, "name": "Someone", "email": "other@example.com"}},
    # A ready-made agent whose instructions cannot be read at all: params is
    # blanked because it is read-only, and nobody wrote the meta copy. The
    # duplicate button must say so rather than hand back an empty box.
    {"id": "agent-bare-9999", "name": "Bare Agent",
     "user_id": OTHER, "base_model_id": "gpt-4o-mini",
     "params": {"system": "Unreadable to anyone but the owner."},
     "meta": {"description": "bare", "toolIds": []},
     "access_grants": [], "is_active": True, "write_access": False,
     "created_at": 5, "updated_at": 5,
     "user": {"id": OTHER, "name": "Someone", "email": "other@example.com"}},
    {"id": "agent-hostile-e5f6", "name": HOSTILE_NAME,
     "user_id": ME, "base_model_id": "gpt-4o-mini",
     "params": {"system": HOSTILE_NAME},
     # A hostile ROLE as well as a hostile name: the role is free text the
     # owner types, and it goes through the same innerHTML as the name.
     "meta": {"description": "hostile", "toolIds": [], "role": HOSTILE_NAME},
     "access_grants": [], "is_active": True, "write_access": False,
     "created_at": 4, "updated_at": 4,
     "user": {"id": ME, "name": "Me", "email": "me@example.com"}},
]


def _models_list_envelope(rows):
    """What GET /api/v1/models/list sends: paged items plus the full count.

    /list only returns models that have a base_model_id, so the base models
    are not in it. That is why the page still needs /api/models as well.

    It also BLANKS params for any row the caller cannot write. Modelling that
    here is the whole reason the duplicate fallback can be tested: without it
    the stub would hand back instructions the real server never sends, and
    "Duplicate to my own" would look like it worked while copying nothing.
    """
    items = []
    for r in rows:
        if not r.get("base_model_id"):
            continue
        row = dict(r)
        if not row.get("write_access"):
            row["params"] = {}
        items.append(row)
    return {"items": items, "total": len(items)}


def _api_models_envelope(rows):
    """What GET /api/models sends: the row nested under `info`, with `params`
    deleted server side.

    Neither user_id nor params.system exists at the top level here, which is
    exactly the shape the page used to read and why every agent landed in the
    wrong bucket with a blank preview while all five tests passed.
    """
    out = []
    for row in rows:
        info = {k: v for k, v in row.items() if k != "params"}
        out.append({"id": row["id"], "name": row["name"], "object": "model",
                    "created": row.get("created_at", 0), "owned_by": "openai",
                    "preset": True, "connection_type": None,
                    "actions": [], "filters": [], "tags": [], "info": info})
    return {"data": out}


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


# Chrome refuses these ports (net::ERR_UNSAFE_PORT). Windows hands out low
# ports too: a run on 2026-12-18 got 1720 and the test errored at setup.
_UNSAFE_PORTS = {1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
                 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080}


def _server(handler):
    for _ in range(20):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        if srv.server_address[1] > 1023 and srv.server_address[1] not in _UNSAFE_PORTS:
            return srv
        srv.server_close()
    raise RuntimeError("no port Chrome will open")


@pytest.fixture
def page(browser, tmp_path):
    shutil.copy(STATIC / "agents.html", tmp_path / "agents.html")

    # Served over HTTP rather than opened as a file. Chromium's Fetch API
    # refuses a file:// URL outright, so on a file:// page the page's own
    # /api/... calls never reach page.route and the list renders empty no
    # matter what the stub was told to answer.
    html = (tmp_path / "agents.html").read_bytes()
    # The Preview tab mounts the visitor's real bubble (2026-12-18).
    bubble = (STATIC / "sitebot.js").read_bytes()

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):                                    # noqa: N802
            js = "/sitebot.js" in self.path
            body = bubble if js else html
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript" if js else "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = _server(Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    pg = browser.new_page(viewport={"width": 1500, "height": 1000})
    pg.set_default_timeout(5000)

    sent = []
    sitebots = []
    webhooks = []
    pg_extra_actions = []

    def route(r):
        url = r.request.url
        if "/api/v1/auths/" in url:
            body = {"id": ME, "email": "me@example.com"}
        # Page infrastructure, not something the user did. These are answered
        # but deliberately NOT recorded in `sent`, because several tests below
        # assert `sent == []` to prove a form did not submit, and every page
        # load calls both of these.
        elif "/agents/activity" in url:
            body = {"activity": {}}
        # The live feed the conversation list reads opens on every load as
        # well. 204 tells an EventSource to stop for good, so it asks once.
        elif "/agents/stream" in url:
            r.fulfill(status=204, body="")
            return
        # The memory counts poll is infrastructure for the same reason: it
        # runs on every render, so recording it would leave a GET in `sent`
        # before any test has clicked anything. Matched on the exact path and
        # on GET, so a read or a forget aimed at ONE agent still falls
        # through to the catch-all and is recorded, because those are things
        # the user did.
        elif (url.rstrip("/").endswith("/api/tasks/agents/memory")
                and r.request.method == "GET"):
            body = {"counts": {}}
        # Each agent's website (2026-12-16) is read on every render too, so
        # its GETs are infrastructure like the memory counts. Making one is
        # something the user did, and is recorded.
        elif "/api/tasks/sitebots" in url and r.request.method == "GET":
            body = ({"actions": ACTIONS + pg_extra_actions} if url.endswith("/actions")
                    else ACTION_TOOLS if url.endswith("/action-tools")
                    else {"webhooks": list(webhooks)} if url.endswith("/webhooks")
                    else {"bots": list(sitebots)})
        elif url.endswith("/try-fill"):
            sent.append({"url": url, "method": "POST", "body": r.request.post_data})
            body = {"args": {"name": "Ana Cruz, Saturday", "description": "Tasting request",
                             "list_id": "list-123"}}
        # Saved webhooks (2026-12-17): every change is something the user did.
        elif "/webhooks" in url:
            sent.append({"url": url, "method": r.request.method, "body": r.request.post_data})
            wid = url.split("/webhooks/")[1].split("/")[0] if "/webhooks/" in url else ""
            if url.endswith("/test"):
                body = {"said": "Sent. Your server answered 200."}
            elif r.request.method == "POST":
                webhooks.append(dict(json.loads(r.request.post_data), id="hook-%d" % len(webhooks),
                                     secret="sbw_x", used_by=0))
                body = webhooks[-1]
            elif r.request.method == "PATCH":
                hit = [w for w in webhooks if w["id"] == wid][0]
                hit.update(json.loads(r.request.post_data))
                body = hit
            else:
                gone = [w for w in webhooks if w["id"] == wid][0]
                webhooks.remove(gone)
                body = {"deleted": True, "used_by": gone["used_by"]}
        # The chatbot itself (2026-12-18): saved, read again, and tried.
        elif "/api/tasks/sitebots/" in url and url.rstrip("/").split("/")[-1] in ("ask", "reread") \
                or ("/api/tasks/sitebots/" in url and r.request.method == "PATCH"
                    and "/actions" not in url):
            sent.append({"url": url, "method": r.request.method, "body": r.request.post_data})
            if url.endswith("/ask"):
                body = {"answer": "We open at 7am.", "offer_contact": False}
            elif url.endswith("/reread"):
                body = {"facts": "Fresh facts from the site.", "pages_read": 3, "pages": []}
            else:
                changes = json.loads(r.request.post_data)
                bot = sitebots[0]
                bot.update(changes)
                body = bot
        elif url.endswith("/api/tasks/sitebots") and r.request.method == "POST":
            made = json.loads(r.request.post_data)
            sent.append({"url": url, "method": "POST", "body": r.request.post_data})
            sitebots.append(dict(SITEBOT, agent_id=made["agent_id"]))
            body = sitebots[-1]
        elif "/agents/seed" in url:
            body = {"seeded": False, "created": 0}
        elif "/agents/skills" in url:
            body = {"skills": SKILLS}
        elif "/agents/tools" in url:
            body = {"tools": [
                {"id": t, "label": t, "connected": True, "connect_url": ""}
                for t in ("gmail", "calendar", "gdrive", "documents",
                          "excel_creator", "executive_dashboard", "remember")
            ]}
        elif "/api/v1/models/list" in url:
            body = _models_list_envelope(MODELS)
        elif "/api/models" in url or url.rstrip("/").endswith("/api/v1/models"):
            body = _api_models_envelope(MODELS)
        else:
            sent.append({"url": url, "method": r.request.method,
                         "body": r.request.post_data})
            body = {"ok": True}
        r.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body))

    pg.route("**/api/**", route)
    pg.goto("http://127.0.0.1:%d/agents.html" % srv.server_address[1])
    pg.wait_for_function("() => window.__aiuiAgents && window.__aiuiAgents.ready")
    pg.sent = sent
    pg.sitebots = sitebots
    pg.webhooks = webhooks
    pg.extra_actions = pg_extra_actions
    yield pg
    pg.close()
    srv.shutdown()


def test_your_own_agent_is_listed(page):
    """Once as a card and, since Phase 1 (2026-10-08), once as a row in the
    conversation list. It used to count one element page-wide, which the
    list's row now makes two."""
    assert page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]').count() == 1
    assert page.locator(
        '#roster-list .roster-row[data-agent-id="agent-mine-a1b2"]').count() == 1


def test_the_base_model_is_not_listed_as_an_agent(page):
    """gpt-4o-mini is a model, not an agent. Only ids we minted are agents."""
    assert page.locator('[data-agent-id="gpt-4o-mini"]').count() == 0


def test_a_card_shows_the_agent_it_stands_for(page):
    """The partition being right says nothing about the card being right: a
    card whose title and instructions never render passes every other test
    in this file."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    assert card.locator(".card-title").inner_text() == "Researcher"
    assert "You research things carefully." in card.locator(".card-sys").inner_text()
    assert [e.get_attribute("data-agent-id")
            for e in page.locator("#my-agents [data-agent-id]").all()] == [
        "agent-mine-a1b2", "agent-mine-second-c5d6", "agent-hostile-e5f6"]


def test_a_hostile_agent_name_is_shown_as_text_not_run(page):
    """The card is built with innerHTML, so the only thing between a name
    somebody else chose and script running in your session is esc()."""
    card = page.locator('[data-agent-id="agent-hostile-e5f6"]')
    title = card.locator(".card-title")
    assert not page.evaluate("window.__pwned"), "the name executed"
    assert title.inner_text() == HOSTILE_NAME
    assert title.locator("img").count() == 0
    assert card.locator(".card-sys").locator("img").count() == 0


# --- creating one ---------------------------------------------------------

# What the server really sends when an id is taken. Measured on production: it
# is a 401 with this detail, not a 400 and not a 409, so a retry that keys on
# the status code alone never fires.
DUPLICATE_ID_BODY = json.dumps({"detail": "Uh-oh! This model id is already "
                                "registered. Please choose another model id "
                                "string."})


def _open_form(page):
    page.locator("#new-agent").click()
    page.wait_for_selector("#agent-form", state="visible")
    # Skills are collapsed by default now, so every test that touches one has
    # to open the panel the way a person does. That collapsed default is
    # asserted in test_agents_tools_live.py, so opening it here hides nothing:
    # this file is about what the skills list does once you are in it.
    toggle = page.locator("#skills-toggle")
    if toggle.count() and toggle.get_attribute("aria-expanded") != "true":
        toggle.click()
        page.wait_for_selector("#skills-panel", state="visible")


def _fill(page, name="Researcher", instructions="Research carefully."):
    _open_form(page)
    page.fill("#agent-name", name)
    page.fill("#agent-instructions", instructions)


def test_the_form_refuses_an_empty_name(page):
    _fill(page, name="", instructions="Something.")
    page.locator("#agent-save").click()
    assert page.locator("#form-error").inner_text().strip() != ""
    assert page.sent == [], "it sent a request despite an invalid form"


def test_the_form_refuses_empty_instructions(page):
    _fill(page, name="Researcher", instructions="")
    page.locator("#agent-save").click()
    assert page.locator("#form-error").inner_text().strip() != ""
    assert page.sent == []


def test_instructions_over_the_limit_are_refused_in_the_form(page):
    _fill(page, instructions="x" * 4001)
    page.locator("#agent-save").click()
    assert "4000" in page.locator("#form-error").inner_text()
    assert page.sent == []


def test_a_saved_agent_sends_the_instructions_as_params_system(page):
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    body = json.loads(page.sent[-1]["body"])
    assert body["params"]["system"] == "Research carefully."
    assert body["name"] == "Researcher"
    assert body["id"].startswith("agent-researcher-")


def test_the_connected_apps_switch_adds_the_proxy_tool(page):
    _fill(page)
    page.check("#use-my-apps")   # already on by default; explicit on purpose
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert json.loads(page.sent[-1]["body"])["meta"]["toolIds"] == ["server:mcp-proxy"]


def test_an_id_collision_is_retried_once_with_a_new_suffix(page):
    """The id is a primary key across every model on the platform, and four hex
    characters can collide. The server reports the collision as a 401 carrying
    that detail, not as a 400 or a 409, so the stub sends the real thing."""
    seen = []

    def once(route):
        seen.append(route.request.post_data)
        if len(seen) == 1:
            route.fulfill(status=401, content_type="application/json",
                          body=DUPLICATE_ID_BODY)
        else:
            route.fulfill(status=200, content_type="application/json",
                          body='{"ok": true}')

    page.route("**/api/v1/models/create", once)
    _fill(page)
    page.locator("#agent-save").click()
    page.wait_for_timeout(500)
    assert len(seen) == 2, "it gave up instead of retrying"
    assert json.loads(seen[0])["id"] != json.loads(seen[1])["id"]
    assert page.locator("#form-error").inner_text().strip() == ""


def test_a_real_401_is_not_mistaken_for_a_collision(page):
    """A genuine permission failure must not be retried forever, and must say
    something a user can act on rather than the duplicate-id message."""
    seen = []

    def denied(route):
        seen.append(route.request.post_data)
        route.fulfill(status=401, content_type="application/json",
                      body=json.dumps({"detail": "401 Unauthorized"}))

    page.route("**/api/v1/models/create", denied)
    _fill(page)
    page.locator("#agent-save").click()
    page.wait_for_timeout(500)
    assert len(seen) == 1, "a plain 401 was retried as if the id were taken"
    assert page.locator("#form-error").inner_text().strip() != ""


def test_a_failed_save_keeps_what_the_user_typed(page):
    """Losing four paragraphs of instructions to a network blip is the worst
    thing this page can do."""
    _fill(page, instructions="Something I spent time on.")
    page.route("**/api/v1/models/create", lambda r: r.abort())
    page.locator("#agent-save").click()
    page.wait_for_timeout(400)
    assert page.input_value("#agent-instructions") == "Something I spent time on."
    assert page.locator("#form-error").inner_text().strip() != ""


def test_saving_closes_the_form_and_a_failure_leaves_it_open(page):
    """The form staying open on failure is what keeps the typed instructions
    reachable, so it is worth asserting rather than assuming."""
    _fill(page)
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert page.locator("#agent-form").is_visible() is False

    page.route("**/api/v1/models/create", lambda r: r.abort())
    _fill(page, instructions="Kept text.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(400)
    assert page.locator("#agent-form").is_visible() is True


# --- editing, deleting, duplicating ---------------------------------------


def test_edit_loads_the_existing_instructions(page):
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    assert page.input_value("#agent-instructions") == "You research things carefully."
    assert page.input_value("#agent-name") == "Researcher"


def test_edit_keeps_the_same_id(page):
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.fill("#agent-instructions", "Changed.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    sent = page.sent[-1]
    assert "agent-mine-a1b2" in sent["url"], "edit did not target the existing agent"
    assert json.loads(sent["body"])["id"] == "agent-mine-a1b2"


def test_delete_asks_first(page):
    page.on("dialog", lambda d: d.dismiss())
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="more"]').click()
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="delete"]').click()
    page.wait_for_timeout(300)
    assert page.sent == [], "it deleted without asking"


def test_delete_sends_the_id(page):
    """The id goes in the query string as well as the body. That is the shape
    proved against the live API; a body-only delete was never verified, and a
    stub would accept either."""
    page.on("dialog", lambda d: d.accept())
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="more"]').click()
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="delete"]').click()
    page.wait_for_timeout(300)
    sent = page.sent[-1]
    assert "/model/delete" in sent["url"]
    assert "agent-mine-a1b2" in sent["url"]
    assert json.loads(sent["body"]) == {"id": "agent-mine-a1b2"}


def test_deleting_one_agent_does_not_touch_another(page):
    page.on("dialog", lambda d: d.accept())
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="more"]').click()
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="delete"]').click()
    page.wait_for_timeout(300)
    assert "agent-shared-c3d4" not in page.sent[-1]["url"]


def test_duplicate_carries_the_tools_across(page):
    """A copy that silently loses the tools is not a copy."""
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="duplicate"]').count()
    # agent-mine-a1b2 is yours, so it offers Edit rather than Duplicate. Drive
    # the function directly for the tool-carrying case.
    page.evaluate(
        "() => window.__aiuiAgents.openForm("
        "  window.__aiuiAgents.state.agents.find(a => a.id === 'agent-mine-a1b2'))")
    page.wait_for_selector("#agent-form", state="visible")
    assert page.is_checked("#use-my-apps"), "the proxy tool was dropped"


def test_the_list_pages_until_it_has_everything(page):
    """/list returns at most 30 rows per page. Without paging, the thirty first
    agent onward simply vanish, with no error anywhere."""
    import urllib.parse

    many = [{"id": "agent-many-%02d" % i, "name": "Agent %02d" % i,
             "user_id": ME, "base_model_id": "gpt-4o-mini",
             "params": {"system": "Instructions %02d" % i},
             "meta": {"description": "many", "toolIds": []},
             "access_grants": [], "is_active": True, "write_access": True,
             "created_at": i, "updated_at": i,
             "user": {"id": ME, "name": "Me", "email": "me@example.com"}}
            for i in range(35)]

    def paged(route):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        n = int((q.get("page") or ["1"])[0])
        chunk = many[(n - 1) * 30:n * 30]
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"items": chunk, "total": len(many)}))

    page.route("**/api/v1/models/list*", paged)
    page.evaluate("() => window.__aiuiAgents.load()")
    page.wait_for_timeout(700)

    assert page.locator("#my-agents [data-agent-id]").count() == 35
    assert page.locator("#mine-count").inner_text() == "35"
    assert page.locator("#page-error").is_hidden()


def test_delete_targets_the_agent_whose_button_was_clicked(page):
    """With one owned agent, "delete the clicked agent" and "delete the first
    agent" look identical. This deletes the SECOND one."""
    page.on("dialog", lambda d: d.accept())
    page.locator('[data-agent-id="agent-mine-second-c5d6"] [data-act="more"]').click()
    page.locator('[data-agent-id="agent-mine-second-c5d6"] [data-act="delete"]').click()
    page.wait_for_timeout(300)
    sent = page.sent[-1]
    assert json.loads(sent["body"]) == {"id": "agent-mine-second-c5d6"}
    assert "agent-mine-a1b2" not in sent["url"]


def test_the_confirm_names_the_agent_being_deleted(page):
    """A confirm naming the wrong agent is worse than none: it invites a yes."""
    seen = []
    page.on("dialog", lambda d: (seen.append(d.message), d.dismiss()))
    page.locator('[data-agent-id="agent-mine-second-c5d6"] [data-act="more"]').click()
    page.locator('[data-agent-id="agent-mine-second-c5d6"] [data-act="delete"]').click()
    page.wait_for_timeout(300)
    assert seen and "Secondagent" in seen[0]


def test_editing_then_creating_does_not_overwrite_the_edited_agent(page):
    """editingId is shared across both paths. If it survives a cancelled edit,
    the next new agent silently updates the one that was open."""
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.locator("#agent-cancel").click()

    _fill(page, name="Brandnew", instructions="Fresh instructions.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    sent = page.sent[-1]
    assert sent["url"].endswith("/create"), "it updated the agent that was open"
    assert json.loads(sent["body"])["id"] != "agent-mine-a1b2"


def test_a_save_always_sends_a_base_model(page):
    """A row with no base model is dropped by the list endpoint, so the agent
    would exist and never be shown again. Since 2026-10-27 the base is the
    IO pipe, so @mentioning the agent in the main chat runs our loop, and
    the model picked is meta.llm (agent_llm.py)."""
    _fill(page)
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    body = json.loads(page.sent[-1]["body"])
    assert body["base_model_id"] == "io.io"
    assert body["meta"]["llm"] == "gpt-4o-mini"


def test_an_agent_on_the_pipe_shows_and_keeps_its_language_model(page):
    """An agent made since 2026-10-27: base io.io, model in meta.llm. The
    card and the form show the model, not the pipe, and an edit keeps it."""
    page.evaluate(
        "() => { const a = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-mine-a1b2');"
        " a.base_model_id = 'io.io'; a.meta = Object.assign({}, a.meta, {llm: 'gpt-4o-mini'});"
        " window.__aiuiAgents.render(); }")
    card = page.locator('.card[data-agent-id="agent-mine-a1b2"]')
    assert "io.io" not in card.inner_text()
    assert "gpt-4o-mini" in card.inner_text()
    card.locator('[data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.wait_for_timeout(150)
    assert page.locator("#agent-base").input_value() == "gpt-4o-mini"
    assert not page.locator("#model-warn").is_visible()
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    body = json.loads(page.sent[-1]["body"])
    assert body["base_model_id"] == "io.io" and body["meta"]["llm"] == "gpt-4o-mini"


def test_the_form_refuses_to_save_with_no_model_to_pick(page):
    """If every base model has vanished from the account, refuse rather than
    post an empty base_model_id and lose the agent."""
    _open_form(page)
    # Clear it AFTER opening: openForm repopulates the dropdown every time.
    page.evaluate("() => { document.getElementById('agent-base').innerHTML = ''; }")
    page.fill("#agent-name", "Nomodel")
    page.fill("#agent-instructions", "Something.")
    before = len(page.sent)
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert len(page.sent) == before, "it saved with no base model"
    assert page.locator("#form-error").inner_text().strip() != ""


def test_a_save_keeps_the_readable_copy_of_the_instructions(page):
    """The ready-made agents are owned by an admin, who can edit them here. If
    a save dropped meta.agent_instructions, every other user would lose both
    the card preview and the duplicate button on them."""
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    meta = json.loads(page.sent[-1]["body"])["meta"]
    assert meta["agent_instructions"] == "Research carefully."


def test_a_stale_error_banner_does_not_survive_a_good_reload(page):
    page.evaluate("""() => {
      var el = document.getElementById('page-error');
      el.textContent = 'Could not load your agents.';
      el.hidden = false;
    }""")
    page.evaluate("() => window.__aiuiAgents.load()")
    page.wait_for_timeout(500)
    assert page.locator("#page-error").is_hidden()


# --- the page as somebody actually looks at it ----------------------------


def test_a_long_instruction_is_not_cut_mid_word(page):
    """The first version sliced at a fixed 180 characters and then line
    clamped on top, so real cards ended "Say plainly when you could not f"."""
    text = page.locator(
        '#my-agents [data-agent-id="agent-mine-a1b2"] .card-sys').inner_text()
    assert text, "the preview is empty"
    tail = text.rstrip().rstrip("\u2026").rstrip()
    assert not tail.endswith(" "), "trailing space before the ellipsis"
    # Whatever survives must be whole words, so the last chunk has to appear in
    # the source as a complete word.
    source = "You research things carefully."
    assert tail.split()[-1] in source.split() or tail in source


def test_the_card_says_what_the_agent_can_reach(page):
    """Tools are the whole point of an agent, and the card showed none.

    The connected-apps chip is gone on purpose: it named a tool id where what
    a person actually wants is the scope, so the card leads with that instead
    and no longer repeats server:mcp-proxy as though it were a tool.
    """
    chips = page.locator(
        '#my-agents [data-agent-id="agent-mine-a1b2"] .chip').all_inner_texts()
    # Since 2026-10-28 every agent's tools are picked per message, so the
    # card says that rather than listing a limit that no longer exists.
    assert "Tools: automatic" in chips, chips
    assert "Your connected apps" not in chips, chips


def test_an_agent_with_no_tools_says_so(page):
    # agent-mine-second-c5d6 carries toolIds: []. It used to check a shared
    # agent, and nothing shared is listed any more.
    chips = page.locator(
        '[data-agent-id="agent-mine-second-c5d6"] .chip').all_inner_texts()
    # Since 2026-10-28 no agent has a list of its own to be empty: its
    # tools are picked for each message from everything connected.
    assert chips == ["Tools: automatic"], chips


def test_search_narrows_the_list(page):
    page.fill("#agent-search", "research")
    page.wait_for_timeout(200)
    ids = [e.get_attribute("data-agent-id")
           for e in page.locator("#my-agents [data-agent-id]").all()]
    assert ids == ["agent-mine-a1b2"], ids


def test_search_matches_the_instructions_too(page):
    """People remember what an agent does long before they remember its name."""
    page.fill("#agent-search", "research things carefully")
    page.wait_for_timeout(200)
    assert page.locator(
        '#my-agents [data-agent-id="agent-mine-a1b2"]').count() == 1


def test_a_search_with_no_hits_does_not_claim_you_have_no_agents(page):
    """Telling somebody they have no agents when they have twenty is how you
    get a duplicate created."""
    page.fill("#agent-search", "zzzz-nothing-matches")
    page.wait_for_timeout(200)
    assert page.locator("#no-match").is_visible()
    assert page.locator("#mine-empty").is_hidden()
    assert page.locator("#mine-count").inner_text() == "3"


def test_clearing_the_search_brings_everything_back(page):
    page.fill("#agent-search", "zzzz")
    page.wait_for_timeout(200)
    page.fill("#agent-search", "")
    page.wait_for_timeout(200)
    assert page.locator("#my-agents [data-agent-id]").count() == 3
    assert page.locator("#no-match").is_hidden()


def test_the_hostile_name_cannot_escape_through_the_avatar(page):
    """The avatar is built from the name, so it is a second interpolation of
    attacker controlled text into innerHTML."""
    card = page.locator('[data-agent-id="agent-hostile-e5f6"]')
    assert not page.evaluate("window.__pwned")
    assert card.locator(".avatar img").count() == 0


def test_an_edit_sends_access_grants_so_the_save_does_not_500(page):
    """The update endpoint revalidates the payload and requires this to be a
    list. Leaving it out sends null, fails validation, and comes back as a bare
    500, which is why editing an agent did not work at all."""
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.fill("#agent-instructions", "Changed.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    body = json.loads(page.sent[-1]["body"])
    assert isinstance(body.get("access_grants"), list), body


def test_editing_a_shared_agent_keeps_it_shared(page):
    """An empty list is what makes an agent private. Resetting it on save
    would quietly unshare a ready made agent from everybody, and its owner is
    the only person who can do that damage."""
    page.evaluate("""() => {
      var a = window.__aiuiAgents.state.agents.find(x => x.id === 'agent-mine-a1b2');
      a.access_grants = [{principal_type: 'user', principal_id: '*',
                          permission: 'read'}];
      window.__aiuiAgents.render();
    }""")
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.fill("#agent-instructions", "Changed.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    grants = json.loads(page.sent[-1]["body"])["access_grants"]
    assert any(g.get("principal_id") == "*" for g in grants), grants


def test_a_new_agent_is_created_with_no_grants(page):
    """No grant is what private means."""
    _fill(page)
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert json.loads(page.sent[-1]["body"])["access_grants"] == []


@pytest.mark.parametrize("bad", ["Research Agent", "my agent", "a", "1jack",
                                 "jack!", "way-too-long-a-name-for-an-agent"])
def test_a_name_that_cannot_be_said_in_a_sentence_is_refused(page, bad):
    """The name is how you reach the agent in a chat, so it has to be one
    plain word."""
    _open_form(page)
    page.fill("#agent-name", bad)
    page.fill("#agent-instructions", "Something.")
    before = len(page.sent)
    page.locator("#agent-save").click()
    page.wait_for_timeout(250)
    assert len(page.sent) == before, "it saved a name you cannot say"
    assert page.locator("#form-error").inner_text().strip() != ""


def test_the_skeleton_is_gone_once_the_agents_are_in(page):
    """It stands in for the cards while two round trips and a paged list are
    in flight. Leaving it up afterwards would be worse than never showing it."""
    assert page.locator("#agents-skeleton").is_hidden()
    assert page.locator("#my-agents [data-agent-id]").count() > 0


def test_the_skeleton_is_hidden_even_when_the_load_fails(page):
    """A failed load must not leave the page shimmering forever underneath an
    error message. This is why it is hidden in a finally, not after render."""
    page.route("**/api/v1/models/list*", lambda r: r.abort())
    page.evaluate("() => { document.getElementById('agents-skeleton').hidden = false; }")
    page.evaluate("() => window.__aiuiAgents.load()")
    page.wait_for_timeout(500)

    assert page.locator("#agents-skeleton").is_hidden()
    assert page.locator("#page-error").is_visible()


def test_the_skeleton_is_in_the_markup_not_drawn_by_script(page):
    """It has to be on screen before any script runs, which is the whole point:
    the wait it covers starts before the first fetch."""
    import re as _re
    html = pathlib.Path(STATIC / "agents.html").read_text(encoding="utf-8")
    assert 'id="agents-skeleton"' in html
    assert html.count("skeleton sk-avatar") >= 3, "expected several placeholder cards"


def test_the_shimmer_stops_for_reduced_motion(page):
    """An animation that never stops is exactly what that setting is for."""
    html = pathlib.Path(STATIC / "agents.html").read_text(encoding="utf-8")
    assert "prefers-reduced-motion" in html


# Removed with the Ready-made section: nothing is shared any more, so there is
# no group for other people's agents and nothing to duplicate into your own.
# The page lists only what you own, because Open WebUI hands an admin every
# user's models whatever their grants.
# Gone: test_a_platform_agent_appears_in_its_own_group, test_a_platform_agent_offers_no_delete, test_someone_elses_agent_is_not_in_your_list, test_a_shared_agent_is_marked_and_a_private_one_is_not, test_duplicate_opens_a_new_agent_with_the_copied_instructions, test_duplicate_says_so_when_the_instructions_cannot_be_copied, test_duplicate_saves_as_a_new_agent_not_over_the_original, test_duplicate_keeps_the_source_base_model, test_duplicate_suggests_a_name_that_can_be_saved


def test_someone_elses_agent_is_never_rendered(page):
    """Open WebUI hands an admin every model whatever its grants, so the
    listing this page receives can contain other people's private agents. It
    used to show them under Ready-made with a Duplicate button. Nothing that
    is not yours may appear anywhere on the page."""
    ids = [e.get_attribute("data-agent-id")
           for e in page.locator("[data-agent-id]").all()]
    assert "agent-shared-c3d4" not in ids, ids
    assert "agent-private-other" not in ids, ids
    assert all(i and i.startswith(("agent-mine", "agent-hostile")) for i in ids), ids


# --- is the agent working, and how long did it take -----------------------

def _activity(page, payload):
    """Re-answer the activity route, then make the page ask again."""
    page.route("**/api/tasks/agents/activity", lambda r: r.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"activity": payload})))
    page.evaluate("() => window.__aiuiAgents.render()")
    page.wait_for_timeout(400)


def test_a_working_agent_says_so_with_its_elapsed_time(page):
    page = page
    _activity(page, {"agent-mine-a1b2": {
        "state": "working", "running_for_seconds": 14,
        "last_run_at": "2026-08-28T12:00:00+00:00", "source": "schedule"}})
    line = page.locator('[data-activity-for="agent-mine-a1b2"]')
    assert "Working" in line.inner_text()
    assert "14s" in line.inner_text()


def test_an_agent_that_has_never_run_says_nothing(page):
    """Calling something idle when it has never done anything reads as a
    status. Saying nothing reads as new, which is what it is."""
    page = page
    _activity(page, {})
    assert page.locator(
        '[data-activity-for="agent-mine-a1b2"]').inner_text().strip() == ""


def _dot_state(page):
    """The class the activity line is wearing, which is what colours the dot."""
    return page.locator(
        '[data-activity-for="agent-mine-a1b2"]').get_attribute("class")


def test_the_dot_is_green_while_a_run_is_in_flight(page):
    page = page
    _activity(page, {"agent-mine-a1b2": {
        "state": "working", "running_for_seconds": 5,
        "last_run_at": "2026-08-28T12:00:00+00:00", "source": "schedule"}})
    assert "working" in _dot_state(page)


def test_an_agent_that_never_ran_wears_no_state_colour(page):
    page = page
    _activity(page, {})
    klass = _dot_state(page)
    assert "idle" not in klass and "blocked" not in klass         and "working" not in klass


# --- the role -------------------------------------------------------------

# Ralph asked for this looking at his own two cards: a name and a model id
# tell you nothing about what an agent is for. The role is typed by the owner,
# shows under the name, and reaches the agent's brief.

def test_a_card_shows_the_role_under_the_name(page):
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    assert card.locator(".card-role").inner_text() == "Project manager"
    assert card.locator(".card-heading .card-model").count() == 0, (
        "the model id should give up the subtitle line to the role")


def test_the_model_is_still_on_the_card_when_a_role_took_its_line(page):
    """Demoted, not deleted. Which model an agent runs on is what you look at
    when one of them is being slow or stupid."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    assert "gpt-4o-mini" in card.inner_text()


def test_an_agent_with_no_role_still_shows_its_model(page):
    """Every agent that existed before this field has no role. Their cards
    must not lose a line, or the change looks like breakage."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-second-c5d6"]')
    assert card.locator(".card-role").count() == 0
    assert card.locator(".card-heading .card-model").inner_text() == "gpt-4o-mini"


def test_a_hostile_role_is_shown_as_text_not_run(page):
    card = page.locator('[data-agent-id="agent-hostile-e5f6"]')
    role = card.locator(".card-role")
    assert not page.evaluate("window.__pwned"), "the role executed"
    assert role.inner_text() == HOSTILE_NAME
    assert role.locator("img").count() == 0


def test_a_saved_agent_sends_its_role(page):
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.fill("#agent-role", "Project manager")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert json.loads(page.sent[-1]["body"])["meta"]["role"] == "Project manager"


def test_leaving_the_role_blank_writes_no_role(page):
    """Optional means optional. An empty string stored as a role would read
    back as a role somebody chose, and the brief would interpolate nothing
    into a sentence built to hold something."""
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert "role" not in json.loads(page.sent[-1]["body"])["meta"]


def test_clearing_the_role_on_an_edit_removes_it(page):
    _open = page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]')
    _open.click()
    page.wait_for_selector("#agent-form", state="visible")
    page.fill("#agent-role", "")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert "role" not in json.loads(page.sent[-1]["body"])["meta"]


def test_edit_loads_the_existing_role(page):
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    assert page.input_value("#agent-role") == "Project manager"


def test_a_new_form_does_not_inherit_the_last_agents_role(page):
    """openForm fills every field from the agent or blanks it. A field added
    to the form and forgotten here carries the previous agent's value into a
    new one, which is how the access radios broke once already."""
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.locator("#agent-cancel").click()
    _open_form(page)
    assert page.input_value("#agent-role") == ""


def test_the_role_field_caps_what_can_be_typed(page):
    _open_form(page)
    assert page.get_attribute("#agent-role", "maxlength") == "32"


def test_duplicating_an_agent_carries_its_role(page):
    """A copy of a project manager is a project manager. Every other field on
    this form is carried across; a role left behind would be the one thing
    silently lost."""
    # Driven directly, the same way test_duplicate_carries_the_tools_across
    # does: the page lists only your own agents now, so the Duplicate button
    # has no card to sit on.
    page.evaluate(
        "() => window.__aiuiAgents.duplicate("
        "  window.__aiuiAgents.state.agents.find("
        "    a => a.id === 'agent-shared-c3d4'))")
    page.wait_for_selector("#agent-form", state="visible")
    assert page.input_value("#agent-role") == "Meeting notes"


def test_search_finds_an_agent_by_its_role(page):
    """The role is now the most human thing on the card, so it is the word
    somebody will type when they cannot remember which one is which."""
    page.fill("#agent-search", "project manager")
    page.wait_for_timeout(200)
    shown = [e.get_attribute("data-agent-id")
             for e in page.locator("#my-agents [data-agent-id]").all()]
    assert shown == ["agent-mine-a1b2"]


# --- ready, needs you, failed ----------------------------------------------

# Ralph, watching a card say Idle a second after Ada answered him: "they idle
# even though its not 10minutes yet". Ready is what somebody looking at the
# card actually wants: it stays true whether the agent ran a second ago or
# last week, so there is no clock left to feel wrong.

def test_a_finished_agent_reads_as_ready(page):
    _activity(page, {"agent-mine-a1b2": {
        "state": "ready", "last_status": "completed",
        "last_run_at": "2026-08-28T12:00:00+00:00",
        "last_duration_seconds": 2, "source": "channel"}})
    line = page.locator('[data-activity-for="agent-mine-a1b2"]')
    text = line.inner_text()
    assert "Ready" in text
    assert "Idle" not in text and "Awake" not in text
    # The state is the line; the last run is detail. Reading "used 8 hours
    # ago" on every glance is what made the old line feel like a log entry
    # rather than a status. It is kept, on the title.
    assert "took 2s" not in text, text
    assert "took 2s" in (line.get_attribute("title") or "")


def test_ready_is_green_and_does_not_pulse(page):
    """Green because the agent is fine. No pulse: that is reserved for a run
    in flight, and spending it on every resting agent makes it mean nothing."""
    _activity(page, {"agent-mine-a1b2": {
        "state": "ready", "last_status": "completed",
        "last_run_at": "2026-08-28T12:00:00+00:00",
        "last_duration_seconds": 2, "source": "channel"}})
    dot = page.locator('[data-activity-for="agent-mine-a1b2"] .dot')
    assert dot.evaluate("el => getComputedStyle(el).backgroundColor") \
        == "rgb(74, 222, 128)"
    assert dot.evaluate("el => getComputedStyle(el).animationName") == "none"


def test_an_agent_waiting_on_you_says_so(page):
    _activity(page, {"agent-mine-a1b2": {
        "state": "waiting", "last_status": "waiting",
        "last_run_at": "2026-08-28T12:00:00+00:00",
        "last_duration_seconds": 2, "source": "channel"}})
    line = page.locator('[data-activity-for="agent-mine-a1b2"]')
    assert "Needs you" in line.inner_text()
    assert "waiting" in line.get_attribute("class")


def test_a_failed_agent_says_failed(page):
    _activity(page, {"agent-mine-a1b2": {
        "state": "failed", "last_status": "failed",
        "last_run_at": "2026-08-28T12:00:00+00:00",
        "last_duration_seconds": 3, "source": "channel"}})
    line = page.locator('[data-activity-for="agent-mine-a1b2"]')
    assert "Failed" in line.inner_text()
    assert "failed" in line.get_attribute("class")


# --- the edit form is two columns on a wide screen -------------------------

# Ralph asked for a wider modal to make room for a list of skills. Width on
# its own is not the point: one column of fields in a 980px box just makes the
# eye travel further, so the fields reflow into two.

def _box(page, sel):
    return page.locator(sel).bounding_box()


def test_the_agent_form_is_wider_than_the_other_dialogs(page):
    """Scoped to this one form. .modal is shared with Connections and the
    clear-confirm dialog, and widening those would be a regression nobody
    asked for."""
    _open_form(page)
    form = _box(page, "#agent-form")
    assert form["width"] > 800, form["width"]
    page.locator("#agent-cancel").click()
    page.locator("#open-connections").click()
    page.wait_for_selector("#connections-panel", state="visible")
    assert _box(page, "#connections-panel")["width"] < 700


def test_the_settings_sit_beside_the_instructions_not_below_them(page):
    """Two columns: who the agent is on the left, what it can do on the right.
    Checked by geometry rather than by class name, because a grid that never
    applied would still carry the class."""
    _open_form(page)
    name = _box(page, "#agent-name")
    model = _box(page, "#agent-base")
    assert model["x"] > name["x"] + name["width"] - 1, (
        "the model field is not in a second column")
    assert model["y"] < name["y"] + 200, (
        "the second column starts far below the first, so it is not beside it")


def test_a_narrow_window_puts_it_back_to_one_column(page):
    """A phone gets the single column it had. Two 440px columns do not fit and
    would either overflow the screen or shrink both fields to nothing."""
    page.set_viewport_size({"width": 700, "height": 1000})
    _open_form(page)
    name = _box(page, "#agent-name")
    model = _box(page, "#agent-base")
    assert model["y"] > name["y"], "the fields did not stack"
    assert abs(model["x"] - name["x"]) < 2, "they are still side by side"
    page.set_viewport_size({"width": 1500, "height": 1000})


def test_every_field_is_still_reachable_after_the_reflow(page):
    """The reflow moves markup. A field that ended up outside the form, or
    hidden behind the grid, would break saving without breaking anything a
    layout test looks at."""
    _open_form(page)
    for sel in ("#agent-name", "#agent-role", "#agent-instructions",
                "#agent-base", "#use-my-apps", "#native-tools",
                "#agent-save", "#agent-cancel"):
        assert page.locator("#agent-form " + sel).count() == 1, sel
    assert page.locator("#agent-form input[name='agent-access']").count() == 3


# --- skills ---------------------------------------------------------------

# A skill is ready-made instructions for one job. The list sits full width
# under the two columns, because a skill is only pickable when its name and
# what it does fit on one line.

SKILLS = [
    {"name": "inbox-triage", "tools": ["gmail"], "tags": ["email", "triage"],
     "description": "Sort unread mail into what needs a reply today. Use when "
                    "asked about email."},
    {"name": "daily-standup", "tools": ["server:mcp-proxy"],
     "tags": ["planning", "reporting"],
     "description": "What moved, what is stuck, what is due. Use when asked "
                    "for a standup."},
    {"name": "write-a-document", "tools": ["documents"],
     "tags": ["documents", "writing"],
     "description": "Produce a real Word or PDF file. Use when asked for a "
                    "report or a letter."},
]


def test_the_form_lists_every_skill_the_server_offers(page):
    """Names only. What each one does is one click away and is covered by the
    browsing tests further down; this one is about the list existing and
    being complete, which is what a failed fetch would break."""
    _open_form(page)
    block = page.locator("#agent-skills")
    assert block.count() == 1, "there is no skills list on the form"
    shown = [e.get_attribute("data-skill")
             for e in page.locator("#agent-skills .skill").all()]
    assert shown == [s["name"] for s in SKILLS], shown


def test_ticking_a_skill_saves_it_on_the_agent(page):
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.check("#skill-inbox-triage")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert json.loads(page.sent[-1]["body"])["meta"]["skillIds"] == ["inbox-triage"]


def test_an_agent_with_no_skills_writes_no_skill_list(page):
    """Same rule as the role and the access level: an agent with none must
    look exactly as it did before this existed."""
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert "skillIds" not in json.loads(page.sent[-1]["body"])["meta"]


def test_edit_shows_which_skills_the_agent_already_has(page):
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    assert page.is_checked("#skill-daily-standup")
    assert not page.is_checked("#skill-inbox-triage")


def test_a_new_form_does_not_inherit_the_last_agents_skills(page):
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    page.locator("#agent-cancel").click()
    _open_form(page)
    assert not page.is_checked("#skill-daily-standup")


def test_the_skills_sit_below_both_columns_not_inside_one(page):
    """Full width. Squeezed into half, a person would be choosing from names
    alone, which is the thing the description exists to prevent."""
    _open_form(page)
    skills = _box(page, "#agent-skills")
    name = _box(page, "#agent-name")
    model = _box(page, "#agent-base")
    assert skills["y"] > name["y"], "the skills are above the fields"
    assert skills["width"] > (model["x"] + model["width"] - name["x"]) * 0.9, (
        "the skills list is not full width")


def test_the_card_shows_the_skills_an_agent_has(page):
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    assert "daily-standup" in card.inner_text()


# --- browsing the skills --------------------------------------------------

# Ralph, after seeing the marketplace: "name only and then if they click it
# will show the description". Ten names fit on a screen where ten
# descriptions do not, and the list has to still work at a hundred.

def _skill_row(page, name):
    return page.locator('[data-skill="%s"]' % name)


def test_a_row_shows_the_name_not_the_description(page):
    _open_form(page)
    row = _skill_row(page, "inbox-triage")
    assert "inbox-triage" in row.inner_text()
    assert not row.locator(".skill-what").is_visible(), (
        "the description is open before anybody asked for it")


def test_clicking_the_name_shows_what_it_does(page):
    _open_form(page)
    row = _skill_row(page, "inbox-triage")
    row.locator(".skill-open").click()
    assert row.locator(".skill-what").is_visible()
    assert "Sort unread mail" in row.inner_text()
    assert "Gmail" in row.inner_text(), "it does not say which tool it needs"


def test_reading_a_skill_does_not_give_it_to_the_agent(page):
    """The one thing this layout must never do. Two targets on one row, and
    the wrong one silently changing an agent's behaviour would be worse than
    the wall of text it replaced."""
    _open_form(page)
    _skill_row(page, "inbox-triage").locator(".skill-open").click()
    assert not page.is_checked("#skill-inbox-triage")


def test_ticking_a_skill_does_not_open_it(page):
    _open_form(page)
    page.check("#skill-inbox-triage")
    assert not _skill_row(page, "inbox-triage").locator(
        ".skill-what").is_visible()


def test_only_one_skill_is_open_at_a_time(page):
    """Otherwise reading four of them rebuilds the wall of text this replaced."""
    _open_form(page)
    _skill_row(page, "inbox-triage").locator(".skill-open").click()
    _skill_row(page, "daily-standup").locator(".skill-open").click()
    assert _skill_row(page, "daily-standup").locator(".skill-what").is_visible()
    assert not _skill_row(page, "inbox-triage").locator(
        ".skill-what").is_visible()


def test_a_tag_filters_the_list(page):
    _open_form(page)
    page.locator('[data-tag="email"]').click()
    assert _skill_row(page, "inbox-triage").is_visible()
    assert not _skill_row(page, "daily-standup").is_visible()


def test_the_tag_says_how_many_it_has(page):
    _open_form(page)
    assert "1" in page.locator('[data-tag="email"]').inner_text()
    assert "3" in page.locator('[data-tag=""]').inner_text(), "no All count"


def test_searching_matches_name_description_and_tag(page):
    _open_form(page)
    for term, expected in [("triage", "inbox-triage"),
                           ("unread mail", "inbox-triage"),
                           ("reporting", "daily-standup")]:
        page.fill("#skill-search", term)
        page.wait_for_timeout(120)
        assert _skill_row(page, expected).is_visible(), term


def test_a_search_that_matches_nothing_says_so(page):
    _open_form(page)
    page.fill("#skill-search", "zzzznothing")
    page.wait_for_timeout(120)
    assert page.locator("#skill-none").is_visible()


def test_a_hidden_skill_is_still_saved(page):
    """Filtering is a view. A skill ticked and then filtered out of sight must
    not quietly come off the agent, which is exactly what reading the checked
    boxes out of the DOM would do if the row were removed rather than hidden."""
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.check("#skill-inbox-triage")
    page.fill("#skill-search", "standup")
    page.wait_for_timeout(120)
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert json.loads(page.sent[-1]["body"])["meta"]["skillIds"] == ["inbox-triage"]


def test_the_list_says_how_much_of_it_you_are_seeing(page):
    """With a scroller and a filter, nothing else tells you the library is
    bigger than the rows on screen."""
    _open_form(page)
    assert "3 skills" in page.locator("#skill-count").inner_text()
    page.fill("#skill-search", "triage")
    page.wait_for_timeout(150)
    assert "1 of 3" in page.locator("#skill-count").inner_text()


def test_the_count_says_how_many_are_chosen(page):
    _open_form(page)
    page.check("#skill-inbox-triage")
    page.wait_for_timeout(120)
    assert "1 chosen" in page.locator("#skill-count").inner_text()


# --- compact cards ---------------------------------------------------------

# The cap is 25 agents, and Ralph is right that agents building agents makes
# that reachable rather than theoretical. At the old height 25 cards was about
# 8,000 pixels of scrolling in a single column.

def test_a_card_is_short_enough_to_scan_a_screenful(page):
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    box = card.bounding_box()
    assert box["height"] < 240, box["height"]


def test_the_state_sits_beside_the_name_and_the_role_below(page):
    """The name answers who, the state answers whether it is fine, and those
    two belong together. The role is a description and reads underneath, which
    also stops a long role squeezing the state off the line."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    name = card.locator(".card-title").bounding_box()
    state = card.locator(".card-activity").bounding_box()
    role = card.locator(".card-role").bounding_box()
    def mid(b):
        # Centres, not tops. The name is 15px and the state is 11.5px, so two
        # things sitting on the same line have boxes that start at different
        # heights. Comparing tops measures the font size, not the layout.
        return b["y"] + b["height"] / 2

    assert state["x"] > name["x"] + name["width"] - 1, "the state is not beside the name"
    assert abs(mid(state) - mid(name)) < 6, (
        "the state is on another line", mid(state), mid(name))
    assert mid(role) > mid(name) + 6, "the role is not below the name"


def test_skills_and_tools_share_one_row(page):
    """Two rows each with a minimum height, for an agent that usually has
    three chips in total."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    skill = card.locator(".chip.skill").first.bounding_box()
    tool = card.locator(".card-chips .chip:not(.skill):not(.model)").first.bounding_box()
    assert abs(skill["y"] - tool["y"]) < 30, (skill, tool)


def test_the_card_still_says_what_the_agent_is_for(page):
    """The one thing not worth compacting away. With ten agents this line is
    how you tell them apart, and a card of name plus chips makes you open
    every one to remember what it does."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    assert "You research things carefully" in card.locator(".card-sys").inner_text()


def test_everything_that_was_on_the_card_is_still_on_it(page):
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    text = card.inner_text()
    for want in ("Researcher", "Project manager", "daily-standup",
                 "gpt-4o-mini", "Edit"):
        assert want in text, want


def test_no_emoji_on_the_card(page):
    """Ralph asked for none. The tool glyphs are inline SVG and the skill
    chips are plain text, and this keeps it that way."""
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    text = card.inner_text()
    assert not any(ord(ch) > 0x2100 for ch in text), \
        [ch for ch in text if ord(ch) > 0x2100]


# --- warning about a model that cannot hold up --------------------------

# Ada failed 409 times in forty hours against Mia's 62, and every failing
# hour was an hour Ada was on Auto (Free). The dropdown offered it with
# nothing to say it is a shared free pool that runs out.

def test_a_callback_pipe_is_not_offered_as_an_agent_model(page):
    """Reversal of an earlier decision, recorded because the reasoning matters.

    This used to warn and allow: "somebody running a cheap experiment is
    entitled to pick it, and taking the option away would be us deciding."
    That held while the cost of a bad choice fell on the person making it.

    It does not hold any more. Auto (Free) and IO hand the question back to
    the agents service, which matches the agent and runs it again. Measured
    2026-09-10: two agents on Auto (Free) opened dozens of chats a second and
    restarted Open WebUI twice. The cost lands on everybody using the
    platform, so it stopped being a personal choice.
    """
    _open_form(page)
    offered = page.locator("#agent-base option").evaluate_all(
        "els => els.map(e => e.value)")
    assert "auto_router.auto" not in offered, offered
    assert "io.io" not in offered, offered


def test_a_model_that_does_not_call_back_is_still_offered(page):
    """The guard must remove exactly two things. Filtering by a name pattern
    would have taken Auto (Smart) with it, and refusing everything looks
    identical from outside to refusing the right things."""
    _open_form(page)
    offered = page.locator("#agent-base option").evaluate_all(
        "els => els.map(e => e.value)")
    assert "gpt-4o-mini" in offered, offered
    assert len(offered) >= 1


def test_an_agent_already_on_a_callback_pipe_shows_it_rather_than_moving_it(page):
    """The case that matters most: somebody who chose it before this existed.

    The dropdown no longer carries that option, so the agent would land on
    whatever is first and be silently switched by the next save. Quietly
    rewriting somebody's model is worse than the bug being fixed.
    """
    page.evaluate(
        "() => { const a = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-mine-a1b2');"
        " a.base_model_id = 'auto_router.auto';"
        " window.__aiuiAgents.openForm(a); }")
    page.wait_for_selector("#agent-form", state="visible")
    page.wait_for_timeout(150)
    assert page.locator("#agent-base").input_value() == "auto_router.auto", (
        "it silently moved the agent to another model")
    assert "cannot run an agent" in page.locator("#agent-base").inner_text()
    assert page.locator("#model-warn").is_visible()


def test_saving_onto_a_callback_pipe_is_refused(page):
    """Belt as well as braces. The dropdown does not offer these, but an older
    page or a direct API write can still put an agent on one."""
    page.evaluate(
        "() => { const a = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-mine-a1b2');"
        " a.base_model_id = 'auto_router.auto';"
        " window.__aiuiAgents.openForm(a); }")
    page.wait_for_selector("#agent-form", state="visible")
    page.wait_for_timeout(150)
    before = len(page.sent)
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert len(page.sent) == before, "it saved an agent that cannot run"
    assert "answer itself" in page.locator("#form-error").inner_text()


def test_the_warning_clears_when_you_pick_something_else(page):
    page.evaluate(
        "() => { const a = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-mine-a1b2');"
        " a.base_model_id = 'auto_router.auto';"
        " window.__aiuiAgents.openForm(a); }")
    page.wait_for_selector("#agent-form", state="visible")
    page.wait_for_timeout(150)
    assert page.locator("#model-warn").is_visible()
    page.select_option("#agent-base", "gpt-4o-mini")
    page.wait_for_timeout(150)
    assert not page.locator("#model-warn").is_visible()


# --- which model a new agent starts on ---------------------------------------

# Measured 2026-10-05 on GET /api/models in production: 133 base models, and
# the first one is the Webhook Automation pipe, so that is what a new agent
# started on. The platform default (AGENT_DEFAULT_MODEL) was
# nvidia/nemotron-3-super-120b-a12b:free, which 11 of the 12 agents on the
# platform run on. The rows below keep production's order for the ones that
# matter: a pipe first, then models that cannot answer a chat turn at all,
# with the default and a real chat model further down.

DEFAULT_MODEL = "nvidia/nemotron-3-super-120b-a12b:free"


def _base_row(model_id, name):
    return {"id": model_id, "name": name, "user_id": None,
            "base_model_id": None, "params": {}, "meta": {},
            "access_grants": [], "is_active": True, "write_access": False,
            "created_at": 1, "updated_at": 1, "user": None}


# One id per kind that NON_CHAT_MODELS names, plus the two callback pipes.
NOT_FOR_AN_AGENT = [
    "webhook_automation.webhook-automation", "webhook_pipe", "gpt-image-1",
    "chatgpt-image-latest", "sora-2", "gpt-4o-mini-transcribe",
    "gpt-realtime", "gpt-audio", "omni-moderation-latest",
    "gpt-3.5-turbo-instruct", "io.io", "auto_router.auto",
]

PROD_ORDER = [
    _base_row("webhook_automation.webhook-automation", "Webhook Automation"),
    _base_row("fusion_pipe.fusion", "Fusion"),
    _base_row("auto_smart.auto-smart", "Auto (Smart)"),
    _base_row("gpt-image-1", "gpt-image-1"),
    _base_row("chatgpt-image-latest", "chatgpt-image-latest"),
    _base_row("sora-2", "sora-2"),
    _base_row("gpt-4o-mini-transcribe", "gpt-4o-mini-transcribe"),
    _base_row("gpt-realtime", "gpt-realtime"),
    _base_row("gpt-audio", "gpt-audio"),
    _base_row("omni-moderation-latest", "omni-moderation-latest"),
    _base_row("gpt-3.5-turbo-instruct", "gpt-3.5-turbo-instruct"),
    _base_row("gpt-5.5", "gpt-5.5"),
    _base_row("webhook_pipe", "webhook_pipe"),
    _base_row("io.io", "IO"),
    _base_row(DEFAULT_MODEL, DEFAULT_MODEL),
] + MODELS


def _reload_with(page, default_model=None, models=PROD_ORDER):
    """Re-run the page's own bootstrap against a different /api/models and
    /agents/tools. Routes added later win over the fixture's catch-all, and
    the default only arrives through loadTools(), which runs on page load."""
    tools = {"tools": [{"id": "documents", "label": "Documents",
                        "connected": True, "connect_url": ""}]}
    if default_model is not None:
        tools["default_model"] = default_model
    page.route("**/api/tasks/agents/tools*", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(tools)))
    page.route("**/api/models*", lambda r: r.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(_api_models_envelope(models))))
    page.reload()
    page.wait_for_function(
        "() => window.__aiuiAgents && window.__aiuiAgents.ready")


def _groups(page):
    """[(label, [option values])] for every optgroup in the model select."""
    return page.locator("#agent-base optgroup").evaluate_all(
        "gs => gs.map(g => [g.label,"
        " Array.from(g.querySelectorAll('option')).map(o => o.value)])")


def _offered(page):
    return page.locator("#agent-base option").evaluate_all(
        "els => els.map(e => e.value)")


def test_a_new_agent_starts_on_the_platform_default(page):
    _reload_with(page, default_model=DEFAULT_MODEL)
    _open_form(page)
    assert page.locator("#agent-base").input_value() == DEFAULT_MODEL, (
        "a new agent started on whatever the list had first")


def test_a_new_agent_saves_with_the_platform_default(page):
    """The value has to reach the request, not just the dropdown."""
    _reload_with(page, default_model=DEFAULT_MODEL)
    _fill(page, name="Startsright", instructions="Something.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    body = json.loads(page.sent[-1]["body"])
    assert body["meta"]["llm"] == DEFAULT_MODEL
    assert body["base_model_id"] == "io.io"


def test_recommended_comes_first_with_the_default_and_your_own_models(page):
    """Recommended is data, not taste: the platform default, then every model
    one of YOUR agents already runs on. gpt-4o-mini is in it because your
    agents in MODELS use it. gpt-5.5 is used only by somebody else's agent,
    so it stays under All models."""
    _reload_with(page, default_model=DEFAULT_MODEL)
    page.evaluate(
        "() => { const s = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-shared-c3d4');"
        " s.base_model_id = 'gpt-5.5'; }")
    _open_form(page)
    groups = _groups(page)
    assert [g[0] for g in groups] == ["Recommended", "All models"], groups
    assert groups[0][1] == [DEFAULT_MODEL, "gpt-4o-mini"], groups[0]
    assert "gpt-5.5" in groups[1][1], groups[1]
    assert DEFAULT_MODEL not in groups[1][1], "the default is listed twice"
    assert "gpt-4o-mini" not in groups[1][1], "a model is listed twice"


def test_models_that_cannot_answer_a_chat_are_not_offered(page):
    _reload_with(page, default_model=DEFAULT_MODEL)
    _open_form(page)
    offered = _offered(page)
    for model_id in NOT_FOR_AN_AGENT:
        assert model_id not in offered, (model_id, offered)


def test_the_exclusion_is_by_id_and_keeps_every_chat_model(page):
    """An earlier guard learned this: filtering by a name pattern would take
    Auto (Smart) with it. The list is exact ids, so the pipes that DO chat
    and an ordinary model all stay."""
    _reload_with(page, default_model=DEFAULT_MODEL)
    _open_form(page)
    offered = _offered(page)
    for model_id in ("auto_smart.auto-smart", "fusion_pipe.fusion",
                     "gpt-5.5", "gpt-4o-mini", DEFAULT_MODEL):
        assert model_id in offered, (model_id, offered)


def test_without_a_server_default_a_new_agent_starts_on_a_model_you_use(page):
    """An older tasks service sends no default_model. The form must still
    not fall back to the pipe that happens to be listed first."""
    _reload_with(page, default_model=None)
    _open_form(page)
    assert page.locator("#agent-base").input_value() == "gpt-4o-mini"
    assert _groups(page)[0] == ["Recommended", ["gpt-4o-mini"]]


def test_a_default_that_is_not_on_offer_is_not_forced(page):
    """A default the account cannot see, or one that cannot chat, is left
    out rather than shown as a choice that would fail."""
    _reload_with(page, default_model="gpt-image-1")
    _open_form(page)
    assert "gpt-image-1" not in _offered(page)
    assert page.locator("#agent-base").input_value() == "gpt-4o-mini"


def test_editing_keeps_the_agents_own_model_not_the_default(page):
    """Green before this change as well: a guard that the default never
    overrides an existing agent's model."""
    _reload_with(page, default_model=DEFAULT_MODEL)
    page.locator('[data-agent-id="agent-mine-a1b2"] [data-act="edit"]').click()
    page.wait_for_selector("#agent-form", state="visible")
    assert page.locator("#agent-base").input_value() == "gpt-4o-mini"


def test_an_agent_already_on_a_non_chat_model_shows_it_marked(page):
    """No agent is on one today (12 agents, two models, measured), but the
    form must not silently move one that is: it shows the model, marked."""
    _reload_with(page, default_model=DEFAULT_MODEL)
    page.evaluate(
        "() => { const a = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-mine-a1b2');"
        " a.base_model_id = 'gpt-image-1';"
        " window.__aiuiAgents.openForm(a); }")
    page.wait_for_selector("#agent-form", state="visible")
    assert page.locator("#agent-base").input_value() == "gpt-image-1"
    assert "gpt-image-1 (cannot run an agent)" in (
        page.locator("#agent-base").inner_text())


# --- tools: everything, or only what you pick -------------------------------

# Measured on production: Mia had one tool ticked and reached twelve, because
# _resolve_agent added everything the owner could reach on top of whatever was
# ticked. The checkboxes implied a choice nobody was making. Ralph's words:
# "let this agent use my connected apps should be like connect to all apps,
# and then the apps below will hide; if not, it will show". He said yes to the
# narrow choice actually restricting.

def test_the_master_switch_is_on_and_the_list_is_hidden(page):
    _open_form(page)
    assert page.is_checked("#use-my-apps")
    assert not page.locator("#native-tools").is_visible(), (
        "the list is showing while the switch says everything")


def test_there_is_no_tool_picker_any_more(page):
    """Lukas, 2026-10-27: nobody should have to pick an agent's tools. Each
    message gets what Jev picks for it, so the form says so and offers no
    switch and no list."""
    _open_form(page)
    assert not page.locator("#use-my-apps").is_visible()
    assert not page.locator("#native-tools").is_visible()
    assert "Picked automatically" in page.locator("#tools-hint").inner_text()


def test_everything_writes_no_scope(page):
    """Every agent that existed before this has none, so the default must
    write none: an unrelated edit cannot quietly narrow an agent."""
    _fill(page, name="Researcher", instructions="Research carefully.")
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert "toolScope" not in json.loads(page.sent[-1]["body"])["meta"]


def test_saving_a_once_narrowed_agent_takes_the_limit_off(page):
    """An agent narrowed before 2026-10-28 has no switch to undo it now, so
    any save writes it back to everything."""
    page.evaluate(
        "() => { const a = window.__aiuiAgents.state.agents"
        ".find(x => x.id === 'agent-mine-a1b2');"
        " a.meta.toolScope = 'picked';"
        " window.__aiuiAgents.openForm(a); }")
    page.wait_for_selector("#agent-form", state="visible")
    page.wait_for_timeout(120)
    assert not page.locator("#native-tools").is_visible()
    page.locator("#agent-save").click()
    page.wait_for_timeout(300)
    assert "toolScope" not in json.loads(page.sent[-1]["body"])["meta"]


def test_save_is_on_screen_with_the_form_open(page):
    _open_form(page)
    btn = page.locator("#agent-save")
    assert btn.is_visible()
    box = btn.bounding_box()
    modal = page.locator("#agent-form").bounding_box()
    assert box["y"] + box["height"] <= modal["y"] + modal["height"] + 1, (
        box, modal)


# --- what the agent remembers ---------------------------------------------

# The notes an agent writes about the person it works for. The card says how
# many there are, Show reads them, and Forget takes one away.
#
# Every agent here is the owner's own, because this page never draws anybody
# else's card. That is why "a card that is not yours has no memory line" is
# pinned structurally in tests/test_agents_page_memory.py instead: there is no
# way to get such a card rendered in a browser to look at.

MINE = "agent-mine-a1b2"
MEM_URL = "**/api/tasks/agents/" + MINE + "/memory"

def test_owner_can_open_knowledge_for_the_selected_agent(page):
    from urllib.parse import parse_qs, urlsplit

    card = page.locator('#my-agents [data-agent-id="' + MINE + '"]')
    link = card.get_by_role("link", name="Knowledge", exact=True)
    assert link.count() == 1
    target = urlsplit(link.get_attribute("href"))
    assert target.path == "/tasks/static/agent-knowledge.html"
    assert parse_qs(target.query)["agent"] == [MINE]


def test_knowledge_editor_preserves_unsaved_note_on_version_conflict(page):
    source = {"id": "note-1", "kind": "note", "title": "Hours", "text": "Monday", "version": 1}
    url = "**/api/tasks/agents/" + MINE + "/knowledge"
    page.route("**/tasks/static/agent-knowledge.html*",
               lambda r: r.fulfill(path=str(STATIC / "agent-knowledge.html"), content_type="text/html"))
    page.route(url, lambda r: r.fulfill(json={"sources": [source]}))
    attempts = []

    def detail(route):
        if route.request.method == "PUT":
            attempts.append(route.request.post_data_json)
            route.fulfill(status=409, json={"detail": "version conflict"})
        else:
            route.fulfill(json={"source": source})

    page.route(url + "/note-1", detail)
    page.locator('#my-agents [data-agent-id="' + MINE + '"]').get_by_role("link", name="Knowledge").click()
    page.get_by_role("button", name="Hours").click()
    page.get_by_label("Source text").fill("Tuesday")
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_text("This source changed.", exact=False).wait_for()
    assert page.get_by_label("Source text").input_value() == "Tuesday"
    assert attempts == [{"title": "Hours", "text": "Tuesday", "version": 1}]


def test_retrying_an_unsaved_knowledge_note_reuses_its_creation_key(page):
    url = "**/api/tasks/agents/" + MINE + "/knowledge"
    page.route("**/tasks/static/agent-knowledge.html*",
               lambda r: r.fulfill(path=str(STATIC / "agent-knowledge.html"), content_type="text/html"))
    keys = []

    def knowledge(route):
        if route.request.method == "GET":
            route.fulfill(json={"sources": []})
            return
        keys.append(route.request.headers.get("idempotency-key"))
        if len(keys) == 1:
            route.abort()
        else:
            route.fulfill(json={"source": {"id": "saved"}})

    page.route(url, knowledge)
    page.locator('#my-agents [data-agent-id="' + MINE + '"]').get_by_role("link", name="Knowledge").click()
    page.get_by_role("button", name="Add note").click()
    page.get_by_label("Title").fill("Hours")
    page.get_by_label("Source text").fill("Monday")
    page.get_by_role("button", name="Save", exact=True).click()
    page.locator("#error:not(:empty)").wait_for()
    page.get_by_role("button", name="Save", exact=True).click()
    page.get_by_text("Source saved.").wait_for()
    assert keys[0] and keys == [keys[0], keys[0]]


def _memory_counts(page, counts):
    """Re-answer the counts poll, then make the page ask again."""
    page.route("**/api/tasks/agents/memory",
               lambda r: r.fulfill(status=200, content_type="application/json",
                                   body=json.dumps({"counts": counts})))
    page.evaluate("() => window.__aiuiAgents.render()")


def _memory_read(page, payload, status=200):
    """Answer this agent's own memory read, and only the read.

    Forget all sends a DELETE to the very same URL. That one has to reach the
    harness rather than this override, because the harness is what records a
    request in `sent`, so anything that is not a GET is handed straight back.
    """
    def handler(r):
        if r.request.method != "GET":
            r.fallback()
            return
        r.fulfill(status=status, content_type="application/json",
                  body=json.dumps(payload))

    page.route(MEM_URL, handler)


def _open_memory(page, payload, status=200):
    """Open the list on the owner's card and hand back its wrapper."""
    _memory_read(page, payload, status)
    page.locator('[data-agent-id="%s"] [data-act="memory"]' % MINE).click()
    page.wait_for_selector('[data-memory-for="%s"] .memory-note' % MINE)
    return page.locator('[data-memory-for="%s"]' % MINE)


def _wait_sent(page, match):
    """Wait for a recorded request that matches.

    `sent` is a Python list with no counterpart in the DOM, so there is
    nothing for wait_for_function to watch. This polls it instead: bounded,
    it returns the moment the request lands, and it says what it did see
    when it does not.
    """
    for _ in range(50):
        for rec in page.sent:
            if match(rec):
                return rec
        page.wait_for_timeout(100)
    raise AssertionError("no matching request was recorded: %r" % (page.sent,))


def test_the_card_says_how_many_notes_the_agent_holds(page):
    _memory_counts(page, {MINE: 2})
    page.wait_for_function(
        "() => { const el = document.querySelector("
        "\"[data-memory-for='%s'] .memory-count\");"
        " return el && el.textContent === 'Memory: 2 notes'; }" % MINE)
    # One note is a note. The plural is the only piece of this line the page
    # decides for itself, so it is the piece worth driving.
    _memory_counts(page, {MINE: 1})
    page.wait_for_function(
        "() => { const el = document.querySelector("
        "\"[data-memory-for='%s'] .memory-count\");"
        " return el && el.textContent === 'Memory: 1 note'; }" % MINE)


def test_every_card_on_this_page_carries_a_memory_line(page):
    """The line belongs to the owner branch of card(), and every card this
    page draws is the signed in person's own, so every one of them has it."""
    ids = [e.get_attribute("data-agent-id")
           for e in page.locator("#my-agents [data-agent-id]").all()]
    assert ids
    lines = [e.get_attribute("data-memory-for")
             for e in page.locator("[data-memory-for]").all()]
    assert sorted(lines) == sorted(ids)
    assert set(lines) <= {m["id"] for m in MODELS if m["user_id"] == ME}


def test_show_reads_the_notes_and_the_button_becomes_hide(page):
    wrap = _open_memory(page, {"notes": [
        {"id": "n1", "content": "Sends the digest at 7am."},
        {"id": "n2", "content": "Client is Northwind."}]})
    rows = wrap.locator(".memory-note")
    assert rows.count() == 3, "two notes and the row that holds Forget all"
    assert "Sends the digest at 7am." in rows.nth(0).inner_text()
    assert "Client is Northwind." in rows.nth(1).inner_text()
    assert wrap.locator('[data-act="forget"][data-note="n1"]').count() == 1
    assert wrap.locator('[data-act="forget-all"]').count() == 1
    btn = wrap.locator('[data-act="memory"]')
    assert btn.inner_text() == "Hide"
    assert btn.get_attribute("aria-expanded") == "true"
    btn.click()
    page.wait_for_selector('[data-memory-for="%s"] .memory-list' % MINE,
                           state="hidden")
    assert btn.inner_text() == "Show"
    assert btn.get_attribute("aria-expanded") == "false"


def test_forget_sends_the_note_it_was_asked_about(page):
    """The id in the URL is the whole of what this button does. A forget that
    sent the wrong one would look identical on screen."""
    wrap = _open_memory(page, {"notes": [
        {"id": "n1", "content": "Sends the digest at 7am."},
        {"id": "n2", "content": "Client is Northwind."}]})
    wrap.locator('[data-act="forget"][data-note="n1"]').click()
    rec = _wait_sent(page, lambda s: s["method"] == "DELETE")
    assert rec["url"].endswith("/agents/%s/memory/n1" % MINE), rec["url"]
    assert page.sent[-1] == rec


def test_forget_all_asks_before_it_empties_the_memory(page):
    """Nothing on this page can put the notes back, so the question is the
    only thing between a misclick and an agent that has forgotten you."""
    wrap = _open_memory(page, {"notes": [
        {"id": "n1", "content": "Sends the digest at 7am."}]})
    page.once("dialog", lambda d: d.dismiss())
    wrap.locator('[data-act="forget-all"]').click()
    page.wait_for_timeout(400)
    assert [s for s in page.sent if s["method"] == "DELETE"] == [], (
        "it emptied the memory without asking")
    page.once("dialog", lambda d: d.accept())
    wrap.locator('[data-act="forget-all"]').click()
    rec = _wait_sent(page, lambda s: s["method"] == "DELETE")
    assert rec["url"].endswith("/agents/%s/memory" % MINE), rec["url"]


def test_an_agent_that_remembers_nothing_says_so(page):
    wrap = _open_memory(page, {"notes": []})
    assert (wrap.locator(".memory-note").inner_text().strip()
            == "Nothing remembered yet.")
    assert wrap.locator('[data-act="forget-all"]').count() == 0, (
        "a memory with nothing in it still offers a way to empty it")


def test_a_refused_read_never_tells_an_owner_the_agent_is_not_theirs(page):
    """That refusal also fires when Open WebUI cannot be reached, so the
    sentence the server sends is never the sentence the page shows."""
    wrap = _open_memory(
        page, {"detail": "That is not one of your agents."}, status=403)
    assert (wrap.locator(".memory-note").inner_text().strip()
            == "Could not read the notes.")
    assert "That is not one of your agents." not in page.content()


# --- automation keys (2026-10-27) ---------------------------------------------

def _keys_route(page, keys):
    """Answer the keys endpoints from `keys`, a list the test owns, so a make
    or a revoke shows up on the next listing the way it does for real."""
    def route(r):
        url, method = r.request.url, r.request.method
        if url.rstrip("/").endswith("/api/tasks/agents/keys") and method == "GET":
            body = {"keys": list(keys)}
        elif url.rstrip("/").endswith("/api/tasks/agents/keys") and method == "POST":
            label = json.loads(r.request.post_data or "{}").get("label", "")
            keys.append({"id": "k%d" % (len(keys) + 1), "label": label, "prefix": "iok_abcd1234",
                         "created_at": "2026-10-27T08:00:00+00:00", "last_used_at": None,
                         "revoked_at": None})
            body = dict(keys[-1], key="iok_abcd1234efgh5678ijkl9012mnop3456")
        elif "/api/tasks/agents/keys/" in url and method == "DELETE":
            kid = url.rsplit("/", 1)[1]
            for k in keys:
                if k["id"] == kid:
                    k["revoked_at"] = "2026-10-27T09:00:00+00:00"
            body = {"revoked": True}
        else:
            r.fallback()
            return
        r.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/tasks/agents/keys**", route)


def test_the_page_asks_nothing_about_keys_until_the_panel_opens(page):
    """A request on load is one more thing every visit pays for; the panel
    reads its keys when it opens. Everything the page sent on load was
    recorded in `sent`, so a GET of the keys there would show."""
    assert not any("/agents/keys" in s["url"] for s in page.sent)


def test_a_key_is_made_shown_once_listed_and_revoked(page):
    keys = []
    _keys_route(page, keys)
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    # The panel is visible before its keys have been fetched, so waiting on the
    # panel alone races the render: on a slower runner inner_text() comes back
    # empty and the assertion reads as "the hint is missing" when it has simply
    # not been written yet. Wait for the rendered hint instead.
    page.wait_for_selector("#automation-list .hint")
    assert "No keys yet" in page.locator("#automation-list").inner_text()
    assert page.locator("#automation-new").is_hidden()

    page.fill("#automation-label", "n8n inbox")
    page.locator("#automation-make").click()
    page.wait_for_selector("#automation-new:not([hidden])")
    assert page.locator("#automation-key").inner_text() == "iok_abcd1234efgh5678ijkl9012mnop3456"
    row = page.locator('#automation-list [data-key-id="k1"]')
    row.wait_for(state="visible")
    assert "n8n inbox" in row.inner_text() and "iok_abcd1234..." in row.inner_text()
    assert "never used" in row.inner_text()
    assert page.locator("#automation-label").input_value() == ""

    row.locator("[data-revoke-key]").click()
    page.locator('#automation-list [data-key-id="k1"]').wait_for(state="detached")
    assert "No keys yet" in page.locator("#automation-list").inner_text()

    # Closing and reopening never shows the key again.
    page.locator("#automation-close").click()
    assert page.locator("#automation-panel").is_hidden()
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    assert page.locator("#automation-new").is_hidden()


def test_the_key_limit_is_shown_as_the_servers_sentence(page):
    def route(r):
        if r.request.method == "POST":
            r.fulfill(status=409, content_type="application/json",
                      body=json.dumps({"detail": "You have 10 keys, which is the limit. Revoke one to make another."}))
        else:
            r.fulfill(status=200, content_type="application/json", body=json.dumps({"keys": []}))
    page.route("**/api/tasks/agents/keys**", route)
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    page.locator("#automation-make").click()
    page.wait_for_timeout(200)
    assert "Revoke one" in page.locator("#automation-error").inner_text()
    assert page.locator("#automation-new").is_hidden()


def test_escape_closes_the_automation_panel_first(page):
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    page.keyboard.press("Escape")
    assert page.locator("#automation-panel").is_hidden()


# --- automations (2026-10-27) ---------------------------------------------------

def _autos_route(page, autos):
    """Answer the automation endpoints from `autos`, a list the test owns."""
    def route(r):
        url, method = r.request.url, r.request.method
        path = url.split("?")[0].rstrip("/")
        if path.endswith("/api/tasks/automations") and method == "GET":
            body = {"automations": list(autos)}
        elif path.endswith("/api/tasks/automations") and method == "POST":
            sent = json.loads(r.request.post_data or "{}")
            autos.append({"id": "a%d" % (len(autos) + 1), "name": sent["name"],
                          "agent_id": sent["agent"], "agent_name": "Researcher", "agent_missing": False,
                          "instructions": sent["instructions"], "deliver_to": sent["deliver_to"],
                          "hook_token": "hk_tok", "hook_url": "https://io.example.com/api/tasks/hooks/hk_tok",
                          "enabled": True, "run_count": 0, "runs": [], "sent": sent})
            body = autos[-1]
        elif "/api/tasks/automations/" in path and path.endswith("/run") and method == "POST":
            aid = path.rsplit("/", 2)[1]
            for a in autos:
                if a["id"] == aid:
                    a["run_count"] = 1
                    a["runs"] = [{"status": "done", "delivered": "chat", "result": "Replied to the lead."}]
            body = {"status": "done", "answer": "Replied to the lead.", "notes": [], "delivered": "chat"}
        elif "/api/tasks/automations/" in path and method == "PATCH":
            aid = path.rsplit("/", 1)[1]
            sent = json.loads(r.request.post_data or "{}")
            for a in autos:
                if a["id"] == aid:
                    if "enabled" in sent:
                        a["enabled"] = sent["enabled"]
                    if sent.get("new_token"):
                        a["hook_url"] = "https://io.example.com/api/tasks/hooks/hk_new"
                    a["patched"] = sent
            body = next((a for a in autos if a["id"] == aid), {})
        elif "/api/tasks/automations/" in path and method == "DELETE":
            aid = path.rsplit("/", 1)[1]
            autos[:] = [a for a in autos if a["id"] != aid]
            body = {"deleted": True}
        else:
            r.fallback()
            return
        r.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/tasks/automations**", route)


def test_an_automation_is_added_with_its_url_then_run_paused_and_deleted(page):
    autos = []
    _autos_route(page, autos)
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    # Same race as the keys list above: wait for the render, not the panel.
    page.wait_for_selector("#automations-list .hint")
    assert "No automations yet" in page.locator("#automations-list").inner_text()
    # The agent picker holds your own agents only.
    options = page.locator("#auto-agent option").evaluate_all("els => els.map(e => e.value)")
    assert "agent-mine-a1b2" in options and all(o.startswith("agent-") for o in options)
    assert "agent-shared-c3d4" not in options

    page.fill("#auto-name", "New website lead")
    page.select_option("#auto-agent", "agent-mine-a1b2")
    page.fill("#auto-instructions", "Write a first reply and add a to-do.")
    page.select_option("#auto-deliver", "discord")
    page.locator("#auto-create").click()
    row = page.locator('[data-auto-id="a1"]')
    row.wait_for(state="visible")
    # trigger and trigger_query joined the body on 2026-10-29, when an email
    # became a second way to start a rule. A webhook rule sends an empty
    # query on purpose: the filter boxes mean nothing here, so showing a
    # filter that would be ignored is worse than sending none.
    assert autos[0]["sent"] == {"name": "New website lead", "agent": "agent-mine-a1b2",
                                "instructions": "Write a first reply and add a to-do.",
                                "deliver_to": "discord",
                                "trigger": "webhook", "trigger_query": ""}
    assert "https://io.example.com/api/tasks/hooks/hk_tok" in row.inner_text()
    assert "Researcher" in row.inner_text() and "in Discord" in row.inner_text()
    assert page.locator("#auto-name").input_value() == ""

    row.locator("[data-auto-run]").click()
    page.wait_for_function(
        "() => ((document.querySelector('[data-auto-id=\"a1\"] .auto-rule-last') || {}).textContent || '')"
        ".includes('Replied to the lead.')")

    row.locator("[data-auto-toggle]").click()
    page.wait_for_selector('[data-auto-id="a1"].paused')
    assert autos[0]["patched"] == {"enabled": False}
    assert "(paused)" in page.locator('[data-auto-id="a1"]').inner_text()
    page.locator('[data-auto-id="a1"] [data-auto-toggle]').click()
    page.wait_for_selector('[data-auto-id="a1"]:not(.paused)')
    assert autos[0]["patched"] == {"enabled": True}

    page.locator('[data-auto-id="a1"] [data-auto-newurl]').click()
    page.wait_for_function(
        "() => document.querySelector('[data-auto-id=\"a1\"]').textContent.includes('hk_new')")

    page.on("dialog", lambda d: d.accept())
    page.locator('[data-auto-id="a1"] [data-auto-delete]').click()
    page.locator('[data-auto-id="a1"]').wait_for(state="detached")
    assert "No automations yet" in page.locator("#automations-list").inner_text()


def test_a_refused_automation_shows_the_servers_sentence(page):
    def route(r):
        if r.request.method == "POST":
            r.fulfill(status=422, content_type="application/json",
                      body=json.dumps({"detail": "Tell the agent what to do when this happens."}))
        else:
            r.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"automations": []}))
    page.route("**/api/tasks/automations**", route)
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    page.fill("#auto-name", "Lead")
    page.locator("#auto-create").click()
    page.wait_for_function(
        "() => document.getElementById('automations-error').textContent.includes('Tell the agent')")


# --- approvals from anywhere (2026-10-28) -------------------------------------

def _approvals_route(page, approvals, rules):
    def route(r):
        url, method = r.request.url, r.request.method
        path = url.split("?")[0].rstrip("/")
        if path.endswith("/api/tasks/approvals") and method == "GET":
            body = {"approvals": [a for a in approvals if a["status"] == "pending"]}
        elif "/api/tasks/approvals/" in path and path.endswith("/decide") and method == "POST":
            aid = path.rsplit("/", 2)[1]
            sent = json.loads(r.request.post_data or "{}")
            for a in approvals:
                if a["id"] == aid:
                    a["status"] = "approved" if sent["approved"] else "refused"
                    a["sent"] = sent
            body = {"status": "done", "answer": "Sent to Bo." if sent["approved"] else "Not sent.",
                    "notes": [], "agent": {"id": "agent-mine-a1b2", "name": "Researcher"}, "delivered": "chat"}
        elif path.endswith("/api/tasks/approvals/rules") and method == "GET":
            body = {"rules": list(rules)}
        elif path.endswith("/api/tasks/approvals/rules") and method == "POST":
            sent = json.loads(r.request.post_data or "{}")
            rules.append({"id": "r%d" % (len(rules) + 1), "tool": sent["tool"].lower(),
                          "decision": sent["decision"], "when_contains": sent.get("when_contains", ""),
                          "label": sent.get("label", ""), "sent": sent})
            body = rules[-1]
        elif "/api/tasks/approvals/rules/" in path and method == "DELETE":
            rid = path.rsplit("/", 1)[1]
            rules[:] = [x for x in rules if x["id"] != rid]
            body = {"deleted": True}
        else:
            r.fallback()
            return
        r.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/tasks/approvals**", route)


def test_a_waiting_question_is_shown_and_answered_from_the_panel(page):
    approvals = [{"id": "ap1", "agent_id": "agent-mine-a1b2", "agent_name": "Researcher",
                  "question": "Researcher wants to run:\n  send_email\n     to: bo@acme.com\n\nReply yes to let it, or no to skip.",
                  "status": "pending", "origin": "automation"}]
    rules = []
    _approvals_route(page, approvals, rules)
    _autos_route(page, [])
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    row = page.locator('[data-approval-id="ap1"]')
    row.wait_for(state="visible")
    assert "Researcher asks:" in row.inner_text() and "send_email" in row.inner_text()
    row.locator("[data-approve]").click()
    page.wait_for_function(
        "() => (document.querySelector('[data-approval-answer=\"ap1\"]') || {}).textContent === 'Sent to Bo.'")
    assert approvals[0]["sent"] == {"approved": True}
    assert row.locator(".auto-rule-acts").is_hidden()


def test_no_waiting_question_means_no_section(page):
    _approvals_route(page, [], [])
    _autos_route(page, [])
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    page.wait_for_timeout(200)
    assert page.locator("#approvals-wrap").is_hidden()


def test_a_standing_rule_is_added_listed_and_deleted(page):
    rules = []
    _approvals_route(page, [], rules)
    _autos_route(page, [])
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    # Same race as the keys list: the rules arrive on their own fetch.
    page.wait_for_selector("#rules-list .hint")
    assert "No rules yet" in page.locator("#rules-list").inner_text()
    page.fill("#rule-tool", "send_email")
    page.select_option("#rule-decision", "allow")
    page.fill("#rule-when", "@acme.com")
    page.locator("#rule-add").click()
    row = page.locator('[data-rule-id="r1"]')
    row.wait_for(state="visible")
    assert rules[0]["sent"] == {"tool": "send_email", "decision": "allow", "when_contains": "@acme.com"}
    assert "Allow send_email when it contains" in row.inner_text()
    row.locator("[data-rule-delete]").click()
    row.wait_for(state="detached")
    assert "No rules yet" in page.locator("#rules-list").inner_text()


# --- events out (2026-10-28) -------------------------------------------------------

def _hooks_route(page, hooks):
    def route(r):
        url, method = r.request.url, r.request.method
        path = url.split("?")[0].rstrip("/")
        if path.endswith("/api/tasks/events/hooks") and method == "GET":
            body = {"hooks": list(hooks), "events": ["build.finished"]}
        elif path.endswith("/api/tasks/events/hooks") and method == "POST":
            sent = json.loads(r.request.post_data or "{}")
            hooks.append({"id": "h%d" % (len(hooks) + 1), "url": sent["url"], "label": sent.get("label", ""),
                          "events": sent.get("events", ["*"]), "enabled": True, "last_result": "",
                          "secret_prefix": "ehs_abcd", "sent": sent})
            body = dict(hooks[-1], secret="ehs_abcdefghijklmnopqrstuvwxyz0123")
        elif "/api/tasks/events/hooks/" in path and path.endswith("/test") and method == "POST":
            body = {"ok": True, "note": "The URL answered."}
        elif "/api/tasks/events/hooks/" in path and method == "PATCH":
            hid = path.rsplit("/", 1)[1]
            sent = json.loads(r.request.post_data or "{}")
            for h in hooks:
                if h["id"] == hid and "enabled" in sent:
                    h["enabled"] = sent["enabled"]
            body = next((h for h in hooks if h["id"] == hid), {})
        elif "/api/tasks/events/hooks/" in path and method == "DELETE":
            hid = path.rsplit("/", 1)[1]
            hooks[:] = [h for h in hooks if h["id"] != hid]
            body = {"deleted": True}
        else:
            r.fallback()
            return
        r.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/tasks/events/hooks**", route)


def test_a_hook_is_added_with_its_secret_once_tested_paused_and_deleted(page):
    hooks = []
    _hooks_route(page, hooks)
    _approvals_route(page, [], [])
    _autos_route(page, [])
    _keys_route(page, [])
    page.locator("#open-automation").click()
    page.wait_for_selector("#automation-panel", state="visible")
    # Same race as the keys list: the hooks arrive on their own fetch. This one
    # has already failed in CI for it.
    page.wait_for_selector("#hooks-list .hint")
    assert "No hooks yet" in page.locator("#hooks-list").inner_text()
    page.fill("#hook-url", "https://hooks.example.com/io")
    page.fill("#hook-label", "n8n")
    page.locator("#hook-add").click()
    row = page.locator('[data-hook-id="h1"]')
    row.wait_for(state="visible")
    assert hooks[0]["sent"] == {"url": "https://hooks.example.com/io", "label": "n8n", "events": ["*"]}
    assert page.locator("#hooks-secret").inner_text() == "ehs_abcdefghijklmnopqrstuvwxyz0123"
    assert "n8n" in row.inner_text() and "every event" in row.inner_text()
    row.locator("[data-hook-test]").click()
    page.wait_for_function(
        "() => (document.querySelector('[data-hook-note=\"h1\"]') || {}).textContent === 'The URL answered.'")
    row.locator("[data-hook-toggle]").click()
    page.wait_for_selector('[data-hook-id="h1"].paused')
    page.on("dialog", lambda d: d.accept())
    page.locator('[data-hook-id="h1"] [data-hook-delete]').click()
    page.locator('[data-hook-id="h1"]').wait_for(state="detached")
    assert "No hooks yet" in page.locator("#hooks-list").inner_text()


# --- the form alone, over the office (2026-12-16) ---------------------------
# The office frames this page as ?edit=<id>&bare=1 and shows only the form,
# so an agent is edited without leaving the floor.

def _frame(page, query):
    page.evaluate("""(q) => {
        window.__done = [];
        window.addEventListener('message', (e) => window.__done.push(e.data));
        const f = document.createElement('iframe');
        f.id = 'bare'; f.style.cssText = 'width:1200px;height:900px';
        f.src = '/agents.html?' + q;
        document.body.appendChild(f);
    }""", query)
    page.wait_for_function("() => document.getElementById('bare').contentWindow.__aiuiAgents"
                           " && document.getElementById('bare').contentWindow.__aiuiAgents.ready")
    return [f for f in page.frames if "bare=1" in f.url][0]


def test_edit_in_the_address_opens_that_agents_form(page):
    page.goto(page.url.split("?")[0] + "?edit=agent-mine-a1b2")
    page.wait_for_selector("#agent-form", state="visible")
    assert page.locator("#agent-name").input_value() == "Researcher"


def test_bare_shows_only_the_form_and_says_when_it_closes(page):
    child = _frame(page, "edit=agent-mine-a1b2&bare=1")
    child.wait_for_selector("#agent-form", state="visible")
    assert child.evaluate("() => document.documentElement.classList.contains('aiui-bare')")
    assert child.evaluate("() => getComputedStyle(document.getElementById('my-agents')).visibility") == "hidden"
    assert child.evaluate("() => getComputedStyle(document.getElementById('agent-name')).visibility") == "visible"
    child.locator("#agent-cancel").click()
    page.wait_for_function("() => window.__done.some(d => d && d.type === 'aiui-agent-form-done')")


def test_bare_never_opens_someone_elses_agent(page):
    child = _frame(page, "edit=agent-shared-c3d4&bare=1")
    page.wait_for_function("() => window.__done.some(d => d && d.type === 'aiui-agent-form-done' && d.missing)")
    assert child.locator("#agent-overlay").is_hidden()


def test_bare_on_its_own_is_the_ordinary_page(page):
    page.goto(page.url.split("?")[0] + "?bare=1")
    page.wait_for_function("() => window.__aiuiAgents && window.__aiuiAgents.ready")
    assert not page.evaluate("() => document.documentElement.classList.contains('aiui-bare')")


# --- each agent's website, on its card (2026-12-16) ----------------------------
# Owner: "i want it inside the agents ... that is features for agents".

SITEBOT = {"id": "6f1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "name": "<b>Rosa</b>'s Bakery",
           "site_url": "https://rosasbakery.com", "agent_id": "agent-mine-a1b2",
           "enabled": True, "public_key": "sb_pub", "hook_key": "sbh_secret",
           "facts": "We bake cakes and bread.", "greeting": "Hi there!", "colour": "#0e7490",
           "domains": ["rosasbakery.com"], "daily_cap": 200, "as_agent": False,
           "collect_leads": True, "keep_chats": True, "new_leads": 2}
ACTION_TOOLS = {"apps": [{"app": "trello", "tools": [
    {"name": "create_card", "says": "Add a Trello card", "summary": "Create a card.",
     "place": [{"name": "list_id", "says": "Trello list id"}], "fills": ["name", "description"]}]}],
    "not_connected": ["hubspot", "airtable"]}
TOOL_ACTION = {"id": "7a1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5c", "kind": "tool", "name": "Book a tasting",
               "enabled": True, "use_when": "wants a tasting", "rows": "", "instruction": "Their name and day",
               "webhook_id": None, "webhook_name": None, "tool_app": "trello",
               "tool_name": "create_card", "tool_fixed": {"list_id": "list-123"}}
ACTIONS = [{"id": "7a1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "kind": "list",
            "name": "Our services", "enabled": True, "use_when": "asks what we offer",
            "rows": "Cakes from $30\nBread from $4", "instruction": "", "webhook_id": None,
            "webhook_name": None}]


def _with_site(page):
    page.sitebots.append(dict(SITEBOT))
    page.reload()
    page.wait_for_function("() => window.__aiuiAgents && window.__aiuiAgents.ready")


def test_the_agent_card_has_no_website_part(page):
    """Owner, 2026-12-18: the website chatbot shows in Edit agent only."""
    _with_site(page)
    card = page.locator('#my-agents [data-agent-id="agent-mine-a1b2"]')
    card.wait_for()
    assert card.locator(".card-site").count() == 0
    assert "Website:" not in card.inner_text()


# --- the website in the Edit agent form (2026-12-16) ---------------------------
# Owner: "put in here, add actions, and the code for the embed link so the
# user can just copy it and paste it into their website".

def _edit(page, agent_id="agent-mine-a1b2"):
    page.locator('[data-agent-id="%s"] [data-act="edit"]' % agent_id).click()
    page.wait_for_selector("#agent-form", state="visible")


def _advanced(page):
    page.get_by_role("tab", name="Advanced").click()


# Owner, 2026-12-17: "add in here on the other side [of Edit agent] an
# advance part, for the webhook and the integration in their own website".


def test_edit_opens_on_the_agent_and_advanced_holds_the_website(page):
    _with_site(page)
    _edit(page)
    agent_tab = page.get_by_role("tab", name="Edit agent")
    assert agent_tab.get_attribute("aria-selected") == "true"
    assert page.locator("#agent-name").is_visible()
    assert page.locator("#form-site").is_hidden()
    _advanced(page)
    assert page.get_by_role("tab", name="Advanced").get_attribute("aria-selected") == "true"
    assert page.locator("#agent-name").is_hidden()
    assert page.locator("#form-site").is_visible()
    agent_tab.click()
    assert page.locator("#agent-name").is_visible()
    assert page.locator("#form-site").is_hidden()


def test_the_tabs_move_with_the_arrow_keys(page):
    _edit(page)
    page.get_by_role("tab", name="Edit agent").focus()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.textContent") == "Advanced"
    assert page.locator("#form-advanced").is_visible()
    page.keyboard.press("ArrowLeft")
    assert page.locator("#form-main").is_visible()


def test_edit_always_opens_on_the_agent_tab(page):
    _edit(page)
    _advanced(page)
    page.locator("#agent-cancel").click()
    _edit(page, "agent-mine-second-c5d6")
    assert page.locator("#agent-name").is_visible()
    assert page.locator("#form-advanced").is_hidden()


def test_advanced_holds_the_embed_code_the_actions_and_the_webhook(page):
    _with_site(page)
    _edit(page)
    _advanced(page)
    block = page.locator("#form-site")
    code = page.input_value("#form-site-code")
    assert code == ('<script src="http://127.0.0.1:%s/tasks/static/sitebot.js" '
                    'data-key="sb_pub" async></script>' % page.url.split(":")[2].split("/")[0])
    assert page.input_value("#form-site-hookurl").endswith("/api/tasks/sitebot/hook/sbh_secret")
    assert "Our services (shows a list)" in block.inner_text()
    assert block.locator("b b").count() == 0          # a hostile site name stays text
    assert block.get_by_role("button", name="Website settings").count() == 0
    assert "Chats with" in page.locator("#form-site-chatcard").inner_text()


def test_new_agent_has_no_tabs_and_no_website_part(page):
    _with_site(page)
    page.locator("#new-agent").click()
    page.wait_for_selector("#agent-form", state="visible")
    assert page.locator("#form-tabs").is_hidden()
    assert page.locator("#form-title").is_visible()
    assert page.locator("#form-site").is_hidden()


def test_an_agent_with_no_website_is_put_on_one_from_advanced(page):
    _edit(page, "agent-mine-second-c5d6")
    _advanced(page)
    block = page.locator("#form-site")
    assert page.locator("#form-site-url").is_hidden()                   # off until switched on
    block.get_by_role("switch", name="Make it a website chatbot").check()
    block.get_by_role("button", name="Put on my website").click()        # empty: nothing sent
    assert [x for x in page.sent if "sitebots" in x["url"]] == []
    page.fill("#form-site-url", "rosasbakery.com")
    block.get_by_role("button", name="Put on my website").click()
    page.wait_for_selector("#form-site-code", state="attached")
    made = [x for x in page.sent if x["url"].endswith("/api/tasks/sitebots")]
    assert json.loads(made[0]["body"]) == {"url": "rosasbakery.com",
                                           "agent_id": "agent-mine-second-c5d6"}


def test_edit_opened_from_the_address_shows_the_website_once_it_loads(page):
    """The office opens Edit with ?edit=<id> before the website list is in.
    Seen live 2026-12-17: Mia, on Basecamp, read "Not on a website yet"."""
    page.sitebots.append(dict(SITEBOT))
    page.goto(page.url.split("?")[0] + "?edit=agent-mine-a1b2&bare=1")
    page.wait_for_selector("#agent-form", state="visible")
    _advanced(page)
    page.wait_for_selector("#form-site-code", state="attached")
    assert 'data-key="sb_pub"' in page.input_value("#form-site-code")


# --- saved webhooks on the Advanced tab (2026-12-17) ------------------------------
# Owner: "they can add multiple webhooks, name and rename them".

HOOK = {"id": "hook-orders", "name": "Orders (n8n)", "url": "https://hooks.n8n.example/orders",
        "secret": "sbw_x", "used_by": 2}


def _hooks_tab(page, *hooks):
    page.webhooks.extend(dict(h) for h in hooks)
    _with_site(page)
    _edit(page)
    _advanced(page)
    _more(page)
    return page.locator("#form-hooks-card")


def test_a_webhook_is_added_with_a_name_and_an_address(page):
    card = _hooks_tab(page)
    assert "None yet" in card.inner_text()
    card.get_by_role("button", name="+ Add webhook").click()
    page.locator("#wh-save").click()                       # empty: nothing sent
    assert [x for x in page.sent if "/webhooks" in x["url"]] == []
    page.fill("#wh-name", "Orders (n8n)")
    page.fill("#wh-url", "https://hooks.n8n.example/orders")
    page.locator("#wh-save").click()
    page.wait_for_selector('#form-hooks li:has-text("Orders (n8n)")')
    made = [x for x in page.sent if x["url"].endswith("/webhooks")]
    assert json.loads(made[0]["body"]) == {"name": "Orders (n8n)",
                                           "url": "https://hooks.n8n.example/orders"}
    assert "hooks.n8n.example" in card.inner_text()


def test_rename_shows_the_new_name_without_a_reload(page):
    card = _hooks_tab(page, HOOK)
    row = card.locator('li[data-wid="hook-orders"]')
    row.get_by_role("button", name="Rename").click()
    page.fill("#wh-rename", "Orders")
    row.get_by_role("button", name="Save").click()
    page.wait_for_selector('#form-hooks li[data-wid="hook-orders"] .hook-name:text-is("Orders")')
    patched = [x for x in page.sent if x["method"] == "PATCH"]
    assert json.loads(patched[0]["body"]) == {"name": "Orders"}
    assert page.locator("#form-advanced").is_visible()       # still on Advanced


def test_deleting_a_used_webhook_asks_first(page):
    card = _hooks_tab(page, HOOK)
    said = []
    page.once("dialog", lambda d: (said.append(d.message), d.dismiss()))
    card.locator('li[data-wid="hook-orders"]').get_by_role("button", name="Delete").click()
    assert "2 actions use it" in said[0]
    assert [x for x in page.sent if x["method"] == "DELETE"] == []
    page.once("dialog", lambda d: d.accept())
    card.locator('li[data-wid="hook-orders"]').get_by_role("button", name="Delete").click()
    page.wait_for_selector('#form-hooks li[data-wid="hook-orders"]', state="detached")
    assert len([x for x in page.sent if x["method"] == "DELETE"]) == 1


def test_test_shows_what_the_server_answered(page):
    card = _hooks_tab(page, HOOK)
    card.locator('li[data-wid="hook-orders"]').get_by_role("button", name="Test").click()
    page.wait_for_selector('#wh-say:has-text("Sent. Your server answered 200.")')


def test_the_developers_address_is_in_the_webhooks_card(page):
    card = _hooks_tab(page)
    assert card.locator("#form-site-hookurl").input_value().endswith(
        "/api/tasks/sitebot/hook/sbh_secret")


# --- the action editor on the Advanced tab (2026-12-17, stage 2) ------------------
# Owner: "easy to understand, easy to add ... in the action they can use a
# specific instruction, or connect a webhook to trigger it".

def _acts_tab(page, *hooks):
    _hooks_tab(page, *hooks)
    return page.locator("#form-acts-card")


def _posted(page, method):
    return [json.loads(x["body"]) for x in page.sent
            if "/actions" in x["url"] and x["method"] == method]


def test_an_action_is_added_in_four_steps_without_leaving_the_tab(page):
    card = _acts_tab(page)
    card.get_by_role("button", name="+ Add action").click()
    assert page.locator("#act-editor").is_visible()
    page.locator("#act-save").click()                        # empty: nothing sent
    assert _posted(page, "POST") == []
    page.fill("#act-name", "Opening hours")
    page.fill("#act-when", "asks when we open")
    page.get_by_label("Show a list").check()
    page.fill("#act-rows", "Mon to Fri 7am to 5pm")
    page.fill("#act-instruction", "Say we close on holidays")
    page.locator("#act-save").click()
    page.wait_for_selector("#act-editor", state="hidden")
    assert _posted(page, "POST") == [{"kind": "list", "name": "Opening hours",
                                      "use_when": "asks when we open",
                                      "rows": "Mon to Fri 7am to 5pm",
                                      "instruction": "Say we close on holidays",
                                      "webhook_id": ""}]
    assert page.locator("#site-overlay").count() == 0
    assert page.locator("#form-advanced").is_visible()


def test_edit_fills_the_editor_with_the_action(page):
    card = _acts_tab(page)
    card.locator("li[data-aid]").first.get_by_role("button", name="Edit").click()
    assert page.input_value("#act-name") == "Our services"
    assert page.input_value("#act-rows") == "Cakes from $30\nBread from $4"
    assert page.get_by_label("Show a list").is_checked()
    assert page.get_by_label("Show a list").is_disabled()   # an action keeps what it does
    page.fill("#act-name", "Our cakes")
    page.locator("#act-save").click()
    page.wait_for_selector("#act-editor", state="hidden")
    sent = _posted(page, "PATCH")[0]
    assert sent["name"] == "Our cakes" and "kind" not in sent


def test_cancel_changes_nothing(page):
    card = _acts_tab(page)
    card.get_by_role("button", name="+ Add action").click()
    page.fill("#act-name", "Draft")
    page.locator("#act-cancel").click()
    assert page.locator("#act-editor").is_hidden()
    assert [x for x in page.sent if "/actions" in x["url"]] == []


def test_a_webhook_action_picks_a_saved_webhook(page):
    card = _acts_tab(page, HOOK)
    card.get_by_role("button", name="+ Add action").click()
    page.fill("#act-name", "Book a tasting")
    page.get_by_label("Send to a webhook").check()
    assert page.locator("#act-also-row").is_hidden()        # it already sends
    page.select_option("#act-hook", label="Orders (n8n)")
    page.locator("#act-save").click()
    page.wait_for_selector("#act-editor", state="hidden")
    sent = _posted(page, "POST")[0]
    assert sent["kind"] == "webhook" and sent["webhook_id"] == "hook-orders"


def test_a_webhook_action_with_no_saved_webhooks_says_add_one_first(page):
    card = _acts_tab(page)
    card.get_by_role("button", name="+ Add action").click()
    page.get_by_label("Send to a webhook").check()
    assert "Add a webhook first (under More, Webhooks)" in page.locator("#act-editor").inner_text()


def test_a_list_action_can_also_trigger_a_webhook(page):
    card = _acts_tab(page, HOOK)
    card.locator("li[data-aid]").first.get_by_role("button", name="Edit").click()
    page.select_option("#act-also", label="Orders (n8n)")
    page.locator("#act-save").click()
    page.wait_for_selector("#act-editor", state="hidden")
    assert _posted(page, "PATCH")[0]["webhook_id"] == "hook-orders"


def test_an_action_is_switched_off_and_deleted_from_its_row(page):
    card = _acts_tab(page)
    row = card.locator("li[data-aid]").first
    row.get_by_label("More for Our services").click()
    row.get_by_role("button", name="Switch off").click()
    page.wait_for_function("() => true")
    assert _posted(page, "PATCH")[-1] == {"enabled": False}
    said = []
    page.once("dialog", lambda d: (said.append(d.message), d.dismiss()))
    card.locator("li[data-aid]").first.get_by_label("More for Our services").click()
    card.locator("li[data-aid]").first.get_by_role("button", name="Delete").click()
    assert 'Delete the action "Our services"?' in said[0]
    assert [x for x in page.sent if x["method"] == "DELETE"] == []


# --- an action that uses one of my apps (2026-12-17, stage 3) ---------------------

def test_an_app_action_picks_the_app_what_it_adds_and_where(page):
    card = _acts_tab(page)
    card.get_by_role("button", name="+ Add action").click()
    page.fill("#act-name", "Book a tasting")
    page.fill("#act-when", "wants a tasting")
    page.get_by_label("Use one of my apps").check()
    page.wait_for_selector("#act-tool option", state="attached")
    assert "Connect HubSpot or Airtable in Connections" in page.locator("#act-editor").inner_text()
    page.select_option("#act-tool", label="Trello: Add a Trello card")
    page.fill("#act-fixed-list_id", "list-123")
    page.fill("#act-instruction", "A card with their name and the day")
    page.locator("#act-save").click()
    page.wait_for_selector("#act-editor", state="hidden")
    sent = _posted(page, "POST")[0]
    assert sent["kind"] == "tool" and sent["tool_app"] == "trello" and sent["tool_name"] == "create_card"
    assert sent["tool_fixed"] == {"list_id": "list-123"}


def test_an_app_action_needs_where_it_goes(page):
    card = _acts_tab(page)
    card.get_by_role("button", name="+ Add action").click()
    page.fill("#act-name", "Book a tasting")
    page.get_by_label("Use one of my apps").check()
    page.wait_for_selector("#act-tool option", state="attached")
    page.select_option("#act-tool", label="Trello: Add a Trello card")
    page.locator("#act-save").click()
    assert _posted(page, "POST") == []
    assert page.evaluate("document.activeElement.id") == "act-fixed-list_id"


def test_try_it_shows_what_would_be_added_and_adds_nothing(page):
    page.extra_actions.append(dict(TOOL_ACTION))
    card = _acts_tab(page)
    card.locator("li[data-aid]").nth(1).get_by_role("button", name="Edit").click()
    assert page.input_value("#act-fixed-list_id") == "list-123"
    assert page.locator("#act-tool").is_disabled()
    page.locator("#act-try").click()
    page.wait_for_selector("#act-tried:has-text('Nothing was added')")
    shown = page.locator("#act-tried").inner_text()
    assert "Ana Cruz, Saturday" in shown and "Nothing was added" in shown


# --- Advanced as steps (2026-12-18) -------------------------------------------
# Owner: "the ui isnt really user friendly.. and what is the website settings
# for?" One page in steps, the rarely used parts folded under More.

def _more(page):
    if page.locator("#form-site-more").get_attribute("open") is None:
        page.locator("#form-site-more > summary").click()


def _site_tab(page):
    _with_site(page)
    _edit(page)
    _advanced(page)
    return page.locator("#form-site")


def _sent_to_bot(page, method, tail=""):
    return [json.loads(x["body"]) if x["body"] else None for x in page.sent
            if x["method"] == method and "/api/tasks/sitebots/" in x["url"]
            and x["url"].endswith(SITEBOT["id"] + tail)]


def test_advanced_reads_as_three_steps_with_more_folded(page):
    block = _site_tab(page)
    heads = [h.strip() for h in block.locator("h3").all_inner_texts()[:3]]
    assert heads == ["1Your website", "2Put it on your site", "3What it does for visitors"]
    assert block.locator("#form-site-ask").count() == 0           # the chat is on Preview now
    assert page.locator("#form-hooks-card").is_hidden()          # folded under More
    assert page.locator("#form-site-code").is_hidden()            # the code waits for Show code
    page.locator("#form-site-showcode").click()
    assert page.locator("#form-site-code").is_visible()
    assert page.locator("#form-site-showcode").inner_text() == "Hide code"


def test_what_it_knows_is_edited_and_saved_on_the_tab(page):
    _site_tab(page)
    assert page.input_value("#form-site-facts") == "We bake cakes and bread."
    assert page.input_value("#form-site-greeting") == "Hi there!"
    page.fill("#form-site-facts", "We bake cakes, bread and pies.")
    page.locator("#form-site-save").click()
    page.wait_for_selector("#form-site-know-say:has-text('Saved')")
    assert _sent_to_bot(page, "PATCH") == [{"facts": "We bake cakes, bread and pies.",
                                            "greeting": "Hi there!"}]


def test_read_my_site_again_fills_the_box_but_saves_nothing(page):
    _site_tab(page)
    page.locator("#form-site-reread").click()
    page.wait_for_selector("#form-site-know-say:has-text('Read 3 pages')")
    assert page.input_value("#form-site-facts") == "Fresh facts from the site."
    assert _sent_to_bot(page, "PATCH") == []


def test_the_live_switch_turns_it_off_and_on(page):
    _site_tab(page)
    switch = page.get_by_role("switch", name="Answers visitors")
    assert switch.is_checked()
    switch.click()
    page.wait_for_selector("#form-site-live-say:has-text('visitors no longer see it')")
    assert _sent_to_bot(page, "PATCH") == [{"enabled": False}]


# Owner, 2026-12-18: "just add preview next to advance" - the visitor's own
# bubble, on its own tab, instead of the old chatbot page's preview.

def _preview(page):
    _with_site(page)
    _edit(page)
    page.get_by_role("tab", name="Preview").click()
    page.locator("#pv-stage io-sitebot form.row input.in").wait_for()


def test_preview_is_always_a_tab_and_points_to_the_switch_without_a_website(page):
    _edit(page, "agent-mine-second-c5d6")
    page.get_by_role("tab", name="Preview").click()
    assert page.locator("#pv-none").is_visible() and page.locator("#pv-body").is_hidden()
    page.get_by_role("button", name="Go to Advanced").click()
    assert page.locator("#form-advanced").is_visible()
    assert page.get_by_role("switch", name="Make it a website chatbot").is_visible()
    page.locator("#agent-cancel").click()
    _preview(page)
    assert page.locator("#form-preview").is_visible()
    assert page.locator("#form-advanced").is_hidden() and page.locator("#form-main").is_hidden()
    assert "Hi there!" in page.locator("#pv-stage io-sitebot .log").inner_text()


def test_preview_answers_through_the_owners_preview_route(page):
    _preview(page)
    page.locator("#pv-stage io-sitebot form.row input.in").fill("When do you open?")
    page.locator("#pv-stage io-sitebot form.row button.send").click()
    page.wait_for_selector("#pv-stage io-sitebot .m.bot:has-text('We open at 7am.')")
    asked = _sent_to_bot(page, "POST", "/ask")
    assert asked == [{"messages": [{"role": "user", "content": "When do you open?"}]}]


def test_preview_keeps_the_chat_between_tabs_and_start_over_clears_it(page):
    _preview(page)
    page.locator("#pv-stage io-sitebot form.row input.in").fill("When do you open?")
    page.locator("#pv-stage io-sitebot form.row button.send").click()
    page.wait_for_selector("#pv-stage io-sitebot .m.bot:has-text('We open at 7am.')")
    page.get_by_role("tab", name="Advanced").click()
    page.get_by_role("tab", name="Preview").click()
    assert page.locator("#pv-stage io-sitebot .m.bot:has-text('We open at 7am.')").count() == 1
    page.locator("#pv-restart").click()
    assert page.locator("#pv-stage io-sitebot .m.bot:has-text('We open at 7am.')").count() == 0


def test_the_arrow_keys_reach_the_preview_tab(page):
    _with_site(page)
    _edit(page)
    page.get_by_role("tab", name="Edit agent").focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.textContent") == "Preview"
    assert page.locator("#form-preview").is_visible()
    page.keyboard.press("ArrowRight")
    assert page.evaluate("document.activeElement.textContent") == "Edit agent"


def test_the_preview_tab_is_there_while_the_website_list_loads(page):
    """Owner, 2026-12-18: Preview "wont show sometimes"."""
    page.sitebots.append(dict(SITEBOT))
    page.goto(page.url.split("?")[0] + "?edit=agent-mine-a1b2&bare=1")
    page.wait_for_selector("#agent-form", state="visible")
    assert page.get_by_role("tab", name="Preview").is_visible()
    page.get_by_role("tab", name="Preview").click()
    page.locator("#pv-stage io-sitebot form.row input.in").wait_for()


def test_look_and_limits_are_saved_from_preview(page):
    _preview(page)
    assert page.locator("#form-site-look").is_visible()
    assert page.locator("#form-site-more #form-site-look").count() == 0
    assert page.input_value("#form-site-domains") == "rosasbakery.com"
    page.fill("#form-site-cap", "50")
    page.get_by_label("Answer as this agent, in its own voice").check()
    page.locator("#form-site-look-save").click()
    page.wait_for_selector("#form-site-look-say:has-text('Saved.')")
    sent = _sent_to_bot(page, "PATCH")[0]
    assert sent["daily_cap"] == 50 and sent["as_agent"] is True
    assert sent["domains"] == ["rosasbakery.com"] and sent["colour"] == "#0e7490"


def test_a_new_name_shows_in_the_preview_bubble_before_saving(page):
    _preview(page)
    page.fill("#form-site-name", "Rosa")
    page.locator("#form-site-name").dispatch_event("change")
    page.wait_for_selector("#pv-stage io-sitebot .head span:has-text('Rosa')")
    assert _sent_to_bot(page, "PATCH") == []


def test_more_stays_open_after_a_change_inside_it(page):
    card = _hooks_tab(page)
    card.get_by_role("button", name="+ Add webhook").click()
    page.fill("#wh-name", "Orders")
    page.fill("#wh-url", "https://hooks.n8n.example/orders")
    page.locator("#wh-save").click()
    page.wait_for_selector('#form-hooks li:has-text("Orders")')
    assert page.locator("#form-site-more").get_attribute("open") is not None


def test_chats_and_leads_say_which_sheet_they_go_into(page):
    """Owner, 2026-12-18: "Everything in one Sheet"."""
    _site_tab(page)
    card = page.locator("#form-site-chatcard")
    assert card.is_visible()                                      # not folded under More
    assert "2 new" in card.inner_text()
    assert "a sheet named Chats with" in card.inner_text()
    assert card.get_by_role("link", name="Open sheet").count() == 0  # none made yet


def test_open_sheet_opens_the_chatbots_sheet_in_creations(page):
    page.sitebots.append(dict(SITEBOT, sheet_id="0b7c2a8e-1c2d-4e5f-8a9b-0c1d2e3f4a5b",
                              sheet_title="Chats with Ada", keep_chats=False))
    page.reload()
    page.wait_for_function("() => window.__aiuiAgents && window.__aiuiAgents.ready")
    _edit(page)
    _advanced(page)
    card = page.locator("#form-site-chatcard")
    link = card.get_by_role("link", name="Open sheet")
    assert link.get_attribute("href") == (
        "/tasks/static/creations.html?id=0b7c2a8e-1c2d-4e5f-8a9b-0c1d2e3f4a5b")
    assert "your sheet Chats with Ada" in card.inner_text()
    assert "only leads go in" in card.inner_text()
