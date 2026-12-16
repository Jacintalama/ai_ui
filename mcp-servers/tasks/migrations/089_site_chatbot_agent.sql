-- 089: a website chatbot looked after by one of the owner's agents, and the
-- pages it was read from (site_chatbot.py, 2026-12-16).
--
-- agent_id is an Open WebUI model id ("agent-..."), checked against the
-- owner's own agents when it is set; NULL means nobody looks after it. The
-- agent's card in the office shows the site, the pages, the facts, the embed
-- line and the webhook. pages are the addresses read last time the facts were
-- written, read_at when.
--
-- 086 to 088 are taken by work not merged yet, hence 089.
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS agent_id TEXT;
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS pages TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ;
UPDATE tasks.site_chatbot SET read_at = created_at WHERE read_at IS NULL;
CREATE INDEX IF NOT EXISTS site_chatbot_agent ON tasks.site_chatbot (user_email, agent_id);
