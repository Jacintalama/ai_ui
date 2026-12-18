# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# Project: IO Platform

## Architecture
- Docker Compose multi-container platform on Hetzner VPS
- Traffic: Cloudflare → Caddy → API Gateway → Backend services
- Key services: Open WebUI, webhook-handler, MCP proxy, n8n, Grafana/Loki

## Commands

### Tests
Two tiers. Most tests run anywhere; the DB tier only runs inside the container.

```bash
# tasks service (146 test files) — from mcp-servers/tasks/
python -m pytest tests/ -q                       # full suite
python -m pytest tests/test_app_smoke.py -q      # one file
python -m pytest tests/ -q -k "regression"       # one pattern
```

`pytest.ini` sets `asyncio_mode = auto`, so async tests need no decorator.

**Expect ~130 errors locally.** Any test using the `db_session` fixture fails at
setup with `asyncpg.connect(...)` because there is no local Postgres. That is
pre-existing and not your change. Confirm by checking the failures say
`ERROR at setup`. To actually run that tier, run it in the container:

```bash
ssh root@46.224.193.25 "docker exec tasks sh -lc 'cd /app && python -m pytest tests/test_x.py -q'"
```

The container has a real DB, and for gitignore/git tests it has the real
bind-mounted work tree, which makes it a stronger check than local.

Other suites: `webhook-handler/tests/` (110 files), `api-gateway/tests/`.

### DB test safety (read before touching db_session)
`tests/conftest.py` guards against a real incident: `AIUI_TEST_DB=1` once
**wiped 9 production projects and all chat history**. Destructive DB tests
require BOTH `AIUI_TEST_DB=1` and a `DATABASE_URL` containing `test`. Never
point them at the prod `openwebui` DB. Only delete rows you created, matched by
unique slug/id.

## App Builder pipeline (the part that spans many files)

A build request becomes a `tasks.items` row, which spawns the Claude Code CLI as
a subprocess. The interesting logic is what happens **after** the agent finishes,
in `routes_execution.py::_run_execution`, in this order:

1. **Regression baseline** (enhances only) — `app_regression.capture_baseline`
   smokes the app and records HEAD *before* the agent runs.
2. Agent runs → `parse_outcome(full_output)`.
3. **AutoFix** — `app_smoke.smoke_app` drives headless Playwright and captures
   `pageerror`, `console.error`, `requestfailed` and main-response status; on
   errors it runs narrow fix passes (max `AUTOFIX_MAX_PASSES`) and re-smokes.
   It is NOT merely a "does the page load" check.
4. **Docs sweep** — `app_docs.sweep_app_docs` writes the README if the agent didn't.
5. **Commit sweep** — `app_git.sweep_app_commit` commits `apps/<slug>/` if the
   agent didn't.
6. **Regression guard** — if the app was clean before and is broken now, roll
   back via `rollback_app_core`.

Every step after the agent **fails open**: a build must never fail because a
post-processing step failed.

### Slug resolution (subtle, has caused silent breakage twice)
Steps 3-6 are all gated on `slug`. Deriving it only from the agent's completion
text silently skips all four on enhances, because the agent rarely repeats the
`apps/<slug>/` path on a tweak. Use `app_regression.effective_slug(extracted,
task_slug)` — prefer what the agent named, fall back to what the task knows.
The `built_app_slug` DB write must keep using the **extracted** value only, or
its anti-clobber guard is defeated.

### Where apps live and how they are served
- Source: `apps/<slug>/` inside this repo, bind-mounted to `/workspace/ai_ui`.
- Publishing inserts a `tasks.published_apps` row; it moves no files. No row → 404.
- Served from disk by `main.py::serve_published_app` via three routes: apex
  `/apps/<slug>/`, wildcard subdomain, and custom domain (on-demand TLS).
- Supabase URL + anon key are **injected at request time** (`_supabase_inject_for`),
  so they are NOT in the app's files. Anything that exports an app must supply them.
- Version history is `git log -- apps/<slug>/` against **this monorepo**. There
  are no per-app repos.

### Testing seams
Post-processing modules expose module-level seams (`_smoke_app`, `_run_git`,
`_rollback`, `_sweep_app_commit`) so tests monkeypatch them instead of running a
browser or git. Follow that pattern; see `tests/test_autofix_loop.py`.

Driving `_run_execution` itself needs the DB tier, so its wiring is not unit
tested. **Verify wiring end to end on the server** — a real build or enhance —
because `python -c "import routes_execution"` will not catch a NameError inside
a function body.

## Deploying to Hetzner (read before any deploy)
- **Target:** `root@46.224.193.25`, path `/root/proxy-server/`, compose file `docker-compose.unified.yml`.
- **No git on the server** — code is pushed via rsync/scp, then rebuilt with docker compose. Never `git pull` on the server.
- **Prerequisite:** the deploying machine needs SSH access to the server (its key must be authorized). If `ssh root@46.224.193.25` fails, stop — fix access first; don't improvise.
- **Commit first.** The deploy script refuses a dirty working tree.
- **CRLF:** this repo checks out CRLF on Windows. After any `scp`, run
  `sed -i 's/\r$//'` on the server, or a compose value becomes `true\r` and
  silently reads as false.

