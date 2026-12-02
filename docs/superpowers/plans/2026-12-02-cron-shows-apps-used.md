# Cron Shows The Apps Each Run Used: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every agent cron run records the line "Used your X and your Y",
built from what actually ran. It is shown on the cron card, in the Cron
Outputs reader, and under the Discord or Slack delivery. `agent_step` stores
the real tool behind every shared-server call.

**Architecture:** `run_agent` builds the line from `usage.called` and
`usage.ran`, using PR #318's helpers, and returns it in its extras.
`_finalize_run` takes it out of the extras, stores it on `schedule_run.used`
(migration 077) and appends it to the delivered text. The two pages read the
new column.

**Tech Stack:** FastAPI, SQLAlchemy text SQL, Postgres, vanilla JS pages,
pytest and Playwright.

**Spec:** `docs/superpowers/specs/2026-12-02-cron-shows-apps-used-design.md`

## Global Constraints

- The line is `agent_progress.used_line_for(...)`'s output, e.g. "Used your
  email and your Notion". The empty string means no line.
- A failed lookup gives no line (`""`), never every tool the agent has.
- Nothing about the line may fail a run or a delivery. It fails open.
- Emails get no line. The delivered Discord or Slack text ends with
  `\n\n_<line>_`.
- The migration is idempotent (`ADD COLUMN IF NOT EXISTS`) and has a
  `rollbacks/077_*.down.sql`.
- No em or en dashes in copy.

## Review Focus

1. A run that used no tools must get no line anywhere: no "Used" with
   nothing after it, and no empty italics in Discord. (Tasks 2 and 3.)
2. A failed run that used tools before failing still gets its line: the
   tools did run. (Task 2.)
3. An older run with `used` NULL must draw exactly as before on both pages.
   (Task 4.)
4. A `used` value is text from our own labels, and an own server's label is
   typed by the person, so both pages must escape it. (Task 4.)
5. `extras` must not carry `used` on to the webhook-handler payload, whose
   shape stays as it was. (Task 3.)

---

### Task 1: agent_step stores the tool a call_tool call ran

**Files:** Modify `mcp-servers/tasks/agent_runner.py` (`_record_step`).
Test: `mcp-servers/tasks/tests/test_tool_step_recording.py`.

- [ ] Test `test_a_shared_server_call_is_stored_as_the_tool_it_ran`:
  `_record_step` with a `call_tool` call whose arguments are
  `{"tool_name": "own-notion_notion-search", "arguments": {}}` records
  tool `own-notion_notion-search`. A `call_tool` with no `tool_name` still
  records `call_tool`.
- [ ] Run it and watch it fail.
- [ ] Use `called_tool_name(name, arguments_of(call))` for the stored name.
- [ ] The file passes. Commit.

### Task 2: run_agent returns the line in its extras

