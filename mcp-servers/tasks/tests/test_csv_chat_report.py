import importlib.util

import httpx
import pytest
from conftest import repo_root_or_skip


def load_pipe():
    path = repo_root_or_skip() / "open-webui-functions" / "auto_router_pipe.py"
    spec = importlib.util.spec_from_file_location("csv_report_pipe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_attached_csv_reaches_report_route_from_normal_main_chat(monkeypatch):
    mod = load_pipe()
    pipe = mod.Pipe()
    user = {"id": "member", "email": "member@example.com"}
    async def owned(file_id, user_id):
        assert (file_id, user_id) == ("f1", "member")
        return ("work.csv", b"status\nopen\nclosed\n")
    monkeypatch.setattr(mod, "_owned_csv", owned)
    def request(req):
        assert req.url.path.endswith("/creations/from-csv") and req.url.params["kind"] == "slides"
        assert req.headers["x-user-email"] == user["email"] and b"closed" in req.content
        return httpx.Response(200, json={"id": "demo", "version": 1})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda **kw: real_client(
        transport=httpx.MockTransport(request), **kw))
    response = await pipe.pipe({"messages": [{"role": "user", "content": "Make slides from this CSV"}]},
                               __metadata__={"files": [{"type": "file", "name": "work.csv", "id": "f1"}]},
                               __user__=user)
    assert "[aiui-artifact]: #creation/demo.1" in response


@pytest.mark.parametrize("prompt", ["What does CSV mean?", "Make a dashboard about my GitHub PRs"])
def test_other_chat_requests_keep_their_normal_route(prompt):
    mod = load_pipe()
    assert not mod._csv_report_kind(prompt)


@pytest.mark.parametrize(("text", "kind"), [("Make a dashboard", "data"),
                                            ("Please create a presentation.", "slides")])
def test_attachment_is_the_implicit_source_of_a_plain_report_request(text, kind):
    assert load_pipe()._csv_report_kind(text) == kind


@pytest.mark.asyncio
async def test_inaccessible_csv_does_not_fall_back_to_unverified_numbers(monkeypatch):
    mod = load_pipe()
    async def not_owned(file_id, caller):
        assert caller == "viewer"
        return None
    monkeypatch.setattr(mod, "_owned_csv", not_owned)
    out = await mod.Pipe()._csv_report([{"type":"file","id":"f","name":"work.csv"}], "data",
                                      {"id":"viewer","email":"viewer@example.com"})
    assert "attach" in out and "#creation/" not in out
