# Meet in the office Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Meet button in Agent Office opens a pop-up meeting with every agent: talk by voice, the named agent (or Ada as host) answers out loud in a free Piper voice the person can choose, the camera sends a still with each message, pictures and files can be attached, and only End meeting closes it.

**Architecture:** The meeting MOVES the dock's existing team window (`section#cw-team`, its `.ap-thread` and `.ap-composer`) into a `<dialog>` while it is open and puts it back on End meeting, so sending, streaming, Talk, attachments and approvals are the code that already runs; `agent-chat.js` gets a few hooks that switch on only inside `[data-meet]`. The server learns a per-message `meet` flag (host rung, no Jev or plan triage, routing on the person's own words), a camera still that is never described or kept, a Piper speech route, and a per-person store of each agent's chosen voice.

**Tech Stack:** FastAPI (tasks service), Postgres (`tasks` schema, idempotent migrations), vanilla JS ES modules (office), htmx, Piper at `/opt/piper/piper` in the tasks image, Playwright browser tests.

**Spec:** `docs/superpowers/specs/2026-12-03-office-meet-design.md`

## Global Constraints

- Nothing changes outside the meeting: the dock, Talk (`/api/v1/audio/speech`, ElevenLabs) and the agents page behave exactly as before; every hook is gated on `form.closest("[data-meet]")` / the `meet` form field.
- Host: the agent named Ada, else the first agent.
- Six voices only, from `video_voices.VOICES` (amy, ryan, lessac, joe, alan, alba); previews are `static/voices/<id>.mp3`.
- Speech text capped at 1200 characters (`SPEAK_MAX_CHARS`); Piper run with an argument list (no shell), text on stdin, at most one at a time per process, 20 s timeout.
- A camera still: one JPEG, long edge at most 1600 (`PIC_EDGE`), file name `camera.jpg`, no thumbnail, never described, block text `CAMERA_SEEN`, never in a log.
- The meeting never scrolls; only the chat list scrolls inside its panel.
- Closes only on End meeting: the dialog's `cancel` event is prevented.
- No `.env` or compose change. Migration 080 with its rollback.
- No AI attribution in commits; no em or en dashes in copy.

## Review Focus

1. After End meeting the team window is back in `#chatdock-open` and a message typed in the dock is answered as before (no `meet` field left on its form, not read aloud). Test in Task 5.
2. A browser with no speech recognition (Firefox): no Mic button in the meeting, typing works and answers are still read. Test in Task 5.
3. Camera permission refused or no camera: a line says so, Camera stays off, the meeting goes on. Test in Task 5.
4. A meeting message sent while a round is still answering (the queued path) keeps its `meet` flag and camera still, so the host rule still applies. Test in Task 2.
5. Piper failing or slow: the speech route answers 503 within the timeout and the page skips that reading and keeps listening. Tests in Tasks 3 and 4.

---

### Task 1: The host rung

**Files:**
- Modify: `mcp-servers/tasks/agent_routing.py` (route constants near line 176; `choose_speakers` at 342)
- Test: `mcp-servers/tasks/tests/test_meet_routing.py`

**Interfaces:**
- Produces: `agent_routing.ROUTE_HOST = "host"`; `choose_speakers(text, agents, last_speaker=None, has_pending=False, skills=None, host=None)`; `agent_routing.meeting_host(agents) -> dict | None` (Ada by name, case-insensitive, else `agents[0]`, None when empty).

- [ ] **Step 1: Write the failing tests** in `test_meet_routing.py`, with three agents Ada, Kai (calendar subject), Nora:
  - `test_nobody_named_goes_to_the_host`: `choose_speakers("what should we do next", agents, host=ada)` → `([ada], False, ROUTE_HOST)`.
  - `test_a_greeting_to_the_team_goes_to_the_host`: `"hi team"` with host → `([ada], False, ROUTE_HOST)` (the collective rung yields to the host).
  - `test_everyone_answer_still_goes_round_the_table`: `"everyone answer: launch friday?"` with host → `(agents, False, ROUTE_MEETING)`.
  - `test_a_name_and_an_owner_are_unchanged_by_a_host`: `"Nora, any news"` → `[nora]` NAMED; `"when is my next meeting"` → `[kai]` OWNER, both with host.
  - `test_without_a_host_nothing_changes`: `"hi team"` and a nobody-named message give the same result as before with `host=None`.
  - `test_meeting_host_is_ada_else_the_first`: `meeting_host([kai, ada])` is ada; `meeting_host([kai, nora])` is kai; `meeting_host([])` is None.
