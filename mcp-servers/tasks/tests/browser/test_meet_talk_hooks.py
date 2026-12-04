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
window.__listening = [];
document.addEventListener("aiui:listening", function (e) { window.__listening.push(e.detail); });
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
    # The browser ending recognition by itself, more often than Talk allows,
    # each after a while (as Chrome does after a stretch of silence), so it
    # is not the recogniser dying at once (that is the "unstable" test).
    office.evaluate("() => { const real = Date.now; window.__off = 0;"
                    " Date.now = () => real() + window.__off; }")
    for _ in range(25):
        office.evaluate("() => { window.__off += 1500; window.__cut(); }")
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


# --- final review fixes (2026-12-03) -------------------------------------------

FORM = "document.querySelector('#cw-team .ap-composer')"


def _start(pg):
    pg.evaluate("() => window.aiuiTalk.start(%s)" % FORM)
    pg.wait_for_function("() => window.__recs.length && window.__recs.at(-1).started")


def test_in_a_meeting_a_hard_mic_error_stops_listening_and_says_why(office):
    """A desktop with no mic, or offline: the error used to restart the
    recogniser for ever, a note each time."""
    _into_meeting(office)
    _start(office)
    office.evaluate("() => { const r = window.__recs.at(-1);"
                    " r.onerror({ error: 'audio-capture' }); r.onend(); }")
    office.wait_for_timeout(400)
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % FORM) is False
    assert office.evaluate("() => window.__recs.length") == 1
    assert office.evaluate("() => window.__listening.at(-1)") == {"on": False, "why": "audio-capture"}


def test_a_recogniser_that_keeps_dying_at_once_is_given_up(office):
    _into_meeting(office)
    _start(office)
    for _ in range(8):
        office.evaluate("() => window.__cut()")
    office.wait_for_timeout(200)
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % FORM) is False
    assert office.evaluate("() => window.__recs.length") <= 6
    assert office.evaluate("() => window.__listening.at(-1).why") == "unstable"


def test_a_failed_meeting_send_reopens_the_mic(office):
    _into_meeting(office)
    _start(office)
    office.route("**/tasks/agents/chat/send", lambda r: r.fulfill(status=500, body="no"))
    recs = office.evaluate("() => window.__recs.length")
    box = office.locator("#cw-team .ap-composer input[name=message]")
    box.fill("this one fails")
    box.press("Enter")
    office.wait_for_function("n => window.__recs.length > n && window.__recs.at(-1).started", arg=recs)
    assert office.evaluate("() => window.aiuiTalk.listening(%s)" % FORM) is True


def test_resume_waits_for_a_round_still_answering(office):
    """Tapping a speaker stops them; the mic must not open while the next
    agent's answer is still on its way, or it hears that agent."""
    _into_meeting(office)
    office.evaluate("() => { window.__hold = true; }")
    _start(office)
    turns = office.locator("#agent-thread .aturn").count()
    office.evaluate("() => window.__say('everyone answer: are we ready')")
    office.wait_for_function("n => document.querySelectorAll('#agent-thread .aturn').length > n", arg=turns)
    talk._answer(office, "Ada", "Yes.")
    office.wait_for_function("() => window.__played.length === 1")
    office.evaluate("() => document.querySelector('#agent-thread').insertAdjacentHTML('beforeend',"
                    " '<div class=\"astream\" sse-connect=\"/x\" id=\"fake-stream\"></div>')")
    recs = office.evaluate("() => window.__recs.length")
    office.evaluate("() => { window.aiuiTalk.stopReading(); window.aiuiTalk.resume(%s); }" % FORM)
    office.wait_for_timeout(400)
    assert office.evaluate("() => window.__recs.length") == recs
    office.evaluate("() => { document.getElementById('fake-stream').remove();"
                    " window.aiuiTalk.resume(%s); }" % FORM)
    office.wait_for_function("n => window.__recs.length > n", arg=recs)


# --- reading at the pace it is said (live test, 2026-12-03) --------------------
# Ada read "Ada." before every answer, and her answer was typed in whole in
# five seconds while she went on reading it for twenty.

LONG = "First we ship the launch page, then we answer the inbox together."

#: A player whose place the test sets (duration 10 s, currentTime), that
#: never ends by itself, and a reading that starts only when released.
PACED = """() => {
  window.__hold = true;
  const P = window.Audio.prototype;
  window.Audio = function (src) { this.src = src; this.duration = 10; this.currentTime = 0;
                                  window.__clock = this; };
  window.Audio.prototype = P;
  window.AIUI_MEET = { speech: (t, w) => { window.__meetSpoken.push([t, w]);
    return new Promise(r => { window.__release = () => r('blob:slow'); }); } };
}"""

ROW = """() => {
  const rows = document.querySelectorAll('#agent-thread .am.agent');
  const r = rows[rows.length - 1];
  return { hidden: r.hidden, reading: r.hasAttribute('data-reading'),
           words: r.querySelectorAll('.atext .aw').length,
           shown: r.querySelectorAll('.atext .aw:not(.aw-wait)').length,
           waiting: r.querySelectorAll('.atext .aw-wait').length };
}"""


