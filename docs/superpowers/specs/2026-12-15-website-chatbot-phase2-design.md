# Website chatbot, phase 2: visitor chats and leads (2026-12-15, Trello hkEz20AP)

Phase 1 (PR #367, `2026-12-15-website-chatbot-design.md`) put a chatbot made
from a person's site on that site. Phase 2 keeps what visitors leave behind,
for the owner only: their chats, and their contact details when they choose
to leave them.

This follows phase 2 and proposals P5 and P6 of the three-phase plan on
branch `claude/project-thread-fvh3d6`. Ralph has not decided those
proposals; where this build takes one, it is listed under "Defaults taken".

## What a visitor sees
- A line under the box: "Your chat is shared with {business}." It is there
  before they type anything.
- A small "Leave your details" link beside that line, always.
- After an answer, a "Leave your details for {business}" button when:
  the visitor asked to be contacted (their words, `ASKS_CONTACT`), the model
  was not sure (it ends its reply with `[contact]`, taken out before anyone
  sees it), the answer failed, or the day's answers are spent.
- The form: name, email, phone, message. An email or a phone is needed.
  Sent once per tab; after that it is not offered again.

## What the owner sees (site-chatbots.html, under "Visitors")
- **Leads**: when, name, email, phone, message, a link to the chat, Delete,
  Download as CSV. New ones are marked; opening the view marks them seen.
  The list of chatbots shows "N new leads".
- **Chats**: each visitor's chat of the last 30 days, readable as a
  conversation, deletable.
- **Answers per day**: the last 30 days, the preview included.

## How the owner hears of a lead
- The count on the page.
- `sitebot.lead` in Events out (name, email, phone, message, the chatbot,
  the chat id).
- A post to the owner's Discord schedules thread where they have one,
  through the same `scheduler._deliver_result` the automations use.
- No email: the platform has no mail sender of its own (P6).

## Safety
- **The form, not the model, collects contact details.** The prompt tells
  the model never to ask for them, and they never enter a prompt, the
  facts or anybody's memory.
- **A kept chat is what the server answered.** The bubble sends the last
  10 turns for context, as in phase 1, but the server stores only the newest
  question and the answer it gave, appended. A visitor cannot make the
  owner's page show the chatbot promising something it never said.
- **Owner only.** Every read, delete and "seen" joins the chatbot row on
  `user_email`; another person's ids read as nothing. The owner routes call
  `bots.get` first and answer 404 for a chatbot that is not theirs.
- **The form is locked like the chat**: the chatbot must be on, and the
  browser's Origin one of its domains. A script can fake Origin, so a flood
  is bounded by 50 leads per chatbot per day and a hidden field a form-
  filling bot fills (it is thanked and nothing is kept).
- **Nothing the visitor typed is obeyed downstream.** The CSV prefixes a
  cell that starts with `=`, `+`, `-` or `@` (a phone number made only of
  digits and punctuation stays as typed). The Discord post cannot ping
  `@everyone`, `@here`, a person or a role. The page and the bubble set
  every visitor string as text.
- **Retention.** Chats are deleted 30 days after their last message
  (`cleanup_loop`, hourly); a lead keeps its own message and loses only the
  link. Leads stay until the owner deletes them. Deleting a chatbot deletes
  its chats, leads and counts (`ON DELETE CASCADE`). The bubble keeps the
  chat and its random name for the browser tab only, as in phase 1.
- **Not kept**: the preview and the webhook keep no chats (the owner and the
  owner's own server are not visitors), and a question that got no answer
  (resting, empty) is not kept.

## Defaults taken (Ralph to confirm)
1. Chats kept 30 days for every chat, even one that led to a lead (P5).
2. Leads kept until the owner deletes them (P5).
3. "Leave your details" is always available as a small link, not only when
   offered. The plan offered it only in the two moments; a visitor who
   simply wants a call back should not have to ask the bot first.
4. 50 leads per chatbot per day, 50 kept questions per chat (later ones are
   answered, not kept).
5. Answers per day counts the owner's preview too, because the preview still
   spends the same daily cap (P4 is not built).
6. The contact details are stored as plain text in the tasks database, like
   the rest of the owner's data, not encrypted per row.

## Tables (migration 086)
`tasks.site_chatbot_chat` (bot, the tab's token, messages, turns),
`tasks.site_chatbot_lead` (bot, chat or null, name, email, phone, message,
seen_at), `tasks.site_chatbot_day` (bot, day, answers). The day count is
added in the same statement that spends the cap, so it cannot drift.

## Not in this phase
P3 (a limit per visitor) and P4 (a limit per owner), which phase 1 still
waits on; the bubble's look (P7); making one from the main chat; an agent
reading the leads (phase 3).
