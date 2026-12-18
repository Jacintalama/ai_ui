"""Creations: presentations, pages and small tools made in chat (2026-12-08).

The rows (migration 083) and the making. `start` and `change` answer at once
and `make` writes it in the background, because a chat should not wait a minute
for its reply. Everything is scoped to the owner's email.

Design: docs/superpowers/specs/2026-12-08-creations-design.md
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import uuid

import httpx
from sqlalchemy import text

import creation_names as names
import creation_page as page

logger = logging.getLogger("creations")

MODEL = os.environ.get("CREATION_MODEL", "") or "claude-sonnet-5"
#: What the gateway holds back from the credit while a call runs. Without
#: thinking the largest deck measured was about 5,000 tokens.
MAX_TOKENS = int(os.environ.get("CREATION_MAX_TOKENS", "16000"))
#: Measured live 2026-12-11: about half of every answer was hidden thinking.
#: On low, slides took 37 s instead of 133 s and a poster 28 s instead of 82 s,
#: and both looked as good.
EFFORT = os.environ.get("CREATION_EFFORT", "low")
TIMEOUT_S = float(os.environ.get("CREATION_TIMEOUT_S", "300"))

MAX_PER_PERSON = 100
#: Each one is a paid model call.
MAX_PER_DAY = int(os.environ.get("CREATION_MAX_PER_DAY", "30"))
#: A hand-edited doc or sheet is kept whole, for each version it was edited in.
MAX_DATA = 400_000
MAX_ASK = 8000

MAKING, READY, FAILED = "making", "ready", "failed"
LOST = "It was interrupted. Ask for it again."
NOT_MADE = "It could not be made this time. Ask for it again."

_slots = asyncio.Semaphore(4)
_running: set = set()

#: How far each one being made has got, by (id, version), so the page can
#: show real progress rather than a clock. Kept in this process only: the
#: making runs here too, and a restart loses both together.
_progress: dict[tuple[str, int], dict] = {}
_writing: contextvars.ContextVar = contextvars.ContextVar("creation_writing", default=None)
#: About how many characters each kind comes to: the starting guess, only for
#: the bar. Remeasured 2026-12-14 on what low effort (#353) makes: slides
#: 4,200 to 13,500 (median 6,600), a poster about 6,200, a page 8,500. The
#: guess of 2026-12-11 was from before low effort and about twice as long,
#: which is why short pieces stopped near 50% and then jumped to done.
EXPECT = {page.SLIDES: 7000, page.PAGE: 9000, page.DESIGN: 7000, page.DATA: 7500,
          page.DOC: 1000, page.SHEET: 500, page.BOARD: 1200}
#: What each kind really came to lately, in this process (`_learn`). The
#: middle of the last few beats any fixed guess once there are three.
_sizes: dict[str, list[int]] = {}
LEARN_LAST = 9


class Refused(Exception):
    """A sentence for the person."""


async def _run(sql: str, params: dict) -> list[dict]:
    """One statement, committed. A seam."""
    from db import session
    async with session() as s:
        got = await s.execute(text(sql), params)
        rows = [dict(r) for r in got.mappings().all()] if got.returns_rows else []
        await s.commit()
        return rows


def is_id(value) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


# --- reading ----------------------------------------------------------------------

#: Past this a "making" one was lost to a restart: two tries at TIMEOUT_S.
_STATUS = ("CASE WHEN v.status = 'making' AND v.created_at < now() - interval '12 minutes' "
           "THEN 'failed' ELSE v.status END AS status")

_TODAY = ("SELECT count(*) AS n FROM tasks.creation_version v JOIN tasks.creation c "
          "ON c.id = v.creation_id WHERE c.user_email = :e "
          "AND v.created_at > now() - interval '1 day'")


async def list_for(email: str) -> list[dict]:
    """Newest first."""
    return await _run(
        "SELECT c.id::text AS id, c.title, c.kind, c.live_version, c.updated_at, " + _STATUS +
        " FROM tasks.creation c JOIN tasks.creation_version v "
        "ON v.creation_id = c.id AND v.n = c.live_version "
        "WHERE c.user_email = :e ORDER BY c.updated_at DESC", {"e": email})


async def get(email: str, cid: str) -> dict | None:
    if not is_id(cid):
        return None
    rows = await _run(
        "SELECT id::text AS id, title, kind, live_version, data FROM tasks.creation "
        "WHERE id = CAST(:i AS uuid) AND user_email = :e", {"i": cid, "e": email})
    return rows[0] if rows else None


async def versions(cid: str) -> list[dict]:
    """Without the pages themselves, newest first."""
    return await _run(
        "SELECT v.n, v.ask, v.error, v.created_at, " + _STATUS +
        " FROM tasks.creation_version v WHERE v.creation_id = CAST(:i AS uuid) "
        "ORDER BY v.n DESC", {"i": cid})


async def html_of(cid: str, n: int) -> str:
    rows = await _run("SELECT html FROM tasks.creation_version "
                      "WHERE creation_id = CAST(:i AS uuid) AND n = :n", {"i": cid, "n": n})
    return rows[0]["html"] if rows else ""


def pick(rows: list[dict], which: str) -> dict | None:
    """The one they mean: by id, by name, or the newest. `rows` newest first."""
    which = " ".join(str(which or "").lower().split())
    if not which or which in ("latest", "last", "it", "this"):
        return rows[0] if rows else None
    which_id = which.rsplit("/", 1)[-1].split(".")[0]
    for fits in (lambda r: r["id"] == which_id,
                 lambda r: r["title"].lower() == which,
                 lambda r: which in r["title"].lower()):
        for r in rows:
            if fits(r):
                return r
    return None


# --- making -----------------------------------------------------------------------

async def _check_today(email: str) -> None:
    if (await _run(_TODAY, {"e": email}))[0]["n"] >= MAX_PER_DAY:
        raise Refused("That is %d creations and changes in a day, which is the limit. "
                      "Try again tomorrow." % MAX_PER_DAY)


async def start(email: str, kind: str, title: str, ask: str, *, prepared_html: str | None = None) -> dict:
    """A new one; with nothing asked for, an empty one to type in. Returns {"id", "version", "title", "kind"}."""
    await _check_today(email)
    total = await _run("SELECT count(*) AS n FROM tasks.creation WHERE user_email = :e",
                       {"e": email})
    if total[0]["n"] >= MAX_PER_PERSON:
        raise Refused("You have %d creations, which is the limit. Delete one in "
                      "Creations to make another." % MAX_PER_PERSON)
    kind = kind if kind in page.KINDS else page.PAGE
    if prepared_html is None:
        html = "" if ask else page.blank(kind)
    else:
        problem = page.problem(kind, prepared_html)
        if problem:
            raise Refused("Could not save this report because " + problem + ".")
        html = prepared_html
    avoid = await _unasked_names(email, title + "\n" + ask)
    title = " ".join(names.without(title, avoid).split())[:80] or "Untitled"
    cid = str(uuid.uuid4())
    # One statement, so a creation never exists without its first version.
    await _run("WITH made AS (INSERT INTO tasks.creation (id, user_email, title, kind) "
               "VALUES (CAST(:i AS uuid), :e, :t, :k) RETURNING id) "
               "INSERT INTO tasks.creation_version (creation_id, n, ask, html, status) "
               "SELECT id, 1, :a, :h, :s FROM made",
               {"i": cid, "e": email, "t": title, "k": kind, "a": ask, "h": html,
                "s": READY if html else MAKING})
    if not html:
        _spawn(make(cid, 1, kind, ask, "", avoid=avoid, said=_said(email)))
    return {"id": cid, "version": 1, "title": title, "kind": kind}


async def keep(email: str, kind: str, title: str, html: str) -> str:
    """A ready one the platform wrote itself, with no model call (site_sheet.py,
    a website chatbot's chats). Only the total limit applies. Returns the id."""
    problem = page.problem(kind, html)
    if problem:
        raise Refused("Could not keep it because " + problem + ".")
    total = await _run("SELECT count(*) AS n FROM tasks.creation WHERE user_email = :e",
                       {"e": email})
    if total[0]["n"] >= MAX_PER_PERSON:
        raise Refused("You have %d creations, which is the limit." % MAX_PER_PERSON)
    cid = str(uuid.uuid4())
    await _run("WITH made AS (INSERT INTO tasks.creation (id, user_email, title, kind) "
               "VALUES (CAST(:i AS uuid), :e, :t, :k) RETURNING id) "
               "INSERT INTO tasks.creation_version (creation_id, n, ask, html, status) "
               "SELECT id, 1, '', :h, :s FROM made",
               {"i": cid, "e": email, "t": " ".join(title.split())[:80] or "Untitled",
                "k": kind, "h": html, "s": READY})
    return cid


async def change(email: str, row: dict, ask: str) -> dict:
    """The next version of one. Same answer as `start`."""
    await _check_today(email)
    got = await versions(row["id"])
    if got and got[0]["status"] == MAKING:
        raise Refused("It is still being made. Ask again when it is done.")
    full = await get(email, row["id"]) or row
    current = page.with_edits(row["kind"], await html_of(row["id"], row["live_version"]),
                              row["live_version"], full.get("data"))
    n = (got[0]["n"] if got else 0) + 1
    await _run("INSERT INTO tasks.creation_version (creation_id, n, ask) "
               "VALUES (CAST(:i AS uuid), :n, :a)", {"i": row["id"], "n": n, "a": ask})
    # Nothing to change yet means the first try failed: ask for both at once.
    if not current and got:
        ask = got[-1]["ask"] + "\n\n" + ask
    avoid = await _unasked_names(email, ask)
    _spawn(make(row["id"], n, row["kind"], ask, current, avoid=avoid, said=_said(email)))
    return {"id": row["id"], "version": n, "title": row["title"], "kind": row["kind"]}


async def _name_of(email: str) -> str:
    """Their name as Open WebUI has it, or "". A seam."""
    got = await _run('SELECT name FROM public."user" WHERE lower(email) = lower(:e) LIMIT 1',
                     {"e": email})
    return (got[0]["name"] or "") if got else ""


def _said(email: str) -> str | None:
    return names.said_by(email)


async def _unasked_names(email: str, ask: str) -> list[str]:
    """The parts of their own name the brief carries and they never typed
    (creation_names). Never raises: no answer means nothing is taken out."""
    said = _said(email)
    if said is None:
        return []
    try:
        return names.unasked(names.name_words(await _name_of(email)), ask, said)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not read the name of %s", email, exc_info=True)
        return []


def _spawn(coro) -> None:
    """Held, or the loop may drop a task nobody refers to."""
    task = asyncio.get_running_loop().create_task(coro)
    _running.add(task)
    task.add_done_callback(_running.discard)


def progress(cid: str, n: int) -> dict | None:
    """Where version n is: {"stage", "chars", "expect", "attempt"}, or None
    when nothing here is making it. Stages: waiting (for a free slot),
    thinking (asked, nothing written yet), writing, checking."""
    got = _progress.get((cid, n))
    return dict(got) if got else None


def expect_for(kind: str) -> int:
    got = sorted(_sizes.get(kind) or [])
    if len(got) >= 3:
        return got[len(got) // 2]
    return EXPECT.get(kind, 10000)


def _learn(kind: str, chars: int) -> None:
    """Remember how long one really was. Ignores a stub (nothing streamed)."""
    if chars >= 200:
        seen = _sizes.setdefault(kind, [])
        seen.append(chars)
        del seen[:-LEARN_LAST]


def _wrote(key: tuple[str, int], chars: int) -> None:
    p = _progress.get(key)
    if p is None:
        return
    p["chars"] = chars
    if chars and p["stage"] == "thinking":
        p["stage"] = "writing"


async def _ask_model(messages: list[dict]) -> str:
    """One model call. A seam."""
    import fusion_engine
    key = _writing.get()
    extra = {"on_text": lambda chars: _wrote(key, chars)} if key else {}
    async with httpx.AsyncClient() as client:
        return await fusion_engine.call_model(MODEL, messages, max_tokens=MAX_TOKENS,
                                              timeout_s=TIMEOUT_S, client=client,
                                              effort=EFFORT or None, **extra)


def _stage(key: tuple[str, int], stage: str, **more) -> None:
    p = _progress.get(key)
    if p is not None:
        p.update(stage=stage, **more)


async def make(cid: str, n: int, kind: str, ask: str, current: str, *,
               avoid: list[str] | tuple = (), said: str | None = None) -> None:
    """Write version n and say how it went. Never raises.

    `avoid` is the parts of the asker's own name they never typed: out of
    the brief, checked for in the page, a second try if it is there, and
    taken out of the words if the second try still shows it."""
    avoid = list(avoid)
    brief = names.without(ask, avoid)
    key = (cid, n)
    _progress[key] = {"stage": "waiting", "chars": 0, "attempt": 1,
                      "expect": expect_for(kind)}
    _writing.set(key)
    try:
        async with _slots:
            _stage(key, "thinking")
            html = page.html_from(await _ask_model(page.prompt(kind, brief, current)))
            _stage(key, "checking")
            wrong = (page.problem(kind, html, generated=True)
                     or names.problem(html, avoid, brief, said))
            if wrong:
                _learn(kind, _progress[key]["chars"])
                _stage(key, "thinking", chars=0, attempt=2)
                html = page.html_from(await _ask_model(
                    page.prompt(kind, brief, current, wrong)))
                _stage(key, "checking")
                wrong = page.problem(kind, html, generated=True)
            _learn(kind, _progress[key]["chars"])
        html = names.scrub_html(html, avoid) if not wrong else html
        if wrong:
            logger.warning("creation %s v%d: %s", cid, n, wrong)
            await _fail(cid, n)
            return
        # PostgreSQL's text holds no NUL, and one would lose the whole page.
        await _run("UPDATE tasks.creation_version SET html = :h, status = 'ready' "
                   "WHERE creation_id = CAST(:i AS uuid) AND n = :n",
                   {"h": html.replace("\x00", ""), "i": cid, "n": n})
        await _run("UPDATE tasks.creation SET live_version = :n, updated_at = now(), "
                   "title = CASE WHEN title = 'Untitled' THEN :t ELSE title END "
                   "WHERE id = CAST(:i AS uuid)",
                   {"n": n, "i": cid, "t": page.title_in(html) or "Untitled"})
    except Exception:                                       # noqa: BLE001
        logger.warning("creation %s v%d could not be made", cid, n, exc_info=True)
        try:
            await _fail(cid, n)
        except Exception:                                   # noqa: BLE001
            logger.warning("creation %s: could not write that down", cid, exc_info=True)
    finally:
        _progress.pop(key, None)


async def _fail(cid: str, n: int) -> None:
    await _run("UPDATE tasks.creation_version SET status = 'failed', error = :x "
               "WHERE creation_id = CAST(:i AS uuid) AND n = :n",
               {"x": NOT_MADE, "i": cid, "n": n})


# --- keeping ----------------------------------------------------------------------

async def use_version(cid: str, n: int) -> bool:
    return bool(await _run(
        "UPDATE tasks.creation SET live_version = :n, updated_at = now() "
        "WHERE id = CAST(:i AS uuid) AND EXISTS (SELECT 1 FROM tasks.creation_version "
        "WHERE creation_id = CAST(:i AS uuid) AND n = :n AND status = 'ready') "
        "RETURNING 1 AS ok", {"n": n, "i": cid}))


async def save_data(cid: str, data: dict) -> None:
    kept = json.dumps({str(k).replace("\x00", ""): str(v).replace("\x00", "")
                       for k, v in data.items()})
    if len(kept) > MAX_DATA:
        raise Refused("That is more than a creation can remember.")
    await _run("UPDATE tasks.creation SET data = CAST(:d AS jsonb) "
               "WHERE id = CAST(:i AS uuid)", {"d": kept, "i": cid})


async def delete(cid: str) -> None:
    await _run("DELETE FROM tasks.creation WHERE id = CAST(:i AS uuid)", {"i": cid})
