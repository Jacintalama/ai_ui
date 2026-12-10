"""Files a tool made in the main chat, and the download link under the reply
(2026-12-10).

The Word, PDF, PowerPoint and Excel tools (documents_tool, excel_creator) answer
with the file INSIDE an HTML download link, ``<a href="data:...;base64,...">``.
Open WebUI shows that HTML when it runs the tool itself. The main chat's
assistant runs it here (agent_tools._run_native), so the HTML went to the model
as text, the whole file with it, and the person got no download: the reply said
"Download it above" over nothing.

So ``keep`` takes each file out of a tool's answer, stores it
(``tasks.made_file``, migration 084) and gives the model a short line instead;
the main chat route opens ``collecting()`` and ``with_links`` puts one Download
link per file under the last answer. The link is the service's, never the
model's. Only the owner can open it (routes_made_files).
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import contextvars
import html
import logging
import re
import uuid

from sqlalchemy import text

logger = logging.getLogger("made_files")

#: Bigger than any document these tools make; a file past it stays as it was.
MAX_BYTES = 15 * 1024 * 1024
ROUTE = "/api/tasks/made-files/"

_DATA_LINK = re.compile(
    r'<a\s+href="data:([\w.+/-]+);base64,([A-Za-z0-9+/=\s]+)"\s+download="([^"]*)"[^>]*>.*?</a>',
    re.IGNORECASE | re.DOTALL)
_WEB_LINK = re.compile(r'<a\s+href="(https?://[^"]+)"[^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")

TOLD = ("(The file is made. The person gets its Download link under your reply, "
        "added for you: do not write a link, and do not say it is above.)")

_kept: contextvars.ContextVar = contextvars.ContextVar("made_files_kept", default=None)


def found(result) -> list[tuple[str, str, bytes]]:
    """(filename, mime, bytes) for each file inside `result`. Pure."""
    out = []
    if not isinstance(result, str) or "data:" not in result:
        return out
    for m in _DATA_LINK.finditer(result):
        try:
            data = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
        except (binascii.Error, ValueError):
            continue
        if data and len(data) <= MAX_BYTES:
            out.append((safe_name(html.unescape(m.group(3))), m.group(1).lower(), data))
    return out


def for_model(result: str) -> str:
    """`result` with every file link replaced by TOLD and the rest as plain
    text, web links kept as markdown. Pure."""
    s = _DATA_LINK.sub(" " + TOLD + " ", result)
    s = _WEB_LINK.sub(lambda m: "[%s](%s)" % (_TAG.sub("", m.group(2)).strip(), m.group(1)), s)
    s = html.unescape(_TAG.sub(" ", s))
    return " ".join(s.split())


def safe_name(name: str) -> str:
    """A filename fit for a link's text and a download header."""
    name = re.sub(r"[^\w .()-]+", "_", str(name or "")).strip(" ._") or "file"
    return name[:120]


def link(file_id: str, filename: str) -> str:
    return "[Download %s](%s%s)" % (filename, ROUTE, file_id)


async def _run(sql: str, params: dict) -> list[dict]:
    """One statement, committed. A seam."""
    from db import session
    async with session() as s:
        got = await s.execute(text(sql), params)
        rows = [dict(r) for r in got.mappings().all()] if got.returns_rows else []
        await s.commit()
        return rows


async def keep(email: str, result) -> str:
    """`result` as the model should see it, with each file in it stored for
    `email` and noted for the reply's links. Outside ``collecting()``, or on
    any failure, `result` comes back unchanged. Never raises."""
    kept = _kept.get()
    if kept is None or not email:
        return result
    try:
        files = found(result)
        if not files:
            return result
        saved = []
        for name, mime, data in files:
            fid = str(uuid.uuid4())
            await _run("INSERT INTO tasks.made_file (id, user_email, filename, mime, data) "
                       "VALUES (CAST(:i AS uuid), :e, :n, :m, :d)",
                       {"i": fid, "e": email, "n": name, "m": mime, "d": data})
            saved.append((fid, name))
        kept.extend(saved)
        return for_model(result)
    except Exception:                                       # noqa: BLE001
        logger.warning("a made file could not be kept; the tool's answer goes as it was",
                       exc_info=True)
        return result


async def get(email: str, file_id: str) -> dict | None:
    try:
        uuid.UUID(str(file_id))
    except ValueError:
        return None
    rows = await _run("SELECT filename, mime, data FROM tasks.made_file "
                      "WHERE id = CAST(:i AS uuid) AND user_email = :e",
                      {"i": file_id, "e": email})
    return rows[0] if rows else None


@contextlib.contextmanager
def collecting():
    """A fresh list for this request; ``keep`` appends (id, filename)."""
    kept: list = []
    token = _kept.set(kept)
    try:
        yield kept
    finally:
        _kept.reset(token)


def with_links(answer: str, kept: list) -> str:
    """`answer` with a Download link per kept file under it, any link to a
    file a model copied taken out first. Pure."""
    s = re.sub(r"\[[^\]]*\]\(" + re.escape(ROUTE) + r"[0-9a-f-]+\)", "", str(answer or ""))
    s = s.rstrip()
    lines = [link(fid, name) for fid, name in kept]
    if not lines:
        return s
    return (s + "\n\n" if s else "") + "\n\n".join(lines)