- [ ] **Step 2: Run** `cd mcp-servers/tasks && AIUI_SKIP_DB=1 python -m pytest tests/test_meet_routing.py -q` → FAIL (no `ROUTE_HOST`).
- [ ] **Step 3: Implement**: `host` given turns the COLLECTIVE return and the final ROOM return into `[host], False, ROUTE_HOST`; every other rung untouched. `meeting_host` beside it.
- [ ] **Step 4: Run** the new file plus `tests/test_agent_routing*.py` → PASS.
- [ ] **Step 5: Commit** `Meet: a host answers when nobody is named`.

### Task 2: Meeting turns in the room round

**Files:**
- Modify: `mcp-servers/tasks/agent_chat_store.py` (`RoomSession`: add `queued_meet: dict[str, dict]`)
- Modify: `mcp-servers/tasks/routes_agent_chat.py` (`agent_chat_send` 1220, `_queued_turn` 1040, `_see_pictures` 1157, `_run_round` 579 to 700)
- Modify: `mcp-servers/tasks/agent_attach.py` (add `CAMERA_NAME = "camera.jpg"`, `CAMERA_SEEN = "A still from the person's camera, seen once by the agent that answered and not kept."`)
- Test: `mcp-servers/tasks/tests/test_meet_routing.py`

**Interfaces:**
- Consumes: Task 1 `ROUTE_HOST`, `meeting_host`, `choose_speakers(..., host=)`.
- Produces: `POST /tasks/agents/chat/send` accepts `meet: str = Form("")` and `camera: str = Form("")`; a meeting turn dict carries `"meet": True` and `"words": <typed text>`; `routes_agent_chat._meeting_words(messages) -> str | None` (the newest user turn's `words` when it is a meeting turn, else None).

- [ ] **Step 1: Write the failing tests** (unit, the send and round driven as plain functions with the seams the existing `tests/test_agent_chat_*.py` use):
  - `test_a_meeting_send_marks_the_turn`: send with `meet="1"`, typed `"hi team"` → the appended user turn has `meet` True and `words` "hi team"; without `meet`, neither key.
  - `test_a_queued_meeting_send_keeps_its_mark` (Review Focus 4): with `s.streaming` True, a `meet="1"` send lands in `s.queued_meet[tid]` and `_queued_turn` puts `meet`/`words` on the drained turn.
  - `test_the_round_uses_the_host_and_skips_jev_and_triage`: a meeting turn "what should we do next" with Ada, Kai, Nora → speakers `[ada]`; `_jev_choice` and `agent_job_triage.triage` (patched) are never awaited.
  - `test_the_round_routes_on_the_persons_words`: a meeting turn whose content is "yes" plus a camera picture block, with an agent waiting on a yes → ROUTE_APPROVAL (the block's "file" words do not reach the ladder); a plain question with a block → host, not the Drive agent.
  - `test_a_camera_still_is_never_described_or_kept`: send with `camera="1"` and a file `camera.jpg` → `_describe_later` never scheduled for it; the stored content holds `CAMERA_SEEN` in its block, no thumbnail in `attached`; the picture is still in `s.pictures[tid]` for the round. A `camera.jpg` WITHOUT `camera="1"` is an ordinary picture (described).
  - `test_outside_a_meeting_the_round_is_unchanged`: the same "what should we do next" with no `meet` reaches `_jev_choice` exactly as today.
- [ ] **Step 2: Run** `AIUI_SKIP_DB=1 python -m pytest tests/test_meet_routing.py -q` → the new tests FAIL.
- [ ] **Step 3: Implement**: send stores `meet`/`words` on `said` (direct path) or `s.queued_meet[tid]` (queued path; popped in `_queued_turn`); camera still: `_see_pictures(..., describe=False)` for the `CAMERA_NAME` picture when `camera == "1"`, its block filled with `agent_attach.fill(body, CAMERA_NAME, CAMERA_SEEN)` and its `shown` entry stripped of `thumb`. Round: `words = _meeting_words(s.messages)`; `asked = words if words is not None else last_user_text(...)`; `host = meeting_host(agents) if words is not None else None`; `team_gate` gains `and words is None`. Private conversations unchanged.
- [ ] **Step 4: Run** the new file plus `tests/test_agent_chat*.py tests/test_agent_attach*.py` with `AIUI_SKIP_DB=1` → PASS (DB-tier errors at setup are the known baseline).
- [ ] **Step 5: Commit** `Meet: a meeting turn routes on your words, to the host, and a camera still is never kept`.

### Task 3: Voices and speech

**Files:**
- Create: `mcp-servers/tasks/migrations/080_agent_voice.sql`, `mcp-servers/tasks/migrations/rollbacks/080_agent_voice.down.sql`
- Create: `mcp-servers/tasks/meet_voice.py` (store + Piper), `mcp-servers/tasks/routes_meet.py` (routes)
- Modify: `mcp-servers/tasks/main.py` (include the router the way the agent chat router is included)
- Test: `mcp-servers/tasks/tests/test_meet_voices.py`

**Interfaces:**
- Produces:
  - Table `tasks.agent_voice (email TEXT NOT NULL, agent_id TEXT NOT NULL, voice TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (email, agent_id))`; rollback `DROP TABLE IF EXISTS tasks.agent_voice;`.
  - `meet_voice.AGENT_ID_RE = r"^[A-Za-z0-9_.:-]{1,160}$"`, `MAX_CHOICES = 200`, `SPEAK_MAX_CHARS = 1200`, `TIMEOUT_SEC = 20`.
  - `async meet_voice.chosen(email) -> dict[str, str]`; `async meet_voice.choose(email, agent_id, voice: str | None) -> None` (None or "" deletes = back to automatic; raises `ValueError` on a bad id, unknown voice, or a 201st row).
  - `async meet_voice.speak(text: str, voice: str) -> bytes` (WAV bytes; raises `meet_voice.SpeechFailed` on a timeout, a non-zero exit or empty output; module seam `_run_piper(model: str, text: str) -> bytes`).
  - `GET /tasks/agents/voices` → `{"voices": [{"id","label","accent","gender","preview"}], "chosen": {agent_id: voice}}`, preview `/tasks/static/voices/<id>.mp3`.
  - `PUT /tasks/agents/voices/{agent_id}` body `{"voice": "amy" | null}` → 204; 400 with a plain sentence on a bad id or voice.
  - `POST /tasks/agents/speech` body `{"text": str, "voice": str}` → `audio/wav`; unknown voice → the default (`DEFAULT_VOICE_ID`); empty text → 400; `SpeechFailed` → 503 "Could not read this out."
  - All three need the signed-in user (`Depends(current_user)`), like the chat routes.
- [ ] **Step 1: Write the failing tests**:
  - `test_the_migration_and_its_rollback`: the two files contain the `CREATE TABLE IF NOT EXISTS tasks.agent_voice` with the primary key above and the `DROP TABLE IF EXISTS`.
  - `test_choose_refuses_a_bad_id_or_voice`: `choose(e, "../x", "amy")` and `choose(e, "agent-ada", "siri")` raise ValueError (DB seam not called).
  - `test_speech_caps_the_text_and_runs_piper_without_a_shell`: patch `_run_piper` to record arguments; 5000 characters in → at most 1200 reach it, cut at a sentence end when one is past half; the model path is `video_voices.resolve_model(voice)`.
  - `test_piper_runs_one_at_a_time`: two `speak` calls with a slow fake run in sequence, never overlapping.
  - `test_a_slow_or_failed_piper_is_a_503` (Review Focus 5): `_run_piper` raising `SpeechFailed` → the route answers 503 with the sentence; a real `asyncio.TimeoutError` path inside `_run_piper` becomes `SpeechFailed`.
  - `test_the_catalogue_names_the_six_voices_with_previews`: GET (store seam returning `{"agent-ada": "alba"}`) → six voices in `video_voices.VOICES` order, previews under `/tasks/static/voices/`, and `chosen` as stored.
- [ ] **Step 2: Run** `AIUI_SKIP_DB=1 python -m pytest tests/test_meet_voices.py -q` → FAIL (no module).
- [ ] **Step 3: Implement**: `_run_piper` uses `asyncio.create_subprocess_exec("/opt/piper/piper", "-m", model, "-f", tmpfile)` with the text on stdin, `asyncio.wait_for(..., TIMEOUT_SEC)`, killing the process on timeout and deleting the temp file in `finally`; one module `asyncio.Semaphore(1)`. Store via the same `db.session()` pattern as `agent_activity`. Nothing logs the text.
- [ ] **Step 4: Run** the new file → PASS; then in the container (DB tier) after deploy, the table exists.
- [ ] **Step 5: Commit** `Meet: choose each agent's voice, and Piper reads the answers`.

### Task 4: Hooks in agent-chat.js

**Files:**
- Modify: `mcp-servers/tasks/static/agent-chat.js` (Talk section 327 to 826)
- Test: `mcp-servers/tasks/tests/browser/test_meet_talk_hooks.py` (pattern: `tests/browser/test_agent_talk.py`, its fake Recognition and fetch stubs)

**Interfaces:**
- Produces:
  - `window.aiuiTalk = { start(form), stop(form), stopReading() }` (start = what pressing Talk does; stop = Done before a word: ends the conversation and its listening).
  - Inside `[data-meet]`: a typed send turns reading ON like a spoken one; listening has no idle stop and restarts without the `RESTARTS_MAX` cap until `stop`; a turn that ends with nothing said listens again.
  - Speech inside `[data-meet]`: `window.AIUI_MEET.speech(text, who) -> Promise<objectURL>` when defined, else the old `/api/v1/audio/speech`.
  - Events on `document`: `aiui:speaking` with `detail {who: <agent name>, on: true|false}` when an answer starts and stops being read (every thread, harmless outside a meeting).
- [ ] **Step 1: Write the failing browser tests**:
  - `test_outside_a_meeting_talk_is_unchanged`: a dock composer, typed send → no reading, `/api/v1/audio/speech` used for a spoken one, idle stop after `TALK_MS.idle`.
  - `test_in_a_meeting_a_typed_message_is_read`: thread inside `<div data-meet>`; typed send; an answer row lands → `AIUI_MEET.speech` called with its words, `/api/v1/audio/speech` never.
  - `test_in_a_meeting_silence_does_not_end_listening`: `aiuiTalk.start(form)`, no words for 3 x idle → still listening; `aiuiTalk.stop(form)` → not listening.
  - `test_speaking_events_name_the_agent`: an answer from "Kai" read → `aiui:speaking` `{who:"Kai", on:true}` then `on:false`.
  - `test_a_failed_reading_is_skipped_and_listening_goes_on` (Review Focus 5): `AIUI_MEET.speech` rejects → the next answer is still read and the mic reopens.
- [ ] **Step 2: Run** `python -m pytest tests/browser/test_meet_talk_hooks.py -q` → FAIL.
- [ ] **Step 3: Implement** the hooks with a `meetOf(el)` helper (`el && el.closest && el.closest("[data-meet]")`); `SAYING` entries carry `who`.
- [ ] **Step 4: Run** the new file plus `tests/browser/test_agent_talk.py` → PASS.
- [ ] **Step 5: Commit** `Meet: Talk reads, keeps listening and names the speaker inside a meeting`.

### Task 5: The meeting screen

**Files:**
- Create: `mcp-servers/tasks/static/office/js/meet.js`, `mcp-servers/tasks/static/office/css/meet.css`
- Modify: `mcp-servers/tasks/static/office.html` (a `Meet` button `class="btn ghost meet-open"` in `#brain-actions`, the stylesheet link), `mcp-servers/tasks/static/office/js/office.js` (import `initMeet`/`drawMeet`; call `initMeet` after `initDock` with `{ openChat, TEAM, robot, stateOf }`; call `drawMeet()` wherever `drawDock()` redraws on agent state)
- Test: `mcp-servers/tasks/tests/browser/test_office_meet.py` (pattern: `tests/browser/test_office_page.py`)

**Interfaces:**
- Consumes: Task 3 routes; Task 4 `window.aiuiTalk`, `AIUI_MEET.speech`, `aiui:speaking`; dock.js `openChat(TEAM)` and `#cw-team`; agent.js `robot(id, state, ns)`.
- Produces: `initMeet(S, opts)`, `drawMeet()`; `window.AIUI_MEET = { speech(text, who) }` (who = agent name, mapped to id through `S.AGENTS`, voice = chosen, else `autoVoice(agent)`); `autoVoice(agent)`: `amy` for a name equal to "ada" (case-insensitive), else `VOICES[hash(id) % 6]` with the `(h * 31 + code) % 2147483647` string hash.
- Look: the mockup https://claude.ai/artifact/LD5EdMay4dTVi4bMzoV8Sw (version 4) in the office's own tokens; tiles say listening / thinking (`stateOf(id)` working) / speaking (`aiui:speaking`); the voice name on a tile opens the picker (six voices, Play = the preview mp3, Choose = PUT, Automatic = PUT null).

- [ ] **Step 1: Write the failing browser tests** (office page with the stubbed JSON and SSE the existing office tests use):
  - `test_meet_opens_as_a_modal_and_only_end_meeting_closes_it`: click Meet → `dialog[open]`; Escape and a click on the backdrop leave it open; End meeting closes it.
  - `test_the_team_window_moves_in_and_back` (Review Focus 1): inside, `#cw-team` is in the dialog with `data-meet` and a `meet=1` field; after End, it is back in `#chatdock-open`, no `data-meet`, no `meet` field, and a typed dock send posts without `meet`.
  - `test_the_meeting_never_scrolls`: ten agents, at 1280x800 and 390x760, Chat shut and open → `dialog.scrollHeight == dialog.clientHeight`.
  - `test_a_tile_per_agent_and_who_is_speaking`: ten tiles plus You; dispatch `aiui:speaking {who:"Kai", on:true}` → Kai's tile `data-state="speaking"`; a click on it calls `aiuiTalk.stopReading`.
  - `test_camera_only_when_pressed_and_end_stops_it` (Review Focus 3 too): fake `getUserMedia`; not called on open; Camera → called once; a send carries one `camera.jpg` and `camera=1`; Camera off → the next send carries none; End → every track stopped; a rejected `getUserMedia` → the line "The camera is blocked..." and Camera stays off.
  - `test_without_speech_recognition_there_is_no_mic` (Review Focus 2): no `SpeechRecognition` → no Mic button; a typed send's answer is still read (speech stub called).
  - `test_choosing_a_voice`: the voice name on Ada's tile opens the picker; Play plays `/tasks/static/voices/<id>.mp3`; Choose "Ryan" PUTs `{"voice":"ryan"}` to `/tasks/agents/voices/<ada id>` and the tile then says ryan; `AIUI_MEET.speech(text, "Ada")` posts `voice: "ryan"`.
- [ ] **Step 2: Run** `python -m pytest tests/browser/test_office_meet.py -q` → FAIL.
- [ ] **Step 3: Implement** `meet.js` (dialog built once and appended to `body`; `fit()` from the mockup; camera still via `video` → `canvas.toDataURL("image/jpeg", .85)` → `File` named `camera.jpg`, added in a capture-phase `submit` listener together with the hidden `camera` field) and `meet.css` (tokens from `office.css`, `prefers-reduced-motion` respected, focus-visible).
- [ ] **Step 4: Run** the new file plus `tests/browser/test_office_page.py tests/browser/test_office_inline.py tests/browser/test_agent_talk.py` → PASS.
- [ ] **Step 5: Commit** `Meet: the meeting screen in the office`.

## After the tasks

- Final whole-branch review (fresh reviewer), one fix pass.
- PR, CI (unit and browser green; the database tier is advisory), merge by branch, deploy, verify live: migration 080 applied, `/tasks/agents/voices` answers, Piper speaks in the container, and the meeting opens on the live office.
