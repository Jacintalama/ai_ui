"""Deciding what an agent may do, and doing it.

Split out of agent_runner because it is the part with teeth: agent_runner
decides what to say, this decides what actually happens to someone's mail.
"""
import hashlib
import inspect
import contextlib
import contextvars
import json
import logging
import os
import re

import httpx
from sqlalchemy import bindparam
from sqlalchemy import text as sql_text

import agent_access
import agent_activity
import agent_evidence
import agent_events
import agent_handoff
import agent_made
import made_files
import main_assistant
import own_mcp
import skill_offer
from db import session

logger = logging.getLogger(__name__)

#: Mutating verbs, matched as whole underscore-delimited tokens anywhere in
#: the name. This check runs first, in is_write_tool, and wins over the read
#: check below.
#:
#: That ordering is the fix for a Critical bug: the earlier rule matched a
#: read verb at the start of the name, or as a whole segment anywhere in the
#: name, and returned False (read) the moment it found one. It never asked
#: whether the same name also carried a mutating verb. So search_and_replace
#: read as a read because it starts with "search_", and clickup_delete_
#: list_item read as a read because "_list_" appears mid-string -- both are
#: writes. Putting the write-verb check first and letting it win closes that
#: specific class: a read-looking token elsewhere in the name can no longer
#: hide a delete, create, update, replace, and so on.
#:
#: This does not make the classifier exhaustive. It is a fixed vocabulary,
#: so a mutating verb not on this list (or a read-looking phrase that is
#: secretly destructive, like "get_rid_of_x") can still misclassify. Extend
#: this set when a false negative like that is found; do not read its
#: presence as a guarantee the gate is complete.
_WRITE_VERBS = frozenset({
    "create", "update", "delete", "remove", "send", "reply", "draft",
    "upload", "write", "set", "add", "move", "clear", "mark", "archive",
    "replace", "rename", "edit", "insert", "post", "patch", "destroy",
    "purge", "revoke", "grant", "share", "invite", "assign", "merge",
    "cancel", "trigger", "execute", "sync", "import", "export", "save",
    "publish", "unpublish", "enable", "disable", "reset", "restore",
    "duplicate", "copy", "close", "complete", "approve", "reject", "star",
    "unstar", "label", "tag", "comment",
})

#: Verbs that read, as these tool surfaces currently name things, checked
#: against the first THREE underscore-delimited tokens of the name. Two
#: tokens was not enough: a proxy tool can arrive with a two-part server
#: prefix, e.g. google-drive_gdrive_list_files or web-search_web_search,
#: which pushes the read verb to the third token. Widening to three tokens
#: only fixes those false writes because the write-verb veto above runs
#: first and scans EVERY token in the name, not just the first three -- a
#: mutating verb anywhere in the name has already returned True by the time
#: this set is even consulted, so a read word that happens to land in the
#: first three tokens can never smuggle a write past that veto.
#:
#: "whoami" is included even though it is not really a verb: it is a
#: single-word identity check with no separate verb+noun form, so it has no
#: other way to be recognized once it is wrapped in a per-user proxy prefix
#: (my-clickup_whoami, my-github_whoami, and so on). Plain "whoami" is also
#: pinned in READ_METHODS below; this entry exists for the prefixed form.
#:
#: Not a claim that these verbs can never mutate. "check" was removed from
#: this set for exactly that reason: it means inspect in check_my_access but
#: means tick off in a ClickUp or Trello checklist, and check_item mutates.
#: A verb that reads on one service and writes on another does not belong
#: here; pin the specific read method in READ_METHODS instead.
_READ_VERBS = frozenset({
    "list", "get", "search", "read", "fetch", "find", "describe", "count",
    "query", "view", "show", "whoami",
})

#: The native tools, pinned by name. Two of these are pinned against the
#: classifier's step-4 default, not against the verb rule, which has no
#: opinion on either; see the note beside each. Written out so that
#: renaming a method has to break a test rather than silently change
#: what an unattended agent may do.
#: mcp-proxy's own discovery endpoints. They are NOT tools it can call, they
#: are routes on the proxy itself: /meta/search_tools, /meta/describe_tools,
#: /meta/call_tool. Open WebUI advertises all of them to the model because
#: they sit in the proxy's OpenAPI spec, and sending them through
#: /meta/call_tool asks the proxy for a tool NAMED "search_tools", which is a
#: category error and 404s.
#:
#: Measured 2026-09-14: an agent asked to look something up spent three rounds
#: calling these, got "is not available" each time, and concluded it had no
#: way to reach the web. /meta/search_tools was answering the whole time, with
#: web_search, web_scrape and two hundred others behind it. The proxy's own
#: comment calls this "3 tools replace 200+"; none of the 200 were reachable.
#:
#: search_tools and describe_tools classify as reads by verb, so a read only
#: agent may discover. call_tool does not, and must not: what it runs might
#: write anything, so it stays a write and goes through the same approval.
PROXY_META_METHODS: frozenset[str] = frozenset({
    "search_tools", "describe_tools", "call_tool",
})

#: Advertised by the same spec and not implemented at all. Probed 2026-09-14:
#: /meta/list_servers, /meta/health_check and /meta/refresh_cache each 404.
#: Naming the one that does work turns a wasted round into a useful one,
#: which matters because rounds are the budget an agent runs out of.
PROXY_META_ABSENT: frozenset[str] = frozenset({
    "list_servers", "health_check", "refresh_cache",
})

#: What a model is told when it asks for a tool that is not there.
#:
#: 2026-11-06. The ClickUp catalogue was regenerated from ClickUp's own
#: spec, so list_my_workspaces became get_authorized_teams. A chat already
#: in progress kept calling the old name out of its own history and got
#: "The tool X is not available", which Ralph saw relayed as "the
#: execution route is not available". The model then spent all seven of
#: its rounds retrying the same dead name.
#:
#: The proxy was right and the service was right. The only thing missing
#: was a sentence saying what to do, so one turn could recover instead of
#: ending in nothing. Any rename does this to every chat already open, so
#: this is the common case rather than an edge one.
NO_SUCH_TOOL = (
    "There is no tool called {name}. Its name may have changed. To find "
    "the right one, call search_tools with what you are trying to do, "
    "then call_tool to run what it returns."
)


