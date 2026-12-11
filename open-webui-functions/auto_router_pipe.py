"""
title: Auto (Free)
author: Ralph Benitez
version: 1.0.0
description: One "Auto" model that reads your question and routes it to the best FREE model on OpenRouter - code questions to a code model, math and logic to a reasoning model, everything else to a general model. No paid model is ever used.
"""

# Why a pipe and not a LiteLLM container:
# the whole feature is ~60 lines of routing rules plus a call to OpenRouter.
# Running it as a pipe keeps it inside the Open WebUI process that is already up,
# so it costs no extra container and no extra RAM on a box that runs near its
# memory limit. A LiteLLM gateway would have added a 400MB container for the same
# result. The routing logic is kept in plain, tested functions (see
# tests/test_auto_router_pipe.py) so it can be verified without a key or network.

import asyncio
import json
import os
import re
import time
from urllib.parse import quote
from typing import Any, AsyncIterator, Callable, Optional, Union

import httpx
from pydantic import BaseModel, Field

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

#: Taking turns is off: no pipe appends one of these. The PAGE still parses
#: them, in integrations-ui.js, so a marker reaching a stored message would
#: start a turn flow nothing asked for. An agent can produce this shape by
#: accident or because somebody told it to, which makes it text from a model
#: and not ours to trust. Strip on the way out, append never.
AIUI_TURNS_STRIP_RE = re.compile(r"<!--\s*aiui:turns\b[^>]*-->")
# A creation's line as the service declares it (agent_artifacts.LINE), the
# only thing `_show` will write into a reply in progress.
AIUI_CREATION_LINE_RE = re.compile(
    r"\[aiui-artifact\]: #creation/[A-Za-z0-9][A-Za-z0-9._-]{0,119}")

#: Said when IO could not be reached at all, so this answer is the free
#: model's alone and has none of the person's connected apps behind it.
#:
#: It exists because the silence was worse than the outage. Measured on
#: production 2026-11-16: a deploy restarted the service for about twenty
#: seconds, a plainly-Airtable request landed in that window, and the free
#: model answered "I don't have the ability to modify Airtable in this
#: reply" about an account that was connected and working. The routing was
#: never at fault; the same wording scores its tool 3 out of 3 against the
#: live picker. The platform simply denied a capability it has, at the
#: moment somebody asked for it.
#:
#: Carries no URL and no host on purpose: an httpx error quotes the
#: internal address, and that is neither the person's business nor safe to
#: put on a screen.
UNREACHABLE_LINE = ("Could not reach your connected apps just now, so this "
                    "answer does not use them. Try again in a moment.")
# The line _footer appends, so a background job's answer can drop it.
FOOTER_RE = re.compile(r"\n\n\*Auto-routed to the free \w+ model `[^`]*`\.\*\s*$")

# ---------------------------------------------------------------------------
# Routing rules (pure, no I/O, unit tested). pick_category returns one of
# "coder" / "reasoning" / "general"; the Pipe maps that to a real free model id
# via its Valves, so swapping a model is a settings change, not a code edit.
# ---------------------------------------------------------------------------
DEFAULT_CATEGORY = "general"

