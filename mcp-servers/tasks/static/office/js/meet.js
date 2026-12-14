// Meet in the office (2026-12-03): "a meeting like a virtual meet ... the
// agents listen and wait to talk if they are mentioned ... the AI can see
// them like in the camera, or voice only."
//
// A Meet button pops this up over the floor; End meeting is the only way out
// (Escape is refused, a click outside does nothing). It MOVES the dock's team
// window inside while it is open and puts it back after, so sending,
// streaming, Talk, pictures, files and approvals are the code that already
// runs. The window is marked data-meet, which is what agent-chat.js reads to
// read every answer aloud in the meeting's own voices, keep listening, and
// say who is speaking. A message from here carries meet=1, so the server
// sends one that names nobody to the host (routes_agent_chat).
//
// Never scrolls: fit() picks the columns and rows that give every tile the
// most room. Design: docs/superpowers/specs/2026-12-03-office-meet-design.md.
import { esc, authHeaders } from "./util.js";

var S = null, opts = null;
var dlg = null, stage = null, chatBox = null, captions = null, line = null, picker = null;
var win = null, form = null, home = null, watcher = null, clock = null, started = 0;
var micOn = false, cam = null, camWanted = false, camPending = false, speakingWho = null;
//: Readings are asked for one at a time, each given up after SPEECH_WAIT_MS
//: (the server also allows one per person at a time).
var speechQueue = Promise.resolve();
var SPEECH_WAIT_MS = 40000;
var VOICES = null, CHOSEN = {};
//: The meeting's voices, meet_voice.MEET_VOICES order (Ryan, the slow
//: "-high" model, is the video generator's only), until the server's list lands.
var OFFERED = ["amy", "lessac", "joe", "alan", "alba",
               "cori", "kristin", "ljspeech", "bryce", "john", "norman", "sam"];
//: An agent with no voice chosen gets one of these: free for anything, a
//: paid product included (meet_voice.FREE_VOICES, kept equal by a test).
var AUTO = ["joe", "alba", "cori", "kristin", "ljspeech", "bryce", "john", "norman", "sam"];
//: A still is shrunk to this long edge, as an attached picture is (PIC_EDGE).
var STILL_EDGE = 1600;
var STILL_NAME = "camera.jpg";

var ICON = {
  mic: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>',
  camera: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="6" width="13" height="12" rx="2"/><path d="M16 10l5-3v10l-5-3z"/></svg>',
  chat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/></svg>'
};

function hash(s) {
  var h = 0;
  s = String(s || "");
  for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 2147483647;
  return h;
}

//: An agent's voice when the person has chosen none: Ada a woman's voice,
//: everyone else by their id, so adding or deleting an agent moves nobody.
export function autoVoice(agent) {
  if (String((agent && agent.name) || "").trim().toLowerCase() === "ada") return "amy";
  return AUTO[hash(agent && agent.id) % AUTO.length];
}
function voiceOf(agent) { return CHOSEN[agent.id] || autoVoice(agent); }
function labelOf(id) {
  var v = (VOICES || []).filter(function (x) { return x.id === id; })[0];
  return v ? v.label : String(id).charAt(0).toUpperCase() + String(id).slice(1);
}

function agents() { return (S && S.AGENTS) || []; }
function host() {
  var all = agents();
  return all.filter(function (a) { return String(a.name || "").trim().toLowerCase() === "ada"; })[0] || all[0] || null;
}
function agentByName(name) {
  var all = agents(), n = String(name || "");
  return all.filter(function (a) { return a.name === n; })[0] ||
    all.filter(function (a) { return String(a.name || "").toLowerCase() === n.toLowerCase(); })[0] || null;
}