### Local first
Try every change in the local Docker stack before it goes to the server
(`docs/LOCAL_DEV.md`). It runs on a fake model, so it costs nothing.
1. Change the code.
2. Run the unit and browser tests.
3. `bash scripts/dev_up.sh up`, then check the change in a browser at
   `http://localhost:8090`. When agents are involved, run
   `python scripts/dev_e2e.py`.
4. Only then deploy, with the hash-checked method below.
5. In the deploy notes, say what was checked locally.

The local stack has no bots, no MCP servers, no video and no n8n. A change to
one of those still needs its own check on the server.

### Backend services (tasks, api-gateway, MCP servers, Caddy, compose)
Use the orchestrator script — it diffs against the last-deployed SHA, rsyncs only changed files, rebuilds only affected services, and smoke-tests `/healthz` (and will NOT record success if the smoke fails):
```bash
ORCH_HOST=46.224.193.25 ./scripts/deploy_orchestrator.sh
```
It watches `mcp-servers/`, `mcp-proxy/`, `api-gateway/`, `openwebui-overrides/whisper/`, `Caddyfile`, `docker-compose.unified.yml`, and `scripts/`.

It needs `rsync`, which is absent from Git Bash on Windows. Fallback: one `scp`
per changed file, rebuild the service, then update `.deploy-state` by hand.
`.deploy-state` is **JSON** (`{"sha": ..., "deployed_at": ..., "deployed_by": ...}`)
and the script parses `['sha']`; writing a bare SHA breaks the next deploy.

Note `.gitignore` and `webhook-handler/` are NOT in the watched list, so changes
to them need a manual `scp` even when the script runs.

### Deploys run from GitHub now (2026-11)
Every push to the fork's `main` runs `.github/workflows/deploy.yml`: the
unit and browser tests, then this same orchestrator on the server, then the
healthz smoke. Merging a PR is deploying it. Three things learned the hard way:

- **A red test on main stops every deploy after it.** On 2026-11-04 one stale
  assertion from #110 held #110 to #113 back until #112 fixed the test.
- **After a manual deploy, stamp `.deploy-state` with the FULL sha, as JSON.**
  The job's server-edit sweep compares against it; a stale or short sha made
  it refuse to deploy (2026-11-03).
- **"ERROR: no .deploy-state on server" can mean SSH failed.** On 2026-11-04
  15:05 to 15:32 UTC nothing from GitHub or the office reached the server
  (port 22, 443 and ping all timed out from outside Cloudflare) while
  internet scanners still did; the file was there all along. `ssh` the box
  before believing the message, then re-run the job.

### Discord bot (webhook-handler) — NOT covered by the script
The orchestrator script does **not** deploy `webhook-handler/`. Deploy it manually, one `scp` per changed file (`scp -r` silently skips files — never use it), then rebuild:
```bash
scp webhook-handler/<changed-file> root@46.224.193.25:/root/proxy-server/webhook-handler/<changed-file>
ssh root@46.224.193.25 "cd /root/proxy-server && docker compose -f docker-compose.unified.yml up -d --build webhook-handler"
```

### Server realities that are not in git
- **Docker's data-root is on the attached volume** (`/mnt/HC_Volume_106271703/docker`,
  moved 2026-07-20). A systemd drop-in makes docker require that mount, so it
  refuses to start rather than come up on an empty data-root.
- **Prod Caddy is the COMPOSE CONTAINER, so the repo `Caddyfile` IS live.**
  This note said the opposite until 2026-08-12. Verify before trusting either
  claim — it inverted once and cost a wrong security conclusion:
  ```
  systemctl is-active caddy   -> inactive
  ss -lntp | grep :443        -> docker-proxy
  docker ps --filter name=caddy -> Up (healthy)
  ```
  `/etc/caddy/Caddyfile` still exists and still contains routes, which is what
  made the old note look right — but the service reading it is not running, so
  editing it changes nothing. Editing the repo `Caddyfile` does.
- The server's git tree diverges from `main` and makes its own snapshot commits.
  Teammates edit files directly on the box, so **hash-sweep server vs repo
  (CRLF-normalized) before any repo-wins deploy** or you will silently revert
  their work.
- **Unpack a tar on the server with `--no-same-owner`.** A tar made in Git Bash
  records uid 197609, and root unpacking it keeps that owner. Once it landed on
  `/root/proxy-server` itself, git refused every command there as "dubious
  ownership", and the fail-open commit sweep lost all app version history from
  2026-08-20 to 2026-09-30 without an error anyone saw. `_run_git` now passes
  `safe.directory`, but git over ssh on the host still needs root ownership:
  `stat -c %u /root/proxy-server` must print `0`.
- Stopping Docker rewrites iptables and **resets SSH sessions**. Run migrations
  detached (`systemd-run --unit=NAME --collect /root/script.sh`), never
  interactively.

### Open WebUI tools (open-webui-functions/)
Files there are Open WebUI "Tools" and "Pipes", installed by pasting them into
Workspace → Tools in the Open WebUI admin, not by deploy. `agent_builder_tool.py`
(2026-10-22) lets any chat model create agents for the signed-in person
through `/agents/make` and `/agents/roster`; it sends only `X-User-Email`, like
`schedules_tool.py`, and the service scopes every call to that email.
On "yes" the model usually asks for the preview again and confirms with the
new code, so a repeat preview of the same brief must be the same proposal:
`routes_agents._BRIEF_SKILLS` keeps Jev's skill ranking for ten minutes
(2026-11-27; asking afresh changed the skills and looped previews forever).

