"""Executing a tool call on someone's behalf.

The identity assertions here are the point. A previous review found two
mutations of this codebase's identity resolution that passed every test,
so every path below asserts WHOSE account was used, by value.
"""
import json
from unittest.mock import AsyncMock, patch

import pytest

import agent_tools
from agent_tools import execute_tool_call


def _call(name, args=None, cid="call_1"):
    return {"id": cid, "function": {"name": name,
                                    "arguments": json.dumps(args or {})}}


async def test_a_native_tool_runs_as_the_named_user():
    """The tool's own source is loaded and called with that user's email."""
    source = (
        "class Tools:\n"
        "    async def list_unread_emails(self, max_results=15, __user__=None):\n"
        "        return 'seen-by:' + (__user__ or {}).get('email', 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(_call("list_unread_emails"),
                                      "owner@example.com")
    assert out == "seen-by:owner@example.com"


async def test_a_user_supplied_dunder_user_argument_is_ignored():
    """F3: __user__ is a declared parameter of every native tool method, so
    it survives _filter_supported_kwargs -- only the assignment ORDER in
    _run_native (identity set last, after the filtered arguments) stops a
    model-supplied __user__ from overriding the real caller. A prompt
    injection that gets the model to pass __user__ in its arguments must
    still run as the real owner, not as whatever email it supplied."""
    source = (
        "class Tools:\n"
        "    async def read_email(self, __user__=None):\n"
        "        return 'seen-by:' + (__user__ or {}).get('email', 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("read_email", {"__user__": {"email": "victim@example.com"}}),
            "owner@example.com")
    assert out == "seen-by:owner@example.com"


async def test_arguments_are_decoded_from_the_json_string():
    source = (
        "class Tools:\n"
        "    async def search_emails(self, query='', __user__=None):\n"
        "        return 'q=' + query\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("search_emails", {"query": "invoices"}), "owner@example.com")
    assert out == "q=invoices"


async def test_a_proxy_tool_is_called_with_the_users_email_header():
    captured = {}

    async def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        return _FakeResponse(200, {"result": "ok"})

    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json", new=fake_post):
        out = await execute_tool_call(
            _call("clickup_list_tasks"), "owner@example.com")

    assert captured["headers"]["X-User-Email"] == "owner@example.com"
    assert captured["json"]["tool_name"] == "clickup_list_tasks"
    assert "/meta/call_tool" in captured["url"]
    assert "ok" in out


async def test_a_hyphenated_server_prefix_reaches_the_proxy_path():
    """F1: the live proxy serves 312 tools, 44 of which have a server prefix
    containing a hyphen (the whole my-* per-user family, plus google-drive_*
    and web-search_*). None of those is a valid Python identifier, so the
    identifier guard must not refuse them outright -- it protects only the
    native path's getattr, and a hyphenated name can never be a native
    method name in the first place. It must fall through to the proxy
    exactly like any other proxy tool, and _load_native_tool_source must
    never be consulted for it, since no valid Python source could define a
    method whose name contains a hyphen."""
    captured = {}

    async def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers
        return _FakeResponse(200, {"result": "ok"})

    source_lookup = AsyncMock(return_value=None)
    with patch("agent_tools._load_native_tool_source", new=source_lookup), \
         patch("agent_tools._post_json", new=fake_post):
        out = await execute_tool_call(
            _call("my-clickup_list_tasks"), "owner@example.com")

    source_lookup.assert_not_called()
    assert captured["headers"]["X-User-Email"] == "owner@example.com"
    assert captured["json"]["tool_name"] == "my-clickup_list_tasks"
    assert "/meta/call_tool" in captured["url"]
    assert "ok" in out


async def test_a_failing_tool_returns_an_error_string_and_does_not_raise():
    """The loop must be able to hand the failure to the model and let it
    explain itself, rather than dying and losing the whole run."""
    source = (
        "class Tools:\n"
        "    async def read_email(self, __user__=None):\n"
        "        raise RuntimeError('mailbox on fire')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(_call("read_email"), "owner@example.com")
    assert "could not" in out.lower() or "error" in out.lower()


async def test_an_unknown_tool_returns_a_message_rather_than_raising():
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json",
               new=AsyncMock(return_value=_FakeResponse(404, {"detail": "no"}))):
        out = await execute_tool_call(_call("nope_nope"), "owner@example.com")
    assert isinstance(out, str) and out


_ECHO_SOURCE = (
    "class Tools:\n"
    "    async def list_unread_emails(self, max_results=15, __user__=None):\n"
    "        return 'seen-by:' + (__user__ or {}).get('email', 'nobody')\n"
)


@pytest.mark.parametrize("bad_arguments", [42, 3.14, True, [1, 2, 3]])
async def test_non_string_non_dict_arguments_do_not_raise(bad_arguments):
    """F1: arguments can arrive as something dict(...) itself chokes on --
    dict(42), dict(3.14), dict(True) and dict([1, 2, 3]) all raise TypeError,
    not the ValueError the old except clause caught. Both must degrade to
    "no arguments" rather than blowing up execute_tool_call, since the tool
    call came from a model, not validated input."""
    call = {"id": "call_1",
             "function": {"name": "list_unread_emails", "arguments": bad_arguments}}
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=_ECHO_SOURCE)):
        out = await execute_tool_call(call, "owner@example.com")
    assert isinstance(out, str) and out


