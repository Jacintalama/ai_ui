-- 083: Creations, the things a person makes in chat (creations.py, 2026-12-08).
--
-- `data` is what a creation remembers (a tracker's rows). Every change is a
-- row in creation_version; live_version is the one shown.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.creation (
    id           UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_email   TEXT        NOT NULL,
    title        TEXT        NOT NULL,
    kind         TEXT        NOT NULL,
    live_version INT         NOT NULL DEFAULT 1,
    data         JSONB       NOT NULL DEFAULT '{}',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS creation_owner ON tasks.creation (user_email, updated_at DESC);

CREATE TABLE IF NOT EXISTS tasks.creation_version (
    creation_id UUID        NOT NULL REFERENCES tasks.creation (id) ON DELETE CASCADE,
    n           INT         NOT NULL,
    ask         TEXT        NOT NULL,
    html        TEXT        NOT NULL DEFAULT '',
    status      TEXT        NOT NULL DEFAULT 'making',
    error       TEXT        NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (creation_id, n)
);
