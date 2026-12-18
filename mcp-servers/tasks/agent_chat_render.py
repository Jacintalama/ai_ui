"""HTML fragments for the agent chat panel.

Every function here returns ONE line with no newline in it. Several of these
fragments travel as SSE `data:`, where a newline is a field separator, so a
multi-line fragment arrives cut into pieces.

Server-rendered rather than assembled in the browser, following the Fusion
page: the panel then has no client-side model of the conversation that can
drift from the server's.
"""
import html
import re
import uuid
from urllib.parse import quote

import agent_chat_replies
import agent_attach
import agent_routing


def esc(s: str) -> str:
    return html.escape(s or "")


def _initials(name: str) -> str:
    """The same two letters the agent's card shows.

    Ported from `initials` in static/agents.html rather than invented, so a
    person recognises the same mark in the panel that they picked from the
    cards. A one-letter mark here and a two-letter mark there read as two
    different agents.
    """
    parts = [p for p in str(name or "").strip().split() if p]
    if not parts:
        return "AI"
    if len(parts) == 1:
        return esc(parts[0][:2].upper())
    return esc((parts[0][0] + parts[-1][0]).upper())


def _hue(name: str) -> int:
    """Ported from `avatarHue` in static/agents.html, character for character.

    Every avatar being the same colour made two agents tell apart only by
    their letters. This must stay identical to the page's version or Ada is
    green on her card and some other colour two inches to the right.
    """
    h = 0
    for ch in str(name or ""):
        h = (h * 31 + ord(ch)) % 360
    return h


def _avatar(name: str) -> str:
    """The agent's mark: one solid hsl(hue 45% 32%), the same fill as its row
    in the conversation list and its card (DESIGN.md, Agent identity). No
    gradient. `h` is an int, so nothing here needs escaping beyond the
    letters, which _initials already escapes."""
    h = _hue(name)
    return (f'<div class="aav" style="background:hsl({h} 45% 32%)">'
            f'{_initials(name)}</div>')


def new_turn_id() -> str:
    """A name for one turn.

    Short enough to sit comfortably in a CSS selector, long enough not to
    collide within one conversation. Generated here, it is always plain
    hex, so turn_body_target/turn_status_target/turn_open escaping it costs
    nothing. It is still done in all three: turn_open already escaped it
    before turn_body_target/turn_status_target existed, so the two either
    agreed with that choice or silently disagreed with it, and disagreeing
    for free was worse than agreeing for free.
    """
    return uuid.uuid4().hex[:12]


def turn_body_target(turn_id: str) -> str:
    """Where one turn's answers land, addressed by id rather than position.

    The first version of this selector was
    `#agent-thread .aturn:last-child .aturn-body`. It matched nothing the
    moment a real round ran: the send response is turn_open + turn_close +
    stream_block(), all appended by ONE beforeend swap, which makes the
    stream block a SIBLING of the turn rather than something inside it, and
    the stream block sits after the turn, so it is the stream block that
    ends up last, not the turn. A queued turn arriving later, also as a
    sibling, made it worse, not better: whichever turn was newest kept
    stealing :last-child from the one a round was still answering, so a
    drain could answer turn 1 into turn 2's body. An id does not move.
    """
    return f"#aturn-{esc(turn_id)} .aturn-body"


def turn_status_target(turn_id: str) -> str:
    """Where one turn's status line lands. See turn_body_target."""
    return f"#aturn-{esc(turn_id)} .aturn-status"


def _when(at) -> str:
    """The data-at attribute for a message said at `at`, or nothing. The
    browser formats it (agent-chat.js stampTimes) in the reader's own time
    zone; the server only passes the recorded instant through."""
    return f' data-at="{esc(str(at))}"' if at else ""


def day_line(day: str) -> str:
    """A line between messages from different days, drawn by thread().
    The browser rewrites the date as Today, Yesterday or the weekday."""
    return f'<div class="aday"><time datetime="{esc(day)}">{esc(day)}</time></div>'


