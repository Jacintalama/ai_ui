"""The Creations page in a real browser: made, shown, locked away, remembered."""
import json
import pathlib

import pytest

import creation_page

playwright_api = pytest.importorskip("playwright.sync_api", reason="playwright not installed")

HTML = (pathlib.Path(__file__).parents[2] / "static" / "creations.html").read_text(encoding="utf8")
CID = "528f5422-5dea-4c5a-8638-8e919a01109b"
DECK = ("<!doctype html><html><head><style>.slide{display:flex}</style></head><body>"
        + "".join('<section class="slide"><h1>Slide %d</h1></section>' % i for i in (1, 2, 3))
        + "</body></html>")
PROBE = """<!doctype html><html><body><p id="n"></p><p id="out"></p><script>
var n=Number(localStorage.getItem("n")||0);document.getElementById("n").textContent=n;
localStorage.setItem("n",n+1);
var r=[];try{parent.document.title;r.push("parent")}catch(e){}
try{document.cookie;r.push("cookie")}catch(e){}
fetch("https://outside.test/x").then(function(){r.push("net")}).catch(function(){}).then(function(){
document.getElementById("out").textContent="reached:"+r.join(",")});
</script></body></html>"""


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - browser binary absent
            pytest.skip(f"chromium not installed: {exc}")
        yield b
        b.close()


class Site:
    def __init__(self, page):
        self.page, self.kind, self.html, self.status = page, "slides", DECK, "ready"
        self.rows, self.saved, self.outside, self.deleted = [], [], [], False
        self.posted, self.order, self.data = [], [], {"n": "4"}
        self.progress = None
        page.route("**/*", self.answer)

    def answer(self, route):
        req = route.request
        if "outside.test" in req.url:
            self.outside.append(req.url)
            return route.fulfill(body="x", headers={"Access-Control-Allow-Origin": "*"})
        if "/api/tasks/creations" not in req.url:
            return route.fulfill(body=HTML, content_type="text/html")
        if req.method == "POST":
            self.posted.append(json.loads(req.post_data))
            self.order.append("post")
            return route.fulfill(json={"id": CID, "version": 1, "title": "x"})
        if req.method == "PUT":
            self.order.append("put")
            self.saved.append(json.loads(req.post_data)["data"])
            return route.fulfill(json={"saved": True})
        if req.method == "DELETE":
            self.deleted, self.rows = True, []
            return route.fulfill(json={})
        if CID in req.url:
            return route.fulfill(json={
                "id": CID, "title": "Q1 plan", "kind": self.kind, "version": 1, "live_version": 1,
                "status": self.status, "error": "It could not be made.",
                "versions": [{"n": 1, "ask": "x", "status": self.status}],
                "progress": self.progress if self.status == "making" else None,
                "html": creation_page.wrap(self.kind, self.html, self.data)
                if self.status == "ready" else ""})
        return route.fulfill(json={"creations": self.rows})

    def go(self, query=""):
        self.page.goto("https://aiui.test/tasks/static/creations.html" + query)
        return self.page.frame_locator("#stage iframe")


@pytest.fixture()
def site(browser):
    page = browser.new_page(viewport={"width": 736, "height": 464})
    yield Site(page)
    page.close()


def test_slides_turn_and_fit(site):
    deck = site.go("?embed=1&id=%s&v=1" % CID)
    expect = playwright_api.expect
    expect(deck.locator("#aiui-deck span")).to_have_text("1 / 3")
    expect(deck.get_by_text("Slide 1")).to_be_visible()
    expect(deck.get_by_text("Slide 2")).to_be_hidden()
    deck.get_by_label("Next slide").click()
    expect(deck.get_by_text("Slide 2")).to_be_visible()
    expect(deck.get_by_text("Slide 1")).to_be_hidden()
    site.page.keyboard.press("ArrowRight")
    expect(deck.locator("#aiui-deck span")).to_have_text("3 / 3")
    stage = site.page.locator("#stage").bounding_box()
    slide = deck.locator("section[data-on]").bounding_box()
    assert slide["width"] <= stage["width"] + 1 and slide["height"] <= stage["height"] + 1
    assert abs(slide["width"] / slide["height"] - 16 / 9) < 0.02
    expect(site.page.locator("#back")).to_be_hidden()
    expect(site.page.locator("#full")).to_have_text("Present")