function build() {
  if (dlg) return;
  dlg = document.createElement("dialog");
  dlg.className = "meet";
  dlg.setAttribute("aria-labelledby", "meet-title");
  dlg.innerHTML =
    '<div class="meet-top">' +
      '<div class="meet-where"><h2 id="meet-title">Voice meeting</h2><span>Every agent hears you. The one you name answers.</span></div>' +
      '<div class="meet-facts"><span class="meet-live"><i></i><span class="meet-clock">00:00</span></span><span class="meet-count"></span></div>' +
    '</div>' +
    '<div class="meet-body"><div class="meet-stage" aria-live="off"></div><aside class="meet-chat" hidden></aside></div>' +
    '<div class="meet-captions" aria-live="polite"></div>' +
    '<p class="meet-line" role="status" hidden></p>' +
    '<div class="meet-controls">' +
      '<button type="button" class="btn ghost meet-mic" aria-pressed="false">' + ICON.mic + '<span>Mic off</span></button>' +
      '<button type="button" class="btn ghost meet-camera" aria-pressed="false">' + ICON.camera + '<span>Camera off</span></button>' +
      '<button type="button" class="btn ghost meet-chatbtn" aria-pressed="false">' + ICON.chat + '<span>Chat</span></button>' +
      '<button type="button" class="btn meet-end">End meeting</button>' +
    '</div>' +
    '<div class="meet-picker" role="dialog" aria-label="Choose a voice" hidden></div>';
  document.body.appendChild(dlg);
  stage = dlg.querySelector(".meet-stage");
  chatBox = dlg.querySelector(".meet-chat");
  captions = dlg.querySelector(".meet-captions");
  line = dlg.querySelector(".meet-line");
  picker = dlg.querySelector(".meet-picker");

  // Only End meeting closes it.
  dlg.addEventListener("cancel", function (e) {
    e.preventDefault();
    if (!picker.hidden) closePicker();
  });
  dlg.addEventListener("click", function (e) {
    var t = e.target;
    if (t.closest(".meet-end")) { end(); return; }
    if (t.closest(".meet-mic")) { setMic(!micOn); return; }
    if (t.closest(".meet-camera")) { setCamera(!camWanted); return; }
    if (t.closest(".meet-chatbtn")) { setChat(chatBox.hidden); return; }
    var pickBtn = t.closest(".meet-voice");
    if (pickBtn) { openPicker(pickBtn.closest(".meet-tile").getAttribute("data-agent-id")); return; }
    var play = t.closest(".meet-play");
    if (play) { playSample(play.getAttribute("data-voice")); return; }
    var choose = t.closest(".meet-choose, .meet-auto");
    if (choose) { chooseVoice(picker.getAttribute("data-for"), choose.getAttribute("data-voice") || null); return; }
    if (!picker.hidden && !t.closest(".meet-picker")) { closePicker(); return; }
    var tile = t.closest('.meet-tile[data-state="speaking"]');
    if (tile) stopSpeaker();
  });
  dlg.addEventListener("keydown", function (e) {
    var tile = e.target.closest && e.target.closest('.meet-tile[data-state="speaking"]');
    if (tile && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); stopSpeaker(); }
  });
  window.addEventListener("resize", fit);
  if (window.ResizeObserver) new ResizeObserver(fit).observe(stage);
}

//: Tap a speaker: that reading stops, and the mic reopens only once nothing
//: else is being read or still on its way (resume), so it never hears the
//: next agent of the round as you.
function stopSpeaker() {
  var talk = window.aiuiTalk;
  if (!talk) return;
  talk.stopReading();
  if (micOn && form && talk.resume) talk.resume(form);
}

function say(words) {
  line.textContent = words || "";
  line.hidden = !words;
  fit();
}

// --- tiles -------------------------------------------------------------------

function tileHtml(a) {
  var state = tileState(a);
  var face = opts.robot(a.id, state === "thinking" ? "working" : state === "speaking" ? "ready" : "idle", "meet");
  var colour = opts.colourOf ? opts.colourOf(a.id) : "";
  var isHost = host() && host().id === a.id;
  return '<div class="meet-tile" data-agent-id="' + esc(a.id) + '" data-state="' + state + '"' +
    (colour ? ' style="--tile-accent: ' + esc(colour) + '"' : "") + '>' +
    '<div class="meet-fig">' + face + '</div>' +
    '<div class="meet-name">' + esc(a.name || a.id) + (isHost ? ' <span class="meet-host">Host</span>' : "") + '</div>' +
    '<button type="button" class="meet-voice" aria-label="Voice for ' + esc(a.name || a.id) +
      ': ' + esc(labelOf(voiceOf(a))) + '. Change it">' + esc(labelOf(voiceOf(a))) + '</button>' +
    '<div class="meet-state">' + label(state) + '</div>' +
  '</div>';
}
function label(state) { return state === "thinking" ? "thinking" : state === "speaking" ? "speaking" : "listening"; }
function tileState(a) {
  if (speakingWho !== null && a === agentByName(speakingWho)) return "speaking";
  var st = opts.stateOf ? opts.stateOf(a.id) : null;
  return st && st.key === "working" ? "thinking" : "listening";
}

