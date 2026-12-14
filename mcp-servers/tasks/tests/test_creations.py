"""Creations: presentations, pages and small tools made in chat."""
import asyncio
import importlib.util
import pathlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_artifacts
import agent_jev
import agent_tools
import creation_names
import creation_page as page
import creations
import routes_creations

HERE = pathlib.Path(__file__).parent
CID = "528f5422-5dea-4c5a-8638-8e919a01109b"
DECK = ("<!doctype html><html><head><title>Plan &amp; Q1</title></head><body>"
        "<section class=\"slide\">One</section><section class='slide big'>Two</section>"
        "</body></html>")
ME = {"X-User-Email": "ana@example.com"}


@pytest.fixture()
def sql(monkeypatch):
    """Every statement, and whatever each is set to answer."""
    ran = []

    async def run(statement, params):
        ran.append((statement, params))
        return [{"n": 0}] if "count(*)" in statement else []
    monkeypatch.setattr(creations, "_run", run)
    return ran


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """What was learned and heard is per process; each test starts clean."""
    monkeypatch.setattr(creations, "_sizes", {})
    monkeypatch.setattr(creation_names, "_HEARD", {})


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(routes_creations.router, prefix="/api/tasks")
    return TestClient(app)


# --- the page -------------------------------------------------------------------

def test_the_policy_comes_before_anything_the_model_wrote():
    out = page.wrap(page.PAGE, "<!doctype html><html><script>evil()</script></html>", {})
    assert out.startswith("<!doctype html><meta http-equiv=\"Content-Security-Policy\"")
    assert "default-src 'none'" in out and "connect-src 'none'" in out
    assert out.index("Content-Security-Policy") < out.index("evil()")


def test_what_it_remembers_cannot_end_the_script_it_is_in():
    out = page.wrap(page.PAGE, "<html></html>", {"a": "</script><script>evil()"})
    assert "</script><script>evil()" not in out
    assert "\\u003c/script>" in out


def test_only_a_presentation_gets_the_player():
    assert "aiui-deck" in page.wrap(page.SLIDES, DECK, {})
    assert "aiui-deck" not in page.wrap(page.PAGE, DECK, {})


def test_a_presentation_needs_slides():
    assert page.problem(page.SLIDES, DECK) == ""
    assert page.problem(page.SLIDES, "<html><p>no</p></html>")
    assert page.problem(page.PAGE, "")
    assert page.problem(page.PAGE, "x" * (page.MAX_HTML + 1))


def test_a_change_sends_what_is_there_now():
    said = page.prompt(page.SLIDES, "make it blue", DECK)
    assert DECK in said[1]["content"] and "make it blue" in said[1]["content"]
    assert "PRESENTATION" in said[0]["content"]
    assert "PRESENTATION" not in page.prompt(page.PAGE, "x")[0]["content"]


def test_it_is_told_not_to_size_every_svg_at_once():
    """Live 2026-12-10: a sales chart wrote svg{width:100%} for its chart, and
    the 56px coffee cup logo above it filled the whole frame at 667px."""
    for kind in (page.PAGE, page.DATA, page.DESIGN, page.SLIDES):
        told = page.prompt(kind, "x")[0]["content"]
        assert "never one rule for every svg" in told


def test_it_is_told_not_to_name_the_person_who_asked():
    """Live 2026-12-10: a chart said "figures provided by" and the asker's name."""
    for kind in (page.PAGE, page.DATA, page.DESIGN, page.SLIDES):
        assert "never name or credit the person who asked" in page.prompt(kind, "x")[0]["content"]


@pytest.mark.parametrize("said,shown", [
    ("<h1>Bean There \u2014 Live</h1>", "<h1>Bean There, Live</h1>"),
    ("<p>Science class\u2014energy</p>", "<p>Science class, energy</p>"),
    ("<p>Jan\u2013Mar</p>", "<p>Jan-Mar</p>"),
    ("<p>Jan &ndash; Mar &mdash; Q1</p>", "<p>Jan - Mar, Q1</p>"),
])
def test_long_dashes_are_taken_out_of_what_is_made(said, shown):
    """The prompt forbids them and the model still wrote them, live, twice."""
    made = "<!doctype html><html><body>%s</body></html>" % said
    assert page.html_from(made) == made.replace(said, shown)


