"""Connected Creations read GitHub as the caller and count the returned rows."""
from io import BytesIO
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import agent_routing
import agent_artifacts
import creation_office
import creations
import mytools
import routes_creations
from test_creations import _tool


BASE = "/api/tasks/creations"
ME = {"X-User-Email": "Ana@example.com"}


@pytest.fixture
def connected(monkeypatch):
    app = FastAPI()
    app.include_router(routes_creations.router, prefix="/api/tasks")
    requests, writes = [], []
    response = {"status": 200, "rows": []}

    def vendor(request):
        requests.append(request)
        if response["rows"] is None:
            return httpx.Response(response["status"], content=b"no JSON")
        return httpx.Response(response["status"], json=response["rows"])

    async def secret(email, provider):
        return {"token": "ana-test-token"} if (email, provider) == ("ana@example.com", "github") else {}

    async def sql(statement, params):
        if "count(*)" in statement:
            return [{"n": 0}]
        writes.append(params)
        return []

    real_client = httpx.AsyncClient
    monkeypatch.setattr(mytools.httpx, "AsyncClient", lambda **kw: real_client(
        transport=httpx.MockTransport(vendor), **kw))
    monkeypatch.setattr(mytools, "_secrets_for", secret)
    monkeypatch.setattr(mytools.H, "note", AsyncMock())
    monkeypatch.setattr(creations, "_run", sql)
    def no_model(coroutine):
        coroutine.close()
        raise AssertionError("unexpected model generation")

    monkeypatch.setattr(creations, "_spawn", no_model)
    with TestClient(app) as client:
        yield client, response, requests, writes


def pr(number, state="open", merged_at=None):
    return {"number": number, "title": "Pull request " + str(number), "state": state,
            "merged_at": merged_at}


def test_chat_maker_uses_the_user_connection_and_saves_a_ready_report(connected):
    client, response, requests, writes = connected
    response["rows"] = [pr(8), pr(7, "closed", "2026-12-02T10:00:00Z"), pr(4, "closed")]
    result = client.post(BASE, headers=ME, json={"what": "Make me a dashboard of pull requests in acme/widget."})
    assert result.status_code == 200, result.text
    assert result.json()["kind"] == "data"
    assert len(requests) == len(writes) == 1
    sent = requests[0]
    assert str(sent.url).split("?")[0] == "https://api.github.com/repos/acme/widget/pulls"
    assert sent.method == "GET" and sent.headers["Authorization"] == "Bearer ana-test-token"
    assert dict(sent.url.params) == {"per_page": "26", "state": "all", "sort": "created", "direction": "desc"}
    assert "ana@example.com" in writes[0].values()
    assert "ready" in writes[0].values()
    assert "acme/widget" in str(writes[0]) and "Merged" in str(writes[0])


@pytest.mark.parametrize("what", [
    "Make a spreadsheet of pull requests in acme/widget",
    "Make an Excel file of the PRs in acme/widget",
    "Build a dashboard of pull requests in acme/widget",
    "Show me a chart of GitHub pull requests in acme/widget",
    "Make a PowerPoint presentation of pull requests in acme/widget",
])
def test_plain_english_brings_the_creation_tool_into_chat(what):
    assert agent_routing.wants_creation(what)


@pytest.mark.parametrize("what", [
    "Make a dashboard of pull requests",
    "Make a dashboard of my GitHub pull requests",
    "Make a dashboard of pull requests in acme/one and acme/two",
    "Make a dashboard of last week's pull requests in acme/widget",
    "Make a dashboard of only open pull requests in acme/widget",
    "Make a dashboard of my pull requests in acme/widget",
])
def test_ambiguous_or_unsupported_scope_never_generates_numbers(connected, what):
    client, _, requests, writes = connected
    result = client.post(BASE, headers=ME, json={"kind": "data", "what": what})
    assert result.status_code in (409, 422), result.text
    assert requests == writes == []


def test_disconnected_caller_cannot_use_another_persons_token(connected):
    client, _, requests, writes = connected
    result = client.post(BASE + "/github-pull-requests", headers={"X-User-Email": "other@example.com"},
                         json={"repository": "acme/widget"})
    assert result.status_code == 409 and "connect" in result.json()["detail"].lower()
    assert requests == writes == []


def test_refused_or_malformed_reads_never_become_empty_reports(connected):
    client, response, _, writes = connected
    for status, rows in [(403, {"message": "refused"}), (200, {}), (200, None),
                         (200, [{"number": 1, "state": "closed"}])]:
        response.update(status=status, rows=rows)
        result = client.post(BASE + "/github-pull-requests", headers=ME, json={"repository": "acme/widget"})
        assert result.status_code == 409, result.text
    assert not writes