**A pipe runs from its `public.function` row, and the file beside it on the
server goes stale without a word.** Measured 2026-10-29: the live
`auto_router` row matched `main` byte for byte, while
`/root/proxy-server/open-webui-functions/auto_router_pipe.py` matched commit
`3adaf8a3f` from 2026-09-16, four commits and six weeks behind. Nothing is
wrong with that, the file is only a reference copy and
`open-webui-functions/` is not in the orchestrator's watch list, but it is a
loaded gun: writing that file to the row would silently revert six weeks of
pipe work. **Update the row from the repo, never from the server's copy, and
check `md5(content)` against the repo file afterwards.** The row takes effect
with no restart.

**For a TOOL, update the row through Open WebUI's API, never by SQL on
`content` (2026-11-04).** A model is shown only the row's `specs`, which
Open WebUI builds from the code on create and update. Writing `content` by
SQL ran the new code but left `specs` naming the old methods, so
`suggest_skills` existed, matched `main` by md5, and no model could see it;
the main chat answered "which skills should I use?" from memory. Use
`scripts/insert_<tool>_tool.py` or `/api/v1/tools/id/<id>/update`, and pass
the row's current `access_grants` back, because the update replaces them.
Check afterwards that every method in the code appears in `specs`. Do not
import `open_webui` inside the running container to build specs by hand: on
2026-11-04 that pushed the container over its memory limit and restarted it.

### Connecting a Google account (2026-10-29)
**A connect is started by the server, never by a URL that names an account.**
The browser goes to `/<service>/auth/google/link`, the api-gateway
authenticates the session (bearer token, or the Open WebUI `token` cookie on a
plain navigation) and injects `X-User-Email` after stripping whatever the
client sent, and the service signs that address into the OAuth `state`
(`oauth_state.sign_state`). The callback accepts **only** a state it can
verify.

It used to take the account from a `user_email` query parameter and put it in
an unsigned state, in all three services, and `calendar` verified nothing at
all. Anyone who knew a platform user's address could therefore bind their own
Google account to it; `save_token` does `ON CONFLICT DO UPDATE`, so an
existing connection was replaced, not skipped, and the panel still read
"Connected". If you add a fourth connector, copy this shape, not the old one.

Two consequences worth knowing:
- `OAUTH_STATE_SECRET` must be set for the service, or it can neither sign nor
  verify and **every connect fails closed**. It is in compose for gmail,
  gdrive, calendar and webhook-handler, and all four share one value.
- `oauth_state.py` has **four identical copies** (those same four). Keep them
  in sync; there is no shared package because each service is its own build
  context.

**A one-click sign-in in tasks finishes only in the browser that started it
(2026-12-01, `connect_lock.py`).** The state names the person; on its own
it let anybody start a sign-in on their own account, send the approval link,
and have whoever approved it attach THEIR vendor account (login CSRF).
Every start (`/connections/<id>/oauth/start`, `/own-mcp/oauth/start`) sets
an HttpOnly, Secure, SameSite=Lax cookie named for the state; every return
(`/connect/<id>/callback`, the Trello token post, `/connect/own-mcp/callback`)
refuses without it, after spending the state. `CONNECT_LOCK=0` turns it off;
the test suite runs with it off (conftest) and `tests/test_connect_lock.py`
turns it on. The three Google connects have the same lock since 2026-12-02:
`connect_lock.py` is an identical copy in gmail, gdrive and calendar (a
gmail test checks they match), `/auth/google/link` and `/auth/google/start`
set the cookie, and `/auth/google/callback` saves nothing without it; their
suites run with it off and `test_signed_connect_state.py` turns it on. Not
covered: a Discord or Slack start link that is forwarded is opened, and so
armed, in the other person's browser.

A token row is keyed by the account's **email**, never an Open WebUI user id.
Migration 063 enforces that with a `CHECK` on `gmail_tokens`, `gdrive_tokens`
and `calendar_tokens`, and `mcp-servers/gmail/account_identity.py` resolves an
id to its address at the boundary.

### Your own MCP server (2026-11-27)
A person adds an MCP server they run (or a vendor hosts) in Connections:
name, https address, optional bearer token. Its tools become
`own-<slug>_<tool>` for THAT person only, in the main chat, agents, cron and
Discord. Design `docs/superpowers/specs/2026-11-26-own-mcp-servers-design.md`.

- **tasks owns it**: `own_mcp.py` (pure rules), `own_mcp_client.py`
  (Streamable HTTP, sessions per (email, server), 2 MB and one-deadline
  caps), `own_mcp_store.py` (`tasks.own_mcp_servers`, migration 075, address
  AND token encrypted together, the card shows the host only),
  `routes_own_mcp.py` under `/own-mcp`, NOT `/connections` (whose
  `/{provider_id}` routes would swallow it).
- **mcp-proxy adds them per caller** (`own_tools.py`) on the three `/meta/*`
  routes, after `require_identified`, and NEVER into `TOOLS_CACHE`. Someone
  else's own tool reads exactly like a missing one. It asks tasks
  `/own-mcp/tools` and `/own-mcp/call`, which need `X-Internal-Secret`;
  that is why mcp-proxy has `INTERNAL_CALLBACK_SECRET` in compose.
  `OWN_MCP=0` turns it off.
