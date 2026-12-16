# Knowledge and corrections for AI Agents

## Answer policy

The owner chose to allow general explanations without a citation. A statement about this person's company, policies, people, or current work must be supported by a relevant user-provided source or successful authorized tool result. For a mixed question, answer each part independently. For example, explain how mileage reimbursement works, cite the handbook for the rate, and say when the handbook does not specify the filing deadline. Never imply the library was searched successfully if retrieval failed.

## What an owner can do

Each owned agent gets a Knowledge section alongside Memory. Add a titled note or a text-bearing PDF, plain text, Markdown or Word document. See what text the agent can use. Replace the file, edit a note or remove a source. Reject unreadable, scanned-only or oversized documents visibly and leave any previously published version available on failure. A file attached to a chat becomes durable knowledge only when the owner explicitly adds it.

Rate an individual completed agent reply as helpful or unhelpful, change the rating, or attach a written correction. Bind feedback to the authenticated owner's actual conversation, agent and answer. Show saved corrections in Knowledge with their question and scope. A newer edit of the same correction replaces it. A rating alone changes no facts. Corrections survive new conversations with this agent. Agent owners, including admins using their own agents, have the same experience.

## Retrieval and memory

Keep durable sources in PostgreSQL under the owner and agent. Index passages with stable source identity, version and location. Publish an update atomically. A new turn retrieves from current sources, using the current question and the relevant subject from recent turns. Carry applicable earlier instructions into multi-step tasks. Conversation summaries and model-generated memories are background context and cannot establish company facts. Ordinary room members and public website visitors do not inherit an owner's private library. An authenticated owner chatting privately with several of their own agents gets only the responding agent's sources for its turn.

An explicit correction scoped to the same subject takes precedence over an older document claim. Where other current sources conflict, surface the disagreement with citations and ask for clarification. Use live authorized tools for changing facts such as ticket status. Identify the integration and returned record. Keep permission checks and existing action approvals in force. If a tool is unavailable or fails, answer the supported parts and identify the outstanding step. No new external provider or access grant is required.

## Approaches

The chosen policy supports general questions while grounding organization-specific answers. Requiring a source for all factual replies would also prevent ordinary explanations when the library is empty. Reusing chat history alone loses provenance when history is shortened and cannot reliably withdraw a deleted source. Keep chat memory for continuity and use separately manageable, versioned sources as evidence.

## Acceptance scenarios

Test a supported fact, a paraphrase, an absent policy, an unsupported claim alongside a supported one, ambiguous or conflicting sources, an edit or deletion followed by a new turn, and a correction used in a fresh conversation. Include two users, two agents owned by one user, a disconnected integration, a tool response with no matching record, and a multi-step request with one unavailable answer. Check citation identity and whether each cited passage actually supports the claim. Distinguish a deterministic routing or storage check from a model-quality evaluation. Record unsupported claims, unsupported answers correctly declined, and citation accuracy on labeled examples.
