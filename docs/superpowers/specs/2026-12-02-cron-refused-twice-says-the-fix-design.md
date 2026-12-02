# A cron refused twice in a row says how to fix it (short design)

2026-12-02. Small change. Approved in the conversation ("okay asap").

## Intent

In the last 30 days, 11 of 76 cron runs were refused, and all 11 were the
same cron: "Daily email summary" read the inbox, then was refused when it
tried to send the summary while running read only. It failed the same way
every morning, and nothing told the person how to fix it. The fix existed
("Email me the answer", migration 074), and it was turned on by hand for
that cron on 2026-12-02. This makes the platform say so itself.

## Goals

1. The runner records which tools were refused (`TurnUsage.refused`, like
   `ran`), and `run_agent` returns them in its extras.
2. Each run keeps them: `tasks.schedule_run.refused` (migration 079,
   comma-separated tool names, NULL when none).
3. On the **second refused run in a row** (exactly the second, so it is
   said once), one line is added to that run's Discord or Slack delivery:
   - email send or draft refused and Email me off: "This cron was refused
     twice in a row: it tried to send email while read only. Fix it on
     Cron Jobs: turn on Email me the answer."
   - anything else: "This cron was refused twice in a row. Fix it on Cron
     Jobs: let it make changes, or change what it asks."
4. The cron card, while its last two runs were refused, shows the fix:
   - email case: a **Turn on Email me the answer** button. One click PATCHes
     `email_me: true`, which is no permission change.
   - otherwise: a **Let it make changes** button that opens the cron's edit
     form at Tool access. The person saves it, because widening what a
     cron may do should be deliberate.

Email send or draft means the Gmail tool's `send_email`, `draft_email` or
`reply_to_email`.

## Non-goals

- Fixing anything without a click.
- Saying anything on the first refusal. One refusal is often the right
  outcome.
- Emails. A cron with Email me on is not asked to send, so this case does
  not arise there.

## Approaches

- **Second refusal in a row, a fix chosen by what was refused (chosen).**
- Fixing it automatically. Rejected: it would quietly change a cron's
  delivery or permissions.
- Warning on the first refusal. Rejected: noise.