def attachments(files, below: bool = False) -> str:
    """The files under the person's words: a picture as its preview, any
    other file by its name. Never the file's contents, which are for the
    agents (agent_attach.split)."""
    out = []
    for f in files or []:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        name = esc(str(f["name"]))
        thumb = f.get("thumb") if f.get("kind") == "image" else ""
        if isinstance(thumb, str) and thumb.startswith("data:image/"):
            out.append(f'<span class="afile pic"><img src="{esc(thumb)}" alt="{name}">'
                       f'<span>{name}</span></span>')
        else:
            out.append(f'<span class="afile">{name}</span>')
    cls = "afiles below" if below else "afiles"
    return f'<span class="{cls}">{"".join(out)}</span>' if out else ""


def turn_open(text: str, turn_id: str, at=None, attached=None) -> str:
    """One turn: the person's message, a status row, and room for answers.

    Carries its own id because more than one turn can be open on screen at
    once (a queued message opens its own turn while an earlier one is still
    being answered), and one SSE connection answers both, one after another,
    on its way through a drain. Only an id lets a streamed fragment say which
    turn it belongs to regardless of what has been appended after it since.

    A message that carried files shows what was typed and the files by name
    (or preview); `attached` is what the send kept of them, and without it
    the names are read back out of the message itself.
    """
    typed, named = agent_attach.split(text)
    files = attached if attached else named
    return (f'<div class="aturn" id="aturn-{esc(turn_id)}">'
            f'<div class="am user"{_when(at)}><div class="ab">'
            f'{esc(typed)}{attachments(files, below=bool(typed))}</div></div>'
            '<div class="aturn-status"></div>'
            '<div class="aturn-body"></div>')


def turn_close() -> str:
    """Closes the element turn_open left open."""
    return "</div>"


def into_turn(turn_id: str, fragment: str) -> str:
    """Wraps a streamed answer so it swaps into the turn that asked for it.

    Out of band and addressed by id, not left to the SSE element's own swap
    target: one connection answers more than one turn across a drain (the
    round in flight, then whatever was queued behind it), so the target has
    to travel with each message. See stream_block for the sink this content
    would otherwise land in.
    """
    return (f'<div hx-swap-oob="beforeend:{turn_body_target(turn_id)}">'
            f'{fragment}</div>')


def thread_selector(agent: str | None) -> str:
    """Where a fragment for one conversation lands when it has to name the
    thread itself (a queued message, appended out of band).

    The agents page has one thread, #agent-thread, which shows whichever
    conversation is open and says nothing about which. The office draws a
    window per conversation (office/js/dock.js), each thread marked with
    data-thread: "" for the room, the agent's id for a private chat. Both
    are named, so the fragment lands in the right window there and in the
    one thread on the agents page, and never in a window about somebody
    else.
    """
    who = esc(agent or "")
    return f'#agent-thread:not([data-thread]), [data-thread="{who}"]'


def turn_status(turn_id: str, fragment: str) -> str:
    """Wraps a status line the way into_turn wraps an answer."""
    return (f'<div hx-swap-oob="innerHTML:{turn_status_target(turn_id)}">'
            f'{fragment}</div>')


#: How much of the question a reply quotes. Enough to recognise, not enough
#: to reprint: a paragraph you typed would otherwise reappear above every
#: answer to it, twice over when two agents both reply.
QUOTE_CHARS = 90


def _quote(text) -> str:
    """The message an answer is answering, shown above it.

    Empty when there is nothing to quote, which is the ordinary case: one
    question, one answer, and nothing above it to confuse it with. A quote
    there only repeats the line directly above.
    """
    if not isinstance(text, str) or not text.strip():
        return ""
    one_line = " ".join(text.split())
    if len(one_line) > QUOTE_CHARS:
        one_line = one_line[:QUOTE_CHARS].rstrip() + "…"
    return f'<div class="aquote">{esc(one_line)}</div>'


