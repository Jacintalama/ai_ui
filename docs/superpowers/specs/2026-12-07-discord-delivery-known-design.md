# Know when a cron's answer did not arrive (short design)

2026-12-07. Trello 0t2HGnQv. Approved in the conversation.

## Intent

When a cron's answer cannot be posted to Discord, the bot still says
"delivered", so nobody knows. The owner should see it on the card and be
able to read the answer.

## What changes

1. webhook-handler `/internal/schedule-result`: a Discord post that failed
   answers 502, as Slack already does.
2. tasks: `_deliver_result` says True (arrived), False (did not) or None
   (no delivery set up). On False the run is marked at once, then one more
   try a minute later, in the background so Run now is not held up.
3. `tasks.schedule_run.delivered` (migration 081, with a rollback). NULL for
   a run with nowhere to deliver and for every run before this.
4. The Cron Jobs card: "Not delivered to Discord" (or Slack) while the newest
   run is marked so, with Read the answer, which opens Cron Outputs on it.
5. The card's runs query and `run_mark` never carried `used` or `refused`, so
   "Used your email" and the refused twice fix never showed on the live page.
   They go through the same two places as `delivered`, so all three do now.

## Approaches

- **Retry in the background, flag on the run (chosen).** Small, and a restart
  during the minute still leaves the run marked not delivered.
- A delivery queue with its own table. Survives restarts and retries longer;
  too much for 5 deliveries a week that have all arrived.

## Limits

- The service waits 90 s for the bot, longer than the bot's own 30 s for
  Discord, so a slow post is not sent twice. Past that a rare duplicate is
  accepted over a lost answer.
- Automations that post to Discord are not covered.
- tasks deploys first, then the bot, by hand.
