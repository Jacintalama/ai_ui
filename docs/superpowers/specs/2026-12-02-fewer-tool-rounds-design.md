# Fewer tool rounds (short design)

2026-12-02. Small change. Approved in the conversation ("sure" to option A).

## Intent

Make agent runs lighter and faster by spending fewer rounds. Measured on
cron runs since 2026-11-27, when Jev started picking a cron's tools: a run
that uses no tools sends 3.8k prompt tokens, and a run that uses tools sends
20k on average across about 3 calls. The difference is rounds, not tool
descriptions. Each round resends the brief and every earlier result (up to
6,000 characters each), and models often call independent tools one at a
time: an inbox cron called search_emails, then list_important_emails, then
list_recent_emails, in three rounds. Everything runs on free models, so the
gain is speed and less pressure on the free pool, not money.

## Goals

1. The shared brief (agent_brief, which every surface uses: main chat,
   cron, Discord, agents) tells the agent to ask for independent tools in
   one step. The tool loop already runs every call in a round.
2. Every run records how many rounds it took: `TurnUsage.rounds`, counted
   per completion that answered, written by `finish_run` to
   `tasks.agent_run.rounds` (migration 078). With it, the effect is seen
   in rounds, not only in tokens.

## Non-goals

- Running a round's calls at the same time. They still run one after
  another; that is a separate speed change.
- Shrinking old results in later rounds (option B). Measure first.

## Approaches

- **A. Ask for independent tools together (chosen).** One sentence, every
  surface, low risk. The model may ignore it, which the rounds column
  will show.
- B. Shrink earlier tool results in later rounds. Saves more, but a later
  call often needs an id from an earlier result, so it risks breaking
  multi-step jobs. Deferred.
- C. Force a cap on rounds. Rejected: a job that needs four dependent
  steps would fail instead of finishing.

## Success

On cron runs that use tools: rounds per run go down, and average prompt
tokens go below the 20k baseline. Read from tasks.agent_run after a few
days of runs.
