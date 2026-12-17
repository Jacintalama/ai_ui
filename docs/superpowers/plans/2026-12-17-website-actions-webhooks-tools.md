# Website chatbot: saved webhooks, tool actions, easier Advanced tab. Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Saved, named outgoing webhooks per website chatbot; an inline action editor with a reply instruction and "also trigger webhook"; a new action kind that runs one owner-picked write tool, filled from the owner's instruction.

**Architecture:** A new table `tasks.site_chatbot_webhook` and module `site_webhooks.py`; `site_actions` reads an action's target through a LEFT JOIN on it, so `send()` keeps its shape. The tool kind lives in its own module `site_action_tool.py` (fill + run, pure parts separated from I/O). The page work stays in `static/agents.html`, in the Advanced tab from #380.

**Tech Stack:** FastAPI, SQLAlchemy text SQL via `site_chatbot._run`, httpx, vanilla JS, pytest + Playwright.

**Spec:** `docs/superpowers/specs/2026-12-17-website-actions-webhooks-tools-design.md`

## Global Constraints

- A visitor reaches only what the owner set on that one action; the model never runs anything.
- Webhook addresses: https only, `site_actions.check_url` (callback_problem) on save and on send, no redirects.
- Webhook sends: `SENDS_PER_DAY` = 50 per action per day (kept per action in stage 1; the cap moving to the saved webhook is dropped as YAGNI: an action is still the thing a visitor triggers).
- Tool runs: 20 per action per day (`TOOL_RUNS_PER_DAY = 20`), write tools only (`mytools._writes`), apps in `mytools.PROVIDER_TOOLS` minus `routes_tool_run.NEVER_APPS`.
- Visitor copy on a tool run: success "Done, thanks. We'll be in touch."; failure "That didn't go through. Please leave your details instead." Never vendor text.
- Every owner query joins `tasks.site_chatbot` on `user_email`.
- Migration 093, idempotent (re-run on every startup).
- Agents page: font sizes only 12/13/14/16/20px; no custom focus-visible rules; `[hidden]` wins; New agent unchanged.
- Copy is plain, first person for the owner, no em or en dashes.

## Review Focus

1. Re-running migration 093 must not duplicate saved webhooks (the move is guarded by `webhook_id IS NULL`). Test: `test_093_moves_each_webhook_action_once` (Task 1).
2. Deleting a saved webhook that a "Send to a webhook" action uses must not leave that action silently posting to its old `url`. It switches those actions off. Test: `test_deleting_a_used_webhook_switches_its_send_actions_off` (Task 2).
3. Another owner's webhook id passed in an action body is refused. Test: `test_an_action_cannot_point_at_someone_elses_webhook` (Task 3).
4. Renaming a webhook while the page shows an old list: PATCH by id, list re-read after every change. Test: `test_rename_shows_the_new_name_without_a_reload` (Task 5).
5. Prompt injection in the visitor's message trying to change a fixed field. Fixed fields overwrite the fill. Test: `test_fixed_fields_win_over_the_fill` (Task 8).

---

## Stage 1: saved webhooks

### Task 1: Migration 093

**Files:**
- Create: `mcp-servers/tasks/migrations/093_site_chatbot_webhooks.sql`
- Test: `mcp-servers/tasks/tests/test_site_webhooks_db.py` (DB tier, runs in the container)

**Interfaces:**
- Produces: table `tasks.site_chatbot_webhook(id, bot_id, name, url, secret, created_at, updated_at)`; columns on `tasks.site_chatbot_action`: `webhook_id UUID NULL REFERENCES ... ON DELETE SET NULL`, `instruction TEXT ''`, `tool_app TEXT ''`, `tool_name TEXT ''`, `tool_fixed JSONB '{}'`, `ran_day DATE`, `ran INT 0`; kind CHECK allows `'tool'`.

- [ ] Step 1: write `test_093_moves_each_webhook_action_once`: insert a bot + a webhook action with url/secret, run the migration file twice, assert exactly one `site_chatbot_webhook` row with that url, secret and name = the action's name, and the action's `webhook_id` points at it. Clean up only the rows made (unique test slug).
- [ ] Step 2: run in container, expect FAIL (table missing).
- [ ] Step 3: write the SQL. The CHECK: `ALTER TABLE ... DROP CONSTRAINT IF EXISTS site_chatbot_action_kind_check; ADD CONSTRAINT site_chatbot_action_kind_check CHECK (kind IN ('list','lead','webhook','tool'))`. The move: a `WITH moved AS (INSERT ... SELECT ... WHERE a.kind='webhook' AND a.url <> '' AND a.webhook_id IS NULL RETURNING id, bot_id, url, name)` then `UPDATE ... SET webhook_id` by (bot_id, url, name). Index on `(bot_id)`.
- [ ] Step 4: run in container, PASS.
- [ ] Step 5: commit.

### Task 2: `site_webhooks.py`

