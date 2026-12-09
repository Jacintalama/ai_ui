-- Undo 081.
ALTER TABLE tasks.schedule_run DROP COLUMN IF EXISTS delivered;