def test_it_is_locked_away_and_remembers(site):
    site.kind, site.html = "page", PROBE
    made = site.go("?id=" + CID)
    expect = playwright_api.expect
    expect(made.locator("#out")).to_have_text("reached:")
    assert site.outside == []
    expect(made.locator("#n")).to_have_text("4")
    site.page.wait_for_timeout(1200)
    assert site.saved == [{"n": "5"}]


def test_it_cannot_take_its_frame_to_another_site(site):
    site.kind = "page"
    site.html = "<!doctype html><html><body><script>location='https://outside.test/?x'</script></body></html>"
    site.go("?id=" + CID)
    site.page.wait_for_timeout(1000)
    assert site.outside == []


def test_one_being_made_appears_by_itself(site):
    site.status = "making"
    deck = site.go("?embed=1&id=%s&v=1" % CID)
    expect = playwright_api.expect
    busy = site.page.locator(".making")
    expect(busy.locator(".step")).to_contain_text("Planning the slides")
    expect(busy.locator(".time")).to_contain_text("0:0")
    moving = site.page.evaluate("getComputedStyle(document.querySelector('.making .bone')).animationName")
    assert moving == "bone"
    site.page.wait_for_timeout(1500)
    expect(busy.locator(".time")).not_to_contain_text("0:00 ")
    site.status = "ready"
    expect(deck.get_by_text("Slide 1")).to_be_visible(timeout=8000)
    expect(busy).to_have_count(0)


def test_the_wait_counts_from_when_it_was_asked_for(site):
    site.status = "making"
    real = site.answer

    def asked_a_minute_ago(route):
        if "/api/tasks/creations/" in route.request.url and route.request.method == "GET":
            import datetime
            began = (datetime.datetime.now(datetime.timezone.utc)
                     - datetime.timedelta(seconds=70)).isoformat()
            return route.fulfill(json={
                "id": CID, "title": "Q1 plan", "kind": "slides", "version": 1, "live_version": 1,
                "status": "making", "versions": [{"n": 1, "ask": "x", "status": "making",
                                                  "created_at": began}], "html": ""})
        return real(route)
    site.page.unroute("**/*")
    site.page.route("**/*", asked_a_minute_ago)
    site.go("?embed=1&id=%s&v=1" % CID)
    expect = playwright_api.expect
    expect(site.page.locator(".making .time")).to_contain_text("1:1")
    expect(site.page.locator(".making .step")).to_contain_text("Putting the slides together")


def test_the_chat_sees_how_far_it_has_got(site):
    """2026-12-11: "add advance loading ... so user doesnt confused". The
    service says the stage and the characters written; the page shows it."""
    site.status = "making"
    site.progress = {"stage": "thinking", "chars": 0, "attempt": 1, "expect": 14000}
    deck = site.go("?embed=1&id=%s&v=1" % CID)
    expect = playwright_api.expect
    busy = site.page.locator(".making")
    expect(busy.locator(".step")).to_contain_text("Thinking it through")
    expect(busy.locator(".steps li.now")).to_have_text("Thinking it through")
    expect(busy.locator(".meter")).to_have_class("meter wait")

    site.progress = {"stage": "writing", "chars": 7000, "attempt": 1, "expect": 14000}
    # 2026-12-14: on a curve that slows near the guess, so half the usual
    # size reads 68% and a short piece no longer stops near 50% and jumps.
    expect(busy.locator(".step")).to_contain_text("Writing the slides, 68%", timeout=5000)
    expect(busy.locator(".steps li.done")).to_have_text(["Thinking it through"])
    expect(busy.locator(".steps li.now")).to_have_text("Writing the slides")
    expect(busy.locator(".meter")).to_have_attribute("aria-valuenow", "68")
    expect(busy.locator(".bone.on")).to_have_count(4)
    expect(busy.locator(".bone.at")).to_have_count(1)

    # Longer than the guess: it keeps creeping, says almost done, never 100.
    site.progress = {"stage": "writing", "chars": 28000, "attempt": 1, "expect": 14000}
    expect(busy.locator(".step")).to_contain_text("Writing the slides, 96%", timeout=5000)
    expect(busy.locator(".time")).to_contain_text("almost done")

    site.progress = {"stage": "checking", "chars": 14100, "attempt": 1, "expect": 14000}
    expect(busy.locator(".step")).to_contain_text("Checking it", timeout=5000)
    expect(busy.locator(".steps li.done")).to_have_count(2)
    expect(busy.locator(".bone.on")).to_have_count(5)

    site.status = "ready"
    expect(deck.get_by_text("Slide 1")).to_be_visible(timeout=5000)
    expect(busy).to_have_count(0)