#: An app this platform serves, in an answer. Matched on the path rather than
#: on the host so it still works from a custom domain or a subdomain, and the
#: slug is taken from the URL rather than from anything the model said about
#: it. Kept deliberately narrow: a link to a page INSIDE an app
#: (/apps/x/about.html) is a link, not the app, and gets no card.
_APP_LINK = re.compile(
    r"https?://[^\s<>\"']+/apps/([a-z0-9][a-z0-9._-]*)/?(?=[\s<>\"']|$)")

#: One build being watched, which is where an agent sends somebody after it
#: starts or changes an app that is not published. Drawn as a card for the
#: same reason the served app is: a bare link in a paragraph is a link nobody
#: clicks, and this one is the difference between landing on the new app and
#: landing on a list of twenty.
_BUILD_LINK = re.compile(
    r"https?://[^\s<>\"']+/tasks/static/preview\.html\?task=[A-Za-z0-9_-]+")


def app_card(url: str, title: str) -> str:
    """One app, as something to open.

    An agent that has just changed an app used to end with a sentence about
    App Builder, and the person had to go and find it. The card is drawn from
    the answer's own text, so a reload shows the same thing the round did
    rather than a bare link where a card used to be.
    """
    return ('<a class="acard" href="%s" target="_blank" rel="noopener">'
            '<span class="acard-icon" aria-hidden="true">&#9654;</span>'
            '<span class="acard-body">'
            '<span class="acard-title">%s</span>'
            '<span class="acard-sub">%s</span>'
            '</span>'
            '<span class="acard-go">Open</span></a>'
            % (esc(url), esc(title), esc(url)))


def app_cards_for(content: str) -> str:
    """A card for every app or build linked in this answer, each one once."""
    seen = []
    out = []
    for match in _APP_LINK.finditer(content or ""):
        url = match.group(0)
        if url in seen:
            continue
        seen.append(url)
        out.append(app_card(url, match.group(1)))
    for match in _BUILD_LINK.finditer(content or ""):
        url = match.group(0)
        if url in seen:
            continue
        seen.append(url)
        # Named by what pressing it does, because the task id in the URL is
        # not something anybody recognises.
        out.append(app_card(url, "Watch it build"))
    return "".join(out)


def _without_route_footer(content: str) -> str:
    """content with a routing pipe's footer taken off its last line.

    ROUTE_FOOTER only matches the last line, after a newline, so "\\n" is
    put in front the way agent_routing.is_pass does, and a footer with
    nothing before it is still found. Only when one was found is the rest
    stripped; any other text comes back exactly as it was.
    """
    body, found = agent_routing.ROUTE_FOOTER.subn("", "\n" + content)
    return body.strip() if found else content


def reply_feedback(chat_id, reply_id):
    if not chat_id or not reply_id:
        return ""
    return (f'<details class="reply-feedback" data-chat-id="{esc(str(chat_id))}" '
            f'data-reply-id="{esc(str(reply_id))}"><summary>Feedback</summary>'
            '<fieldset disabled><legend>Rate this reply</legend>'
            '<button type="button" data-rating="helpful" aria-pressed="false">Helpful</button> '
            '<button type="button" data-rating="unhelpful" aria-pressed="false">Unhelpful</button>'
            '<label>Applies to<input name="scope" maxlength="240"></label>'
            '<label>Correction<textarea name="correction" rows="3" maxlength="8000"></textarea></label>'
            '<button type="button" data-save-correction>Save correction</button> '
            '<button type="button" data-retract hidden>Remove correction</button></fieldset>'
            '<span role="status"></span></details>')


