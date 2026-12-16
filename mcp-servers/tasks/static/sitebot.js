/* Website chatbot bubble (2026-12-15, site_chatbot.py).
 *
 * On the owner's site:
 *   <script src="https://HOST/tasks/static/sitebot.js" data-key="sb_..." async></script>
 *
 * Everything lives in a shadow root, so the site's CSS cannot reach it and
 * its CSS cannot reach the site. Answers are built from text nodes only
 * (fill below): **bold** becomes a <b> holding text and "- " lines become
 * bullets, and nothing a model wrote is ever parsed as markup on somebody's
 * website.
 *
 * The owner's preview mounts the same bubble with window.IOSiteBot.mount
 * and its own `ask`, so what they try is what visitors get.
 */
(function () {
  "use strict";

  var CSS =
    ":host{all:initial}" +
    ".b{position:fixed;right:20px;bottom:20px;z-index:2147483000;font:15px/1.45 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;color:#1f2937}" +
    ".b.inline{position:absolute}" +
    ".open{width:56px;height:56px;border-radius:50%;border:0;cursor:pointer;color:#fff;box-shadow:0 6px 20px rgba(0,0,0,.22);display:grid;place-items:center}" +
    ".open:focus-visible,.send:focus-visible,.x:focus-visible,.in:focus-visible{outline:3px solid #111827;outline-offset:2px}" +
    ".open svg{width:26px;height:26px}" +
    ".win{position:absolute;right:0;bottom:70px;width:min(360px,calc(100vw - 40px));height:min(520px,calc(100vh - 120px));background:#fff;border-radius:16px;box-shadow:0 12px 40px rgba(0,0,0,.24);display:none;flex-direction:column;overflow:hidden}" +
    ".b.on .win{display:flex}" +
    ".head{display:flex;align-items:center;gap:8px;padding:12px 14px;color:#fff;font-weight:600}" +
    ".head span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
    ".x{background:none;border:0;color:inherit;font-size:22px;line-height:1;cursor:pointer;padding:0 4px}" +
    ".log{flex:1;overflow-y:auto;padding:12px;display:flex;flex-direction:column;gap:8px;background:#f9fafb}" +
    ".m{max-width:85%;padding:8px 11px;border-radius:12px;white-space:pre-wrap;word-wrap:break-word}" +
    ".m.bot{background:#fff;border:1px solid #e5e7eb;align-self:flex-start}" +
    ".m.me{color:#fff;align-self:flex-end}" +
    ".m.wait{color:#6b7280;font-style:italic}" +
    ".row{display:flex;gap:6px;padding:10px;border-top:1px solid #e5e7eb;background:#fff}" +
    ".in{flex:1;border:1px solid #d1d5db;border-radius:10px;padding:9px 10px;font:inherit;color:inherit;min-width:0}" +
    ".send{border:0;border-radius:10px;padding:0 14px;color:#fff;font:inherit;font-weight:600;cursor:pointer}" +
    ".send[disabled]{opacity:.6;cursor:default}" +
    "@media (prefers-reduced-motion:no-preference){.win{transition:opacity .15s ease}}";

  var ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16v11H8l-4 4z"/></svg>';

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  // A model writes markdown; the bubble shows it as text, not as stars and
  // dashes (2026-12-16, the first live answer was a price list in "**" and
  // "- "). Only bold and bullets, and only ever as text nodes.
  function fill(node, text) {
    String(text).split("\n").forEach(function (line, i) {
      if (i) node.appendChild(document.createTextNode("\n"));
      var bullet = /^\s*[-*]\s+/.exec(line);
      if (bullet) line = "\u2022 " + line.slice(bullet[0].length);
      line = line.replace(/^#{1,6}\s+/, "");
      line.split(/\*\*(.+?)\*\*/).forEach(function (part, j) {
        if (!part) return;
        if (j % 2) { var b = document.createElement("b"); b.textContent = part; node.appendChild(b); }
        else node.appendChild(document.createTextNode(part));
      });
    });
  }

  function mount(opts) {
    // A tag of its own with its style inline: a site's "div { display: none }"
    // or "* { ... }" rule reaches a plain div host, and the page's CSS
    // beats :host. Found by the browser test, 2026-12-15.
    var host = document.createElement("io-sitebot");
    host.setAttribute("style", "all:initial;display:block;position:static");
    (opts.into || document.body).appendChild(host);
    var root = host.attachShadow({ mode: "open" });
    var style = el("style");
    style.textContent = CSS;
    root.appendChild(style);

    var colour = /^#[0-9a-fA-F]{6}$/.test(opts.colour || "") ? opts.colour : "#0e7490";
    var box = el("div", "b" + (opts.inline ? " inline" : ""));
    var open = el("button", "open");
    open.type = "button";
    open.setAttribute("aria-label", "Chat with " + (opts.name || "us"));
    open.setAttribute("aria-expanded", "false");
    open.style.background = colour;
    open.innerHTML = ICON;   // a fixed icon of ours, nothing from the server

    var win = el("div", "win");
    win.setAttribute("role", "dialog");
    win.setAttribute("aria-label", "Chat with " + (opts.name || "us"));
    var head = el("div", "head");
    head.style.background = colour;
    head.appendChild(el("span", "", opts.name || "Chat"));
    var x = el("button", "x", "×");
    x.type = "button";
    x.setAttribute("aria-label", "Close chat");
    head.appendChild(x);
    var log = el("div", "log");
    log.setAttribute("aria-live", "polite");
    var row = el("form", "row");
    var input = el("input", "in");
    input.type = "text";
    input.maxLength = 1000;
    input.placeholder = "Type your question";
    input.setAttribute("aria-label", "Your question");
    var send = el("button", "send", "Send");
    send.type = "submit";
    send.style.background = colour;
    row.appendChild(input);
    row.appendChild(send);
    win.appendChild(head);
    win.appendChild(log);
    win.appendChild(row);
    box.appendChild(win);
    box.appendChild(open);
    root.appendChild(box);

    var store = "iositebot:" + (opts.key || "preview");
    var chat = [];
    try { chat = JSON.parse(sessionStorage.getItem(store) || "[]") || []; } catch (e) { chat = []; }

    function say(role, text) {
      var m = el("div", "m " + (role === "user" ? "me" : "bot"), role === "user" ? text : null);
      if (role !== "user") fill(m, text);
      if (role === "user") m.style.background = colour;
      log.appendChild(m);
      log.scrollTop = log.scrollHeight;
      return m;
    }
    function keep() {
      try { sessionStorage.setItem(store, JSON.stringify(chat.slice(-20))); } catch (e) { /* private mode */ }
    }

    if (opts.greeting) say("assistant", opts.greeting);
    chat.forEach(function (t) { say(t.role, t.content); });

    function toggle(on) {
      box.classList.toggle("on", on);
      open.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) input.focus(); else open.focus();
    }
    open.addEventListener("click", function () { toggle(!box.classList.contains("on")); });
    x.addEventListener("click", function () { toggle(false); });
    win.addEventListener("keydown", function (e) { if (e.key === "Escape") toggle(false); });

    row.addEventListener("submit", function (e) {
      e.preventDefault();
      var q = input.value.trim();
      if (!q || send.disabled) return;
      input.value = "";
      chat.push({ role: "user", content: q });
      say("user", q);
      var wait = say("assistant", "Typing…");
      wait.classList.add("wait");
      send.disabled = true;
      opts.ask(chat.slice(-10)).then(function (a) {
        return a;
      }, function () {
        return "Sorry, I could not answer that just now. Please try again.";
      }).then(function (a) {
        wait.remove();
        chat.push({ role: "assistant", content: a });
        say("assistant", a);
        keep();
        send.disabled = false;
        input.focus();
      });
    });
    if (opts.startOpen) toggle(true);
    return { host: host, open: function () { toggle(true); } };
  }

  function remote(api, key) {
    return function (messages) {
      return fetch(api + "/api/tasks/sitebot/" + encodeURIComponent(key) + "/ask", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: messages })
      }).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
        .then(function (d) { return String((d && d.answer) || ""); });
    };
  }

  window.IOSiteBot = { mount: mount, fill: fill };

  var me = document.currentScript;
  var key = me && me.getAttribute("data-key");
  if (!key) return;
  var api = new URL(me.src).origin;
  function start() {
    fetch(api + "/api/tasks/sitebot/" + encodeURIComponent(key) + "/config")
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (c) {
        if (!c) return;   // off, or not this site: show nothing at all
        mount({ key: key, name: c.name, greeting: c.greeting, colour: c.colour,
                ask: remote(api, key) });
      })
      .catch(function () { /* the site keeps working without it */ });
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
