-- 079: which tools a cron run was refused (2026-12-02).
--
-- Comma-separated tool names, NULL when none. Read by the cron card and by
-- the second refused run in a row, which says how to fix it (Email me the
-- answer when sending email was refused, else let it make changes).
--
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.schedule_run ADD COLUMN IF NOT EXISTS refused TEXT;