function drawTiles() {
  var you = stage.querySelector(".meet-you");
  stage.innerHTML = agents().map(tileHtml).join("");
  if (!you) {
    you = document.createElement("div");
    you.className = "meet-tile meet-you";
    you.innerHTML = '<div class="meet-cam"><video muted playsinline hidden></video>' +
      '<span class="meet-initial">You</span><i class="meet-flash"></i></div>' +
      '<div class="meet-name">You</div>' +
      '<div class="meet-meter" aria-hidden="true"><i></i><i></i><i></i><i></i></div>';
  }
  you.setAttribute("data-mic", micOn ? "on" : "off");
  stage.appendChild(you);
  dlg.querySelector(".meet-count").textContent = agents().length + " agents";
  stage.querySelectorAll('.meet-tile[data-state="speaking"]').forEach(function (t) { t.tabIndex = 0; });
  fit();
}

//: The office's own redraw calls this on every change of an agent's state.
export function drawMeet() {
  if (!dlg || !dlg.open) return;
  var ids = Array.prototype.map.call(stage.querySelectorAll(".meet-tile[data-agent-id]"),
    function (t) { return t.getAttribute("data-agent-id"); }).join(",");
  if (ids !== agents().map(function (a) { return a.id; }).join(",")) { drawTiles(); return; }
  agents().forEach(function (a) { setTile(a); });
}

function setTile(a) {
  var t = stage.querySelector('.meet-tile[data-agent-id="' + CSS.escape(a.id) + '"]');
  if (!t) return;
  var state = tileState(a);
  if (t.getAttribute("data-state") === state) return;
  t.setAttribute("data-state", state);
  t.querySelector(".meet-fig").innerHTML =
    opts.robot(a.id, state === "thinking" ? "working" : state === "speaking" ? "ready" : "idle", "meet");
  t.querySelector(".meet-state").textContent = label(state);
  t.tabIndex = state === "speaking" ? 0 : -1;
  t.title = state === "speaking" ? "Stop " + (a.name || "") : "";
}

//: Columns and rows that give every tile the most room (a tile a little
//: taller than wide reads best), so nothing ever scrolls.
function fit() {
  if (!dlg || !dlg.open) return;
  var cs = getComputedStyle(stage);
  var W = stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  var H = stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
  var gap = parseFloat(cs.rowGap) || 12, n = stage.children.length || 1, best = null;
  for (var c = 1; c <= n; c++) {
    var r = Math.ceil(n / c), w = (W - gap * (c - 1)) / c, h = (H - gap * (r - 1)) / r;
    if (w <= 0 || h <= 0) continue;
    var score = Math.min(w, h * 0.85);
    if (!best || score > best.score) best = { c: c, r: r, h: h, score: score };
  }
  if (!best) return;
  stage.style.setProperty("--cols", best.c);
  stage.style.setProperty("--rows", best.r);
  stage.setAttribute("data-size", best.h < 105 ? "xs" : best.h < 150 ? "s" : "m");
}

// --- speaking and captions -----------------------------------------------------

document.addEventListener("aiui:speaking", function (e) {
  if (!dlg || !dlg.open) return;
  var d = e.detail || {};
  var was = speakingWho;
  speakingWho = d.on ? String(d.who || "") : null;
  [was, speakingWho].forEach(function (name) {
    var a = name !== null ? agentByName(name) : null;
    if (a) setTile(a);
  });
  following(d.on);
});

