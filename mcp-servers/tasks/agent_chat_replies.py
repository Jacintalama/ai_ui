"""Identify completed replies and the person's question in a server-owned transcript."""
import json
import uuid

import agent_attach
import agent_routing


def question_text(content):
    words, files = agent_attach.split(content or "")
    return words.strip() or ", ".join(f["name"] for f in files)


def completed(chat_id, messages):
    """Yield (position, reply ID, agent, question). Older rows need no rewrite."""
    question = ""
    jobs = {}
    for index, msg in enumerate(messages):
        role = msg.get("role")
        if role == "user":
            question = question_text(msg.get("content"))
        elif role == "job":
            jobs[msg.get("job_id")] = question
        elif role == "assistant":
            agent = msg.get("agent_id")
            answer = msg.get("content")
            if (not agent or not isinstance(answer, str) or not answer.strip()
                    or msg.get("awaiting") or msg.get("approval_request")
                    or agent_routing.is_pass(answer)):
                continue
            subject = msg.get("feedback_question")
            if subject is None:
                if msg.get("job_id"):
                    subject = jobs.get(msg["job_id"])
                elif not msg.get("minutes"):
                    subject = question_text(msg.get("replying_to")) or question
            if not subject:
                continue
            reply_id = msg.get("reply_id")
            if not reply_id:
                # The position distinguishes identical legacy answers. Include the
                # actual question and answer so a changed row invalidates the ID.
                key = json.dumps([chat_id, index, agent, msg.get("at"), subject, answer])
                reply_id = uuid.uuid5(uuid.NAMESPACE_URL, key).hex
            yield index, reply_id, agent, subject
