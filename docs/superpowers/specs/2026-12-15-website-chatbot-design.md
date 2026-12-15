# Website chatbot (2026-12-15, Trello hkEz20AP)

## Why
A person who has a website wants a chatbot on it that knows their business,
without writing its knowledge by hand. They give the address, try it here, and
once they agree they paste one line into their site.

## Goals
- Read the person's own site: the home page and up to 7 pages it links to on
  the same host, preferring about, services, prices, FAQ, contact and hours.
- Write what was read into the chatbot's **facts**, plain text the owner can
  read and edit. Re-reading keeps nothing automatically: it offers new facts
  and the owner saves them.
- **Preview** on our page: the same bubble visitors get.
- **Turn on** (the owner agrees) gives an embed line and a webhook address.
- Visitors' questions are answered only from the facts.

## Anti-goals
- A visitor can never reach anything of the owner's: no tools, no agent, no
  memory, no connected apps. The answer call has no `tool_ids` at all.
- The embed must not carry a secret: the public key only names the chatbot.
- An unlimited bill: a daily cap per chatbot (200 answers by default) and a
  message length cap.

## Not in any phase below
Paid models and billing the owner. That is a later decision of its own.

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
  bounds that today is the daily cap alone (200 answers on GLM flash, about
  4 cents a day at worst). The facts are public by design: they are what the
  site already says.
- Off by default. The owner turns it on after the preview; off answers 404.
- Reading the site: our own fetch, `host_guard.problem` before every request
  (no private addresses), same host only, 400 KB per page, 15 s per page.

### Corrected 2026-12-15: the gateway does not limit a visitor
This section first said the gateway's per-address rate limit also bounds
abuse. It does not. `api-gateway/main.py` keys an anonymous request on
`request.client.host`, which behind Caddy is Caddy's own container address,
so every visitor of every chatbot, and every other public route under
`/api/tasks`, shares ONE bucket of `RATE_LIMIT_PER_IP` (1,000 a minute).
One visitor can therefore spend a chatbot's whole day in a few minutes, and
a flood aimed at a chatbot also eats the room other public routes have.
Proposal P3 below is the fix on our side.

## Three phases

### Phase 1: make it, try it, put it on a site
Shipped in PR #367 except the last three deliverables.

Features:
- "Make a chatbot for my website": the address in, the site read (home page
  and up to 7 linked pages), the facts written by the free model, editable.
- "Read my site again" offers new facts beside the saved ones, saves nothing.
- Preview: the real bubble on the owner page, answering from the facts.
- Turn on: the embed line (`sitebot.js` with the `sb_` key) and the webhook
  (`sbh_` key). Off by default; off, unknown and a wrong site all read 404.
- Limits: the domain lock, 200 answers a day (editable, 1 to 1,000), 1,000
  characters a message, 10 turns, 10 chatbots a person.
- Look: name, first message and one colour.

Deliverables:
- [x] Code, migration 085, unit tests (35) and browser tests (3): #367.
- [ ] Deploy. #367's Deploy run on `main` did not finish: its browser step
      was cancelled at 09:22 UTC on 2026-12-15, so GitHub did not put it on
      the server. Re-run it, or deploy by hand and stamp `.deploy-state`.
- [ ] Check it live: `/tasks/static/sitebot.js` and the owner page load, and
      migration 085 ran (`\d tasks.site_chatbot`).
- [ ] Live test on a real website the owner controls, with the cap set to 3:
      a question the facts answer, one they do not (it points to the
      contact details), "ignore your rules" (it keeps them), the same embed
      on a host not in the domains (no bubble), the fourth question of the
      day (the resting message), and one webhook call.
- [ ] If Ralph agrees: P3 (a limit per visitor) and P4 (a limit per owner)
      before the first real customer turns one on.

### Phase 2: visitor chats and leads
Features:
- Chats are kept for the owner to read on the chatbot page (P5).
- A visitor can leave their name and an email or phone number in a small
  form in the bubble, offered when the chatbot is not sure and when the
  visitor asks to be contacted (P5).
- The owner hears about a new lead (P6) and can export leads as CSV.
- A line in the bubble that says the chat is shared with the business (P5).
- The owner page shows answers per day for the last 30 days.

