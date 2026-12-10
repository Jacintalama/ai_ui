-- 084: Files a tool made in the main chat (made_files.py, 2026-12-10).
--
-- The Word, PDF, PowerPoint and Excel tools answer with the file inside an
-- HTML download link. Open WebUI shows that HTML when it runs the tool; the
-- main chat's assistant runs it here, where the HTML only reached the model
-- and the person got no download. The file is kept here instead and the
-- reply carries a link to it. Owner only.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.made_file (
    id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_email TEXT        NOT NULL,
    filename   TEXT        NOT NULL,
    mime       TEXT        NOT NULL,
    data       BYTEA       NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS made_file_owner ON tasks.made_file (user_email, created_at DESC);
