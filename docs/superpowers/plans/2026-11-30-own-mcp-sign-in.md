# Sign in to an MCP server (Notion first) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A person signs in to an own MCP server that asks for OAuth (Notion's hosted server first) with one click, and its tools then work for them like any own server, with the login kept alive.

**Architecture:** A new pure-plus-thin-I/O module `own_mcp_oauth.py` does discovery, registration (one per issuer, shared, table `tasks.own_mcp_clients`), the authorize URL and the code and refresh exchanges. A new `own_mcp_login.py` sits between every caller and `own_mcp_client` and refreshes an `oauth` row's token before expiry and once on a 401. `routes_own_mcp.py` gains `/own-mcp/oauth/start` and a public `/connect/own-mcp/callback`; `routes_connections.py` reports Notion as connected and routes its one-click start to the own-MCP sign-in when no Notion client id is set.

**Tech Stack:** FastAPI, asyncpg, httpx, pytest (asyncio_mode=auto), Playwright for the card test.

**Spec:** `docs/superpowers/specs/2026-11-27-own-mcp-sign-in-design.md`

## Global Constraints

- Every URL learned from metadata (resource metadata, issuer, token, registration) passes the https check and `host_guard.problem` before it is fetched; the authorize URL must be https. Redirects never followed. Each discovery or registration fetch 10 s and at most 64 KB read; the token exchange 15 s, 64 KB.
- No access or refresh token, client secret or code in a response, a log line, an error sentence or a card.
- The email for a sign-in comes ONLY from the spent state (`oauth_providers.STATES.take`), never the query. State TTL is `STATE_TTL_SEC` (900 s), single use.
- Reuse `oauth_providers.STATES`, `new_verifier`, `challenge_for`; `host_guard.problem`; `crypto_utils`; `routes_connections._oauth_done` and `PUBLIC_BASE_URL`. Do not copy them.
- `REDIRECT = PUBLIC_BASE_URL.rstrip("/") + "/connect/own-mcp/callback"`.
- Registration body: `{"client_name": "AIUI", "redirect_uris": [REDIRECT], "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none"}` (`client_secret_post` when `none` is not offered).
- Copy, exact:
  - no self-registration: `Your {label} server needs a sign-in this platform cannot do yet (it does not let apps register themselves).`
  - expired state: `That sign-in expired. Start it again from Connections.`
  - cancelled: `Sign-in was cancelled.`
  - asks to sign in: `Your {label} server asks you to sign in.`
  - ended login: `Your {label} login has ended. Sign in again from Connections.`
- An oauth row's secrets: `{"url", "token", "refresh_token", "expires_at", "issuer", "token_endpoint", "resource", "client_id", "client_secret"}`; `token` is the access token so every `{"url","token"}` reader keeps working.
- Refresh when `expires_at` is within 60 s; once more on a 401; a rotated refresh token is saved BEFORE the call continues; one `asyncio.Lock` per server id.
- Kill switch `OWN_MCP_OAUTH` (default on; `"0"` off): hides the button, refuses `/oauth/start`; rows already signed in keep working.
- A person who never signs in sees no change: `_connected_providers` in `routes_agents.py` is NOT changed.
- No em or en dashes in any copy.

## Review Focus

1. Two calls on the same oauth row at the moment it expires: exactly one refresh request, both calls use the new token (test in Task 4).
2. A token endpoint that answers an error JSON echoing the code or token: the person sees a sentence without either (test in Task 3).
3. A person signs in to Notion twice: one row, tokens replaced, not a second card (test in Task 5).
4. The Notion card after a sign-in when the platform also has a pasted Notion token: `connected` stays true, `via` stays `"token"` (test in Task 6).
5. A login that ended, then a sweep whose tools/list somehow succeeds: `login_ok` stays false (test in Task 4).

---

### Task 1: Migration 076 and the store

**Files:**
- Create: `mcp-servers/tasks/migrations/076_own_mcp_oauth.sql`, `mcp-servers/tasks/migrations/rollbacks/076_own_mcp_oauth.down.sql`
- Modify: `mcp-servers/tasks/own_mcp_store.py`
- Test: `mcp-servers/tasks/tests/test_own_mcp_store_oauth.py`

