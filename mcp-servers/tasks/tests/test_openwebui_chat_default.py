"""Exercise the Open WebUI default repair against its PostgreSQL config schema."""

import json
import os

import asyncpg
import pytest

from conftest import repo_root_or_skip

BACKFILL = (repo_root_or_skip() / "scripts" / "backfill_openwebui_chat_default.sql")

pytestmark = pytest.mark.skipif(os.environ.get("AIUI_SKIP_DB") == "1",
                                reason="requires PostgreSQL")


@pytest.fixture
async def webui_config():
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        # Make only this session's temporary config table visible to the script.
        await conn.execute("SET search_path TO pg_temp")
        yield conn
    finally:
        await conn.close()


@pytest.mark.parametrize(("previous", "expected"), [
    (None, "auto_router.auto"),
    ("", "auto_router.auto"),
    ("auto_router.auto", "auto_router.auto"),
    ("another-model,second-model", "another-model,second-model"),
])
async def test_backfill_only_replaces_an_empty_chat_default(webui_config, previous, expected):
    await webui_config.execute("""
        CREATE TEMP TABLE config (
            key text PRIMARY KEY,
            value json NOT NULL,
            updated_at bigint
        )
    """)
    await webui_config.execute("""
        INSERT INTO config (key, value, updated_at) VALUES
            ('ui.default_models', $1::json, 1),
            ('ui.default_pinned_models', 'null', 1)
    """, json.dumps(previous))

    await webui_config.execute(BACKFILL.read_text(encoding="utf-8"))

    rows = await webui_config.fetch("SELECT key, value, updated_at FROM config")
    assert {row["key"]: json.loads(row["value"]) for row in rows} == {
        "ui.default_models": expected,
        "ui.default_pinned_models": None,
    }
    changed = {row["key"] for row in rows if row["updated_at"] != 1}
    assert changed == ({"ui.default_models"} if previous != expected else set())


async def test_backfill_allows_a_fresh_install_to_seed_its_own_config(webui_config):
    await webui_config.execute(BACKFILL.read_text(encoding="utf-8"))

    assert await webui_config.fetchval("SELECT to_regclass('config')") is None