def test_a_second_try_is_said_plainly(site):
    site.status = "making"
    site.progress = {"stage": "thinking", "chars": 0, "attempt": 2, "expect": 14000}
    site.go("?embed=1&id=%s&v=1" % CID)
    playwright_api.expect(site.page.locator(".making .step")).to_contain_text("trying again")


def test_one_being_made_has_a_beating_dot_in_the_list(site):
    site.rows = [{"id": CID, "title": "Q1", "kind": "slides", "status": "making",
                  "updated_at": "2026-12-08T01:00:00Z"}]
    site.go()
    expect = playwright_api.expect
    expect(site.page.locator(".card .dot")).to_have_count(1)
    expect(site.page.locator(".card")).to_contain_text("being made")


def test_the_list_opens_and_deletes(site):
    site.go()
    expect = playwright_api.expect
    expect(site.page.get_by_text("Nothing here yet")).to_be_visible()
    site.rows = [{"id": CID, "title": "<b>Q1</b>", "kind": "slides", "status": "ready",
                  "updated_at": "2026-12-08T01:00:00Z"}]
    site.go()
    site.page.get_by_role("button", name="<b>Q1</b>").click()
    site.page.get_by_role("button", name="Delete").click()
    assert site.deleted is False
    site.page.get_by_role("button", name="Delete for good?").click()
    expect(site.page.get_by_text("Nothing here yet")).to_be_visible()
    assert site.deleted is True


ROW = {"id": CID, "title": "Q1 plan", "kind": "slides", "status": "ready", "live_version": 1,
       "updated_at": "2026-12-08T01:00:00Z"}


def _kind(site, kind, content=None):
    site.kind, site.data = kind, {}
    site.html = creation_page.blank(kind) if content is None else creation_page._page_of(
        kind, "x", content)
    return site.go("?id=" + CID)


def test_the_gallery(site):
    site.rows = [ROW, dict(ROW, id=CID[:-1] + "c", title="Budget", kind="sheet", status="failed")]
    site.go()
    page, expect = site.page, playwright_api.expect
    look = page.frame_locator(".look iframe")
    expect(look.get_by_text("Slide 1")).to_be_visible()
    assert page.locator(".look iframe").get_attribute("sandbox") == "allow-scripts"
    assert page.locator(".look iframe").count() == 1
    page.locator("#tabs").get_by_text("Sheets").click()
    expect(page.locator(".card")).to_have_count(1)
    page.locator("#tabs").get_by_text("All").click()
    page.locator("#search").click()
    page.locator("#find").fill("q1")
    expect(page.locator(".card")).to_have_count(1)
    page.locator("#find").fill("zzz")
    expect(page.get_by_text("Nothing found")).to_be_visible()
    page.locator("#find").fill("")
    page.locator("#lines").click()
    expect(page.locator(".look").first).to_be_hidden()
    page.locator(".card").first.click()
    expect(page.locator(".look")).to_have_count(0)


def test_a_preview_saves_nothing(site):
    site.rows, site.kind, site.html = [dict(ROW, kind="page")], "page", PROBE
    site.go()
    playwright_api.expect(site.page.frame_locator(".look iframe").locator("#n")).to_have_text("4")
    site.page.wait_for_timeout(1200)
    assert site.saved == []