def never_ask_about(method_name) -> bool:
    """True when this call must not become a question for the owner.

    Two kinds, and neither is an action on anything of theirs:

      * a name no agent may call, which is a loop rather than a write.
        Mia was shown asking to run ask_agents on "hi team" (2026-10-28).
      * a name that does not exist. PROXY_META_ABSENT has recorded since
        2026-09-14 that /meta/refresh_cache, /meta/health_check and
        /meta/list_servers each 404.

    Both are run straight through instead. The call comes back a refusal
    the model can read and act on, and the person never sees it.

    Ralph, 2026-11-06, shown "This will run: refresh_cache. Reply yes to
    let it, or no to skip": "i said if run something like rfresh casche
    make it automatic no more in chat or reply". He was being asked to
    authorise a call that could not do anything, and the refusal only
    arrived after he answered.

    One function because two lists checked in two places drift, and the
    drift is what put refresh_cache in front of him.
    """
    if not isinstance(method_name, str) or not method_name.strip():
        return False
    name = method_name.strip()
    return name in METHODS_NO_AGENT_MAY_CALL or name in PROXY_META_ABSENT


READ_METHODS: frozenset[str] = frozenset({
    "list_unread_emails", "list_important_emails", "list_recent_emails",
    "search_emails", "read_email",
    "list_calendar_events",
    "list_drive_files", "search_drive", "read_drive_file",
    # Pinned by name because "check" is no longer a read verb: this one
    # really does only inspect, and it exists in this repo (mcp-proxy).
    "check_my_access",
    "whoami",
    # Pinned because the verb rule has no opinion: "my" and "account" are
    # neither, so the name falls through to the write default. It reads a
    # summary of what this person has connected and changes nothing, and
    # refusing it left a read only agent telling its owner it had no access
    # to their account, which was both wrong and alarming.
    "my_account",
    # Pinned because the verb rule has no opinion here, not because it
    # disagrees: neither "propose" nor "change" is a write verb, so this
    # name falls through to the default, and the default is write. It
    # records what an agent WOULD do and hands back a code the person has
    # to approve, so refusing it would leave a read only agent unable to
    # even say what it would change. Note the same default is the ONLY
    # thing keeping apply_app_change a write, so weakening it, or adding
    # "apply" to _READ_VERBS, would open a real write path.
    "propose_app_change",
    # Pinned because the verb rule has no opinion: "use" is neither a write
    # verb nor a read verb, so this falls through to the default, and the
    # default is write. It fetches the instructions for one skill and changes
    # nothing; whatever the agent then does with them still goes through this
    # same gate. Unpinned, a read-only agent would be refused its own skill
    # library, which is the my_account bug again: a read refused, and the
    # owner told their agent had no access to something it plainly should.
    "use_skill",
    # Same fall-through as use_skill: "suggest" is neither kind of verb. It
    # reads which skills fit the apps this person has connected and changes
    # nothing. Unpinned, "which skills should I use?" in the main chat
    # answered with a request for permission to read a list (live,
    # 2026-11-04).
    "suggest_skills",
    # Made in private, in the person's own Creations, and an older version is
    # one press away, so asking first would only be in the way (2026-12-08).
    "make_creation",
    "make_github_pr_report",
    "change_creation",
    # The same fall-through: "status" is no kind of verb. Both only say how
    # something already started is getting on. Unpinned, saying yes to a
    # build stopped again on "IO wants to run: build_status. Reply yes to let
    # it", permission to look at the thing just approved (live, 2026-11-09).
    "build_status",
    "video_status",
    # Fetching a public web page changes nothing of the owner's, so both of
    # these are reads, and a researcher that has to ask permission before
    # reading a page is a researcher nobody uses.
    #
    # Pinned rather than left to the verb rule, because the verb rule gets
    # them by accident or not at all. Tokens split on underscore only, so
    # web-search_web_search becomes ["web-search", "web", "search"] and is a
    # read purely because "search" lands in the third token, which is the last
    # one step 3 looks at. A one-token-longer server prefix would push it out
    # and silently make every web search need approval.
    # web-search_web_scrape becomes ["web-search", "web", "scrape"], has no
    # read verb at all, and was a write until this line.
    #
    # web-search_web_save_to_kb is deliberately NOT here: "save" is a write
    # verb and saving to a knowledge base really does write.
    "web-search_web_search",
    "web-search_web_scrape",
    # Pinned because the verb rule has no opinion: "ask" is neither a write
    # verb nor a read verb, so this falls through to the write default.
    # Asking is a read -- the handoff itself changes nothing of the owner's,
    # only a colleague's own turn might, and that turn is scoped by its own
    # access level when it runs -- so is_write_call must be False here or
    # every handoff would stop an ask-level agent for approval before the
    # handoff even ran, which is backwards: the chosen rule is "free to hand
    # over, but acting still asks".
    "ask_colleague",
})


def arguments_of(call) -> dict:
    """A tool call's arguments as a dict, however the model encoded them.

    The same decoding execute_tool_call does, lifted out so the write
    classifier can see them BEFORE the call is allowed to run. Degrades to an
    empty dict rather than raising: a malformed call must be refused by the
    classifier, not crash the run on its way to it.
    """
    fn = call.get("function") if isinstance(call, dict) else None
    fn = fn if isinstance(fn, dict) else {}
    raw = fn.get("arguments") or "{}"
    try:
        out = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError):
        return {}
    return out if isinstance(out, dict) else {}


#: Methods no agent may run from inside its own turn, by name. Whether the
#: owner set the agent to read, ask or all does not matter: this is not a
#: write to approve, it is a loop. Checked in execute_tool_call and in the
#: runner before a call is held for approval.
METHODS_NO_AGENT_MAY_CALL = frozenset({"ask_agents"})

#: Tools that get the owner's approval THEMSELVES, in their own words, and
#: so must never be held for the generic one as well.
#:
#: create_agent (2026-10-29) is in two steps: called without a confirm code
#: it creates nothing and returns the whole brief for the person to read,
#: and it only writes when called back with the code that brief produced.
#: Held as a generic write on top of that, the person is asked twice for the
#: same thing: once in plain language ("here is what Crane would be"), then
#: again as raw arguments ("This will run: create_agent").
#:
#: Reported 2026-10-29 with a screenshot. Saying yes to the brief did not
#: create the agent, it opened a second question, and the model filled the
#: confusion by proposing a different agent entirely.
#:
#: The preview is the stronger approval of the two: it shows the
#: instructions the agent will be given, in full, rather than a JSON blob.
#: A tool only belongs here if it genuinely asks first on its own.
METHODS_THAT_ASK_FOR_THEMSELVES = frozenset({"create_agent"})