**Interfaces:**
- Produces:
  - `secrets_of(email, server_id) -> dict | None` now returns the WHOLE decrypted dict.
  - `set_secrets(email: str, server_id: str, values: dict) -> bool`
  - `add(..., token, tools, *, auth: str = "token", secrets: dict | None = None) -> str` (when `secrets` is given it is what is encrypted; `url`/`token` still required).
  - `find_by_url(email: str, url: str) -> dict | None` (public columns, for re-sign-in).
  - `set_login(email: str, server_id: str, ok: bool) -> None`
  - `signed_in_hosts(email: str) -> set[str]`: hosts of rows with `auth='oauth' AND login_ok`.
  - `client_for(issuer: str) -> dict | None` (`{"redirect_uri", "client_id", "client_secret"}`), `save_client(issuer, redirect_uri, values) -> dict` (INSERT ... ON CONFLICT (issuer) DO NOTHING, then read back the winner; a stale redirect is replaced with an UPDATE first).
  - `_COLUMNS` gains `auth, login_ok`.

- [ ] **Step 1: Write the migration** exactly as spec section 1 (table `tasks.own_mcp_clients`; `auth TEXT NOT NULL DEFAULT 'token'`, `login_ok BOOLEAN NOT NULL DEFAULT TRUE`), plus the rollback dropping both columns and the table.
- [ ] **Step 2: Write failing tests** with a fake asyncpg connection (monkeypatch `own_mcp_store._connect`), following the shape of `tests/test_own_mcp_sweep.py`:
  - `test_secrets_of_returns_every_field`: blob with `refresh_token` decrypts to a dict containing `refresh_token`.
  - `test_add_with_secrets_encrypts_the_whole_dict_and_sets_auth`: the INSERT args carry `'oauth'` and a blob that decrypts to the given dict.
  - `test_save_client_reads_the_winner_after_a_lost_insert`: insert returns no row, select returns the other row; result is the other row's client id.
  - `test_signed_in_hosts_filters_on_auth_and_login_ok`: the SQL contains `auth = 'oauth'` and `login_ok`.
  - Migration text test: `test_migration_076_adds_the_table_and_columns` asserts the three exact statements are in the file.
- [ ] **Step 3: Run** `python -m pytest tests/test_own_mcp_store_oauth.py -q`. Expected: FAIL (attributes missing).
- [ ] **Step 4: Implement** the functions above in `own_mcp_store.py`. Every query keeps `WHERE email = $1` first.
- [ ] **Step 5: Run** the new file plus `tests/test_own_mcp_routes.py tests/test_own_mcp_internal.py tests/test_own_mcp_sweep.py`. Expected: PASS. Update `FakeStore` in `test_own_mcp_routes.py` with the new methods (`auth`, `login_ok` defaults on rows).
- [ ] **Step 6: Commit** `Own MCP sign-in: migration 076 and the store`.

### Task 2: The client says when a login is needed

**Files:**
- Modify: `mcp-servers/tasks/own_mcp_client.py`
- Test: `mcp-servers/tasks/tests/test_own_mcp_client.py` (add)

**Interfaces:**
- Produces: `class LoginNeeded(Refused)` with attribute `resource_metadata: str` (the `resource_metadata="..."` value of `WWW-Authenticate`, "" when absent). Raised on a 401 from `initialize`, and from a request whose second attempt is still 401; a `tools/call` 401 raises it at once (not retried here, the wrapper retries after a refresh). A 403 keeps today's sentence. Its message is today's 401 sentence, so token-row callers see no change.

- [ ] **Step 1: Failing tests:**
  - `test_a_401_on_initialize_is_login_needed_with_the_metadata_url`: server answers 401 with `WWW-Authenticate: Bearer resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"`; `pytest.raises(own_mcp_client.LoginNeeded)` and `.resource_metadata` equals that URL; `isinstance(e, Refused)`.
  - `test_a_401_on_tools_call_is_login_needed_and_not_retried`: exactly one tools/call POST was made.
  - `test_a_403_is_still_the_token_sentence_and_not_login_needed`.
- [ ] **Step 2: Run** `python -m pytest tests/test_own_mcp_client.py -q`. Expected: the 3 new tests FAIL.
- [ ] **Step 3: Implement.** Parse `resource_metadata` with a regex on the header; never put the header in the message.
- [ ] **Step 4: Run** the file. Expected: PASS (all old tests too).
- [ ] **Step 5: Commit** `Own MCP client: a 401 says a login is needed`.