//: While a voice reads, the caption follows it word by word
//: (aiuiTalk.reading(), the same cue the typing in the chat follows), and
//: once it stops the caption is the whole answer. Live, 2026-12-03, it held
//: the whole answer from the moment it landed while Ada read for twenty
//: seconds. Not announced word by word: the live region is off while it
//: follows, and on again for the whole answer.
var follow = null, followShown = -1;
function following(on) {
  if (follow) { clearInterval(follow); follow = null; }
  followShown = -1;
  if (on) {
    captions.setAttribute("aria-live", "off");
    followVoice();
    follow = setInterval(followVoice, 150);
  } else {
    captions.setAttribute("aria-live", "polite");
    // Written again, whole, now that it is announced: the words followed
    // while the region was off were never read out.
    shownCaption = null;
    caption();
  }
}
function reading() {
  var t = window.aiuiTalk;
  return t && typeof t.reading === "function" ? t.reading() : null;
}
function followVoice() {
  var r = reading();
  if (!r || !captions) return;
  var words = String(r.text || "").split(/\s+/).filter(Boolean);
  var n = Math.floor(words.length * Math.max(0, Math.min(1, Number(r.part) || 0)));
  if (n === followShown) return;
  followShown = n;
  showCaption(r.who, words.slice(0, n).join(" "));
}

//: The caption box: the speaker's name, then the words, the newest line at
//: the bottom (meet.css: older lines leave at the top, nothing scrolls).
//: Written only when the words change: it is a live region, and the thread
//: changes all the time during a round (working lines, times), each change
//: rewriting the same words for a screen reader to read again.
var shownCaption = null;
function showCaption(who, text) {
  var key = (who === null ? "\u0000" : who) + "\u0001" + text;
  if (key === shownCaption) return;
  shownCaption = key;
  captions.textContent = "";
  var said = document.createElement("span");
  said.className = "meet-said";
  var words = document.createElement("span");
  if (who === null) {
    said.classList.add("meet-you-said");
    words.textContent = "You: " + text;
  } else {
    var b = document.createElement("b");
    b.textContent = who + ":";
    var a = agentByName(who);
    if (a && opts.colourOf) b.style.color = opts.colourOf(a.id);
    captions.appendChild(b);
    words.textContent = text;
  }
  said.appendChild(words);
  captions.appendChild(said);
}

//: The last thing said, whole, when no voice is reading: the person's
//: words, or an answer that is not waiting to be read (a reading that
//: failed or was stopped shows here whole).
function caption() {
  if (!captions || reading()) return;
  var th = win && win.querySelector(".ap-thread");
  if (!th) return;
  var rows = th.querySelectorAll(".am.agent:not([data-reading]), .am.user");
  var last = rows[rows.length - 1];
  if (!last) return;
  var text = ((last.querySelector(".atext") || last).textContent || "").replace(/\s+/g, " ").trim();
  showCaption(last.classList.contains("agent") ? (last.getAttribute("data-agent") || "") : null, text);
}

// --- voices ------------------------------------------------------------------

function loadVoices() {
  return fetch("/tasks/agents/voices", { headers: authHeaders(), credentials: "include" })
    .then(function (r) { if (!r.ok) throw new Error("voices " + r.status); return r.json(); })
    .then(function (body) {
      VOICES = Array.isArray(body && body.voices) ? body.voices : null;
      CHOSEN = (body && body.chosen) || {};
    })
    .catch(function () { VOICES = null; CHOSEN = {}; })
    .then(function () { if (dlg && dlg.open) drawTiles(); });
}

function speech(text, who) {
  var a = agentByName(who);
  var voice = a ? voiceOf(a) : OFFERED[0];
  function run() {
    var ctl = window.AbortController ? new AbortController() : null;
    var timer = ctl ? setTimeout(function () { ctl.abort(); }, SPEECH_WAIT_MS) : null;
    return fetch("/tasks/agents/speech", {
      method: "POST", headers: authHeaders(), credentials: "include",
      body: JSON.stringify({ text: text, voice: voice }),
      signal: ctl ? ctl.signal : undefined
    }).then(function (r) {
      if (!r.ok) throw new Error("speech " + r.status);
      return r.blob();
    }).then(function (blob) {
      clearTimeout(timer);
      return URL.createObjectURL(blob);
    }, function (err) {
      clearTimeout(timer);
      throw err;
    });
  }
  var p = speechQueue.then(run, run);
  speechQueue = p.catch(function () { /* the next one goes anyway */ });
  return p;
}

