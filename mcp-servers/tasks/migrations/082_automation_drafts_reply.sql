-- 082: an automation made from one reply the person sent (teach.py, 2026-12-07).
--
-- true: each email that starts it gets a reply written like that one and saved
-- as a Gmail draft by the service, with no tools given to the agent.
--
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.automation
    ADD COLUMN IF NOT EXISTS drafts_reply BOOLEAN NOT NULL DEFAULT false;
