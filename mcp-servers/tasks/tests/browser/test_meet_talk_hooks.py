"""Talk inside a meeting (Meet in the office, 2026-12-03).

The meeting moves the office's team chat window into itself and marks it
`data-meet`. Inside that mark, and only there, agent-chat.js:
- reads every answer, typed or spoken (outside, typing turns reading off);
- keeps listening through silence and through the browser cutting it off,
  until the meeting's Mic button or End meeting stops it;
- reads through the meeting's own voices (window.AIUI_MEET.speech) rather
  than Open WebUI's read-aloud;
- says which agent is being read (an `aiui:speaking` event) so a tile can
  light up.
The page and the harness are the Talk tests' own (test_agent_talk).
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_agent_talk as talk                             # noqa: E402

browser = talk.browser

MEET = """
window.__meetSpoken = [];
window.__speaking = [];
window.__failFirst = false;
window.__fakeMeet = { speech: function (text, who) {
  window.__meetSpoken.push([text, who]);
  if (window.__failFirst) { window.__failFirst = false; return Promise.reject(new Error("503")); }
  return Promise.resolve("blob:meet-" + window.__meetSpoken.length);
} };
document.addEventListener("aiui:speaking", function (e) { window.__speaking.push(e.detail); });
"""


@pytest.fixture
def office(browser):
    pg = talk._open(browser, "office.html", init=talk.FAKE_SPEECH + MEET)
    pg.wait_for_selector("#cw-team #agent-thread .am.agent", state="visible")
    pg.wait_for_timeout(300)
    # After load: the office's own meeting module sets AIUI_MEET as it starts.
    pg.evaluate("() => { window.AIUI_MEET = window.__fakeMeet; }")
    yield pg
    pg.close()
    pg.srv.shutdown()


def _into_meeting(pg):
    pg.evaluate("() => document.querySelector('#cw-team').setAttribute('data-meet', '1')")


def _type(pg, words):
    turns = pg.locator("#agent-thread .aturn").count()
    box = pg.locator("#cw-team .ap-composer input[name=message]")
    box.fill(words)
    box.press("Enter")
    pg.wait_for_function("n => document.querySelectorAll('#agent-thread .aturn').length > n",
                         arg=turns)
    pg.wait_for_timeout(200)


def test_outside_a_meeting_a_typed_message_is_not_read(office):
    _type(office, "what did we decide")
    talk._answer(office, "Ada", "Thursday it is.")
    office.wait_for_timeout(400)
    assert office.evaluate("() => window.__meetSpoken.length") == 0
    assert office.spoken == []
    assert office.errors == [], office.errors


def test_in_a_meeting_a_typed_message_is_read_in_the_meetings_voice(office):
    _into_meeting(office)
    _type(office, "what did we decide")
    talk._answer(office, "Ada", "Thursday it is.")
    office.wait_for_function("() => window.__meetSpoken.length === 1")
    text, who = office.evaluate("() => window.__meetSpoken[0]")
    assert "Thursday it is." in text and who == "Ada"
    office.wait_for_function("() => window.__played.includes('blob:meet-1')")
    assert office.spoken == [], "Open WebUI's read-aloud is not used in a meeting"
    assert office.errors == [], office.errors


def test_in_a_meeting_silence_does_not_end_listening(office):
    _into_meeting(office)
    form = "document.querySelector('#cw-team .ap-composer')"
    assert office.evaluate("() => window.aiuiTalk.start(%s)" % form) is True
    office.wait_for_function("() => window.__recs.length && window.__recs.at(-1).started")
    office.wait_for_timeout(talk.IDLE * 2 + 500)
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % form) is True
    # The browser ending recognition by itself, more often than Talk allows.
    for _ in range(25):
        office.evaluate("() => window.__cut()")
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % form) is True
    office.evaluate("() => window.aiuiTalk.stop(%s)" % form)
    office.wait_for_timeout(300)
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % form) is False
    assert office.errors == [], office.errors


def test_outside_a_meeting_silence_still_ends_listening(office):
    form = "document.querySelector('#cw-team .ap-composer')"
    office.evaluate("() => window.aiuiTalk.start(%s)" % form)
    office.wait_for_timeout(talk.IDLE + 600)
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % form) is False


def test_speaking_events_name_the_agent(office):
    _into_meeting(office)
    _type(office, "who is on the calendar")
    talk._answer(office, "Mia", "Nobody today.")
    office.wait_for_function("() => window.__speaking.length >= 2")
    got = office.evaluate("() => window.__speaking")
    assert got[0] == {"who": "Mia", "on": True}
    assert got[-1] == {"who": "Mia", "on": False}


def test_stopping_the_reading_says_the_speaker_stopped(office):
    _into_meeting(office)
    office.evaluate("() => { window.__hold = true; }")
    _type(office, "who is on the calendar")
    talk._answer(office, "Mia", "Nobody today.")
    office.wait_for_function("() => window.__speaking.length === 1")
    office.evaluate("() => window.aiuiTalk.stopReading()")
    assert office.evaluate("() => window.__speaking.at(-1)") == {"who": "Mia", "on": False}


def test_a_failed_reading_is_skipped_and_listening_goes_on(office):
    _into_meeting(office)
    office.evaluate("() => { window.__failFirst = true; }")
    form = "document.querySelector('#cw-team .ap-composer')"
    office.evaluate("() => window.aiuiTalk.start(%s)" % form)
    office.wait_for_function("() => window.__recs.length && window.__recs.at(-1).started")
    turns = office.locator("#agent-thread .aturn").count()
    office.evaluate("() => window.__say('what is the plan for today')")
    office.wait_for_function("n => document.querySelectorAll('#agent-thread .aturn').length > n",
                             arg=turns)
    office.wait_for_timeout(200)
    recs = office.evaluate("() => window.__recs.length")
    talk._answer(office, "Ada", "First the launch.")
    talk._answer(office, "Mia", "Then the inbox.")
    office.wait_for_function("() => window.__played.length === 1")
    assert office.evaluate("() => window.__played[0]") == "blob:meet-2"
    # Back to listening once the reading is over.
    office.wait_for_function("n => window.__recs.length > n && window.__recs.at(-1).started",
                             arg=recs)
    assert office.errors == [], office.errors