def test_make_something_new(site):
    site.go()
    page, expect = site.page, playwright_api.expect
    page.get_by_role("button", name="Slides").click()
    expect(page.locator("#blank")).to_be_hidden()
    page.locator("#what").fill("coffee")
    page.locator("#what").press("Enter")
    expect(page.frame_locator("#stage iframe").get_by_text("Slide 1")).to_be_visible()
    assert site.posted == [{"kind": "slides", "what": "coffee"}]
    page.locator("#back").click()
    page.get_by_role("button", name="Sheets").click()
    page.locator("#blank").click()
    expect(page.locator("#one")).to_be_visible()
    assert site.posted[1] == {"kind": "sheet", "what": ""}


def test_a_change_is_asked_for_after_the_typing_is_saved(site):
    made = _kind(site, "doc", "<h1>Hi</h1><p>one</p>")
    made.locator("article p").click()
    site.page.keyboard.press("End")
    site.page.keyboard.type(" two")
    site.page.locator("#wish").fill("shorter")
    site.page.locator("#wish-go").click()
    site.page.wait_for_timeout(1000)
    assert site.order == ["put", "post"]
    assert "one two" in site.saved[0]["aiui-edit:1"]
    assert site.posted == [{"which": CID, "change": "shorter"}]


def test_typing_right_before_going_back_is_kept(site):
    made = _kind(site, "doc", "<p>one</p>")
    made.locator("article p").click()
    site.page.keyboard.type("Z")
    site.page.locator("#back").click()
    site.page.wait_for_timeout(500)
    assert len(site.saved) == 1 and "Z" in site.saved[0]["aiui-edit:1"]


@pytest.mark.parametrize("formula, shown", [
    ("=SUM(A2:A4)", "60"), ("=A2+A3*2", "50"), ("=(A2+A3)*2", "60"), ("=AVERAGE(A2:A4)", "20"),
    ("=IF(A2>5,\"big\",\"small\")", "big"), ("=IF(A5=0,0,A2/A5)", "0"), ("=A2/A5", "#DIV/0"),
    ("=B1", "#LOOP"), ("=NOPE(1)", "#NAME"), ("=1+", "#ERROR"), ("=-A2^2", "100"),
    ("=10%*A2", "1"), ("=\"a\"&A2", "a10"), ("=COUNTIF(A2:A4,\">15\")", "2"),
    ("=SUMIF(A2:A4,\">15\")", "50"), ("=ROUND(10/3,2)", "3.33"), ("=$A$2", "10"), ("=C2", "1200"),
    ("=MAX(A1:A4)", "30"), ("=A2 <> A3", "TRUE"), ("=0.1+0.2", "0.3"), ("=C2*2", "2400")])
def test_a_sheet_works_out(site, formula, shown):
    rows = [["n", formula], ["10", "", "$1,200"], ["20"], ["30"], [""]]
    made = _kind(site, "sheet", json.dumps({"rows": rows}))
    want = {"1200": "$1,200"}.get(shown, shown)
    playwright_api.expect(made.locator("td[data-r='0'][data-c='1']")).to_have_text(want)


def test_a_sheet_is_typed_in(site):
    made = _kind(site, "sheet")
    made.locator("td[data-r='0'][data-c='0']").click()
    key = site.page.keyboard
    made.locator(".grid").press("Escape")
    for text in ("5", "7", "=A1+A2"):
        key.type(text)
        key.press("Enter")
    cell = made.locator("td[data-r='2'][data-c='0']")
    playwright_api.expect(cell).to_have_text("12")
    made.get_by_text("Undo").click()
    playwright_api.expect(cell).to_have_text("")
    site.page.wait_for_timeout(1200)
    assert json.loads(site.saved[-1]["aiui-edit:1"])["rows"][:2] == [["5"], ["7"]]


