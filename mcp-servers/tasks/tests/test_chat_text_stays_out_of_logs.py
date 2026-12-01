"""A person's chat text never lands in the server's logs (2026-12-01).

The Knowledge Graph Memory filter runs before the model and asks tasks for
the context that fits the person's latest message. It sent that message as
?q= on a GET, and uvicorn's access log records every URL, so chat messages
(and the memory step's text, which carries remembered facts) sat in the
docker logs and in Loki for a week. Measured: 6 such lines in a day.

Two layers: the text travels in a POST body, and the access log hides the
query string on this path, so a caller still on GET leaks nothing either.
"""
import importlib.util
import logging
import os
import pathlib

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import access_log_privacy
import routes_knowledge_graph as KG

FILTER_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                           "open-webui-functions", "knowledge_graph_memory_filter.py")
SECRET_TEXT = "my bank card is UnionBank and my phone is a realme 9"


# --- the route takes the text in a body --------------------------------------

@pytest.fixture
def client(monkeypatch):
    seen = []

    async def context_for(email, q="", limit=6, include_team=False):
        seen.append((email, q, limit, include_team))
        return {"context": "ctx", "count": 1, "used": True, "mode": "x"}
    monkeypatch.setattr(KG, "context_for", context_for)
    app = FastAPI()
    app.include_router(KG.router)
    app.include_router(KG.router, prefix="/api/tasks")
    with TestClient(app) as c:
        yield c, seen


def test_post_takes_the_text_in_the_body(client):
    c, seen = client
    r = c.post("/graph/mine/context", headers={"X-User-Email": "a@x.com"},
               json={"q": SECRET_TEXT, "limit": 3})
    assert r.status_code == 200 and r.json()["context"] == "ctx"
    assert seen == [("a@x.com", SECRET_TEXT, 3, False)]


def test_post_works_on_the_public_mount_too(client):
    c, seen = client
    r = c.post("/api/tasks/graph/mine/context", headers={"X-User-Email": "a@x.com"},
               json={"q": "portfolio"})
    assert r.status_code == 200 and seen[-1][1:3] == ("portfolio", 6)


def test_post_without_a_person_is_refused(client):
    c, seen = client
    r = c.post("/graph/mine/context", json={"q": "x"})
    assert r.status_code in (401, 403) and seen == []


# --- the access log hides the text, whatever the caller does ---------------------

def _record(path):
    return logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                             '%s - "%s %s HTTP/%s" %d',
                             ("172.22.0.17:43928", "GET", path, "1.1", 200), None)


@pytest.mark.parametrize("path", [
    "/graph/mine/context?q=" + SECRET_TEXT.replace(" ", "+") + "&limit=6",
    "/api/tasks/graph/mine/context?q=" + SECRET_TEXT.replace(" ", "+"),
])
def test_the_access_log_hides_the_query_on_the_context_path(path):
    rec = _record(path)
    assert access_log_privacy.RedactQuery().filter(rec) is True
    line = rec.getMessage()
    assert "realme" not in line and "UnionBank" not in line
    assert "/graph/mine/context?[hidden]" in line and "200" in line


def test_other_paths_are_logged_as_they_were():
    rec = _record("/schedules?page=2")
    access_log_privacy.RedactQuery().filter(rec)
    assert "/schedules?page=2" in rec.getMessage()


def test_a_record_of_another_shape_is_left_alone():
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                            "plain %s", ("x",), None)
    assert access_log_privacy.RedactQuery().filter(rec) is True
    assert rec.getMessage() == "plain x"


def test_main_installs_the_filter_on_the_access_logger():
    src = (pathlib.Path(__file__).resolve().parents[1] / "main.py").read_text(
        encoding="utf-8")
    lines = [line.split("#")[0].strip() for line in src.splitlines()]
    assert lines.count('logging.getLogger("uvicorn.access").addFilter('
                       'access_log_privacy.RedactQuery())') == 1


# --- the filter sends the text in a body -------------------------------------------

def _filter():
    spec = importlib.util.spec_from_file_location("kg_filter", FILTER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Filter()


@respx.mock
async def test_the_memory_filter_posts_the_text_and_never_puts_it_in_the_url():
    f = _filter()
    route = respx.post("http://tasks:8210/graph/mine/context").mock(
        return_value=httpx.Response(200, json={"context": "personal knowledge graph: x"}))
    body = {"messages": [{"role": "user", "content": SECRET_TEXT}]}
    out = await f.inlet(body, {"email": "a@x.com"})
    req = route.calls.last.request
    assert "realme" not in str(req.url) and req.url.query == b""
    import json
    assert json.loads(req.content) == {"q": SECRET_TEXT, "limit": 6}
    assert req.headers["X-User-Email"] == "a@x.com"
    assert out["messages"][0]["role"] == "system"
