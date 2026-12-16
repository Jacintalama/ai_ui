-- Rollback for 092_site_chatbot_actions.sql. Deletes every action.
DROP TABLE IF EXISTS tasks.site_chatbot_action;
ALTER TABLE tasks.site_chatbot DROP COLUMN IF EXISTS as_agent;