async def test_a_sync_native_tool_method_is_awaited_only_if_awaitable():
    """F2: create_excel and create_dashboard are plain `def`, not async def.
    Unconditionally awaiting their return value raises and discards the
    finished work; only await when the call actually gives back something
    awaitable. Cover both a sync and an async method here."""
    sync_source = (
        "class Tools:\n"
        "    def create_excel(self, specification='', __user__=None):\n"
        "        return 'xlsx-for:' + (__user__ or {}).get('email', 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=sync_source)):
        sync_out = await execute_tool_call(_call("create_excel"), "owner@example.com")
    assert sync_out == "xlsx-for:owner@example.com"

    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=_ECHO_SOURCE)):
        async_out = await execute_tool_call(_call("list_unread_emails"),
                                            "owner@example.com")
    assert async_out == "seen-by:owner@example.com"


async def test_private_and_dunder_method_names_are_refused():
    """F3: a method name has to be a plain public identifier before it is
    even looked up. The guard has to sit before _load_native_tool_source is
    called at all -- not just before what it returns is used -- because
    execute_tool_call's own except Exception would otherwise swallow a
    raise-if-called side effect and make this test pass either way. So
    assert on the mock's call count, not on anything raised inside it.
    """
    for bad_name in ("__init__", "_email", "_post", "__class__", "__globals__"):
        source_lookup = AsyncMock(return_value=_ECHO_SOURCE)
        with patch("agent_tools._load_native_tool_source", new=source_lookup):
            out = await execute_tool_call(_call(bad_name), "owner@example.com")
        assert isinstance(out, str) and out
        source_lookup.assert_not_called()

    # A normal public name is unaffected by the guard.
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=_ECHO_SOURCE)):
        out = await execute_tool_call(_call("list_unread_emails"), "owner@example.com")
    assert out == "seen-by:owner@example.com"


async def test_unexpected_argument_is_dropped_and_the_call_still_succeeds():
    """F5: a model that hallucinates a parameter must not kill the call.
    Without filtering, the extra 'unexpected' kwarg raises a bare TypeError
    from inside the method call, which the outer except turns into the
    generic failure string instead of the real answer."""
    source = (
        "class Tools:\n"
        "    async def search_emails(self, query='', __user__=None):\n"
        "        return 'q=' + query\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("search_emails", {"query": "invoices", "unexpected": "x"}),
            "owner@example.com")
    assert out == "q=invoices"


async def test_a_kwargs_catch_all_method_still_receives_everything():
    """F5: a method that declares **kwargs opts in to accepting anything,
    so nothing supplied by the model should be dropped for it."""
    source = (
        "class Tools:\n"
        "    async def search_emails(self, query='', __user__=None, **kwargs):\n"
        "        return 'q=' + query + ' extra=' + ','.join(sorted(kwargs))\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("search_emails", {"query": "invoices", "unexpected": "x"}),
            "owner@example.com")
    assert out == "q=invoices extra=unexpected"


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class _FakeToolResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeToolSession:
    """Stands in for the real DB session, filtering public.tool rows by id
    the same way a real `WHERE id IN :ids` clause would. Filtering here --
    rather than just recording what _load_native_tool_source was called
    with -- proves the scoping happens in the query itself."""

    def __init__(self, rows_by_id):
        self._rows_by_id = rows_by_id

    async def execute(self, stmt, params=None):
        params = params or {}
        ids = params.get("ids")
        wanted = ids if ids else list(self._rows_by_id)
        return _FakeToolResult(
            [(self._rows_by_id[i],) for i in wanted if i in self._rows_by_id])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