function openPicker(agentId) {
  var a = agents().filter(function (x) { return x.id === agentId; })[0];
  if (!a) return;
  var list = VOICES || OFFERED.map(function (id) { return { id: id, label: labelOf(id), accent: "", gender: "", preview: "/tasks/static/voices/" + id + ".mp3" }; });
  var current = voiceOf(a);
  picker.setAttribute("data-for", a.id);
  picker.innerHTML = '<h3>Voice for ' + esc(a.name || a.id) + '</h3>' +
    list.map(function (v) {
      return '<div class="meet-pick"' + (v.id === current ? ' aria-current="true"' : "") + '>' +
        '<span>' + esc(v.label) + (v.accent || v.gender ? ' <small>' + esc([v.accent, v.gender].filter(Boolean).join(", ")) + '</small>' : "") + '</span>' +
        '<button type="button" class="btn ghost meet-play" data-voice="' + esc(v.id) + '">Play</button>' +
        '<button type="button" class="btn ghost meet-choose" data-voice="' + esc(v.id) + '">' + (v.id === current ? "Chosen" : "Choose") + '</button>' +
      '</div>';
    }).join("") +
    '<button type="button" class="btn ghost meet-auto">Automatic (' + esc(labelOf(autoVoice(a))) + ')</button>';
  picker.hidden = false;
  var first = picker.querySelector(".meet-play");
  if (first) first.focus();
}
function closePicker() { picker.hidden = true; picker.innerHTML = ""; }

function playSample(id) {
  var v = (VOICES || []).filter(function (x) { return x.id === id; })[0];
  var url = (v && v.preview) || "/tasks/static/voices/" + id + ".mp3";
  try {
    var p = new Audio(url).play();
    if (p && p.catch) p.catch(function () { say("That sample could not play."); });
  } catch (e) { say("That sample could not play."); }
}

function chooseVoice(agentId, voice) {
  if (!agentId) return;
  fetch("/tasks/agents/voices/" + encodeURIComponent(agentId), {
    method: "PUT", headers: authHeaders(), credentials: "include",
    body: JSON.stringify({ voice: voice })
  }).then(function (r) {
    if (!r.ok) throw new Error("voice " + r.status);
    if (voice) CHOSEN[agentId] = voice; else delete CHOSEN[agentId];
    closePicker();
    drawTiles();
  }).catch(function () { say("The voice could not be saved. Try again."); });
}

// --- mic, camera, chat ----------------------------------------------------------

//: Listening ended by itself (agent-chat.js): the button says so, and why.
var MIC_LINES = {
  "not-allowed": "The microphone is blocked. Allow it for this site, then press Mic.",
  "service-not-allowed": "The microphone is blocked. Allow it for this site, then press Mic.",
  "audio-capture": "No microphone was found. Connect one, then press Mic.",
  "network": "Listening could not reach the internet. Press Mic to try again, or type in Chat."
};
document.addEventListener("aiui:listening", function (e) {
  var d = e.detail || {};
  if (!dlg || !dlg.open || d.on) return;
  showMic(false);
  say(MIC_LINES[d.why] || "Listening stopped. Press Mic to start again.");
});

function setMic(on) {
  var talk = window.aiuiTalk;
  if (!talk || !talk.canListen || !form) on = false;
  else if (on) on = talk.start(form) !== false;
  else talk.stop(form);
  showMic(on);
}

function showMic(on) {
  micOn = !!on;
  var b = dlg.querySelector(".meet-mic");
  b.setAttribute("aria-pressed", String(micOn));
  b.querySelector("span").textContent = micOn ? "Mic on" : "Mic off";
  var you = stage.querySelector(".meet-you");
  if (you) you.setAttribute("data-mic", micOn ? "on" : "off");
}

