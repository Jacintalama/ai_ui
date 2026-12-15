"""Read a person's own website for their chatbot (2026-12-15).

The home page and up to MAX_PAGES - 1 pages it links to on the same host,
the ones that usually hold what a visitor asks (about, services, prices,
FAQ, contact, hours) first. Every request is checked by host_guard first,
redirects are followed by hand so each hop is checked too, and nothing
leaves the host the person gave.

`text_and_links` does no I/O, so the choices are tested without a network.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

import host_guard

MAX_PAGES = 8
MAX_BYTES = 400_000
PAGE_TIMEOUT_S = 15.0
MAX_REDIRECTS = 4
#: Per page, after the text is pulled out. A page past this is mostly the
#: same menu and footer as the others.
MAX_TEXT = 6_000
USER_AGENT = "Mozilla/5.0 (compatible; IOSiteChatbot/1.0; reads this site for its owner's chatbot)"

#: Words in a link that say it holds what visitors ask about, best first.
_USEFUL = ("about", "service", "price", "pricing", "rates", "menu", "faq",
           "question", "contact", "hour", "location", "visit", "book",
           "shop", "product", "team", "offer", "package", "policy", "delivery")
_SKIP_EXT = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|ico|pdf|zip|mp4|mp3|mov|css|js|xml|json|woff2?)$", re.I)
_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe", "head"}
_BLOCK_TAGS = {"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
               "section", "article", "header", "footer", "td", "th", "dt", "dd",
               "address", "blockquote", "nav", "ul", "ol", "table", "main"}


class Unreadable(Exception):
    """A sentence for the person: why their site could not be read."""


@dataclass(frozen=True)
class Page:
    url: str
    title: str
    text: str


@dataclass
class _Parser(HTMLParser):
    base: str = ""
    parts: list = field(default_factory=list)
    links: list = field(default_factory=list)
    title: str = ""
    _skip: int = 0
    _in_title: bool = False

    def __post_init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href:
                self.links.append(href)
        if tag == "img":
            alt = (dict(attrs).get("alt") or "").strip()
            if alt and not self._skip:
                self.parts.append(" " + alt + " ")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if not self._skip:
            self.parts.append(data)


def _same_host(a: str, b: str) -> bool:
    ha = (urlsplit(a).hostname or "").lower().removeprefix("www.")
    hb = (urlsplit(b).hostname or "").lower().removeprefix("www.")
    return bool(ha) and ha == hb


def text_and_links(html: str, url: str) -> tuple[str, str, list[str]]:
    """(title, text, links on the same host), no I/O."""
    p = _Parser(base=url)
    try:
        p.feed(html or "")
        p.close()
    except Exception:                                       # noqa: BLE001
        pass
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in "".join(p.parts).split("\n")]
    text, seen = [], set()
    for ln in lines:
        if ln and ln not in seen:
            seen.add(ln)
            text.append(ln)
    links, kept = [], set()
    for href in p.links:
        href = href.strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        full = urldefrag(urljoin(url, href))[0]
        if urlsplit(full).scheme not in ("http", "https") or not _same_host(full, url):
            continue
        if _SKIP_EXT.search(urlsplit(full).path or ""):
            continue
        if full.rstrip("/") not in kept:
            kept.add(full.rstrip("/"))
            links.append(full)
    return re.sub(r"\s+", " ", p.title).strip(), "\n".join(text)[:MAX_TEXT], links


def pick_links(links: list[str], have: set[str], room: int) -> list[str]:
    """The links worth reading next: the useful words first, in their order,
    then the rest in page order. Never one already read."""
    fresh = [u for u in links if u.rstrip("/") not in have]

    def rank(u: str) -> int:
        path = (urlsplit(u).path or "").lower()
        for i, w in enumerate(_USEFUL):
            if w in path:
                return i
        return len(_USEFUL)
    return sorted(fresh, key=rank)[:max(0, room)]


def normalise(url: str) -> str:
    """What the person typed, made into an address: "mysite.com" works."""
    u = str(url or "").strip()
    if u and "://" not in u:
        u = "https://" + u
    return u


async def _get(client: httpx.AsyncClient, url: str) -> tuple[str, str]:
    """(final url, html). Each hop checked by host_guard, same host only."""
    for _ in range(MAX_REDIRECTS + 1):
        said = await host_guard.problem(url, example="https://yoursite.com")
        if said:
            raise Unreadable(said)
        async with client.stream("GET", url, timeout=PAGE_TIMEOUT_S) as r:
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                # Followed by hand so the next hop is checked by host_guard
                # like the first. read_site keeps only pages on the home's
                # host; the home itself may move (mysite.com -> www.).
                url = urljoin(url, r.headers["location"])
                continue
            if r.status_code >= 400:
                raise Unreadable(f"The site answered {r.status_code} for {url}.")
            kind = r.headers.get("content-type", "")
            if "html" not in kind and "text" not in kind:
                raise Unreadable(f"{url} is not a web page.")
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) >= MAX_BYTES:
                    break
            return url, body.decode(r.encoding or "utf-8", errors="replace")
    raise Unreadable("The site sent too many redirects.")


async def read_site(url: str, *, max_pages: int = MAX_PAGES) -> list[Page]:
    """The pages read, home first. Raises Unreadable when not even the home
    page could be read; a later page that fails is skipped."""
    start = normalise(url)
    pages: list[Page] = []
    async with httpx.AsyncClient(follow_redirects=False,
                                 headers={"User-Agent": USER_AGENT}) as client:
        try:
            home, html = await _get(client, start)
        except Unreadable:
            raise
        except Exception as exc:                            # noqa: BLE001
            raise Unreadable(f"The site at {start} could not be reached.") from exc
        title, text, links = text_and_links(html, home)
        pages.append(Page(home, title, text))
        have = {home.rstrip("/"), start.rstrip("/")}
        for nxt in pick_links(links, have, max_pages - 1):
            have.add(nxt.rstrip("/"))
            try:
                got, html = await _get(client, nxt)
            except Exception:                               # noqa: BLE001
                continue
            if not _same_host(got, home):
                continue
            t, body, _ = text_and_links(html, got)
            if body.strip():
                pages.append(Page(got, t, body))
    if not any(p.text.strip() for p in pages):
        raise Unreadable("The site's pages had no text to read. A site built "
                         "only from pictures or scripts cannot be read yet.")
    return pages
