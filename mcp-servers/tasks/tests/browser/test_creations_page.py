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
        page.route("**/*", self.answer)

    def answer(self, route):
        req = route.request
        if "outside.test" in req.url:
            self.outside.append(req.url)
            return route.fulfill(body="x", headers={"Access-Control-Allow-Origin": "*"})
        if "/api/tasks/creations" not in req.url:
            return route.fulfill(body=HTML, content_type="text/html")
        if req.method == "PUT":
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
                "html": creation_page.wrap(self.kind, self.html, {"n": "4"})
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
    expect(site.page.locator("#said")).to_contain_text("Making it")
    site.status = "ready"
    expect(deck.get_by_text("Slide 1")).to_be_visible(timeout=8000)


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
