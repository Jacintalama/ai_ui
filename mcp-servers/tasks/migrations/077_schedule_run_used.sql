-- 077: which apps a cron run used (2026-12-02).
--
-- "Used your email and your Notion", built when the run ends from what it
-- actually ran, and shown on the cron card, in Cron Outputs and under the
-- Discord or Slack delivery. NULL for runs before this and runs that used
-- nothing.
--
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.schedule_run ADD COLUMN IF NOT EXISTS used TEXT;
