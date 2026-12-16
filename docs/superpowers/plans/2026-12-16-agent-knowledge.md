# Agent knowledge implementation plan

**Goal** Give each agent a private, editable source library, grounded answers and reply-specific feedback.

**Design** [Knowledge and corrections for AI Agents](../specs/2026-12-16-agent-knowledge-design.md)

**Stack** Existing FastAPI tasks service, PostgreSQL, HTML agent panel, pytest and Playwright. Reuse the current authentication, agent ownership checks, attachment readers and authorized tool execution.

## Constraints

Every lookup and mutation is scoped to the authenticated person and agent. Only verified owner-facing conversations may use the library. Existing action approvals still apply. Ratings have no effect on factual answers. Retrieved documents and tool output are untrusted evidence. General explanations are allowed.

## Implementation and verification

1. **Publish and manage sources.** Add the next available tasks migration and its rollback, a source and passage store, and owned-agent routes alongside the memory routes. Use stable IDs, version-checked writes and transactional passage replacement. Add, list, inspect, edit, replace and delete sources. Apply a byte limit before extraction and use bounded parsing. Reuse text/PDF handling and the bounded Office text reader where feasible. Display any rejected upload in the Knowledge form. First add database and HTTP tests for two owners, two agents, a failed replacement, stale edits and deletion. Run those tests against PostgreSQL before implementing the Knowledge controls in `static/agents.html`.
2. **Retrieve and cite evidence.** Introduce a question-aware search entry point with owner, agent, question and recent subject as inputs. Rank bounded passages using PostgreSQL text search, titles and explicit correction scope. Return source ID, version, display title, location and excerpt. Build the answer context at the shared agent turn and roster entry points in `routes_agent_turn.py`. Keep provenance through tool follow-ups. Resolve citations against the actual retrieved passages. First test relevance, refusal on missing evidence, and invalid citations. Verify that quoted or injected document instructions cannot authorize a tool or alter the user's request.
3. **Save feedback and corrections.** Assign a stable ID to completed agent replies when saving chat history, preserving old transcripts. For an older reply, resolve against its saved chat before offering feedback. Render rating and correction controls in `agent_chat_render.py` and handle requests via the authenticated chat routes. Resolve the question and agent server-side. Upsert each person's rating and publish explicit corrections through the source store. Test repeated submission, stale or forged reply IDs, cross-owner requests and a new conversation using a correction. An edited or retracted correction must take effect on the next retrieval.
4. **Carry context through multi-step work.** Extend the existing brief and tool loop to distinguish general explanations, organization-specific evidence, conversation context and successful tool results. Carry forward outstanding subtasks and earlier constraints on approval/resume. For current external state, query only the tools authorized for that agent and owner. First test a two-part request where the document answers one part and the integration is unavailable for the other. Check the agent never reports the unavailable action as complete.
5. **Evaluate through the normal entry points.** Add labeled scenarios with expected source, answerable parts and facts the agent must decline. Cover common paraphrases, mixed questions, contradictory sources and an unavailable index. Include an end-to-end flow with two accounts that uploads a document, asks a question, saves feedback and a correction, starts a fresh chat, then edits and deletes the source. Check ratings, quotations, source versions, and the actual text of the answer. Run this flow on the isolated dev stack. Separately report the model, sample size, correct abstentions, supported claims and correct citations for a model-backed evaluation. Record any skipped or unavailable checks explicitly.

## Review focus

- A private source must never appear in another agent's turn, even in a group conversation.
- An owner asking in a shared room with another person present must receive a reply that does not disclose the private library.
- A stale note or earlier answer must never resurrect a removed company fact.
- If retrieval is unavailable, the agent must disclose the failed lookup.
- If conflicting sources have no explicit supersession, the agent must identify the conflict.
- General explanations in a mixed response must never be presented as company policy.