- **Asks first**: a read only when the server says `readOnlyHint` AND the
  name is not a write (`agent_tools.is_write_call`, bare name or inside
  `call_tool`, judged by `own_mcp.read_only(email, name)`, unknown = write).
  The tasks loop sends the secret on its `/meta/*` calls; a model calling
  the proxy straight from Open WebUI cannot ask, so it gets "Switch to Auto
  (Free)" for anything but a read.
- **Addresses**: https only, `host_guard.problem` before every request, no
  redirects. Server error text has the token, address, path and host removed.
- **Jev** sees "and their own servers: X (tools...)" in the gateway note for
  people with servers only (`routes_agent_turn._own_notes`, 60 s cache).
  Measured live: needing it 0.84 to 0.94 with the note, 0.36 to 0.60 without,
  at the 0.75 cut; everything else unchanged.
- The main chat follows the person's account approval setting, so on "Full
  access" an own write runs there without asking. That is the setting, not a
  gap; an agent on Ask asks.
- **Sign in (2026-11-30)**: a server that answers 401 with OAuth metadata
  (Notion's hosted `https://mcp.notion.com/mcp` first) gets **Sign in**
  instead of a token. `own_mcp_oauth.py` does discovery, registration (ONE
  per authorization server, shared, `tasks.own_mcp_clients`, migration 076),
  PKCE and the exchanges; every learned address passes `host_guard` first.
  The callback is public at `/connect/own-mcp/callback`, included BEFORE the
  connections public router; the person comes ONLY from the state.
  `own_mcp_login.py` sits between every caller and the client: refresh
  before expiry and once on a 401, a rotated refresh token saved before the
  call goes on, one lock per server; `invalid_grant` sets `login_ok=false`
  (its own flag: a good tools/list must not revive an ended login).
- **Settings has an MCP Servers tab (2026-12-01)**: `integrations-ui.js`
  adds it to Open WebUI's Settings dialog (Personal, under "Tools",
  `aiuiAddMcpTab`), drawing the same cards and form as Connections
  (`createIntegrationsModal({only: 'own-mcp', mount})`). Not Open WebUI's
  own screen: in 0.12.0 only an admin can add an MCP server there, and its
  user screen (direct tool servers) hides the MCP type and OAuth and runs
  in the browser for ordinary models only. Research:
  `docs/superpowers/specs/2026-12-01-openwebui-mcp-for-users-research.md`.
- **Notion**: with no `NOTION_CLIENT_ID`, the Notion card's one-click and
  the chat's Connect Notion open this sign-in, and `/api/tasks/connections`
  reports Notion `connected`, `via: "mcp"`. Only TRIAGE counts it as Notion;
  `routes_agents._connected_providers` does not (the built read-only Notion
  tools still need their token). Disconnect removes the sign-in too.
  `OWN_MCP_OAUTH=0` hides the sign-in; rows already signed in keep working.

### The main chat (2026-10-26)
Everyone lands on **Auto (Free)** (`auto_router_pipe.py`, id `auto_router.auto`,
set as `DEFAULT_MODELS` in compose; an admin's later choice in Admin Settings →
Models wins). Every message goes to `POST /agents/chat` first (`route_only`):
a named, pinned, subject-owning or skill-owning agent answers ("run the weekly
review" goes to the one agent given `weekly-review`, `agent_routing.skill_owner`),
then **Jev** (`agent_decider`,
needs `TYPESAFE_API_KEY`) is asked whether one agent should take it and that
agent answers if its reply holds up (`agent_jev.reply_answers`); otherwise the
free model answers. No key means no Jev and the chat behaves as before.
On Auto, Jev's two questions ("is this one agent's", "which tools would the
assistant need") are asked side by side (`_jev_decision` and `_tool_pick`,
2026-10-28), and **an ordinary question goes straight to the free model**: the
assistant (`main_assistant`) runs only when Jev picked at least one tool. Jev
sure of none, or Jev unavailable, both mean no assistant turn, no brief, no
graph read; an agent named by the person still has everything.
Agents carry the office robot as their profile picture (`agent_avatar.py`,
set on create and backfilled on the agents page's seed call,
`routes_agents.refresh_agents`), so an agent mentioned with `@` in the main chat answers with its own
face; a reply Auto routed to an agent opens with the small robot and the name
(`rendered_web` and `faces` on `/agents/chat`).

**A hardcoded free model id lasts about six weeks (2026-10-29).** Of the six
ids `auto_router_pipe.py` shipped with on 2026-09-10, FOUR had been withdrawn
by 2026-10-29, `MODEL_GENERAL` among them. `_keep_available` only ever
shrinks the candidate list, so a general or a maths question was left with one
candidate, and that one answered 429 on three probes of three: the chat was
not giving weaker answers, it was giving none. `_top_up` now refills the list
from the catalogue (free chat ids only, capped at `MAX_CANDIDATES`), so a
round of withdrawals can never leave nothing to try. **Probe an id three
times before trusting it**: `liquid/lfm-2.5-2.6b` passed one arithmetic probe
in September, was kept on that basis, and was the dead end in October.
Re-measure the pool when Auto starts saying every free model is busy.

