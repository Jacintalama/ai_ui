# Website chatbot: saved webhooks, tool actions, an easier Advanced tab

2026-12-17. Builds on `2026-12-16-agent-on-website-design.md` (actions) and
PR #380 (the Edit agent | Advanced tabs).

## Why

The owner, on the Advanced tab: "kinda not user friendly... make it easy to
understand, easy to add. They can add multiple webhooks, name and rename them,
and in an action they can use a tool or a specific instruction, or connect
another webhook to trigger it."

Today a chatbot has actions of three kinds (show a list, take a lead, send
the visitor's form to ONE https address typed into that action). Adding or
changing one opens `site-chatbots.html` in a frame over the page, which is a
second screen with its own layout. There is no way to reuse a webhook, give
it a name, or have an action do anything in the owner's connected apps.

## Decided with the owner

- **Webhooks are a saved, outgoing list** on the chatbot: add, name, rename,
  test, delete. Any action picks one from a dropdown.
- **An action can use ONE tool** the owner picks, fixed to that action.
- **The tool's fields are filled from the owner's instruction** (approach A):
  one model call reads the instruction and the visitor's form and fills the
  tool's arguments; fields the owner fixed always win.

## Goals

1. The Advanced tab reads top to bottom as three plain sections: Your
   website, What it does for visitors, Webhooks. Each has its own "+ Add".
2. Adding or editing an action happens inline in the tab, in four short
   steps (name, when, what it does, extras). No frame over the page.
3. Webhooks: many per chatbot, each named and renamable, with Test and
   "used by N actions".
4. A new action kind, **Use one of my apps**: app + tool + instruction +
   fixed fields.
5. Every action may also **trigger a webhook** after it runs, and may carry
   **a specific instruction** for how the agent replies when it fires.

## Non-goals

- Incoming webhooks beyond the one existing address (it stays, under
  "For developers").
- Read tools in an action. A visitor must never see the owner's data, and a
  read whose result is hidden does nothing.
- Chained actions, conditions, or schedules. That is Automations' job.
- Changing New agent, the agent card line, or `site-chatbots.html` for its
  own other tabs (Setup, Chats, Leads stay as they are).

## Anti-goals (a failure even if it works)

- A visitor reaching any tool, any data, or any instruction other than what
  the owner set on that one action.
- A tool action's result, error text or vendor reply shown to the visitor.
- An existing webhook action that stops sending after the migration.

## Constraints

- **A visitor is a stranger** (CLAUDE.md, Website chatbots). The model still
  never runs anything: it marks `[action:N]`, the visitor fills the form, and
  the server does the rest.
- Tool runs go through `mytools._call(app, tool, owner_email, args)`, the
  same path the chat and `/tools/run` use, so the vendor credential never
  leaves AIUI and the host checks are the same.
- Only tools where `mytools._writes(tool)` is true, from
  `mytools.PROVIDER_TOOLS` apps the owner has connected, minus `n8n` and
  `link_aiui` (as `routes_tool_run.NEVER_APPS`).
- Daily caps: 20 tool runs per action, and webhook sends stay at
  `SENDS_PER_DAY` (50), now counted per saved webhook.
- Migrations are idempotent (db.py re-runs them on startup). The next number
  is 093.
- Agents page rules: the five font sizes, the page's own focus ring, `[hidden]`
  wins, the card stays short.

## Approaches considered (for filling the tool's fields)

- **A. From the owner's instruction (picked).** One model call, given only
  that tool's argument list, the instruction and the visitor's form as data,
  returns the arguments as JSON. Fixed fields overwrite whatever it returned.
  Easiest for a non-technical owner, and it handles free text well.
- **B. By hand.** A box per field, a fixed value or "from the visitor's
  name/email/message". Exact, but a form builder; most owners will not know
  what each field of a Trello card needs.
- **C. No tools, webhooks only.** Safest, but sends every owner to n8n for
  something one click could do.

## Design

### Data (migration 093)

```sql
CREATE TABLE IF NOT EXISTS tasks.site_chatbot_webhook (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  bot_id UUID NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
  name TEXT NOT NULL, url TEXT NOT NULL, secret TEXT NOT NULL,
  sent_day DATE, sent INT NOT NULL DEFAULT 0,
  created_at, updated_at);
ALTER TABLE tasks.site_chatbot_action
  ADD COLUMN IF NOT EXISTS webhook_id UUID REFERENCES tasks.site_chatbot_webhook (id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS instruction TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS tool_app TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS tool_name TEXT NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS tool_fixed JSONB NOT NULL DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS ran_day DATE,
  ADD COLUMN IF NOT EXISTS ran INT NOT NULL DEFAULT 0;
-- kind may now also be 'tool' (drop and re-add the CHECK by name).
```

**Moving existing webhook actions:** for each `kind='webhook'` action with a
`url` and no `webhook_id`, insert a saved webhook (name = the action's name,
same url, same secret so the owner's signature check keeps passing) and set
`webhook_id`. Guarded by `webhook_id IS NULL`, so a re-run does nothing.
`url` stays in place, unused, for one release.

### Behaviour

- **kind `webhook`** ("Send to a webhook"): the visitor's form is POSTed to
  the action's saved webhook, as today (signed with that webhook's secret,
  `message` in the answer shown to the visitor).
- **kind `tool`** ("Use one of my apps"): the visitor's form, then one model
  call → arguments, fixed fields applied, `mytools._call` as the owner. The
  visitor sees "Done, thanks. We'll be in touch." on success and "That
  didn't go through. Please leave your details instead." on failure, never
  the vendor's words. The lead is kept as for any form when the chatbot keeps
  leads.
- **"Also trigger webhook"** on any kind (`webhook_id` on list, lead or
  tool): after the action runs, POST `{action, visitor form or question,
  page, at}` to that webhook. Fire and forget for list; after the form for
  lead and tool.
- **Instruction** on any kind: added to the answer prompt as "When you use
  <name>: <instruction>". For a tool action the same text also drives the
  argument fill.
- **Try it** in the editor: runs the fill on a sample form and shows the
  arguments that WOULD be sent. It does not run the tool.

### Routes (owner, all scoped by `user_email`)

- `GET/POST /sitebots/{bid}/webhooks`, `PATCH/DELETE .../webhooks/{wid}`
  (rename, change address), `POST .../webhooks/{wid}/test`. A delete answers
  with how many actions used it; the page asks first.
- Actions keep their routes and take the new fields.
- `GET /sitebots/{bid}/action-tools`: the owner's connected apps and their
  write tools, with each tool's argument names and descriptions.
- `POST /sitebots/{bid}/actions/{aid}/try-fill`: the arguments a sample would
  produce.

### The Advanced tab

```
① Your website      basecamp.com   ● Live           [Settings]
   Paste this before </body> on your site          [Copy code]

② What it does for visitors                         [+ Add action]
   Plans and prices   Shows a list                      [Edit] [⋯]
   Book a demo        Adds a Trello card → Orders       [Edit] [⋯]

③ Webhooks                                          [+ Add webhook]
   Orders (n8n)   hooks.n8n.cloud/…  used by 1   [Rename] [Test] [⋯]
   For developers: the address your code calls to ask this chatbot [Copy]
```

The action editor replaces the list while open: Name, "When should it
happen?", four choice cards for what it does (Show a list / Take their
details / Use one of my apps / Send to a webhook), the choice's own fields,
then "Reply instruction (optional)" and "Also trigger webhook (optional)".
Save and Cancel at the bottom. An app with nothing connected says so with a
Connect link instead of an empty dropdown.

## Stages (each merged and deployed on its own)

1. Migration 093, saved webhooks with their routes, the move of existing
   webhook actions, and the Webhooks section of the tab.
2. The inline action editor (existing kinds, instruction, also-trigger).
3. The tool kind: catalogue route, fill, run, caps, Try it.

## Left to the builder

Wording of hints, exact card layout, the order of tools in the dropdown,
and the model used for the fill (the chatbot's own model call path,
`site_chatbot._complete` with the owner's token).