def agent_bubble(name: str, content: str, replying_to=None,
                 label: str = "", at=None, chat_id=None, reply_id=None, agent_id=None) -> str:
    """One agent's finished answer: its own row, its own name, its own avatar.

    This is the entire feature. Nothing is stacked into another agent's bubble,
    because the panel draws the bubbles itself.

    `replying_to` is the message being answered, and it is passed only when
    more than one of the person's messages is on screen unanswered. Nobody has
    to press anything to see it, which is the whole point: in an ordinary chat
    app you long-press a message to reply to it, and here the answer says what
    it belongs to by itself.

    A routing pipe's footer on the last line ("*Auto (Smart): routed to the
    paid general model `gpt-5.5`.*") is the pipe saying which model it
    picked, not the agent, so it is not drawn. Every live answer comes
    through here, and thread() draws history through here too, so the live
    bubble and the reloaded one say the same thing.

    `label` is a short line above the answer saying what it is part of
    ("Step 2 of 3" for a team job's step). Escaped like everything else.
    """
    raw = content or ""
    content = _without_route_footer(raw)
    if raw and not content:
        # Only the footer was there. thread() draws no bubble for it on a
        # reload (_shown), so the live view draws none either.
        return ""
    # data-agent is what the thread groups by: two answers in a row from
    # the same agent share one avatar and one name, the way a messenger
    # draws a run of messages from one person (agent-chat.js groupBubbles).
    identity = f' data-reply-agent-id="{esc(str(agent_id))}"' if agent_id else ""
    return (f'<div class="am agent" data-agent="{esc(name)}"{identity}{_when(at)}>'
            f'{_avatar(name)}'
            '<div class="abody">'
            f'{_quote(replying_to)}'
            f'<div class="awho">{esc(name)}</div>'
            + (f'<div class="astep">{esc(label)}</div>' if label else "")
            + f'<div class="atext md">{esc(content)}</div>'
            f'{app_cards_for(content)}{reply_feedback(chat_id, reply_id)}'
            '</div></div>')


def approval_bubble(name: str, ask_id: str, calls: list[dict]) -> str:
    """An agent that stopped to ask permission.

    Identified by the question, not by the agent. One agent can be waiting on
    two answers at once, and two bubbles carrying the same id would have htmx
    resolve both Yes buttons to the first of them, so answering the second
    question would swap the first one away.

    Handed only the calls, never the whole pending payload: that also carries
    the held conversation and the owner's email, and neither belongs in a
    browser.
    """
    items = []
    for call in calls or []:
        fn = call.get("function") if isinstance(call, dict) else None
        fn = fn if isinstance(fn, dict) else {}
        name_txt = esc(str(fn.get("name") or ""))
        args_txt = esc(str(fn.get("arguments") or ""))
        items.append(f'<li><code>{name_txt}</code> '
                     f'<span class="aargs">{args_txt}</span></li>')
    aid = esc(ask_id)
    return (f'<div class="am agent awaiting" id="await-{aid}" '
            f'data-agent="{esc(name)}">'
            f'{_avatar(name)}'
            '<div class="abody">'
            f'<div class="awho">{esc(name)}</div>'
            f'<div class="atext">{esc(name)} wants to run:</div>'
            f'<ul class="acalls">{"".join(items)}</ul>'
            '<div class="aactions">'
            '<button class="btn primary" type="button" '
            'hx-post="/tasks/agents/chat/approve" hx-include="#ap-agent" '
            f'hx-vals=\'{{"ask_id": "{aid}", "approved": "yes"}}\' '
            f'hx-target="#await-{aid}" hx-swap="outerHTML">Yes</button>'
            '<button class="btn" type="button" '
            'hx-post="/tasks/agents/chat/approve" hx-include="#ap-agent" '
            f'hx-vals=\'{{"ask_id": "{aid}", "approved": "no"}}\' '
            f'hx-target="#await-{aid}" hx-swap="outerHTML">No</button>'
            '</div></div></div>')


def _job_status_line(status: dict | None) -> str:
    """The card's one line of progress, from a jobs_for_chat summary."""
    if not isinstance(status, dict):
        return ""
    state = status.get("status")
    if state == "running":
        try:
            total = int(status.get("total") or 0)
            step = min(int(status.get("done") or 0) + 1, total) if total else 0
        except (TypeError, ValueError):
            step = total = 0
        line = f"Running: step {step} of {total}" if total else "Running"
        who = status.get("current_name")
        if who:
            line += f", {who} is working"
        return line
    return {"needs_you": "Waiting for your answer above",
            "done": "Done",
            "failed": "Stopped: a step failed",
            "cancelled": "Cancelled"}.get(state, "")