**The chat says what it is doing, and its runs can be counted (2026-10-29).**
`POST /agents/chat/stream` is the same work as `/agents/chat` with each
progress line sent as it happens (`agent_progress.say`, SSE via
`sse_starlette`, the pipe falls back to the one-shot POST on a 404 so the row
and the container can be updated in either order). A line is only ever sent
when it is true of THAT message: who is answering, because an agent was named
or Jev picked one, and what is being read, because Jev picked a tool. An
ordinary question says nothing, which is why the old blanket "Choosing who
answers..." was removed. The final line is composed by the SERVICE and
returned as `status` on the reply, because only the service knows whether a
real agent spoke, the assistant read something, or neither.

**It does not stream the answer, on purpose.** `agent_jev.reply_answers` can
decide an agent's reply did not answer and discard it, and `_assistant_failed`
does the same for the assistant; text that may be thrown away must not already
be on the person's screen. The plain free-model path, the fast one, has always
streamed.

Main chat runs now record `source` as `chat` (`agent_activity.main_chat()`,
marked at the route because all three callers of `/agents/chat` are main chat
pipes; the panel is `/tasks/agents/chat` and the bots are `/agents/turn`).
Before this they were written as `channel`, the same value Discord uses, so
the busiest surface on the platform was the only one with no latency, failure
rate or cost anywhere in the database. `_source_for` holds the precedence and
is a pure function so it can be tested without a turn.

**Two things the chat could not hear (2026-10-29).** A turn with a file
attached arrives as a LIST of parts, and `agent_routing.last_user_text` read
`""` from every one of them, so naming an agent in a message with a
screenshot reached nobody, Jev was never asked and no tool was picked. It
joins the text parts now, and `routes_agent_turn._last_user_text` delegates
to it rather than keeping a second copy of the same blind spot. Separately,
Jev was gated behind a four-word floor meant for greetings, which also
swallowed "check my inbox", "any new email" and "read my emails". The gate is
`is_small_talk` now: a message is a greeting because of its words, not its
length.

**`@Ada` runs our loop (2026-10-27).** Every agent's `base_model_id` is the IO
pipe (`io.io`) and its language model is `meta.llm` (`agent_llm.py`: `llm_of`,
`on_pipe`, `base_model`). Open WebUI sends an `@`-mentioned agent's message to
the pipe with the agent in `__metadata__["model"]`; the pipe posts
`agent_id` to `/agents/chat`, which runs that agent and nobody else, with the
brief, skills, memory and access level. The runner posts `meta.llm` directly
with the instructions in front and **never the agent id** (that is the loop
behind `CALLBACK_MODEL_IDS`); an agent on a pipe with no `meta.llm` is still
refused. The same seed call moves older agents over, keeping the model they
had. The agents page and the office form pick `meta.llm` and always write
`io.io` as the base. The IO pipe must be installed and enabled in Open WebUI,
or a mentioned agent answers "Model not found".

**Agents see a picture (2026-10-29, checked live 2026-11-05).** A picture
attached on the Agents page or in the office goes to the agent itself for
the round that answers it (`agent_attach.with_pictures`, held in memory,
never stored); later turns read its description. A model that cannot see
(the free fallback glm-4.7-flash) gets the words instead. Live check: a red
square sent to Ada on glm-5.3-flash came back "Red" for $0.00012.