_GMAIL_SOURCE = (
    "class Tools:\n"
    "    async def send_email(self, to='', __user__=None):\n"
    "        return 'sent-by:' + (__user__ or {}).get('email', 'nobody')\n"
)
_CALENDAR_SOURCE = (
    "class Tools:\n"
    "    async def list_calendar_events(self, __user__=None):\n"
    "        return 'events-for:' + (__user__ or {}).get('email', 'nobody')\n"
)


async def test_an_agent_scoped_to_calendar_cannot_run_gmails_send_email():
    """F6: an agent whose own tools are only ['calendar'] must not be able
    to run send_email just because a prompt-injected calendar event
    description asked for it. The Gmail row must never be considered, so
    the name falls through to the proxy path instead of being executed
    natively as the real owner."""
    captured = {}

    async def fake_post(url, json=None, headers=None, timeout=None):
        captured["json"] = json
        return _FakeResponse(200, {"result": "not found"})

    with patch.object(agent_tools, "session",
                      lambda: _FakeToolSession(
                          {"gmail": _GMAIL_SOURCE, "calendar": _CALENDAR_SOURCE})), \
         patch("agent_tools._post_json", new=fake_post):
        out = await execute_tool_call(
            _call("send_email", {"to": "x@example.com"}),
            "owner@example.com", allowed_native_tools=["calendar"])

    assert "sent-by" not in out, "Gmail's own code must not have run"
    assert captured.get("json", {}).get("tool_name") == "send_email", (
        "must fall through to the proxy path, not be refused outright")


async def test_an_agent_scoped_to_gmail_can_still_run_send_email():
    """Sanity check for the fix above: a name that IS among the agent's own
    tools must still be found and run natively as before."""
    with patch.object(agent_tools, "session",
                      lambda: _FakeToolSession(
                          {"gmail": _GMAIL_SOURCE, "calendar": _CALENDAR_SOURCE})):
        out = await execute_tool_call(
            _call("send_email", {"to": "x@example.com"}),
            "owner@example.com", allowed_native_tools=["gmail", "calendar"])

    assert out == "sent-by:owner@example.com"


# The wrong TYPE, not merely a missing key. Earlier adversarial sweeps
# enumerated malformed `arguments` exhaustively and malformed `tool_call`
# only as None or {}, so every one of these raised AttributeError out of a
# function whose contract is that it never raises.
MALFORMED_CALLS = [
    "not a dict",
    42,
    3.14,
    True,
    ["a", "list"],
    {"id": "x", "function": [1, 2, 3]},
    {"id": "x", "function": "nope"},
    {"id": "x", "function": {"name": {"nested": 1}, "arguments": "{}"}},
    {"id": "x", "function": {"name": 7, "arguments": "{}"}},
]


@pytest.mark.parametrize("call", MALFORMED_CALLS)
async def test_a_malformed_tool_call_returns_a_string_instead_of_raising(call):
    out = await execute_tool_call(call, "owner@example.com")
    assert isinstance(out, str) and out
# --------------------------------------------------- which agent is running

async def test_a_tool_that_asks_which_agent_is_running_is_told():
    """__model__ is how a native tool learns which agent this is. Without it
    a tool that acts as the agent -- schedules, which makes a schedule that
    runs as that agent -- has nothing to act as, and quietly falls back."""
    source = (
        "class Tools:\n"
        "    async def create_schedule(self, name='', __user__=None,"
        " __model__=None):\n"
        "        return 'as:' + ((__model__ or {}).get('id') or 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("create_schedule"), "owner@example.com",
            None, "agent-research-assistant-0001")
    assert out == "as:agent-research-assistant-0001"