**Files:**
- Create: `mcp-servers/tasks/site_webhooks.py`
- Test: `mcp-servers/tasks/tests/test_site_webhooks.py` (pure + `_run` monkeypatched), DB cases in `test_site_webhooks_db.py`

**Interfaces:**
- Consumes: `site_chatbot._run`, `site_actions.check_url`, `site_actions.sign`, `site_actions._post`.
- Produces:
  - `MAX_WEBHOOKS = 20`, `MAX_NAME = 60`
  - `clean(body: dict, *, partial: bool = False) -> dict` with `name`, `url`. Raises `site_actions.Invalid`.
  - `async list_for(email, bid) -> list[dict]` with `{id, name, url, secret, used_by}`
  - `async add(email, bid, body) -> dict`
  - `async update(email, bid, wid, body) -> dict` (rename and/or new url)
  - `async delete(email, bid, wid) -> int`, the number of actions that used it. Their `kind='webhook'` actions get `enabled=false`.
  - `async test(email, bid, wid) -> str`, a sentence: "Sent. Your server answered 200." / the refusal.
  - `async owned(email, bid, wid) -> bool`

- [ ] Step 1: tests `test_a_webhook_needs_a_name_and_an_https_address`, `test_a_long_name_is_cut_to_60`, `test_a_private_address_is_refused_on_save`, `test_test_sends_a_signed_sitebot_test_event` (asserts the `X-IO-Signature` matches `sign(secret, body)` and the body's `event == "sitebot.test"`), and DB `test_deleting_a_used_webhook_switches_its_send_actions_off`, `test_list_counts_the_actions_that_use_it`.
- [ ] Step 2: run, FAIL.
- [ ] Step 3: implement. The secret is `"sbw_" + secrets.token_urlsafe(24)`, made on add, never changed by update.
- [ ] Step 4: run, PASS.
- [ ] Step 5: commit.

### Task 3: Actions point at a saved webhook

**Files:**
- Modify: `mcp-servers/tasks/site_actions.py` (`_COLS`, `clean`, `add`, `update`, `shown`)
- Test: `mcp-servers/tasks/tests/test_site_actions.py`

**Interfaces:**
- Consumes: `site_webhooks.owned`.
- Produces: an action body may carry `webhook_id` in place of `url`. `shown()` adds `webhook_id`, `webhook_name`, `instruction`. `_COLS` reads `COALESCE(w.url, a.url) AS url, COALESCE(w.secret, a.secret) AS secret, w.name AS webhook_name` through `LEFT JOIN tasks.site_chatbot_webhook w ON w.id = a.webhook_id AND w.bot_id = a.bot_id`.

- [ ] Step 1: tests `test_a_webhook_action_may_name_a_saved_webhook_instead_of_an_address` (clean accepts `webhook_id` with no url) and `test_an_action_cannot_point_at_someone_elses_webhook` (`owned` False raises `Invalid("Pick one of this chatbot's webhooks.")`). Existing send tests still pass unchanged.
- [ ] Step 2: run, FAIL.
- [ ] Step 3: implement. A webhook action needs a url OR a webhook_id.
- [ ] Step 4: run `tests/test_site_actions.py`, PASS.
- [ ] Step 5: commit.

### Task 4: Webhook routes

**Files:**
- Modify: `mcp-servers/tasks/routes_site_chatbot.py`
- Test: `mcp-servers/tasks/tests/test_site_webhooks.py` (TestClient, module functions monkeypatched)

**Interfaces:**
- Produces: `GET/POST /sitebots/{bid}/webhooks`, `PATCH/DELETE /sitebots/{bid}/webhooks/{wid}` (DELETE answers `{"deleted": true, "used_by": n}`), `POST /sitebots/{bid}/webhooks/{wid}/test` → `{"said": str}`. 400 with the sentence on Invalid, 404 on LookupError or a non-id.

- [ ] Step 1: `test_webhook_routes_are_the_owners` (calls carry the caller's email to the module) and `test_a_bad_id_is_404`.
- [ ] Step 2 to 5: fail, implement, pass, commit.

### Task 5: The Webhooks section on the Advanced tab

**Files:**
- Modify: `mcp-servers/tasks/static/agents.html` (`paintFormSite`, a `siteHooks` map loaded in `loadSites`)
- Test: `mcp-servers/tasks/tests/browser/test_agents_page.py` (fixture routes for `/webhooks`)

**Interfaces:**
- Consumes: Task 4 routes.
- Produces: a `.site-card` "Webhooks" with rows `#form-hooks li[data-wid]` (name, short host, "used by N", Rename, Test, Delete) and "+ Add webhook" opening an inline row (`#hook-name`, `#hook-url`, Save). The incoming address moves into this card as a line "For developers: ..." with Copy webhook (`#form-site-hookurl` kept).

- [ ] Step 1: browser tests `test_a_webhook_is_added_with_a_name_and_an_address`, `test_rename_shows_the_new_name_without_a_reload`, `test_deleting_a_used_webhook_asks_first` (dialog text names how many actions use it; dismiss sends nothing), `test_test_shows_what_the_server_answered`.
- [ ] Step 2 to 5: fail, implement, pass (plus `test_agents_page_a11y.py`), commit. Merge, deploy (migration runs on the tasks restart: rebuild `tasks`, not a static copy), check live.

## Stage 2: the inline action editor

### Task 6: Instruction and also-trigger, server side

**Files:** `site_actions.py`, `site_chatbot.answer_prompt`, `tests/test_site_actions.py`

**Interfaces:**
- Produces: `clean` takes `instruction` (max 500) and `webhook_id` on every kind. `prompt_lines` adds `When you use <name>: <instruction>`. `async also_trigger(bot, action, data: dict) -> None` POSTs `{event: "sitebot.action", action, ...data}` to the action's saved webhook when the kind is not `webhook` (fire and forget, failures logged, never raised). It is called after a list is shown and after a lead form.

- [ ] Tests: `test_an_instruction_reaches_the_prompt_under_its_action`, `test_a_list_action_also_triggers_its_webhook`, `test_a_failed_also_trigger_never_reaches_the_visitor`. Fail, implement, pass, commit.

### Task 7: The editor in the tab

**Files:** `static/agents.html`, `tests/browser/test_agents_page.py`

**Interfaces:**
- Produces: "+ Add action" and Edit open `#act-editor` in place of the action list: `#act-name`, `#act-when`, four radio cards `input[name=act-kind]` (list / lead / tool (disabled until Stage 3) / webhook), `#act-rows`, `#act-hook` (select of saved webhooks plus "+ New webhook"), `#act-instruction`, `#act-also` (select, "None" first), Save and Cancel. The ⋯ menu has Switch off/on and Delete (asks first). "Add or change actions" no longer opens the frame.

- [ ] Tests: `test_an_action_is_added_in_four_steps_without_leaving_the_tab`, `test_edit_fills_the_editor_with_the_action`, `test_cancel_changes_nothing`, `test_a_webhook_action_picks_a_saved_webhook`. Fail, implement, pass (plus a11y), commit, merge, deploy, check live.

## Stage 3: Use one of my apps

### Task 8: `site_action_tool.py`

**Files:**
- Create: `mcp-servers/tasks/site_action_tool.py`
- Modify: `site_actions.py` (kind `tool`, `TOOL_RUNS_PER_DAY = 20`, `_spend_run`), `routes_site_chatbot.py`
- Test: `mcp-servers/tasks/tests/test_site_action_tool.py`

**Interfaces:**
- Produces:
  - `choices(connected: set[str]) -> list[dict]` with `[{app, label, tools: [{name, summary, args: [{name, says, required}]}]}]`, write tools only, `NEVER_APPS` removed (pure)
  - `fill_prompt(tool, instruction: str, form: dict) -> list[dict]` with the visitor's form as data under a line saying so (pure)
  - `parse_fill(text: str, tool) -> dict` keeps only the tool's own arg names (pure)
  - `apply_fixed(args: dict, fixed: dict) -> dict` where fixed wins (pure)
  - `async fill(bot, action, form) -> dict` (one `site_chatbot._complete` call with the owner's token)
  - `async run(bot, action, form) -> str` (the visitor's sentence)
  - routes `GET /sitebots/{bid}/action-tools`, `POST /sitebots/{bid}/actions/{aid}/try-fill` → `{args}`; the visitor's `/sitebot/{key}/action/{aid}` runs `run` for kind `tool`.

- [ ] Tests: `test_only_write_tools_of_connected_apps_are_offered`, `test_n8n_is_never_offered`, `test_fixed_fields_win_over_the_fill`, `test_a_fill_drops_arguments_the_tool_does_not_have`, `test_the_visitor_never_sees_the_vendor_reply` (a `_call` that returns an error with a secret-looking string: the visitor gets the failure sentence), `test_the_21st_run_today_is_refused`. Fail, implement, pass, commit.

### Task 9: The tool choice in the editor

**Files:** `static/agents.html`, `tests/browser/test_agents_page.py`

**Interfaces:**
- Produces: the "Use one of my apps" card enabled: `#act-app`, `#act-tool`, `#act-instruction` (the fill instruction), a fixed-field list `#act-fixed` (add field: select of the tool's args + value), Try it `#act-try` showing the arguments in a `<pre>`. An app list that is empty says "Connect an app first" with a link that opens Connections.

- [ ] Tests: `test_a_tool_action_offers_only_connected_apps`, `test_try_it_shows_the_arguments_and_runs_nothing`, `test_no_apps_connected_says_connect_first`. Fail, implement, pass (plus a11y), commit, merge, deploy, check live with a Trello card on the company account.
