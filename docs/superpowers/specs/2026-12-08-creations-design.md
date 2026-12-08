# Creations: things made in chat (short design)

2026-12-08. Approved in the conversation, presentations included.

## Intent

Ask in the main chat for a presentation, a page or a small tool. It is made,
shown inside the reply, saved under Creations in the left menu, and changed by
asking. Private to the person who made it.

## How

- The Creations tool (`make_creation`, `change_creation`, `list_my_creations`)
  asks `routes_creations.py`, which answers at once and writes the thing in the
  background: one model call, one HTML file (`creation_page.py`).
- The reply declares `[aiui-artifact]: #creation/<id>.<version>`; the chat shows
  `static/creations.html?id=..&v=..&embed=1` in that reply. The menu item shows
  the same page as a list.
- Every change is a new version. An older one can be put back.
- Slides are `<section class="slide">` at 1280 by 720. Our own player scales
  and turns them, so there is no outside code to trust.

## Safety

What is made is code a model wrote, so it never runs as the person:

- `iframe sandbox="allow-scripts"` with no same origin: no token, no chats.
- A policy in front of the document: nothing is loaded and nothing is sent.
- What it remembers (a tracker's rows) goes through our page to the owner's own
  row, 64 KB at most.

## Approaches

- **One model call and a locked frame (chosen).** About a minute, no subprocess.
- reveal.js or another open source slide kit. More than is needed, and outside
  code would have to be let into the locked frame.
- App Builder. Minutes, a folder in the repo, and a public address.

## Not in this version

Sharing by link, live data from connected apps, PowerPoint export.
