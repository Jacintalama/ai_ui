"""The office on a phone (2026-12-04).

Found with Playwright on the live site at the narrowest window Chrome allows
(487px): the row of buttons beside The Brain was 770px wide, so search and
zoom were off screen, Meet sat at 389 to 442px (off a 390px phone), and the
team chat window covered the floor. "Call a team meeting" broke onto three
lines.

Both ways the page is seen: on its own (with its top bar), and as the shell's
Agent Office pane (framed, html.shell, the search moved beside The Brain).
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_office_meet as meet                              # noqa: E402

browser = meet.browser

PHONE = (390, 844)
#: The shell's pane on a phone: the screen less the shell's own top bar.
PANE = (390, 790)

MEASURE = """() => {
  const vw = innerWidth;
  const rect = e => e.getBoundingClientRect();
  const onTop = e => { const b = rect(e);
    const t = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return !!t && (t === e || e.contains(t)); };
  const items = [...document.querySelectorAll(
      '.brain > a, .brain .search, .brain-actions .btn, .zoom .zoom-btn')]
    .filter(e => e.offsetParent !== null);
  const brain = rect(document.querySelector('.brain'));
  const win = document.querySelector('#chatdock-open .cw');
  return {
    vw: vw, vh: innerHeight, pageWide: document.documentElement.scrollWidth,
    off: items.filter(e => { const b = rect(e); return b.left < 0 || b.right > vw; })
              .map(e => e.textContent.trim() || e.className),
    covered: items.filter(e => !onTop(e)).map(e => e.textContent.trim() || e.className),
    tall: items.filter(e => rect(e).height > 40).map(e => e.textContent.trim()),
    brainBottom: brain.bottom,
    win: win ? { top: rect(win).top, height: rect(win).height } : null,
  };
}"""


class _MP:
    def setattr(self, *a):
        pass


def _bare(browser):
    return meet._open(browser, _MP(), size=PHONE), None


def _shell(browser):
    pg = meet._open(browser, _MP(), size=PHONE)
    url = pg.url
    pg.set_content('<body style="margin:0"><iframe src="%s" style="width:%dpx;height:%dpx;'
                   'border:0;display:block"></iframe></body>' % (url, PANE[0], PANE[1]))
    fr = pg.frames[1]
    fr.wait_for_selector("#cw-team #agent-thread .am.agent", state="visible")
    fr.wait_for_function("() => document.documentElement.classList.contains('shell')")
    pg.wait_for_timeout(400)
    return pg, fr


@pytest.fixture(params=["bare", "shell"])
def phone(browser, request):
    pg, fr = (_bare if request.param == "bare" else _shell)(browser)
    yield pg, (fr or pg)
    pg.close()
    pg.srv.shutdown()


def test_every_button_beside_the_brain_is_on_screen_and_on_top(phone):
    pg, page = phone
    got = page.evaluate(MEASURE)
    assert got["pageWide"] <= got["vw"], got
    assert got["off"] == [], got
    assert got["covered"] == [], got
    assert got["tall"] == [], "a button broke onto more lines: %s" % got


def test_the_open_chat_window_leaves_the_floor_in_sight(phone):
    pg, page = phone
    got = page.evaluate(MEASURE)
    assert got["win"], got
    assert got["win"]["top"] >= got["brainBottom"], got
    assert got["win"]["height"] <= got["vh"] * 0.6, got


def test_meet_opens_from_a_phone(phone):
    pg, page = phone
    page.locator(".brain-actions .meet-open").click()
    page.wait_for_selector("dialog.meet[open]")
    end = page.locator("dialog.meet .meet-end")
    assert end.is_visible()
    box = end.bounding_box()
    vw = page.evaluate("() => innerWidth")
    assert box["x"] >= 0 and box["x"] + box["width"] <= vw
    end.click()
    page.wait_for_selector("dialog.meet:not([open])", state="attached")
    assert pg.errors == [], pg.errors
