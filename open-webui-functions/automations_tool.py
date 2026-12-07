"""
title: Automations
author: Ralph Benitez
version: 1.2.0
description: Set up rules from the chat: when an email arrives, a Trello card lands on a list, or something posts to a rule's URL, one of your agents does what you said and the answer goes where you chose. List, pause, resume, run or delete your rules.
requirements: httpx
"""
# Holds no secret, the way agent_builder_tool.py and schedules_tool.py do: it
# sends the caller's email and nothing else, and every route it calls on the
# tasks service is scoped to that email. A model cannot name the user, so it
# cannot act as another one.
#
# Time is not a trigger here. "Every Monday at nine" is a schedule, and the
# Schedules tool makes those; this tool says so when asked for one.
import os

import httpx
from pydantic import BaseModel, Field

DELIVERIES = {"chat": "in the agent's chat", "discord": "in your Discord thread",
              "none": "only to whoever calls the URL"}
WEBHOOK, EMAIL, TRELLO = "webhook", "email", "trello"
#: Trello lists named when the one asked for is not there.
LISTS_SHOWN = 20


class Tools:
    class Valves(BaseModel):
        tasks_url: str = Field(default=os.environ.get("TASKS_URL", "http://tasks:8210"))
        timeout_seconds: int = Field(default=30)

    def __init__(self):
        self.valves = self.Valves()

    # ------------------------------------------------------------------ plumbing

    def _email(self, __user__: dict) -> str:
        user = __user__ if isinstance(__user__, dict) else {}
        return str(user.get("email") or "").strip()

    async def _call(self, method: str, path: str, email: str, json_body: dict = None):
        """One request as this person. Returns (ok, data) or (False, sentence).
        Never raises and never includes the exception text."""
        url = self.valves.tasks_url.rstrip("/") + path
        try:
            async with httpx.AsyncClient(timeout=self.valves.timeout_seconds) as client:
                response = await client.request(method, url, headers={"X-User-Email": email},
                                                json=json_body)
                if not response.is_success:
                    return False, self._refusal(response)
                return True, (response.json() if response.content else {})
        except Exception:                                   # noqa: BLE001
            return False, "I could not reach your automations just now."

    def _refusal(self, response) -> str:
        if response.status_code < 500:
            try:
                detail = response.json().get("detail")
            except Exception:                               # noqa: BLE001
                detail = None
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
        return "I could not reach your automations just now."

    async def _rules(self, email: str):
        ok, data = await self._call("GET", "/api/tasks/automations", email)
        if not ok:
            return None, data
        return [a for a in (data.get("automations") or []) if isinstance(a, dict)], ""

    def _find(self, rules: list, name: str):
        want = (name or "").strip().lower()
        if not want:
            return None
        exact = [a for a in rules if str(a.get("name") or "").lower() == want
                 or str(a.get("id") or "").lower() == want]
        if len(exact) == 1:
            return exact[0]
        loose = [a for a in rules if want in str(a.get("name") or "").lower()]
        return loose[0] if len(loose) == 1 else None

    async def _trello_lists(self, email: str):
        """(this person's Trello lists, "") or (None, why not). Each is
        {"id", "name", "board"}."""
        ok, data = await self._call("GET", "/api/tasks/automations/trello/lists", email)
        if not ok:
            return None, data
        if not data.get("connected"):
            return None, "Connect Trello in Connections first, then ask me again."
        return [{"id": str(l.get("id") or ""), "name": str(l.get("name") or ""),
                 "board": str(b.get("name") or "")}
                for b in (data.get("boards") or []) for l in (b.get("lists") or [])], ""

    def _list_label(self, l: dict) -> str:
        return "%s on %s" % (l["name"], l["board"])

    async def _find_list(self, email: str, watch: str, board: str):
        """(the one list they mean, "") or (None, what to ask them)."""
        def plain(value) -> str:
            return " ".join(str(value or "").split()).casefold()

        want, on = plain(watch), plain(board)
        if not want:
            return None, "Which Trello list should it watch?"
        lists, why = await self._trello_lists(email)
        if lists is None:
            return None, why

        def closest(rows: list, key: str, value: str) -> list:
            # The whole name beats a part of one: "done" is Done, not
            # "Done last week".
            return ([r for r in rows if plain(r[key]) == value]
                    or [r for r in rows if value in plain(r[key])])

        found = [l for l in lists if l["id"] == want]
        if not found:
            found = closest(closest(lists, "board", on) if on else lists, "name", want)
        if len(found) == 1:
            return found[0], ""
        labels = [self._list_label(l) for l in found or lists]
        if found:
            if len(set(labels)) < len(labels):
                # They read the same, so only the id is left to choose by.
                labels = ["%s (%s)" % (a, l["id"]) for a, l in zip(labels, found)]
            return None, "Which list do you mean: %s?" % "; ".join(labels[:LISTS_SHOWN])
        more = len(labels) - LISTS_SHOWN
        return None, "There is no Trello list called %s%s. Your lists: %s%s." % (
            watch.strip(), (" on " + board.strip()) if on else "",
            "; ".join(labels[:LISTS_SHOWN]), " and %d more" % more if more > 0 else "")

    def _starts(self, a: dict, names: dict) -> str:
        if a.get("trigger") == EMAIL:
            return "when an email matching %s arrives" % a.get("trigger_query")
        if a.get("trigger") == TRELLO:
            return "when a card arrives or changes on %s" % (
                names.get(a.get("trigger_query")) or "a Trello list")
        return "when something posts to its URL"

    def _describe(self, a: dict, names: dict) -> str:
        trouble = str(a.get("last_error") or "").strip()
        return ("%s: starts %s, %s, answers %s%s%s" % (
            a.get("name"), self._starts(a, names), a.get("agent_name") or a.get("agent_id"),
            DELIVERIES.get(a.get("deliver_to"), a.get("deliver_to")),
            "" if a.get("enabled", True) else " (paused)",
            " (it cannot look right now: %s)" % trouble if trouble else ""))

    def _has_url(self, rule: dict) -> bool:
        return rule.get("trigger") not in (EMAIL, TRELLO)

    # --------------------------------------------------------------------- tools

    async def list_my_automations(self, __user__: dict = {}) -> str:
        """List the automations this person has: rules that run one of their
        agents when an email arrives, a card lands on a Trello list, or
        something posts to the rule's URL. Use this before making, pausing
        or deleting one."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot list your automations."
        rules, why = await self._rules(email)
        if rules is None:
            return why
        if not rules:
            return ("You have no automations yet. I can make one: tell me what "
                    "should happen, which agent should do it, and where the "
                    "answer should go.")
        names = {}
        if any(a.get("trigger") == TRELLO for a in rules):
            lists, _ = await self._trello_lists(email)
            names = {l["id"]: self._list_label(l) for l in lists or []}
        return "Your automations: " + "; ".join(self._describe(a, names) for a in rules) + "."

    async def create_automation(self, name: str, agent: str, instructions: str,
                                deliver_to: str = "chat", trigger: str = "webhook",
                                watch: str = "", board: str = "",
                                __user__: dict = {}) -> str:
        """Make an automation: a rule that runs one of the person's agents
        each time something happens, and sends the answer to `deliver_to`.
        Use this when the person says "when X happens, have Y do Z", "when
        an email from Ana comes in", "when a card lands in To Do" or "every
        time a lead comes in". NOT for anything on a timer ("every Monday at
        nine", "each morning"): that is a schedule, made with the Schedules
        tool.
        `name` is short, as they would recognise it ("New website lead").
        `agent` is the name of one of their agents. `instructions` is what
        the agent should do each time, in plain sentences. `deliver_to` is
        chat (the agent's chat in the office), discord (their Discord
        thread) or none (only the caller of the URL gets the answer); use
        chat unless they said otherwise.
        `trigger` is what starts it: email (an email arrives in their
        Gmail), trello (a card arrives or changes on one of their Trello
        lists) or webhook (anything posts to the rule's own URL: a website
        form, Zapier, n8n, a GitHub webhook, a phone shortcut; they put the
        URL where the thing happens).
        `watch` is needed for email and trello. For email, a Gmail search
        you write from their words: from:ana@acme.com, subject:invoice,
        subject:"monthly invoice" (quotes round more than one word),
        has:attachment, from:(a@b.c OR d@e.f). No dates in it. It runs the
        agent once per matching email, so if they did not say which emails
        ("a client", "someone"), ask who or what subject first; never guess
        an address. For trello, the list's name as they said it. `board` is
        the Trello board's name, only if they named one."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot make an automation."
        trigger = (trigger or WEBHOOK).strip().lower()
        query, where = "", ""
        if trigger == EMAIL:
            query = (watch or "").strip()
        elif trigger == TRELLO:
            found, why = await self._find_list(email, watch, board)
            if found is None:
                return "Nothing was made: " + why
            query, where = found["id"], self._list_label(found)
        ok, data = await self._call("POST", "/api/tasks/automations", email, {
            "name": (name or "").strip(), "agent": (agent or "").strip(),
            "instructions": (instructions or "").strip(),
            "deliver_to": (deliver_to or "chat").strip().lower(),
            "trigger": trigger, "trigger_query": query})
        if not ok:
            return "Nothing was made: " + data
        # skill_offer.counts knows a made automation by these first words.
        made = "Made the automation %s. %s will do that " % (
            data.get("name", name), data.get("agent_name") or agent)
        answer = DELIVERIES.get(data.get("deliver_to"), data.get("deliver_to"))
        acts = ("Only an agent set to All changes things on such a run; one set to "
                "Ask asks first, and one set to Read reads and answers.")
        if trigger == EMAIL:
            return made + ("whenever an email matching %s arrives in your Gmail, and the "
                           "answer goes %s. It looks once a minute, only at new email, and "
                           "needs Gmail connected in Connections. %s" % (query, answer, acts))
        if trigger == TRELLO:
            return made + ("whenever a card arrives or changes on %s in Trello, and the "
                           "answer goes %s. It looks once a minute. %s" % (where, answer, acts))
        return made + ("whenever something posts to this URL, and the answer goes %s:\n%s\n"
                       "Put the URL where the thing happens: a form, Zapier, n8n, a GitHub "
                       "webhook or a phone shortcut. %s" % (
                           answer, data.get("hook_url", ""), acts))

    async def create_automation_from_my_reply(self, about: str, watch: str, who: str = "",
                                              agent: str = "", name: str = "",
                                              __user__: dict = {}) -> str:
        """Learn from ONE email this person already answered, and answer
        similar emails the same way from now on. Use this when they say
        "answer price questions the way I answered Ana", "reply like I did
        to Bo", "do this every time" about a reply they sent, or "learn from
        my reply". It finds their reply itself; do not ask them to paste it.
        Each new reply is saved as a draft in their Gmail and never sent.
        `about` is what those emails ask, in a few plain words ("price
        questions"). `who` is the person they answered, a name or address,
        "" if they did not say. `watch` is a Gmail search for the emails to
        answer from now on, written from their words: (price OR cost OR
        "how much") for price questions, from:@acme.com for one company. No
        dates in it. `agent` is which of their agents writes the replies,
        "" if they did not say. `name` is a short name for it."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot make an automation."
        ok, data = await self._call("POST", "/api/tasks/automations/teach", email, {
            "about": (about or "").strip(), "watch": (watch or "").strip(),
            "who": (who or "").strip(), "agent": (agent or "").strip(),
            "name": (name or "").strip()})
        if not ok:
            return "Nothing was made: " + data
        example = data.get("example") or {}
        return ("Learned it, and made the automation %s. It learned from the reply to %s "
                "about %s, which began: %s. From now on %s writes a reply like that to "
                "similar emails, and saves it as a draft in Gmail for them to check. It "
                "never sends. Tell them which reply it learned from, so they can say if "
                "it was the wrong one." % (
                    data.get("name"), example.get("to"), example.get("subject") or "(no subject)",
                    " ".join(str(example.get("said") or "").split())[:200],
                    data.get("agent_name")))

    async def _set_enabled(self, name: str, enabled: bool, __user__: dict) -> str:
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot change your automations."
        rules, why = await self._rules(email)
        if rules is None:
            return why
        rule = self._find(rules, name)
        if rule is None:
            return "I could not tell which automation you mean. " + (
                "You have: " + "; ".join(a.get("name", "") for a in rules) + "."
                if rules else "You have none yet.")
        ok, data = await self._call("PATCH", "/api/tasks/automations/" + str(rule["id"]),
                                    email, {"enabled": enabled})
        if not ok:
            return "Nothing changed: " + data
        if not self._has_url(rule):
            return ("Paused %s. It starts nothing until you resume it."
                    if not enabled else "Resumed %s. It is watching again.") % rule.get("name")
        return ("Paused %s. Its URL answers nothing until you resume it."
                if not enabled else "Resumed %s. Its URL works again.") % rule.get("name")

    async def pause_automation(self, name: str, __user__: dict = {}) -> str:
        """Pause one of this person's automations by name. It starts
        nothing until it is resumed; nothing is deleted."""
        return await self._set_enabled(name, False, __user__)

    async def resume_automation(self, name: str, __user__: dict = {}) -> str:
        """Resume a paused automation by name."""
        return await self._set_enabled(name, True, __user__)

    async def delete_automation(self, name: str, __user__: dict = {}) -> str:
        """Delete one of this person's automations by name. It stops
        working at once and its runs are gone. Pause instead unless they
        said delete."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot delete an automation."
        rules, why = await self._rules(email)
        if rules is None:
            return why
        rule = self._find(rules, name)
        if rule is None:
            return "I could not tell which automation you mean. " + (
                "You have: " + "; ".join(a.get("name", "") for a in rules) + "."
                if rules else "You have none yet.")
        ok, data = await self._call("DELETE", "/api/tasks/automations/" + str(rule["id"]), email)
        if not ok:
            return "Nothing was deleted: " + data
        return ("Deleted %s. Its URL no longer works." if self._has_url(rule)
                else "Deleted %s. It no longer runs.") % rule.get("name")

    async def run_automation(self, name: str, note: str = "", __user__: dict = {}) -> str:
        """Run one of this person's automations now, by name, as a test or
        by hand. `note` is optional text handed to the agent as what
        happened. Returns the agent's answer."""
        email = self._email(__user__)
        if not email:
            return "I do not know who is asking, so I cannot run an automation."
        rules, why = await self._rules(email)
        if rules is None:
            return why
        rule = self._find(rules, name)
        if rule is None:
            return "I could not tell which automation you mean. " + (
                "You have: " + "; ".join(a.get("name", "") for a in rules) + "."
                if rules else "You have none yet.")
        payload = {"note": note.strip()} if (note or "").strip() else {"test": True}
        ok, data = await self._call("POST", "/api/tasks/automations/" + str(rule["id"]) + "/run",
                                    email, {"payload": payload})
        if not ok:
            return "It did not run: " + data
        answer = str(data.get("answer") or "").strip()
        notes = [n for n in (data.get("notes") or []) if isinstance(n, str)]
        if data.get("status") != "done":
            return "%s did not finish: %s" % (rule.get("name"), " ".join(notes) or "no reason given")
        where = DELIVERIES.get(rule.get("deliver_to"), rule.get("deliver_to"))
        return "%s ran. The answer went %s.%s" % (
            rule.get("name"), where,
            ("\n\n" + answer) if answer else "") + (("\n" + "\n".join(notes)) if notes else "")
