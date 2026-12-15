# Website chatbot (2026-12-15, Trello hkEz20AP)

## Why
A person who has a website wants a chatbot on it that knows their business,
without writing its knowledge by hand. They give the address, try it here, and
once they agree they paste one line into their site.

## Goals
- Read the person's own site: the home page and up to 8 pages it links to on
  the same host, preferring about, services, prices, FAQ, contact and hours.
- Write what was read into the chatbot's **facts**, plain text the owner can
  read and edit. Re-reading keeps nothing automatically: it offers new facts
  and the owner saves them.
- **Preview** on our page: the same bubble visitors get.
- **Turn on** (the owner agrees) gives an embed line and a webhook address.
- Visitors' questions are answered only from the facts.

## Non-goals (this round)
- Saving visitor chats as leads, collecting names and emails (next round).
- Making one from the main chat (next round, an Open WebUI tool).
- Paid models, billing the owner.

## Anti-goals
- A visitor can never reach anything of the owner's: no tools, no agent, no
  memory, no connected apps. The answer call has no `tool_ids` at all.
- The embed must not carry a secret: the public key only names the chatbot.
- An unlimited bill: a daily cap per chatbot (200 answers by default) and a
  message length cap.

## Approaches considered
1. **Reuse the automation webhook** with an agent. Rejected: the hook token is
   the secret and would sit in the page, and the agent runs with the owner's
   tools, so a stranger could reach their mail.
2. **App Builder "ai-chatbot" template.** Rejected: knowledge is pasted by
   hand and it calls `/api/chat-proxy`, which does not exist anywhere.
3. **Chosen: a chatbot of its own** in tasks: one row (facts, look, domains,
   cap), a public answer route keyed by a public key, a domain check on the
   browser's Origin, one free-pool model call with no tools.

## Decided
- Model: the agents' free pool (`agent_runner.FREE_MODELS`, GLM flash),
  through Open WebUI with a short token minted for the OWNER, no tools.
- Cap: 200 answers per chatbot per day, 1,000 characters per message, the
  last 10 turns of a visitor's chat.
- Domains: the site's host and its `www.` twin, editable. The embed answers
  only when the browser's Origin is one of them; the webhook (server to
  server, no Origin) needs the separate secret webhook key.
- What the domain lock is NOT: a browser cannot fake Origin, so another site
  cannot show the bubble, but a script can send any Origin it likes. What
  bounds that is the daily cap (200 answers on GLM flash, about 4 cents a day
  at worst) and the gateway's per-address rate limit. The facts are public
  by design: they are what the site already says.
- Off by default. The owner turns it on after the preview; off answers 404.
- Reading the site: our own fetch, `host_guard.problem` before every request
  (no private addresses), same host only, 400 KB per page, 15 s per page.

## Left to the builder
Wording, the page layout (in the platform's own style), the bubble's look.