**Skills from what a person has connected (2026-11-04).** `skill_fit.py`
decides which apps a skill needs (gmail, calendar, gdrive from
`allowed-tools`; a task tracker for the ten tracker skills) and which of
those this person lacks (`routes_agents._connected_providers`). It drives
the `/agents/make` preview, `GET /agents/skills/suggest` (the Skills tool's
`suggest_skills`, picked by Jev from `TOOL_NOTES["skills"]`),
`GET /agents/skills/needs` (the notice above the Agents page message box),
and the Connect buttons. **The main chat's Connect button does not depend on
the model**: the model dropped the link once ("There's a Connect button
above") and `routes_agent_turn._with_connect_links` now puts it back under a
skills answer that talks about connecting an app the person lacks. Live test:
`test_asking_which_skills_to_use_shows_a_connect_button`.

**The triage agent (2026-11-12).** Lukas: Jev should see every integration,
connected or not, and recommend the right one ("I want to save my leads" →
Airtable; "keep every version of my site" → GitHub; "automation workflow" →
n8n vs Zapier with pros and cons). On Auto a third Jev question runs beside
the other two: `agent_jev.pick_apps`, one yes/no per app in
`app_triage.APPS`, purpose `app_pick`, cut 0.90 measured with
`scripts/jev_checks_calibrate.py apps 2`. When it names an app the person has
not connected, the assistant answers even with no tool, with
`app_triage.brief` in front of it, and `app_triage.with_buttons` adds the
Connect buttons under the answer. Two rules worth knowing:
- **Every `can` line rests on real tools** (`App.tools`), checked by
  `tests/test_triage_recommends_apps.py`. As of 2026-11-18: Notion is
  read-only; Airtable writes rows and tables but makes no base and changes
  no column type; n8n builds and changes workflows (#244) but cannot undo a
  delete; GitHub cannot create a repo; Zapier only starts an existing Zap.
  `cannot` says each. If you add a write tool, update the catalogue.
- **The answer never narrates the button (2026-11-18)**: the model read our
  instruction back twice ("A button is added below.", then "The page shows a
  Connect button under this answer"), so the brief no longer describes the
  button at all, only "do not write a link, and do not mention a button", and
  `app_triage._drop_button_talk` removes a sentence pairing "button" with
  `_NARRATES`. "Press the Connect button below" stays.
- **Deploying is not contradicted by the Vercel account (2026-11-18)**: with
  Publish or Deploy to Vercel picked, the Vercel ACCOUNT entry keeps its
  Connect button (the deploy reads that same credential, PR #235) but not its
  "cannot deploy" limit, which live sat under "choose Deploy to your Vercel
  account" (`app_triage.DEPLOYS_WITH`).
- **A timer job is the platform's**: with `schedules` picked, or the words
  saying a repeating time ("each morning", `app_triage.on_a_timer`,
  2026-11-30), n8n and Zapier are dropped unless named ("every 8am read my
  email" is schedules + Gmail), and Cron Jobs is recommended in their place.
- **The assistant is told what is connected (2026-11-30)**: a turn with the
  shared tool server, Automations, Skills or a triage brief gets
  `app_triage.connected_line` from a strict read. Without it a follow-up
  said "your n8n is connected" from the tools it could see.
- **Only an app NOT connected changes anything**, and it is offered once per
  conversation (`app_triage.already_offered`): with context, "thanks!" after
  a recommendation scored the same app 0.94.
- **The platform's own Publish and Deploy to Vercel are in it too
  (2026-11-13)**, `app_triage.PLATFORM`, asked in the same Jev call after the
  apps but cut on their own (`platform_pick`, 0.60; asked as "the part to use or open", how/where questions counting): they score lower than
  apps, and the apps' 0.90 missed every deploy question. Only for apps built in
  the App Builder; recommended as the straightforward way, the how-to line is
  the service's, and outside hosts are ruled out in the brief. Vercel is its
  own entry because "deploy it to Vercel" did not reach Publish. Under the
  answer goes a **Publish in App Builder** button (2026-11-16):
  `[...](#aiui-open:app-builder)`, which `integrations-ui.js` turns into a
  button that opens the App Builder pane through `window.aiuiOpenPane`
  (`task-panel.js`), a tab where there is no shell. Only places in
  `app_triage.OPEN_PLACES`, and the page keeps the same list.
- **The rest of the platform too (2026-11-17)**: App Builder, Cron Jobs, AI
  Agents, Automations, Video Generation and Channels are `PLATFORM` entries
  with their own button (`Platform.opens`), and `Platform.rule` holds an
  entry's own "do not suggest X" line. Re-measured `platform_pick` with all
  of them: AI Agents first scored 0.88 on "put a meeting on my calendar"
  and 0.67 on a poem, App Builder 0.82 on "a contact form on my site"; the
  notes now say what each is NOT, and nothing is wrong from 0.60 up.
- **Connect, then carry on (2026-11-17)**: after a Connect click from a
  reply, `integrations-ui.js` ("Connect, then carry on") waits for the
  callback's message (only from the window that button opened) or a 3 s
  poll, confirms with `/api/tasks/connections` (Google: each app's status
  route), then sends "I've connected X. Please go ahead with what I asked."
  The tool pick reads the turns before it, so the request is answered with
  the app. Sent only when nothing moved on (same chat, still the last
  reply, nothing sent since, empty box), else a Continue button. Every app
  with `oauth: true` now opens its own login from the chat, not the panel;
  "Connect a task tracker" is `#aiui-connect:tracker` and opens the panel.
- **Skills (2026-11-13)**: `agent_jev.pick_skills_for_message`, a fourth
  question, 0.90, BUILT-IN skills only (the cut was measured on them),
  timeboxed. A picked skill runs the assistant with the `skills` tool and the
  skill's own tools the person has, pinned for the follow-up.
- **Facts said to the free model are remembered (2026-11-13)**:
  `_remember_free_turn` -> `agent_memory.schedule_stated_facts` on the
  route_only path: facts the PERSON states, only on a sure yes from Jev, its
  own 90 s slot, no notes, switch `MAIN_CHAT_REMEMBER=0`. They reach
  `public.memory`, which the knowledge graph filter puts in front of every
  chat. Before, only agent and assistant turns were reflected on.
`MAIN_CHAT_TRIAGE=0` switches it off. Design:
`docs/plans/2026-11-12-triage-agent-design.md`,
`docs/plans/2026-11-13-triage-sees-more-design.md`.

**Save as your skill (2026-11-26).** A turn that made something (n8n
`create_workflow`/`activate_workflow` with `"ok": true`, `create_automation`
"Made the automation"; `skill_offer.counts`) gets the link under its last
reply; the service adds it and strips any copy a model wrote. Only the latest
reply's button sends. The click sends `skill_offer.ASK`, which forces the
`skills` tool; nothing is saved until the person says yes to the draft. Gap:
on the free-model path the pipe streams itself, so a copied link stays.

### Creations (2026-12-08)
Presentations, pages and small tools made in the main chat (`creations.py`,
`creation_page.py`, `routes_creations.py`, migration 083, the `creations`
Open WebUI tool). Made in the background by one model call; the reply carries
`[aiui-artifact]: #creation/<uuid>.<version>` and `static/creations.html` shows
it, in the reply and in the left menu. **What is made is code a model wrote:
its frame is `sandbox="allow-scripts"` and must never get `allow-same-origin`**,
and `creation_page.wrap` puts a policy in front that loads and sends nothing.
A doc, sheet and whiteboard are content only, shown in our own editors
(`creation_kit/`); what is typed is kept in `data` under `aiui-edit:<version>`
and `page.with_edits` puts it into the next change.
Design: `docs/superpowers/specs/2026-12-08-creations-design.md` and
`2026-12-08-creations-gallery-design.md`.

### Website chatbots (2026-12-15)
A chatbot on a person's own site, answering only from facts read off that
site (`site_chatbot.py`, `site_reader.py`, `routes_site_chatbot.py`, the
bubble `static/sitebot.js`, the owner page `static/site-chatbots.html`,
migrations 085 and 086). **A visitor is a stranger**: one model call, no
`tool_ids`, no agent, nothing of the owner's; the embed answers only when the
browser's Origin is one of the chatbot's domains; 200 answers a day.
Phase 2 (`site_leads.py`, design
`docs/superpowers/specs/2026-12-15-website-chatbot-leads-design.md`) keeps
visitors' chats 30 days and takes leads through a form in the bubble. **The
form, never the model, takes contact details**: the model only marks a reply
`[unsure]` or `[contact]` (cut before anyone sees it) to offer the form.
Every owner query joins `site_chatbot` on `user_email`; a lead's Discord line
carries no details (a thread can be read by others), the `sitebot.lead` event
does (the hook is the owner's own URL). A lead stays until the owner deletes
it; `sweep_loop` deletes chats past 30 days hourly.
To try one as a visitor, `scripts/sitebot_test_site.py` serves a made-up
bakery at `http://bakery.localhost:8765` with the real bubble on every page
(`serve`), or asks questions in a browser and prints the answers (`check`).
A domain must look like `name.tld`, so plain `localhost` is refused; add
`bakery.localhost` to the chatbot's sites first. The Advanced tab of Edit
agent is the owner's one place for it (2026-12-18): what it knows, the
code and actions, with chats and webhooks under More; an agent becomes
one with the Website chatbot switch there. A Preview tab beside it, always
shown on Edit, mounts the visitor's own bubble (`IOSiteBot.mount`, inline)
on the owner's preview routes, so nothing is kept or sent on, with Look and
limits beside it. Not on the agent card or the office card (owner: "edit
agent only").
Every visitor message, reply and lead is also a row of one sheet in
Creations, "Chats with <agent>" (`site_sheet.py`, `site_chatbot.sheet_id`,
migration 094), kept until the owner deletes it; the 30-day sweep does not
touch it. A full sheet (1000 rows) is left and the next one starts.

### Automation: run an agent from outside (2026-10-27)
`POST /api/tasks/agents/run` with `Authorization: Bearer iok_...` runs one of
the key owner's agents on a message and returns the answer
(`routes_automation.py`, keys in `automation_keys.py`, table
`tasks.automation_key`, migration 059). Keys are made and revoked on the
Agents page under **Automation**, shown once, stored as a hash. The run is
the same `_run_turn` Discord uses, on `SURFACE_AUTOMATION`: only an agent set
to `all` acts, there is nobody to ask. `callback_url` returns at once and
POSTs the result later; private and local hosts are refused (resolved, not
pattern matched). Two runs at a time per process (`AUTOMATION_CONCURRENCY`).
The n8n side is in `docs/n8n-run-agent.md` and `docs/n8n/run-agent.workflow.json`.

**n8n uses AIUI connections (2026-11-19).** `POST /api/tasks/tools/run`
(`routes_tool_run.py`) runs ONE catalogue tool through `mytools._call` with
the key owner's connection, so the vendor credential never leaves AIUI.
Keys have scopes (migration 070): Agents-page keys are `{agents}` and
`email_for` requires it; `link_aiui` (an n8n tool, `aiui_link.link`, a
`Tool.act`) makes a `{tools}` key and saves it in the person's n8n as the
credential "AIUI". A read always runs; a write only when its `app.tool` is
in the key's `allowed_writes`, which `aiui_link.approve_steps` fills after
a create/update_workflow the person approved (in the chat, or an agent on
"all" building it); n8n's own tools and `link_aiui` never run from a key.
Steps are `n8n_nodes.NODES["aiuiTool"]`; an expression body counts only
with `app` and `tool` written out. The AIUI credential is a plain header
credential n8n sends wherever its node points, so `_call` refuses a
build that puts it (by name or by the remembered id) on any node but an
httpRequest to exactly `RUN_URL`. Path values are percent-encoded and a
`..` segment refused in `_call` (GitHub's `path` keeps its `/`).
Google: Drive, Gmail, Calendar reads only. See `docs/n8n-aiui-steps.md`.

**Automations (2026-10-27)** are rules a person sets up in the platform:
when this happens, this agent does this, the answer goes there
(`automations.py` the row, `automation_runner.py` the firing,
`routes_automations.py` the routes, tables `tasks.automation` and
`tasks.automation_run`, migration 060). The first trigger is a webhook:
`POST /api/tasks/hooks/<hk_token>`, public, the token is the secret;
`?wait=1` waits for the answer. The body is handed to the agent as data under
a line saying so (`automations.message_for`). Delivery: `chat` appends to the
agent's private office conversation, `discord` posts to the person's
schedules thread through `scheduler._deliver_result`, `none` only replies.
**An email can start one (2026-10-29).** `TRIGGER_EMAIL` alongside the
webhook. The rule stores a Gmail search (`automation.trigger_query`,
migration 064) and `email_poller.py` wakes once a minute, asks mcp-gmail as
the rule's owner for mail matching it since the rule last looked, and calls
the same `automation_runner.fire`. Matching is Gmail's job, not ours.
`email_trigger.py` holds every decision and does no I/O, so it is all
testable; the poller only talks. Four things that must stay true:

- **A new rule starts at its creation time, never at zero.** Otherwise it
  fires on the whole mailbox's history, one agent turn per message.
- **The query carries a 120s overlap** because Gmail's `after:` is inclusive
  and uses its clock, so `seen_ids` on the cursor drops the duplicates. The
  overlap is deliberate: losing an email is worse than asking twice.
- **Five messages per rule per tick**, oldest first, and the cursor still
  advances past the rest. A flood must not become fifty turns.
- **A timestamp comes from Gmail's `internalDate`**, never the `Date`
  header, which the sender writes and is routinely wrong or absent.

A failed look does NOT move the cursor (nothing was read, so nothing was
handled), but `checked_at` still moves, so a rule that has quietly stopped
looking is distinguishable from one nobody has emailed. This stands on PR
#49 and #50: before them a token row could be keyed by a user id no read
would match, or belong to somebody else's Google account.

Same surface and semaphore as the key route. Made and managed on the Agents
page under **Automation**, or from the main chat through
`open-webui-functions/automations_tool.py` (installed by pasting, Jev picks it
through `agent_jev.TOOL_NOTES["automations"]`, the writes ask first); twenty
per person. See `docs/automations.md`.

### Approvals from anywhere (2026-10-28)
A question an agent on Ask stops to ask is a row (`agent_approvals.py`,
`tasks.approval`, migration 061) with an id, a day's expiry, and the held
calls and conversation. `routes_approvals.decide` is the one place an answer
lands, from the Agents page (`/api/tasks/approvals/{id}/decide`) or a bare
yes/no in the main chat with nothing held in that chat
(`routes_agent_turn._answer_waiting`): it settles the row first (so two
answers cannot both run the call), resumes through `_resume_turn`, and
delivers to the automation's delivery or the agent's office conversation. A
question born in the main chat gets a row too, with the chat's BotState key
as `origin_ref`, and the chat's own yes settles it. Standing rules
(`tasks.approval_rule`, `agent_approvals.rule_decision`, deny wins) answer
inside the tool loop (`agent_runner._standing_rules`) before a call is held.
An automation's agent on Ask now asks (`SURFACE_AUTOMATION` → `MODE_ASK`) and
the run records `waiting`. See `docs/automations.md`.

### Events out (2026-10-28)
`events_out.emit(email, event, data)` is fire-and-forget: a background task
POSTs a signed JSON envelope to every enabled hook of that person that wants
the event (`tasks.event_hook`, migration 062; `X-IO-Signature` is
`sha256=` HMAC of the body under the hook's secret; three tries on a 5xx).
Events: `build.finished` (end of `routes_execution._run_execution`),
`schedule.finished` (`scheduler._finalize_run`), `automation.finished`
(`automation_runner.fire`), `approval.requested` / `approval.decided`
(`routes_approvals`), `minutes.taken` (`routes_agent_chat._minutes_events`).
Hooks are made under **Events out** on the Automation panel
(`routes_events.py`, URL checked with `callback_problem`). Nothing on the way
out can reach the thing that happened. See `docs/automations.md`.

### Hard rules
- **NEVER deploy your local `mcp-servers/tasks/templates.py`.** The server's copy is ahead (more App Builder templates). Pull the server's version before editing, or you'll silently drop templates.
- **NEVER touch, overwrite, or commit `.env`** — the server's `.env` holds the only copy of the real production secrets.
- **Always verify after deploy:** `curl -fsS https://ai-ui.coolestdomain.win/tasks/healthz` (tasks) and check `docker compose ... ps webhook-handler` shows `Up` (bot). If a smoke fails, investigate logs — don't re-run blindly.

## The prompt is not a guarantee
Several "guarantees" here are instructions to the agent that nothing verifies.
The git commit and the README were both in that state and were both broken in
production; they now have sweeps that check.

**Still unverified: RLS and `schema.sql`.** `claude_executor.py` tells the agent
RLS is mandatory and asks it to write `schema.sql`; nothing asserts either
against the live database.

**Check the exposure before prioritising this.** As of 2026-07-23
`tasks.project_supabase` has **0 rows** — no project has ever linked a Supabase
database, and no task has ever reached `awaiting_supabase`. So unlike the commit
bug (which silently broke 43 of 47 real apps), the RLS gap currently risks no
data. Build the verification when someone actually links a project; until then
you would be guessing at requirements. Query the table first rather than
assuming it is urgent.

When adding a feature whose correctness lives in a prompt, treat it as
unimplemented until something asserts the outcome — and gate that work on
whether anyone is using the feature.

## Code Review Guidelines
- Flag security issues: command injection, XSS, SQL injection, secrets in code
- Check error handling: all external calls (HTTP, DB) must have try/except
- Verify Docker compatibility: code runs in containers, not local dev
- Check env var usage: no hardcoded credentials, use os.environ
- Python style: async/await for I/O, httpx for HTTP clients, type hints
- Memory awareness: server has 3.8GB RAM, flag memory-heavy patterns

## What NOT to flag
- Missing type hints on existing code (only flag on new code)
- Import ordering style
- Docstring format preferences