def _job_button(job_id: str, action: str, label: str, primary: bool) -> str:
    jid = esc(job_id)
    cls = "btn primary" if primary else "btn"
    return (f'<button class="{cls}" type="button" '
            f'hx-post="/tasks/agents/jobs/{jid}/{action}" '
            f'hx-target="#job-{jid}" hx-swap="outerHTML">{label}</button>')


def job_card(job_id: str, lead_name: str, steps: list[dict],
             status: dict | None = None, note_text: str = "") -> str:
    """The lead's plan for a team job, with what can be done about it now.

    `status` is the job's summary from agent_job_store.jobs_for_chat plus the
    running agent's name (`current_name`). The buttons follow it: Start and
    Cancel while proposed, Stop while running or waiting on the person, none
    once it has ended. No status at all means the job could not be read, and
    a card with nothing to press is the safe drawing of that: a Start that
    acts on a job nobody can see is worse than none.

    Every name and task came from a model or the person, so all of it is
    escaped.

    `note_text` is one line about the press that drew this card ("This plan
    can no longer be started."). Inside the card, not after it: the buttons
    swap the whole card, so a note outside it would pile up on every press.
    """
    items = []
    for st in steps if isinstance(steps, list) else []:
        if not isinstance(st, dict):
            continue
        items.append(f'<li>{esc(str(st.get("name") or ""))}: '
                     f'{esc(str(st.get("task") or ""))}</li>')
    line = _job_status_line(status)
    state = status.get("status") if isinstance(status, dict) else None
    if state == "proposed":
        buttons = (_job_button(job_id, "start", "Start", True)
                   + _job_button(job_id, "cancel", "Cancel", False))
    elif state in ("running", "needs_you"):
        buttons = _job_button(job_id, "cancel", "Stop", False)
    else:
        buttons = ""
    lead = str(lead_name or "Agent")
    return (f'<div class="am agent ajob" id="job-{esc(job_id)}" '
            f'data-agent="{esc(lead)}">'
            f'{_avatar(lead)}'
            '<div class="abody">'
            f'<div class="awho">{esc(lead)}</div>'
            '<div class="atext">Plan:</div>'
            f'<ol class="ajob-steps">{"".join(items)}</ol>'
            + (f'<div class="ajob-status">{esc(line)}</div>' if line else "")
            + (f'<div class="ajob-note">{esc(note_text)}</div>'
               if note_text else "")
            + (f'<div class="aactions">{buttons}</div>' if buttons else "")
            + '</div></div>')


def working(name: str) -> str:
    """Which agent is running right now, drawn the way a messenger draws
    somebody typing: the agent's avatar and a bubble of three moving dots,
    with the words beside it for anyone the dots alone would not tell.

    A round of three agents that each use tools can hold the stream open for
    minutes. Without this a slow round is indistinguishable from a broken
    one. It was a plain line of text with a pulsing dot in front of it; the
    office floor beside the thread shows the same run as the robot's typing
    dots, and the two now look like the same thing.
    """
    return (f'<div class="aworking" data-agent="{esc(name)}">'
            f'{_avatar(name)}'
            '<span class="atyping" aria-hidden="true"><i></i><i></i><i></i></span>'
            f'<span class="aworking-who">{esc(name)} is working...</span></div>')


def choosing() -> str:
    """The wait while Jev decides who answers a team message
    (agent_decider). The same row as working(), with no avatar: nobody has
    been chosen yet."""
    return ('<div class="aworking aworking-choosing">'
            '<span class="atyping" aria-hidden="true"><i></i><i></i><i></i></span>'
            '<span class="aworking-who">Choosing who answers...</span></div>')


def note(text: str) -> str:
    """A system line in the thread: a skipped agent, a refusal, a hint."""
    return f'<div class="am note">{esc(text)}</div>'


