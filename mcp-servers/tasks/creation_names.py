"""A creation does not carry the name of the person who asked (2026-12-14).

Found live 2026-12-11: asked for "a one-page poster for a weekend bake sale",
the poster came back headed "RALPH'S KITCHEN PRESENTS". The maker did not
invent it: the chat model wrote the brief as "a poster for Ralph's weekend
bake sale", because it knows who it is talking to, and an earlier chart brief
said "figures given by Ralph". #353 told the MAKER never to name the person,
which cannot help when the name arrives as part of what it was asked to make.

So the rule is judged against the person's own words, which only the chat
turn has: `heard` keeps them for a while, by email, in this process (tasks
runs one worker, and the tool call reaches /api/tasks/creations in the same
process). A word of the person's own name that is in the brief but not in
anything they typed is the chat model's addition, and comes out of the brief
(`without`), is checked for in what is made (`problem`), and as a last resort
is taken out of the page's text (`scrub_html`). A name they DID type, "a sign
for Ralph's Kitchen, my bakery", is theirs and is left alone, and so is every
name that is not theirs. With nothing heard (another surface, or a restart)
nothing is changed: a guess could take away a name they asked for.

Pure apart from the in-memory notes.
"""
from __future__ import annotations

import re
import time

#: How long what a person typed is kept for. A turn that makes something
#: calls the tool within seconds; a change asked later is a new turn.
HEARD_SECONDS = 15 * 60
_HEARD: dict[str, tuple[float, str]] = {}

#: Words that are names for some people and ordinary words on a poster
#: ("May 12", "Grace period", "Will you come?"). Never treated as a name.
_COMMON = frozenset("""
    january february march april may june july august september october
    november december will mark rose grace hope joy faith bill sun summer
    autumn winter spring dawn rich sky star king love art max page chase
    april holly ivy lily jack frank dean guy pat gene sandy rusty
""".split())

#: Lines that credit somebody, which a person rarely asks for on a poster.
_CREDIT = re.compile(
    r"\b(?:presented by|brought to you by|prepared by|created by|made by|"
    r"designed by|provided by|courtesy of|hosted by)\b", re.I)
#: "SOMEONE'S KITCHEN PRESENTS": a text line that ends in Presents.
_PRESENTS_LINE = re.compile(r"^[A-Z][\w'’&.\- ]{0,60}\s(?:PRESENTS|Presents):?$")
_TEXT = re.compile(r">([^<]+)<")
_SCRIPT_OR_STYLE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
_TAG = re.compile(r"<[^>]*>")


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content
                        if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def heard(email: str, messages) -> None:
    """Keep everything the person typed in this conversation. Never raises."""
    if not email or not isinstance(email, str) or not isinstance(messages, (list, tuple)):
        return
    said = "\n".join(_text_of(m.get("content")) for m in messages
                     if isinstance(m, dict) and m.get("role") == "user")
    now = time.monotonic()
    for key in [k for k, (at, _) in _HEARD.items() if now - at > HEARD_SECONDS]:
        _HEARD.pop(key, None)
    _HEARD[email.lower()] = (now, said)


def said_by(email: str) -> str | None:
    """What they typed lately, or None when nothing was heard."""
    got = _HEARD.get((email or "").lower())
    if not got or time.monotonic() - got[0] > HEARD_SECONDS:
        return None
    return got[1]


def name_words(full_name: str | None) -> list[str]:
    """The words of a person's name that could be spotted in a page: the
    whole name first, then each part of three letters or more that is not
    also an everyday word."""
    name = " ".join((full_name or "").split())
    parts = [w for w in re.findall(r"[^\W\d_]{3,}", name) if w.lower() not in _COMMON]
    out = [name] if len(parts) > 1 and len(name) >= 5 else []
    return out + [w for w in parts if w not in out]


def _has(words: str, text: str) -> bool:
    return re.search(r"(?<![\w])" + re.escape(words) + r"(?![\w])", text, re.I) is not None


def unasked(names: list[str], ask: str, said: str | None) -> list[str]:
    """The parts of their name the brief carries that they never typed.
    Nothing when nothing was heard."""
    if said is None:
        return []
    return [n for n in names if _has(n, ask) and not _has(n, said)]


def _strip(text: str, names: list[str]) -> str:
    for n in names:
        q = re.escape(n)
        text = re.sub(r"\s*\b(?:presented|brought to you|prepared|created|made|designed|"
                      r"provided|hosted)\s+by\s+" + q + r"(?![\w'’])", "", text, flags=re.I)
        text = re.sub(r"\s*\b(?:by|from|for|with|of)\s+" + q + r"(?![\w'’])", "", text, flags=re.I)
        text = re.sub(r"(?<![\w])" + q + r"(?:'s|’s|s')?\s*(?=[\w&])", "", text, flags=re.I)
        text = re.sub(r"(?<![\w])" + q + r"(?:'s|’s)?(?![\w])", "", text, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", text)


def without(ask: str, names: list[str]) -> str:
    """The brief with these names taken out."""
    return _strip(ask, names).strip() if names else ask


def _visible(html: str) -> str:
    return _TAG.sub("\n", _SCRIPT_OR_STYLE.sub(" ", html))


def problem(html: str, names: list[str], ask: str, said: str | None) -> str:
    """Why this page should be made again, or "". A name of theirs nobody
    asked for, or a credit line that neither the brief nor they asked for."""
    shown = _visible(html)
    found = [n for n in names if _has(n, shown)]
    if found:
        return ('it shows "%s", the name of the person who asked, which they did '
                "not ask for: leave every name of theirs off it" % found[0])
    asked = ask + "\n" + (said or "")
    credit = _CREDIT.search(shown)
    if credit and not _has(credit.group(0), asked):
        return ('it has a credit line ("%s ...") nobody asked for: leave it off'
                % credit.group(0))
    if not re.search(r"\bpresents\b", asked, re.I):
        for line in shown.splitlines():
            line = " ".join(line.split())
            if _PRESENTS_LINE.match(line):
                return ('it has a "%s" line nobody asked for: leave it off' % line)
    return ""


def scrub_html(html: str, names: list[str]) -> str:
    """The last resort, after a second try still showed the name: take it
    out of the words on the page, never out of tags or attributes."""
    if not names:
        return html
    out, at = [], 0
    for block in _SCRIPT_OR_STYLE.finditer(html):
        out.append(_TEXT.sub(lambda m: ">" + _strip(m.group(1), names) + "<",
                             html[at:block.start()] + "<"))
        out[-1] = out[-1][:-1]
        out.append(block.group(0))
        at = block.end()
    out.append(_TEXT.sub(lambda m: ">" + _strip(m.group(1), names) + "<", html[at:]))
    return "".join(out)
