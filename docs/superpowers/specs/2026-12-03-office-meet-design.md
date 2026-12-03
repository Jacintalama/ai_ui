# Meet: a meeting with your agents in the office (2026-12-03)

Trello FR8KOtiW. Asked 2026-12-03: "a meeting like a virtual meet ... they
can also talk with the user ... agents listen and wait to talk if they are
mentioned ... there is a Meet button and the AI can see them like in the
camera, or voice only, it depends on what they have on."

## Intent

Run your agents like a real team meeting, by voice: open the office, press
Meet, see every agent on screen, talk, and the agent you name answers out
loud while the others listen. With the camera on, the agent that answers
also sees you. It is the "automate everything by chat or voice, dead
simple" direction, applied to the office.

## What exists today (build on it, do not copy it)

- **Talk** (`static/agent-chat.js`, 2026-10-28): browser speech recognition
  in, answers read out, then it listens again by itself (`listen`,
  `listenAgainSoon`, `sayNewAnswers`, `playNext`, `TALK_MS`). Reading goes
  through Open WebUI's `/api/v1/audio/speech` (ElevenLabs) with each
  agent's voice (`voiceFor`). The mic stays shut while an answer is still
  coming or being read (`CONVO_WAITING`), so the agents' voices are never
  heard as the person. Firefox has no recognition and gets no mic button.
- **The room conversation**: `POST /tasks/agents/chat/send` with `agent=""`
  is the room, where every agent hears everything; answers arrive on
  `GET /tasks/agents/chat/stream` and render as `.am.agent[data-agent]` rows
  in an `.ap-thread`. The office dock already holds this.
- **Who answers**: `agent_routing.choose_speakers` (one ladder, pure):
  a yes/no to a waiting agent, "everyone" (team meeting), a name, a
  follow-on, a skill owner, a subject owner, else the whole room with
  each agent free to pass.
- **Pictures**: a picture sent with a message goes to the agents of that
  round (`routes_agent_chat._see_pictures` → `agent_attach.with_pictures`),
  held in memory, never stored, and described in the background
  (`_describe_later`, one GLM call) for later turns and for models that
  cannot see.
- **The agents' model**: all ten of my agents run on `z-ai/glm-5.3-flash`,
  which takes pictures (`agent_attach.SEEING_MODELS`). So the agent that
  answers sees a camera picture on its own model; no extra model is needed
  for the camera.
- **Piper**: free text to speech, in the tasks image at `/opt/piper/piper`
  with six voices (`video_voices.py`: alan, alba, amy, joe, lessac, ryan).
  Measured live 2026-12-03: a five second sentence in about 2 s, cold.

Approved 2026-12-03 ("exactly like that ... we build that"), with the
mockup at https://claude.ai/artifact/LD5EdMay4dTVi4bMzoV8Sw as the look.

## Decided with me (2026-12-03)

1. **A Meet screen inside the office** (option A). Not Open WebUI's call
   mode (one agent, outside the office), not a live voice and video model
   (paid per minute, and not my agents: no brief, skills, tools or memory).
2. **Who speaks**
   - A name: only that agent answers; the rest stay quiet.
   - "Everyone": each agent in turn (the existing team meeting).
   - Nobody named: the agent that owns the subject answers; if none does,
     **the host** answers, one agent, instead of the whole room. Host:
     the agent named Ada, else the first agent.
   - An agent talking is stopped with a tap, never by speaking over it.
3. **Free where it can be**: Piper voices for the meeting; speech
   recognition is the browser's (free). Agents keep their own model.
   ElevenLabs stays for Talk in the chat, unchanged.
4. **Camera**: off until pressed. When on, a still picture from it goes
   with each message the person sends in the meeting (spoken or typed).
   No live video, no stream.

## Goals

- A **Meet** button in the office top bar pops the meeting up as a modal
  over the office (a `<dialog>` opened with `showModal`). It closes ONLY on
  **End meeting**: Escape is refused (its `cancel` event prevented) and a
  click outside does nothing (asked for 2026-12-03). It NEVER scrolls
  (also asked): it fills the screen, the tiles shrink to fit it (columns
  and rows chosen so every tile gets the most room, again on resize and
  when Chat opens), captions keep a fixed two lines, and only the chat
  list scrolls inside its own panel. Checked in the mockup at 1280x800,
  1366x640 and 390x760:
  ```
  ┌──────────────────────── Meeting ────────────────────────┐
  │  ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐            │
  │  │  robot │ │  robot │ │  robot │ │ camera │            │
  │  │  Ada   │ │  Kai   │ │  Nora  │ │  You   │            │
  │  │listening│ │speaking│ │thinking│ │        │            │
  │  └────────┘ └────────┘ └────────┘ └────────┘            │
  │  Kai: your next meeting is at 3 PM...        (captions) │
  │       [ Mic ] [ Camera ] [ Chat ] [ End meeting ]       │
  └─────────────────────────────────────────────────────────┘
  ```
  One tile per agent of mine (robot face and name, as on the floor) and
  one for me (camera preview, or my initial when the camera is off). A
  tile says listening, thinking (its run is working) or speaking (its
  answer is being read). Captions show what is being said. Chat opens the
  same conversation as text, where approvals and plan cards appear.
