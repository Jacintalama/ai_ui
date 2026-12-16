-- 088: A limit per visitor for website chatbots (site_chatbot.py, 2026-12-15).
--
-- One visitor could spend a chatbot's whole day: the gateway keys anonymous
-- requests on Caddy's own address, so every visitor shares one bucket. This
-- counts each visitor's answers per chatbot per clock hour, against
-- VISITOR_HOURLY in site_chatbot.py (design doc, P3).
--
-- `visitor` is a hash of the chatbot id and the visitor's address, never the
-- address itself. Rows older than a day are deleted as new ones are written.
--
-- 088. The leads are 090 and the preview's own count 091 (086 and 087 were taken first).
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.site_chatbot_visitor (
    bot_id   UUID        NOT NULL REFERENCES tasks.site_chatbot (id) ON DELETE CASCADE,
    visitor  TEXT        NOT NULL,
    hour     TIMESTAMPTZ NOT NULL,
    answers  INT         NOT NULL DEFAULT 0,
    PRIMARY KEY (bot_id, visitor, hour)
);
CREATE INDEX IF NOT EXISTS site_chatbot_visitor_hour ON tasks.site_chatbot_visitor (hour);
