-- 081: whether a cron run's answer reached Discord or Slack (2026-12-07).
--
-- true it arrived, false it did not (after a second try a minute later), NULL
-- nowhere to deliver it, and every run before this. Read by the cron card.
--
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.schedule_run ADD COLUMN IF NOT EXISTS delivered BOOLEAN;