- Mic on: the Talk loop, hands free, in the room conversation.
- Answers read in Piper voices, one at a time, in order. Each agent always
  gets the same voice, chosen from the six by a stable hash of its id (so
  adding or deleting an agent moves nobody else's voice); an agent named
  Ada gets amy. Women's voices: alba, amy, lessac; men's: alan, joe, ryan.
- In the meeting every answer is read out, typed or spoken (the dock's
  rule that typing turns reading off does not apply inside it).
- Mic on stays on until I press it off: silence does not end the
  meeting's listening (the dock's 8 s idle stop does not apply inside it).
- Choosing each agent's voice (asked 2026-12-03: "the user can select
  voices ... for the agents"): on a tile, the voice name opens a small
  picker of the six Piper voices, each with Play (the existing preview
  clips, `static/voices/<id>.mp3`, so no synthesis to listen). The choice
  is saved on the server per person and agent, so it is the same on every
  device; with none saved, the automatic voice above. The speech route
  reads the saved choice. Only the meeting's voices: Talk in the dock
  keeps its own.
- Pictures and files (asked 2026-12-03): the meeting's Chat has the same
  attach button as the office chat (a picture, a PDF or a text file,
  `agent_attach` rules and caps unchanged). An attached picture goes to the
  agent that answers, which sees it, and is described into the
  conversation as today, so later turns know it. Only camera stills skip
  the description.
- Camera on: each sent message carries one JPEG still (the same size cap
  as an attached picture, `PIC_EDGE`) through the existing picture path.
- End meeting stops listening, stops reading, and turns the camera off (every
  track stopped, so the browser's camera light goes out).
- The meeting is the room conversation, so it is saved and can be read
  back in the dock afterwards.

## Non-goals

- Minutes of a whole Meet session. Minutes today needs two or more
  answers to one message, which a host-led meeting rarely has; minuting a
  session from open to End meeting is its own change (later, if asked).
- Plan cards in a meeting (they are text, never read aloud).

- Live video, or the AI watching continuously.
- More than one person in a meeting; meetings in Discord or Slack.
- Replacing ElevenLabs in Talk, or Open WebUI's read-aloud.
- Interrupting an agent by voice.

## Anti-goals (it fails even if it "works" when)

- Agents talk over each other, or one hears another as the person.
- The camera turns on, or a picture is sent, without me pressing Camera.
- A camera picture is kept anywhere after its round (database, disk, log).
- Nobody-named speech makes all agents answer in turn (seven waits by
  voice).
- Opening Meet changes how the office chat or Talk behave outside it.

## Server changes

1. **Host rung** in `agent_routing.choose_speakers`: a `host` argument
   (default None, so every caller is unchanged). When given, the final
   rung returns `[host], False, ROUTE_HOST` instead of the whole room.
   Everything above it (yes/no, everyone, names, follow-on, skill,
   subject) is untouched.
2. **The meeting flag**: `POST /tasks/agents/chat/send` takes `meet=1`.
   It is per message, so the same room conversation typed into from the
   dock behaves exactly as today. For a message with it, the round that
   answers it:
   - passes the host to `choose_speakers`;
   - sends a collective greeting ("hi team", `ROUTE_COLLECTIVE`, every
     agent free to pass) to the host too; only an explicit ask for
     everyone's answer (`calls_a_meeting`, `ROUTE_MEETING`) goes round the
     table;
   - asks neither Jev (`_jev_choice`) nor the lead's plan triage
     (`agent_job_triage`) for a host-answered message: two model calls
     before anyone speaks is too slow by voice, and a plan card is never
     read aloud. The host can still ask a colleague (`ask_colleague`).
     A named agent, a subject owner and a skill owner are unchanged;
   - routes on the person's own words only: a camera still's attachment
     block is left out of the text the ladder reads, or its words ("data
     from the file") send the turn to the Drive agent and stop a spoken
     "yes" from counting as a yes. Only camera stills: other attachments
     route as today (that dock behaviour is its own card).
3. **A camera picture is not described**: a file the meeting marks as a
   camera still is held for its round like any picture but skips
   `_describe_later`; the stored message says it had a camera picture.
   Saves a model call per spoken turn, and a picture of a person's face
   is not written into the record.
4. **Speech**: `POST /tasks/agents/speech` with `{text, voice}`, signed in
   as usual, returns audio of `text` in that Piper voice. The page sends
   the agent's chosen voice, or its automatic one (the rule lives in one
   place, the meeting module), so the server needs no roster or name
   (plan ruling, 2026-12-03). Text
   capped at 1200 characters (`SPEAK_MAX_CHARS`). Piper runs with no
   shell (argument list, text on stdin), a timeout, and at most one at a
   time per process (the box has 3.8 GB). An unknown voice gets the default voice.

## Page changes

- `office.html`: a Meet button in `#brain-actions`.
- A new module (`static/office/js/meet.js` plus its CSS) draws the screen
  and owns the camera. It holds a room composer and thread of the same
  classes the dock uses, so `agent-chat.js` listens and reads in it with
  no copy of that logic; the thread is the captions and the Chat panel.
- `agent-chat.js` gains small hooks, all off unless the meeting's thread
  or composer is marked as the meeting, so the dock and the agents page
  are unchanged:
  - where answers are read: the meeting's thread reads through
    `/tasks/agents/speech` instead of `/api/v1/audio/speech`;
  - read every answer: typing does not turn reading off in the meeting;
  - keep listening: the idle stop does not end the meeting's listening;
    only the Mic button or End meeting does;
  - a frame to attach: before a send from the meeting's composer, if the
    camera is on, one still is added as a file marked as a camera still,
    and the send carries `meet=1`;
  - it tells the page which agent is being read now (an event), so the
    tile can say speaking.
- Thinking comes from the office's own agent events (an agent whose run
  is working).

