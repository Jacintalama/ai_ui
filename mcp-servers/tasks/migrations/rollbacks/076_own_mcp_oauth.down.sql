-- Undo 076.
ALTER TABLE tasks.own_mcp_servers DROP COLUMN IF EXISTS login_ok;
ALTER TABLE tasks.own_mcp_servers DROP COLUMN IF EXISTS auth;
DROP TABLE IF EXISTS tasks.own_mcp_clients;
