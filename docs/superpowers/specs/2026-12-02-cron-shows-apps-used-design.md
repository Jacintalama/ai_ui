# Cron: show which apps each run used (short design)

Trello oYvT7GjN, 2026-12-02. Small change.

## Intent

A cron run should say which apps it actually used ("Used your email and
your Notion"), the same line a main chat answer has had since PR #313 and
#318. Separately, every run should record the real tool behind each call, so
"tools loaded but never used" can be measured. A quote job costs about 4k
tokens without tools and up to 37k with them, and a later change can let a
job that needs no tools skip loading them.

## What exists today

- `tasks.agent_step` already records every tool call of a cron run. But a
  call through the shared tool server is stored as `call_tool`: 127 of 257
  cron steps in the last two weeks, so the app behind them is lost.
- `tasks.schedule_run` (one row per cron run, read by the cron card and the
  Cron Outputs page) has no link to the agent run and no record of tools.
- `agent_runner.run_agent` ends with `usage.called` (shared server calls)
  and `usage.ran` (native methods, PR #318). That is everything the line
  needs.

## Goals

1. When an agent cron run ends, build its line from what ran, with the main
   chat's rules: the shared server by the calls it made, the platform's own
   tools by the methods that ran, traced to their tools (`tools_that_ran`).
2. Store it on the run: `tasks.schedule_run.used` (migration 077, TEXT, null
   for older runs).
3. Show it:
   - on the cron card, beside "last run ...";
   - in the Cron Outputs reader, beside the run's time;
   - as the last line, in italics, of the result delivered to Discord or
     Slack. This placement was my pick and was approved ("what is better
     go"), because that is where most people read cron results.
4. `agent_step.tool` stores the tool a `call_tool` call actually ran
   (`called_tool_name`) instead of `call_tool`.

## Non-goals

- Skipping tool loading for jobs that need none. We measure first, then
  decide from the numbers.
- Emails. When a job emails its answer, the email gets no line. Its output
  may be a message to somebody else.
- Backfilling old runs.
- Agentless and video schedules, which run no tools.

## Anti-goals

- A schedule's tools are every tool its agent has, not a pick. So a failed
  lookup must produce **no line**, never a list of everything the agent
  could use.
- The line must never fail a run or a delivery. Everything around it fails
  open.

## Approaches

- **A. Build the line when the run ends and store it as text on
  `schedule_run`** (chosen). It is simple, the card and Outputs page read
  one more column, and the history shows what was true at run time.
- B. Link `schedule_run` to `agent_run` and build the line on read from
  `agent_step`. This is more flexible, but old steps say `call_tool`, every
  card load needs a join, and there is more code for the same line.
- C. Send `used` to the webhook-handler as its own field and render it
  there. Rejected: it needs a manual webhook-handler deploy and rendering
  code for both Discord and Slack, where appending one line to the text
  needs neither.

## Left to the builder

- How the line looks on the card and in the reader (muted, small, in the
  page's own tokens).
- Exact helper names. Keep them pure where the tests can reach them
  (`run_row`, `shape_run`, `shape_output`, the delivery text).