def test_a_design_is_fitted_into_its_frame_and_nothing_else_is():
    """Live 2026-12-11: a poster in the chat preview was cut off at the
    bottom with a scrollbar; a poster is one composition, seen whole."""
    made = "<!doctype html><html><body><h1>Bake sale</h1></body></html>"
    shown = page.wrap(page.DESIGN, made, None)
    assert shown.index(page._FIT) < shown.index("</body>")
    for kind in (page.PAGE, page.DATA, page.SLIDES):
        assert page._FIT not in page.wrap(kind, made, None)


def test_the_title_is_read_from_the_page():
    assert page.title_in(DECK) == "Plan & Q1"


# --- what is edited by hand ---------------------------------------------------------

SHEET = ('<!doctype html><html><head><title>Budget</title></head><body><script '
         'type="application/json" id="aiui-data">{"rows": [["A"], ["1"]]}</script></body></html>')


def test_a_sheet_board_and_doc_need_something_the_editor_can_open():
    assert page.problem(page.SHEET, SHEET) == ""
    assert page.problem(page.SHEET, SHEET.replace('"rows"', '"nope"'))
    assert page.problem(page.SHEET, SHEET.replace('["1"]', '"1"'))
    assert page.problem(page.SHEET, SHEET.replace("[[", "["))
    assert page.problem(page.BOARD, SHEET)
    assert page.problem(page.DOC, "<html><p>no</p></html>")
    for kind in page.EDITED:
        assert page.problem(kind, page.blank(kind)) == ""


def test_only_its_content_is_shown_in_our_editor():
    out = page.wrap(page.SHEET, SHEET.replace("<body>", "<body><script>evil()</script>"), {}, 3)
    assert "evil()" not in out and '"aiui-edit:3"' in out
    assert out.index("Content-Security-Policy") < out.index("aiui-data")
    for kind in page.EDITED:
        assert "aiui-tools" in page.wrap(kind, "", {}, 1)


def test_a_cell_cannot_end_the_script_it_is_in():
    typed = '{"rows": [["</script><script>evil()"]]}'
    out = page.with_edits(page.SHEET, SHEET, 2, {"aiui-edit:2": typed})
    assert "</script><script>evil()" not in out and "<title>Budget</title>" in out


def test_what_was_typed_is_what_a_change_starts_from():
    doc = page.blank(page.DOC)
    assert "<p>mine</p>" in page.with_edits(page.DOC, doc, 1, {"aiui-edit:1": "<p>mine</p>"})
    assert page.with_edits(page.DOC, doc, 2, {"aiui-edit:1": "<p>mine</p>"}) == doc
    assert page.with_edits(page.SHEET, SHEET, 1, {"aiui-edit:1": "{broken"}) == SHEET
    assert page.with_edits(page.PAGE, DECK, 1, {"aiui-edit:1": "x"}) == DECK


async def test_change_sends_the_typing_to_the_model(monkeypatch):
    row = {"id": CID, "title": "T", "kind": page.DOC, "live_version": 1}

    async def run(statement, params):
        if "count(*)" in statement:
            return [{"n": 0}]
        if "SELECT v.n" in statement:
            return [{"n": 1, "status": "ready", "ask": ""}]
        if "SELECT html" in statement:
            return [{"html": page.blank(page.DOC)}]
        if "data FROM" in statement:
            return [dict(row, data={"aiui-edit:1": "<p>mine</p>"})]
        return []
    made = []
    monkeypatch.setattr(creations, "_run", run)
    monkeypatch.setattr(creations, "make", lambda *a, **k: made.append(a))
    monkeypatch.setattr(creations, "_spawn", lambda c: None)
    await creations.change("ana@example.com", row, "shorter")
    assert "<p>mine</p>" in made[0][4]


def test_only_what_is_edited_by_hand_can_start_blank(client, sql, monkeypatch):
    monkeypatch.setattr(creations, "_spawn", lambda c: pytest.fail("nothing to make"))
    assert client.post("/api/tasks/creations", json={"kind": "slides", "what": " "},
                       headers=ME).status_code == 422
    assert sql == []
    r = client.post("/api/tasks/creations", json={"kind": "sheet"}, headers=ME)
    assert r.status_code == 200 and sql[-1][1]["s"] == "ready" and "aiui-data" in sql[-1][1]["h"]