### Task 3: Discovery, registration and the exchanges (`own_mcp_oauth.py`)

**Files:**
- Create: `mcp-servers/tasks/own_mcp_oauth.py`
- Test: `mcp-servers/tasks/tests/test_own_mcp_oauth.py`

**Interfaces:**
- Consumes: `own_mcp_store.client_for/save_client` (Task 1), `own_mcp_client.LoginNeeded` (Task 2), `oauth_providers.STATES/new_verifier/challenge_for`, `host_guard.problem`.
- Produces:
  - `ENABLED() -> bool` (reads `OWN_MCP_OAUTH` at call time, default on).
  - `REDIRECT() -> str`.
  - `class NoSignIn(Exception)` (message is a sentence for the person).
  - `@dataclass Server: issuer, authorize_endpoint, token_endpoint, registration_endpoint, auth_method ("none"|"client_secret_post"), resource, scopes: list[str]`.
  - `async discover(url: str, label: str, resource_metadata: str = "") -> Server` (raises `NoSignIn`).
  - `async client(server: Server, label: str) -> dict` (`{"client_id","client_secret"}`, registering when needed).
  - `async start(email: str, label: str, url: str, resource_metadata: str = "") -> str` (the authorize URL; mints the state with the verifier and stores the pending entry).
  - `take_pending(state: str) -> tuple[Started, dict] | None` (spends `STATES.take`; pending entry `{label, url, issuer, token_endpoint, resource, client_id, client_secret}`; pending dict keyed by state, same 900 s TTL, swept on each start).
  - `async exchange(pending: dict, code: str, verifier: str) -> dict` (`{"token","refresh_token","expires_at"}`; `expires_at` epoch seconds or 0).
  - `async refresh(secrets: dict) -> dict` (same shape; raises `LoginEnded` on `invalid_grant`, `own_mcp_client.Refused` otherwise).
  - `class LoginEnded(Exception)`.
- Authorize URL query: `response_type=code`, `client_id`, `redirect_uri`, `code_challenge`, `code_challenge_method=S256`, `state`, `resource` (the server URL), `scope` (space-joined, only when the protected resource lists `scopes_supported`).

- [ ] **Step 1: Failing tests**, all with `httpx.MockTransport` injected through a module seam `_http()` returning the client, and `host_guard.problem` stubbed:
  - `test_discovery_follows_the_401_header_then_the_issuer_metadata`: mirrors Notion's live answers; returns a `Server` with issuer `https://mcp.notion.com` and `auth_method == "none"`.
  - `test_discovery_falls_back_to_the_well_known_paths` (no header: path-specific, then root).
  - `test_http_metadata_is_refused`, `test_a_private_token_endpoint_is_refused` (`host_guard.problem` returns a sentence for that host), `test_an_issuer_that_does_not_match_is_refused`, `test_no_registration_endpoint_is_the_cannot_sentence`, `test_no_s256_is_the_cannot_sentence`: each raises `NoSignIn`, and NO request reached the registration endpoint.
  - `test_a_redirect_is_not_followed` and `test_over_64_kb_is_refused`.
  - `test_registration_is_reused_for_a_second_person`: `client_for` returns a row with today's redirect; no POST to /register.
  - `test_a_changed_redirect_registers_again`.
  - `test_start_builds_the_authorize_url`: parse the URL; assert each query key above, `code_challenge == challenge_for(verifier)` where the verifier is the one `take_pending` returns.
  - `test_exchange_sends_the_verifier_and_resource`: the form body has `grant_type=authorization_code`, `code`, `redirect_uri`, `client_id`, `code_verifier`, `resource`.
  - `test_an_error_echoing_the_code_never_reaches_the_person`: token endpoint answers 400 `{"error":"invalid_grant","error_description":"code CODE123 bad"}`; the raised sentence contains neither `CODE123` nor any token.
  - `test_refresh_keeps_a_rotated_refresh_token` and `test_refresh_invalid_grant_is_login_ended`.
