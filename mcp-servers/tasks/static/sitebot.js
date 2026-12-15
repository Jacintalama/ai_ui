/* Website chatbot bubble (2026-12-15, site_chatbot.py).
 *
 * On the owner's site:
 *   <script src="https://HOST/tasks/static/sitebot.js" data-key="sb_..." async></script>
 *
 * Everything lives in a shadow root, so the site's CSS cannot reach it and
 * its CSS cannot reach the site. Answers are set with textContent only:
 * what a model wrote never becomes markup on somebody's website.
 *
 * The owner's preview mounts the same bubble with window.IOSiteBot.mount
 * and its own `ask`, so what they try is what visitors get.
 *
 * Phase 2 (2026-12-15): a line under the box says the chat is shared with
 * the business, and a small form takes a visitor's name, email or phone and
 * message when they ask to be contacted, when the chatbot is not sure, or
 * when they press "Leave your details". The model never sees the form.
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
    ".note{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;padding:0 12px 9px;font-size:12px;color:#6b7280;background:#fff}" +
    ".link{background:none;border:0;padding:0;font:inherit;font-size:12px;text-decoration:underline;cursor:pointer}" +
    ".offer{align-self:flex-start;border:1px solid currentColor;background:#fff;border-radius:999px;padding:6px 12px;font:inherit;font-size:13px;font-weight:600;cursor:pointer}" +
    ".form{display:none;flex:1;flex-direction:column;gap:6px;padding:12px 14px;overflow-y:auto;background:#fff}" +
    ".b.lead .form{display:flex}.b.lead .log,.b.lead .row,.b.lead .note{display:none}" +
    ".form p{margin:0 0 4px;color:#374151;font-size:13px}" +
    ".form label{font-size:12px;color:#374151;font-weight:600;margin-top:4px}" +
    ".form input,.form textarea{border:1px solid #d1d5db;border-radius:10px;padding:8px 10px;font:inherit;color:inherit;width:100%;box-sizing:border-box}" +
    ".form textarea{resize:vertical;min-height:64px}" +
    ".form .trap{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}" +
    ".form .err{color:#b91c1c;font-size:13px;min-height:18px}" +
    ".form .acts{display:flex;gap:8px;margin-top:6px}" +
    ".form .cancel{background:#fff;border:1px solid #d1d5db;border-radius:10px;padding:8px 14px;font:inherit;cursor:pointer;color:inherit}" +
    ".link:focus-visible,.offer:focus-visible,.form input:focus-visible,.form textarea:focus-visible,.form .cancel:focus-visible{outline:3px solid #111827;outline-offset:2px}" +
    "@media (prefers-reduced-motion:no-preference){.win{transition:opacity .15s ease}}";

  var ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 5h16v11H8l-4 4z"/></svg>';

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function field(form, label, type, name, max) {
    var id = "iosb-" + name + "-" + Math.random().toString(36).slice(2, 8);
    var l = el("label", "", label);
    l.htmlFor = id;
    var i = el(type === "textarea" ? "textarea" : "input");
    if (type !== "textarea") i.type = type;
    i.id = id;
    i.name = name;
    i.maxLength = max;
    form.appendChild(l);
    form.appendChild(i);
    return i;
  }

  function leadForm(who, colour) {
    var f = el("form", "form");
    f.noValidate = true;
    f.setAttribute("aria-label", "Leave your details");
    f.appendChild(el("p", "", "Leave your details and " + who + " can get back to you. " +
      "They are shared only with " + who + "."));
    var name = field(f, "Name", "text", "name", 80);
    name.autocomplete = "name";
    var email = field(f, "Email", "email", "email", 200);
    email.autocomplete = "email";
    var phone = field(f, "Phone", "tel", "phone", 40);
    phone.autocomplete = "tel";
    var msg = field(f, "Message (optional)", "textarea", "message", 1000);
    var trap = el("div", "trap");
    trap.setAttribute("aria-hidden", "true");
    var t = el("input");
    t.type = "text"; t.name = "website"; t.tabIndex = -1; t.autocomplete = "off";
    trap.appendChild(t);
    f.appendChild(trap);
    var err = el("div", "err");
    err.setAttribute("role", "alert");
    f.appendChild(err);
    var acts = el("div", "acts");
    var go = el("button", "send", "Send details");
    go.type = "submit";
    go.style.background = colour;
    var cancel = el("button", "cancel", "Back to chat");
    cancel.type = "button";
    acts.appendChild(go);
    acts.appendChild(cancel);
    f.appendChild(acts);
    return {
      node: f, first: name, cancel: cancel,
      reset: function () { err.textContent = ""; },
      error: function (m) { err.textContent = m; },
      busy: function (on) { go.disabled = on; },
      read: function () {
        return { name: name.value.trim(), email: email.value.trim(), phone: phone.value.trim(),
                 message: msg.value.trim(), website: t.value };
      }
    };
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
    var who = opts.name || "this business";
    var note = el("div", "note");
    note.appendChild(el("span", "", "Your chat is shared with " + who + "."));
    var leave = null;
    if (opts.lead) {
      leave = el("button", "link", "Leave your details");
      leave.type = "button";
      leave.style.color = colour;
      note.appendChild(leave);
    }
    var form = leadForm(who, colour);
    win.appendChild(head);
    win.appendChild(log);
    win.appendChild(row);
    win.appendChild(note);
    win.appendChild(form.node);
    box.appendChild(win);
    box.appendChild(open);
    root.appendChild(box);

    var store = "iositebot:" + (opts.key || "preview");
    var chat = [];
    try { chat = JSON.parse(sessionStorage.getItem(store) || "[]") || []; } catch (e) { chat = []; }
    var sent = false;
    try { sent = sessionStorage.getItem(store + ":lead") === "1"; } catch (e) { sent = false; }

    function say(role, text) {
      var m = el("div", "m " + (role === "user" ? "me" : "bot"), text);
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

    var offered = null;
    function showForm(on) {
      box.classList.toggle("lead", on);
      if (on) { form.reset(); form.first.focus(); } else { input.focus(); }
    }
    function offer() {
      if (!opts.lead || sent || offered) return;
      offered = el("button", "offer", "Leave your details for " + who);
      offered.type = "button";
      offered.style.color = colour;
      offered.addEventListener("click", function () { showForm(true); });
      log.appendChild(offered);
      log.scrollTop = log.scrollHeight;
    }
    if (leave) leave.addEventListener("click", function () { showForm(true); });
    form.cancel.addEventListener("click", function () { showForm(false); });
    form.node.addEventListener("submit", function (e) {
      e.preventDefault();
      var got = form.read();
      if (!got.email && !got.phone) {
        form.error("Leave an email address or a phone number so they can get back to you.");
        return;
      }
      form.busy(true);
      opts.lead(got).then(function (msg) {
        form.busy(false);
        sent = true;
        try { sessionStorage.setItem(store + ":lead", "1"); } catch (e2) { /* private mode */ }
        if (offered) { offered.remove(); offered = null; }
        if (leave) leave.remove();
        leave = null;
        showForm(false);
        say("assistant", String(msg || ("Thanks! " + who + " will get back to you.")));
      }, function (err) {
        form.busy(false);
        form.error(typeof err === "string" ? err : "Sorry, your details could not be sent. Please try again.");
      });
    });
    if (sent && leave) { leave.remove(); leave = null; }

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
        return (a && typeof a === "object") ? a : { answer: String(a == null ? "" : a) };
      }, function () {
        return { answer: "Sorry, I could not answer that just now. Please try again.", offer_contact: true };
      }).then(function (a) {
        wait.remove();
        var words = String(a.answer || "");
        chat.push({ role: "assistant", content: words });
        say("assistant", words);
        keep();
        if (a.offer_contact) offer();
        send.disabled = false;
        input.focus();
      });
    });
    if (opts.startOpen) toggle(true);
    return { host: host, open: function () { toggle(true); } };
  }

  // A random name for this tab's chat, so the owner can read it as one
  // conversation. Kept for the tab only, like the chat itself.
  function chatId(key) {
    var k = "iositebot:" + key + ":id";
    try {
      var have = sessionStorage.getItem(k);
      if (have && /^[A-Za-z0-9_-]{16,64}$/.test(have)) return have;
    } catch (e) { /* private mode */ }
    var bytes = new Uint8Array(16);
    (window.crypto || window.msCrypto).getRandomValues(bytes);
    var id = Array.prototype.map.call(bytes, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
    try { sessionStorage.setItem(k, id); } catch (e) { /* private mode */ }
    return id;
  }

  function remote(api, key) {
    var base = api + "/api/tasks/sitebot/" + encodeURIComponent(key);
    var id = chatId(key);
    function post(path, body) {
      return fetch(base + path, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          return r.ok ? d : Promise.reject(typeof d.detail === "string" ? d.detail : r.status);
        });
      });
    }
    return {
      ask: function (messages) {
        return post("/ask", { messages: messages, chat: id }).then(function (d) {
          return { answer: String((d && d.answer) || ""), offer_contact: !!(d && d.offer_contact) };
        });
      },
      lead: function (details) {
        details.chat = id;
        return post("/lead", details).then(function (d) { return d && d.message; });
      }
    };
  }

  window.IOSiteBot = { mount: mount };

  var me = document.currentScript;
  var key = me && me.getAttribute("data-key");
  if (!key) return;
  var api = new URL(me.src).origin;
  function start() {
    fetch(api + "/api/tasks/sitebot/" + encodeURIComponent(key) + "/config")
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (c) {
        if (!c) return;   // off, or not this site: show nothing at all
        var r = remote(api, key);
        mount({ key: key, name: c.name, greeting: c.greeting, colour: c.colour,
                ask: r.ask, lead: r.lead });
      })
      .catch(function () { /* the site keeps working without it */ });
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
