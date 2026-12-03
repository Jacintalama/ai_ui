-- 080: each agent's voice in a meeting, per person (Meet in the office,
-- 2026-12-03).
--
-- One of the six Piper voices (video_voices.VOICES) per (person, agent). No
-- row means the automatic voice the meeting picks. Kept on the server so a
-- person's laptop and phone sound the same.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.agent_voice (
    email      TEXT NOT NULL,
    agent_id   TEXT NOT NULL,
    voice      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (email, agent_id)
);