- [ ] **Step 2: Run** `python -m pytest tests/test_own_mcp_oauth.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement.** One private `_get_json(url, label)` and `_post_form(url, data, label)` doing the https check, `host_guard.problem`, `follow_redirects=False`, streaming with the 64 KB cap; error sentences never include response bodies.
- [ ] **Step 4: Run** the file. Expected: PASS.
- [ ] **Step 5: Commit** `Own MCP sign-in: discovery, registration and the token exchanges`.

### Task 4: Keeping the login alive (`own_mcp_login.py`) and its callers

**Files:**
- Create: `mcp-servers/tasks/own_mcp_login.py`
- Modify: `mcp-servers/tasks/routes_own_mcp.py` (`refresh_server`, `own_call`), `mcp-servers/tasks/connection_sweep.py` (`sweep_own`)
- Test: `mcp-servers/tasks/tests/test_own_mcp_login.py`, `tests/test_own_mcp_sweep.py` (add)

**Interfaces:**
- Consumes: Task 1 store functions, Task 2 `LoginNeeded`, Task 3 `refresh`/`LoginEnded`.
- Produces:
  - `async list_tools(email: str, row: dict, secrets: dict) -> dict`
  - `async call(email: str, row: dict, secrets: dict, tool: str, arguments: dict) -> str`
  - Both raise `own_mcp_client.Refused`. `row` has `id`, `label`, `auth`, `login_ok`. For `auth != "oauth"` they call `own_mcp_client.list_tools`/`own_mcp_client.call` through the module attribute (existing route tests stub those) with exactly today's arguments.
  - For oauth: `login_ok` false raises `Refused(ended sentence)` without a request. Refresh first when `expires_at - now < 60`; on `LoginNeeded` refresh once and retry once; on `LoginEnded` call `store.set_login(email, id, False)` and raise the ended sentence. After a refresh, `store.set_secrets` with the new token, refresh token and `expires_at` BEFORE the call.
  - `_LOCKS: dict[str, asyncio.Lock]`; inside the lock, re-read secrets with `store.secrets_of` and skip the refresh when another caller already refreshed (token changed).

- [ ] **Step 1: Failing tests:**
  - `test_a_token_row_passes_straight_through` (asserts the stubbed client got `(url, token)`).
  - `test_refreshes_before_expiry_and_saves_first`: record the order of `set_secrets` and the client call; `set_secrets` first; the call used the new token.
  - `test_a_401_refreshes_once_and_retries_once`: client raises `LoginNeeded` then succeeds; one refresh; two client calls.
  - `test_two_calls_at_expiry_share_one_refresh`: `asyncio.gather` two calls; the refresh stub counts 1.
  - `test_invalid_grant_ends_the_login_with_the_sentence`: `set_login(.., False)` called; message equals the ended copy with the label.
  - `test_an_ended_login_sends_nothing`.
  - In `test_own_mcp_sweep.py`: `test_the_sweep_refreshes_an_oauth_row` and `test_an_ended_login_stays_ended_after_a_good_listing` (sweep with `login_ok` False never calls `set_login(True)`; `set_tools` does not touch `login_ok`).
- [ ] **Step 2: Run** both files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** `own_mcp_login.py`; switch `refresh_server`, `own_call` and `sweep_own` to it (they already read the row and the secrets; pass both).
- [ ] **Step 4: Run** `python -m pytest tests/test_own_mcp_login.py tests/test_own_mcp_sweep.py tests/test_own_mcp_routes.py tests/test_own_mcp_internal.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `Own MCP sign-in: keep the login alive on every call`.

### Task 5: The routes: start, the public callback, and sign_in on Test and Save

**Files:**
- Modify: `mcp-servers/tasks/routes_own_mcp.py`, `mcp-servers/tasks/main.py`
- Test: `mcp-servers/tasks/tests/test_own_mcp_sign_in_routes.py`

