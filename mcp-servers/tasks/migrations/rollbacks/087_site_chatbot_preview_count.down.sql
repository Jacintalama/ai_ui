-- Rollback for 087_site_chatbot_preview_count.sql
ALTER TABLE tasks.site_chatbot
    DROP COLUMN IF EXISTS preview_answers,
    DROP COLUMN IF EXISTS preview_day;
