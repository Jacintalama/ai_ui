-- 093: Saved webhooks and tool actions for website chatbots (2026-12-17,
-- docs/superpowers/specs/2026-12-17-website-actions-webhooks-tools-design.md).
--
-- site_chatbot_webhook: the owner's saved, named outgoing webhooks. Any
-- action picks one by webhook_id: a "Send to a webhook" action sends the
-- visitor's form to it, any other kind may "also trigger" it.
-- On site_chatbot_action:
--   webhook_id   the saved webhook (ON DELETE SET NULL; site_webhooks.delete
--                switches a send action off first, so it never falls back)
--   instruction  the owner's line for how to reply, and for a tool action
--                how to fill the tool
--   tool_app, tool_name, tool_fixed   the one tool a 'tool' action runs, and
--                the fields the owner fixed (they win over the fill)
--   ran_day, ran today's tool runs, for their daily cap
--
-- The webhook actions made before this get a saved webhook each, with the
-- same address AND secret, so the owner's signature check keeps passing.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.site_chatbot_webhook (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    bot_id     UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    name       TEXT        NOT NULL,
    url        TEXT        NOT NULL,
    secret     TEXT        NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS site_chatbot_webhook_bot ON tasks.site_chatbot_webhook (bot_id);

ALTER TABLE tasks.site_chatbot_action
    ADD COLUMN IF NOT EXISTS webhook_id  UUID REFERENCES tasks.site_chatbot_webhook (id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS instruction TEXT  NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS tool_app    TEXT  NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS tool_name   TEXT  NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS tool_fixed  JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS ran_day     DATE,
    ADD COLUMN IF NOT EXISTS ran         INT   NOT NULL DEFAULT 0;

-- Only when it does not allow 'tool' yet: dropping and adding a constraint on
-- every startup would take a lock on the table for nothing.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'tasks.site_chatbot_action'::regclass
          AND conname = 'site_chatbot_action_kind_check'
          AND pg_get_constraintdef(oid) LIKE '%tool%') THEN
        ALTER TABLE tasks.site_chatbot_action DROP CONSTRAINT IF EXISTS site_chatbot_action_kind_check;
        ALTER TABLE tasks.site_chatbot_action ADD CONSTRAINT site_chatbot_action_kind_check
            CHECK (kind IN ('list', 'lead', 'webhook', 'tool'));
    END IF;
END $$;

-- Each webhook action that still has only its own address gets a saved
-- webhook. Guarded by webhook_id IS NULL, so a re-run moves nothing twice.
WITH todo AS (
    SELECT id, bot_id, name, url, secret FROM tasks.site_chatbot_action
    WHERE kind = 'webhook' AND url <> '' AND webhook_id IS NULL
), made AS (
    INSERT INTO tasks.site_chatbot_webhook (id, bot_id, name, url, secret)
    SELECT gen_random_uuid(), bot_id, left(name, 60), url,
           CASE WHEN secret <> '' THEN secret ELSE 'sbw_' || md5(random()::text || id::text) END
    FROM todo
    RETURNING id, bot_id, url, name
)
UPDATE tasks.site_chatbot_action a SET webhook_id = m.id
FROM todo t JOIN made m ON m.bot_id = t.bot_id AND m.url = t.url AND m.name = left(t.name, 60)
WHERE a.id = t.id;
