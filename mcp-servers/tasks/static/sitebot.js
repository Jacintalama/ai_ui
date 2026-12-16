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
 * and its own `ask` and `lead`, so what they try is what visitors get.
 *
 * Phase 2 (site_leads.py): the bubble makes a random id for this browser
 * tab, so the owner can read the chat as one; a line under the box says
 * the chat is shared with the business; and a small form takes a visitor's
 * name and an email or phone. The form, never the model, takes those, and
 * it is offered when the chatbot was not sure or the visitor asked to be
 * contacted, and from a link under the box at any time.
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
    ".foot{display:flex;align-items:center;gap:8px;padding:0 12px 9px;background:#fff;font-size:12px;color:#6b7280}" +
    ".foot:empty{display:none}" +
    ".foot .note{flex:1;min-width:0}" +
    ".link{background:none;border:0;padding:2px 0;font:inherit;font-size:12px;font-weight:600;cursor:pointer;text-decoration:underline;text-underline-offset:2px;margin-left:auto;white-space:nowrap}" +
    ".offer{align-self:flex-start;max-width:85%;display:flex;flex-direction:column;gap:8px;padding:10px 11px;border-radius:12px;background:#fff;border:1px dashed #d1d5db}" +
    ".offer .send{padding:7px 12px;align-self:flex-start}" +
    ".lead{display:none;flex:1;flex-direction:column;gap:9px;padding:14px;overflow-y:auto;background:#f9fafb}" +
    ".b.form .lead{display:flex}" +
    ".b.form .log,.b.form .row,.b.form .foot{display:none}" +
    ".lead .lt{font-weight:600}" +
    ".lead label{display:flex;flex-direction:column;gap:3px;font-size:13px;color:#374151}" +
    ".lead .in{flex:none;background:#fff}" +
    ".lead textarea.in{resize:vertical;min-height:64px}" +
    ".lead .hp{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}" +
    ".lead .err{color:#b91c1c;font-size:13px;min-height:1em}" +
    ".lead .fr{display:flex;gap:8px;justify-content:flex-end}" +
    ".lead .back{background:#fff;border:1px solid #d1d5db;border-radius:10px;padding:9px 12px;font:inherit;color:inherit;cursor:pointer}" +
    ".lead .send{padding:9px 14px}" +
    ".lead .fine{font-size:12px;color:#6b7280}" +
    ".link:focus-visible,.lead .back:focus-visible,.offer .send:focus-visible{outline:3px solid #111827;outline-offset:2px}" +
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
    var chatId = tabId(store);
    var leadSent = false;
    try { leadSent = sessionStorage.getItem(store + ":lead") === "1"; } catch (e) { /* private mode */ }
    var who = opts.name || "this business";

    // The line under the box, and the way to the form at any time.
    var foot = el("div", "foot");
    if (opts.notice) foot.appendChild(el("span", "note", opts.notice));
    var details = null;
    if (opts.leads && opts.lead) {
      details = el("button", "link", "Leave your details");
      details.type = "button";
      details.style.color = colour;
      foot.appendChild(details);
    }
    win.appendChild(foot);

    // The form. Only its own fields are sent; the model never sees them.
    var form = el("form", "lead");
    form.noValidate = true;
    form.setAttribute("aria-label", "Leave your details");
    var formTitle = el("p", "lt", "Leave your details and " + who + " will get back to you.");
    form.appendChild(formTitle);
    // A webhook action of the owner's borrows this same form: its name on
    // top, and what is typed goes to that action instead of the leads.
    var acting = null;
    function field(label, tag, type, max, auto) {
      var l = el("label", "", label);
      var f = el(tag, "in");
      if (type) f.type = type;
      f.maxLength = max;
      if (auto) f.setAttribute("autocomplete", auto);
      l.appendChild(f);
      form.appendChild(l);
      return f;
    }
    var fName = field("Name", "input", "text", 100, "name");
    var fEmail = field("Email", "input", "email", 254, "email");
    var fPhone = field("Phone", "input", "tel", 30, "tel");
    var fNote = field("Message (optional)", "textarea", null, 1000, "off");
    fNote.rows = 3;
    // People never see this one; form-filling scripts fill it.
    var hp = el("div", "hp");
    hp.setAttribute("aria-hidden", "true");
    var hpIn = el("input");
    hpIn.type = "text"; hpIn.tabIndex = -1; hpIn.setAttribute("autocomplete", "off");
    hpIn.setAttribute("aria-label", "Leave this empty");
    hp.appendChild(hpIn);
    form.appendChild(hp);
    var err = el("p", "err");
    err.setAttribute("role", "alert");
    form.appendChild(err);
    var fr = el("div", "fr");
    var back = el("button", "back", "Back to chat");
    back.type = "button";
    var post = el("button", "send", "Send");
    post.type = "submit";
    post.style.background = colour;
    fr.appendChild(back);
    fr.appendChild(post);
    form.appendChild(fr);
    form.appendChild(el("p", "fine", "Only " + who + " sees what you send here."));
    win.insertBefore(form, row);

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

    function showForm(on, action) {
      if (on) {
        acting = action || null;
        formTitle.textContent = acting ? acting.name + ": leave your details"
          : "Leave your details and " + who + " will get back to you.";
        form.setAttribute("aria-label", acting ? acting.name : "Leave your details");
      }
      box.classList.toggle("form", on);
      err.textContent = "";
      if (on) {
        var last = chat.filter(function (t) { return t.role === "user"; }).pop();
        if (last && !fNote.value) fNote.value = last.content.slice(0, 1000);
        fName.focus();
      } else {
        input.focus();
        log.scrollTop = log.scrollHeight;
      }
    }
    function offer() {
      if (!opts.leads || !opts.lead || leadSent) return;
      var old = log.querySelector(".offer");
      if (old) old.remove();
      var o = el("div", "offer");
      o.appendChild(el("span", "", "Want " + who + " to get back to you?"));
      var b = el("button", "send", "Leave your details");
      b.type = "button";
      b.style.background = colour;
      b.addEventListener("click", function () { showForm(true); });
      o.appendChild(b);
      log.appendChild(o);
      log.scrollTop = log.scrollHeight;
    }
    function offerAction(action) {
      if (!opts.act || !action || !action.id) return;
      var old = log.querySelector(".offer");
      if (old) old.remove();
      var o = el("div", "offer");
      var b = el("button", "send", String(action.name || "Continue").slice(0, 60));
      b.type = "button";
      b.style.background = colour;
      b.addEventListener("click", function () { showForm(true, action); });
      o.appendChild(b);
      log.appendChild(o);
      log.scrollTop = log.scrollHeight;
    }
    if (details) details.addEventListener("click", function () { showForm(true); });
    back.addEventListener("click", function () { showForm(false); });

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      if (post.disabled) return;
      var data = { name: fName.value.trim(), email: fEmail.value.trim(), phone: fPhone.value.trim(),
                   message: fNote.value.trim(), company_site: hpIn.value, chat: chatId };
      if (!data.name) { err.textContent = "Please add your name."; fName.focus(); return; }
      if (!data.email && !data.phone) {
        err.textContent = "Please add an email or a phone number so they can reach you.";
        fEmail.focus();
        return;
      }
      err.textContent = "";
      post.disabled = true;
      post.textContent = "Sending…";
      var action = acting;
      Promise.resolve().then(function () {
        return action ? opts.act(action.id, data) : opts.lead(data);
      }).then(function (d) {
        if (!action) {
          leadSent = true;
          try { sessionStorage.setItem(store + ":lead", "1"); } catch (x) { /* private mode */ }
          if (details) details.remove();
        }
        var o = log.querySelector(".offer");
        if (o) o.remove();
        [fName, fEmail, fPhone, fNote].forEach(function (f) { f.value = ""; });
        showForm(false);
        say("assistant", String((d && d.thanks) || ("Thanks! " + who + " will get back to you.")));
        return true;
      }, function (x) {
        err.textContent = (x && x.message) || "Sorry, that did not send. Please try again.";
        return false;
      }).then(function (ok) {
        post.disabled = false;
        post.textContent = "Send";
        // A disabled button drops focus to the page; put it back in the form.
        if (!ok) post.focus();
      });
    });

    function toggle(on) {
      box.classList.toggle("on", on);
      open.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) (box.classList.contains("form") ? fName : input).focus(); else open.focus();
    }
    open.addEventListener("click", function () { toggle(!box.classList.contains("on")); });
    x.addEventListener("click", function () { toggle(false); });
    win.addEventListener("keydown", function (e) {
      if (e.key !== "Escape") return;
      if (box.classList.contains("form")) showForm(false); else toggle(false);
    });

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
      Promise.resolve().then(function () {
        return opts.ask(chat.slice(-10), { chat: chatId });
      }).then(function (a) {
        return typeof a === "string" ? { answer: a } : (a || {});
      }, function () {
        return { answer: "Sorry, I could not answer that just now. Please try again.", offer_contact: true };
      }).then(function (a) {
        wait.remove();
        var text = String(a.answer || "Sorry, I could not answer that just now. Please try again.");
        chat.push({ role: "assistant", content: text });
        say("assistant", text);
        keep();
        if (a.action) offerAction(a.action);
        else if (a.offer_contact) offer();
        send.disabled = false;
        input.focus();
      });
    });
    if (opts.startOpen) toggle(true);
    return { host: host, open: function () { toggle(true); } };
  }

  // One random id per browser tab and chatbot: it names nobody, and it lets
  // the owner read this tab's questions as one chat.
  function tabId(store) {
    var id = "";
    try { id = sessionStorage.getItem(store + ":id") || ""; } catch (e) { /* private mode */ }
    if (/^[A-Za-z0-9_-]{16,64}$/.test(id)) return id;
    var bytes = new Uint8Array(18);
    if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
    else for (var i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    id = btoa(String.fromCharCode.apply(null, bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    try { sessionStorage.setItem(store + ":id", id); } catch (e) { /* private mode */ }
    return id;
  }

  // Where the visitor is, without the query or fragment, which can carry tokens.
  function here() { return location.origin + location.pathname; }

  function remote(api, key) {
    return function (messages, ctx) {
      return fetch(api + "/api/tasks/sitebot/" + encodeURIComponent(key) + "/ask", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ messages: messages, chat: (ctx && ctx.chat) || "", page: here() })
      }).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
        .then(function (d) {
          var act = d && d.action && typeof d.action.id === "string"
            ? { id: d.action.id, name: String(d.action.name || "") } : null;
          return { answer: String((d && d.answer) || ""), offer_contact: !!(d && d.offer_contact),
                   action: act };
        });
    };
  }

  function remoteLead(api, key) {
    return function (data, aid) {
      var body = {};
      for (var k in data) if (Object.prototype.hasOwnProperty.call(data, k)) body[k] = data[k];
      body.page = here();
      var where = aid ? "/action/" + encodeURIComponent(aid) : "/lead";
      return fetch(api + "/api/tasks/sitebot/" + encodeURIComponent(key) + where, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (r.ok) return d;
          throw new Error(r.status === 400 && typeof d.detail === "string" ? d.detail
            : "Sorry, that did not send. Please try again.");
        });
      });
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
                notice: c.notice || "", leads: !!c.leads,
                ask: remote(api, key), lead: remoteLead(api, key),
                act: function (aid, data) { return remoteLead(api, key)(data, aid); } });
      })
      .catch(function () { /* the site keeps working without it */ });
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