def is_write_call(method_name: str, params: dict | None = None,
                  email: str | None = None) -> bool:
    """True when THIS call could change something, arguments included.

    is_write_tool judges a name. That is enough for every native tool, where
    the name is the whole story, and wrong for exactly one: call_tool is the
    proxy's generic runner, so its name says nothing and what matters is the
    tool_name inside it.

    Judged on the name alone, call_tool is a write, which is the safe default
    and also makes research unusable: every web search would stop and ask,
    and a search that needs permission is a search nobody runs. Judged on its
    argument, web-search_web_search is a read and clickup_create_task is not,
    which is the distinction that was wanted all along.

    A call_tool whose tool_name is missing or not a string stays a write. So
    does one nested inside another, which nothing should be doing.
    """
    if method_name in METHODS_THAT_ASK_FOR_THEMSELVES:
        # It asks the owner itself, in better words than this hold could.
        # See the note on the set above: being held as well asks the same
        # person the same question twice and loses the answer in between.
        return False
    if isinstance(method_name, str) and method_name.startswith(own_mcp.PREFIX):
        # A person's own MCP tool called by its bare name rather than inside
        # call_tool. It reaches the proxy the same way, with the secret, so
        # it is judged the same way: by this person's server, never the name.
        return not own_mcp.read_only(email or "", method_name)
    if method_name != "call_tool":
        return is_write_tool(method_name)
    inner = (params or {}).get("tool_name")
    if not isinstance(inner, str) or not inner.strip():
        return True
    inner = inner.strip()
    if inner == "call_tool":
        return True
    if inner.startswith(own_mcp.PREFIX):
        # A person's own MCP tool (own_mcp.py). Its name says nothing we can
        # trust across people: two servers can mark the same name
        # differently. So it is a read only when THIS person's server marked
        # it one at the last listing, and the name is not a write either.
        # Not known, or no person to ask about: a write.
        return not own_mcp.read_only(email or "", inner)
    return is_write_tool(inner)


#: How many matching tools a turn is handed, and how much of each. The hint
#: sits in front of the conversation and is re-posted on every round, so it
#: is bounded by count rather than allowed to grow with the catalogue.
HINT_TOOLS = 6
HINT_DESC_CHARS = 90
HINT_CHARS = 1400
#: Short on purpose. This runs before the model is asked anything, so a slow
#: proxy would show up as the turn being slow to start. It is a hint: losing
#: it costs rounds, and waiting for it costs the person.
HINT_TIMEOUT_SECONDS = 12


def _required_of(tool) -> list:
    """The fields a described tool cannot be called without.

    describe_tools answers with the whole JSON schema, which is most of
    what makes it worth a round trip to read. Only the required names come
    out of here.
    """
    body = tool.get("request_body") if isinstance(tool, dict) else None
    if not isinstance(body, dict):
        return []
    schema = (((body.get("content") or {}).get("application/json") or {})
              .get("schema") or {})
    if not isinstance(schema, dict):
        return []
    options = schema.get("anyOf") or schema.get("oneOf") or [schema]
    if not isinstance(options, (list, tuple)):
        return []
    for option in options:
        if isinstance(option, dict) and option.get("properties"):
            required = option.get("required")
            if isinstance(required, (list, tuple)):
                return [r for r in required if isinstance(r, str) and r]
            return []
    return []


def tool_hint(found, described) -> str:
    """What to put in front of a turn so it need not go looking.

    Measured 2026-11-09: five of a turn's seven rounds went on
    search_tools and describe_tools before any work, because discovery is
    sequential (search, read, describe, read, call) and every step is a
    whole round trip with the model. This says the same thing in no rounds
    at all.

    A hint, never a restriction: search_tools stays available and is named
    here for the case where none of these fit. Empty when there is nothing
    to say, because an empty block in front of every turn is noise on
    every turn. Never raises; both arguments come off the wire.
    """
    rows = found if isinstance(found, (list, tuple)) else []
    needs = {}
    for one in (described if isinstance(described, (list, tuple)) else []):
        if not isinstance(one, dict):
            continue
        name = one.get("tool_name")
        if isinstance(name, str) and name.strip():
            needs[name.strip()] = _required_of(one)

    lines = []
    for row in rows[:HINT_TOOLS]:
        if not isinstance(row, dict):
            continue
        name = row.get("tool_name")
        if not isinstance(name, str) or not name.strip():
            continue
        name = name.strip()
        said = " ".join(str(row.get("description") or "").split())
        line = "  " + name + ((" - " + said[:HINT_DESC_CHARS]) if said else "")
        wanted = needs.get(name)
        if wanted:
            line += "\n     needs: " + ", ".join(wanted)
        lines.append(line)
    if not lines:
        return ""
    return ("These tools match what is being asked. Run one with call_tool, "
            "passing tool_name and arguments. Only call search_tools if none "
            "of them fit.\n" + "\n".join(lines))[:HINT_CHARS]


async def tools_for_message(user_email: str, text: str,
                            limit: int = HINT_TOOLS) -> str:
    """Ask the proxy once what this message needs, before the model runs.

    One search and one describe, made by us. They cost HTTP calls, which
    the turn does not count, instead of round trips, which it does.

    Never raises and never blocks the turn: any failure returns "" and the
    turn behaves exactly as it did before this existed.
    """
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    try:
        response = await _post_json(
            _proxy_url() + "/meta/search_tools",
            json={"query": text[:400], "limit": limit},
            headers=_proxy_headers(user_email),
            timeout=HINT_TIMEOUT_SECONDS)
        if response.status_code >= 400:
            return ""
        found = (response.json() or {}).get("results") or []
        names = [f.get("tool_name") for f in found
                 if isinstance(f, dict)
                 and isinstance(f.get("tool_name"), str)]
        described = []
        if names:
            second = await _post_json(
                _proxy_url() + "/meta/describe_tools",
                json={"tool_names": names[:limit]},
                headers=_proxy_headers(user_email),
                timeout=HINT_TIMEOUT_SECONDS)
            if second.status_code < 400:
                described = (second.json() or {}).get("tools") or []
        return tool_hint(found, described)
    except Exception:                                       # noqa: BLE001
        # Never the exception text: an httpx error carries the URL.
        logger.warning("could not look up the tools for this message",
                       exc_info=True)
        return ""


async def tool_exists(user_email: str, name: str) -> bool | None:
    """Whether the shared tool server has a tool called `name` for this
    person: True, False, or None when it could not be asked.

    Asked before a write is put to the person as a question (2026-12-01):
    Vera asked to run own-notion_notion-create-pages, a name the model
    guessed, and after "yes" the call 404'd. describe_tools answers a name
    it does not have, or one this person may not use, with an "error".
    """
    try:
        response = await _post_json(
            _proxy_url() + "/meta/describe_tools",
            json={"tool_names": [name]},
            headers=_proxy_headers(user_email),
            timeout=HINT_TIMEOUT_SECONDS)
        if response.status_code >= 400:
            return None
        tools = (response.json() or {}).get("tools") or []
    except Exception:                                       # noqa: BLE001
        logger.warning("could not check whether a tool exists")
        return None
    entry = next((t for t in tools if isinstance(t, dict)
                  and t.get("tool_name") == name), None)
    if entry is None:
        return None
    return not entry.get("error")