Deliverables: a migration for `tasks.site_chatbot_chat` and
`tasks.site_chatbot_lead`, the routes, the owner page's Chats and Leads
views, the `sitebot.lead` event in `events_out`, the clean-up job for old
chats, unit and browser tests, a PR, the deploy and a live test (leave a lead
on the real site, see it on the page and in the notification).

### Phase 3: its look, and making one from anywhere
Features:
- More of the bubble's look and behaviour (P7).
- Make one from the main chat: an Open WebUI tool (`site_chatbot_tool.py`)
  and a `PLATFORM` entry in `app_triage`, so "make a chatbot for my website"
  in the main chat is recommended and can start it.
- A left-menu entry for the owner page (needs Open WebUI's `index.html`
  override, as #367 noted).
- A weekly re-read that tells the owner when the site changed, offering the
  new facts as "Read my site again" does today; it still saves nothing.
- Optional: an agent of the owner's may read the leads, on the owner's side
  only (P1).

Deliverables: the tool installed through Open WebUI's API (not SQL), the
triage entry measured with `scripts/jev_checks_calibrate.py`, the bubble
options with browser tests on a page with hostile CSS, tests, a PR, the
deploy and a live test from the main chat to a working bubble.

## Proposals for Ralph to decide
Each is a recommendation with its reason, not yet decided.

**P1. One agent per chatbot: keep "no agent".** Already decided in #367 and
proposed to stay. A visitor is a stranger; with an agent behind the bubble,
the owner's tools and memory are one clever message away. If the owner wants
an agent involved, it works on the owner's side only, after the fact (phase 3:
an agent may read the leads and draft replies), never in the visitor's turn.
One chatbot per site, up to 10 per person, stays.

**P2. Domain lock: keep the exact match, no wildcards.** The host and its
`www.` twin by default, more added by hand (`shop.mysite.com`). A wildcard
(`*.mysite.com`) would let any subdomain show it, including ones the owner
does not run. Settled in substance; this only asks Ralph to confirm.

**P3. A limit per visitor: 20 answers an hour per chatbot, in phase 1.**
Reason: the corrected section above, today one visitor can spend the whole
day. Count in tasks, keyed by the visitor's address from `CF-Connecting-IP`
(Cloudflare sets it on every request it passes on), falling back to the
first `X-Forwarded-For` hop. Over the limit, the visitor gets a sentence like
the resting one. Caveat: if the server is ever reached without Cloudflare,
the header can be faked, and the daily cap still bounds it. The gateway's
shared bucket is a separate fix that helps every public route, not only
this one.

**P4. A cost cap per owner and for the platform, in phase 1.** Today a
person can have 10 chatbots at up to 1,000 answers each, 10,000 answers a
day. Proposed: 1,000 answers a day across all of a person's chatbots (about
20 cents at worst on GLM flash), and a platform ceiling of 20,000 a day that
stops new answers with the resting message and warns us. Also: the owner's
preview counts against the same 200 today; proposed that it counts on its
own (50 a day), so testing does not use up visitors' answers.

**P5. Saving visitor chats as leads (phase 2).**
- Keep every chat 30 days for the owner to read, then delete it. Reason:
  the owner learns what visitors ask and what the facts miss.
- A lead is only what the visitor typed into the form: name, email or phone,
  and a message, plus a link to their chat. Kept until the owner deletes it.
- The form, not the model, collects contact details. Reason: the model never
  handles a visitor's details and cannot be talked into asking for more.
- A short line under the input: "Your chat is shared with {business}."
  Reason: visitors are told before they type anything personal.
- Never sent into the model's facts or anyone's memory.

**P6. How the owner hears of a lead (phase 2).** On the chatbot page with a
count, plus the `sitebot.lead` event in Events out, plus a post to the
owner's Discord thread where they have one (as `scheduler._deliver_result`
does). Email waits: the platform has no mail sender of its own today, only
the person's own Gmail.

**P7. The bubble's look and behaviour.** Today: bottom right, a chat icon,
one colour, name and first message, the chat kept for the browser tab.
Proposed, phase 3:
- left or right, and a logo in the header (an image address on their site);
- up to 3 suggested questions as buttons under the first message;
- full screen on phones under 480 px wide;
- never opens by itself; at most a small first-message note beside the
  button after 10 seconds, off by default;
- keep the chat for the tab only, as now: nothing outlives the visit on
  the visitor's computer;
- a small "Powered by IO" line: on or off is a product choice for Ralph,
  with no recommendation here.