# When the chosen free model is rate-limited (429) or errors, Auto retries these
# in order so a busy free provider never dead-ends the user.
#
# Re-measured 2026-10-29, and the result is why this block changed shape. Of
# the six ids the router shipped with, FOUR had been withdrawn, including
# MODEL_GENERAL, which is where most questions land. That left a general or a
# maths question with exactly one surviving candidate, liquid/lfm-2.5-2.6b,
# and that one answered 429 on three probes out of three. So Auto was not
# giving weaker answers, it was giving none: "every free model was
# rate-limited or failed".
#
# A single probe is not reliability, which the last round learned the hard
# way, so every id below answered THREE probes of a real question (not
# arithmetic: "what is the difference between a webhook and a cron job").
# The order is measured reliability first, then speed.
#
# Deliberately excluded, and why. Each one of these looked fine on one probe:
#   liquid/lfm-2.5-2.6b:free        429 on 3 of 3, after passing a single probe
#   poolside/laguna-s-2.1:free      429 on 3 of 3 (laguna-xs likewise)
#   nvidia/nemotron-3.5-lightning   200 with an EMPTY body on 2 of 3
#   nvidia/nemotron-3-ultra-550b    answered arithmetic, then a body with no
#                                   choices on a longer question. 550B and
#                                   1M context, so worth re-probing later.
#   google/gemma-4-*:free           429
#   thinkingmachines/inkling*:free  403, not available on this account
#   xingchen-agi/xing4.0-29b:free   429
FALLBACK_POOL = [
    # 3/3, and the only id that also held up on multi-step reasoning (twice)
    # and on exact instruction following. Vision-capable, which is why an
    # attached image is worth sending it.
    "nvidia/nemotron-3.5-super-vl:free",        # 2.5-6.4s, 1M context
    # 3/3 and the fastest, but it returns an EMPTY body on longer work (two
    # attempts at a six-step word problem, both empty). Fine as a fallback
    # because an empty 200 already falls through to the next model.
    "recursive/flint-v1.0:free",                # 2.3-4.5s
    "cohere/north-mini-code:free",              # 1.6-15.2s, code-trained
    "dots-studio/dots-3-note-preview:free",     # 3.1-5.7s, empty on one probe
    # 2/3, and 26s when it does answer. Last resort only.
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
]

#: OpenRouter's free ids rotate: a model that worked last month can be gone
#: today, and asking for a withdrawn id fails exactly like a rate limit. That
#: is what made this router look permanently broken rather than occasionally
#: busy, so the ids above are checked against what is actually being served
#: before any of them is tried. Fresh ids alone would have rotted the same way.
_MODELS_URL = "https://openrouter.ai/api/v1/models"
AVAILABLE_TTL_SECONDS = 900
_available_ids: set = set()
_available_at = 0.0


async def _available_models(key: str) -> set:
    """Model ids OpenRouter is serving right now, cached for a quarter hour.

    Fails OPEN, twice over: a fetch that errors returns whatever was cached
    before, and an empty result is never cached. A router that refuses to try
    anything because it could not read a catalogue is worse than one that
    tries an id that turns out to be gone.
    """
    global _available_ids, _available_at
    now = time.time()
    if _available_ids and now - _available_at < AVAILABLE_TTL_SECONDS:
        return _available_ids
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                _MODELS_URL, headers={"Authorization": f"Bearer {key}"})
            r.raise_for_status()
            ids = {m.get("id") for m in (r.json().get("data") or []) if m.get("id")}
    except Exception:
        return _available_ids
    if ids:
        _available_ids = ids
        _available_at = now
    return _available_ids


def _keep_available(candidates: list, available: set) -> list:
    """The candidates OpenRouter still serves, in order.

    Never returns empty: if the catalogue says none of them exist, that is far
    more likely to mean the catalogue is wrong than that every model vanished,
    so the caller still gets its list and finds out by asking.
    """
    if not available:
        return candidates
    live = [m for m in candidates if m in available]
    return live or candidates


#: Ids OpenRouter serves that are not general chat models, so topping up must
#: never reach for one. nvidia/nemotron-3.5-content-safety:free is a safety
#: classifier: it is free, it is live, and it would answer a question about
#: invoices with a safety verdict.
_NOT_CHAT = ("content-safety", "-guard", "moderation", "embed", "rerank")

#: How many models one message may try. Without a cap, topping up from a
#: catalogue of sixteen lets a single question spend a minute being refused
#: by ids nobody has ever probed.
MAX_CANDIDATES = 7


def _top_up(candidates: list, available: set) -> list:
    """The candidates, then any other free chat model the catalogue serves.

    This is the half that was missing, and it is why four withdrawn ids could
    take the chat down without anybody noticing. `_keep_available` only ever
    SHRINKS the list, so as ids rot the pool quietly empties: on 2026-10-29 a
    general question was left with exactly one candidate, and that one was
    permanently rate-limited. Nothing said so. The chat just reported that
    every free model was busy, which read like a bad afternoon on the free
    tier rather than a pool that had rotted away months earlier.

    Measured ids keep their order at the front, because they are the ones
    known to answer. What gets appended is unprobed, which is worth trying
    only once the known-good ones have all failed, and is still far better
    than having nothing left to try.
    """
    out = list(candidates)
    if available:
        for mid in sorted(available):
            if len(out) >= MAX_CANDIDATES:
                break
            if (mid.endswith(":free") and mid not in out
                    and not any(bad in mid for bad in _NOT_CHAT)):
                out.append(mid)
    return out[:MAX_CANDIDATES]