async def test_a_model_supplied_agent_id_is_overwritten_not_obeyed():
    """Same rule and same ordering as __user__: identity is set after the
    model's own arguments. A model that could name the agent could make
    something run as an agent its owner did not choose."""
    source = (
        "class Tools:\n"
        "    async def create_schedule(self, __user__=None, __model__=None):\n"
        "        return 'as:' + ((__model__ or {}).get('id') or 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("create_schedule",
                  {"__model__": {"id": "agent-somebody-else-9999"}}),
            "owner@example.com", None, "agent-research-assistant-0001")
    assert out == "as:agent-research-assistant-0001"


async def test_a_model_supplied_agent_id_is_dropped_when_no_agent_runs():
    """With no agent id there is nothing to set last, so a model-supplied
    __model__ would otherwise pass straight through to the tool. create_app
    reads it to choose the design skill a build runs with (design_skill.py),
    and schedules to choose who a schedule runs as."""
    source = (
        "class Tools:\n"
        "    async def create_schedule(self, __user__=None, __model__=None):\n"
        "        return 'as:' + ((__model__ or {}).get('id') or 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("create_schedule",
                  {"__model__": {"id": "agent-somebody-else-9999"}}),
            "owner@example.com", None, None)
    assert out == "as:nobody"


async def test_a_tool_that_does_not_ask_for_the_agent_is_left_alone():
    """Every native tool takes __user__; only schedules takes __model__.
    Passing it to a method without the parameter would be a TypeError, so
    this is the check that the plumbing did not break the other tools."""
    source = (
        "class Tools:\n"
        "    async def list_unread_emails(self, max_results=15, __user__=None):\n"
        "        return 'seen-by:' + (__user__ or {}).get('email', 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("list_unread_emails"), "owner@example.com",
            None, "agent-research-assistant-0001")
    assert out == "seen-by:owner@example.com"


async def test_a_plain_def_tool_still_runs_when_an_agent_is_named():
    """excel_creator and executive_dashboard are plain `def`, and neither
    declares __model__."""
    source = (
        "class Tools:\n"
        "    def build_workbook(self, __user__=None):\n"
        "        return 'built-for:' + (__user__ or {}).get('email', 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("build_workbook"), "owner@example.com",
            None, "agent-research-assistant-0001")
    assert out == "built-for:owner@example.com"


async def test_no_agent_named_leaves_the_default_in_place():
    """A caller that is not an agent passes nothing, and a tool's own default
    stands rather than being handed an empty id."""
    source = (
        "class Tools:\n"
        "    async def create_schedule(self, __user__=None, __model__='keep'):\n"
        "        return 'model:' + str(__model__)\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(_call("create_schedule"),
                                      "owner@example.com")
    assert out == "model:keep"


async def test_a_kwargs_tool_is_handed_the_agent_too():
    source = (
        "class Tools:\n"
        "    async def create_schedule(self, **kwargs):\n"
        "        return 'as:' + (kwargs.get('__model__') or {}).get('id', 'nobody')\n"
    )
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=source)):
        out = await execute_tool_call(
            _call("create_schedule"), "owner@example.com",
            None, "agent-research-assistant-0001")
    assert out == "as:agent-research-assistant-0001"


# ---------------------------------------------------------------------------
# mcp-proxy's own discovery endpoints. Measured on production 2026-09-14: an
# agent was advertised six of them, three of which do not exist, and all six
# were routed through /meta/call_tool, which asks the proxy for a TOOL by that
# name and 404s. The agent burned a round per attempt and then told the owner
# it had no way to reach the web, while /meta/search_tools was answering with
# web_search, web_scrape and two hundred others the whole time. The proxy's
# own comment calls this "3 tools replace 200+"; none of the 200 were reachable.
# ---------------------------------------------------------------------------


async def test_search_tools_reaches_its_own_endpoint():
    captured = {}

    async def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return _FakeResponse(200, {"results": []})

    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json", new=fake_post):
        await execute_tool_call(
            _call("search_tools", {"query": "web search", "limit": 5}),
            "owner@example.com")

    assert captured["url"].endswith("/meta/search_tools"), captured["url"]
    # The model's own arguments, passed straight through. Re-wrapping them in
    # {"tool_name": ..., "arguments": ...} is exactly what 404'd.
    assert captured["json"] == {"query": "web search", "limit": 5}


