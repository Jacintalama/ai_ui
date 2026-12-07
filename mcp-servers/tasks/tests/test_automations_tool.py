"""The Automations chat tool: rules from a sentence in the main chat.

Jev picks it for "when X happens, have Y do Z"; the assistant asks Yes/No
before the write (create, pause, delete and run are writes by name); the
tool sends only the person's email and says what it did in a sentence."""
import importlib.util
import pathlib

import agent_jev
import agent_tools

RULES = [{"id": "a1", "name": "New website lead", "agent_id": "agent-ada-1", "agent_name": "Ada",
          "deliver_to": "discord", "enabled": True,
          "hook_url": "https://io.example.com/api/tasks/hooks/hk_tok"},
         {"id": "a2", "name": "Invoice paid", "agent_id": "agent-mia-1", "agent_name": "Mia",
          "deliver_to": "chat", "enabled": False, "hook_url": "https://io.example.com/api/tasks/hooks/hk_two"}]


def _tool():
    path = pathlib.Path(__file__).resolve().parents[3] / "open-webui-functions" / "automations_tool.py"
    spec = importlib.util.spec_from_file_location("automations_tool", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.Tools()


def _wire(tool, rules=None, replies=None):
    calls = []

    async def call(method, path, email, json_body=None):
        calls.append((method, path, email, json_body))
        if path == "/api/tasks/automations" and method == "GET":
            return True, {"automations": list(RULES if rules is None else rules)}
        for key, reply in (replies or {}).items():
            if (method, path) == key:
                return reply
        return True, {}
    tool._call = call
    return calls


def test_jev_knows_the_tool_and_what_it_is_for():
    note = agent_jev.TOOL_NOTES["automations"]
    assert "happens" in note and "timer" in note
    # What can start one is named: "start an automation when a Trello card
    # moves to Review" scored 0.74 to 0.77 at the 0.75 cut without it, and
    # 0.89 to 0.91 with it (production, 2026-12-07).
    assert "email" in note and "Trello" in note


def test_the_writes_ask_first_and_the_listing_does_not():
    assert agent_tools.is_write_tool("create_automation")
    assert agent_tools.is_write_tool("pause_automation")
    assert agent_tools.is_write_tool("delete_automation")
    assert agent_tools.is_write_tool("run_automation")
    assert not agent_tools.is_write_tool("list_my_automations")


async def test_the_tool_makes_a_rule_as_the_person_and_hands_back_the_url():
    tool = _tool()
    calls = _wire(tool, replies={("POST", "/api/tasks/automations"): (True, {
        "name": "New website lead", "agent_name": "Ada", "deliver_to": "discord",
        "hook_url": "https://io.example.com/api/tasks/hooks/hk_tok"})})
    said = await tool.create_automation("New website lead", "Ada", "Write a first reply.",
                                        deliver_to="discord", __user__={"email": "r@example.com"})
    assert said.startswith("Made the automation New website lead. Ada will do that")
    assert "https://io.example.com/api/tasks/hooks/hk_tok" in said
    assert "in your Discord thread" in said and "Only an agent set to All" in said
    assert calls == [("POST", "/api/tasks/automations", "r@example.com",
                      {"name": "New website lead", "agent": "Ada",
                       "instructions": "Write a first reply.", "deliver_to": "discord",
                       "trigger": "webhook", "trigger_query": ""})]


async def test_a_refusal_is_passed_on_as_the_servers_sentence():
    tool = _tool()
    _wire(tool, replies={("POST", "/api/tasks/automations"): (False, "No agent called 'Zed'. Your agents: Ada, Mia.")})
    said = await tool.create_automation("Lead", "Zed", "Do x.", __user__={"email": "r@example.com"})
    assert said == "Nothing was made: No agent called 'Zed'. Your agents: Ada, Mia."
    assert "who is asking" in await tool.create_automation("Lead", "Ada", "x", __user__={})


async def test_listing_reads_as_a_sentence():
    tool = _tool()
    _wire(tool)
    said = await tool.list_my_automations(__user__={"email": "r@example.com"})
    assert said == ("Your automations: New website lead: starts when something posts to its URL, "
                    "Ada, answers in your Discord thread; Invoice paid: starts when something "
                    "posts to its URL, Mia, answers in the agent's chat (paused).")
    _wire(tool, rules=[])
    assert "no automations yet" in await tool.list_my_automations(__user__={"email": "r@example.com"})


async def test_pause_resume_and_delete_find_the_rule_by_name():
    tool = _tool()
    calls = _wire(tool)
    email = {"email": "r@example.com"}
    assert await tool.pause_automation("new website lead", __user__=email) == \
        "Paused New website lead. Its URL answers nothing until you resume it."
    assert calls[-1] == ("PATCH", "/api/tasks/automations/a1", "r@example.com", {"enabled": False})
    assert await tool.resume_automation("invoice", __user__=email) == "Resumed Invoice paid. Its URL works again."
    assert calls[-1] == ("PATCH", "/api/tasks/automations/a2", "r@example.com", {"enabled": True})
    assert await tool.delete_automation("Invoice paid", __user__=email) == "Deleted Invoice paid. Its URL no longer works."
    assert calls[-1] == ("DELETE", "/api/tasks/automations/a2", "r@example.com", None)
    said = await tool.delete_automation("something else", __user__=email)
    assert said.startswith("I could not tell which automation you mean.") and "New website lead" in said
    assert len([c for c in calls if c[0] == "DELETE"]) == 1


async def test_running_one_now_returns_the_answer_and_where_it_went():
    tool = _tool()
    calls = _wire(tool, replies={("POST", "/api/tasks/automations/a1/run"): (True, {
        "status": "done", "answer": "Replied to Bo.", "notes": [], "delivered": "discord"})})
    said = await tool.run_automation("New website lead", note="Bo from Acme asked for a quote",
                                     __user__={"email": "r@example.com"})
    assert said == "New website lead ran. The answer went in your Discord thread.\n\nReplied to Bo."
    assert calls[-1][3] == {"payload": {"note": "Bo from Acme asked for a quote"}}
    _wire(tool, replies={("POST", "/api/tasks/automations/a1/run"): (True, {
        "status": "failed", "answer": "", "notes": ["The agent could not finish this run."]})})
    said = await tool.run_automation("New website lead", __user__={"email": "r@example.com"})
    assert said == "New website lead did not finish: The agent could not finish this run."


# --- started by an email or a Trello list (2026-12-07) ---------------------------

ME = {"email": "r@example.com"}
TODO, TODO2, REVIEW = "a" * 24, "b" * 24, "c" * 24
BOARDS = {"connected": True, "boards": [
    {"id": "b1", "name": "Work", "lists": [{"id": TODO, "name": "To Do"},
                                           {"id": REVIEW, "name": "In Review"}]},
    {"id": "b2", "name": "Home", "lists": [{"id": TODO2, "name": "To Do"}]}]}
MADE = ("POST", "/api/tasks/automations")
LISTS = ("GET", "/api/tasks/automations/trello/lists")


def _made(trigger, query):
    return True, {"name": "Rule", "agent_name": "Ada", "deliver_to": "chat",
                  "trigger": trigger, "trigger_query": query,
                  "hook_url": "https://io.example.com/api/tasks/hooks/hk_tok"}


def _posted(calls):
    return [c[3] for c in calls if c[:2] == MADE]


async def test_an_email_can_start_one():
    tool = _tool()
    calls = _wire(tool, replies={MADE: _made("email", "from:ana@acme.com")})
    said = await tool.create_automation("Rule", "Ada", "Draft a reply.", trigger="email",
                                        watch="from:ana@acme.com", __user__=ME)
    body, = _posted(calls)
    assert body["trigger"] == "email" and body["trigger_query"] == "from:ana@acme.com"
    # skill_offer counts a made automation by these words.
    assert said.startswith("Made the automation Rule. Ada will do that")
    assert "from:ana@acme.com" in said and "Gmail" in said
    assert "hooks/" not in said, "an email rule has no use for a URL"


async def test_a_search_the_server_refuses_says_why():
    tool = _tool()
    _wire(tool, replies={MADE: (False, "Leave the dates out.")})
    said = await tool.create_automation("Rule", "Ada", "x", trigger="email",
                                        watch="after:2026/1/1", __user__=ME)
    assert said == "Nothing was made: Leave the dates out."


async def test_a_trello_list_is_found_by_its_name():
    tool = _tool()
    calls = _wire(tool, replies={LISTS: (True, BOARDS), MADE: _made("trello", REVIEW)})
    said = await tool.create_automation("Rule", "Ada", "Plan it.", trigger="trello",
                                        watch="in review", __user__=ME)
    body, = _posted(calls)
    assert body["trigger"] == "trello" and body["trigger_query"] == REVIEW
    assert "In Review on Work" in said and REVIEW not in said and "hooks/" not in said


async def test_two_lists_with_that_name_ask_which_board():
    tool = _tool()
    calls = _wire(tool, replies={LISTS: (True, BOARDS), MADE: _made("trello", TODO2)})
    said = await tool.create_automation("Rule", "Ada", "x", trigger="trello",
                                        watch="To Do", __user__=ME)
    assert _posted(calls) == []
    assert said.startswith("Nothing was made") and "To Do on Work" in said and "To Do on Home" in said
    await tool.create_automation("Rule", "Ada", "x", trigger="trello",
                                 watch="To Do", board="home", __user__=ME)
    assert _posted(calls)[0]["trigger_query"] == TODO2


async def test_the_whole_name_beats_a_part_of_one():
    tool = _tool()
    boards = {"connected": True, "boards": [{"id": "b", "name": "Work", "lists": [
        {"id": TODO, "name": "Done"}, {"id": REVIEW, "name": "Done last week"}]}]}
    calls = _wire(tool, replies={LISTS: (True, boards), MADE: _made("trello", TODO)})
    await tool.create_automation("Rule", "Ada", "x", trigger="trello", watch="done", __user__=ME)
    assert _posted(calls)[0]["trigger_query"] == TODO


async def test_two_lists_that_read_the_same_can_still_be_told_apart():
    """Same list name, same board name: only the id is left to choose by."""
    tool = _tool()
    boards = {"connected": True, "boards": [
        {"id": "b1", "name": "Work", "lists": [{"id": TODO, "name": "To Do"}]},
        {"id": "b2", "name": "Work", "lists": [{"id": TODO2, "name": "To Do"}]}]}
    calls = _wire(tool, replies={LISTS: (True, boards), MADE: _made("trello", TODO2)})
    said = await tool.create_automation("Rule", "Ada", "x", trigger="trello", watch="To Do", __user__=ME)
    assert TODO in said and TODO2 in said
    await tool.create_automation("Rule", "Ada", "x", trigger="trello", watch=TODO2, __user__=ME)
    assert _posted(calls)[0]["trigger_query"] == TODO2


async def test_a_list_that_is_not_there_or_no_trello_makes_nothing():
    tool = _tool()
    calls = _wire(tool, replies={LISTS: (True, BOARDS)})
    said = await tool.create_automation("Rule", "Ada", "x", trigger="trello", watch="Nope", __user__=ME)
    assert "no Trello list called Nope" in said and "In Review on Work" in said
    said = await tool.create_automation("Rule", "Ada", "x", trigger="trello", __user__=ME)
    assert "Which Trello list" in said
    calls2 = _wire(tool, replies={LISTS: (True, {"connected": False, "boards": []})})
    said = await tool.create_automation("Rule", "Ada", "x", trigger="trello", watch="To Do", __user__=ME)
    assert "Connect Trello" in said
    calls3 = _wire(tool, replies={LISTS: (False, "Your Trello connection was rejected.")})
    said = await tool.create_automation("Rule", "Ada", "x", trigger="trello", watch="To Do", __user__=ME)
    assert said == "Nothing was made: Your Trello connection was rejected."
    assert _posted(calls) == _posted(calls2) == _posted(calls3) == []


async def test_the_listing_says_what_starts_each_one_and_what_is_wrong():
    tool = _tool()
    base = {"agent_name": "Ada", "deliver_to": "chat", "enabled": True}
    rules = [dict(base, id="1", name="Mail", trigger="email", trigger_query="from:a@b.c",
                  last_error="Google is not connected."),
             dict(base, id="2", name="Cards", trigger="trello", trigger_query=REVIEW)]
    calls = _wire(tool, rules=rules, replies={LISTS: (True, BOARDS)})
    said = await tool.list_my_automations(__user__=ME)
    assert "starts when an email matching from:a@b.c arrives" in said
    assert "Google is not connected." in said
    assert "starts when a card arrives or changes on In Review on Work" in said
    # Trello down is not a reason to list nothing.
    _wire(tool, rules=rules, replies={LISTS: (False, "no")})
    said = await tool.list_my_automations(__user__=ME)
    assert "on a Trello list" in said and REVIEW not in said
    # And nobody without a Trello rule waits on Trello.
    calls = _wire(tool, rules=rules[:1])
    await tool.list_my_automations(__user__=ME)
    assert [c[1] for c in calls] == ["/api/tasks/automations"]


async def test_pausing_one_with_no_url_does_not_talk_about_a_url():
    tool = _tool()
    _wire(tool, rules=[{"id": "1", "name": "Mail", "trigger": "email", "enabled": True}])
    for said in (await tool.pause_automation("Mail", __user__=ME),
                 await tool.resume_automation("Mail", __user__=ME),
                 await tool.delete_automation("Mail", __user__=ME)):
        assert "URL" not in said


def test_the_question_before_making_one_shows_what_starts_it():
    import json
    import routes_agent_turn as rt

    def ask(**args):
        return rt.approval_question("", [{"function": {
            "name": "create_automation", "arguments": json.dumps(args)}}])
    said = ask(name="Client mail", agent="Ada", instructions="Draft a reply.",
               trigger="email", watch="from:ana@acme.com")
    assert said.startswith("Make this automation?")
    for part in ("Client mail", "Ada", "Draft a reply.", "from:ana@acme.com", "email"):
        assert part in said, said
    said = ask(name="Cards", agent="Kai", instructions="Plan it.", deliver_to="discord",
               trigger="trello", watch="To Do", board="Work")
    assert "To Do on Work" in said and "Discord" in said
    said = ask(name="Lead", agent="Ada", instructions="Reply.")
    assert "its own URL" in said and "agent's chat" in said


def test_no_dashes_in_the_tool_copy():
    path = pathlib.Path(__file__).resolve().parents[3] / "open-webui-functions" / "automations_tool.py"
    text = path.read_text(encoding="utf-8")
    assert "\u2014" not in text and "\u2013" not in text
