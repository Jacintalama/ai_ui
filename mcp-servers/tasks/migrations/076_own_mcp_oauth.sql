-- 076: signing in to an own MCP server (2026-11-30).
--
-- Some servers (Notion's hosted one first) ask a person to sign in rather
-- than paste a token. Our app registers itself with the server's
-- authorization server at the first sign-in; that registration is shared by
-- everybody who signs in there, because one per person would create
-- thousands of clients.
--
-- Idempotent, because db.py re-runs every migration on every startup.
CREATE TABLE IF NOT EXISTS tasks.own_mcp_clients (
    issuer            TEXT        PRIMARY KEY,
    redirect_uri      TEXT        NOT NULL,
    secrets_encrypted TEXT        NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 'token' (pasted, or none) or 'oauth' (signed in).
ALTER TABLE tasks.own_mcp_servers
    ADD COLUMN IF NOT EXISTS auth TEXT NOT NULL DEFAULT 'token';
-- Its own flag, not check_ok: a good tools/list resets check_ok, and a login
-- that has ended must stay ended until the person signs in again.
ALTER TABLE tasks.own_mcp_servers
    ADD COLUMN IF NOT EXISTS login_ok BOOLEAN NOT NULL DEFAULT TRUE;