@pytest.mark.parametrize("kind", page.KINDS)
def test_every_kind_has_a_tile(kind):
    html = (HERE.parent / "static" / "creations.html").read_text(encoding="utf8")
    assert "        %s: { tile:" % kind in html and "--%s-ink:" % kind in html


# --- which one they mean ----------------------------------------------------------

ROWS = [{"id": CID, "title": "Q1 plan"},
        {"id": "11112222-3333-4444-5555-666677778888", "title": "Price calculator"}]


@pytest.mark.parametrize("which, at", [("", 0), ("it", 0), ("price", 1), ("PRICE calculator", 1),
                                       ("#creation/%s.2" % CID, 0), ("nothing", None)])
def test_which_one(which, at):
    assert creations.pick(ROWS, which) == (None if at is None else ROWS[at])


# --- making -----------------------------------------------------------------------

def _answers(monkeypatch, *texts):
    asked, left = [], list(texts)

    async def ask(messages):
        asked.append(messages)
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(creations, "_ask_model", ask)
    return asked


async def test_made_and_shown(monkeypatch, sql):
    _answers(monkeypatch, DECK)
    await creations.make(CID, 2, page.SLIDES, "a deck", "")
    assert "status = 'ready'" in sql[0][0] and sql[0][1]["h"] == DECK
    assert "live_version = :n" in sql[1][0] and sql[1][1]["n"] == 2


async def test_it_is_made_on_low_effort_with_a_smaller_reservation(monkeypatch, sql):
    """Measured live 2026-12-11: half of every answer was hidden thinking.
    Slides took 133 s thinking and 37 s without; a poster 82 s and 28 s."""
    seen = {}

    async def call_model(model, messages, **kw):
        seen.update(kw)
        return DECK
    import fusion_engine
    monkeypatch.setattr(fusion_engine, "call_model", call_model)
    await creations.make(CID, 1, page.SLIDES, "a deck", "")
    assert seen["effort"] == "low" and seen["max_tokens"] == 16000
    assert "status = 'ready'" in sql[0][0]


async def test_how_far_it_has_got_is_known_while_it_is_made(monkeypatch, sql):
    """2026-12-11: the chat showed a clock and a promise. The answer is
    streamed now, so the page is told the stage and the characters written."""
    seen = []

    async def call_model(model, messages, **kw):
        seen.append(creations.progress(CID, 3))
        kw["on_text"](0)
        kw["on_text"](7000)
        seen.append(creations.progress(CID, 3))
        return DECK
    import fusion_engine
    monkeypatch.setattr(fusion_engine, "call_model", call_model)
    await creations.make(CID, 3, page.SLIDES, "a deck", "")
    assert seen[0] == {"stage": "thinking", "chars": 0, "attempt": 1, "expect": 7000}
    assert seen[1]["stage"] == "writing" and seen[1]["chars"] == 7000
    assert creations.progress(CID, 3) is None and "status = 'ready'" in sql[0][0]


async def test_a_second_try_starts_its_count_again(monkeypatch, sql):
    seen = []

    async def ask(messages):
        seen.append(creations.progress(CID, 1))
        return "sorry" if len(seen) == 1 else DECK
    monkeypatch.setattr(creations, "_ask_model", ask)
    await creations.make(CID, 1, page.SLIDES, "a deck", "")
    assert [(x["stage"], x["attempt"], x["chars"]) for x in seen] == [
        ("thinking", 1, 0), ("thinking", 2, 0)]
    assert creations.progress(CID, 1) is None


async def test_a_failure_leaves_no_progress_behind(monkeypatch, sql):
    _answers(monkeypatch, RuntimeError("down"))
    await creations.make(CID, 1, page.SLIDES, "a deck", "")
    assert creations.progress(CID, 1) is None and creations._progress == {}