#: What a failure says when the round did not have a more specific reason to
#: give, and what a stored failure falls back to when it predates recording
#: one at all (an older conversation, saved before this field existed).
GENERIC_FAILURE_REASON = "Something went wrong on our side. Nothing was changed."


def failure(name: str, reason: str, fix: str = "") -> str:
    """An agent that could not answer, drawn as a failure.

    Deliberately not a bubble. These used to arrive as prose in the thread,
    in the same shape as an answer, and a failure that looks like an answer
    is one people re-read as an answer.
    """
    tail = f'<div class="afail-fix">{esc(fix)}</div>' if fix else ""
    return ('<div class="afail">'
            f'<div class="afail-what">{esc(name)} could not answer. '
            f'{esc(reason)}</div>{tail}</div>')


def stream_block(agent: str = "") -> str:
    """The element that opens the SSE connection for one round.

    The two sse-swap divs are sinks, not destinations. One connection can
    answer more than one turn across a drain (the round in flight, then
    whatever was queued behind it), so a fixed target here cannot follow
    that; every message and working line this connection delivers already
    names its own turn and swaps out of band into it (see into_turn,
    turn_status), which leaves nothing for these two to actually show.
    `sse-close` stops the browser reconnecting, which would otherwise re-run
    a round that has already been paid for.
    """
    # The connection has to open on the same conversation the message was
    # sent to, or a private round would be run against the room's session and
    # answer into a thread nobody is looking at.
    where = ("?agent=" + quote(agent, safe="")) if agent else ""
    return ('<div class="astream" hx-ext="sse" '
            'sse-connect="/tasks/agents/chat/stream' + where + '" '
            'sse-close="close">'
            '<div class="alive" sse-swap="message" hx-swap="beforeend"></div>'
            '<div class="awork" sse-swap="working" hx-swap="innerHTML"></div>'
            '</div>')


def empty_thread(private: bool = False) -> str:
    """What an empty conversation says about itself.

    The room's line is about everybody hearing you, which is exactly wrong in
    a private conversation: it would tell somebody their private word is
    being read by every agent they own.
    """
    if private:
        return ('<div class="aempty">Just the two of you. Nobody else sees '
                'what you say here, and nobody else answers.</div>')
    return ('<div class="aempty">Ask anything. Every agent hears it, and '
            'the ones with something to say answer. Name one and only they '
            'reply.</div>')


def _shown(content: str) -> str:
    """What a stored answer shows when the thread is drawn again, or "".

    Two things a round stored are not the agent talking. A PASS is a word in
    a protocol between routes_agent_chat and the model, never something a
    person should read. The round stopped storing new ones (the
    `_is_pass(answer)` branch in _run_round), but rows saved before that
    still hold them, and the owner's room drew four on 2026-10-05, each one
    a PASS over an Auto (Smart) footer. And that footer is the routing pipe
    saying which model it picked (auto_smart_pipe.py _footer).

    Both come from agent_routing, so the thread and the round cannot
    disagree about what a pass is: the pass check reads the whole stored
    text, exactly as the round does, and the footer comes off the last line
    only, the one place ROUTE_FOOTER matches. Any other text is drawn
    exactly as it was stored.
    """
    if agent_routing.is_pass(content):
        return ""
    return _without_route_footer(content)


def step_label(m: dict) -> str:
    """ "Step n of m" for a team job step's result, else "". Stored by the
    job worker (agent_job_worker); anything not a pair of numbers is no
    label rather than a broken one."""
    if m.get("step") is None or m.get("of") is None:
        return ""
    try:
        step, of = int(m["step"]), int(m["of"])
    except (TypeError, ValueError):
        return ""
    return f"Step {step} of {of}" if 0 < step <= of else ""


def minutes_label(m: dict) -> str:
    """ "Minutes" over a meeting's minutes (stored with `minutes` by
    routes_agent_chat), else ""."""
    return "Minutes" if m.get("minutes") else ""


