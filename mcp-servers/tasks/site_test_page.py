"""A test page for a website chatbot, made in one step (2026-12-18).

Owner: "create app builder and use this code ... so we can test everything",
and the main chat should be able to do it too. The page is an App Builder
app of the owner's (`apps/<slug>/`, a project they own, published), with the
chatbot's code in it, served at https://<slug>.<platform domain>/. That host
is added to the chatbot's sites so it answers there. Switching the chatbot
on stays a separate step: the owner decides when visitors may use it.

The page is a fixed template filled with the chatbot's name and the start
of what it knows, so it is ready at once and costs nothing; App Builder can
restyle it like any app.
"""
from __future__ import annotations

import html
import os
import re

import site_chatbot as bots

APPS_ROOT = os.environ.get("APPS_ROOT", "/workspace/ai_ui/apps")
SLUG_PREFIX = "chatbot-test-"
#: Lines of what the chatbot knows shown on the page, so it reads like the site.
FACT_LINES = 8


def slug_for(bid: str) -> str:
    return SLUG_PREFIX + re.sub(r"[^a-z0-9]", "", str(bid).lower())[:8]


def host_for(slug: str) -> str:
    import routes_projects
    return routes_projects._public_host_for(slug)


def _facts(facts: str) -> list[str]:
    lines = [" ".join(x.split()) for x in str(facts or "").splitlines()]
    return [x for x in lines if len(x) > 3][:FACT_LINES]


def page_html(bot: dict, embed_src: str) -> str:
    """The page. Everything from the chatbot is escaped: it was read off a site."""
    name = html.escape(bot.get("name") or "My website")
    facts = "".join(f"<li>{html.escape(x)}</li>" for x in _facts(bot.get("facts")))
    key = html.escape(bot["public_key"], quote=True)
    src = html.escape(embed_src, quote=True)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="A test page for the {name} website chatbot.">
<title>{name} | chatbot test page</title>
<style>
  /* Hallmark */
  :root {{ --ink: #16181d; --muted: #5b616e; --line: #e3e5ea; --bg: #fbfaf7; --card: #fdfcf9; --accent: #0e7490; }}
  html, body {{ overflow-x: clip; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font: 16px/1.6 system-ui, -apple-system, "Segoe UI", sans-serif; color: var(--ink); background: var(--bg); }}
  main {{ max-width: 760px; margin: 0 auto; padding: 64px 24px 120px; }}
  .note {{ font-size: 14px; color: var(--muted); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; background: var(--card); }}
  h1, h2 {{ text-wrap: balance; }}
  h1 {{ font-size: 40px; line-height: 1.15; margin: 32px 0 12px; }}
  h2 {{ font-size: 20px; margin: 40px 0 8px; }}
  p, ul {{ color: var(--muted); }}
  li {{ margin: 8px 0; }}
</style>
</head>
<body>
<main>
  <p class="note">A test page for your website chatbot. The chat bubble in the corner answers
    exactly as it will on your site. Try a question, or leave your details.</p>
  <h1>{name}</h1>
  <h2>What the chatbot knows</h2>
  <ul>{facts or "<li>Nothing yet: read your site again on the Advanced tab.</li>"}</ul>
</main>
<script src="{src}" data-key="{key}" async></script>
</body>
</html>
"""


async def make(email: str, bid: str) -> dict:
    """Make (or remake) the chatbot's test page. Returns {"url", "host", "slug",
    "enabled"}. Raises bots.Refused with a sentence for the person."""
    bot = await bots.get(email, bid)
    if not bot:
        raise bots.Refused("That chatbot was not found.")
    from db import session
    from models import ProjectMember, PublishedApp
    import routes_projects

    slug = slug_for(bot["id"])
    folder = os.path.join(APPS_ROOT, slug)
    async with session() as s:
        owner = await s.get(ProjectMember, (slug, email))
        taken = await s.get(PublishedApp, slug)
    if os.path.isdir(folder) and not owner:
        raise bots.Refused("A page with that address belongs to someone else.")
    base = routes_projects.PUBLIC_BASE_URL
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, "index.html.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(page_html(bot, base + "/tasks/static/sitebot.js"))
    os.replace(tmp, os.path.join(folder, "index.html"))
    async with session() as s:
        if not owner:
            s.add(ProjectMember(slug=slug, user_email=email, role="owner", added_by=email))
        if not taken:
            s.add(PublishedApp(slug=slug, published_by=email, public_host=host_for(slug)))
        await s.commit()
    host = host_for(slug)
    if host not in (bot.get("domains") or []):
        await bots.update(email, bid, {"domains": list(bot.get("domains") or []) + [host]})
    return {"url": f"https://{host}/", "host": host, "slug": slug, "enabled": bool(bot.get("enabled"))}
