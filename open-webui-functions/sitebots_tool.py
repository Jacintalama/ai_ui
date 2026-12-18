"""
title: Website chatbots
author: Ralph Benitez
version: 1.0.0
description: Your website chatbots from the chat: see them, put one of your agents on your website, make a test page, switch a chatbot on or off, change its greeting, name, colour, sites or daily limit, and see its chats and leads.
requirements: httpx
"""
# Holds no secret, like automations_tool.py: it sends the caller's email and
# nothing else, and every route it calls on the tasks service is scoped to
# that email. A model cannot name the user, so it cannot act as another one.
#
# Every change is a write by its name (put, create, enable, disable, update),
# so the main chat asks the person first unless their account is on Full
# access. Reads (list, show) run at once.
import os

import httpx
from pydantic import BaseModel, Field

SHOWN_CHATS = 5


class Tools:
    class Valves(BaseModel):
        tasks_url: str = Field(default=os.environ.get("TASKS_URL", "http://tasks:8210"))
        public_url: str = Field(default=os.environ.get("AIUI_PUBLIC_BASE_URL",
                                                       "https://ai-ui.coolestdomain.win"))
        timeout_seconds: int = Field(default=90)

    def __init__(self):
        self.valves = self.Valves()

    # ------------------------------------------------------------------ plumbing

    def _email(self, __user__: dict) -> str:
        user = __user__ if isinstance(__user__, dict) else {}
        return str(user.get("email") or "").strip()

    async def _call(self, method: str, path: str, email: str, json_body: dict = None):
        """One request as this person. Returns (ok, data) or (False, sentence)."""
        url = self.valves.tasks_url.rstrip("/") + path
        try:
            async with httpx.AsyncClient(timeout=self.valves.timeout_seconds) as client:
                response = await client.request(method, url, headers={"X-User-Email": email},
                                                json=json_body)
                if not response.is_success:
                    return False, self._refusal(response)
                return True, (response.json() if response.content else {})
        except Exception:                                   # noqa: BLE001
            return False, "I could not reach your website chatbots just now."

    def _refusal(self, response) -> str:
        if response.status_code < 500:
            try:
                detail = response.json().get("detail")
            except Exception:                               # noqa: BLE001
                detail = None
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
        return "I could not reach your website chatbots just now."

    async def _agents(self, email: str) -> dict:
        ok, data = await self._call("GET", "/agents/roster", email)
        rows = (data.get("agents") or []) if ok and isinstance(data, dict) else []
        return {str(a.get("id")): str(a.get("name") or "") for a in rows if isinstance(a, dict)}

    async def _bots(self, email: str):
        ok, data = await self._call("GET", "/api/tasks/sitebots", email)
        if not ok:
            return None, data
        return [b for b in (data.get("bots") or []) if isinstance(b, dict)], ""

    def _pick(self, bots: list, names: dict, which: str):
        """The chatbot meant: by its name, its agent's name, its site, or the only one."""
        want = " ".join(str(which or "").lower().split())
        if not want:
            return (bots[0], "") if len(bots) == 1 else (None, self._which(bots, names))
        for fits in (lambda b: str(b.get("name") or "").lower() == want,
                     lambda b: names.get(str(b.get("agent_id")), "").lower() == want,
                     lambda b: want in str(b.get("site_url") or "").lower(),
                     lambda b: want in str(b.get("name") or "").lower()):
            found = [b for b in bots if fits(b)]
            if len(found) == 1:
                return found[0], ""
        return None, "I could not tell which chatbot you mean. " + self._which(bots, names)

    def _which(self, bots: list, names: dict) -> str:
        if not bots:
            return ("You have no website chatbot yet. I can put one of your agents on your "
                    "website: tell me which agent and your website address.")
        return "Your chatbots: " + "; ".join(self._label(b, names) for b in bots) + ". Which one?"

    def _label(self, b: dict, names: dict) -> str:
        agent = names.get(str(b.get("agent_id")), "")
        return f'"{b.get("name")}"' + (f" ({agent})" if agent else "") + f" on {b.get('site_url')}"

    def _sheet(self, b: dict) -> str:
        if b.get("sheet_id"):
            return (f'Every chat and lead is in your sheet "{b.get("sheet_title")}": '
                    f'{self.valves.public_url.rstrip("/")}/tasks/static/creations.html?id={b["sheet_id"]}')
        return "Its chats and leads go into a sheet in Creations, made with the first chat or lead."

    def _describe(self, b: dict, names: dict) -> str:
        state = "on, answering visitors" if b.get("enabled") else "off (only you can try it)"
        return (self._label(b, names) + f": {state}; answered {b.get('answers_today', 0)} of "
                f"{b.get('daily_cap')} today; sites: {', '.join(b.get('domains') or []) or 'none'}; "
                f"{b.get('new_leads', 0)} new lead(s). " + self._sheet(b))

    async def _find(self, email: str, chatbot: str):
        bots, why = await self._bots(email)
        if bots is None:
            return None, None, why
        names = await self._agents(email)
        b, why = self._pick(bots, names, chatbot)
        return b, names, why

    async def _set(self, email: str, chatbot: str, changes: dict, said: str) -> str:
        b, names, why = await self._find(email, chatbot)
        if not b:
            return why
        ok, data = await self._call("PATCH", f"/api/tasks/sitebots/{b['id']}", email, changes)
        if not ok:
            return data
        return said.format(name=b.get("name")) + " " + self._describe(dict(b, **data), names)

    # --------------------------------------------------------------------- tools

    async def list_my_website_chatbots(self, __user__: dict = {}) -> str:
        """List this person's website chatbots: the chat bubble on their own
        website that answers visitors as one of their agents. Says whether each
        is on, today's answers, its sites, new leads and the sheet its chats
        and leads go into. Use this for any question about their website
        chatbot before changing one."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot list your website chatbots."
        bots, why = await self._bots(email)
        if bots is None:
            return why
        names = await self._agents(email)
        if not bots:
            return self._which(bots, names)
        return "Your website chatbots: " + " | ".join(self._describe(b, names) for b in bots)

    async def show_my_website_chats(self, chatbot: str = "", __user__: dict = {}) -> str:
        """Show what visitors asked a website chatbot lately, its new leads, and
        the link to the sheet that holds every chat and lead.

        :param chatbot: the chatbot's name, its agent's name or its site; empty for the only one
        """
        email = self._email(__user__)
        b, names, why = await self._find(email, chatbot)
        if not b:
            return why
        ok, data = await self._call("GET", f"/api/tasks/sitebots/{b['id']}/chats", email)
        chats = (data.get("chats") or []) if ok and isinstance(data, dict) else []
        lines = [f'"{c.get("first")}" ({c.get("turns")} turn(s){", left details" if c.get("has_lead") else ""})'
                 for c in chats[:SHOWN_CHATS]]
        head = f"{len(chats)} chat(s) kept for {b.get('name')}" + (": " + "; ".join(lines) if lines else ".")
        return head + f" {b.get('new_leads', 0)} new lead(s). " + self._sheet(b)

    async def put_agent_on_my_website(self, agent: str, website: str, __user__: dict = {}) -> str:
        """Make a website chatbot: one of this person's agents answers visitors
        on their website, from what the site says. Reads the site (up to a
        minute). It starts switched off; make a test page or switch it on next.

        :param agent: the agent's name, e.g. Nora
        :param website: the website address, e.g. mybakery.com
        """
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking."
        ok, data = await self._call("GET", "/agents/roster", email)
        agents = (data.get("agents") or []) if ok and isinstance(data, dict) else []
        want = " ".join(str(agent or "").lower().split())
        match = [a for a in agents if str(a.get("name") or "").lower() == want
                 or str(a.get("id") or "").lower() == want]
        if len(match) != 1:
            return ("I could not find that agent. Your agents: "
                    + ", ".join(str(a.get("name")) for a in agents) + ".")
        ok, b = await self._call("POST", "/api/tasks/sitebots", email,
                                 {"url": website, "agent_id": match[0]["id"]})
        if not ok:
            return b
        return (f'{match[0]["name"]} is now a website chatbot for {b.get("site_url")}, switched off '
                f"for now. It read {len(b.get('pages') or [])} page(s). Next: I can make a test page "
                "to try it as a visitor, or switch it on. To put it on your site, paste this before "
                f'</body>: <script src="{self.valves.public_url.rstrip("/")}/tasks/static/sitebot.js" '
                f'data-key="{b.get("public_key")}" async></script>')

    async def create_website_chatbot_test_page(self, chatbot: str = "", __user__: dict = {}) -> str:
        """Make a test page with the website chatbot on it (an App Builder app of
        this person's), so they can try it as a visitor. The page's address is
        added to the chatbot's sites. It answers there once the chatbot is on.

        :param chatbot: the chatbot's name, its agent's name or its site; empty for the only one
        """
        email = self._email(__user__)
        b, names, why = await self._find(email, chatbot)
        if not b:
            return why
        ok, data = await self._call("POST", f"/api/tasks/sitebots/{b['id']}/test-page", email)
        if not ok:
            return data
        tail = ("It is on, so it answers there now." if data.get("enabled") else
                "It is switched off, so it will not answer there until you switch it on. Shall I?")
        return f"Your test page for {b.get('name')}: {data.get('url')} {tail}"

    async def enable_website_chatbot(self, chatbot: str = "", __user__: dict = {}) -> str:
        """Switch a website chatbot on, so it answers visitors on its sites.

        :param chatbot: the chatbot's name, its agent's name or its site; empty for the only one
        """
        return await self._set(self._email(__user__), chatbot, {"enabled": True},
                               "{name} is on and answers visitors now.")

    async def disable_website_chatbot(self, chatbot: str = "", __user__: dict = {}) -> str:
        """Switch a website chatbot off, so visitors no longer get answers.

        :param chatbot: the chatbot's name, its agent's name or its site; empty for the only one
        """
        return await self._set(self._email(__user__), chatbot, {"enabled": False},
                               "{name} is off. Visitors no longer get answers.")

    async def update_website_chatbot(self, chatbot: str = "", greeting: str = "", name: str = "",
                                     colour: str = "", add_site: str = "", daily_limit: int = 0,
                                     __user__: dict = {}) -> str:
        """Change a website chatbot: its first message, the name shown in the
        chat, its colour, a site it may appear on, or how many answers a day.
        Leave out what stays the same.

        :param chatbot: which chatbot; empty for the only one
        :param greeting: the first message visitors see
        :param name: the name shown at the top of the chat
        :param colour: a colour like #0e7490
        :param add_site: another website address it may appear on, e.g. shop.mybakery.com
        :param daily_limit: answers per day, 1 to 1000
        """
        email = self._email(__user__)
        changes = {k: v for k, v in (("greeting", greeting.strip()), ("name", name.strip()),
                                     ("colour", colour.strip())) if v}
        if daily_limit:
            changes["daily_cap"] = int(daily_limit)
        if add_site.strip():
            b, _, why = await self._find(email, chatbot)
            if not b:
                return why
            changes["domains"] = list(b.get("domains") or []) + [add_site.strip().lower()]
        if not changes:
            return "Tell me what to change: the greeting, name, colour, a site or the daily limit."
        return await self._set(email, chatbot, changes, "Saved for {name}.")