def test_the_page_is_told_how_far_it_has_got(client, monkeypatch):
    async def get(email, cid):
        return {"id": CID, "title": "Q1", "kind": "slides", "live_version": 0, "data": None}

    async def versions(cid):
        return [{"n": 1, "ask": "a deck", "error": None, "status": "making",
                 "created_at": "2026-12-11T01:00:00Z"}]
    monkeypatch.setattr(creations, "get", get)
    monkeypatch.setattr(creations, "versions", versions)
    monkeypatch.setitem(creations._progress, (CID, 1),
                        {"stage": "writing", "chars": 4200, "attempt": 1, "expect": 14000})
    r = client.get("/api/tasks/creations/%s?v=1" % CID, headers=ME)
    assert r.status_code == 200
    assert r.json()["progress"] == {"stage": "writing", "chars": 4200, "attempt": 1, "expect": 14000}


async def test_an_unusable_answer_is_asked_for_once_more(monkeypatch, sql):
    asked = _answers(monkeypatch, "sorry", DECK)
    await creations.make(CID, 1, page.SLIDES, "a deck", "")
    assert len(asked) == 2 and "could not be used" in asked[1][1]["content"]
    assert "status = 'ready'" in sql[0][0]


@pytest.mark.parametrize("answers", [("no", "no"), (RuntimeError("down"),)])
async def test_a_failure_is_written_down_and_the_old_version_stays(monkeypatch, sql, answers):
    _answers(monkeypatch, *answers)
    await creations.make(CID, 2, page.SLIDES, "a deck", DECK)
    assert len(sql) == 1 and "status = 'failed'" in sql[0][0]
    assert sql[0][1]["x"] == creations.NOT_MADE


async def test_start_answers_before_it_is_made(monkeypatch, sql):
    spawned = []
    monkeypatch.setattr(creations, "_spawn", lambda c: (spawned.append(c), c.close()))
    got = await creations.start("ana@example.com", "weird", "  My   plan ", "x")
    assert got["kind"] == page.PAGE and got["title"] == "My plan" and got["version"] == 1
    assert len(spawned) == 1


async def test_there_is_a_daily_limit(monkeypatch):
    async def run(statement, params):
        return [{"n": creations.MAX_PER_DAY}]
    monkeypatch.setattr(creations, "_run", run)
    with pytest.raises(creations.Refused):
        await creations.start("ana@example.com", "page", "", "x")


async def test_it_remembers_only_so_much(sql):
    await creations.save_data(CID, {"a": "b\x00c"})
    assert sql[0][1]["d"] == '{"a": "bc"}'
    with pytest.raises(creations.Refused):
        await creations.save_data(CID, {"a": "x" * creations.MAX_DATA})


# --- whose it is ------------------------------------------------------------------

@pytest.mark.parametrize("method, path, body", [
    ("GET", "", None), ("POST", "", {"what": "x"}), ("POST", "/change", {"change": "x"}),
    ("GET", "/" + CID, None), ("POST", "/%s/use" % CID, {"version": 1}),
    ("PUT", "/%s/data" % CID, {"data": {}}), ("DELETE", "/" + CID, None)])
def test_nothing_without_a_person(client, sql, method, path, body):
    r = client.request(method, "/api/tasks/creations" + path, json=body)
    assert r.status_code == 401 and sql == []


@pytest.mark.parametrize("method, path, body", [
    ("GET", "", None), ("POST", "/use", {"version": 1}),
    ("PUT", "/data", {"data": {}}), ("DELETE", "", None)])
def test_somebody_elses_is_not_there(client, sql, method, path, body):
    r = client.request(method, "/api/tasks/creations/" + CID + path, json=body, headers=ME)
    assert r.status_code == 404
    assert len(sql) == 1 and "AND user_email = :e" in sql[0][0]
    assert sql[0][1]["e"] == "ana@example.com"


def test_a_bad_id_never_reaches_the_database(client, sql):
    assert client.get("/api/tasks/creations/nope", headers=ME).status_code == 404
    assert sql == []


# --- the chat -----------------------------------------------------------------------