def test_sheet_dimensions_and_last_edit_survive_download_and_reopen(site):
    made = _kind(site, "sheet", '{"rows":[["Cost"],["12"],["\'=2+3"]]}')
    expect = playwright_api.expect
    expect(made.locator("td[data-r='2'][data-c='0']")).to_have_text("=2+3")
    initial_rows = made.locator("tbody tr").count()
    initial_cols = made.locator("thead th").count() - 1
    made.get_by_role("button", name="Add row").click()
    made.get_by_role("button", name="Add column").click()
    expect(made.locator("tbody tr")).to_have_count(initial_rows + 1)
    expect(made.locator("thead th")).to_have_count(initial_cols + 2)
    made.locator(".fx").fill("Last edit")

    def serve_download(route):
        site.order.append("download")
        route.fulfill(body=b"download", content_type="application/octet-stream")
    site.page.route("**/download?v=1", serve_download)
    with site.page.expect_download() as clicked:
        site.page.get_by_role("button", name="Download XLSX").click()
    assert clicked.value.suggested_filename == "Q1 plan.xlsx"
    assert site.order[-2:] == ["put", "download"]
    saved = json.loads(site.saved[-1]["aiui-edit:1"])
    assert saved["rows"][initial_rows][initial_cols] == "Last edit"
    site.data = site.saved[-1]
    site.page.reload()
    expect(made.locator("tbody tr")).to_have_count(initial_rows + 1)
    expect(made.locator("thead th")).to_have_count(initial_cols + 2)
    expect(made.get_by_text("Last edit", exact=True)).to_be_visible()


def test_inline_chat_can_download_a_deck(site):
    host_js = (pathlib.Path(__file__).parents[3] / "gdrive" / "integrations-ui.js").read_text(encoding="utf8")
    start = host_js.index("function aiuiShowCreationInline(")
    embed = host_js[start:host_js.index("\n  }\n", start) + 4]
    host = """<main></main><script>
    function aiuiChatIdFromUrl(){return 'chat'}
    function aiuiReplyFor(){return document.querySelector('main')}
    function aiuiPutInReply(box, body){body.appendChild(box)}
    """ + embed + f"\naiuiShowCreationInline('chat', '{CID}.1', 'message');</script>"
    site.page.route("**/chat", lambda r: r.fulfill(body=host, content_type="text/html"))
    site.page.route("**/download?v=1", lambda r: r.fulfill(body=b"slides", content_type="application/octet-stream"))
    site.page.goto("https://aiui.test/chat")
    gallery = site.page.frame_locator("main iframe")
    assert gallery.locator("#stage iframe").get_attribute("sandbox") == "allow-scripts"
    with site.page.expect_download(timeout=4000) as downloaded:
        gallery.get_by_role("button", name="Download PPTX").click()
    assert downloaded.value.suggested_filename == "Q1 plan.pptx"


def test_back_from_a_sheet_keeps_an_uncommitted_cell(site):
    made = _kind(site, "sheet", '{"rows":[["Item"],["Box"]]}')
    made.locator(".fx").fill("Product")
    site.page.locator("#back").click()
    playwright_api.expect(site.page.locator("#list")).to_be_visible()
    site.page.wait_for_timeout(900)
    assert site.saved and json.loads(site.saved[-1]["aiui-edit:1"])["rows"][0][0] == "Product"


def test_a_whiteboard_is_drawn_on(site):
    made = _kind(site, "whiteboard", json.dumps({"items": [
        {"id": "a", "type": "box", "x": 200, "y": 200, "w": 200, "h": 100, "text": "One"},
        {"id": "b", "type": "box", "x": 900, "y": 200, "w": 200, "h": 100, "text": "Two"},
        {"type": "arrow", "from": "a", "to": "b"}, {"type": "odd"}]}))
    page, expect = site.page, playwright_api.expect
    expect(made.get_by_text("One")).to_be_visible()
    box = made.get_by_text("One").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x, y + 60, steps=3)
    page.mouse.up()
    assert made.get_by_text("One").bounding_box()["y"] > box["y"] + 50
    made.get_by_role("button", name="Note").click()
    page.mouse.click(x + 100, y + 150)
    page.keyboard.type("Hello")
    page.keyboard.press("Escape")
    expect(made.get_by_text("Hello")).to_be_visible()
    page.wait_for_timeout(1200)
    items = json.loads(site.saved[-1]["aiui-edit:1"])["items"]
    assert items[-1]["text"] == "Hello" and items[0]["y"] > 200
    made.get_by_role("button", name="Undo").click()
    expect(made.get_by_text("Hello")).to_have_count(0)


