/* The small amount of client the panel needs.
   Everything else is server-rendered, on purpose: there is then no browser-side
   model of the conversation that can drift from the server's. */
(function () {
  "use strict";

  var PANEL = "/tasks/agents/chat";

  // Auth: HTMX requests carry the Open WebUI login token as a bearer header.
  // The SSE stream cannot, because EventSource cannot set headers, so that one
  // relies on the same-origin cookie instead.
  // An empty box is not a message. Caught ahead of htmx (capture, on the
  // document) so nothing is posted and nothing is refused: Send or Enter
  // on an empty box used to post "message=" and draw "That did not go
  // through" (seen on the live office, 2026-10-26).
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form || !form.classList || !form.classList.contains("ap-composer")) return;
    var input = form.querySelector('input[name="message"]');
    if (!input || input.value.trim()) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    try { input.focus(); } catch (x) { /* fine */ }
  }, true);

  document.body.addEventListener("htmx:configRequest", function (e) {
    if (e.detail.path && e.detail.path.indexOf(PANEL) !== 0) return;
    var token = localStorage.getItem("token");
    if (token) { e.detail.headers["Authorization"] = "Bearer " + token; }
  });

  async function replyFeedback(panel, change) {
    if (panel.dataset.busy) return;
    panel.dataset.busy = "1";
    var fields = panel.querySelector("fieldset");
    var status = panel.querySelector('[role="status"]');
    var url = PANEL + "/" + encodeURIComponent(panel.dataset.chatId) + "/replies/" +
      encodeURIComponent(panel.dataset.replyId) + "/feedback";
    fields.disabled = true;
    status.textContent = change ? "Saving..." : "Loading...";
    try {
      var options = { headers: authHeaders(), cache: "no-store" };
      if (change) {
        options.method = "POST";
        options.body = JSON.stringify(change);
      }
      var response = await fetch(url, options);
      var result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Feedback could not be saved.");
      panel.querySelectorAll("[data-rating]").forEach(function (button) {
        button.setAttribute("aria-pressed", String(button.dataset.rating === result.rating));
      });
      // A rating leaves an in-progress correction in the editor.
      if (!change || !change.rating) {
        panel.dataset.version = String(result.version);
        panel.querySelector('[name="scope"]').value = result.scope;
        panel.querySelector('[name="correction"]').value = result.correction;
        panel.querySelector("[data-retract]").hidden = !result.correction;
      }
      status.textContent = change ? "Saved." : "";
      fields.disabled = false;
    } catch (error) {
      status.textContent = error.message || "Feedback could not be loaded. Close and reopen to retry.";
      fields.disabled = !change;
    } finally {
      delete panel.dataset.busy;
    }
  }

  document.addEventListener("toggle", function (event) {
    var panel = event.target;
    if (panel.matches && panel.matches(".reply-feedback[open]")) replyFeedback(panel);
  }, true);

  document.addEventListener("click", function (event) {
    var button = event.target.closest(".reply-feedback button");
    if (!button) return;
    var panel = button.closest(".reply-feedback");
    if (button.dataset.rating) {
      replyFeedback(panel, {rating: button.dataset.rating});
      return;
    }
    var removing = button.hasAttribute("data-retract");
    var correction = panel.querySelector('[name="correction"]').value.trim();
    if (!removing && !correction) {
      panel.querySelector('[role="status"]').textContent = "Enter the corrected information.";
      return;
    }
    replyFeedback(panel, {correction: removing ? "" : correction,
      scope: panel.querySelector('[name="scope"]').value.trim(),
      expected_version: Number(panel.dataset.version)});
  });

  //: Every conversation on the page. The agents page has one, #agent-thread;
  //: the office has a window per conversation (office/js/dock.js), each an
  //: .ap-thread of its own, so everything here works per thread and an
  //: answer landing in one window never scrolls or retypes another.
  function threads() { return document.querySelectorAll(".ap-thread"); }
  function thread() { return document.getElementById("agent-thread") || threads()[0] || null; }

  //: Has a thread been drawn once? A replayed conversation jumps to its
  //: end; everything after that glides, the way a messenger follows a new
  //: message in, unless the person has asked for less motion. Kept on the
  //: element, since each window settles on its own.
  function settled(el) { return !!(el && el.getAttribute("data-settled")); }
  function toBottom(el) {
    el = el || thread();
    if (!el) return;
    var reduce = false;
    try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; }
    catch (e) { /* no media queries: jump */ }
    if (settled(el) && !reduce && typeof el.scrollTo === "function") {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    } else {
      el.scrollTop = el.scrollHeight;
    }
    el.setAttribute("data-settled", "1");
  }

  //: A run of messages from one agent shares one avatar and one name, the
  //: way a messenger draws several messages from one person in a row.
  //: Decided here, from data-agent on each row, because the server emits
  //: each answer on its own as it lands and cannot know what will follow
  //: it. A card (an approval, a job plan) ends a run: it has its own box.
  function groupBubbles(el) {
    if (!el) return;
    function plain(n) {
      return !!n && n.classList.contains("am") && n.classList.contains("agent") &&
        !n.classList.contains("awaiting") && !n.classList.contains("ajob");
    }
    // Siblings, wherever the row sits: a replayed answer is a child of its
    // turn, a live one lands in the turn's .aturn-body, and either way the
    // run is the rows next to each other.
    el.querySelectorAll(".am.agent").forEach(function (row) {
      row.classList.remove("g-first", "g-mid", "g-last");
      if (!plain(row)) return;
      var who = row.getAttribute("data-agent");
      var prev = row.previousElementSibling, next = row.nextElementSibling;
      var up = plain(prev) && prev.getAttribute("data-agent") === who;
      var down = plain(next) && next.getAttribute("data-agent") === who;
      if (up && down) row.classList.add("g-mid");
      else if (down) row.classList.add("g-first");
      else if (up) row.classList.add("g-last");
    });
  }

  // The page ships with the invitation already in the thread, and messages are
  // appended after it, so without this "Pick who is in the room, then ask."
  // sits above a conversation that has plainly already started. New chat puts
  // it back by replacing the whole thread, which is the one time it belongs.
  function dropInvitation(el) {
    if (!el) return;
    var invitations = el.querySelectorAll(".aempty");
    if (!invitations.length) return;
    if (el.children.length <= invitations.length) return;
    for (var i = 0; i < invitations.length; i++) {
      invitations[i].remove();
    }
  }

  // Answers are markdown. Without this a person reads the asterisks and the
  // hashes instead of the emphasis and the headings. marked does not sanitize
  // and this is model output, so DOMPurify runs on the result before it is
  // ever assigned. Bubbles arrive whole here, unlike the Fusion page where
  // tokens stream into one element, so each is rendered as it lands.
  function renderMarkdown(el) {
    if (!el || el.classList.contains("done")) return;
    if (typeof marked === "undefined" || typeof DOMPurify === "undefined") return;
    var row = el.closest(".am.agent"), box = el.closest(".ap-thread");
    var field = document.getElementById("ap-agent");
    var agent = row && row.dataset.replyAgentId || (box && box.hasAttribute("data-thread")
      ? box.dataset.thread : field && field.value);
    renderCitedMarkdown(el, el.textContent, agent);
    connectButtons(el);
    el.classList.add("done");
  }

  // Saved and streamed answers both use AgentEvidence's quoted passage label.
  // Protect the literal quote (including any Markdown in the source) while
  // parsing the surrounding answer as one Markdown document.
  function renderCitedMarkdown(el, raw, agent) {
    var citations = [], prefix = "AIUICitation";
    var passage = /^“((?:(?!\n\n“)[\s\S]){1,2400}?)” \(((?:(?!\n\n“)[\s\S]){1,400}?) · v([1-9]\d*) · Passage ([1-9]\d*) · ([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})\)(?=\s*$)/gim;
    while (raw.includes(prefix)) prefix += prefix;
    var markdown = agent ? raw.replace(passage, function (label, quote, title, version, ordinal, source) {
      citations.push({label: label, quote: quote, title: title, version: version, ordinal: ordinal, source: source});
      return prefix + citations.length + "End";
    }) : raw;
    el.innerHTML = DOMPurify.sanitize(marked.parse(markdown));
    if (!citations.length) return;
    var marker = new RegExp(prefix + "(\\d+)End", "g");
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), nodes = [], node;
    while ((node = walker.nextNode())) if (node.data.includes(prefix)) nodes.push(node);
    nodes.forEach(function (text) {
      var fragment = document.createDocumentFragment(), end = 0;
      for (var match of text.data.matchAll(marker)) {
        var citation = citations[Number(match[1]) - 1];
        fragment.append(text.data.slice(end, match.index), citation.label);
        if (!text.parentElement.closest("a, pre, code, button")) {
          fragment.append(" ", sourceButton(agent, citation));
        }
        end = match.index + match[0].length;
      }
      fragment.append(text.data.slice(end));
      text.replaceWith(fragment);
    });
  }

  function sourceButton(agent, citation) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "acitation-button";
    button.textContent = "View source";
    button.setAttribute("aria-haspopup", "dialog");
    button.addEventListener("click", function () { openSource(button, agent, citation); });
    return button;
  }

  var sourceDialog = null;
  async function openSource(button, agent, citation) {
    if (sourceDialog) sourceDialog.close();
    var dialog = document.createElement("dialog");
    dialog.className = "acitation-dialog";
    dialog.setAttribute("aria-label", "Citation source");
    var title = document.createElement("h2"), close = document.createElement("button");
    close.type = "button";
    close.textContent = "Close";
    close.addEventListener("click", function () { dialog.close(); });
    title.textContent = citation.title;
    var header = document.createElement("header"), status = document.createElement("p");
    header.append(title, close);
    status.setAttribute("role", "status");
    status.textContent = "Loading passage…";
    dialog.append(header, status);
    // Removing a turn on navigation also removes its private source preview.
    button.closest(".abody").append(dialog);
    var controller = new AbortController();
    function cleanup() {
      controller.abort();
      observer.disconnect();
      dialog.remove();
      if (sourceDialog === dialog) sourceDialog = null;
    }
    var observer = new MutationObserver(function () { if (!dialog.isConnected) cleanup(); });
    observer.observe(document.body, {childList: true, subtree: true});
    dialog.addEventListener("close", cleanup, {once: true});
    sourceDialog = dialog;
    dialog.showModal();
    var base = "/api/tasks/agents/" + encodeURIComponent(agent) + "/knowledge/" + citation.source;
    var version = "?version=" + citation.version;
    var options = {headers: authHeaders(), cache: "no-store", signal: controller.signal};
    function active() { return sourceDialog === dialog && dialog.isConnected && dialog.open; }
    try {
      var response = await fetch(base + "/passages/" + citation.ordinal + version, options);
      if (!active()) return;
      if (!response.ok) {
        status.textContent = response.status === 409 ? "This source has changed since the answer was written."
          : "This source is unavailable.";
        return;
      }
      var result = await response.json();
      if (!active()) return;
      // HTML parsing normalizes the saved answer's CRLF, even in a literal quotation.
      var excerpt = result.excerpt.replace(/\r\n?/g, "\n");
      var start = excerpt.indexOf(citation.quote);
      if (start < 0) {
        status.textContent = "The quoted text could not be located in this passage.";
        return;
      }
      title.textContent = result.title;
      var hasPage = Number.isInteger(result.page) && result.page > 0;
      status.textContent = (hasPage ? "Page " + result.page + " · " : "") +
        "Passage " + citation.ordinal + " · Version " + result.version;
      var context = document.createElement("section"), mark = document.createElement("mark");
      context.className = "acitation-context";
      mark.textContent = citation.quote;
      function lines(value) { return Array.isArray(value) ? value.join("\n") : value || ""; }
      var before = lines(result.before), after = lines(result.after);
      var leading = (before ? before.trimEnd() + "\n" : "") + excerpt.slice(0, start);
      var trailing = excerpt.slice(start + citation.quote.length) + (after ? "\n" + after.trimStart() : "");
      context.append(leading.slice(-360).split("\n").slice(-3).join("\n"), mark,
        trailing.slice(0, 360).split("\n").slice(0, 3).join("\n"));
      dialog.append(context);
      if (hasPage) {
        var host = document.createElement("div");
        host.className = "acitation-page";
        dialog.append(host);
        try {
          var pdf = await fetch(base + "/pdf" + version, options);
          if (!pdf.ok) throw new Error();
          var bytes = await pdf.arrayBuffer();
          if (!active()) return;
          var viewer = await import("/tasks/static/agent-citation-pdf.mjs");
          if (active()) await viewer.renderCitationPage(host, bytes, result.page, citation.quote, result);
        } catch (error) {
          if (active()) host.textContent = "The original PDF page could not be displayed.";
        }
      }
    } catch (error) {
      if (active()) status.textContent = "This source is unavailable.";
    }
  }

  // A Connect link in a reply (2026-11-04). The service writes
  // [Connect Gmail](#aiui-connect:gmail) for the main chat, where
  // integrations-ui.js makes it a button. Here it would be a link to a
  // fragment that does nothing, so it becomes a #connections button,
  // which the Agents page already opens its Connections panel for.
  function connectButtons(el) {
    var links = el.querySelectorAll('a[href^="#aiui-connect:"]');
    for (var i = 0; i < links.length; i++) {
      links[i].setAttribute("href", "#connections");
      links[i].classList.add("btn", "aiui-connect");
    }
  }

  function renderAll(el) {
    if (!el) return;
    var texts = el.querySelectorAll(".atext.md");
    for (var i = 0; i < texts.length; i++) { renderMarkdown(texts[i]); }
  }

  //: When a message was said, in the reader's own clock. The server stores
  //: the instant (data-at, agent_chat_render._when); the browser puts a
  //: <time> beside the bubble that shows on hover, the way a messenger
  //: does, and rewrites each day line as Today, Yesterday or the weekday.
  function sameDay(a, b) {
    return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() &&
      a.getDate() === b.getDate();
  }
  function clock(d) {
    try { return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
    catch (e) { return d.getHours() + ":" + ("0" + d.getMinutes()).slice(-2); }
  }
  function dayWords(d) {
    var now = new Date(), yesterday = new Date(now.getTime() - 86400000);
    if (sameDay(d, now)) return "Today";
    if (sameDay(d, yesterday)) return "Yesterday";
    try {
      return d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
    } catch (e) { return d.toDateString(); }
  }
  function stampTimes(el) {
    if (!el) return;
    el.querySelectorAll(".am[data-at]:not([data-stamped])").forEach(function (row) {
      var d = new Date(row.getAttribute("data-at"));
      row.setAttribute("data-stamped", "1");
      if (isNaN(d.getTime())) return;
      var t = document.createElement("time");
      t.className = "awhen";
      t.setAttribute("datetime", row.getAttribute("data-at"));
      t.textContent = (sameDay(d, new Date()) ? "" : dayWords(d) + " ") + clock(d);
      // Beside the bubble, on the side the row has room: before a message
      // of yours (it sits on the right), after an agent's (on the left).
      if (row.classList.contains("user")) row.insertBefore(t, row.firstChild);
      else row.appendChild(t);
    });
    el.querySelectorAll(".aday time:not([data-stamped])").forEach(function (t) {
      t.setAttribute("data-stamped", "1");
      var parts = (t.getAttribute("datetime") || "").split("-");
      if (parts.length !== 3) return;
      var d = new Date(+parts[0], +parts[1] - 1, +parts[2]);
      if (!isNaN(d.getTime())) t.textContent = dayWords(d);
    });
  }

  //: An answer arrives whole (the round is not streamed), so it used to
  //: pop into the thread in one piece while the robot on the floor beside
  //: it moved its mouth for seconds. Now a LIVE answer is typed in: its
  //: text is revealed word by word over the same time the floor gives the
  //: mouth, max(1500, min(5000, chars * 40)) ms (office.js speaking), so
  //: the bubble and the robot speak together and one agent's answer is
  //: visibly finishing before the next agent's dots appear. A replayed
  //: conversation shows at once, and so does a reader who asked for less
  //: motion. Markdown is rendered first and the reveal walks its text
  //: nodes, so emphasis, lists and links come up in place.
  function speakMs(chars) { return Math.max(1500, Math.min(5000, chars * 40)); }
  //: One answer at a time. A meeting's answers can land faster than they
  //: are read out (the next agent's turn starts the moment the last one's
  //: lands), and typing them all at once had three bubbles growing
  //: together. Each waits, out of sight, for the one before it to finish.
  var TYPING_QUEUE = [], TYPING_NOW = false, TYPING_WATCH = null;
  //: The reveal in flight, so it can be finished from outside: when the
  //: tab is hidden (rAF stops there, and an answer stuck at its first
  //: word with a caret was what the person came back to), or when
  //: anything goes wrong mid-reveal. Nothing may wedge the queue: a stuck
  //: TYPING_NOW hid every later answer for good (seen 2026-10-17).
  var REVEALING = null;
  function finishReveal() {
    var r = REVEALING;
    if (!r) return;
    REVEALING = null;
    try { r.finish(); } catch (e) { /* the words are shown below either way */ }
  }

  //: A meeting's answer is typed in at the pace it is read (live,
  //: 2026-12-03: the bubble and the caption were done in five seconds
  //: while Ada read for twenty). Each answer queued to be read has a cue:
  //: out of sight until its voice starts, then each word shown as the
  //: voice reaches it, and all of it the moment the reading ends, fails or
  //: is stopped. The meeting's captions follow the same cue (reading()).
  var CUES = typeof WeakMap === "function" ? new WeakMap() : null;
  var CUE_NOW = null;
  //: A reading's length before the player knows it: about Piper's pace.
  var READ_MS_PER_CHAR = 65;
  //: How long an answer waits out of sight for its voice to start.
  var VOICE_WAIT_MS = 12000;
  //: The longest reading (400 characters) with room to spare.
  var VOICE_LONGEST_MS = 60000;
  function newCue(row, who, text) {
    var cue = { row: row, who: who || "", text: text, audio: null, at: 0,
                over: false, waiting: [] };
    row.setAttribute("data-reading", "1");
    if (CUES) CUES.set(row, cue);
    return cue;
  }
  function cueTell(cue) {
    var w = cue.waiting;
    cue.waiting = [];
    w.forEach(function (f) { try { f(cue); } catch (e) { /* the next one still hears */ } });
  }
  function cueStart(cue, audio) {
    if (!cue || cue.over) return;
    cue.audio = audio;
    cue.at = performance.now();
    cueTell(cue);
  }
  function cueEnd(cue) {
    if (!cue || cue.over) return;
    cue.over = true;
    cue.row.removeAttribute("data-reading");
    cueTell(cue);
  }
  //: How far the voice is through the answer, 0 to 1.
  function cuePart(cue) {
    if (!cue || cue.over) return 1;
    var a = cue.audio;
    if (!a) return 0;
    var d = Number(a.duration), t = Number(a.currentTime);
    if (isFinite(d) && d > 0 && isFinite(t)) return Math.max(0, Math.min(1, t / d));
    // Not known yet: guessed, and the last word waits for the end.
    var guess = (performance.now() - cue.at) / Math.max(1, cue.text.length * READ_MS_PER_CHAR);
    return Math.max(0, Math.min(0.95, guess));
  }

  function typeNext() {
    if (TYPING_NOW) return;
    var text = TYPING_QUEUE.shift();
    if (!text) return;
    var row = text.closest(".am");
    var cue = row && CUES ? CUES.get(row) : null;
    TYPING_NOW = true;
    clearTimeout(TYPING_WATCH);
    // The watchdog: however the reveal ends, the queue moves on.
    TYPING_WATCH = setTimeout(function () { finishReveal(); },
                              (cue ? VOICE_WAIT_MS : 5000) + 2000);
    function done() {
      clearTimeout(TYPING_WATCH);
      REVEALING = null;
      TYPING_NOW = false;
      typeNext();
    }
    var waiting = false;
    function go() {
      waiting = false;
      if (row) row.hidden = false;
      var voiced = !!(cue && cue.audio && !cue.over);
      clearTimeout(TYPING_WATCH);
      TYPING_WATCH = setTimeout(function () { finishReveal(); },
                                voiced ? VOICE_LONGEST_MS : 5000 + 2000);
      try { typeIn(text, done, voiced ? cue : null); }
      catch (e) { showAll(text); done(); }
    }
    if (cue && !cue.audio && !cue.over) {
      // Its voice has not started: out of sight until it does.
      waiting = true;
      if (row) row.hidden = true;
      REVEALING = { el: text, finish: function () {
        if (!waiting) return;
        waiting = false;
        if (row) row.hidden = false;
        showAll(text);
        done();
      } };
      cue.waiting.push(function () { if (waiting) go(); });
      return;
    }
    go();
  }
  //: Every word of an answer, at once.
  function showAll(el) {
    el.querySelectorAll(".aw-wait").forEach(function (w) { w.classList.remove("aw-wait"); });
    el.classList.remove("typing");
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) finishReveal();
  });
  //: A caret in a window nobody can see types for nobody: an answer that
  //: lands in a hidden window (the office's dock, minimised) is shown
  //: whole, so it is there the moment the window opens.
  function unseen(el) {
    return !el || !el.isConnected || el.offsetParent === null;
  }
  function typeIn(el, done, cue) {
    // Every word in its own span, shown in order. The words are all in the
    // document from the first frame, so what the eye sees arriving is
    // already there for anything reading the thread. The ones still to come
    // take no room: fading them in left a bubble at its full height, blank,
    // with a caret at the bottom, which read as an answer stuck mid-typing
    // after it had already landed (screenshot, 2026-10-16). The bubble
    // grows as the words land, the way a typed message does.
    var walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    var texts = [], n;
    while ((n = walker.nextNode())) texts.push(n);
    var words = [], chars = 0;
    texts.forEach(function (node) {
      var parts = node.nodeValue.split(/(\s+)/), frag = document.createDocumentFragment();
      parts.forEach(function (part) {
        if (!part) return;
        if (/^\s+$/.test(part)) { frag.appendChild(document.createTextNode(part)); return; }
        var w = document.createElement("span");
        w.className = "aw aw-wait"; w.textContent = part;
        frag.appendChild(w); words.push(w); chars += part.length;
      });
      node.parentNode.replaceChild(frag, node);
    });
    if (!words.length) { el.classList.remove("typing"); if (done) done(); return; }
    var ms = speakMs(chars), start = performance.now(), shown = 0, over = false;
    var box = el.closest(".ap-thread");
    //: Followed to the bottom only while the reader is there. Following on
    //: every frame held the thread at the bottom, and nobody could scroll
    //: up while an answer typed in (live, 2026-10-28).
    function follow() {
      if (box && box.scrollHeight - box.scrollTop - box.clientHeight < 150) toBottom(box);
    }
    function end() {
      if (over) return;
      over = true;
      clearInterval(ticker);
      el.classList.remove("typing");
      if (done) done();
    }
    function frame(now) {
      if (over) return;
      var gone = (now || performance.now()) - start;
      // Read aloud in a meeting: as far as the voice has got.
      var part = cue ? cuePart(cue) : gone / ms;
      var want = (part >= 1 || unseen(box) || document.hidden) ? words.length
               : Math.floor(words.length * part);
      while (shown < want) { words[shown].classList.remove("aw-wait"); shown++; }
      follow();
      if (shown < words.length) requestAnimationFrame(frame);
      else end();
    }
    // A clock that does not stop with the tab: rAF pauses in a background
    // tab, and this keeps the reveal moving (slowly) and ends it on time.
    var ticker = setInterval(function () { frame(); }, 250);
    REVEALING = { el: el, finish: function () {
      while (shown < words.length) { words[shown].classList.remove("aw-wait"); shown++; }
      end();
    } };
    el.classList.add("typing");
    requestAnimationFrame(frame);
  }
  function typeNewAnswers(el) {
    if (!el || !settled(el)) return;
    var reduce = false;
    try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; }
    catch (e) { /* no media queries */ }
    el.querySelectorAll(".am.agent:not([data-typed]) .atext").forEach(function (text) {
      var row = text.closest(".am");
      row.setAttribute("data-typed", "1");
      if (reduce || unseen(el) || row.classList.contains("awaiting") || row.classList.contains("ajob")) return;
      // Its turn comes when the answer before it has been said.
      if (TYPING_NOW || TYPING_QUEUE.length) row.hidden = true;
      TYPING_QUEUE.push(text);
    });
    typeNext();
  }

  function settleOne(el) {
    dropInvitation(el);
    renderAll(el);
    groupBubbles(el);
    stampTimes(el);
    // Everything on screen at the first draw is history, not arriving.
    if (!settled(el)) {
      el.querySelectorAll(".am.agent").forEach(function (r) {
        r.setAttribute("data-typed", "1");
        r.setAttribute("data-heard", "1");
      });
    }
    sayNewAnswers(el);
    typeNewAnswers(el);
    toBottom(el);
  }
  // --- Talking to the agents (2026-10-28) ------------------------------
  //: Talk, and the agents answer out loud. The words come from the
  //: browser's own speech recognition: Open WebUI's is Whisper inside its
  //: container, which already sits at 615 MB of its 1 GB, and loading a
  //: model there per message risked the whole site. A browser without it
  //: (Firefox) gets no Talk button rather than one that fails. The answers
  //: are read by the same ElevenLabs voice as Read Aloud in the main chat,
  //: through Open WebUI's /api/v1/audio/speech, so the key never reaches
  //: the page. Only answers to a message that was SPOKEN are read; typing
  //: again turns it off, so nobody is talked at who did not ask.
  var Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  var talkLanguage = "";
  var requestedTalkLanguage = false;
  //: About 600 ElevenLabs credits at most per answer (0.5 a character on
  //: eleven_flash_v2_5); a longer answer is read up to a sentence end.
  var SPEAK_MAX_CHARS = 1200;
  //: Talk is a conversation (asked for 2026-10-28: "like normal conversation,
  //: let the user finish talking before it sends"). The mic waits for the
  //: person to finish, the answer is read, and then it listens again by
  //: itself. The recogniser on its own stopped at the first pause: "hey ada
  //: what is the weather today" went out as "hey ada". Now, in ms:
  //:   quiet       quiet after the last words that ends a finished sentence
  //:   unfinished  the same after "hey ada", or words that end on "and",
  //:               "the", "what", "um": somebody still talking
  //:   idle        nothing said at all: the conversation is over
  //:   again       after the reading ends, before it listens again, so the
  //:               tail of the voice is not heard as the person
  //: window.AIUI_TALK_MS changes them (the tests use it to run in seconds).
  var TALK_MS = (function (o) {
    o = o || {};
    return { quiet: o.quiet || 3000, unfinished: o.unfinished || 6000,
             idle: o.idle || 8000, again: o.again || 400 };
  })(window.AIUI_TALK_MS);
  var UNFINISHED = /\b(and|or|but|so|because|then|if|that|the|a|an|to|of|for|with|in|on|at|about|from|by|is|are|was|what|how|why|when|where|who|which|my|your|our|um|uh|er|like|can|could|would|should|will|do|does|did|i|we|you|hey|hi|hello|ok|okay)$/i;
  //: A browser stops listening by itself now and then (Chrome on a phone
  //: after every phrase); it is started again with the words kept, this
  //: many times at most in one turn.
  var RESTARTS_MAX = 20;
  //: In a meeting the mic restarts without a cap, so two things end it
  //: instead (final review, 2026-12-03): an error that will only happen
  //: again (no microphone, offline), and a recogniser that keeps ending the
  //: moment it starts, QUICK_MAX times in a row within QUICK_MS each.
  var HARD_ERRORS = /^(audio-capture|network|language-not-supported|bad-grammar)$/;
  var QUICK_MS = 1000;
  var QUICK_MAX = 5;
  var LISTENING = null;        // the turn being heard: see listen()
  var CONVO = null;            // the composer a spoken conversation is in
  //: True from a spoken message until its answer is being read or its
  //: round is over: the mic must not open with an answer still to come,
  //: or the reading would land in the person's next turn.
  var CONVO_WAITING = false;
  var VOICE_SEND = null;       // the form being sent by voice right now
  var SAYING = [];             // answers still to read, in order
  var PLAYING = null;          // the Audio being read now
  var VOICE_ID = null;         // a promise of the site's read-aloud voice
  var AGENT_VOICES = null;     // a promise of { agent name: its own voice }
  //: Every answer already read, by thread, agent and the instant it was
  //: said. Kept here rather than on the row: a thread drawn again has new
  //: rows, and with the mark on the old ones it read every answer in the
  //: conversation again (fifteen at once, live, 2026-10-28 12:47:47).
  var SAID = {};
  var MIC_SVG = '<svg class="ap-mic-icon" viewBox="0 0 24 24" width="14" height="14" ' +
    'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
    'stroke-linejoin="round" aria-hidden="true" focusable="false">' +
    '<rect x="9" y="3" width="6" height="11" rx="3"/>' +
    '<path d="M5 11a7 7 0 0 0 14 0M12 18v3M9 21h6"/></svg>';

  function authHeaders() {
    var h = { "Content-Type": "application/json" };
    var token = null;
    try { token = localStorage.getItem("token"); } catch (e) { /* none */ }
    if (token) h["Authorization"] = "Bearer " + token;
    return h;
  }

  //: Open WebUI answers a wrong or MOVED path under /api/ with its own
  //: index.html and HTTP 200. Measured on production 2026-11-09:
  //:
  //:   /api/v1/nonexistent  200 text/html  <!doctype html><html lang="en">
  //:
  //: So r.ok is true, r.json() throws "Unexpected token '<'", and the two
  //: readers below swallow it in their .catch and silently fall back to
  //: the site voice. Both already treat a bad answer as the empty one, so
  //: this keeps that and says it once in the console, which is the only
  //: way a route renamed by an upgrade is findable at all.
  //:
  //: This file is injected into Open WebUI, not a module, so it cannot
  //: import the office's expectJson and carries its own copy. A test
  //: keeps the two honest.
  function jsonOrEmpty(r, url) {
    var ct = (r.headers && r.headers.get && r.headers.get("content-type")) || "";
    if (!r.ok) return {};
    if (ct.indexOf("json") === -1) {
      console.warn("[AIUI] " + url + " -> " + r.status + " "
                   + (ct || "no content type")
                   + ", not JSON. That route has probably moved.");
      return {};
    }
    return r.json();
  }

  //: The voice Read Aloud uses, from the site's own config. Open WebUI's
  //: speech endpoint needs it named; its own page sends it the same way.
  function voiceId() {
    if (!VOICE_ID) {
      VOICE_ID = fetch("/api/config", { headers: authHeaders() })
        .then(function (r) { return jsonOrEmpty(r, "/api/config"); })
        .then(function (c) {
          return (c && c.audio && c.audio.tts && c.audio.tts.voice) || "";
        })
        .catch(function () { return ""; });
    }
    return VOICE_ID;
  }

  //: An agent's own voice, set in Open WebUI's model editor (TTS voice,
  //: meta.tts.voice), the same field its Read Aloud uses. Every agent was
  //: read by the one site voice, a man's, Ada included. Read from the
  //: models list the office draws its agents from; the bubbles name the
  //: agent, so the map is by name.
  function agentVoices() {
    if (!AGENT_VOICES) {
      // Paged at 30, like the office's loadAgents.
      AGENT_VOICES = (function more(page, seen, got) {
        return fetch("/api/v1/models/list?page=" + page, { headers: authHeaders() })
          .then(function (r) { return jsonOrEmpty(r, "/api/v1/models/list"); })
          .then(function (body) {
            var items = (body && Array.isArray(body.items)) ? body.items : [];
            items.forEach(function (m) {
              var v = m && m.meta && m.meta.tts && m.meta.tts.voice;
              if (v && m.name && String(m.id || "").indexOf("agent-") === 0) got[m.name] = v;
            });
            seen += items.length;
            var total = body && typeof body.total === "number" ? body.total : seen;
            return items.length && seen < total && page < 25
              ? more(page + 1, seen, got) : got;
          });
      })(1, 0, {}).catch(function () { return {}; });
    }
    return AGENT_VOICES;
  }

  //: Both looked up for every answer, own voice or not, so the readings
  //: are asked for in the order the answers came.
  function voiceFor(who) {
    return Promise.all([agentVoices(), voiceId()]).then(function (got) {
      return (who && got[0][who]) || got[1];
    });
  }

  //: The server's instant ("2026-10-28T12:47:40.649986+00:00") as a number.
  //: Six digits of a second are trimmed to three, which every engine reads.
  function instant(at) {
    var t = Date.parse(String(at || "").replace(/(\.\d{3})\d+/, "$1"));
    return isNaN(t) ? null : t;
  }

  function threadOf(form) {
    var sel = form && form.getAttribute("hx-target"), el = null;
    if (sel) { try { el = document.querySelector(sel); } catch (x) { el = null; } }
    if (!el && form) {
      var box = form.closest(".cw, .agent-panel, aside, section");
      el = box ? box.querySelector(".ap-thread") : null;
    }
    return el || thread();
  }

  function micOf(form) { return form ? form.querySelector(".ap-mic") : null; }

  //: Inside the office's meeting (Meet, 2026-12-03), which moves the team
  //: window into itself and marks it data-meet. Every meeting rule below is
  //: behind this, so the dock and the agents page are exactly as before.
  function meetOf(el) { return !!(el && el.closest && el.closest("[data-meet]")); }

  //: The meeting's listening ended by itself, and why (aiui:listening).
  function listeningEnded(why) {
    try {
      document.dispatchEvent(new CustomEvent("aiui:listening",
        { detail: { on: false, why: why || "" } }));
    } catch (e) { /* an old browser: the Mic button stays as it was */ }
  }

  //: Who is being read now, for the meeting's tiles (an aiui:speaking event).
  var SPEAKING = null;
  function speaking(who, on) {
    if (!on && SPEAKING === null) return;
    SPEAKING = on ? (who || "") : null;
    try {
      document.dispatchEvent(new CustomEvent("aiui:speaking",
        { detail: { who: who || "", on: !!on } }));
    } catch (e) { /* an old browser: no tile lights up, nothing breaks */ }
  }

  function showMic(form) {
    var b = micOf(form);
    if (!b) return;
    var listening = !!(LISTENING && LISTENING.form === form);
    var talking = !listening && !!(PLAYING || SAYING.length) &&
      threadOf(form) && threadOf(form).getAttribute("data-voice") === "1";
    // Short labels: the office's chat window is 300px wide, and "Done
    // talking" squeezed the message box to a third of it. The full
    // meaning is in the accessible name.
    // While an answer is being read, Talk still talks: it cuts the reading
    // off and listens, the way you interrupt somebody. A press that only
    // silenced it left the next sentence unheard (live, 2026-10-28).
    var label = b.querySelector(".ap-mic-label");
    if (label) label.textContent = listening ? "Done" : "Talk";
    b.setAttribute("aria-label", listening ? "Stop listening and send"
      : talking ? "Stop the reading and talk" : "Talk instead of typing");
    b.setAttribute("aria-pressed", listening ? "true" : "false");
    b.classList.toggle("on", listening);
  }
  function showMics() {
    document.querySelectorAll("form.ap-composer").forEach(showMic);
  }

  function addMic(form) {
    if (!Recognition || !form || micOf(form)) return;
    // Load the same speech language as the main chat before a mic press.
    // Starting recognition stays synchronous with the user's gesture.
    if (!requestedTalkLanguage) {
      requestedTalkLanguage = true;
      var url = "/api/v1/users/user/settings";
      fetch(url, { headers: authHeaders() })
        .then(function (r) { return jsonOrEmpty(r, url); })
        .then(function (s) {
          var stt = s && s.ui && s.ui.audio && s.ui.audio.stt;
          if (stt && typeof stt.language === "string" && stt.language.trim()) {
            talkLanguage = Intl.getCanonicalLocales(stt.language.trim())[0];
          }
        }).catch(function () { /* use the browser language */ });
    }
    var b = document.createElement("button");
    b.type = "button";
    // ghost: the office's plain .btn is filled cyan, which made Talk look
    // like a second Send.
    b.className = "btn ghost ap-mic";
    // A microphone in front of the word, so it reads as voice at a glance
    // (asked for 2026-10-28). Drawn inline, in the button's own colour.
    b.innerHTML = MIC_SVG + '<span class="ap-mic-label">Talk</span>';
    b.setAttribute("aria-label", "Talk instead of typing");
    b.setAttribute("aria-pressed", "false");
    b.title = "Talk instead of typing. It waits until you finish, reads the answer " +
      "out loud, then listens again. Stay quiet, or press Done before a word, to stop.";
    // After Send, so Send stays the composer's first button and the one
    // Enter presses.
    form.appendChild(b);
  }
  function addMics(root) {
    (root || document).querySelectorAll("form.ap-composer").forEach(addMic);
  }

  //: A reading's audio is a blob URL that holds it until it is given back:
  //: one stopped, skipped or never played is given back too, or a long
  //: meeting kept every answer's audio (review of PR #322).
  function forget(url) {
    try { if (url) URL.revokeObjectURL(url); } catch (e) { /* fine */ }
  }
  function forgetLater(item) {
    if (item && item.audio && typeof item.audio.then === "function") {
      item.audio.then(forget, function () { /* nothing was made */ });
    }
  }

  function stopReading() {
    // What will not be read now is shown whole.
    SAYING.forEach(function (s) { cueEnd(s.cue); forgetLater(s); });
    SAYING = [];
    if (PLAYING) {
      try { PLAYING.pause(); } catch (e) { /* gone */ }
      // A player, not the stand-in for one still on its way (which gives
      // its own back when it lands, playNext).
      if (typeof PLAYING.src === "string") forget(PLAYING.src);
      PLAYING = null;
    }
    if (CUE_NOW) { cueEnd(CUE_NOW); CUE_NOW = null; }
    if (SPEAKING !== null) speaking(SPEAKING, false);
    showMics();
  }

  function note(el, words) {
    if (!el) return;
    el.insertAdjacentHTML("beforeend", '<div class="am note"></div>');
    el.lastElementChild.textContent = words;
    toBottom(el);
  }

  //: How long a pause has to be before the words so far are the message.
  function quietFor(said) {
    var words = said.split(/\s+/).filter(Boolean);
    return words.length < 3 || UNFINISHED.test(said.trim()) ? TALK_MS.unfinished : TALK_MS.quiet;
  }

  //: The turn ends: "send" what was said, or "drop" it and end the
  //: conversation. stop() lets the recogniser hand over its last words.
  function finish(turn, how) {
    if (!turn || turn.ending === "drop" || turn.ending === how) return;
    turn.ending = how;
    clearTimeout(turn.quiet);
    clearTimeout(turn.idle);
    try { if (how === "send") turn.rec.stop(); else turn.rec.abort(); }
    catch (x) { /* ended already */ }
  }

  //: One turn of the person's, heard until they finish. `keep` carries the
  //: words of a turn the browser cut off, so the restart goes on from them.
  function listen(form, keep) {
    var input = form.querySelector('input[name="message"]');
    if (!input) return;
    stopReading();
    // In a meeting the mic stays open until the meeting's Mic button or End
    // meeting: silence is not the end of it, nor is the browser stopping.
    var meeting = meetOf(form);
    var rec;
    try { rec = new Recognition(); } catch (e) { return; }
    rec.lang = talkLanguage || navigator.language || "en-US";
    rec.interimResults = true;
    // Through pauses: a breath between "hey ada" and "what is the weather"
    // is not the end of the message.
    rec.continuous = true;
    var turn = { form: form, rec: rec, kept: keep ? keep.said : "", said: keep ? keep.said : "",
                 restarts: keep ? keep.restarts : 0, ending: "", quiet: null, idle: null,
                 interim: !!(keep && keep.interim),
                 until: keep ? keep.until : Date.now() + TALK_MS.idle,
                 placeholder: keep ? keep.placeholder : input.placeholder,
                 began: Date.now(), quick: keep ? keep.quick || 0 : 0, why: "" };
    LISTENING = turn;
    function waitForQuiet() {
      clearTimeout(turn.idle);
      clearTimeout(turn.quiet);
      var delay = turn.interim ? TALK_MS.unfinished : quietFor(turn.said);
      turn.quiet = setTimeout(function () { finish(turn, "send"); }, delay);
    }
    if (!turn.said) {
      if (!meeting) {
        turn.idle = setTimeout(function () { finish(turn, "drop"); },
                               Math.max(0, turn.until - Date.now()));
      }
    } else {
      waitForQuiet();
    }
    rec.onspeechstart = function () {
      if (LISTENING !== turn || turn.ending) return;
      clearTimeout(turn.idle);
      clearTimeout(turn.quiet);
      // Give a slow first transcript time to arrive. Outside a meeting,
      // a recognizer that goes silent after speech onset must still close.
      if (!meeting) turn.idle = setTimeout(function () { finish(turn, "send"); },
                                           TALK_MS.idle + TALK_MS.unfinished);
    };
    rec.onspeechend = function () {
      if (LISTENING !== turn || turn.ending) return;
      if (turn.said || !meeting) waitForQuiet();
    };
    rec.onresult = function (ev) {
      // stop() can still deliver a corrected final result before onend.
      if (LISTENING !== turn || turn.ending === "drop") return;
      var words = [];
      for (var i = 0; i < ev.results.length; i++) {
        var part = String(ev.results[i][0].transcript || "").trim();
        if (part) words.push(part);
      }
      turn.said = [turn.kept].concat(words).filter(Boolean).join(" ");
      input.value = turn.said;
      if (!turn.ending && turn.said) {
        var last = ev.results[ev.results.length - 1];
        turn.interim = !!(last && last.isFinal === false);
        waitForQuiet();
      }
    };
    rec.onerror = function (ev) {
      var why = ev && ev.error;
      if (why === "not-allowed" || why === "service-not-allowed") {
        turn.why = why;
        finish(turn, "drop");
        note(threadOf(form), "The microphone is blocked. Allow it for this " +
          "site in the browser's settings, then press Talk again.");
      } else if (meeting && why && HARD_ERRORS.test(why)) {
        // It would only happen again on every restart: said once, by the
        // meeting, instead of a note a second.
        turn.why = why;
        finish(turn, "drop");
      } else if (why && why !== "no-speech" && why !== "aborted") {
        note(threadOf(form), "Could not hear that (" + why + "). Try again, " +
          "or type it.");
      }
    };
    rec.onend = function () {
      if (LISTENING !== turn) {
        // Put away for another window's turn.
        if (!LISTENING || LISTENING.form !== form) input.placeholder = turn.placeholder;
        return;
      }
      clearTimeout(turn.quiet);
      clearTimeout(turn.idle);
      var quick = !turn.said && Date.now() - turn.began < QUICK_MS ? turn.quick + 1 : 0;
      if (!turn.ending && meeting && quick >= QUICK_MAX) {
        turn.ending = "drop";
        turn.why = "unstable";
      }
      if (!turn.ending && (meeting || turn.restarts < RESTARTS_MAX)) {
        // The browser stopped, not the person: go on listening.
        LISTENING = null;
        listen(form, { said: turn.said, interim: turn.interim, restarts: turn.restarts + 1,
                       until: turn.until, placeholder: turn.placeholder, quick: quick });
        return;
      }
      LISTENING = null;
      input.placeholder = turn.placeholder;
      var said = turn.ending === "drop" ? "" : turn.said;
      if (!said) {
        // Nothing said, or Done before a word: the conversation is over.
        // Not for a meeting message typed while listening: the mic opens
        // again once its answers have been read.
        if (CONVO === form && !turn.keepConvo) CONVO = null;
        input.value = "";
        showMic(form);
        if (meeting && turn.why) listeningEnded(turn.why);
        return;
      }
      showMic(form);
      input.value = said;
      VOICE_SEND = form;
      try {
        if (typeof form.requestSubmit === "function") form.requestSubmit();
        else form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
      } finally { VOICE_SEND = null; }
    };
    if (!keep) input.placeholder = "Listening. It sends when you finish.";
    try { rec.start(); } catch (e) { LISTENING = null; input.placeholder = turn.placeholder; }
    showMic(form);
    try { input.focus(); } catch (e) { /* fine */ }
  }

  //: The conversation goes on: once every answer has been read and the
  //: round is over, the mic opens again for the person's next turn.
  function listenAgainSoon() {
    setTimeout(function () {
      var form = CONVO;
      if (!form || CONVO_WAITING || LISTENING || PLAYING || SAYING.length) return;
      var el = form.isConnected ? threadOf(form) : null;
      if (!el || el.getAttribute("data-voice") !== "1") { CONVO = null; return; }
      if (el.querySelector(".astream[sse-connect]")) return;   // still answering
      listen(form);
    }, TALK_MS.again);
  }

  document.addEventListener("click", function (e) {
    var b = e.target && e.target.closest ? e.target.closest(".ap-mic") : null;
    if (!b) return;
    e.preventDefault();
    var form = b.closest("form");
    if (LISTENING && LISTENING.form === form) {
      // The first transcript can arrive only after stop(). An empty final
      // turn still ends the conversation without sending a message.
      finish(LISTENING, "send");
      return;
    }
    if (LISTENING) finish(LISTENING, "drop");
    CONVO = form;
    CONVO_WAITING = false;
    listen(form);
  });

  //: For the meeting's own Mic button and its speaker tiles.
  window.aiuiTalk = {
    canListen: !!Recognition,
    start: function (form) {
      if (!Recognition || !form) return false;
      if (LISTENING && LISTENING.form === form) return true;
      if (LISTENING) finish(LISTENING, "drop");
      CONVO = form;
      CONVO_WAITING = false;
      listen(form);
      return true;
    },
    stop: function (form) {
      if (!form || CONVO === form) CONVO = null;
      if (LISTENING && (!form || LISTENING.form === form)) finish(LISTENING, "drop");
    },
    listening: function (form) { return !!(LISTENING && LISTENING.form === form); },
    //: Listen again once nothing is being read or still on its way, the way
    //: the conversation reopens the mic by itself after an answer.
    resume: function (form) { if (form && CONVO === form) listenAgainSoon(); },
    stopReading: stopReading,
    //: What a meeting's voice is reading now and how far it has got, for
    //: the captions; null when nothing is.
    reading: function () {
      var c = CUE_NOW;
      if (!c || c.over || !c.audio) return null;
      return { who: c.who, text: c.text, part: cuePart(c) };
    }
  };

  //: A spoken message turns reading on for its thread; a typed one turns
  //: it off. Capture, so it is decided before htmx sends anything.
  document.addEventListener("submit", function (e) {
    var form = e.target;
    if (!form || !form.classList || !form.classList.contains("ap-composer")) return;
    var el = threadOf(form);
    if (!el) return;
    // From when: the send's answer carries the instant the server stamped
    // on the message (htmx:afterRequest below), and only answers said
    // after it are read.
    el.removeAttribute("data-voice-since");
    if (VOICE_SEND === form) {
      el.setAttribute("data-voice", "1");
      if (CONVO === form) CONVO_WAITING = true;
    } else if (meetOf(form)) {
      // A meeting reads every answer, typed or spoken. A message typed while
      // the mic is open puts that turn away, so the mic does not hear the
      // answer being read; it opens again once the reading is over.
      el.setAttribute("data-voice", "1");
      if (LISTENING && LISTENING.form === form) {
        LISTENING.keepConvo = true;
        finish(LISTENING, "drop");
      }
      if (CONVO === form) CONVO_WAITING = true;
      stopReading();
    } else {
      // Typing ends a spoken conversation, and its reading.
      el.removeAttribute("data-voice");
      if (CONVO === form) CONVO = null;
      stopReading();
    }
  }, true);

  //: The instant the server stamped on the spoken message, out of the turn
  //: the send returned (agent_chat_render.turn_open, data-at).
  document.body.addEventListener("htmx:afterRequest", function (e) {
    var form = e.detail && e.detail.elt;
    if (!form || !form.classList || !form.classList.contains("ap-composer")) return;
    var el = threadOf(form);
    if (!el || el.getAttribute("data-voice") !== "1" || !e.detail.successful) return;
    var got = /data-at="([^"]+)"/.exec((e.detail.xhr && e.detail.xhr.responseText) || "");
    if (got) el.setAttribute("data-voice-since", got[1]);
  });

  //: A meeting message that did not go (refused, or the network): nothing
  //: is coming to read, so the mic opens again rather than waiting for ever.
  document.body.addEventListener("htmx:afterRequest", function (e) {
    var form = e.detail && e.detail.elt;
    if (!form || !form.classList || !form.classList.contains("ap-composer")) return;
    if (e.detail.successful || !meetOf(form)) return;
    if (CONVO === form) { CONVO_WAITING = false; listenAgainSoon(); }
  });

  //: A conversation loaded into a thread (the agents page swaps the one
  //: thread between conversations, the office loads each window) is read
  //: from, not spoken to: reading stays off until the next spoken message.
  document.body.addEventListener("htmx:beforeSwap", function (e) {
    var d = e.detail || {};
    var path = (d.requestConfig && d.requestConfig.path) || (d.pathInfo && d.pathInfo.requestPath) || "";
    if (path.indexOf(PANEL + "/thread") !== 0) return;
    var el = d.target && d.target.closest ? d.target.closest(".ap-thread") : null;
    if (!el) return;
    el.removeAttribute("data-voice");
    el.removeAttribute("data-voice-since");
    // And drawn as a first draw: what it holds is history, shown whole.
    // Kept as drawn, the whole conversation was typed in again answer by
    // answer, the rest hidden until their turn: back from Agent Office the
    // thread showed none of the answers (screenshot, 2026-10-28).
    el.removeAttribute("data-settled");
    TYPING_QUEUE = TYPING_QUEUE.filter(function (t) { return !el.contains(t); });
    if (REVEALING && el.contains(REVEALING.el)) finishReveal();
  });

  function sayable(row) {
    var text = row.querySelector(".atext");
    if (!text) return "";
    var words = (text.textContent || "").replace(/\s+/g, " ").trim();
    if (words.length > SPEAK_MAX_CHARS) {
      var cut = words.slice(0, SPEAK_MAX_CHARS);
      var end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("? "),
                         cut.lastIndexOf("! "));
      words = end > SPEAK_MAX_CHARS / 2 ? cut.slice(0, end + 1) : cut;
    }
    return words;
  }

  function fetchSpeech(text, who, el) {
    // The meeting reads in its own voices (Piper, chosen per agent).
    if (meetOf(el) && window.AIUI_MEET && typeof window.AIUI_MEET.speech === "function") {
      return Promise.resolve().then(function () { return window.AIUI_MEET.speech(text, who); });
    }
    return voiceFor(who).then(function (voice) {
      return fetch("/api/v1/audio/speech", {
        method: "POST", headers: authHeaders(),
        body: JSON.stringify({ input: text, voice: voice })
      });
    }).then(function (r) {
      if (!r.ok) throw new Error("speech " + r.status);
      return r.blob();
    }).then(function (blob) { return URL.createObjectURL(blob); });
  }

  function playNext() {
    if (PLAYING || !SAYING.length) {
      showMics();
      if (!PLAYING) listenAgainSoon();
      return;
    }
    var next = SAYING.shift();
    PLAYING = { pause: function () { next.cancelled = true; cueEnd(next.cue); } };
    showMics();
    next.audio.then(function (url) {
      if (next.cancelled) { forget(url); return; }
      var a = new Audio(url);
      PLAYING = a;
      CUE_NOW = next.cue;
      cueStart(next.cue, a);
      speaking(next.who, true);
      var over = false;
      function done() {
        if (over) return;
        over = true;
        try { URL.revokeObjectURL(url); } catch (e) { /* fine */ }
        cueEnd(next.cue);
        if (CUE_NOW === next.cue) CUE_NOW = null;
        if (PLAYING === a) { PLAYING = null; speaking(next.who, false); }
        playNext();
      }
      a.onended = done;
      a.onerror = done;
      var p = a.play();
      if (p && p.catch) p.catch(done);
    }).catch(function (err) {
      try { console.warn("[agent-chat] could not read the answer out", err); } catch (x) { /* fine */ }
      cueEnd(next.cue);
      if (CUE_NOW === next.cue) CUE_NOW = null;
      if (!next.cancelled) { PLAYING = null; playNext(); }
    });
  }

  //: Every answer that landed since the last look, read out in order when
  //: the thread was spoken to. Fetched as they land, played one by one.
  function sayNewAnswers(el) {
    if (!el) return;
    var rows = el.querySelectorAll(".am.agent:not([data-heard])");
    if (!rows.length) return;
    var on = el.getAttribute("data-voice") === "1";
    // Only what was said after the spoken message. Until the send's answer
    // names its instant, the newest message of the person's on screen.
    var since = el.getAttribute("data-voice-since");
    if (on && !since) {
      var mine = el.querySelectorAll(".am.user[data-at]");
      since = mine.length ? mine[mine.length - 1].getAttribute("data-at") : "";
    }
    var from = instant(since);
    var speakers = {};
    el.querySelectorAll(".am.agent[data-agent]").forEach(function (r) {
      speakers[r.getAttribute("data-agent")] = 1;
    });
    var room = Object.keys(speakers).length > 1;
    rows.forEach(function (row) {
      row.setAttribute("data-heard", "1");
      if (!on || from === null || row.classList.contains("ajob")) return;
      var at = row.getAttribute("data-at");
      var when = instant(at);
      if (when === null || when < from) return;
      var who = row.getAttribute("data-agent");
      var key = (el.id || "") + "|" + (who || "") + "|" + at;
      if (SAID[key]) return;
      var words = sayable(row);
      if (!words) return;
      SAID[key] = 1;
      if (CONVO && el === threadOf(CONVO)) CONVO_WAITING = false;
      // A meeting gives every agent a voice and a tile of its own, so the
      // name is not read out first: live, Ada began every answer "Ada."
      var meet = meetOf(el);
      if (room && who && !meet) words = who + ". " + words;
      SAYING.push({ audio: fetchSpeech(words, who, el), who: who,
                    cue: meet ? newCue(row, who, words) : null });
    });
    playNext();
  }

  // --- Attach (2026-10-28) ---------------------------------------------------
  // A file or a picture goes with the message. The server turns it into text
  // the agents read (agent_attach.py); here it is chosen, shown as a chip that
  // can be taken off again, and a picture is shrunk first, so a phone photo is
  // not five megabytes of upload and of vision tokens. The row sits above the
  // message box rather than beside Send and Talk: in the office's chat window
  // a third button left the box too narrow to type in.
  var ATTACH_MAX = 3;
  var ATTACH_BYTES = 5 * 1024 * 1024;
  var PIC_EDGE = 1600;
  var THUMB_EDGE = 160;
  //: The same list as agent_attach.ACCEPT (a test keeps them equal).
  var ATTACH_ACCEPT = "image/png,image/jpeg,image/webp,image/gif,.pdf,.c,.cfg,.cpp,.cs,.css,.csv,.env.example,.go,.h,.htm,.html,.ini,.java,.js,.json,.jsx,.kt,.log,.markdown,.md,.php,.py,.rb,.rs,.sh,.sql,.svelte,.swift,.toml,.ts,.tsv,.tsx,.txt,.vue,.xml,.yaml,.yml";
  var CHOSEN = typeof WeakMap === "function" ? new WeakMap() : null;

  function chosen(form) {
    if (!CHOSEN) return [];
    if (!CHOSEN.has(form)) CHOSEN.set(form, []);
    return CHOSEN.get(form);
  }

  function shrink(file, edge) {
    return new Promise(function (resolve) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        var w = img.naturalWidth, h = img.naturalHeight;
        var k = Math.min(1, edge / Math.max(w, h, 1));
        var c = document.createElement("canvas");
        c.width = Math.max(1, Math.round(w * k));
        c.height = Math.max(1, Math.round(h * k));
        var g = c.getContext("2d");
        g.fillStyle = "#fff";
        g.fillRect(0, 0, c.width, c.height);
        g.drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        resolve(c);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(null); };
      img.src = url;
    });
  }

  //: A picture as it is sent: at most PIC_EDGE on its long side, as a JPEG,
  //: with a small preview for the chip and the bubble.
  function asPicture(file) {
    return shrink(file, PIC_EDGE).then(function (big) {
      if (!big) return { file: file, thumb: "" };
      return new Promise(function (resolve) {
        big.toBlob(function (blob) {
          var name = file.name.replace(/\.[^.]+$/, "") + ".jpg";
          var out = blob ? new File([blob], name, { type: "image/jpeg" }) : file;
          shrink(out, THUMB_EDGE).then(function (small) {
            resolve({ file: out, thumb: small ? small.toDataURL("image/jpeg", 0.7) : "" });
          });
        }, "image/jpeg", 0.85);
      });
    });
  }

  //: The file input carries exactly the chips, so htmx posts what is shown.
  function syncFiles(form) {
    var input = form.querySelector("input.ap-files");
    var thumbs = form.querySelector('input[name="thumbs"]');
    var list = chosen(form), map = {};
    try {
      var dt = new DataTransfer();
      list.forEach(function (c) { dt.items.add(c.file); if (c.thumb) map[c.file.name] = c.thumb; });
      if (input) input.files = dt.files;
    } catch (e) { /* an old browser keeps whatever it picked itself */ }
    if (thumbs) thumbs.value = list.length ? JSON.stringify(map) : "";
    // Multipart only while there is a file to carry; a plain message still
    // posts the way it always has.
    if (list.length) form.setAttribute("hx-encoding", "multipart/form-data");
    else form.removeAttribute("hx-encoding");
    var chips = form.querySelector(".ap-chips");
    if (!chips) return;
    chips.innerHTML = "";
    list.forEach(function (c, i) {
      var chip = document.createElement("span");
      chip.className = "ap-chip";
      if (c.thumb) {
        var img = document.createElement("img");
        img.src = c.thumb;
        img.alt = "";
        chip.appendChild(img);
      }
      var name = document.createElement("span");
      name.className = "ap-chip-name";
      name.textContent = c.file.name;
      chip.appendChild(name);
      var x = document.createElement("button");
      x.type = "button";
      x.className = "ap-chip-x";
      x.setAttribute("data-i", String(i));
      x.setAttribute("aria-label", "Remove " + c.file.name);
      x.title = "Remove";
      x.innerHTML = "&times;";
      chip.appendChild(x);
      chips.appendChild(chip);
    });
  }

  function addFiles(form, files) {
    var list = chosen(form);
    var waits = [];
    Array.prototype.forEach.call(files || [], function (f) {
      if (list.length + waits.length >= ATTACH_MAX) {
        note(threadOf(form), "At most " + ATTACH_MAX + " files on one message.");
        return;
      }
      if (/^image\//.test(f.type)) {
        waits.push(asPicture(f));
      } else if (f.size > ATTACH_BYTES) {
        note(threadOf(form), f.name + " is larger than 5 MB.");
      } else {
        waits.push(Promise.resolve({ file: f, thumb: "" }));
      }
    });
    return Promise.all(waits).then(function (got) {
      got.forEach(function (c) { if (c && c.file) list.push(c); });
      syncFiles(form);
    });
  }

  function addAttach(form) {
    if (!form || form.querySelector(".ap-attach")) return;
    var tray = document.createElement("div");
    tray.className = "ap-tray";
    tray.innerHTML =
      '<button type="button" class="btn ghost ap-attach">Attach</button>' +
      '<span class="ap-chips"></span>' +
      '<span class="ap-tray-status" aria-live="polite"></span>' +
      '<input type="file" class="ap-files" name="files" multiple hidden>' +
      '<input type="hidden" name="thumbs" value="">';
    tray.querySelector(".ap-files").setAttribute("accept", ATTACH_ACCEPT);
    var b = tray.querySelector(".ap-attach");
    b.setAttribute("aria-label", "Attach a file or a picture");
    b.title = "Attach a picture, a PDF or a text file";
    form.insertBefore(tray, form.firstChild);
  }
  function addAttaches(root) {
    (root || document).querySelectorAll("form.ap-composer").forEach(addAttach);
  }

  document.addEventListener("click", function (e) {
    var t = e.target;
    var pick = t && t.closest ? t.closest(".ap-attach") : null;
    if (pick) {
      e.preventDefault();
      var input = pick.closest("form").querySelector("input.ap-files");
      // The chips already hold what was chosen before, so the picker starts
      // empty and what it adds joins them (change, below).
      if (input) { input.value = ""; input.click(); }
      return;
    }
    var x = t && t.closest ? t.closest(".ap-chip-x") : null;
    if (x) {
      e.preventDefault();
      var form = x.closest("form");
      chosen(form).splice(parseInt(x.getAttribute("data-i"), 10), 1);
      syncFiles(form);
    }
  });
  document.addEventListener("change", function (e) {
    var input = e.target;
    if (!input || !input.classList || !input.classList.contains("ap-files")) return;
    addFiles(input.closest("form"), Array.prototype.slice.call(input.files || []));
  });
  // A picture pasted into the message box, or a file dropped on the composer.
  function composerOf(e) {
    return e.target && e.target.closest ? e.target.closest("form.ap-composer") : null;
  }
  document.addEventListener("paste", function (e) {
    var form = composerOf(e);
    var files = e.clipboardData && e.clipboardData.files;
    if (!form || !files || !files.length) return;
    e.preventDefault();
    addFiles(form, files);
  });
  document.addEventListener("dragover", function (e) {
    if (composerOf(e)) e.preventDefault();
  });
  document.addEventListener("drop", function (e) {
    var form = composerOf(e);
    if (!form || !e.dataTransfer || !e.dataTransfer.files.length) return;
    e.preventDefault();
    addFiles(form, e.dataTransfer.files);
  });
  // A picture is looked at by a model before the message is posted, which
  // takes a few seconds; say so, rather than a Send that seems to do nothing.
  document.body.addEventListener("htmx:beforeRequest", function (e) {
    var form = e.detail && e.detail.elt;
    if (!form || !form.classList || !form.classList.contains("ap-composer")) return;
    var status = form.querySelector(".ap-tray-status");
    if (status && chosen(form).length) status.textContent = "Reading the attachment...";
  });
  document.body.addEventListener("htmx:afterRequest", function (e) {
    var form = e.detail && e.detail.elt;
    if (!form || !form.classList || !form.classList.contains("ap-composer")) return;
    var status = form.querySelector(".ap-tray-status");
    if (status) status.textContent = "";
    // Sent: the files went with it. Refused: reset() emptied the input, and
    // the chips put the files back for another try.
    if (e.detail.successful) chosen(form).length = 0;
    syncFiles(form);
  });

  addMics(document);
  addAttaches(document);
  if (window.MutationObserver) {
    // The office opens a chat window per conversation (office/js/dock.js),
    // each with its own composer, long after this ran.
    new MutationObserver(function (changes) {
      for (var i = 0; i < changes.length; i++) {
        if (changes[i].addedNodes && changes[i].addedNodes.length) { addMics(document); addAttaches(document); return; }
      }
    }).observe(document.body, { childList: true, subtree: true });
  }

  //: Settle the thread an event landed in, or every thread when the event
  //: cannot say (an out-of-band swap names its own target, not the thread).
  function settle(ev) {
    var target = ev && ev.detail && (ev.detail.target || ev.detail.elt);
    var one = target && target.closest ? target.closest(".ap-thread") : null;
    if (one && !(ev && ev.detail && ev.detail.xhr && ev.detail.xhr.responseText &&
                 ev.detail.xhr.responseText.indexOf("hx-swap-oob") !== -1)) {
      settleOne(one);
      return;
    }
    threads().forEach(settleOne);
  }
  window.aiuiSettleChat = function (el) { if (el) settleOne(el); else threads().forEach(settleOne); };

  document.body.addEventListener("htmx:afterSwap", settle);
  document.body.addEventListener("htmx:sseMessage", settle);

  // A request that fails swaps nothing, and the composer clears itself either
  // way, so without this the message vanishes and the screen does not change:
  // an expired token, a refusal or a backend that is down all look exactly
  // like nothing happening.
  document.body.addEventListener("htmx:responseError", function (e) {
    var detail = e.detail || {};
    var path = (detail.requestConfig && detail.requestConfig.path)
      || (detail.pathInfo && detail.pathInfo.requestPath) || "";
    if (path.indexOf(PANEL) !== 0) return;
    var status = detail.xhr ? detail.xhr.status : 0;
    // The server's own reason when it gave one ({"detail": "..."}), and the
    // status always: "did not go through" alone could not be told apart
    // from a refused message, a backend that is down or a dropped
    // connection (reported from the live office, 2026-10-26).
    var why = "";
    try {
      var body = JSON.parse(detail.xhr && detail.xhr.responseText || "");
      if (body && typeof body.detail === "string") why = body.detail;
    } catch (x) { /* not JSON */ }
    try { console.warn("[agent-chat] request failed", status, path, detail.xhr && detail.xhr.responseText); } catch (x) { /* fine */ }
    var said = (status === 401 || status === 403)
      ? "Your sign-in has expired. Reload the page and sign in again."
      : "That did not go through" + (status ? " (" + status + (why ? ": " + why : "") + ")" : " (no reply from the server)") + ". Try again in a moment.";
    // The thread the failed send was aimed at, where the person is looking.
    var el = null, elt = detail.elt;
    var form = elt && elt.closest ? elt.closest("form") : null;
    var sel = form && form.getAttribute("hx-target");
    if (sel) { try { el = document.querySelector(sel); } catch (x) { el = null; } }
    if (!el && elt && elt.closest) el = elt.closest(".ap-thread");
    if (!el) el = thread();
    if (!el) return;
    el.insertAdjacentHTML("beforeend",
      '<div class="am note">' + said + "</div>");
    settleOne(el);
  });

  // When the round closes, stop the element listening. The SSE extension leaves
  // sse-connect in place after closing, and a live attribute is an invitation
  // for a later pass to reconnect and re-run a round we have already paid for.
  document.body.addEventListener("htmx:sseClose", function (e) {
    var open = document.querySelectorAll(".astream[sse-connect]");
    for (var i = 0; i < open.length; i++) {
      open[i].removeAttribute("sse-connect");
    }
    // The status line lives in the turn's own .aturn-status row now (see
    // into_turn/turn_status in agent_chat_render.py), not in .awork: .awork
    // is a sink that out-of-band content is swapped OUT OF before it ever
    // lands there, so it is always empty and clearing it clears nothing.
    // The server clears .aturn-status itself with an empty "working" event
    // at the end of every round, but that event never fires when the
    // connection closes before one: a drop and reconnect lands on the
    // stream route with the tail no longer "user", which closes right away
    // with no round and no clearing event, and "X is working..." would
    // otherwise stay pinned on that turn until the page is reloaded.
    document.querySelectorAll("#agent-thread .aturn-status, .ap-thread .aturn-status")
      .forEach(function (el) { el.innerHTML = ""; });
    threads().forEach(settleOne);
    // The spoken conversation's round is over: its next turn can start.
    var closed = e && e.target && e.target.closest ? e.target.closest(".ap-thread") : null;
    if (CONVO && closed && closed === threadOf(CONVO)) CONVO_WAITING = false;
    listenAgainSoon();
  });

  // Clearing is the only destructive thing in the panel, so it is the only
  // thing that asks first. The page's own overlay, not the browser's confirm
  // box: that dialog cannot be styled and looks like a warning from 2005.
  var clearBtn = document.getElementById("ap-clear");
  var overlay = document.getElementById("ap-clear-overlay");
  var cancelBtn = document.getElementById("ap-clear-cancel");
  var confirmBtn = document.getElementById("ap-clear-confirm");

  function showClear(open) {
    if (!overlay) return;
    overlay.hidden = !open;
    if (open && cancelBtn) { cancelBtn.focus(); }
    else if (clearBtn) { clearBtn.focus(); }
  }

  if (clearBtn) {
    clearBtn.addEventListener("click", function () { showClear(true); });
  }
  if (cancelBtn) {
    cancelBtn.addEventListener("click", function () { showClear(false); });
  }
  if (overlay) {
    // Clicking the backdrop cancels. Clicking the dialog itself must not.
    overlay.addEventListener("click", function (e) {
      if (e.target === overlay) { showClear(false); }
    });
  }
  if (confirmBtn) {
    // htmx does the post; this only takes the dialog away once it lands, so
    // a failed clear leaves the dialog up rather than pretending it worked.
    confirmBtn.addEventListener("htmx:afterRequest", function (e) {
      if (e.detail && e.detail.successful) { showClear(false); }
    });
  }
  // No Escape handler here. agents.html has the page's one Escape handler,
  // which closes only the top-most layer, and for this dialog it presses
  // Cancel, so focus comes back to Clear through showClear above.

  // Drag the divider to trade width between the conversation and the agents.
  // The width belongs to the person, not the session, so it is remembered
  // per browser. localStorage can throw outright in a private window, hence
  // the guards: a panel that will not open because a preference could not be
  // read would be a poor trade for remembering a width.
  var WIDTH_KEY = "aiui-agents-width";
  // 2026-10-08: the ceiling came down from 640 to 420, which also RESCUES a
  // width already saved above it. restoreWidth puts the stored value through
  // applyWidth, and applyWidth clamps, so a column dragged out to 620 in an
  // earlier session comes back to 420 on the next load without anybody
  // having to clear their storage. The office was reported as cramped for
  // exactly that reason.
  var MIN_AGENTS = 240;
  var MAX_AGENTS = 420;
  var layout = document.querySelector(".agents-layout");
  var grip = document.getElementById("ap-resize");

  function clampWidth(px) {
    return Math.max(MIN_AGENTS, Math.min(MAX_AGENTS, Math.round(px)));
  }

  function applyWidth(px, remember) {
    if (!layout) return;
    var width = clampWidth(px);
    layout.style.setProperty("--agents-width", width + "px");
    if (grip) { grip.setAttribute("aria-valuenow", String(width)); }
    if (!remember) return;
    try { localStorage.setItem(WIDTH_KEY, String(width)); } catch (e) {}
  }

  (function restoreWidth() {
    var saved = null;
    try { saved = localStorage.getItem(WIDTH_KEY); } catch (e) {}
    var px = parseInt(saved, 10);
    if (px > 0) { applyWidth(px, false); }
  })();

  if (grip && layout) {
    grip.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      // Pointer capture, so the drag survives the cursor leaving the handle
      // and crossing the iframe's own edges.
      grip.setPointerCapture(e.pointerId);
      layout.classList.add("ap-dragging");
    });

    grip.addEventListener("pointermove", function (e) {
      if (!layout.classList.contains("ap-dragging")) return;
      // The agents column is the right one, so its width is whatever is left
      // between the pointer and the layout's right edge.
      applyWidth(layout.getBoundingClientRect().right - e.clientX, false);
    });

    function stop(e) {
      if (!layout.classList.contains("ap-dragging")) return;
      layout.classList.remove("ap-dragging");
      try { grip.releasePointerCapture(e.pointerId); } catch (err) {}
      // Written once, at the end, rather than on every pointermove.
      applyWidth(layout.getBoundingClientRect().right - e.clientX, true);
    }
    grip.addEventListener("pointerup", stop);
    grip.addEventListener("pointercancel", stop);

    // A drag handle nobody can reach without a mouse is not a control.
    grip.addEventListener("keydown", function (e) {
      var step = e.shiftKey ? 48 : 16;
      var current = grip.getBoundingClientRect().right;
      var now = layout.getBoundingClientRect().right - current;
      if (e.key === "ArrowLeft") { applyWidth(now + step, true); }
      else if (e.key === "ArrowRight") { applyWidth(now - step, true); }
      else { return; }
      e.preventDefault();
    });

    // Double click resets, because a dragged panel is easy to lose.
    grip.addEventListener("dblclick", function () { applyWidth(340, true); });
  }
})();
