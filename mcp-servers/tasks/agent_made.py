"""Was an agent really made this turn? The service decides, not the model.

Live 2026-11-27: "yes, create Wren" ran create_agent five times, every call
a preview, and the reply said "Wren is created." Nothing was. The same
happened on 2026-10-29 ("Crane is now active"). ``agent_tools.execute_tool_call``
calls ``note`` for every tool call; the main chat route opens
``collecting()`` per request and passes the answer through ``checked``.
Pure decisions, no I/O, and nothing here raises.
"""
from __future__ import annotations

import contextlib
import contextvars
import re

import agent_activity

_TOOL = "create_agent"
_MADE = "Made "
PREVIEW_START = "Here is the agent I would create."

_seen: contextvars.ContextVar = contextvars.ContextVar("agent_made_seen",
                                                        default=None)

#: Words that say an agent exists now.
_CLAIM = re.compile(
    r"\b(?:is|has been|was)\s+(?:now\s+)?(?:created|made)\b"
    r"|\bI(?:'ve| have)?\s+(?:just\s+)?(?:created|made)\b", re.I)
#: In the same sentence, these make it a promise or a denial, not a claim.
_NOT_YET = re.compile(r"\b(?:not|nothing|yet|once|when|after|will|until|if)\b"
                      r"|n't\b|n’t\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_CODE_LINE = re.compile(r"\n*\(confirm code: [^)]*\)\s*$")
_NAME = re.compile(r"^Name: *(.+)$", re.M)
_DRAFT_CODE = re.compile(r"\n\n\(confirm code: ([0-9a-f]{12})\)\s*$")
_drafts = contextvars.ContextVar("main_chat_agent_drafts", default=None)

_EXPLAIN = re.compile(r"^\s*(how (?:do|can|would|to)|where|what|explain|show me how|can I)\b", re.I)
_AGENT_OBJECT = re.compile(r"\b(?:make|create|build|set up)\s+(?:(?:me|us)\s+)?"
                           r"(?:(?!(?:for|of|with|to|that|from)\b)[\w-]+\s+){0,5}"
                           r"agents?\b", re.I)
_OFFER = re.compile(
    r"\b(?i:shall I|should I|want me to|like me to|ready to|can I|I can|I will|I['’]ll)"
    r"\s+(?i:make|create|build)\s+"
    r"(?:(?i:her|him|it|(?:the|this|that|your|an?) (?:AI )?agent)|[A-Z][a-zA-Z0-9]{1,23})"
    r"\b(?:\s+(?i:now|for you))?\s*[.!?]")

NO_DRAFT = ("I couldn't prepare a preview to save. Ask me to preview the agent "
            "with its name and instructions.")
UNAVAILABLE = "Agent Builder is unavailable for this account."


def creation_request(text):
    return bool(_AGENT_OBJECT.search(text) and not _EXPLAIN.search(text))


def offered_draft(text, context):
    """An older model-written offer can request a new preview, never a save."""
    return bool(_OFFER.search(text) and
                (re.search(r"\bagent\b", context + "\n" + text, re.I)
                 or re.search(r"\binstructions\s*:", text, re.I)))


def explicitly_confirms(text, drafts):
    names = [re.escape(d["arguments"]["name"]) for d in drafts]
    target = "them|all of them" if len(names) > 1 else "it|her|him|the agent|" + names[0]
    return bool(re.fullmatch(r"(?:yes[, ]+)?(?:please )?(?:make|create) (?:"
                             + target + r")(?: please)?[.!]?", text.strip(), re.I))


def claims_creating(answer):
    return claims_made(answer) or bool(re.search(
        r"(?:^|[.!?]\s+)(?:I(?:'m| am)\s+)?(?:creating|making)\b|^created\b",
        str(answer or "").strip(), re.I))


@contextlib.contextmanager
def collecting_drafts():
    """Only the main assistant's own tool loop can propose a chat draft."""
    drafts = []
    token = _drafts.set(drafts)
    try:
        yield drafts
    finally:
        _drafts.reset(token)


def draft_from_result(arguments, result):
    """Pair the issued code with the arguments and preview it belongs to."""
    if not isinstance(result, str) or not result.startswith(PREVIEW_START):
        return None
    code = _DRAFT_CODE.search(result)
    if not code:
        return None
    args = {k: arguments[k] for k in ("name", "instructions", "role", "access", "skills")
            if k in arguments}
    return {"arguments": dict(args, confirm=code[1]), "preview": result[:code.start()]}


def record_draft(arguments, result):
    drafts = _drafts.get()
    if drafts is not None:
        draft = draft_from_result(arguments, result)
        if draft and draft not in drafts:
            drafts.append(draft)


def _named(tool) -> bool:
    return isinstance(tool, str) and (tool == _TOOL or tool.endswith("_" + _TOOL))


@contextlib.contextmanager
def collecting():
    """Open a fresh list for this request; ``note`` appends to it."""
    seen: list = []
    token = _seen.set(seen)
    try:
        yield seen
    finally:
        _seen.reset(token)


def note(tool, status, result) -> None:
    """Record what one create_agent call did: "made", "preview" or nothing."""
    try:
        seen = _seen.get()
        if seen is None or not _named(tool) or status != agent_activity.STEP_OK:
            return
        text = result if isinstance(result, str) else ""
        if text.startswith(_MADE):
            seen.append(("made", text))
        elif text.startswith(PREVIEW_START):
            seen.append(("preview", text))
    except Exception:
        pass


def claims_made(answer) -> bool:
    """True when some sentence of `answer` says an agent was made."""
    if not isinstance(answer, str):
        return False
    return any(_CLAIM.search(s) and not _NOT_YET.search(s)
               for s in _SENTENCE.split(answer))


#: The platform's button to the agents page (app_triage, AI Agents).
_AGENTS_BUTTON = re.compile(r"[ \t]*\[Open AI Agents\]\(#aiui-open:ai-agents\)")


def only_previewed(seen) -> bool:
    """True when this turn's create_agent calls only previewed an agent."""
    kinds = [k for k, _ in seen or []]
    return "preview" in kinds and "made" not in kinds


def without_agents_button(answer, seen):
    """`answer` without the "Open AI Agents" button when the turn only
    previewed an agent: live 2026-11-30, "Here's Robin, nothing created
    yet" sat over that button, and the page it opens had no Robin. Anything
    unexpected comes back as it came."""
    try:
        if not isinstance(answer, str) or not only_previewed(seen):
            return answer
        out = _AGENTS_BUTTON.sub("", answer)
        return re.sub(r"[ \t]+\n", "\n", out).rstrip() if out != answer else answer
    except Exception:
        return answer


def checked(answer, seen):
    """`answer`, or, when this turn only previewed an agent and the answer
    says one was made, the service's own last preview under a line saying
    it is not made yet. Anything unexpected comes back as it came."""
    try:
        if not isinstance(answer, str) or not seen:
            return answer
        kinds = [k for k, _ in seen]
        if "made" in kinds or "preview" not in kinds or not claims_made(answer):
            return answer
        preview = [t for k, t in seen if k == "preview"][-1]
        name = _NAME.search(preview)
        who = name.group(1).strip() if name else "The agent"
        body = _CODE_LINE.sub("", preview).strip()
        body = body.replace(PREVIEW_START + " Nothing has been made yet.", "").strip()
        return ("%s is not made yet. Here is what it would be:\n\n%s"
                % (who, body))
    except Exception:
        return answer