#: How the proxy words its own refusal (mcp-proxy/main.py: "User ... does
#: not have access to server '...'" or "... to tenant '...'"). A 403 without
#: it came from further on, from whatever the tool itself reached.
_OUR_DENIAL = re.compile(r"does not have access to (?:server|tenant)\b", re.IGNORECASE)


def denied_by_us(body) -> bool:
    """True when a 403 is the proxy's own "no access", or when it cannot be
    told (no body): kept as a refusal, as before."""
    if not isinstance(body, str) or not body.strip():
        return True
    return bool(_OUR_DENIAL.search(body))


def called_tool_name(method_name: str, params: dict | None = None) -> str:
    """Which tool the model actually asked for.

    Every one of the proxy's roughly 200 tools is reached through
    `call_tool`, so the name on the call says nothing about what was run.
    is_write_call has read the inner name since 2026-11-06; every sentence
    handed back on a failure has to as well, or the model is told about a
    tool it never called and cannot act on the answer.

    Falls back to the method name whenever there is nothing better, which
    includes a `call_tool` nested in itself. Never raises: a malformed call
    is exactly what this is for.
    """
    if method_name != "call_tool" or not isinstance(params, dict):
        return method_name
    inner = params.get("tool_name")
    if not isinstance(inner, str) or not inner.strip():
        return method_name
    inner = inner.strip()
    return method_name if inner == "call_tool" else inner


def argument_complaint(body: str | None) -> str | None:
    """Which arguments a rejection says were wrong, or None.

    A 422 from the proxy carries the server's own validation complaint,
    which names every field that was missing or the wrong type. Dropping it
    is why one forgotten argument ends an agent's attempt: the model is
    told the call failed and not what to change, so it either retries the
    same call or tells its owner it cannot do the thing.

    Only `loc` and `type`/`msg` are ever read out of the body. NOT `input`,
    which echoes the arguments that were rejected, and not any other part
    of it: a proxy error can carry the URL it called, and my-trello's
    credential rides in that URL's query string. So what leaves here is
    field names and reasons, by construction rather than by filtering.

    Never raises. The body is whatever a failing service sent.
    """
    if not isinstance(body, str) or not body.strip():
        return None
    try:
        outer = json.loads(body)
    except Exception:                                       # noqa: BLE001
        return None
    detail = outer.get("detail") if isinstance(outer, dict) else outer
    items = None
    if isinstance(detail, list):
        items = detail
    elif isinstance(detail, str):
        # The proxy's own sentence with the server's JSON body appended:
        # "Server my-clickup returned: {"detail": [...]}"
        start = detail.find("{")
        if start == -1:
            return None
        try:
            nested = json.loads(detail[start:])
        except Exception:                                   # noqa: BLE001
            return None
        if isinstance(nested, dict):
            nested = nested.get("detail")
        if isinstance(nested, list):
            items = nested
    if not items:
        return None

    said = []
    for item in items:
        if not isinstance(item, dict):
            continue
        loc = item.get("loc")
        field = None
        if isinstance(loc, (list, tuple)):
            for part in reversed(loc):
                if isinstance(part, str) and part not in ("body", "query",
                                                          "path", "header"):
                    field = part
                    break
        if not field:
            continue
        why = item.get("type") or item.get("msg")
        why = why if isinstance(why, str) and why.strip() else "wrong"
        said.append("%s (%s)" % (field, why.strip()))
    if not said:
        return None
    # Same field named twice by two complaints says nothing twice.
    seen, unique = set(), []
    for one in said:
        if one not in seen:
            seen.add(one)
            unique.append(one)
    return ", ".join(unique)


def is_write_tool(method_name: str) -> bool:
    """True when calling this method could change something.

    Unknown counts as a write. That is the whole point: the classifier is
    consulted before an unattended run is allowed to act, so the failure
    direction has to be refusal.

    Order of checks, and why it matters:
    1. If any underscore-delimited token in the name is a known mutating
       verb, this is a write. Checked first, wins over everything below.
    2. Otherwise, if the name is one of the explicitly pinned READ_METHODS,
       it is a read.
    3. Otherwise, if any of the first three tokens is a read verb, it is a
       read.
    4. Otherwise it is a write, by default.
    """
    name = (method_name or "").strip().lower()
    if not name:
        return True
    tokens = name.split("_")
    if any(token in _WRITE_VERBS for token in tokens):
        return True
    if name in READ_METHODS:
        return False
    if any(token in _READ_VERBS for token in tokens[:3]):
        return False
    return True


#: A single tool call gets less than the whole run's budget: several may be
#: needed before the agent can answer.
TOOL_TIMEOUT_SECONDS = 60

#: The one tool this module runs itself rather than exec'ing a native row.
#: The row exists so the model can SEE the tool -- a tool without a
#: generated spec is invisible to every model -- but its body is never run:
#: that row is editable from the web UI, and a depth cap somebody can edit
#: away is not a depth cap.
HANDOFF_TOOL = "ask_colleague"

#: The Open WebUI tool ROW this method lives in. allowed_native_tools holds
#: row ids, not method names -- _load_native_tool_source queries `id IN
#: :ids` and matches the method separately -- so the grant is checked
#: against this, while HANDOFF_TOOL is what the model names in its call.
HANDOFF_TOOL_ROW = "colleague"


class ToolOutcome:
    """What a tool call did, beside the sentence the model reads.

    Two different readers want two different things out of one tool call. The
    model gets a sentence it can write around. tasks.agent_step gets a status
    and, for a handoff, who was actually asked.

    They cannot be the same value, and deriving one from the other is what
    broke: the status used to be read back off the sentence by matching the
    prefix "Refused:", so every handoff refusal ("There is no colleague
    called...", "That would be too many agents deep...") was filed as ok, and
    a garbage name the model typed was stored as the target because the
    resolved id never came back out of here (review, 2026-09-29).

    So the code that writes the sentence sets the status at the point where it
    knows, through refused()/failed()/ok(), which hand the sentence straight
    back so the two cannot drift apart on the next edit.

    Optional everywhere. A caller that does not record anything passes nothing
    and every tool behaves exactly as it did before this existed.
    """

    __slots__ = ("status", "target_agent_id", "native")

    def __init__(self, status: str = agent_activity.STEP_OK,
                 target_agent_id: str | None = None) -> None:
        self.status = status
        self.target_agent_id = target_agent_id
        #: Whether one of the platform's own tools ran this call (its
        #: source from public.tool, or the colleague handoff), rather than
        #: the shared tool server. The line under a main-chat answer names
        #: only what ran (2026-12-02).
        self.native = False

    def ok(self, sentence: str) -> str:
        self.status = agent_activity.STEP_OK
        return sentence

    def failed(self, sentence: str) -> str:
        self.status = agent_activity.STEP_FAILED
        return sentence

    def refused(self, sentence: str) -> str:
        self.status = agent_activity.STEP_REFUSED
        return sentence