def test_counts_distinguish_an_empty_repository_from_a_capped_result():
    import github_pr_reports
    empty = github_pr_reports.summarize("acme/widget", [], False)
    assert empty.total == 0
    assert empty.breakdowns[0].counts == [("Open", 0), ("Merged", 0), ("Closed without merge", 0)]
    records = [pr(n) for n in range(31, 8, -1)] + [pr(8, "closed", "2026-12-02T10:00:00Z"), pr(6, "closed")]
    limited = github_pr_reports.summarize("acme/widget", records, True)
    assert limited.total == 25
    assert limited.breakdowns[0].counts == [("Open", 23), ("Merged", 1), ("Closed without merge", 1)]
    assert "older" in limited.note.lower() and "#31" in limited.note and "#6" in limited.note


async def test_chat_to_ready_spreadsheet_includes_real_rows_and_scope(connected, monkeypatch):
    from openpyxl import load_workbook

    client, response, requests, writes = connected
    response["rows"] = [pr(n) for n in range(31, 5, -1)]
    response["rows"][0]["title"] = "=1+1"
    response["rows"][1]["title"] = "12.50%"
    tool = _tool()

    async def call(method, path, email, body):
        result = client.request(method, BASE + path, headers={"X-User-Email": email}, json=body)
        assert result.status_code == 200, result.text
        return True, result.json()

    monkeypatch.setattr(tool, "_call", call)
    message = await tool.make_github_pr_report("acme/widget", "sheet", {"email": "ana@example.com"})
    assert "older" in message.lower()
    assert agent_artifacts.declared_this_turn([{"role": "tool", "content": message}])
    assert len(requests) == 1
    sheet = load_workbook(BytesIO(creation_office.workbook(writes[0]["h"], "PRs"))).active
    assert [sheet.cell(1, i).value for i in range(1, 5)] == ["PR number", "Title", "Status", "GitHub URL"]
    assert [sheet.cell(2, i).value for i in range(1, 5)] == [31, "=1+1", "Open", "https://github.com/acme/widget/pull/31"]
    assert sheet["B2"].data_type == "s"
    assert (sheet["B3"].value, sheet["B3"].data_type) == ("12.50%", "s")
    assert sheet["A26"].value == 7
    assert "GitHub" in sheet["B28"].value and "older" in sheet["B29"].value.lower()


async def test_clear_connected_request_selects_the_report_tool_even_if_jev_is_unavailable(monkeypatch):
    import routes_agent_turn as turn

    what = "Make a spreadsheet of pull requests in acme/widget"
    body = turn.ChatIn(user_email="ana@example.com", chat_id="12", messages=[{"role": "user", "content": what}])
    monkeypatch.setattr(turn, "_assistant_on", lambda: True)
    monkeypatch.setattr(turn.agent_llm, "can_run", lambda _: True)
    monkeypatch.setattr(turn, "_every_tool_for", AsyncMock(return_value=["creations", "excel_creator", "code"]))
    monkeypatch.setattr(turn, "_own_notes", AsyncMock(return_value=""))
    monkeypatch.setattr(turn.agent_jev, "pick_tools", AsyncMock(return_value=None))
    monkeypatch.setattr(turn, "_write_tools_pin", AsyncMock())
    assert await turn._tool_pick(body, what) == ["creations"]


def test_a_repo_named_in_the_creation_title_is_used_as_the_source(connected):
    client, _, requests, _ = connected
    result = client.post(BASE, headers=ME, json={
        "title": "acme/widget PR dashboard", "what": "Show a pull request status breakdown", "kind": "data"})
    assert result.status_code == 200 and len(requests) == 1
    assert result.json()["title"] == "acme/widget PR dashboard"


def test_a_general_presentation_explaining_github_keeps_its_original_maker():
    import github_pr_reports

    assert github_pr_reports.from_ask("A presentation about how GitHub pull requests work", "slides") is None


@pytest.mark.parametrize("what", [
    "Show me how many pull requests in Jacintalama/ai_ui are open, merged, or closed without merge in a dashboard",
    "Make a dashboard showing open, merged, and closed pull requests for Jacintalama/ai_ui",
    "Make a dashboard of PRs in Jacintalama/ai_ui by status (closed without merge, merged and open)",
])
def test_status_breakdowns_from_normal_chat_wording(connected, what):
    client, _, requests, _ = connected
    result = client.post(BASE, headers=ME, json={"what": what})
    assert result.status_code == 200, result.text
    assert requests[0].url.path == "/repos/Jacintalama/ai_ui/pulls"