function setCamera(on) {
  var b = dlg.querySelector(".meet-camera");
  function show(live) {
    b.setAttribute("aria-pressed", String(live));
    b.querySelector("span").textContent = live ? "Camera on" : "Camera off";
    var box = stage.querySelector(".meet-cam");
    if (box) box.classList.toggle("live", live);
  }
  var video = stage.querySelector(".meet-you video");
  camWanted = !!on;
  if (!on) {
    stopStream(cam);
    cam = null;
    if (video) { video.srcObject = null; video.hidden = true; }
    show(false);
    return;
  }
  // Already on, or a request is already out: a second press before the
  // browser answered must not open a second camera.
  if (cam || camPending) return;
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
    say("This browser cannot share a camera here. The meeting goes on by voice.");
    show(false);
    return;
  }
  camPending = true;
  navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false })
    .then(function (stream) {
      camPending = false;
      // Turned off, or the meeting ended, while the browser was asking.
      if (!camWanted || !dlg.open || cam) { stopStream(stream); return; }
      cam = stream;
      // Unplugged, or permission taken away: the track ends, and the last
      // frame would otherwise stay on screen and go with every message.
      stream.getVideoTracks().forEach(function (t) {
        t.addEventListener("ended", function () {
          if (cam !== stream) return;
          setCamera(false);
          say("The camera stopped. Plug it in or allow it for this site, then press Camera.");
        });
      });
      if (video) {
        video.srcObject = stream;
        video.hidden = false;
        var p = video.play();
        if (p && p.catch) p.catch(function () { /* muted autoplay: shows on the next frame */ });
      }
      say("");
      show(true);
    })
    .catch(function () {
      camPending = false;
      camWanted = false;
      cam = null;
      say("The camera is blocked or missing. Allow it for this site, then press Camera again.");
      show(false);
    });
}

function stopStream(stream) {
  if (!stream) return;
  stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) { /* gone */ } });
}

//: One still from the camera, as a file the composer sends like a picture.
function still() {
  var video = stage && stage.querySelector(".meet-you video");
  if (!cam || !video || !video.videoWidth) return null;
  var k = Math.min(1, STILL_EDGE / Math.max(video.videoWidth, video.videoHeight));
  var c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(video.videoWidth * k));
  c.height = Math.max(1, Math.round(video.videoHeight * k));
  c.getContext("2d").drawImage(video, 0, 0, c.width, c.height);
  var url = c.toDataURL("image/jpeg", 0.85), bin = atob(url.split(",")[1]);
  var bytes = new Uint8Array(bin.length);
  for (var i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new File([bytes], STILL_NAME, { type: "image/jpeg" });
}

//: Before htmx collects the form: the still and its flag go with the message.
document.addEventListener("submit", function (e) {
  if (!dlg || !dlg.open || e.target !== form) return;
  var flag = form.querySelector('input[name="camera"]');
  var file = cam ? still() : null;
  if (flag) flag.value = file ? "1" : "";
  if (!file) return;
  var input = form.querySelector("input.ap-files");
  if (!input) return;
  try {
    var dt = new DataTransfer();
    Array.prototype.forEach.call(input.files || [], function (f) { if (f.name !== STILL_NAME) dt.items.add(f); });
    dt.items.add(file);
    input.files = dt.files;
    form.setAttribute("hx-encoding", "multipart/form-data");
  } catch (x) {
    if (flag) flag.value = "";
    return;
  }
  var flash = stage.querySelector(".meet-flash");
  if (flash) { flash.classList.remove("go"); void flash.offsetWidth; flash.classList.add("go"); }
}, true);

function setChat(open) {
  chatBox.hidden = !open;
  var b = dlg.querySelector(".meet-chatbtn");
  b.setAttribute("aria-pressed", String(open));
  if (open && form) {
    var input = form.querySelector('input[name="message"]');
    try { if (input) input.focus(); } catch (e) { /* fine */ }
  }
  fit();
}