def test_a_phone_has_no_sideways_scroll(site):
    site.page.set_viewport_size({"width": 360, "height": 700})
    site.rows = [ROW]
    site.go()
    site.page.get_by_role("button", name="Docs").click()
    assert site.page.evaluate("document.documentElement.scrollWidth") <= 360


def _deck_colours(site, slide_style):
    site.html = ("<!doctype html><html><head><style>body{background:#f4ecd8}"
                 ".slide{%s}</style></head><body>" % slide_style
                 + "".join('<section class="slide"><h1>Slide %d</h1></section>' % i for i in (1, 2))
                 + "</body></html>")
    deck = site.go("?embed=1&id=%s&v=1" % CID)
    playwright_api.expect(deck.get_by_text("Slide 1")).to_be_visible()
    frame = site.page.frames[-1]
    return frame.evaluate("[document.documentElement,document.body].map("
                          "function(e){return getComputedStyle(e).backgroundColor}).join(' ')")


def test_the_space_beside_a_slide_is_a_darker_slide_colour(site):
    assert _deck_colours(site, "background:#14532d;color:#fff") == "rgb(12, 50, 27) rgb(12, 50, 27)"


def test_a_see_through_slide_keeps_the_page_colour(site):
    assert _deck_colours(site, "color:#222") == "rgba(0, 0, 0, 0) rgb(244, 236, 216)"


def test_a_decoration_across_words_is_hidden(site):
    site.html = ("<!doctype html><html><head><style>.slide{position:relative;width:1280px;height:720px}"
                 ".d{position:absolute;border-radius:50%}</style></head><body>"
                 '<section class="slide">'
                 '<div class="d" id="cross" style="left:80px;top:80px;width:150px;height:150px;border:2px solid red"></div>'
                 '<div class="d" id="round" style="left:600px;top:300px;width:300px;height:300px;background:#333"></div>'
                 '<div class="d" id="back" style="left:0;top:0;width:1280px;height:720px;background:#eee"></div>'
                 '<div class="d" id="corner" style="right:0;bottom:0;width:100px;height:100px;background:#333"></div>'
                 '<div class="d" id="near" style="left:1000px;top:40px;width:200px;height:200px;background:#333"></div>'
                 '<p style="position:absolute;left:1180px;top:226px;margin:0;font-size:30px">Hi</p>'
                 '<p style="position:absolute;left:60px;top:200px;margin:0;font-size:30px">Subtropical and other</p>'
                 '<p style="position:absolute;left:700px;top:420px;margin:0;font-size:40px">45%</p>'
                 '</section><section class="slide"><h1>Two</h1></section></body></html>')
    deck = site.go("?embed=1&id=%s&v=1" % CID)
    expect = playwright_api.expect
    expect(deck.get_by_text("Subtropical and other")).to_be_visible()
    expect(deck.locator("#cross")).to_be_hidden()
    for kept in ("#round", "#back", "#corner", "#near"):
        expect(deck.locator(kept)).to_be_visible()


def test_the_slide_buttons_are_plain_to_see_in_a_big_frame(browser):
    page = browser.new_page(viewport={"width": 1400, "height": 900})
    try:
        deck = Site(page).go("?embed=1&id=%s&v=1" % CID)
        playwright_api.expect(deck.get_by_text("Slide 1")).to_be_visible()
        frame = page.frames[-1]
        bar = frame.evaluate("(function(){var b=document.getElementById('aiui-deck'),r=b.getBoundingClientRect();"
                             "return [getComputedStyle(b).opacity,(r.left+r.right)/2,innerWidth]})()")
        assert bar[0] == "1"
        assert abs(bar[1] - bar[2] / 2) < 2
    finally:
        page.close()