def test_in_a_meeting_the_reading_does_not_start_with_the_agents_name(office):
    """Each agent has a voice of its own and a tile that lights up; outside
    a meeting the name stays (one voice for everyone there)."""
    _into_meeting(office)
    _type(office, "everyone answer: are we ready")
    talk._answer(office, "Ada", "Yes.")
    talk._answer(office, "Mia", "Inbox is clear.")
    office.wait_for_function("() => window.__meetSpoken.length === 2")
    assert office.evaluate("() => window.__meetSpoken") == [
        ["Yes.", "Ada"], ["Inbox is clear.", "Mia"]]


def test_in_a_meeting_an_answer_is_typed_at_the_pace_it_is_read(office):
    _into_meeting(office)
    office.evaluate(PACED)
    _type(office, "what is the plan")
    talk._answer(office, "Ada", LONG)
    office.wait_for_function("() => window.__meetSpoken.length === 1")
    # Her voice has not started: none of it on screen yet, for longer than
    # the old typing took (2.6 s for these 66 characters).
    office.wait_for_timeout(2900)
    got = office.evaluate(ROW)
    assert got["hidden"] is True and got["reading"] is True, got
    office.evaluate("() => window.__release()")
    office.wait_for_function("() => window.__played.length === 1")
    office.wait_for_timeout(500)
    got = office.evaluate(ROW)
    assert got["hidden"] is False and got["words"] == 12 and got["shown"] <= 1, got
    office.evaluate("() => { window.__clock.currentTime = 5; }")
    office.wait_for_timeout(500)
    got = office.evaluate(ROW)
    assert 5 <= got["shown"] <= 7, got
    said = office.evaluate("() => window.aiuiTalk.reading()")
    assert said["who"] == "Ada" and said["text"] == LONG, said
    assert abs(said["part"] - 0.5) < 0.01, said
    office.evaluate("() => window.__clock.onended()")
    office.wait_for_timeout(400)
    got = office.evaluate(ROW)
    assert got["shown"] == 12 and got["waiting"] == 0 and got["reading"] is False, got
    assert office.evaluate("() => window.aiuiTalk.reading()") is None
    assert office.errors == [], office.errors


def test_a_reading_stopped_midway_shows_the_whole_answer(office):
    _into_meeting(office)
    office.evaluate(PACED)
    _type(office, "what is the plan")
    talk._answer(office, "Ada", LONG)
    office.wait_for_function("() => window.__meetSpoken.length === 1")
    office.evaluate("() => window.__release()")
    office.wait_for_function("() => window.__played.length === 1")
    office.wait_for_timeout(300)
    office.evaluate("() => window.aiuiTalk.stopReading()")
    office.wait_for_timeout(400)
    got = office.evaluate(ROW)
    assert got["hidden"] is False and got["waiting"] == 0 and got["reading"] is False, got
    assert office.evaluate("() => window.aiuiTalk.reading()") is None


def test_an_answer_whose_reading_fails_is_typed_as_before(office):
    _into_meeting(office)
    office.evaluate("() => { window.__failFirst = true; }")
    _type(office, "what is the plan")
    talk._answer(office, "Ada", "First the launch.")
    office.wait_for_function("() => window.__meetSpoken.length === 1")
    office.wait_for_timeout(2200)       # typed in over 1.5 s
    got = office.evaluate(ROW)
    assert got["hidden"] is False and got["waiting"] == 0 and got["reading"] is False, got
    assert office.errors == [], office.errors


# --- leftovers from the review (2026-12-04) --------------------------------------
# Every reading is a blob URL that holds its audio until it is given back.
# One that was stopped, skipped, or never played was never given back, so a
# long meeting kept every answer's audio in memory.

REVOKED = """() => { window.__revoked = [];
  const real = URL.revokeObjectURL.bind(URL);
  URL.revokeObjectURL = (u) => { window.__revoked.push(u); try { real(u); } catch (e) {} }; }"""


def test_a_reading_stopped_before_its_voice_arrives_gives_its_audio_back(office):
    _into_meeting(office)
    office.evaluate(PACED)
    office.evaluate(REVOKED)
    _type(office, "what is the plan")
    talk._answer(office, "Ada", LONG)
    office.wait_for_function("() => window.__meetSpoken.length === 1")
    office.evaluate("() => window.aiuiTalk.stopReading()")
    office.evaluate("() => window.__release()")
    office.wait_for_function("() => window.__revoked.includes('blob:slow')")
    assert office.evaluate("() => window.__played") == []
    assert office.errors == [], office.errors


def test_stopping_gives_back_the_playing_reading_and_the_ones_queued(office):
    _into_meeting(office)
    office.evaluate("() => { window.__hold = true; }")
    office.evaluate(REVOKED)
    _type(office, "everyone answer: are we ready")
    talk._answer(office, "Ada", "Yes.")
    talk._answer(office, "Mia", "Inbox is clear.")
    office.wait_for_function("() => window.__meetSpoken.length === 2 && window.__played.length === 1")
    office.wait_for_timeout(200)
    office.evaluate("() => window.aiuiTalk.stopReading()")
    office.wait_for_function("() => window.__revoked.includes('blob:meet-2')")
    assert "blob:meet-1" in office.evaluate("() => window.__revoked")
    assert office.evaluate("() => window.__played") == ["blob:meet-1"]
    assert office.errors == [], office.errors
