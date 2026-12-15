-- 087: The owner's preview gets its own daily count (site_chatbot.py, 2026-12-15).
--
-- Until now a preview answer was counted against the chatbot's daily_cap,
-- the visitors' answers, so an owner trying it used up their visitors' day
-- and at the limit was told to "use the contact details on this site".
-- preview_answers counts the owner's tries for preview_day, against
-- PREVIEW_CAP in site_chatbot.py, which still bounds the cost.
--
-- 087, not 086: the website chatbot leads branch adds 086.
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.site_chatbot
    ADD COLUMN IF NOT EXISTS preview_day     DATE NOT NULL DEFAULT current_date,
    ADD COLUMN IF NOT EXISTS preview_answers INT  NOT NULL DEFAULT 0;