## Constraints

- Speech recognition needs Chrome or Edge; elsewhere the meeting works
  by typing in Chat, and the Mic button is not shown.
- The camera needs the browser's permission; a refusal leaves the camera
  off with a line saying so, and the meeting goes on by voice.
- Phone width: tiles two across, controls stay on screen.
- Every new route authenticates like the chat routes; nothing reaches
  another person's agents or conversation.
- The tasks image already has Piper; no new service, no compose change,
  no `.env` change.

## Tests the change must carry

- `choose_speakers`: with a host, nobody named gives the host alone;
  names, everyone, yes/no and subject owner give what they give today;
  without a host, nothing changes.
- `/chat/send` with `meet=1` uses the host; without it, it does not.
  With it: "hi team" goes to the host alone, "everyone answer" goes round
  the table, Jev and plan triage are not asked for a host turn.
- A camera still reaches the round and is never described or stored, and
  its block does not change who answers: with a still attached, "yes" to
  a waiting agent is still a yes, and a plain question still goes to the
  host, not the Drive agent.
- `/tasks/agents/speech`: voice per agent fixed, text capped, Piper
  called with no shell, a failure is an error status and not a hang, and
  another person's agent is not reachable.
- Browser: the meeting never scrolls at desktop or phone size with ten
  agents (its scroll height equals its height), Chat open or shut.
- Browser: Meet opens as a modal; Escape and a click outside leave it
  open, End meeting closes it; tiles for each agent; Camera calls
  `getUserMedia` only when pressed and End meeting stops every track; a send
  with the camera on carries one picture, with it off none; reading goes
  to the speech route only inside the meeting; the dock's Talk still uses
  `/api/v1/audio/speech`; a typed message in the meeting is read out, in
  the dock it is not; the meeting keeps listening past the idle time, the
  dock does not.
- A voice per agent does not change when another agent is added.

## Calls I made after the builder check (2026-12-03)

The builder check raised seven points. None needed a new decision from
the requester; each is settled above as follows:

1. Host turns skip Jev and plan triage (speed by voice; plan cards are not
   read aloud). Names, subject and skill owners unchanged.
2. Every answer is read in the meeting, typed or spoken.
3. Minutes of a whole meeting is a non-goal for now.
4. A collective greeting goes to the host in a meeting; only an explicit
   "everyone answer" goes round the table.
5. The meeting's mic stays on until pressed off.
6. Camera stills are left out of the routing text, in the meeting only;
   the same issue with other attachments in the dock gets its own card.
7. Voices come from a hash of the agent id, so they survive roster
   changes, with Ada on amy.

## Left to the builder

File layout of the meeting module, tile styling within the office's
tokens, caption length, how the speaking event is named, and the exact
voice order beyond the rule above.
