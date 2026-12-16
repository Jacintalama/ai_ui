DROP INDEX IF EXISTS tasks.site_chatbot_agent;
ALTER TABLE tasks.site_chatbot DROP COLUMN IF EXISTS read_at;
ALTER TABLE tasks.site_chatbot DROP COLUMN IF EXISTS pages;
ALTER TABLE tasks.site_chatbot DROP COLUMN IF EXISTS agent_id;