def _tool():
    path = HERE.parents[2] / "open-webui-functions" / "creations_tool.py"
    if not path.exists():
        pytest.skip("open-webui-functions is not in this image")
    spec = importlib.util.spec_from_file_location("creations_tool", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Tools()


def test_the_tool_says_what_the_page_reads(monkeypatch):
    tool = _tool()

    async def call(*a):
        return True, {"id": CID, "version": 3, "title": "Q1"}
    monkeypatch.setattr(tool, "_call", call)
    said = asyncio.run(tool.make_creation("a deck", "slides", "Q1", {"email": "a@b.c"}))
    lines = agent_artifacts.declared_this_turn([{"role": "tool", "content": said}])
    assert lines == ["[aiui-artifact]: #creation/%s.3" % CID]


def test_the_wait_it_promises_is_the_one_measured(monkeypatch):
    """2026-12-11, on low effort: a quiz 32 s, a whiteboard and a doc change
    under 30 s. The chat said "one to three minutes" and the page "a minute
    or two", from before."""
    tool = _tool()

    async def call(*a):
        return True, {"id": CID, "version": 1, "title": "Q1"}
    monkeypatch.setattr(tool, "_call", call)
    said = asyncio.run(tool.make_creation("a deck", "slides", "Q1", {"email": "a@b.c"}))
    assert "usually takes under a minute" in said and "three minutes" not in said
    html = (HERE.parent / "static" / "creations.html").read_text(encoding="utf8")
    # The page promises nothing now: it shows how far the writing has got.
    assert "a minute or two" not in html and "Most take" not in html
    assert "d.progress" in html


def test_making_one_does_not_ask_first_and_jev_knows_it():
    for name in ("make_creation", "change_creation", "list_my_creations"):
        assert agent_tools.is_write_tool(name) is False
    assert "presentation" in agent_jev.TOOL_NOTES["creations"]


def test_the_frame_it_runs_in_has_no_origin():
    html = (HERE.parent / "static" / "creations.html").read_text(encoding="utf8")
    assert 'f.setAttribute("sandbox", "allow-scripts");' in html
    assert "e.source !== now.frame.contentWindow" in html


def test_the_slide_prompt_keeps_decorations_off_words():
    said = " ".join(page._SLIDES.split())
    assert "nothing may sit on top of text" in said
    assert "at least 40px from any text" in said


# --- the bar learns how long each kind really is (2026-12-14) ---------------------

def test_the_size_guess_is_what_low_effort_makes():
    """Remeasured 2026-12-14: slides median 6,600, a poster 6,200. The old
    guesses (14,000 and 11,000) were from before low effort, so a short
    piece stopped near 50% and jumped to done."""
    assert creations.expect_for(page.SLIDES) == 7000
    assert creations.expect_for(page.DESIGN) == 7000


def test_the_guess_becomes_the_middle_of_what_was_really_written():
    for chars in (4000, 5000, 100, 9000):
        creations._learn(page.DESIGN, chars)
    assert creations.expect_for(page.DESIGN) == 5000            # 100 was a stub
    for chars in range(20):
        creations._learn(page.DESIGN, 3000)
    assert len(creations._sizes[page.DESIGN]) == creations.LEARN_LAST
    assert creations.expect_for(page.DESIGN) == 3000


async def test_what_was_written_is_learned(monkeypatch, sql):
    async def call_model(model, messages, **kw):
        kw["on_text"](5100)
        return DECK
    import fusion_engine
    monkeypatch.setattr(fusion_engine, "call_model", call_model)
    for n in (1, 2, 3):
        await creations.make(CID, n, page.SLIDES, "a deck", "")
    assert creations.expect_for(page.SLIDES) == 5100


def test_the_bar_slows_near_the_end_and_never_claims_it():
    html = (HERE.parent / "static" / "creations.html").read_text(encoding="utf-8")
    assert "f = written(p);" in html
    assert "0.97 * (1 - Math.exp(-2.4 * r))" in html
    assert "Math.min(0.95, p.chars / (p.expect || 10000))" not in html


# --- the asker's own name stays off what is made (2026-12-14) ------------------------

POSTER = ("<!doctype html><html><head><title>Bake Sale</title></head><body>"
          "<p>%s</p><h1>Bake Sale</h1><p>This weekend</p></body></html>")
BRIEF = "A one-page poster for Ralph's weekend bake sale at the community hall."


def _named(monkeypatch, name="Ralph Benitez"):
    async def name_of(email):
        return name
    monkeypatch.setattr(creations, "_name_of", name_of)


async def test_a_name_the_chat_model_added_never_reaches_the_maker(monkeypatch, sql):
    """Live 2026-12-11: asked for "a poster for a weekend bake sale", the
    brief said "Ralph's weekend bake sale" and the poster said RALPH'S
    KITCHEN PRESENTS."""
    _named(monkeypatch)
    creation_names.heard("ana@example.com", [
        {"role": "user", "content": "make a one-page poster for a weekend bake sale"}])
    spawned = []
    monkeypatch.setattr(creations, "_spawn", lambda c: (spawned.append(c.cr_frame.f_locals), c.close()))
    got = await creations.start("ana@example.com", page.DESIGN, "Ralph's Bake Sale", BRIEF)
    assert got["title"] == "Bake Sale"
    assert spawned[0]["avoid"] == ["Ralph"]
    asked = _answers(monkeypatch, POSTER % "Fresh treats")
    await creations.make(CID, 1, page.DESIGN, BRIEF, "", avoid=["Ralph"], said="a weekend bake sale")
    assert "Ralph" not in str(asked[0])


async def test_a_page_that_still_shows_the_name_is_made_again(monkeypatch, sql):
    asked = _answers(monkeypatch, POSTER % "RALPH'S KITCHEN PRESENTS", POSTER % "Fresh treats")
    await creations.make(CID, 1, page.DESIGN, BRIEF, "", avoid=["Ralph"], said="a bake sale")
    assert len(asked) == 2 and "the name of the person who asked" in asked[1][1]["content"]
    assert "Fresh treats" in sql[0][1]["h"] and "status = 'ready'" in sql[0][0]


async def test_a_second_try_that_still_shows_it_has_the_name_taken_out(monkeypatch, sql):
    _answers(monkeypatch, POSTER % "RALPH'S KITCHEN PRESENTS", POSTER % "Made by Ralph")
    await creations.make(CID, 1, page.DESIGN, BRIEF, "", avoid=["Ralph"], said="a bake sale")
    assert "status = 'ready'" in sql[0][0]
    assert "ralph" not in sql[0][1]["h"].lower() and "Made by" not in sql[0][1]["h"]


async def test_a_credit_line_nobody_asked_for_is_made_again(monkeypatch, sql):
    asked = _answers(monkeypatch, POSTER % "THE BAKERY PRESENTS", POSTER % "Fresh treats")
    await creations.make(CID, 1, page.DESIGN, "a bake sale poster", "", said="a bake sale poster")
    assert len(asked) == 2 and "nobody asked for" in asked[1][1]["content"]


async def test_a_name_they_typed_themselves_is_kept(monkeypatch, sql):
    _named(monkeypatch)
    creation_names.heard("ana@example.com", [
        {"role": "user", "content": "a sign for Ralph's Kitchen, my bakery"}])
    spawned = []
    monkeypatch.setattr(creations, "_spawn", lambda c: (spawned.append(c.cr_frame.f_locals), c.close()))
    got = await creations.start("ana@example.com", page.DESIGN, "Ralph's Kitchen",
                                "A shop sign for Ralph's Kitchen, a bakery.")
    assert got["title"] == "Ralph's Kitchen" and spawned[0]["avoid"] == []


async def test_nothing_is_taken_out_when_nothing_was_heard(monkeypatch, sql):
    """Another surface, or a restart: a guess could take a name they asked for."""
    _named(monkeypatch)
    spawned = []
    monkeypatch.setattr(creations, "_spawn", lambda c: (spawned.append(c.cr_frame.f_locals), c.close()))
    got = await creations.start("ana@example.com", page.DESIGN, "Ralph's Bake Sale", BRIEF)
    assert got["title"] == "Ralph's Bake Sale" and spawned[0]["avoid"] == []


def test_the_main_chat_turn_notes_what_the_person_typed():
    src = (HERE.parent / "routes_agent_turn.py").read_text(encoding="utf-8")
    inner = src[src.index("async def _chat_inner"):]
    inner = inner[:inner.index("\nasync def ")]
    assert inner.count('creation_names.heard(getattr(body, "user_email", ""), getattr(body, "messages", None))') == 1