RULES = {
    "coder": [
        "code", "coding", "program", "programming", "function", "bug", "debug",
        "error", "exception", "traceback", "stack trace", "compile", "syntax",
        "refactor", "api", "endpoint", "regex", "query", "sql", "database",
        "python", "javascript", "typescript", "java", "golang", "rust", "c++",
        "html", "css", "react", "docker", "kubernetes", "git", "algorithm",
        "script", "class", "variable", "array", "loop",
    ],
    "reasoning": [
        "solve", "calculate", "compute", "equation", "math", "mathematics",
        "algebra", "geometry", "calculus", "integral", "derivative",
        "probability", "proof", "prove", "theorem", "logic", "puzzle", "riddle",
        "reason", "reasoning", "step by step", "how many", "what is the value",
    ],
}


def _csv_report_kind(text: str) -> str:
    simple = re.fullmatch(r"\s*(?:please\s+)?(?:make|create|build|generate|show|give)\s+"
                          r"(?:me\s+)?(?:a\s+)?(?:dashboard|report|chart|graph|slides|deck|presentation)"
                          r"[.!?\s]*", text, re.I)
    if not simple and not re.search(r"\b(csv|attached file|uploaded file)\b", text, re.I):
        return ""
    if not re.search(r"\b(make|create|build|generate|turn|convert|show|give|visualize)\b", text, re.I):
        return ""
    if re.search(r"\b(slides?|presentation|deck)\b", text, re.I):
        return "slides"
    return "data" if re.search(r"\b(dashboards?|reports?|charts?|graphs?)\b", text, re.I) else ""


async def _owned_csv(file_id, user_id):
    from open_webui.models.files import Files
    from open_webui.storage.provider import Storage

    record = await Files.get_file_by_id_and_user_id(file_id, user_id)
    if not record or not record.path or not record.filename.lower().endswith(".csv"):
        return None
    def read():
        with open(Storage.get_file(record.path), "rb") as source:
            return source.read(2 * 1024 * 1024 + 1)
    return record.filename, await asyncio.to_thread(read)


