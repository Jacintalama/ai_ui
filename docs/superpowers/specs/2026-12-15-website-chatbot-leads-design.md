# Website chatbot, phase 2: visitor chats and leads (2026-12-15, Trello hkEz20AP)

Phase 1 is PR #367 (`site_chatbot.py`, design
`2026-12-15-website-chatbot-design.md`). The three-phase plan with proposals
P1 to P7 is on branch `claude/project-thread-fvh3d6`, not merged; this
phase follows its phase 2 and its P5 and P6, taking each proposal's
recommendation as the default and saying so below.

## Why
A chatbot that answers and forgets helps the visitor but not the owner. The
owner wants to know what people ask, what the facts miss, and above all who
wants to hear back from them.

## What a visitor sees
- A line under the box: "This chat is shared with {business}." (P5), so they
  are told before they type anything of their own. Shown only while the
  owner keeps chats.
- When the chatbot is not sure, or the visitor asks to be called, emailed or
  sent a quote, a card under the answer: "Want {business} to get back to
  you?" with **Leave your details**. The same form is behind a link under the
  box at any time, and still works when the day's answers are spent (it
  needs no model).
- The form: name, email, phone, message (filled with their last question).
  A name and an email or phone are required. "Only {business} sees what you
  send here." After sending, a thanks in the chat, and the form is not
  offered again in that tab.

## What the owner gets
- **Leads** tab with a count of new ones (also on the list of chatbots):
  name, email and phone as links, message, the page they were on, when, and
  Read the chat, Mark as contacted, Delete. New or All. **Download CSV**.
- **Chats** tab: answers, chats, leads and "not sure" for 30 days with a
  bar chart; **Questions it was not sure of**, each with **Answer it**, which
  puts `Q: ... A: ` into the facts for them to finish and save; every kept
  chat, readable, deletable one at a time or all at once.
- Two switches in Setup, both on by default: let visitors leave their
  details; keep visitors' chats for 30 days.
- Told of a new lead: the count on the page, the `sitebot.lead` event on
  their Events out hooks (with the details, since the hook is their own URL),
  and a line in their Discord thread where they have one (P6).

## Decided here (P5 and P6 defaults)
- **The form, never the model, takes contact details.** The model is told
  never to ask for them or repeat them, and it marks a reply `[unsure]` or
  `[contact]`, which is cut before anyone sees it and only decides whether
  the card is offered. A regex on the visitor's words catches "call me" if
  the model forgets. A wrong mark costs a card, nothing else.
- **Chats kept 30 days** (`SITEBOT_CHAT_DAYS`), then deleted by an hourly
  sweep. **Leads kept until the owner deletes them**; a lead outlives its
  chat, whose link then goes empty.
- **What is kept is what the server answered.** A visitor's browser sends
  its whole chat each time; only the newest question and the reply the
  server gave are appended, so a script cannot write fake turns into the
  owner's copy. At most 60 messages per chat.
- **A chat is a random id per browser tab**, made in the bubble. It names
  nobody. The page address is kept without its query or fragment, and only
  when it is on one of the chatbot's own sites.
- **The Discord line carries no details**, only that there is a lead and
  where to see it: a Discord thread can be read by others in that server.
- **Email waits**, as P6 says: the platform has no sender of its own.
- **Not kept**: the owner's preview (its form is checked and answered, never
  stored) and webhook calls.

## Safety
- Only the owner of that chatbot reads or changes its chats and leads:
  every query joins `site_chatbot` on `user_email`, and a bad id reads as
  nothing. Everything cascades when the chatbot is deleted.
- Visitors' words are shown as text on the owner's page and in the bubble,
  never markup. CSV cells that start with `= + - @` are quoted so a
  spreadsheet cannot run them.
- Spam: a hidden field (a post that fills it is thanked and kept nowhere),
  50 leads a chatbot a day (`SITEBOT_LEADS_PER_DAY`), the same email or phone
  within a day is one lead, and the lead route has the same domain lock as
  the chat. Chats are written only when an answer was given, so the daily
  answer cap bounds them.
- Nothing about a lead can lose it or hold up the visitor: the owner's
  notices run in the background, after the lead is kept.

## Not in this phase
Phase 1's open items (P3 a per-visitor limit, P4 a per-owner cap) and
phase 3 (look options, the main chat tool, a menu entry, the weekly re-read,
agents reading leads).

## Deliverables
- [x] Migration 086 (`site_chatbot_chat`, `site_chatbot_lead`,
      `site_chatbot_day`, two switches on `site_chatbot`), rollback.
- [x] `site_leads.py`, the routes, the bubble's form, the owner page's
      Leads and Chats tabs, `sitebot.lead` in `events_out`, the sweep.
- [x] Unit tests, a database-tier test, browser tests.
- [ ] Deploy, then a live test on a real site: an unsure question (the card
      shows), leave a lead (it shows on the page, in the event and in
      Discord), read the chat, download the CSV, and check the sweep in
      the logs.