**Interfaces:**
- Consumes: Task 3 `start`, `take_pending`, `exchange`, `discover`, `NoSignIn`, `ENABLED`; Task 1 `add(..., auth="oauth", secrets=...)`, `find_by_url`, `set_secrets`, `set_tools`, `set_login`.
- Produces:
  - `POST /own-mcp/oauth/start` body `ServerIn` (label, url) -> `{"url": authorize_url}`; 503 `One-click sign-in is turned off.` when `not ENABLED()`; label and address checks and the 5-server limit as `add_server` (the limit does not count an existing row for the same url); `NoSignIn` -> 400 with its sentence.
  - `async sign_in_url(email: str, label: str, url: str) -> str` (the body of the route, reused by Task 6).
  - `public_router = APIRouter()` with `GET /connect/own-mcp/callback?code&state&iss&error`, included in `main.py` on the line BEFORE `app.include_router(connect_public_router)`.
  - `_card` gains `"auth"` and `"login_ok"`.
  - Test and Save: when `body.token` is empty and the client raises `LoginNeeded`, run `discover`; success -> Test answers `{"ok": False, "sign_in": True, "problem": "Your {label} server asks you to sign in."}` and Save raises 400 with that sentence; `NoSignIn` -> its sentence.
- Callback order: `error` -> spend the state if present, `_oauth_done(False, "Sign-in was cancelled.")`; `take_pending(state)` None -> expired copy; `iss` given and != pending issuer -> `_oauth_done(False, ...)`; `exchange`; `own_mcp_client.list_tools(url, token)` then `own_mcp.snapshot`; no tools -> the existing "offers no tools" sentence; `find_by_url(email, url)` exists -> `set_secrets` + `set_tools` + `set_login(True)`, else `add(..., auth="oauth", secrets=...)` with a slug from `own_mcp.slug_for`; then `_remember(email)` and `_oauth_done(True, f"Signed in to {label}.")`.

- [ ] **Step 1: Failing tests** (reuse `env` from `test_own_mcp_routes.py`; stub `own_mcp_oauth` functions):
  - `test_start_returns_the_authorize_url` and `test_start_is_refused_when_switched_off`.
  - `test_the_callback_stores_a_row_for_the_person_in_the_state`: the stored row's email is the state's email even with `?email=b@x.com` in the query; `auth == "oauth"`; the response body contains `aiuiOauth`.
  - `test_a_spent_expired_or_missing_state_stores_nothing` (parametrized over three states).
  - `test_cancel_stores_nothing_and_says_so`.
  - `test_a_wrong_iss_stores_nothing`.
  - `test_signing_in_again_replaces_the_tokens_on_the_same_row`: two callbacks for the same email and url leave one row.
  - `test_the_card_never_carries_a_token`: `GET /own-mcp/servers` JSON contains neither the access nor the refresh token.
  - `test_test_and_save_answer_sign_in_on_a_401_with_metadata`.
  - `test_the_real_callback_path_reaches_this_handler`: build the app from `main.py` routes (count the exact `include_router` statements in order, as `test_main_app_mounts_the_router` does) and assert `own-mcp public_router` is included before `connect_public_router`.
- [ ] **Step 2: Run** the file. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file plus every `tests/test_own_mcp_*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Own MCP sign-in: start, the public callback, and sign-in on Test and Save`.

### Task 6: Notion in Connections and triage

**Files:**
- Modify: `mcp-servers/tasks/routes_connections.py` (`list_connections`, `_describe`, `oauth_start`, `disconnect`), `mcp-servers/tasks/routes_agent_turn.py` (the triage pick near line 1995), `mcp-servers/tasks/app_triage.py` (Notion `cannot`)
- Test: `mcp-servers/tasks/tests/test_notion_sign_in_connections.py`, `tests/test_triage_recommends_apps.py` (update the Notion line if it pins it)

**Interfaces:**
- Consumes: `own_mcp_store.signed_in_hosts`, `own_mcp_store.list_for`, `own_mcp_store.remove` (Task 1), `routes_own_mcp.sign_in_url` (Task 5), `own_mcp_oauth.ENABLED`.
- Produces:
  - `NOTION_MCP = "https://mcp.notion.com/mcp"`, `NOTION_HOST = "mcp.notion.com"` in `routes_connections`.
  - `_describe(provider, stored, stuck=None, mcp_hosts=frozenset())`: for `notion`, `connected` is true when stored OR `NOTION_HOST in mcp_hosts`; `"via"` is `"token"` when stored, `"mcp"` when only signed in, absent otherwise; `"oauth"` is true when `own_mcp_oauth.ENABLED()` whatever `NOTION_CLIENT_ID` says; when only signed in, `account_label` is `"Signed in with Notion"`.
  - `list_connections` reads `signed_in_hosts` in its own try (failure = empty set).
  - `oauth_start("notion")`: when `oauth_providers.configured("notion")` is false and `ENABLED()`, return `{"url": await sign_in_url(email, "Notion", NOTION_MCP)}`.
  - `disconnect("notion")` also removes this person's own rows whose host is `NOTION_HOST`.
  - Triage: `connected = set(...) | ({"notion"} if NOTION_HOST in await own_mcp_store.signed_in_hosts(email) else set())`, its own try, failure adds nothing.
  - Notion `cannot`: `"read a page's text, or write or change pages, unless you sign in with Notion"`.

