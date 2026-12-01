"""Shared pytest fixtures."""
import base64
import os
import pathlib
import sys
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Make app modules importable from tests/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# And make THIS file importable by name, so the handful of tests that need a
# shared helper can say `from conftest import ...` rather than each carrying
# its own copy. pytest loads conftest as a plugin, which shares fixtures but
# not plain functions.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Ensure tests that don't touch the DB can be collected without DATABASE_URL set.
# Must happen BEFORE importing db — db.py captures DATABASE_URL at import time,
# and an empty URL makes session() raise (every session-touching route 500s).
# The db_session fixture still needs a real DATABASE_URL in env (CI sets it)
# because that's when a connection is opened.
os.environ.setdefault("DATABASE_URL", "postgresql://nobody@nowhere/nobody")

# A one-click sign-in finishes only in the browser that started it
# (connect_lock.py). Most tests drive a callback as a plain function with no
# browser, so the suite runs with the lock off; tests/test_connect_lock.py
# turns it on and goes through the real routes. Production has it on.
os.environ.setdefault("CONNECT_LOCK", "0")

# Same reasoning for the fernet key: crypto_utils raises at IMPORT time when
# AIUI_FERNET_KEY is unset, and routes_projects imports it (export feature,
# b627b88be), so any test transitively importing routes_projects needed the key
# just to be COLLECTED. Eight files carried their own setdefault; in a full run
# the alphabetically-first one set it and every later file passed BY ACCIDENT,
# while running a single file failed. setdefault, so the container's real key
# always wins — this only ever supplies a dummy for local collection.
os.environ.setdefault(
    "AIUI_FERNET_KEY",
    base64.urlsafe_b64encode(b"aiui-test-key-not-a-real-secret!").decode(),
)

from db import init_db  # noqa: E402
import agent_activity  # noqa: E402

# Use the same DB as the running app — DATABASE_URL is set in the container env.
RAW_DB_URL = os.environ["DATABASE_URL"]
SQLA_DB_URL = RAW_DB_URL.replace("postgresql://", "postgresql+asyncpg://")


@pytest.fixture(autouse=True)
def _no_agent_step_recording(monkeypatch):
    """Mute agent_activity.record_step everywhere, by default.

    DATABASE_URL above is deliberately a bogus host so DB-less tests can be
    collected at all. That means any test that drives the agent tool loop
    without patching agent_activity itself pays a real DNS-lookup timeout
    (~2s) per tool call for bookkeeping it never asked to exercise — and
    there are several such files. A test that genuinely wants to verify
    recording repatches record_step inside its own body; since that runs
    after this fixture's setup on the same monkeypatch object, its patch
    simply wins for that test, and monkeypatch unwinds both in the right
    order afterward.
    """
    async def _noop(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(agent_activity, "record_step", _noop)


@pytest.fixture(autouse=True)
def _no_typesafe_key(monkeypatch):
    """No test reaches Jev unless it sets the key itself.

    The tasks container carries the real TYPESAFE_API_KEY, and any test that
    drives a team round without stubbing agent_decider.decide would call
    TypeSafe and write a decision row there. With the key gone, decide()
    returns None before any call (see test_agent_decider for the tests that
    set a key of their own).
    """
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)


@pytest_asyncio.fixture
async def db_session():
    """Initialize the global session maker on the current event loop, then
    yield a clean session with truncated tables."""
    # AIUI_SKIP_DB=1 turns the database tier into skips rather than errors,
    # so the rest of the suite can run and be judged where there is no
    # Postgres: a laptop without the container, or the no-database job in
    # CI (.github/workflows/ci.yml). Without it every db_session test
    # errors at setup on asyncpg.connect, which is the ~130 errors
    # CLAUDE.md tells a contributor to expect locally.
    if os.environ.get("AIUI_SKIP_DB") == "1":
        pytest.skip("AIUI_SKIP_DB=1: the database tier is not run here")
    # Initializing per-test (rather than once per session) avoids asyncpg's
    # "future attached to different loop" errors when pytest-asyncio creates
    # a fresh event loop per test function.
    # The app's lazy db.session() maker binds its engine to the first event
    # loop that used it. pytest-asyncio gives every test a fresh loop, so a
    # maker left over from a previous test poisons this one with cross-loop
    # RuntimeErrors. Abandon it (closing would touch the dead loop) and let
    # init_db() rebuild it on this test's loop.
    import db as _db
    _db._engine = None
    _db._session_maker = None
    await init_db()
    engine = create_async_engine(SQLA_DB_URL)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    # SAFETY: refuse to TRUNCATE on a database that holds real user data.
    # On 2026-04-27 a careless `pytest` against the live tasks container with
    # AIUI_TEST_DB=1 wiped 9 production projects, all chat history, and all
    # Supabase OAuth tokens — recoverable from disk for items, gone for the
    # rest. The override flag now requires BOTH:
    #   1. AIUI_TEST_DB=1 explicitly set, AND
    #   2. The database name contains "test" (e.g. openwebui_test, test_aiui).
    # The "real project rows" count check still gates non-override runs.
    async with engine.begin() as conn:
        existing = (await conn.execute(text(
            "SELECT COUNT(*) FROM tasks.items "
            "WHERE built_app_slug IS NOT NULL AND built_app_slug NOT IN ('alpha','beta')"
        ))).scalar() or 0
        if os.environ.get("AIUI_TEST_DB") == "1":
            db_url_lower = (os.environ.get("DATABASE_URL") or "").lower()
            if "test" not in db_url_lower:
                raise RuntimeError(
                    "Refusing to TRUNCATE — AIUI_TEST_DB=1 is set but DATABASE_URL "
                    f"({db_url_lower!r}) doesn't look like a test database "
                    "(name must contain 'test'). Use a dedicated test DB."
                )
        elif existing > 0:
            raise RuntimeError(
                f"Refusing to TRUNCATE — database has {existing} real project rows. "
                "Set AIUI_TEST_DB=1 AND point DATABASE_URL at a test DB."
            )
        await conn.execute(text(
            "TRUNCATE tasks.items, tasks.executions, "
            "tasks.published_apps, tasks.project_members, "
            "tasks.project_supabase, tasks.chat_history, "
            "tasks.video_job_versions, tasks.video_jobs CASCADE"
        ))
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session_nondestructive():
    """A real session that TRUNCATES nothing.

    `db_session` above wipes eight tables to give a test a blank database. That
    is the right tool for a test that needs to count every row, and it is why
    the safety guard exists, but it also means such a test can only ever run
    against a database nobody minds losing.

    Most tests do not need a blank database. They need a session, and they
    create rows they can identify and delete themselves. Those tests were
    borrowing `db_session` purely for the session, inheriting a TRUNCATE they
    never wanted, and were therefore refused on any real database. Fifteen of
    them had consequently never executed anywhere.

    This fixture has no guard because it destroys nothing. A test using it must
    delete exactly the rows it created, matched on a value it chose, which is
    the same rule the repository already applies to anything touching the live
    database.
    """
    # Same loop-binding dance as db_session: the app's lazy maker binds its
    # engine to the first event loop that touches it, and pytest-asyncio hands
    # every test a fresh loop, so a maker left from a previous test poisons
    # this one with cross-loop errors.
    import db as _db
    _db._engine = None
    _db._session_maker = None
    await init_db()
    engine = create_async_engine(SQLA_DB_URL)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def fake_meeting_id() -> uuid.UUID:
    return uuid.uuid4()


from repo_checkout import repo_root_or_skip  # noqa: E402,F401  (re-exported for `from conftest import`)