//: An agent that stops to ask (an approval, `.am.agent.awaiting`) is
//: answered with the Yes and No in Chat, which a voice meeting starts with
//: closed: Chat opens once per question, and says who is asking. Closed
//: again by the person, the same question leaves it closed.
var shownAsks = {}, askLine = "";
function showAsks() {
  var th = win && win.querySelector(".ap-thread");
  if (!th) return;
  var rows = th.querySelectorAll(".am.agent.awaiting[id]");
  // Answered: the line goes, unless something else has said a line since.
  if (!rows.length && askLine) {
    if (line.textContent === askLine) say("");
    askLine = "";
    return;
  }
  var fresh = Array.prototype.filter.call(rows, function (row) { return !shownAsks[row.id]; });
  if (!fresh.length) return;
  fresh.forEach(function (row) { shownAsks[row.id] = 1; });
  var who = fresh[fresh.length - 1].getAttribute("data-agent") || "An agent";
  if (chatBox.hidden) setChat(true);
  askLine = who + " is asking before acting. Answer Yes or No in Chat.";
  say(askLine);
}
function watched() {
  caption();
  showAsks();
}

function field(name, value) {
  var el = form.querySelector('input[name="' + name + '"]');
  if (value === null) { if (el) el.remove(); return; }
  if (!el) {
    el = document.createElement("input");
    el.type = "hidden";
    el.name = name;
    form.appendChild(el);
  }
  el.value = value;
}

// --- open and end ----------------------------------------------------------------

function open() {
  build();
  if (dlg.open) return;
  win = opts.openChat(opts.TEAM);
  form = win && win.querySelector("form.ap-composer");
  if (!win || !form) return;
  home = { parent: win.parentNode, next: win.nextSibling };
  chatBox.appendChild(win);
  win.hidden = false;
  win.setAttribute("data-meet", "1");
  field("meet", "1");
  field("camera", "");
  speakingWho = null;
  say("");
  shownCaption = null;
  captions.textContent = "Say something, or name an agent. Ada hosts.";
  var h = host();
  if (h && h.name && h.name.toLowerCase() !== "ada") captions.textContent = "Say something, or name an agent. " + h.name + " hosts.";
  dlg.showModal();
  setChat(false);
  drawTiles();
  dlg.querySelector(".meet-mic").hidden = !(window.aiuiTalk && window.aiuiTalk.canListen);
  setMic(true);
  setCamera(false);
  shownAsks = {};
  askLine = "";
  showAsks();
  var th = win.querySelector(".ap-thread");
  if (th && window.MutationObserver) {
    watcher = new MutationObserver(watched);
    watcher.observe(th, { childList: true, subtree: true, characterData: true,
                          attributes: true, attributeFilter: ["data-reading"] });
  }
  started = Date.now();
  tick();
  clock = setInterval(tick, 1000);
  loadVoices();
}

function tick() {
  var s = Math.floor((Date.now() - started) / 1000);
  dlg.querySelector(".meet-clock").textContent =
    String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
}

function end() {
  setMic(false);
  if (window.aiuiTalk) window.aiuiTalk.stopReading();
  setCamera(false);
  closePicker();
  if (watcher) { watcher.disconnect(); watcher = null; }
  if (follow) { clearInterval(follow); follow = null; }
  if (clock) { clearInterval(clock); clock = null; }
  if (form) { field("meet", null); field("camera", null); }
  if (win) {
    win.removeAttribute("data-meet");
    var th = win.querySelector(".ap-thread");
    if (th) { th.removeAttribute("data-voice"); th.removeAttribute("data-voice-since"); }
    var back = home && home.parent;
    if (back && back.isConnected) {
      back.insertBefore(win, home.next && home.next.parentNode === back ? home.next : null);
    } else {
      var dock = document.getElementById("chatdock-open");
      if (dock) dock.appendChild(win);
    }
  }
  speakingWho = null;
  win = form = home = null;
  dlg.close();
}

//: Wire the Meet button. `opts`: openChat and TEAM from dock.js, robot and
//: colourOf from agent.js, and the floor's stateOf.
export function initMeet(state, options) {
  S = state;
  opts = options || {};
  window.AIUI_MEET = { speech: speech };
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest(".meet-open")) { e.preventDefault(); open(); }
  });
}
