"""The store's new parts for signing in (migration 076).

A fake asyncpg connection records every query, so these run anywhere; the
SQL itself is proved on the box when db.py runs the migration.
"""
import json
import os
import pathlib

import pytest

os.environ.setdefault("AIUI_FERNET_KEY",
                      "SFNQQkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE=")

import crypto_utils  # noqa: E402
import own_mcp_store as S  # noqa: E402

MIGRATIONS = pathlib.Path(__file__).resolve().parents[1] / "migrations"


class FakeConn:
    def __init__(self, answers=None):
        self.sent = []
        self.answers = list(answers or [])

    def _next(self):
        return self.answers.pop(0) if self.answers else None

    async def fetchval(self, sql, *args):
        self.sent.append(("fetchval", sql, args))
        return self._next()

    async def fetchrow(self, sql, *args):
        self.sent.append(("fetchrow", sql, args))
        return self._next()

    async def fetch(self, sql, *args):
        self.sent.append(("fetch", sql, args))
        return self._next() or []

    async def execute(self, sql, *args):
        self.sent.append(("execute", sql, args))
        return self._next() or "UPDATE 1"

    async def close(self):
        pass


@pytest.fixture
def conn(monkeypatch):
    c = FakeConn()

    async def connect():
        return c
    monkeypatch.setattr(S, "_connect", connect)
    return c


async def test_secrets_of_returns_every_field(conn):
    blob = crypto_utils.encrypt(json.dumps(
        {"url": "https://mcp.notion.com/mcp", "token": "at", "refresh_token": "rt",
         "expires_at": 123}))
    conn.answers = [blob]
    got = await S.secrets_of("A@x.com", "id1")
    assert got["refresh_token"] == "rt" and got["expires_at"] == 123
    assert conn.sent[0][2] == ("a@x.com", "id1")


async def test_add_with_secrets_encrypts_the_whole_dict_and_sets_auth(conn):
    conn.answers = ["new-id"]
    values = {"url": "https://mcp.notion.com/mcp", "token": "at",
              "refresh_token": "rt"}
    sid = await S.add("a@x.com", "notion", "Notion", "mcp.notion.com",
                      values["url"], "at", [], auth="oauth", secrets=values)
    assert sid == "new-id"
    _, sql, args = conn.sent[0]
    assert "auth" in sql and "oauth" in args
    blob = next(a for a in args if isinstance(a, str) and a.startswith("gAAAA"))
    assert json.loads(crypto_utils.decrypt(blob)) == values


async def test_add_without_secrets_is_a_token_row(conn):
    conn.answers = ["id"]
    await S.add("a@x.com", "acme", "Acme", "h", "https://h/mcp", "tok", [])
    _, sql, args = conn.sent[0]
    assert "token" in args


async def test_set_secrets_writes_the_whole_dict_for_that_person(conn):
    assert await S.set_secrets("A@x.com", "id1", {"url": "u", "token": "t2"})
    _, sql, args = conn.sent[0]
    assert "WHERE email = $1" in sql and args[0] == "a@x.com" and args[1] == "id1"
    assert json.loads(crypto_utils.decrypt(args[2])) == {"url": "u", "token": "t2"}


async def test_set_login_touches_only_login_ok(conn):
    await S.set_login("a@x.com", "id1", False)
    _, sql, args = conn.sent[0]
    assert "login_ok = $3" in sql and "check_ok" not in sql and args[2] is False


async def test_set_tools_does_not_touch_login_ok(conn):
    await S.set_tools("a@x.com", "id1", [])
    assert "login_ok" not in conn.sent[0][1]


async def test_signed_in_hosts_filters_on_auth_and_login_ok(conn):
    conn.answers = [[{"host": "mcp.notion.com"}]]
    assert await S.signed_in_hosts("A@x.com") == {"mcp.notion.com"}
    _, sql, args = conn.sent[0]
    assert "auth = 'oauth'" in sql and "login_ok" in sql and args == ("a@x.com",)


