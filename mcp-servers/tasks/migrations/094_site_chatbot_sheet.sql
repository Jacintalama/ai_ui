-- 094: A website chatbot's chats and leads go into one sheet in Creations
-- (2026-12-18, site_sheet.py). sheet_id is the sheet rows are added to now;
-- a deleted sheet leaves it pointing nowhere and the next chat makes another.
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS sheet_id UUID;