- [ ] **Step 1: Failing tests:**
  - `test_notion_is_connected_via_mcp_after_a_sign_in`, `test_a_pasted_token_stays_via_token_when_also_signed_in` (Review Focus 4), `test_notion_offers_one_click_without_a_client_id`.
  - `test_notion_oauth_start_answers_the_own_mcp_url_without_a_client_id` and `test_with_a_client_id_it_keeps_the_rest_sign_in`.
  - `test_disconnecting_notion_removes_the_signed_in_server`.
  - `test_triage_counts_a_notion_sign_in` and `test_connected_providers_does_not` (calls `routes_agents._connected_providers` with the store stubbed to have the host; `notion` not in it).
- [ ] **Step 2: Run** the file. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, `tests/test_triage_recommends_apps.py`, and every `tests/test_*connections*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Notion: sign in through its hosted MCP server, reported as connected`.

### Task 7: The cards

**Files:**
- Modify: `mcp-servers/gdrive/integrations-ui.js` (`ownMcpCard`, `openOwnMcpPanel`)
- Test: `mcp-servers/tasks/tests/browser/test_own_mcp_card_in_a_browser.py` (add)

**Interfaces:**
- Consumes: Test's `sign_in: true`, `/own-mcp/oauth/start`, the card's `auth` and `login_ok` (Task 5).
- Produces (page): on `sign_in: true` the form shows a **Sign in** button (`#aiui-own-mcp-signin`) beside Test, which opens a tab synchronously in the click (as the existing one-click does), fetches `/api/tasks/own-mcp/oauth/start` with `{label, url}`, navigates the tab, and on the `{aiuiOauth:true, ok:true}` message from that tab reloads `ownMcpLoad()` and closes the panel. A card with `auth === "oauth"` reads "Signed in" under the host; with `login_ok === false` it reads "Your login has ended" and shows **Sign in again** (same start call with its label and the host's URL is not known to the page, so the button opens the form pre-filled with the label and asks for the address).

- [ ] **Step 1: Failing tests:** `test_a_server_that_asks_shows_sign_in`, `test_sign_in_posts_label_and_url_to_start`, `test_an_oauth_card_says_signed_in`, `test_an_ended_login_says_so_and_offers_sign_in_again`.
- [ ] **Step 2: Run** `python -m pytest tests/browser/test_own_mcp_card_in_a_browser.py -q`. Expected: the 4 new tests FAIL.
- [ ] **Step 3: Implement**, text through `textContent` only.
- [ ] **Step 4: Run** the file and `tests/browser/test_the_connections_cards_in_a_browser.py`. Expected: PASS.
- [ ] **Step 5: Commit** `Connections: Sign in on your own MCP server`.

### Task 8: Docs, suite, ship, live check

- [ ] **Step 1:** Add to CLAUDE.md's "Your own MCP server" section: sign-in, the shared registration per issuer, `own_mcp_login`, Notion via mcp, `OWN_MCP_OAUTH=0`.
- [ ] **Step 2:** Run `python -m pytest tests/ -q -x --ignore=tests/browser` (expect only the known `ERROR at setup` db tier) and `python -m pytest tests/browser -q -k "own_mcp or connections"`.
- [ ] **Step 3:** PR, merge by branch, wait for the Deploy run, run migration 076 in the container, `curl -fsS https://ai-ui.coolestdomain.win/tasks/healthz`.
- [ ] **Step 4:** Live, with the company account: Sign in with Notion; main chat "what pages do I have in Notion" answers from Notion; an agent on Ask "create a page called AIUI test" asks, then creates; delete the test page and Remove at the end.