def _last_user_text(messages) -> str:
    """The most recent user turn's text. Multimodal turns arrive as a list of
    parts; join the text ones so a "refactor this" with an attached image still
    routes on its words."""
    for m in reversed(messages or []):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return " ".join(p.get("text", "") for p in content
                            if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _score(text: str, keywords) -> int:
    """Distinct keywords present, matched on word boundaries so "api" does not
    fire on "apiece"."""
    hits = 0
    for kw in keywords:
        if kw.isalpha():
            if re.search(rf"\b{re.escape(kw)}\b", text):
                hits += 1
        elif kw in text:  # phrases ("step by step") and tokens ("c++")
            hits += 1
    return hits


def pick_category(messages) -> str:
    """Choose a route for a question. The category with the most keyword hits
    wins; a tie or no hits falls through to general. A code fence is treated as
    a strong code signal so a one-line snippet still routes to the coder."""
    text = _last_user_text(messages).lower()
    if not text.strip():
        return DEFAULT_CATEGORY
    scores = {cat: _score(text, kws) for cat, kws in RULES.items()}
    if "```" in text:
        scores["coder"] = scores.get("coder", 0) + 3
    best = max(scores, key=lambda c: scores[c])
    return best if scores[best] > 0 else DEFAULT_CATEGORY


class Pipe:
    """The single "Auto (Free)" model. Reads the question, picks a free model,
    streams OpenRouter's answer back."""

    class Valves(BaseModel):
        OPENROUTER_API_KEY: str = Field(
            default_factory=lambda: os.environ.get("OPENROUTER_API_KEY", ""),
            description="OpenRouter API key (free tier). Read from env by default.",
        )
        # Model ids are OpenRouter :free ids and DO rotate. If a route starts
        # failing, re-check https://openrouter.ai/api/v1/models and update here.
        MODEL_GENERAL: str = Field(
            # Was nex-agi/nex-n2.5-mini:free, withdrawn. General is where most
            # questions land, so this one id being dead is most of why Auto
            # stopped answering at all. This is the only id that held up on
            # every probe: 3/3 live, correct multi-step reasoning twice, and
            # exact instruction following.
            default="nvidia/nemotron-3.5-super-vl:free",
            description="Free model for general questions.",
        )
        MODEL_CODER: str = Field(
            default="cohere/north-mini-code:free",
            description="Free model for code questions.",
        )
        MODEL_REASONING: str = Field(
            # Was nvidia/nemotron-3-super-120b-a12b:free, withdrawn. The same
            # id as general on purpose: of the models still served, it is the
            # only one that got a six-step word problem right twice without
            # taking 26 seconds over it. The category is kept so an admin can
            # repoint it the moment something better appears.
            default="nvidia/nemotron-3.5-super-vl:free",
            description="Free model for math and logic questions.",
        )
        SHOW_ROUTE: bool = Field(
            default=True,
            description="Append a small note of which free model answered.",
        )
        TIMEOUT_SECONDS: int = Field(default=120, description="HTTP timeout.")
        # Ralph's team is standardising on this model, so the agents have to
        # answer here too. The tasks service decides who is named or awake;
        # this pipe only asks, and only answers for itself when nobody is.
        TASKS_URL: str = Field(
            default_factory=lambda: os.environ.get("TASKS_URL", "http://tasks:8210"),
            description="The tasks service, which owns the agents.",
        )
        INTERNAL_SECRET: str = Field(
            default_factory=lambda: os.environ.get("INTERNAL_CALLBACK_SECRET", ""),
            description="Read from the environment by default.",
        )

    def __init__(self):
        self.valves = self.Valves()

    async def _agents_first(self, body: dict, user_email: str, emit=None):
        """(reply, status) from whichever agents were named or awake, or
        None when nobody was and this pipe should answer as usual.

        `status` is the one line to leave on screen: "Answered by Mia" when
        a real agent spoke, "Used your email" when the assistant read
        something, and "" when neither, because nothing happened worth
        reporting. The service decides it, since only the service knows
        which of the three it was. Getting that distinction wrong is what
        put "Answered by your agent" over an answer with no agent in it
        (2026-10-28): "instead of answered by your agent just make it
        answer directly ... since no mention of his agents".

        `emit` is Open WebUI's event emitter, used to say what is happening
        WHILE it happens rather than only at the end.

        route_only is what makes this safe to call from here: IO answers
        for itself THROUGH this pipe, so without it the service would ask
        IO, which would ask this pipe, which would ask the service. With
        it, an unnamed message gets an empty list back and falls through.

        Never raises. The agents are a bonus on top of a working free
        model, so a service outage costs the agents, never the answer.
        """
        if not user_email:
            return None
        payload = {"user_email": user_email,
                   "chat_id": (body.get("chat_id")
                               or (body.get("metadata") or {}).get("chat_id")
                               or "web"),
                   "messages": body.get("messages") or [],
                   "route_only": True}
        data, may_retry = await self._ask_streaming(payload, emit)
        # `may_retry` is True only when the request was never ACCEPTED, so
        # nothing can have run. That, plus a one-shot POST that also fails,
        # is the single state in which it is both true and safe to say the
        # apps were out of reach.
        #
        # Everything else stays silent, and both reasons are load-bearing.
        # IO answering and deciding nobody should take the message is the
        # ordinary path for most messages, so a line there would be noise
        # on every greeting. A stream that was accepted and then failed may
        # ALREADY have run the turn, tools and all, so telling somebody
        # their apps were unreachable could have them send the same email
        # twice.
        never_reached = data is None and may_retry
        if never_reached:
            data = await self._ask_plain(payload)
            never_reached = data is None
        if data is None:
            if never_reached:
                await self._say(emit, UNREACHABLE_LINE)
            return None
        turns = data.get("turns")
        if not isinstance(turns, list) or not turns:
            return None
        # With the agents' faces where the service offers them (2026-10-27).
        rendered = data.get("rendered_web") or data.get("rendered")
        if not (isinstance(rendered, str) and rendered.strip()):
            return None
        # The line to leave on screen. The SERVICE decides it (2026-10-29):
        # it is the only place that knows whether a real agent spoke, or
        # the assistant read something, or neither. The name scan below is
        # the fallback for a service too old to send one.
        status = data.get("status")
        if not isinstance(status, str):
            status = ""
            # The assistant sets agent=None on its turn. A name here means
            # a real agent of this person's spoke, and only then is there
            # anybody to name in the status line.
            for t in turns:
                a = t.get("agent") if isinstance(t, dict) else None
                if isinstance(a, dict) and a.get("name"):
                    status = "Answered by %s" % a["name"]
                    break
        return AIUI_TURNS_STRIP_RE.sub("", rendered).rstrip(), status

    async def _ask_streaming(self, payload: dict, emit):
        """Ask /agents/chat/stream and say each line as it arrives.

        This is what ends the silent wait. Measured live 2026-10-29: 9.5s
        for "check my inbox" and 12.3s for an attachment an agent took,
        with nothing on screen for any of it.

        Returns (reply, may_retry). Both halves matter, and collapsing them
        into one Optional was a real bug:

        `may_retry` is True only when the request was never accepted, so
        nothing can have run and the caller is free to fall back to the
        one-shot POST. That is the case the fallback exists for: the pipe
        is a database row and the service is a container, they are never
        updated in the same instant, and a service without this route
        answers 404 here.

        Once the response is accepted the turn IS running, so `may_retry`
        is False from then on, whatever goes wrong afterwards. Retrying a
        turn that may have run could send the same email twice.
        """
        url = self.valves.TASKS_URL.rstrip("/") + "/agents/chat/stream"
        headers = {"X-Internal-Secret": self.valves.INTERNAL_SECRET}
        reply = None
        accepted = False
        try:
            async with httpx.AsyncClient(timeout=self.valves.TIMEOUT_SECONDS) as client:
                async with client.stream("POST", url, headers=headers,
                                         json=payload) as r:
                    if r.status_code != 200:
                        return None, True
                    # The headers arrive before the work finishes, so a 200
                    # means the service has taken the turn on.
                    accepted = True
                    event = ""
                    async for line in r.aiter_lines():
                        if line.startswith("event:"):
                            event = line[len("event:"):].strip()
                            continue
                        if not line.startswith("data:"):
                            continue          # a ping, a comment, or a gap
                        raw = line[len("data:"):].strip()
                        try:
                            parsed = json.loads(raw) if raw else None
                        except json.JSONDecodeError:
                            continue
                        if event == "status" and isinstance(parsed, dict):
                            await self._say(emit, str(parsed.get("line") or ""))
                        elif event == "artifact" and isinstance(parsed, dict):
                            await self._show(emit, str(parsed.get("line") or ""))
                        elif event == "reply" and isinstance(parsed, dict):
                            reply = parsed
                        elif event == "error":
                            return None, False
        except Exception:                                   # noqa: BLE001
            # Never the exception text: an httpx error carries the URL.
            return reply, not accepted
        return reply, False

    async def _say(self, emit, line: str) -> None:
        """One progress line, and never at the answer's expense.

        Open WebUI's socket can go away mid-turn. Before this was its own
        try, a dead status socket raised inside the read loop and cost the
        whole reply: the person lost the answer because the service could
        not tell them it was coming. Found by its own test, not in
        production, which is the point of having written the test.
        """
        if not line:
            return
        try:
            await self._emit(emit, line)
        except Exception:                                   # noqa: BLE001
            pass

    async def _show(self, emit, line: str) -> None:
        """Write a creation's line into the reply while it is still being
        written, so the page shows it, with its loading screen, at once.

        2026-12-11: the creation was drawn only from the finished reply,
        which comes after another model round, so the person saw nothing
        while it was made. Open WebUI saves a "message" event into the
        reply as it arrives, and the page reads creations from there. The
        line is a markdown link definition, so nothing shows as text; the
        finished reply carries it too (agent_artifacts.carried). Only the
        one kind of line, and never at the answer's expense.
        """
        if not emit or not AIUI_CREATION_LINE_RE.fullmatch(line or ""):
            return
        try:
            await emit({"type": "message", "data": {"content": line + "\n\n"}})
        except Exception:                                   # noqa: BLE001
            pass

    async def _ask_plain(self, payload: dict) -> Optional[dict]:
        """The one-shot POST, for a service without the stream route. No
        progress lines, which is exactly how it behaved before."""
        try:
            async with httpx.AsyncClient(timeout=self.valves.TIMEOUT_SECONDS) as client:
                r = await client.post(
                    self.valves.TASKS_URL.rstrip("/") + "/agents/chat",
                    headers={"X-Internal-Secret": self.valves.INTERNAL_SECRET},
                    json=payload)
                if r.status_code != 200:
                    return None
                data = r.json()
        except Exception:                                   # noqa: BLE001
            return None
        return data if isinstance(data, dict) else None

    def pipes(self) -> list[dict]:
        return [{"id": "auto", "name": "Auto (Free)"}]

    def _model_for(self, category: str) -> str:
        return {
            "coder": self.valves.MODEL_CODER,
            "reasoning": self.valves.MODEL_REASONING,
        }.get(category, self.valves.MODEL_GENERAL)

    #: Said to the free model before anything else, because it has no tools
    #: and does not know it.
    #:
    #: Reported repeatedly on 2026-10-29. Asked to create an agent, it
    #: answered "Created: Crane is now your dedicated cron-jobs agent", then
    #: "Crane is now active", then "Hi! Crane is live and monitoring your
    #: schedules right now". No agent was ever created. Earlier the same day
    #: it went the other way and said "I can't actually create agents or
    #: scheduled cron jobs inside your platform", which is also false.
    #:
    #: Both come from the same hole: this model is answering for a platform
    #: it knows nothing about. Inventing success is much the worse of the
    #: two, because the person walks away believing they have something they
    #: do not, and only finds out when they look for it.
    #:
    #: So it is told the one thing it must not get wrong: it has no hands.
    #: It is deliberately NOT told to say the platform cannot do these
    #: things, because the platform can, and that was the other failure.
    NO_HANDS = (
        "You are the free chat model inside the IO platform. You are "
        "answering directly and you have NO tools in this reply, so you "
        "cannot read mail, see a calendar, create an agent, make a cron "
        "job, build an app or change anything.\n\n"
        "Never say or imply that you have done any of those. Do not write "
        "'Created:', 'Done', 'is now active' or 'is live' about anything in "
        "this platform. If the person asked for something to be made or "
        "changed, say plainly that it has not been done yet and ask them to "
        "say it once more so it can be carried out.\n\n"
        "Equally, never tell them the platform cannot do it. It can: it "
        "creates agents, schedules, automations, videos, documents and apps, "
        "and reads their mail, calendar and Drive. The limit is this reply, "
        "not the product."
    )

    def _with_no_hands(self, messages: list) -> list:
        """The conversation with that note in front of it."""
        return [{"role": "system", "content": self.NO_HANDS}] + list(messages or [])

    def _payload(self, body: dict, model: str) -> dict:
        """Only forward fields OpenRouter accepts; Open WebUI adds extras
        (model name, user, metadata) that would be rejected."""
        out = {"model": model,
               "messages": self._with_no_hands(body.get("messages") or [])}
        for k in ("stream", "temperature", "top_p", "max_tokens",
                  "frequency_penalty", "presence_penalty", "stop"):
            if body.get(k) is not None:
                out[k] = body[k]
        return out

    async def _emit(self, emitter: Optional[Callable], description: str,
                    done: bool = False) -> None:
        if emitter:
            await emitter({"type": "status",
                           "data": {"description": description, "done": done}})

    def _candidates(self, category: str) -> list:
        """Primary model for the category, then reliable fallbacks, deduped."""
        out = [self._model_for(category)]
        for m in FALLBACK_POOL:
            if m not in out:
                out.append(m)
        return out

    async def _csv_report(self, files, kind, user):
        ids = []
        for item in files:
            if not isinstance(item, dict) or item.get("type") != "file":
                continue
            meta = item.get("file") or {}
            name = item.get("name") or meta.get("filename") or ""
            file_id = item.get("id") or meta.get("id")
            if str(name).lower().endswith(".csv") and file_id and file_id not in ids:
                ids.append(file_id)
        if not ids:
            return None
        if len(ids) > 1:
            return "Attach one CSV at a time so I can build the report from the right file."
        if not user.get("id") or not user.get("email"):
            return "Sign in to create a report from your CSV."
        try:
            attachment = await _owned_csv(ids[0], user["id"])
            if not attachment:
                return "I could not open your CSV. Please attach the file again."
            name, raw = attachment
            if len(raw) > 2 * 1024 * 1024:
                return "Choose a CSV file of 2 MiB or less."
            async with httpx.AsyncClient(timeout=30) as client:
                reply = await client.post(self.valves.TASKS_URL.rstrip("/") + "/api/tasks/creations/from-csv",
                                          params={"kind": kind}, content=raw, headers={
                                              "Content-Type": "text/csv", "X-User-Email": user["email"],
                                              "X-Csv-Filename": quote(name, safe="")})
            if reply.is_success:
                saved = reply.json()
                return ("Your CSV row-count report is ready in Creations.\n\n"
                        f"[aiui-artifact]: #creation/{saved['id']}.{saved['version']}")
            if reply.status_code in (409, 413, 422):
                detail = reply.json().get("detail")
                if isinstance(detail, str):
                    return detail
        except (OSError, httpx.HTTPError, ValueError, KeyError):
            pass
        return "I could not create the CSV report. Try uploading the file in Creations."

    async def pipe(
        self,
        body: dict,
        __user__: dict = None,
        __event_emitter__: Callable[[dict], Any] = None,
        __chat_id__: Optional[str] = None,
        __metadata__: Optional[dict] = None,
        __task__: Optional[str] = None,
    ) -> Union[str, AsyncIterator[str]]:
        files = (__metadata__ or {}).get("files") or []
        if files and not __task__:
            kind = _csv_report_kind(_last_user_text(body.get("messages") or []))
            if kind:
                result = await self._csv_report(files, kind, __user__ or {})
                if result is not None:
                    return result
        category = pick_category(body.get("messages") or [])
        key = self.valves.OPENROUTER_API_KEY or os.environ.get("OPENROUTER_API_KEY", "")
        if not key:
            return ("Auto router is not configured: OPENROUTER_API_KEY is missing. "
                    "Add it to the environment or this function's valves.")
        if not body.get("messages"):
            return "No message to answer."

        if __task__:
            # Open WebUI's own background job (a title, tags, follow ups),
            # sent here because no task model is set. It is not a message
            # from the person, so it never reaches the agents: on 2026-10-27
            # these ran an agent three times for one message. The free model
            # answers it as it always did, whole, with no footer, which would
            # otherwise end up inside the title.
            available = await _available_models(key)
            candidates = _top_up(
                _keep_available(self._candidates(category), available), available)
            out = await self._complete({**body, "stream": False},
                                       self._headers(key), category, candidates, None)
            return FOOTER_RE.sub("", out) if isinstance(out, str) else out

        # Open WebUI pops `metadata` off the body before a pipe sees it and
        # hands the chat over as __chat_id__. Without it every chat was
        # "web", so a pin or a held question followed the person into every
        # other chat.
        chat_id = __chat_id__ or (__metadata__ or {}).get("chat_id")
        if chat_id:
            body = {**body, "chat_id": chat_id}

        # An agent named, awake, or the one Jev is sure should take this
        # answers instead of a free model, so "hi mia" reaches Mia here the
        # same as it does on IO, and "chase the overdue invoices" reaches
        # whoever keeps the books. The tasks service decides; this pipe
        # only asks, and says so while the person waits.
        # Still no "Choosing who answers..." before the fact: in the
        # ordinary case nothing is being chosen, the person named nobody,
        # and that line only made the wait look like a decision. What is
        # said now (2026-10-29) is said by the service, as it happens and
        # only when it is true of this message: "Mia is answering...",
        # "Reading your email...". A question the free model takes still
        # says nothing at all, because nothing is happening to it.
        answered = await self._agents_first(
            body, (__user__ or {}).get("email") or "", __event_emitter__)
        if answered is not None:
            reply, status = answered
            await self._emit(__event_emitter__, status, done=True)
            return reply
        await self._emit(__event_emitter__, "", done=True)

        candidates = self._candidates(category)
        # Drop the withdrawn ids before spending a retry on one: a withdrawn
        # id and a rate-limited one fail identically from here, so without
        # this the pool gets burned on models that could not have answered
        # whatever was asked. Then top the list back up from the catalogue,
        # so a round of withdrawals can never leave the chat with nothing
        # left to try.
        available = await _available_models(key)
        candidates = _top_up(_keep_available(candidates, available), available)
        headers = self._headers(key)
        if body.get("stream"):
            return self._stream(body, headers, category, candidates, __event_emitter__)
        return await self._complete(body, headers, category, candidates, __event_emitter__)

    def _headers(self, key: str) -> dict:
        return {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://ai-ui.coolestdomain.win",
            "X-Title": "AIUI Auto Router",
        }

    def _footer(self, category: str, model: str) -> str:
        return (f"\n\n*Auto-routed to the free {category} model `{model}`.*"
                if self.valves.SHOW_ROUTE else "")

    async def _complete(self, body, headers, category, candidates, emitter) -> str:
        last_err = "no candidates"
        for model in candidates:
            await self._emit(emitter, f"Trying free {category} model ({model})...")
            try:
                async with httpx.AsyncClient(timeout=self.valves.TIMEOUT_SECONDS) as client:
                    r = await client.post(OPENROUTER_URL, json=self._payload(body, model),
                                          headers=headers)
                if r.status_code == 200:
                    content = (r.json()["choices"][0]["message"].get("content") or "").strip()
                    if content:
                        await self._emit(emitter, f"Answered by {model}", done=True)
                        return content + self._footer(category, model)
                    last_err = f"{model} returned empty"
                else:
                    last_err = f"{model} -> {r.status_code}: {r.text[:120]}"
            except Exception as e:
                last_err = f"{model}: {e}"
        await self._emit(emitter, "All free models were busy", done=True)
        return ("[auto-router] every free model was rate-limited or failed. "
                f"Last: {last_err}. Try again in a moment.")

    async def _stream(self, body, headers, category, candidates,
                      emitter) -> AsyncIterator[str]:
        last_err = "no candidates"
        for model in candidates:
            await self._emit(emitter, f"Trying free {category} model ({model})...")
            got_any = False
            try:
                async with httpx.AsyncClient(timeout=self.valves.TIMEOUT_SECONDS) as client:
                    async with client.stream("POST", OPENROUTER_URL,
                                             json=self._payload(body, model),
                                             headers=headers) as r:
                        if r.status_code != 200:
                            detail = (await r.aread()).decode("utf-8", "replace")[:120]
                            last_err = f"{model} -> {r.status_code}: {detail}"
                            continue  # rate-limited/error: try the next model
                        async for line in r.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            data = line[len("data:"):].strip()
                            if data == "[DONE]":
                                break
                            try:
                                delta = json.loads(data)["choices"][0]["delta"].get("content")
                            except (json.JSONDecodeError, KeyError, IndexError):
                                continue
                            if delta:
                                got_any = True
                                yield delta
            except Exception as e:
                last_err = f"{model}: {e}"
                if got_any:
                    return  # already streamed partial content; cannot fall back
                continue
            if got_any:
                await self._emit(emitter, f"Answered by {model}", done=True)
                footer = self._footer(category, model)
                if footer:
                    yield footer
                return
            last_err = f"{model} returned empty"  # 200 but nothing: try next
        await self._emit(emitter, "All free models were busy", done=True)
        yield ("\n\n[auto-router] every free model was rate-limited or failed. "
               f"Last: {last_err}. Try again in a moment.")


