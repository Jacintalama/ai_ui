"""A cron that emails its answer does not get refused for trying to send it
(2026-12-03).

"Daily email summary" was switched to Email me the answer on 2026-12-02 and
was refused again the next morning. Its brief already says the platform
sends the answer (cron_email.BRIEF), but the task itself says "send the
user an email", and the model followed the task: it called send_email, the
read-only run refused it, and the run was marked refused while the
platform's own email went out titled "(did not finish)".

So on a read-only run that emails its answer, a send, a draft or a reply is
answered, not refused: nothing is sent, nothing is wrong, write the answer.
A run that may make changes is left as it was: it may really be emailing
somebody else.
"""
import inspect
import json
from unittest.mock import AsyncMock, patch

import agent_escalation
import agent_runner
import cron_email
import scheduler


def _reply(calls=None, content=""):
    return {"choices": [{"message": {"content": content, "tool_calls": calls},
                         "finish_reason": "tool_calls" if calls else "stop"}]}


async def _run(name, mode, emailed, arguments="{}"):
    calls = [{"id": "c1", "type": "function",
              "function": {"name": name, "arguments": arguments}}]
    replies = [_reply(calls), _reply(content="Here is your summary.")]
    sent = []

    async def fake_post(payload, token, timeout=None):
        sent.append(payload)
        return replies.pop(0)
    usage = agent_escalation.TurnUsage()
    exec_ = AsyncMock(return_value="sent")
    with patch.object(agent_runner, "_post_chat", new=fake_post), \
         patch("agent_runner.execute_tool_call", new=exec_):
        answer, notes = await agent_runner._chat(
            token="t", model="a", messages=[{"role": "user", "content": "x"}],
            tool_ids=["gmail"], user_email="a@x.com", tool_mode=mode,
            usage=usage, emailed=emailed)
    told = [m for m in sent[-1]["messages"] if m.get("role") == "tool"]
    return usage, notes, exec_, told


async def test_a_send_on_a_read_only_emailed_run_is_answered_not_refused():
    usage, notes, exec_, told = await _run("send_email", "read_only", True)
    assert usage.refused == []
    assert agent_runner.status_for_notes(notes) == "completed"
    exec_.assert_not_awaited()
    assert told and told[-1]["content"] == cron_email.SENT_FOR_YOU


async def test_a_draft_and_a_reply_are_answered_the_same():
    for name in ("draft_email", "reply_to_email"):
        usage, notes, exec_, told = await _run(name, "read_only", True)
        assert usage.refused == [] and told[-1]["content"] == cron_email.SENT_FOR_YOU, name


async def test_a_send_through_the_tool_server_is_answered_too():
    args = json.dumps({"tool_name": "gmail_send_email", "arguments": {}})
    usage, notes, exec_, told = await _run("call_tool", "read_only", True, args)
    assert usage.refused == []
    assert told[-1]["content"] == cron_email.SENT_FOR_YOU


async def test_without_email_me_a_send_is_still_refused():
    usage, notes, exec_, told = await _run("send_email", "read_only", False)
    assert usage.refused == ["send_email"]
    assert agent_runner.status_for_notes(notes) == "refused"


async def test_a_run_that_may_make_changes_sends_as_before():
    usage, notes, exec_, told = await _run("send_email", "full", True)
    exec_.assert_awaited()
    assert usage.refused == []


def test_a_send_is_known_by_its_name():
    for name in ("send_email", "draft_email", "reply_to_email", "gmail_send_email"):
        assert cron_email.is_a_send(name), name
    for name in ("list_unread_emails", "resend_email_report", "", None):
        assert not cron_email.is_a_send(name), name
    assert scheduler.EMAIL_SENDS == set(cron_email.SENDS)


def test_the_cron_run_says_when_it_emails_its_answer():
    src = " ".join(inspect.getsource(agent_runner.run_agent).split())
    assert 'emailed=getattr(sched, "email_me", False) is True' in src
