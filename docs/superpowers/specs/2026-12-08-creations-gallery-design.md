# Creations gallery (short design and plan)

2026-12-08. Approved in the conversation.

## Intent

The Creations page works like a gallery: tiles to make something new, a real
preview on every card, and a box on an open one to ask for a change.

## What

- Kinds: slides, doc, sheet, design, data, whiteboard, page. `kind` is already
  free text, so there is no migration.
- A doc, a sheet and a whiteboard are edited by hand. For those the model writes
  only the content (an `<article class="doc">`, or JSON in
  `<script id="aiui-data">`), and our own editor (`creation_kit/`) shows it, so
  editing never depends on code a model wrote. They can also start blank.
- A hand edit is kept in the creation's `data` under `aiui-edit:<version>`. A
  change asked for later starts from the edited content (`page.with_edits`), so
  nothing typed is lost; the new version has its own key.
- Previews are the thing itself in the same locked frame, loaded when the card
  is in sight and dropped when it is not. They never save.

## Approaches

- **Our own small editors in the locked frame (picked).** No outside code.
- Outside office apps (OnlyOffice, Excalidraw). Too heavy for the server.
- The model writes each editor. Different every time, and edits are lost on
  the next change.

## Not in this version

Sharing, and export to Word or Excel.

## Plan

1. `creation_page.py`, `creations.py`, `routes_creations.py`: kinds, edits, blank.
2. `creation_kit/`: doc, sheet, board.
3. `static/creations.html`: gallery, composer, ask box.
4. The chat tool: the new kinds. Then tests, deploy, live check.