async def test_find_by_url_matches_the_decrypted_address_for_that_person(conn):
    blob = crypto_utils.encrypt(json.dumps({"url": "https://mcp.notion.com/mcp",
                                            "token": "t"}))
    other = crypto_utils.encrypt(json.dumps({"url": "https://x/mcp", "token": "t"}))
    conn.answers = [[{"id": "1", "slug": "x", "label": "X", "host": "x", "tools": [],
                      "check_ok": True, "fails": 0, "checked_at": None,
                      "auth": "token", "login_ok": True, "secrets_encrypted": other},
                     {"id": "2", "slug": "notion", "label": "Notion",
                      "host": "mcp.notion.com", "tools": [], "check_ok": True,
                      "fails": 0, "checked_at": None, "auth": "oauth",
                      "login_ok": True, "secrets_encrypted": blob}]]
    row = await S.find_by_url("a@x.com", "https://mcp.notion.com/mcp")
    assert row["id"] == "2" and "secrets_encrypted" not in row


async def test_client_for_decrypts_the_registration(conn):
    conn.answers = [{"redirect_uri": "https://r/cb", "secrets_encrypted":
                     crypto_utils.encrypt(json.dumps({"client_id": "c1",
                                                      "client_secret": ""}))}]
    assert await S.client_for("https://mcp.notion.com") == {
        "redirect_uri": "https://r/cb", "client_id": "c1", "client_secret": ""}


async def test_save_client_reads_the_winner_after_a_lost_insert(conn):
    winner = {"redirect_uri": "https://r/cb", "secrets_encrypted":
              crypto_utils.encrypt(json.dumps({"client_id": "first",
                                               "client_secret": ""}))}
    conn.answers = ["UPDATE 0", "INSERT 0 0", winner]
    got = await S.save_client("https://mcp.notion.com", "https://r/cb",
                              {"client_id": "second", "client_secret": ""})
    assert got["client_id"] == "first"
    assert any("ON CONFLICT (issuer) DO NOTHING" in s for _, s, _a in conn.sent)


async def test_save_client_replaces_a_stale_redirect(conn):
    fresh = {"redirect_uri": "https://new/cb", "secrets_encrypted":
             crypto_utils.encrypt(json.dumps({"client_id": "c2",
                                              "client_secret": ""}))}
    conn.answers = ["DELETE 1", "INSERT 0 1", fresh]
    got = await S.save_client("https://mcp.notion.com", "https://new/cb",
                              {"client_id": "c2", "client_secret": ""})
    assert got["client_id"] == "c2"
    assert "redirect_uri <> $2" in conn.sent[0][1]


def test_migration_076_adds_the_table_and_columns():
    text = (MIGRATIONS / "076_own_mcp_oauth.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS tasks.own_mcp_clients" in text
    assert "ADD COLUMN IF NOT EXISTS auth TEXT NOT NULL DEFAULT 'token'" in text
    assert "ADD COLUMN IF NOT EXISTS login_ok BOOLEAN NOT NULL DEFAULT TRUE" in text
    assert (MIGRATIONS / "rollbacks" / "076_own_mcp_oauth.down.sql").exists()


async def test_forget_client_deletes_only_that_client(conn):
    blob = crypto_utils.encrypt(json.dumps({"client_id": "cid", "client_secret": ""}))
    conn.answers = [{"redirect_uri": "r", "secrets_encrypted": blob}]
    await S.forget_client("https://mcp.notion.com", "cid")
    _, sql, args = conn.sent[1]
    assert "DELETE FROM tasks.own_mcp_clients" in sql
    assert args == ("https://mcp.notion.com", blob)


async def test_forget_client_keeps_a_newer_registration(conn):
    blob = crypto_utils.encrypt(json.dumps({"client_id": "newer", "client_secret": ""}))
    conn.answers = [{"redirect_uri": "r", "secrets_encrypted": blob}]
    await S.forget_client("https://mcp.notion.com", "cid")
    assert not any("DELETE" in sql for _, sql, _a in conn.sent)


async def test_set_auth_sets_the_kind_for_that_person(conn):
    await S.set_auth("A@x.com", "id1", "oauth")
    _, sql, args = conn.sent[0]
    assert "auth = $3" in sql and args == ("a@x.com", "id1", "oauth")
