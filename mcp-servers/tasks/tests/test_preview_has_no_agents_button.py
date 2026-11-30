"""An agent only previewed gets no "Open AI Agents" button (2026-11-30).

Live: "Make me a new agent called Robin ..." answered "Here's Robin, nothing
created yet" with an Open AI Agents button under it, and the agents page it
opened had no Robin, because nothing is made until the person says yes.
"""
import agent_made
import routes_agent_turn as rt

PREVIEW = ("preview", "Here is the agent I would create. Nothing has been "
           "made yet.\nName: Robin")
MADE = ("made", "Made Robin.")
ANSWER = ("Here's Robin, nothing created yet. Say yes and I'll create it.\n"
          "[Open AI Agents](#aiui-open:ai-agents) "
          "[Open Cron Jobs](#aiui-open:cronjobs)")


def test_a_preview_loses_the_agents_button_and_keeps_the_rest():
    out = agent_made.without_agents_button(ANSWER, [PREVIEW])
    assert "Open AI Agents" not in out
    assert "[Open Cron Jobs](#aiui-open:cronjobs)" in out
    assert "nothing created yet" in out


def test_a_made_agent_keeps_the_button():
    assert agent_made.without_agents_button(ANSWER, [PREVIEW, MADE]) == ANSWER


def test_no_create_agent_call_keeps_the_button():
    assert agent_made.without_agents_button(ANSWER, []) == ANSWER


def test_the_automations_button_is_not_touched():
    text = "Set it up.\n[Set up in AI Agents](#aiui-open:ai-agents)"
    assert agent_made.without_agents_button(text, [PREVIEW]) == text


def test_the_chat_reply_drops_it(monkeypatch):
    out = {"turns": [{"agent": "IO", "answer": ANSWER}], "queue": [],
           "marker": "", "status": ""}
    new = rt._with_true_agent_claims(out, [PREVIEW])
    assert "Open AI Agents" not in new["turns"][0]["answer"]
    assert "Open Cron Jobs" in new["turns"][0]["answer"]
