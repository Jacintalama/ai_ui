-- 085: Website chatbots (site_chatbot.py, 2026-12-15).
--
-- One row per chatbot: the facts read from the owner's site, its look, the
-- domains its embed answers on and how many answers a day it may give.
-- public_key names it in the embed (not a secret); hook_key is the webhook's
-- secret. answers_day counts today's answers for the cap.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.site_chatbot (
    id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_email  TEXT        NOT NULL,
    name        TEXT        NOT NULL,
    site_url    TEXT        NOT NULL,
    facts       TEXT        NOT NULL DEFAULT '',
    greeting    TEXT        NOT NULL DEFAULT '',
    colour      TEXT        NOT NULL DEFAULT '#0e7490',
    domains     TEXT[]      NOT NULL DEFAULT '{}',
    daily_cap   INT         NOT NULL DEFAULT 200,
    enabled     BOOLEAN     NOT NULL DEFAULT false,
    public_key  TEXT        NOT NULL UNIQUE,
    hook_key    TEXT        NOT NULL UNIQUE,
    answers_day DATE        NOT NULL DEFAULT current_date,
    answers     INT         NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS site_chatbot_owner ON tasks.site_chatbot (user_email, updated_at DESC);