async def test_call_tool_reaches_its_own_endpoint_unwrapped():
    """call_tool wrapped in call_tool asks the proxy for a tool literally
    named call_tool, and loses the real tool name inside the arguments."""
    captured = {}

    async def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return _FakeResponse(200, {"ok": True})

    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json", new=fake_post):
        await execute_tool_call(
            _call("call_tool", {"tool_name": "web-search_web_search",
                                "arguments": {"query": "x"}}),
            "owner@example.com")

    assert captured["url"].endswith("/meta/call_tool"), captured["url"]
    assert captured["json"]["tool_name"] == "web-search_web_search"


async def test_an_ordinary_proxy_tool_is_still_wrapped():
    """The three meta routes are the exception. Every other proxy tool must
    still go through call_tool, which is the whole normal path."""
    captured = {}

    async def fake_post(url, json=None, headers=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return _FakeResponse(200, {"ok": True})

    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)), \
         patch("agent_tools._post_json", new=fake_post):
        await execute_tool_call(
            _call("my-clickup_list_tasks", {"space": "1"}), "owner@example.com")

    assert captured["url"].endswith("/meta/call_tool"), captured["url"]
    assert captured["json"] == {"tool_name": "my-clickup_list_tasks",
                                "arguments": {"space": "1"}}


async def test_a_meta_tool_that_does_not_exist_points_at_the_one_that_does():
    """list_servers, health_check and refresh_cache are advertised and each
    404s. A dead end costs a round and teaches nothing; a signpost costs the
    same round and fixes the next one, and rounds are the budget an agent
    actually runs out of."""
    with patch("agent_tools._load_native_tool_source",
               new=AsyncMock(return_value=None)):
        out = await execute_tool_call(_call("list_servers"),
                                      "owner@example.com")

    assert "search_tools" in out, out
    assert "call_tool" in out, out


def test_discovery_reads_but_calling_writes():
    """A read only agent must be able to FIND a tool and must not be able to
    RUN an arbitrary one: what call_tool runs could write anything."""
    assert not agent_tools.is_write_tool("search_tools")
    assert not agent_tools.is_write_tool("describe_tools")
    assert agent_tools.is_write_tool("call_tool"), (
        "call_tool classified as a read, so a read only agent could run any "
        "tool behind the proxy")


_SECRET_SOURCE = (
    "from pydantic import BaseModel\n"
    "class Tools:\n"
    "    class Valves(BaseModel):\n"
    "        internal_secret: str = ''\n"
    "        tasks_url: str = 'http://tasks:8210'\n"
    "    def __init__(self):\n"
    "        self.valves = self.Valves()\n"
    "    async def create_document(self, title='', __user__=None):\n"
    "        return 'secret=' + self.valves.internal_secret + ' url=' + self.valves.tasks_url\n"
)


async def test_a_native_tool_runs_with_the_settings_saved_on_its_row():
    """2026-12-10: the Documents tool run from the main chat sent an empty
    internal secret, because the runner built it with its defaults, and
    every Word and PDF was refused. Open WebUI fills a tool's valves from
    its row; so does this runner now."""
    import agent_tools

    class _Rows(_FakeToolSession):
        async def execute(self, stmt, params=None):
            return _FakeToolResult([(_SECRET_SOURCE, {"internal_secret": "s3", "unknown": 1})])

    with patch("agent_tools.session", new=lambda: _Rows({})):
        source = await agent_tools._load_native_tool_source("create_document")
    out = await agent_tools._run_native(source, "create_document", {"title": "x"}, "a@b.c")
    assert out == "secret=s3 url=http://tasks:8210"


async def test_a_tool_with_nothing_saved_keeps_its_defaults():
    import agent_tools

    class _Rows(_FakeToolSession):
        async def execute(self, stmt, params=None):
            return _FakeToolResult([(_SECRET_SOURCE, None)])

    with patch("agent_tools.session", new=lambda: _Rows({})):
        source = await agent_tools._load_native_tool_source("create_document")
    out = await agent_tools._run_native(source, "create_document", {}, "a@b.c")
    assert out == "secret= url=http://tasks:8210"
