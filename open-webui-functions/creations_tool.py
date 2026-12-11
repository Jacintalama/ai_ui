"""
title: Creations
author: Ralph Benitez
version: 1.2.0
description: Make a presentation, page, chart or small tool right in the chat, and change it by asking.
requirements: httpx
"""
# Sends only the caller's own email, like schedules_tool: every route it calls
# is scoped to that person, and there is no field a secret could sit in.
import os

import httpx
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        tasks_url: str = Field(default=os.environ.get("TASKS_URL", "http://tasks:8210"))
        timeout_seconds: int = Field(default=20)

    def __init__(self):
        self.valves = self.Valves()

    def _email(self, __user__) -> str:
        user = __user__ if isinstance(__user__, dict) else {}
        return str(user.get("email") or "").strip()

    async def _call(self, method: str, path: str, email: str, json_body: dict = None):
        """(True, data) or (False, a sentence). Never raises."""
        try:
            async with httpx.AsyncClient(timeout=self.valves.timeout_seconds) as client:
                r = await client.request(
                    method, self.valves.tasks_url.rstrip("/") + "/api/tasks/creations" + path,
                    headers={"X-User-Email": email}, json=json_body)
            data = r.json() if r.content else {}
        except Exception:                                   # noqa: BLE001
            return False, "I could not reach Creations just now."
        if r.is_success:
            return True, data
        detail = data.get("detail") if isinstance(data, dict) else None
        return False, (detail if r.status_code < 500 and isinstance(detail, str)
                       else "Creations could not do that just now.")

    def _made(self, data: dict, doing: str) -> str:
        if data.get("status") == "ready":
            return ("Saved %s in Creations. %s Copy this marker on its own line under your reply:"
                    "\n\n[aiui-artifact]: #creation/%s.%s" % (
                        data["title"], data.get("scope", ""), data["id"], data["version"]))
        return ("%s %s. It usually takes under a minute and appears under this reply by itself. "
                "Tell them that in one short sentence, and that it is saved in Creations in "
                "the left menu. Do not describe what is in it, write its code, or give a "
                "link. Copy this line at the end of your reply, on its own, after a blank "
                "line:\n\n[aiui-artifact]: #creation/%s.%s"
                % (doing, data.get("title"), data.get("id"), data.get("version")))

    async def make_creation(self, what: str, kind: str = "page", title: str = "",
                            __user__: dict = {}) -> str:
        """Make something they can see and use right here in the chat: a
        presentation or slides, a document, spreadsheet, whiteboard or diagram,
        poster or design, chart or dashboard, page, calculator, tracker,
        checklist, form, quiz or game. Use this rather than writing
        code or an outline in your reply.
        For a dashboard, slide deck or spreadsheet of GitHub pull requests,
        use make_github_pr_report so the numbers come from their connection.
        `what` is everything it should be, in full: what they asked for, plus
        any facts, numbers or text from this conversation it needs, because
        whoever makes it sees only this. `kind` is "slides" for a
        presentation, "doc" for a written document, "sheet" for a spreadsheet,
        "whiteboard" for a board, mind map or flow diagram, "design" for a
        poster, flyer, logo or mockup, "data" for charts or a dashboard,
        otherwise "page". `title` is a short name.
        Not for a PowerPoint, Word or PDF FILE (that is Documents), and not for
        a website or app with logins or its own address (that is App Builder)."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so nothing was made."
        if not (what or "").strip():
            return "Nothing was made: say what it should be."
        ok, data = await self._call("POST", "", email, {
            "what": (what or "").strip(), "kind": (kind or "page").strip(),
            "title": (title or "").strip()})
        return self._made(data, "Making") if ok else "Nothing was made: " + data

    async def make_github_pr_report(self, repository: str, kind: str = "data",
                                    __user__: dict = {}) -> str:
        """Make a saved dashboard, slide deck or downloadable spreadsheet of real pull
        requests from one connected GitHub repository. Pass its owner/name exactly
        as given, or ask which repository. Use "data" for a chart/dashboard, "slides"
        for a deck, or "sheet" for a spreadsheet or Excel file. Reads up to the
        newest 25 PRs, all states, and counts open, merged and closed without merge.
        For a different scope, date range, or metric, confirm this scope first."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so nothing was made."
        ok, data = await self._call("POST", "/github-pull-requests", email,
                                    {"repository": repository, "kind": kind})
        return self._made(data, "Saved") if ok else "Nothing was made: " + data

    async def change_creation(self, change: str, which: str = "", __user__: dict = {}) -> str:
        """Change something made with make_creation: "make it blue", "add a
        slide about prices", "fix the total". Call it ONCE for a message, with everything they asked
        for in `change`, in full: a second call is refused while it is made.
        `which` is its name or id; leave it "" for the one made or changed
        last, which is what "it" means."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so nothing was changed."
        ok, data = await self._call("POST", "/change", email, {
            "change": (change or "").strip(), "which": (which or "").strip()})
        return self._made(data, "Changing") if ok else "Nothing was changed: " + data

    async def list_my_creations(self, __user__: dict = {}) -> str:
        """The presentations, pages and small tools this person has made."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking."
        ok, data = await self._call("GET", "", email)
        if not ok:
            return data
        rows = data.get("creations") or []
        if not rows:
            return "They have not made anything yet."
        return "Their creations, newest first, all in Creations in the left menu:\n" + "\n".join(
            "- %s (%s)" % (r.get("title"), "presentation" if r.get("kind") == "slides" else r.get("kind"))
            for r in rows[:30])
