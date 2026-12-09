# Teach Me: an automation from one reply (short design)

2026-12-07. Approved in the conversation.

## Intent

A person answered an email once. They say "answer price questions the way I
answered Ana", and from then on a similar email gets a reply written the same
way, waiting in their Gmail drafts. No instructions to write.

## What it does

1. In the main chat, the Automations tool's `create_automation_from_my_reply`
   (about, watch, who, agent, name) asks `POST /automations/teach`.
2. The service finds the newest matching reply in Sent and the email it
   answered, in the same thread. Quoted text is cut off. No reply found means
   nothing is made, and it says so.
3. It makes an email automation whose instructions are that example
   (`automation.drafts_reply`, migration 082). Promotions, social and the
   person's own mail are left out of what it watches.
4. When one fires, the service reads the whole email, the agent writes a
   reply, and the SERVICE saves it as a draft in that thread and says so
   where the automation delivers. "No reply needed" saves and says nothing.

## Safety

- It cannot send: the only write is Gmail's create draft, made by our code.
- The agent has no tools on that turn, so words in a stranger's email cannot
  make it do anything; asked for anyway, a call is held and the run fails.
- No brief either: an agent's memory must not leak into mail to outsiders.
- A fact the example does not hold is left as [fill this in].

## Approaches

- **Drafts by our code, agent with no tools (chosen).** Cannot send whatever
  the account's approval setting is, and works with a read only agent.
- The agent replies with its Gmail tool behind an approval. On Full access it
  would not ask, and a stranger's email could steer a turn that has tools.

## Not in this version

Other apps, learning from several replies, learning from edits to the drafts.
PR #335 takes migration 081, so this is 082.