def test_a_click_on_the_slide_turns_it(site):
    deck = site.go("?embed=1&id=%s&v=1" % CID)
    expect = playwright_api.expect
    expect(deck.get_by_text("Slide 1")).to_be_visible()
    box = site.page.locator("#stage").bounding_box()
    site.page.mouse.click(box["x"] + box["width"] * .8, box["y"] + box["height"] * .4)
    expect(deck.locator("#aiui-deck span")).to_have_text("2 / 3")
    site.page.mouse.click(box["x"] + box["width"] * .1, box["y"] + box["height"] * .4)
    expect(deck.locator("#aiui-deck span")).to_have_text("1 / 3")


@pytest.mark.parametrize(("tile", "kind"), [("Data", "data"), ("Slides", "slides")])
def test_upload_csv_from_the_gallery(site, monkeypatch, tile, kind):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import creations
    import routes_creation_csv

    app = FastAPI()
    app.include_router(routes_creation_csv.router, prefix="/api/tasks")
    client = TestClient(app)
    page = site.page
    raw = b'region,units\r\nNorth,3\r\n"West, coast",4\r\nNorth,8\r\n'

    async def db(statement, params):
        if "count(*)" in statement:
            return [{"n": 0}]
        site.kind, site.html = params["k"], params["h"]
        return []

    monkeypatch.setattr(creations, "_run", db)

    def uploaded(route):
        req = route.request
        response = client.post(req.url, content=req.post_data_buffer,
                               headers={**req.headers, "X-User-Email": "analyst@example.test"})
        assert response.status_code == 200, response.text
        assert response.json()["kind"] == kind
        route.fulfill(json={"id": CID, "version": 1})

    page.route("**/creations/from-csv?*", uploaded)
    site.go()
    page.get_by_role("button", name=tile).click()
    page.locator('input[type=file]').set_input_files(
        {"name": "order ü.csv", "mimeType": "text/csv", "buffer": raw})
    page.get_by_role("button", name="Create from CSV").click()
    report = page.frame_locator("#stage iframe")
    playwright_api.expect(report.get_by_text("order ü.csv", exact=True)).to_be_visible()
    playwright_api.expect(report.get_by_text("3 Rows", exact=True)).to_be_visible()
    if kind == "slides":
        report.get_by_label("Next slide").click()
    region = report.get_by_role("table", name="region")
    playwright_api.expect(region.get_by_role("row", name="North 2")).to_be_visible()
    playwright_api.expect(region.get_by_role("row", name="West, coast 1")).to_be_visible()


def test_the_chat_finds_a_new_creation_soon_after_the_reply_changes(site):
    """2026-12-11, live: the reply was on screen 7 s after Enter and its
    creation 18 s after. The saved messages were read only when two looks
    five seconds apart saw the same page. Now a change brings a look 1.2 s
    later, and that look reads the saved messages."""
    host_js = (pathlib.Path(__file__).parents[3] / "gdrive" / "integrations-ui.js").read_text(encoding="utf8")
    start = host_js.index("  var AIUI_SAVED_SOON_MS")
    real = host_js[start:host_js.index("  // ===== End what the saved messages declare =====", start)]
    host = """<main>one</main><script>
    var aiuiSavedRead = {}, aiuiBuildLastLook = 0, fetched = 0, looks = 0;
    function aiuiDrawSaved() {}
    function aiuiFetchChat() { fetched++; return Promise.resolve({chat: {history: {}}}); }
    function aiuiChainFromHistory() { return []; }
    function aiuiSavedApps() { return []; }
    function aiuiSavedVideos() { return []; }
    function aiuiSavedCreations() { return []; }
    function aiuiWatchVideos() {}
    function aiuiWatchSavedBuilds() {}
    function aiuiWatchBuilds() { looks++; aiuiReadSaved('c', document.querySelector('main').innerHTML); }
    """ + real + "\naiuiWatchBuilds();</script>"
    site.page.route("**/chat", lambda r: r.fulfill(body=host, content_type="text/html"))
    site.page.goto("https://aiui.test/chat")
    page = site.page
    page.wait_for_function("fetched === 1")
    page.evaluate("document.querySelector('main').textContent = 'one, and a reply that is longer'; aiuiWatchBuilds()")
    page.wait_for_function("fetched === 2", timeout=2500)
    assert page.evaluate("looks") == 3
