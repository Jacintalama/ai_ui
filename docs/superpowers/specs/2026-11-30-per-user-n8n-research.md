# Each person's own n8n: where it runs, who pays, the licence, the memory

2026-11-30. Research note for the ask "help the user build automations
inside their own n8n server by just talking to it" (standup 2026-11-26) and
"it's better practice to have each user have their own server" (meeting
2026-11-24). Nothing here is built yet.

## What blocked it last time

The 2026-11-19 design (`2026-11-19-n8n-uses-aiui-connections-design.md`)
left "a separate n8n server per person" out on purpose: it "needs a decision
on where they run and who pays". That decision is still open, and two facts
below were not known then: the licence wording and the server's real
headroom.

## What works today

A person connects an n8n they already have (Connections: n8n address and
an API key). The chat then builds, changes and switches on workflows in it
(`build-a-workflow` skill), and their workflows can use the apps they
connected in AIUI through the "AIUI" credential (`docs/n8n-aiui-steps.md`).
Nobody is told the word "trigger". This needs no new server and costs us
nothing.

## The licence

n8n's licence (Sustainable Use License,
https://raw.githubusercontent.com/n8n-io/n8n/master/LICENSE.md), under
"Limitations":

> "You may use or modify the software only for your own internal business
> purposes or for non-commercial or personal use."
>
> "You may distribute the software or provide it to others only if you do
> so free of charge for non-commercial purposes."

Starting an n8n for each of our users, as part of the platform, is
providing it to others, so on that wording it is not covered. n8n's page
for putting n8n inside your own product
(https://docs.n8n.io/deploy/host-n8n/deploy-as-an-oem-integration.md) says:

> "OEM deployment of n8n requires a separate commercial agreement with n8n."
> "n8n branding is required as part of an OEM integration."

Contact: license@n8n.io (linked from that page). No price is published.

The same page also says that using n8n as a backend, where the users never
see the n8n editor, "is available on all paid plans, under the standard
license, with no separate agreement needed." That is worth confirming with
n8n, because it fits what was asked: the person talks to the chat and never
opens n8n.

## The memory

n8n's own example sizing, "based on n8n Cloud and … for illustrative
purposes only"
(https://docs.n8n.io/deploy/host-n8n/deploy-as-an-oem-integration/prerequisites.md):

- Memory: "320 MB - 2 GB". "An n8n Cloud instance at idle requires ~100MB."
- CPU: "n8n isn't CPU intensive".
- Database: "512 MB - 4 GB SSD". "n8n recommends that every n8n instance
  have a dedicated database", or a Postgres schema each.

Our server, measured 2026-11-30:

- 3.8 GB of memory, about 1.25 GB available, and 1.6 GB of its 2 GB swap
  already in use.
- 2 CPUs.
- The disk Docker uses is 93% full (2.7 GB free).

So a few idle n8n instances would fit, but a few busy ones would not, and
the disk is the first thing to run out. One n8n per person does not scale
on this server.

## Where it could run, and who pays

| Option | Where it runs | Who pays | Licence |
|---|---|---|---|
| A. Bring your own (today) | n8n Cloud, or their own server | The person. n8n Cloud Starter is 20€/month billed annually for 2,500 runs; Pro is 50€/month for 10,000 (https://n8n.io/pricing/) | Fine: it is their own use |
| B. One n8n per person on our server | Our Hetzner box, a Docker container each | Us | Needs n8n's commercial (OEM) agreement |
| C. One n8n per person on a host we rent | A small server or Hostinger plan each | Us, per person | Same as B |
| D. One n8n of ours, people never see it | One n8n on a paid plan, the chat builds in it | Us, one plan | n8n's page says the standard licence covers this; confirm first |

## Recommendation

1. Keep A as the way it works now. It is built, it is free for us, and the
   licence is not in question.
2. Before building B, C or D, email license@n8n.io with our exact plan:
   "a platform whose users ask a chat to build automations, run in n8n
   that we host, where the users never see the n8n editor", and ask whether
   that is D on a paid plan or needs the OEM agreement.
3. Do not start n8n containers per person on the current server: there is
   about 1.25 GB of memory and 2.7 GB of disk to spare.

## Questions to decide

- Who pays: the person (A), or us (B, C, D)?
- Should people ever see the n8n editor, or only the chat?
- Who emails n8n about the licence?
