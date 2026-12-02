-- 078: how many rounds a run took (2026-12-02).
--
-- A round is one completion that answered. Each resends the brief and
-- every earlier result, so rounds are what a run with tools costs: cron
-- runs with tools averaged 20k prompt tokens against 3.8k without. The
-- brief now asks for independent tools in one step, and this shows
-- whether models do it. NULL for runs before this.
--
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.agent_run ADD COLUMN IF NOT EXISTS rounds INTEGER;
