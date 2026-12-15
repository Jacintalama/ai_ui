-- 086: Website chatbots, phase 2: visitor chats and leads (site_chatbot.py,
-- 2026-12-15, design docs/superpowers/specs/2026-12-15-website-chatbot-design.md).
--
-- site_chatbot_chat: one visitor's chat on the owner's site, kept for the
--   owner to read. The bubble names it with a random token it keeps for the
--   browser tab; nothing else identifies the visitor. Deleted 30 days after
--   its last message by site_chatbot.cleanup_loop.
-- site_chatbot_lead: what a visitor typed into the contact form, and only
--   that. Kept until the owner deletes it; seen_at is when the owner first
--   opened the Leads view after it arrived.
-- site_chatbot_day: answers per chatbot per day, for the owner page's
--   last 30 days. Counted in the same statement that spends the daily cap.
--
-- Everything hangs off site_chatbot with ON DELETE CASCADE: deleting a
-- chatbot deletes its chats, leads and counts with it.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.site_chatbot_chat (
    id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    bot_id        UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    visitor_token TEXT        NOT NULL,
    messages      JSONB       NOT NULL DEFAULT '[]'::jsonb,
    turns         INT         NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (bot_id, visitor_token)
);
CREATE INDEX IF NOT EXISTS site_chatbot_chat_recent ON tasks.site_chatbot_chat (bot_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS site_chatbot_chat_age ON tasks.site_chatbot_chat (updated_at);

CREATE TABLE IF NOT EXISTS tasks.site_chatbot_lead (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    bot_id     UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    chat_id    UUID        REFERENCES tasks.site_chatbot_chat (id) ON DELETE SET NULL,
    name       TEXT        NOT NULL DEFAULT '',
    email      TEXT        NOT NULL DEFAULT '',
    phone      TEXT        NOT NULL DEFAULT '',
    message    TEXT        NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    seen_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS site_chatbot_lead_recent ON tasks.site_chatbot_lead (bot_id, created_at DESC);

CREATE TABLE IF NOT EXISTS tasks.site_chatbot_day (
    bot_id  UUID NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    day     DATE NOT NULL,
    answers INT  NOT NULL DEFAULT 0,
    PRIMARY KEY (bot_id, day)
);
