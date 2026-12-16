# Agents on your own website, with actions (2026-12-16)

## Why

A person makes an agent, gives it a webhook and an embed line, and puts the
agent's chat on their own website. What the agent can DO for a visitor is
set up by the person as actions: "give me the list of services" shows the
real list the owner entered, "I want a quote" takes the visitor's details as
a lead, and so on. Many kinds of action, each one configured by the owner.

## Decided

- It lives on the agent. Every agent gets a **Website** section: the site it
  answers for, the embed line, the webhook, and its **actions**. The agent
  creation form stays as it is.
- The visitor talks to the agent: its instructions and model, plus the
  facts read from the site.
- The model picks an action from what the visitor asks (each action is one
  tool it can call, described by the owner's own "use this when" line). Only
  the owner's actions are offered, never the agent's other tools, so a
  visitor can never reach the owner's inbox, files or apps.
- Limits from #372 still apply: 20 answers per visitor per hour and the
  daily cap.

## The actions (first set)

| Action | The owner sets | What the visitor gets |
|---|---|---|
| Show a list | a name, "use this when", and the data (rows typed or pasted, e.g. services and prices) | the real rows, never made up |
| Take a lead | a name and "use this when" | the lead form in the chat; the lead lands in the owner's leads, and `sitebot.lead` goes out |
| Send to my webhook | an https address and "use this when" (the form asks name, email or phone, message) | the details are POSTed (signed, like Events out) and the reply's `message` is shown if it has one |

Later actions slot into the same table (book a time, check an order).
"Answer from a document" was left out: agents learning from documents is
Jacint's work on agent knowledge, and the site's facts cover the chatbot.

## Approaches

1. **Actions named by a mark, run by our code** (picked, as built). The
   model gets the agent's instructions, the facts and a numbered line per
   action, and ends a reply with `[action:N]`, the same way it already marks
   `[unsure]`. `site_chatbot.reply` then shows the list's rows or tells the
   bubble to open the form. No tool calling, which the free models do
   unreliably; every action does only what its row says.
2. Run the agent's full turn with its connected tools behind approvals.
   Rejected for now: a stranger would steer real tools, and reads of the
   owner's data cannot be held for approval.
3. Facts only plus the instructions. Rejected: no actions.

## How

- Migration 092: `tasks.site_chatbot_action` (bot_id, kind, name, use_when,
  rows, url, secret, position, enabled), at most 12 per chatbot; and
  `site_chatbot.as_agent` (default true; used only when an agent is set).
- `site_actions.py`: the kinds, their checks (webhook https only, address
  through `callback_problem` on save and before every send, no redirects),
  the numbered lines the model sees (names and "use when" only, never rows
  or addresses), reading the mark, and sending a webhook form, signed with
  the action's own secret, 50 sends a day.
- `site_chatbot.reply()`: after the limits, one completion; a list mark
  appends the owner's rows as typed, a lead mark offers the form, a webhook
  mark returns the action's id and name so the bubble opens its form.
- Office card **Website** section: no website yet → a site-address box that
  reads the site and makes the chatbot for this agent; then the embed line,
  the webhook, and the actions (add, edit, switch off, delete). The Website
  chatbots page gets the same actions list.

## Left to the build

Exact wording; the 12-action cap; how many list rows are shown at once.
