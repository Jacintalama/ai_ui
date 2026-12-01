"""Keep a person's chat text out of the access log (2026-12-01).

uvicorn logs every request line, query string included, and those lines go
to docker logs and to Loki for a week. The Knowledge Graph Memory filter used
to send the person's latest message as ``?q=`` on /graph/mine/context, so
chat messages, and the memory step's text with the facts it remembers, sat
in the logs word for word.

Callers now send the text in a POST body. This filter is the second layer:
on that path the query string is replaced with ``[hidden]``, so a caller
still on GET (an old filter row, the bot mid-deploy) leaks nothing either.
Every other request line is logged exactly as before.
"""
from __future__ import annotations

import logging

#: Paths whose query string can carry a person's own words.
PRIVATE_PATHS = ("/graph/mine/context", "/api/tasks/graph/mine/context")


def _hide(path: str) -> str:
    base, sep, _query = path.partition("?")
    if sep and base in PRIVATE_PATHS:
        return base + "?[hidden]"
    return path


class RedactQuery(logging.Filter):
    """For uvicorn.access: its records carry (client, method, path, version,
    status) as args. Anything of another shape passes untouched."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            hidden = _hide(args[2])
            if hidden != args[2]:
                record.args = args[:2] + (hidden,) + args[3:]
        return True