def thread(messages: list[dict], private: bool = False,
           jobs: dict | None = None, chat_id=None) -> str:
    """A saved conversation replayed, grouped into turns.

    Roles other than user, assistant, note, failure and job are the round
    bookkeeping (see routes_agent_chat) and render as nothing. Notes and
    failures ARE drawn, because a round stores them on purpose: a skipped
    agent, or one that could not answer, said out loud while the round ran
    and then gone on reload leaves a conversation that no longer makes sense.
    An answer is drawn as _shown leaves it: a stored PASS not at all, and
    anything else without the routing footer. A PASS that stopped to ask
    permission still draws its Yes and No.

    Every user message opens a new turn, closing whichever one was open, so
    replay produces the same one-block-per-question shape a live round does.
    The turn id is the one that was stored with the message; a message from
    before turns existed has none, so a fresh one is generated on the way
    out so old conversations still render instead of erroring on a missing
    key. No messages, or none that leave anything to show (round bookkeeping
    only, say), still falls back to the empty state: that placeholder is
    what a brand new conversation and a freshly cleared one show live today,
    and this function is what /tasks/agents/chat/thread renders on every
    page load, so returning "" here would blank that out instead.

    A stored `job` message is a team job's plan card. Its status is not in
    the message, it changes while the job runs, so it comes from `jobs`
    (job id -> summary, see job_card). A job missing from `jobs`, or no
    `jobs` at all, draws the plan with nothing to press.
    """
    jobs = jobs if isinstance(jobs, dict) else {}
    out = []
    open_turn = False
    last_day = None
    reply_ids = {}
    if chat_id:
        reply_ids = {i: rid for i, rid, _, _ in agent_chat_replies.completed(chat_id, messages or [])}
    for i, m in enumerate(messages or []):
        role = m.get("role")
        content = m.get("content") or ""
        # A day line where the day changes, before whatever is said on the
        # new day. Only messages that carry a time can move the day; older
        # ones have none and sit under whatever line came before them.
        at = m.get("at") if isinstance(m.get("at"), str) else None
        if at and role in ("user", "assistant") and at[:10] != last_day:
            if open_turn and role == "user":
                out.append(turn_close())
                open_turn = False
            out.append(day_line(at[:10]))
            last_day = at[:10]
        if role == "user":
            if open_turn:
                out.append(turn_close())
            turn_id = str(m.get("turn_id") or new_turn_id())
            out.append(turn_open(content, turn_id, at=at, attached=m.get("attached")))
            open_turn = True
            continue
        if role == "note":
            if content:
                out.append(note(content))
        elif role == "job":
            job_id = str(m.get("job_id") or "")
            if job_id:
                out.append(job_card(job_id,
                                    str(m.get("agent_name") or "Agent"),
                                    m.get("steps"), jobs.get(job_id)))
        elif role == "failure":
            # reason/fix are the ones stored when the round hit this, kept so
            # a reload shows the same words that were on screen live. Falls
            # back to the generic reason only for a message saved before
            # these fields existed.
            out.append(failure(str(m.get("agent_name") or "That agent"),
                               str(m.get("reason") or GENERIC_FAILURE_REASON),
                               str(m.get("fix") or "")))
        elif role == "assistant":
            name = str(m.get("agent_name") or "Agent")
            shown = _shown(content)
            if shown:
                # The stored decision, not a fresh one. After a reload the
                # messages are in order and nothing looks ambiguous any more,
                # so recomputing would silently drop a quote that was on
                # screen a moment ago.
                out.append(agent_bubble(name, shown,
                                        m.get("replying_to"),
                                        label=step_label(m) or minutes_label(m),
                                        at=at, chat_id=chat_id, reply_id=reply_ids.get(i),
                                        agent_id=m.get("agent_id")))
            awaiting = m.get("awaiting")
            if isinstance(awaiting, dict) and awaiting.get("calls"):
                out.append(approval_bubble(name,
                                           str(awaiting.get("ask_id") or ""),
                                           awaiting["calls"]))
    if open_turn:
        out.append(turn_close())
    return "".join(out) if out else empty_thread(private)
