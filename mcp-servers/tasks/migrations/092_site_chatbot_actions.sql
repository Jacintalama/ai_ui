-- 092: Actions for an agent on a website (site_actions.py, 2026-12-16).
--
-- One row per action the owner set up on a website chatbot: show a list
-- (rows typed by the owner), take a lead, or send the visitor's details to
-- the owner's https webhook (secret signs each POST). sent/sent_day count
-- today's webhook sends for its daily cap. as_agent: the chatbot answers in
-- its agent's name and with the agent's instructions, when it has an agent.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.site_chatbot_action (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    bot_id     UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    kind       TEXT        NOT NULL CHECK (kind IN ('list', 'lead', 'webhook')),
    name       TEXT        NOT NULL,
    use_when   TEXT        NOT NULL DEFAULT '',
    rows       TEXT        NOT NULL DEFAULT '',
    url        TEXT        NOT NULL DEFAULT '',
    secret     TEXT        NOT NULL DEFAULT '',
    enabled    BOOLEAN     NOT NULL DEFAULT true,
    position   INT         NOT NULL DEFAULT 0,
    sent_day   DATE,
    sent       INT         NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS site_chatbot_action_bot ON tasks.site_chatbot_action (bot_id, position);
ALTER TABLE tasks.site_chatbot ADD COLUMN IF NOT EXISTS as_agent BOOLEAN NOT NULL DEFAULT true;