**Files:** Modify `mcp-servers/tasks/agent_runner.py` (new
`async def used_line_for_run(user_email: str, tools: list, usage) -> str`,
and `run_agent`'s returns after `_chat`). Test: new
`mcp-servers/tasks/tests/test_cron_shows_apps_used.py`.

**Produces:** `run_agent` returns extras `{"used": "<line>"}` on every return
after `_chat`, and `{}` before it.

- [ ] Tests:
  - `used_line_for_run` with `usage.called=["own-notion_x"]`, `usage.ran=[]`
    and tools `["gmail", "server:mcp-proxy"]` (own labels patched to
    `{"notion": "Notion"}`) gives "Used your Notion".
  - With `ran=["list_unread_emails"]` and `tools_that_ran` patched to
    `{"gmail"}`, it gives "Used your email".
  - With nothing called or ran, it gives "".
  - When `tools_that_ran` raises, it gives "", not "Used your email, ...".
  - `run_agent` (stubbed the way `tests/test_agent_runner.py` stubs it, with
    `_chat` setting `usage.called`) returns extras `used` == "Used your
    Notion" on a completed run, and on the empty-answer failure.
- [ ] Run them and watch them fail.
- [ ] Implement: `ran` is `set()` when `usage.ran` is empty, otherwise
  `tools_that_ran(usage.ran, tools)`. Own labels come from
  `routes_agent_turn._own_labels` (deferred import, as `run_agent` already
  does). On any exception, log and return "".
- [ ] The file passes, and so does `tests/test_agent_runner.py`. Commit.

### Task 3: the run keeps the line and Discord or Slack shows it

**Files:**
- Create `mcp-servers/tasks/migrations/077_schedule_run_used.sql` and
  `migrations/rollbacks/077_schedule_run_used.down.sql`.
- Modify `mcp-servers/tasks/scheduler.py`:
  - `run_row(..., used: str = "")` adds the key `used` (None when empty).
  - The `_record_run` INSERT writes `used`.
  - `_keep_run(..., used="")`.
  - `_finalize_run` pops `used` from the extras.
  - New pure `with_used_line(result: str | None, used: str) -> str | None`.
  - The delivery uses it.
- Test: `tests/test_cron_shows_apps_used.py`.

- [ ] Tests:
  - `run_row(..., used="Used your email")["used"] == "Used your email"`,
    and `run_row(...)` without `used` gives `None`.
  - The `_record_run` SQL names `used` and `:used`.
  - `with_used_line("Three headlines.", "Used your email") ==
    "Three headlines.\n\n_Used your email_"`. An empty `used` returns the
    result unchanged, and an empty result returns it unchanged.
  - Through `_finalize_run`, with the fakes from `tests/test_cron_quiet_runs.py`:
    - the record gets `used`;
    - the delivered result ends with `_Used your email_`;
    - the `extras` handed to `_deliver_result` has no `used`;
    - with `email_me` set, `_email_answer` is given the result without the
      line.
- [ ] Run them and watch them fail.
- [ ] Implement as listed above. The migration is
  `ALTER TABLE tasks.schedule_run ADD COLUMN IF NOT EXISTS used TEXT;`.
- [ ] The file passes, and so do `test_cron_quiet_runs.py`,
  `test_a_schedule_keeps_its_run_history.py` and
  `test_scheduler_delivery.py`. Commit.

### Task 4: the cron card and the Outputs reader show it

**Files:**
- Modify `mcp-servers/tasks/scheduler.py`: `recent_runs` SELECTs `used`,
  and `shape_run` returns `used`.
- Modify `mcp-servers/tasks/routes_schedules.py`: `_OUTPUTS_SQL` adds
  `r.used`, and `shape_output` returns `used` (`""` when NULL).
- Modify `mcp-servers/tasks/static/cron.html`: the card shows
  `s.runs[0].used`, escaped, in a `.sched-used` span after "last run ...".
- Modify `mcp-servers/tasks/static/cron-output.html`: the reader meta adds a
  `.reader-used` span holding `o.used`, as text, when present.
- Tests:
  - `tests/test_cron_shows_apps_used.py` for `shape_run` and `shape_output`.
  - `tests/browser/test_cron_run_history.py` and
    `tests/browser/test_cron_output_page.py` for the pages.

- [ ] Tests:
  - `shape_run({... "used": "Used your email"})["used"]` is "Used your
    email". `shape_output` gives "" for NULL.
  - Card: a schedule whose newest run has `used` shows that text in
    `.sched-used`. One without `used` has no `.sched-used`. A hostile
    `used` (`<img src=x onerror=...>`) is text.
  - Reader: an output with `used` shows it in `.reader-used`. One without
    it has none.
- [ ] Run them and watch them fail.
- [ ] Implement as listed above.
- [ ] Both browser files pass, and so does `tests/test_cron_outputs_route.py`.
  Commit.

### Task 5: ship

- [ ] Run the cron, scheduler, runner and outputs test files, plus
  `tests/browser/test_cron_*.py`.
- [ ] Open the PR and merge by branch (`pr_open_merge.py`).
- [ ] After the deploy:
  - check that `\d tasks.schedule_run` has `used`;
  - press Run now on a company-account cron that reads email, then read its
    `schedule_run.used` and its `agent_step` tool names;
  - close the Trello card with the evidence.
