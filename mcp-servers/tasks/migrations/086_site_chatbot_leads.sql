-- 086: Website chatbot phase 2, visitor chats and leads (site_leads.py, 2026-12-15).
--
-- site_chatbot_chat: one row per visitor's chat, kept for the owner to read
--   and deleted after 30 days (site_leads.sweep_once). visitor_key is a
--   random id the bubble makes for one browser tab: it names nobody. What is
--   stored is what the server saw and answered, never the visitor's copy of
--   earlier turns.
-- site_chatbot_lead: only what a visitor typed into the bubble's form (name,
--   an email or phone, a message). The model never sees it. Kept until the
--   owner deletes it; chat_id goes NULL when the chat expires.
-- site_chatbot_day: answers, chats, leads and unsure answers per chatbot per
--   day, for the owner's 30-day chart. Rows older than 90 days are deleted.
--
-- Everything cascades from tasks.site_chatbot, so deleting a chatbot deletes
-- its chats and leads with it.
--
-- Idempotent, because db.py re-runs every migration on every startup.
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS keep_chats    BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS collect_leads BOOLEAN NOT NULL DEFAULT true;

CREATE TABLE IF NOT EXISTS tasks.site_chatbot_chat (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    bot_id      UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    visitor_key TEXT        NOT NULL,
    messages    JSONB       NOT NULL DEFAULT '[]'::jsonb,
    turns       INT         NOT NULL DEFAULT 0,
    unsure      INT         NOT NULL DEFAULT 0,
    page        TEXT        NOT NULL DEFAULT '',
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (bot_id, visitor_key)
);
CREATE INDEX IF NOT EXISTS site_chatbot_chat_recent ON tasks.site_chatbot_chat (bot_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS site_chatbot_chat_age ON tasks.site_chatbot_chat (updated_at);

CREATE TABLE IF NOT EXISTS tasks.site_chatbot_lead (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    bot_id      UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    chat_id     UUID        REFERENCES tasks.site_chatbot_chat (id) ON DELETE SET NULL,
    name        TEXT        NOT NULL,
    email       TEXT        NOT NULL DEFAULT '',
    phone       TEXT        NOT NULL DEFAULT '',
    message     TEXT        NOT NULL DEFAULT '',
    page        TEXT        NOT NULL DEFAULT '',
    status      TEXT        NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'done')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS site_chatbot_lead_recent ON tasks.site_chatbot_lead (bot_id, created_at DESC);

CREATE TABLE IF NOT EXISTS tasks.site_chatbot_day (
    bot_id   UUID NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    day      DATE NOT NULL,
    answers  INT  NOT NULL DEFAULT 0,
    chats    INT  NOT NULL DEFAULT 0,
    leads    INT  NOT NULL DEFAULT 0,
    unsure   INT  NOT NULL DEFAULT 0,
    PRIMARY KEY (bot_id, day)
);
