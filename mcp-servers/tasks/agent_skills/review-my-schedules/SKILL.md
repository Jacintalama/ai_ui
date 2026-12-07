---
name: review-my-schedules
description: "Review my schedules: show the cron jobs that run on a timer and whether each should still run. Use when asked to review or tidy up schedules, cron jobs or recurring jobs. Not for automations, which start when something happens."
allowed-tools: schedules
metadata:
  tags: automation
---

# Review the schedules

## Steps

1. `list_my_schedules`.
2. Report each one in plain words: what it does, when it runs, whether it is
   on, and when it last ran.
3. Flag the two kinds worth attention: enabled but failing, and enabled but
   plainly superseded.

## Rules

- Translate the cron. Nobody reads "0 6 * * 1" and thinks "Monday at 6am".
- Change nothing. `disable_schedule` and `delete_schedule` are theirs to ask
  for; a tidy-up that removes something silently is unrecoverable.
- If there are none, say so in one line.
