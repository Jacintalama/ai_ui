-- Rollback for 086_site_chatbot_leads.sql. Deletes every kept chat and lead.
DROP TABLE IF EXISTS tasks.site_chatbot_day;
DROP TABLE IF EXISTS tasks.site_chatbot_lead;
DROP TABLE IF EXISTS tasks.site_chatbot_chat;
ALTER TABLE tasks.site_chatbot DROP COLUMN IF EXISTS collect_leads;
ALTER TABLE tasks.site_chatbot DROP COLUMN IF EXISTS keep_chats;
