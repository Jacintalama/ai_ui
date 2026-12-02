# Fewer Tool Rounds: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Agents ask for independent tools in one round, and every run
records its rounds.

**Spec:** `docs/superpowers/specs/2026-12-02-fewer-tool-rounds-design.md`

## Global Constraints

- The brief sentence is exactly: "When you need several things that do
  not depend on each other, ask for all of those tools in the same step,
  not one after another."
- The migration is idempotent and has a rollback.
- No em or en dashes.

## Review Focus

1. Dependent calls must not be encouraged together. The sentence says "do
   not depend on each other". (Task 1 test pins the exact words.)
2. A run with no completion records 0 rounds, never NULL, once usage
   exists. (Task 2.)

### Task 1: the brief asks for independent tools together

**Files:** `mcp-servers/tasks/agent_brief.py` (`_tools_sentence` `base`),
`mcp-servers/tasks/tests/test_agent_brief.py`.

- [ ] Test `test_the_brief_asks_for_independent_tools_together`: the exact
  sentence is in `agent_brief._tools_sentence(agent)` for an agent that
  reaches everything (meta without toolIds) and once in the built brief
  content.
- [ ] Watch it fail, add the sentence to `base`, watch it pass, run
  `tests/test_agent_brief.py`, commit.

### Task 2: every run records its rounds

**Files:** `agent_escalation.py` (`TurnUsage.rounds: int = 0`, `add()`
counts one), `agent_activity.py` (`finish_run` writes `rounds`),
`migrations/078_agent_run_rounds.sql` and its rollback,
`tests/test_fewer_tool_rounds.py`.

- [ ] Tests: `TurnUsage.add` twice gives `rounds == 2`, including when a
  completion has no usage dict. `finish_run`'s SQL (via inspect) has
  `rounds = :rounds`. The migration adds `rounds INTEGER` with `IF NOT
  EXISTS`.
- [ ] Watch them fail, implement, watch them pass, run the escalation and
  activity tests, commit.

### Task 3: ship and measure

- [ ] PR, merge by branch, deploy, check `\d tasks.agent_run` has `rounds`.
- [ ] After a few days, compare rounds and prompt tokens on cron runs with
  tools against the 20k baseline, and write it on the Trello card.