async def _roster_for(user_email: str) -> list[dict]:
    """This person's own agents. A module-level seam so tests never call
    Open WebUI."""
    import routes_agent_turn
    return await routes_agent_turn._agents_for(user_email)


async def _run_colleague_turn(user_email: str, agent_id: str, question: str,
                              parent_run_id: str | None = None) -> str:
    """Run one turn as the colleague and return its answer.

    A module-level seam, so the tests above drive the handoff without
    running a browser, a model or a database -- the same pattern
    tests/test_autofix_loop.py uses.
    """
    import routes_agent_turn
    out = await routes_agent_turn._run_turn(
        user_email, agent_id, [{"role": "user", "content": question}],
        brief=True, surface=agent_access.SURFACE_COLLEAGUE,
        parent_run_id=parent_run_id)
    answer = (out or {}).get("answer") or ""
    notes = [n for n in ((out or {}).get("notes") or []) if isinstance(n, str)]
    if not answer and notes:
        answer = "\n".join(notes)
    return answer


def _match_colleague(roster: list[dict], wanted: str) -> dict | None:
    """The agent this name means, or None.

    Matched against the OWNER'S OWN roster and never trusted from the
    model's argument: the name arrives in text an agent read somewhere, and
    an id taken at face value would let a prompt-injected document address
    somebody else's agent.
    """
    want = (wanted or "").strip().lower()
    if not want:
        return None
    for a in roster or []:
        name = str(a.get("name") or "").strip().lower()
        if name == want or str(a.get("id") or "").strip().lower() == want:
            return a
    return None


async def run_handoff(caller_id: str, user_email: str, target_name: str,
                      question: str,
                      outcome: "ToolOutcome | None" = None) -> str:
    """One agent asking another, as a tool result.

    Never raises and never returns an empty string: the caller shows this to
    its owner, so every outcome has to be a sentence they can act on.

    `outcome` is filled in with how this ended and WHICH agent was asked. The
    resolved id, never the name the model typed: the column is meant to join
    against agent_run.agent_id, and a sentence a model put in the `agent`
    argument is prose, which this table stores none of. A handoff refused
    before the name resolves records no target at all.
    """
    outcome = outcome if outcome is not None else ToolOutcome()
    asked = (question or "").strip()
    if not asked:
        return outcome.refused(
            "There was nothing to ask, so no colleague was asked.")

    # Await only if awaitable, the same pattern _run_native uses below: the
    # real seam is `async def`, but a test may stand in a plain callable, and
    # `await` on its already-resolved return value would raise TypeError.
    roster = _roster_for(user_email)
    if inspect.isawaitable(roster):
        roster = await roster
    target = _match_colleague(roster, target_name)
    if not target:
        return outcome.refused(
            "There is no colleague called %r on this account, so nothing "
            "was asked." % (target_name or ""))

    target_id = str(target.get("id") or "")
    # Recorded the moment it is known, and only then: every refusal above this
    # line names nobody real, so there is nothing to write down for it.
    outcome.target_agent_id = target_id or None
    refused = agent_handoff.refusal(caller_id, target_id)
    if refused:
        return outcome.refused(refused)

    name = str(target.get("name") or target_id)
    # Counted BEFORE the turn, not after: a colleague that fails still cost
    # the turn it took, and not counting it would let a failing agent be
    # asked for ever.
    agent_handoff.spend()
    try:
        # Both agents go on the stack, not only the one being asked: that is
        # what refuses Iris asking Nora back while Nora waits on Iris.
        async with agent_handoff.entered(caller_id, target_id):
            answer = await _run_colleague_turn(
                user_email, target_id, asked,
                parent_run_id=agent_handoff.parent_run())
    except Exception:                                       # noqa: BLE001
        logger.exception("a colleague's turn failed")
        return outcome.failed(
            "%s could not answer just now, so carry on with what you "
            "have." % name)
    answer = (answer or "").strip()
    if not answer:
        # An agent with nothing to add answered. The handoff worked.
        return outcome.ok("%s had nothing to add." % name)
    return outcome.ok("%s says: %s" % (name, answer))


def _proxy_url() -> str:
    return os.environ.get("MCP_PROXY_URL", "http://mcp-proxy:8000").rstrip("/")


def _proxy_headers(user_email: str) -> dict:
    """Who is asking, and that it is this loop asking.

    mcp-proxy runs a person's own MCP tool that can change something only
    for a caller that holds writes for approval first, which this loop does
    and a model calling the proxy straight from Open WebUI cannot. The
    internal secret is how the proxy tells the two apart.
    """
    headers = {"X-User-Email": user_email}
    secret = os.environ.get("INTERNAL_CALLBACK_SECRET", "")
    if secret:
        headers["X-Internal-Secret"] = secret
    return headers


async def _post_json(url, json=None, headers=None, timeout=None):
    # The json= parameter name deliberately mirrors httpx's own keyword, so
    # inside this function it shadows the module-level `json` import.
    async with httpx.AsyncClient(timeout=timeout or TOOL_TIMEOUT_SECONDS) as c:
        return await c.post(url, json=json, headers=headers)


async def _load_native_tool_source(
    method_name: str, allowed_tool_ids: list[str] | None = None,
) -> str | None:
    """The source of the native Open WebUI tool defining this method.

    Open WebUI keeps each tool as a Python module in public.tool.content and
    exec's it to call the method. Doing the same keeps one source of truth
    for how a tool reaches its service: the Gmail tool, for instance, is a
    thin client for mcp-gmail, and duplicating that mapping here would drift
    the first time somebody edits the tool in the web UI.

    `allowed_tool_ids` scopes the query to the agent's own declared tools
    (its meta.toolIds), so a method that only exists in a tool the agent was
    never given is never even read here. Without that scope, any agent could
    be steered -- by a prompt-injected document, calendar event, or email --
    into naming a method that belongs to a tool it was never granted, and
    that method's source would still be found by a plain substring match and
    executed as the real user. A name not covered by the allowed tools still
    falls through to the caller's proxy path rather than being refused
    outright, because proxy tools are not rows in this table and mcp-proxy
    does its own per-user access control on them.

    An empty or missing list keeps the old, unscoped lookup -- the behaviour
    for a schedule with no agent, or an agent that declares no tools.
    """
    # ORDER BY id: without it, "first row containing the needle" depends on
    # physical scan order, which Postgres does not promise to hold still.
    # Ordering makes the winner among colliding rows deterministic and
    # reproducible, not correct -- two tools defining the same public
    # method name is a situation the platform should avoid in the first
    # place, and this only pins down which one wins when it happens anyway.
    if allowed_tool_ids:
        stmt = sql_text(
            "SELECT content, valves FROM public.tool WHERE id IN :ids ORDER BY id"
        ).bindparams(bindparam("ids", expanding=True))
        params: dict = {"ids": list(allowed_tool_ids)}
    else:
        stmt = sql_text("SELECT content, valves FROM public.tool ORDER BY id")
        params = {}
    async with session() as s:
        rows = (await s.execute(stmt, params)).fetchall()
    needle = "def " + method_name + "("
    for row in rows:
        content = row[0]
        if content and needle in content:
            _remember_valves(content, row[1] if len(row) > 1 else None)
            return content
    return None


