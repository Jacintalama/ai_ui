"""Meet in the office (2026-12-03): the meeting screen.

A Meet button pops a meeting up over the office. Every agent has a tile
that says listening, thinking or speaking; the person has a tile with their
camera; the office's own team chat window moves inside for typing,
pictures, files and approvals, and goes back on End meeting, the only way
out. It never scrolls. Each agent's voice can be chosen.
Design: docs/superpowers/specs/2026-12-03-office-meet-design.md.
The page and harness are the Talk tests' own (test_agent_talk).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_agent_talk as talk                             # noqa: E402

browser = talk.browser

TEN = [{"id": "agent-%s-%02d" % (n.lower(), i), "name": n,
        "meta": {"role": "Helper", "toolIds": [], "skillIds": []},
        "params": {}, "user_id": "me", "created_at": i, "updated_at": i}
       for i, n in enumerate(["Ada", "Crane", "Cutter", "Iris", "Kai", "Mia",
                              "Nora", "Rex", "Vera", "Zed"])]

CAMERA = """
window.__tracks = [];
window.__made = 0;
window.__gum = 0;
window.__gumDelay = 0;
window.__blockCamera = false;
navigator.mediaDevices = navigator.mediaDevices || {};
navigator.mediaDevices.getUserMedia = function () {
  window.__gum++;
  if (window.__blockCamera) return Promise.reject(new DOMException("denied", "NotAllowedError"));
  const c = document.createElement("canvas"); c.width = 320; c.height = 240;
  const g = c.getContext("2d");
  (function paint() { g.fillStyle = "#3a6"; g.fillRect(0, 0, 320, 240); requestAnimationFrame(paint); })();
  const s = c.captureStream(15);
  s.getTracks().forEach(t => { window.__made++; const stop = t.stop.bind(t); t.stop = () => { window.__tracks.push("stopped"); stop(); }; });
  return new Promise(res => setTimeout(() => res(s), window.__gumDelay));
};
"""

VOICES = {"voices": [{"id": v, "label": v.title(), "accent": "US", "gender": "Female",
                      "preview": "/tasks/static/voices/%s.mp3" % v}
                     for v in ["amy", "lessac", "joe", "alan", "alba", "cori", "kristin",
                               "ljspeech", "bryce", "john", "norman", "sam"]],
          "chosen": {}}


def _open(browser, monkeypatch, agents=None, init=talk.FAKE_SPEECH + CAMERA,
          size=(1500, 1000)):
    if agents is not None:
        monkeypatch.setattr(talk, "AGENTS", agents)
    pg = talk._open(browser, "office.html", init=init)
    pg.set_viewport_size({"width": size[0], "height": size[1]})
    pg.posts, pg.puts, pg.speech = [], [], []

    def send(r):
        raw = r.request.post_data_buffer or b""
        pg.posts.append(raw)
        text = ""
        if b"multipart" not in (r.request.headers.get("content-type") or "").encode():
            import urllib.parse
            text = (urllib.parse.parse_qs(raw.decode()).get("message") or [""])[0]
        r.fulfill(status=200, content_type="text/html",
                  body=talk.render.turn_open(text or "said", "t%d" % len(pg.posts),
                                             at=talk._now()) + talk.render.turn_close())

    def voices(r):
        if r.request.method == "PUT":
            pg.puts.append((r.request.url, json.loads(r.request.post_data or "{}")))
            r.fulfill(status=204, body="")
            return
        r.fulfill(status=200, content_type="application/json", body=json.dumps(VOICES))

    def speech(r):
        pg.speech.append(json.loads(r.request.post_data or "{}"))
        r.fulfill(status=200, content_type="audio/wav", body=b"RIFFfake")

    pg.route("**/tasks/agents/chat/send", send)
    pg.route("**/tasks/agents/voices**", voices)
    pg.route("**/tasks/agents/speech", speech)
    pg.wait_for_selector("#cw-team #agent-thread .am.agent", state="visible")
    pg.wait_for_timeout(300)
    return pg


@pytest.fixture
def office(browser, monkeypatch):
    pg = _open(browser, monkeypatch)
    yield pg
    pg.close()
    pg.srv.shutdown()


def _meet(pg):
    pg.locator("#brain-actions .meet-open").click()
    pg.wait_for_selector("dialog.meet[open]")
    pg.wait_for_timeout(200)


def _end(pg):
    pg.locator("dialog.meet .meet-end").click()
    pg.wait_for_selector("dialog.meet:not([open])", state="attached")


def test_meet_opens_as_a_modal_and_only_end_meeting_closes_it(office):
    _meet(office)
    office.keyboard.press("Escape")
    office.wait_for_timeout(150)
    assert office.locator("dialog.meet[open]").count() == 1
    office.mouse.click(4, 4)        # the backdrop
    office.wait_for_timeout(150)
    assert office.locator("dialog.meet[open]").count() == 1
    _end(office)
    assert office.locator("dialog.meet[open]").count() == 0
    assert office.errors == [], office.errors


def test_the_team_window_moves_in_and_back(office):
    _meet(office)
    where = office.evaluate("() => !!document.querySelector('dialog.meet #cw-team[data-meet]')")
    assert where
    assert office.locator('#cw-team input[name="meet"]').get_attribute("value") == "1"
    _end(office)
    got = office.evaluate(
        "() => { const w = document.getElementById('cw-team');"
        " return [w.parentElement.id, w.hasAttribute('data-meet'),"
        " !!w.querySelector('input[name=meet]'), !!w.querySelector('input[name=camera]')]; }")
    assert got == ["chatdock-open", False, False, False]
    box = office.locator("#cw-team .ap-composer input[name=message]")
    box.fill("back in the dock")
    box.press("Enter")
    office.wait_for_function("() => document.querySelectorAll('#agent-thread .aturn').length > 0")
    office.wait_for_timeout(200)
    assert b"meet" not in office.posts[-1]
    talk._answer(office, "Ada", "Heard you.")
    office.wait_for_timeout(300)
    assert office.speech == [] and office.spoken == []


@pytest.mark.parametrize("size", [(1280, 800), (390, 760)])
def test_the_meeting_never_scrolls(browser, monkeypatch, size):
    # Opened wide, then the screen changes size: at phone width the office's
    # own chat window sits over the top bar, for every button there.
    pg = _open(browser, monkeypatch, agents=TEN)
    try:
        _meet(pg)
        pg.set_viewport_size({"width": size[0], "height": size[1]})
        pg.wait_for_timeout(300)
        tiles = pg.locator("dialog.meet .meet-tile").count()
        assert tiles == 11, tiles
        for chat in (False, True):
            if chat:
                pg.locator("dialog.meet .meet-chatbtn").click()
                pg.wait_for_timeout(250)
            got = pg.evaluate("() => { const d = document.querySelector('dialog.meet');"
                              " return [d.scrollHeight, d.clientHeight]; }")
            assert got[0] <= got[1], (size, chat, got)
        assert pg.errors == [], pg.errors
    finally:
        pg.close()
        pg.srv.shutdown()


def test_a_tile_per_agent_and_who_is_speaking(office):
    _meet(office)
    names = office.locator("dialog.meet .meet-tile .meet-name").all_inner_texts()
    assert [n.split()[0] for n in names] == ["Ada", "Mia", "You"], names
    assert "Host" in names[0]
    office.evaluate("() => { window.__stopped = 0; const f = window.aiuiTalk.stopReading;"
                    " window.aiuiTalk.stopReading = () => { window.__stopped++; f(); }; }")
    office.evaluate("() => document.dispatchEvent(new CustomEvent('aiui:speaking',"
                    " { detail: { who: 'Mia', on: true } }))")
    mia = office.locator('dialog.meet .meet-tile[data-agent-id="agent-mia-77"]')
    assert mia.get_attribute("data-state") == "speaking"
    mia.click()
    assert office.evaluate("() => window.__stopped") == 1
    office.evaluate("() => document.dispatchEvent(new CustomEvent('aiui:speaking',"
                    " { detail: { who: 'Mia', on: false } }))")
    assert mia.get_attribute("data-state") == "listening"


def test_camera_only_when_pressed_and_end_stops_it(office):
    _meet(office)
    assert office.evaluate("() => window.__gum") == 0
    office.locator("dialog.meet .meet-camera").click()
    office.wait_for_function("() => { const v = document.querySelector('dialog.meet video');"
                             " return v && v.readyState >= 2 && v.videoWidth > 0; }")
    assert office.evaluate("() => window.__gum") == 1
    office.locator("dialog.meet .meet-chatbtn").click()
    box = office.locator("#cw-team .ap-composer input[name=message]")
    box.fill("how do I look")
    box.press("Enter")
    office.wait_for_timeout(400)
    sent = office.posts[-1]
    assert b'filename="camera.jpg"' in sent
    assert b'name="camera"\r\n\r\n1' in sent
    assert b'name="meet"\r\n\r\n1' in sent
    office.locator("dialog.meet .meet-camera").click()
    office.wait_for_timeout(150)
    assert office.evaluate("() => window.__tracks.length") >= 1
    box.fill("and now")
    box.press("Enter")
    office.wait_for_timeout(400)
    assert b"camera.jpg" not in office.posts[-1]
    office.locator("dialog.meet .meet-camera").click()
    office.wait_for_timeout(300)
    before = office.evaluate("() => window.__tracks.length")
    _end(office)
    assert office.evaluate("() => window.__tracks.length") > before
    assert office.errors == [], office.errors


def test_a_blocked_camera_says_so_and_stays_off(office):
    office.evaluate("() => { window.__blockCamera = true; }")
    _meet(office)
    office.locator("dialog.meet .meet-camera").click()
    line = office.locator("dialog.meet .meet-line")
    line.wait_for(state="visible")
    assert "camera is blocked" in line.inner_text()
    assert office.locator("dialog.meet .meet-camera").get_attribute("aria-pressed") == "false"


def test_a_camera_unplugged_mid_meeting_turns_camera_off_and_says_so(office):
    """Unplugged, or permission taken away in the browser's settings: the
    track ends. Before, Camera stayed on and every message carried the last
    frame it ever got, frozen (review of PR #322)."""
    _meet(office)
    office.locator("dialog.meet .meet-camera").click()
    office.wait_for_function("() => { const v = document.querySelector('dialog.meet video');"
                             " return v && v.readyState >= 2 && v.videoWidth > 0; }")
    office.evaluate("() => document.querySelector('dialog.meet video').srcObject"
                    ".getVideoTracks()[0].dispatchEvent(new Event('ended'))")
    line = office.locator("dialog.meet .meet-line")
    line.wait_for(state="visible")
    assert "camera stopped" in line.inner_text().lower()
    assert office.locator("dialog.meet .meet-camera").get_attribute("aria-pressed") == "false"
    assert office.evaluate("() => document.querySelector('dialog.meet video').hidden") is True
    office.locator("dialog.meet .meet-chatbtn").click()
    box = office.locator("#cw-team .ap-composer input[name=message]")
    box.fill("can you see me")
    box.press("Enter")
    office.wait_for_timeout(400)
    assert b"camera.jpg" not in office.posts[-1]
    # Pressing Camera again asks the browser again.
    office.locator("dialog.meet .meet-camera").click()
    office.wait_for_function("() => window.__gum === 2")
    assert office.errors == [], office.errors


def _ask(pg, ask_id, who="Ada"):
    html = talk.render.approval_bubble(who, ask_id, [
        {"function": {"name": "send_email", "arguments": '{"to": "team"}'}}])
    pg.evaluate("h => document.querySelector('#agent-thread').insertAdjacentHTML('beforeend', h)",
                html)


def test_an_approval_asked_in_a_meeting_opens_chat_once(office):
    """A voice meeting starts with Chat closed, and the Yes and No are only
    there: the agent said it was waiting, and nothing on screen showed
    where to answer (review of PR #322)."""
    _meet(office)
    chat = office.locator("dialog.meet .meet-chat")
    assert chat.is_hidden()
    _ask(office, "q1")
    chat.wait_for(state="visible")
    assert office.locator("dialog.meet .meet-chatbtn").get_attribute("aria-pressed") == "true"
    assert "Ada is asking before acting" in office.locator("dialog.meet .meet-line").inner_text()
    assert office.locator("#await-q1 button", has_text="Yes").is_visible()
    # Closed again by the person: the same question does not reopen it...
    office.locator("dialog.meet .meet-chatbtn").click()
    office.evaluate("() => document.querySelector('#await-q1 .atext').append(' ')")
    office.wait_for_timeout(300)
    assert chat.is_hidden()
    # ...a new one does.
    _ask(office, "q2", who="Mia")
    chat.wait_for(state="visible")
    assert "Mia is asking before acting" in office.locator("dialog.meet .meet-line").inner_text()
    # Both answered: the line goes.
    office.evaluate("() => document.querySelectorAll('.am.agent.awaiting').forEach(r => r.remove())")
    office.locator("dialog.meet .meet-line").wait_for(state="hidden")
    assert office.errors == [], office.errors


def test_an_approval_waiting_from_before_opens_chat_with_the_meeting(office):
    _ask(office, "q0")
    _meet(office)
    office.locator("dialog.meet .meet-chat").wait_for(state="visible")
    assert office.errors == [], office.errors


def test_captions_are_not_rewritten_when_nothing_new_was_said(office):
    """The captions are a live region: every rewrite can be read out again
    by a screen reader. The thread changes all the time while a round runs
    (working lines, times, grouping), and each change rewrote the same
    words (review of PR #322)."""
    _meet(office)
    # Mic off: the stand-in recogniser ends at once on abort, and a typed
    # message's abort would empty the box before it is sent (Chrome ends
    # it later, after the send).
    office.locator("dialog.meet .meet-mic").click()
    office.locator("dialog.meet .meet-chatbtn").click()
    box = office.locator("#cw-team .ap-composer input[name=message]")
    box.fill("hello team")
    box.press("Enter")
    office.wait_for_function("() => document.querySelector('dialog.meet .meet-captions')"
                             ".textContent.includes('hello team')")
    office.wait_for_timeout(300)
    office.evaluate("""() => { window.__writes = 0;
      const c = document.querySelector('dialog.meet .meet-captions');
      new MutationObserver(() => { if (c.getAttribute('aria-live') !== 'off') window.__writes++; })
        .observe(c, { childList: true, subtree: true, characterData: true }); }""")
    for i in range(10):
        office.evaluate("i => { const t = document.querySelector('#agent-thread');"
                        " const n = document.createElement('div'); n.className = 'awork';"
                        " n.textContent = 'Ada is working ' + i; t.appendChild(n); n.remove(); }", i)
    office.wait_for_timeout(300)
    assert office.evaluate("() => window.__writes") == 0
    assert "hello team" in office.locator("dialog.meet .meet-captions").inner_text()


def test_without_speech_recognition_there_is_no_mic(browser, monkeypatch):
    no_ears = talk.FAKE_SPEECH.replace(
        "window.SpeechRecognition = FakeRecognition;", "").replace(
        "window.webkitSpeechRecognition = FakeRecognition;", "")
    pg = _open(browser, monkeypatch, init=talk.NO_SPEECH + no_ears + CAMERA)
    try:
        _meet(pg)
        assert pg.locator("dialog.meet .meet-mic").is_hidden()
        pg.locator("dialog.meet .meet-chatbtn").click()
        box = pg.locator("#cw-team .ap-composer input[name=message]")
        box.fill("anyone there")
        box.press("Enter")
        pg.wait_for_timeout(300)
        talk._answer(pg, "Ada", "I am here.")
        pg.wait_for_function("() => window.__played.length >= 1")
        assert pg.speech and "I am here." in pg.speech[-1]["text"]
        assert pg.errors == [], pg.errors
    finally:
        pg.close()
        pg.srv.shutdown()


def test_choosing_a_voice(office):
    _meet(office)
    ada = office.locator('dialog.meet .meet-tile[data-agent-id="agent-ada-0001"]')
    assert ada.locator(".meet-voice").inner_text() == "Amy"
    ada.locator(".meet-voice").click()
    picker = office.locator("dialog.meet .meet-picker")
    picker.wait_for(state="visible")
    assert picker.locator(".meet-pick").count() == 12
    picker.locator('.meet-play[data-voice="alan"]').click()
    office.wait_for_function("() => window.__played.some(s => s.endsWith('/voices/alan.mp3'))")
    picker.locator('.meet-choose[data-voice="alan"]').click()
    office.wait_for_timeout(200)
    assert office.puts[-1][0].endswith("/tasks/agents/voices/agent-ada-0001")
    assert office.puts[-1][1] == {"voice": "alan"}
    assert ada.locator(".meet-voice").inner_text() == "Alan"
    office.evaluate("() => window.AIUI_MEET.speech('Hello.', 'Ada')")
    office.wait_for_timeout(200)
    assert office.speech[-1] == {"text": "Hello.", "voice": "alan"}


# --- final review fixes (2026-12-03) -------------------------------------------

def test_a_mic_that_stops_turns_mic_off_with_a_line(office):
    _meet(office)
    assert office.locator("dialog.meet .meet-mic").get_attribute("aria-pressed") == "true"
    office.evaluate("() => document.dispatchEvent(new CustomEvent('aiui:listening',"
                    " { detail: { on: false, why: 'not-allowed' } }))")
    assert office.locator("dialog.meet .meet-mic").get_attribute("aria-pressed") == "false"
    assert "microphone is blocked" in office.locator("dialog.meet .meet-line").inner_text()


def test_pressing_camera_twice_quickly_leaves_no_camera_on(office):
    office.evaluate("() => { window.__gumDelay = 300; }")
    _meet(office)
    cam = office.locator("dialog.meet .meet-camera")
    cam.click()
    cam.click()
    office.wait_for_timeout(700)
    assert cam.get_attribute("aria-pressed") == "false"
    assert office.evaluate("() => window.__made") == office.evaluate("() => window.__tracks.length")
    _end(office)
    assert office.evaluate("() => window.__made") == office.evaluate("() => window.__tracks.length")


def test_readings_are_asked_for_one_at_a_time(office):
    _meet(office)
    office.evaluate("""() => { window.__inflight = 0; window.__most = 0; const f = window.fetch;
      window.fetch = (u, o) => {
        if (String(u).indexOf('/tasks/agents/speech') !== -1) {
          window.__inflight++; window.__most = Math.max(window.__most, window.__inflight);
          return new Promise(res => setTimeout(() => { window.__inflight--;
            res(new Response(new Blob(['RIFF']), { status: 200 })); }, 200));
        }
        return f(u, o);
      }; }""")
    office.evaluate("() => Promise.all([window.AIUI_MEET.speech('a', 'Ada'),"
                    " window.AIUI_MEET.speech('b', 'Mia'), window.AIUI_MEET.speech('c', 'Ada')])")
    assert office.evaluate("() => window.__most") == 1


def test_tapping_a_speaker_resumes_rather_than_starts(office):
    _meet(office)
    office.evaluate("() => { window.__starts = 0; window.__resumes = 0;"
                    " const s = window.aiuiTalk.start, r = window.aiuiTalk.resume;"
                    " window.aiuiTalk.start = f => { window.__starts++; return s(f); };"
                    " window.aiuiTalk.resume = f => { window.__resumes++; return r(f); }; }")
    office.evaluate("() => document.dispatchEvent(new CustomEvent('aiui:speaking',"
                    " { detail: { who: 'Mia', on: true } }))")
    office.locator('dialog.meet .meet-tile[data-agent-id="agent-mia-77"]').click()
    assert office.evaluate("() => [window.__starts, window.__resumes]") == [0, 1]


def test_every_automatic_voice_is_one_the_meeting_offers(browser, monkeypatch):
    pg = _open(browser, monkeypatch, agents=TEN)
    try:
        _meet(pg)
        labels = pg.locator("dialog.meet .meet-tile .meet-voice").all_inner_texts()
        assert len(labels) == 10
        # Ada keeps Amy; everyone else gets a voice free for anything.
        assert labels[0] == "Amy", labels
        free = {"Joe", "Alba", "Cori", "Kristin", "Ljspeech", "Bryce", "John", "Norman", "Sam"}
        assert set(labels[1:]) <= free, labels
    finally:
        pg.close()
        pg.srv.shutdown()


#: A player whose place the test sets, that never ends by itself.
PACED_AUDIO = """() => {
  window.__hold = true;
  const P = window.Audio.prototype;
  window.Audio = function (src) { this.src = src; this.duration = 10; this.currentTime = 0;
                                  window.__clock = this; };
  window.Audio.prototype = P;
}"""


def test_captions_follow_the_voice(office):
    """Live, 2026-12-03: the caption held Ada's whole answer (its first two
    lines) the moment it landed, while she read it for twenty seconds."""
    _meet(office)
    office.evaluate(PACED_AUDIO)
    office.locator("dialog.meet .meet-chatbtn").click()
    box = office.locator("#cw-team .ap-composer input[name=message]")
    box.fill("what is the plan")
    box.press("Enter")
    office.wait_for_function("() => document.querySelectorAll('#agent-thread .aturn').length > 0")
    office.wait_for_timeout(200)
    talk._answer(office, "Ada", "First we ship the launch page, then we answer the inbox together.")
    office.wait_for_function("() => window.__played.length === 1")
    office.wait_for_timeout(400)
    cap = office.locator("dialog.meet .meet-captions")
    assert cap.inner_text().startswith("Ada") and "First" not in cap.inner_text(), cap.inner_text()
    office.evaluate("() => { window.__clock.currentTime = 5; }")
    office.wait_for_timeout(400)
    said = cap.inner_text()
    assert "launch" in said and "inbox" not in said, said
    office.evaluate("() => window.__clock.onended()")
    office.wait_for_timeout(400)
    assert "inbox together." in cap.inner_text(), cap.inner_text()
    assert office.errors == [], office.errors