#: The settings saved on each tool row (its valves), by the source they were
#: read with. Open WebUI fills a tool's valves from the row before calling
#: it; a bare `Tools()` has only the defaults. Measured 2026-12-10: the
#: Documents tool, run from the main chat this way, sent an empty internal
#: secret and every Word and PDF was refused with a 403.
_SAVED_VALVES: dict[str, dict] = {}


def _source_key(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8", "replace")).hexdigest()


def _remember_valves(source: str, valves) -> None:
    if isinstance(valves, str):
        try:
            valves = json.loads(valves)
        except ValueError:
            valves = None
    if isinstance(valves, dict) and valves:
        _SAVED_VALVES[_source_key(source)] = valves
    else:
        _SAVED_VALVES.pop(_source_key(source), None)


def _with_saved_valves(instance, tools_cls, source: str) -> None:
    """Give the tool the settings saved on its row, the way Open WebUI does.
    Keeps the defaults when nothing is saved or the saved ones do not fit."""
    saved = _SAVED_VALVES.get(_source_key(source))
    valves_cls = getattr(tools_cls, "Valves", None)
    if not saved or valves_cls is None:
        return
    try:
        fields = getattr(valves_cls, "model_fields", None) or {}
        instance.valves = valves_cls(**{k: v for k, v in saved.items() if k in fields})
    except Exception:                                       # noqa: BLE001
        logger.warning("saved settings for a tool did not fit; using its defaults")


def tools_defining(rows, method_names) -> set[str]:
    """The ids of the tools, among `rows` ((id, content) pairs from
    public.tool), that define any of these methods, matched the way
    _load_native_tool_source finds one. Asking a colleague is the colleague
    tool, which no row's source defines."""
    names = [str(n) for n in method_names or [] if n]
    found = {HANDOFF_TOOL_ROW} if HANDOFF_TOOL in names else set()
    needles = ["def " + n + "(" for n in names if n != HANDOFF_TOOL]
    for tool_id, content in rows or []:
        if content and any(needle in content for needle in needles):
            found.add(tool_id)
    return found


async def tools_that_ran(method_names, tool_ids) -> set[str]:
    """Which of `tool_ids` define the native methods a turn ran, for the
    line under a main-chat answer (2026-12-02). One read, only of the
    turn's own tools. Raises on a failed read; the caller falls back."""
    names = [str(n) for n in method_names or [] if n]
    ids = [str(t) for t in tool_ids or [] if t]
    if not names or not ids:
        return set()
    stmt = sql_text(
        "SELECT id, content FROM public.tool WHERE id IN :ids ORDER BY id"
    ).bindparams(bindparam("ids", expanding=True))
    async with session() as s:
        rows = (await s.execute(stmt, {"ids": ids})).fetchall()
    return tools_defining([(r[0], r[1]) for r in rows], names)


def _filter_supported_kwargs(method, params: dict) -> dict:
    """Drop any argument the model supplied that `method` does not accept.

    Models invent parameters routinely -- a hallucinated keyword otherwise
    turns into a bare TypeError that kills the whole tool call. Open WebUI's
    own tool runner filters to the declared properties before calling for
    the same reason; mirror that here rather than trusting the model's
    argument list verbatim. A method that declares **kwargs accepts
    anything, so nothing is dropped for it.
    """
    try:
        signature = inspect.signature(method)
    except (TypeError, ValueError):
        return dict(params)

    parameters = signature.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return dict(params)

    accepted = set(parameters) - {"self"}
    dropped = [key for key in params if key not in accepted]
    if dropped:
        # Debug only, and only the names -- never the values the model sent.
        logger.debug("dropping unexpected arguments for %s: %s",
                     getattr(method, "__name__", method), dropped)
    return {key: value for key, value in params.items() if key in accepted}


def _declares(method, name: str) -> bool:
    """Does `method` accept this keyword argument by name?

    True for a method that declares **kwargs, on the same reasoning as
    _filter_supported_kwargs: it accepts anything.
    """
    try:
        parameters = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return True
    return name in parameters


async def _run_native(source: str, method_name: str, params: dict,
                       user_email: str, agent_id: str | None = None) -> str:
    namespace: dict = {}
    exec(compile(source, "<owui_tool>", "exec"), namespace)   # noqa: S102
    tools_cls = namespace.get("Tools")
    if tools_cls is None:
        raise RuntimeError("tool module defines no Tools class")
    instance = tools_cls()
    _with_saved_valves(instance, tools_cls, source)
    method = getattr(instance, method_name, None)
    if method is None:
        raise RuntimeError("tool module has no method " + method_name)

    call_kwargs = _filter_supported_kwargs(method, params)
    # Open WebUI's reserved arguments (__user__, __model__, ...) are the
    # runner's to fill, never the model's. Setting them last covers the ones
    # this runner sets; dropping them here covers __model__ when no agent is
    # running, which would otherwise reach the tool exactly as the model
    # wrote it.
    call_kwargs = {k: v for k, v in call_kwargs.items()
                   if not k.startswith("__")}
    # Identity always comes from the caller, never from the model's
    # arguments -- set last so nothing supplied above can override it.
    call_kwargs["__user__"] = {"email": user_email}
    # Which agent is running, for the tools that ask for it. Open WebUI's own
    # runner passes __model__ the same way, and a tool such as `schedules`
    # needs it to make a schedule that runs AS the agent rather than through
    # the plain executor. Same ordering rule and same reason as __user__: a
    # model that could name the agent id in its own arguments could make
    # something run as an agent its owner did not choose.
    #
    # Unlike __user__ it is passed only to a method that declares it. Every
    # native tool takes __user__; only schedules_tool takes __model__, and
    # handing it to a method without the parameter is a TypeError that kills
    # the call.
    if agent_id and _declares(method, "__model__"):
        call_kwargs["__model__"] = {"id": agent_id}

    # Most native tools are async, but some (excel_creator, executive_
    # dashboard) are plain `def`. Awaiting a plain return value raises, so
    # only await when the call actually gave back something awaitable.
    result = method(**call_kwargs)
    if inspect.isawaitable(result):
        result = await result
    result = result if isinstance(result, str) else json.dumps(result)
    # A file inside the answer (a Word, PDF or Excel download) is kept for a
    # Download link under the reply; the model gets a short line instead.
    return await made_files.keep(user_email, result)


def _name_and_params(tool_call) -> tuple[str, dict]:
    """The tool name and decoded arguments of a call, with the same shape
    checks _execute_tool_call_inner makes. ("", {}) for anything malformed.
    Never raises."""
    try:
        if not isinstance(tool_call, dict):
            return "", {}
        fn = tool_call.get("function")
        if not isinstance(fn, dict):
            return "", {}
        name = fn.get("name")
        if not isinstance(name, str):
            return "", {}
        raw_args = fn.get("arguments") or "{}"
        try:
            params = (json.loads(raw_args) if isinstance(raw_args, str)
                      else dict(raw_args))
        except (ValueError, TypeError):
            params = {}
        return name.strip(), params if isinstance(params, dict) else {}
    except Exception:                                       # noqa: BLE001
        return "", {}


_no_tools: contextvars.ContextVar[bool] = contextvars.ContextVar("no_tools", default=False)


@contextlib.contextmanager
def no_tools():
    """Nothing can be run inside this, whatever a model asks for. An empty
    tool list is not that: it reaches the lookup below as "unscoped"."""
    held = _no_tools.set(True)
    try:
        yield
    finally:
        _no_tools.reset(held)


def tools_barred() -> bool:
    return _no_tools.get()


async def execute_tool_call(
    tool_call: dict, user_email: str,
    allowed_native_tools: list[str] | None = None,
    agent_id: str | None = None,
    outcome: "ToolOutcome | None" = None,
) -> str:
    """Run one tool call (_execute_tool_call_inner) and report it to
    skill_offer, so the main chat can offer "Save as your skill" after a
    workflow or automation was really made.

    The report is by the tool the model actually asked for (the inner name
    of a `call_tool` proxy call) and with the status the inner set. It is
    a no-op outside skill_offer.collecting(), and a failure in it can never
    change or cost the result, which is returned unchanged.
    """
    outcome = outcome if outcome is not None else ToolOutcome()
    result = await _execute_tool_call_inner(
        tool_call, user_email, allowed_native_tools, agent_id, outcome)
    try:
        name, params = _name_and_params(tool_call)
        called = called_tool_name(name, params)
        skill_offer.note(called, outcome.status, result)
        # And whether an agent was really made (agent_made, 2026-11-27).
        agent_made.note(called, outcome.status, result)
    except Exception:                                       # noqa: BLE001
        logger.warning("could not report the tool call to skill_offer",
                       exc_info=True)
    return result


async def _execute_tool_call_inner(
    tool_call: dict, user_email: str,
    allowed_native_tools: list[str] | None = None,
    agent_id: str | None = None,
    outcome: "ToolOutcome | None" = None,
) -> str:
    """Run one tool call as `user_email` and return a string for the model.

    `allowed_native_tools` is the calling agent's own declared tool ids
    (meta.toolIds). It scopes the native lookup below so an agent cannot run
    a native method that belongs to a tool it was never given -- see
    _load_native_tool_source. Leave it None (the default) to keep the old,
    unscoped lookup.

    `agent_id` is WHICH agent is running, reaching a native tool as
    __model__. Both real paths into this function know it -- the chat panel
    and a scheduled run both call agent_runner._chat with model=agent_id --
    and without it a tool that wants to act as the agent has nothing to act
    as. Left None by callers that are not an agent.

    `outcome` is a ToolOutcome the caller wants filled in with how this ended,
    for tasks.agent_step. Every path below sets it, because the only other way
    to know is to read the sentence, and that is what filed every refusal as
    a success. Left None by callers that record nothing.

    Never raises. A tool that fails returns its failure as the tool result so
    the agent can say what went wrong, which is far more useful to the owner
    than a run that dies with nothing.
    """
    # Never left None past here, so no path has to remember to check it. A
    # caller that passed one gets its own object mutated; a caller that did not
    # gets a throwaway, and both paths run exactly the same code.
    outcome = outcome if outcome is not None else ToolOutcome()
    scoped = agent_evidence.in_panel(user_email, agent_id)
    if tools_barred() or (scoped and not allowed_native_tools):
        return outcome.refused("There are no tools for this. Nothing was run.")
    # Shape checks before anything is read off these, and note that they sit
    # OUTSIDE the try below. `(tool_call or {})` only substitutes for a FALSY
    # value, so a truthy non-mapping (a bare string, an int, a list) used to
    # sail through into .get() and raise AttributeError straight out of a
    # function whose whole contract is that it never raises. The values here
    # come from a model's tool-call plumbing, so the wrong type is exactly
    # the malformation to expect.
    if not isinstance(tool_call, dict):
        logger.error("tool call was not an object")
        return outcome.failed(
            "That tool call was malformed, so nothing was run.")
    fn = tool_call.get("function")
    if not isinstance(fn, dict):
        logger.error("tool call carried no function object")
        return outcome.failed(
            "That tool call named no tool, so nothing was run.")
    name = fn.get("name")
    if not isinstance(name, str):
        logger.error("tool call named no tool, or named one that was not text")
        return outcome.failed(
            "That tool call named no tool, so nothing was run.")
    name = name.strip()
    raw_args = fn.get("arguments") or "{}"
    try:
        # raw_args is usually a JSON string, but a model (or a hand-built
        # tool_call in a test) can hand back arguments already decoded as
        # some other type. dict(...) raises TypeError, not ValueError, for
        # anything that is not a mapping or an iterable of pairs -- an int,
        # a float, a bool, a plain list of numbers -- so both must be caught
        # here or a malformed call crashes the run instead of degrading.
        params = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
    except (ValueError, TypeError):
        params = {}
    if not isinstance(params, dict):
        params = {}

    if not name:
        return outcome.failed(
            "That tool call named no tool, so nothing was run.")

    if agent_id and name in METHODS_NO_AGENT_MAY_CALL:
        # The Ask Your Agents tool from inside an agent's own turn is a
        # round inside a round: it would ask every agent, this one
        # included, while the person waits on the outer answer. Refused by
        # method name, whatever id the tool's row was given when it was
        # pasted in (routes_agent_turn bars the row by id and title; this
        # is the catch for the rest).
        return outcome.refused(
            "An agent cannot ask the agents from inside its own turn. Answer "
            "from what you know, or ask one colleague with the colleague tool.")

    # The live office's tool badge. An event with no row on purpose (see
    # record_step on why a start row was removed), and only while a run is
    # open, so the floor never hears of a tool for a run it was never told of.
    if agent_handoff.current_run():
        agent_events.publish("tool_started", agent_id=agent_id,
                             user_email=user_email, tool=name)

    if name == HANDOFF_TOOL:
        # Scoped like every other native tool: interception must not become
        # a back door around the grant. An agent that was never given this
        # tool cannot use it just because this branch runs first. Checked
        # against HANDOFF_TOOL_ROW (the tool ROW id), not HANDOFF_TOOL (the
        # method name) -- allowed_native_tools holds row ids, the same
        # namespace _load_native_tool_source's `id IN :ids` query uses.
        #
        # Unlike the native/proxy paths below, None is refused rather than
        # treated as unscoped. Every other path has a second gate after
        # None -- a row still has to exist and declare the method -- but
        # this branch IS the only gate for this one tool, so None (no
        # declared tools, or a failure listing them) must deny rather than
        # silently mean "everything is allowed".
        if not allowed_native_tools or \
                HANDOFF_TOOL_ROW not in allowed_native_tools:
            return outcome.refused(
                "This agent has not been given the tool to ask a "
                "colleague, so nothing was asked.")
        args = arguments_of(tool_call) or {}
        outcome.native = True
        try:
            return await run_handoff(
                agent_id or "", user_email,
                str(args.get("agent") or ""), str(args.get("question") or ""),
                outcome=outcome)
        except Exception:                                   # noqa: BLE001
            # run_handoff's own try/except covers a colleague's turn blowing
            # up; this covers everything before that point (fetching the
            # roster, say) so this branch keeps execute_tool_call's contract
            # of never raising, the same as the native and proxy paths below.
            logger.error("tool call %s failed", name, exc_info=True)
            return outcome.failed(
                "The tool " + name + " could not be run this time.")

    try:
        # The native path is the one with teeth: it execs the tool source
        # and calls getattr(instance, name) on the result. A private helper
        # (_email, _post) or a dunder (__init__, __class__) must never reach
        # that getattr, even if its name happens to match a "def" substring
        # somewhere in a tool module -- so refuse a leading underscore here,
        # immediately before the native source lookup, before either it or
        # the getattr that follows can run.
        #
        # A name that merely fails isidentifier() (a hyphen, most often) is
        # a different case: it can never be a native method name -- Python
        # method names cannot contain a hyphen -- so it is simply not
        # eligible for the native path, and native lookup is skipped for
        # it. It is NOT refused outright, because a hyphenated name such as
        # my-clickup_list_tasks is a perfectly ordinary proxy tool name.
        # The proxy path performs no attribute lookup, so there is nothing
        # here for it to defend; mcp-proxy does its own validation and
        # per-user access control on /meta/call_tool.
        if name.startswith("_"):
            logger.error("tool call requested a non-public method name %r", name)
            return outcome.refused(
                "The tool " + name + " is not available.")

        source = None
        main_draft = name == "create_agent" and main_assistant.is_assistant(agent_id)
        if name.isidentifier():
            if main_draft and "agent_builder" not in (allowed_native_tools or []):
                return outcome.refused("Agent Builder is unavailable for this request.")
            source = await _load_native_tool_source(
                name, ["agent_builder"] if main_draft else allowed_native_tools)
            if not source and (main_draft or (name == "create_agent"
                                              and allowed_native_tools == ["agent_builder"])):
                return outcome.refused(agent_made.UNAVAILABLE)
        if source:
            # A native tool that raises lands in the catch-all below, which
            # files it as failed. One that returns a string ran, whatever the
            # string says: this layer cannot tell a tool reporting a problem
            # in its own words from one answering, and guessing from the words
            # is the mistake this whole change removes.
            outcome.native = True
            if main_draft:
                # The chat submits the approved draft on the person's next
                # turn. The model can only preview, even if it repeats the
                # call with a code before anyone has seen the instructions.
                params = dict(params, confirm="")
                result = await _run_native(source, name, params, user_email, agent_id)
                agent_made.record_draft(params, result)
                return outcome.ok(result)
            return outcome.ok(
                await _run_native(source, name, params, user_email, agent_id))

        if scoped and "server:mcp-proxy" not in allowed_native_tools:
            return outcome.refused("That integration is unavailable to this agent.")
        if name in PROXY_META_ABSENT:
            return outcome.failed(NO_SUCH_TOOL.format(name=name))

        if name in PROXY_META_METHODS:
            # Straight at the route, carrying the model's own arguments. These
            # three ARE the proxy's endpoints; wrapping them in call_tool asks
            # it for a tool by that name and gets a 404.
            response = await _post_json(
                _proxy_url() + "/meta/" + name,
                json=params,
                headers=_proxy_headers(user_email),
                timeout=TOOL_TIMEOUT_SECONDS)
        else:
            response = await _post_json(
                _proxy_url() + "/meta/call_tool",
                json={"tool_name": name, "arguments": params},
                headers=_proxy_headers(user_email),
                timeout=TOOL_TIMEOUT_SECONDS)
        # Which tool to name from here on. Every proxy tool arrives wrapped
        # in call_tool, so `name` is the runner and says nothing the model
        # can act on. Measured on production 2026-11-09: a renamed ClickUp
        # tool answered "There is no tool called call_tool", sending the
        # model to look up the one name search_tools never returns.
        asked = called_tool_name(name, params)
        if response.status_code == 403 and not denied_by_us(getattr(response, "text", None)):
            # Not our "no access": the proxy passes on what the far side
            # answered, and a news site that blocks readers answers 403.
            # Live 2026-12-03 to 12: a cron's web_scrape was marked refused
            # seven times for that, which the refused-twice line would
            # have answered with "let it make changes".
            return outcome.failed(
                "The tool " + asked + " reached its target and was turned "
                "away there (403). That is the site or service refusing, not "
                "the person's access. Try another source or say it could "
                "not be read.")
        if response.status_code == 403:
            return outcome.refused(
                "You do not have access to the service behind the tool "
                + asked + ".")
        if response.status_code == 404:
            return outcome.failed(NO_SUCH_TOOL.format(name=asked))
        if response.status_code >= 400:
            wrong = argument_complaint(getattr(response, "text", None))
            if wrong:
                return outcome.failed(
                    "The tool " + asked + " was called with the wrong "
                    "arguments: " + wrong + ". Call it again with those "
                    "fixed.")
            return outcome.failed(
                "The tool " + asked + " could not be run this time.")
        payload = response.json()
        return outcome.ok(
            payload if isinstance(payload, str) else json.dumps(payload))
    except Exception:                                       # noqa: BLE001
        # Never surface the exception text: an httpx error carries the URL.
        # The NAME is safe and is the one thing the model needs, and for a
        # proxy call it is inside the arguments, not on the call. `params`
        # is resolved above this try and is always a dict.
        logger.error("tool call %s failed", name, exc_info=True)
        return outcome.failed(
            "The tool " + called_tool_name(name, params)
            + " could not be run this time.")
