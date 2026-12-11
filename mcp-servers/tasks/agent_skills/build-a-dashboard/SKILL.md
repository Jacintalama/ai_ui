---
name: build-a-dashboard
description: Turn numbers into a dashboard someone can look at. Use when asked for a dashboard, a chart, a visual, or a report of figures.
allowed-tools: creations
metadata:
  tags: data, reporting
---

# Build a dashboard

## Steps

1. Establish the question it answers. A dashboard without one is decoration.
2. For pull requests in a named GitHub repository, call `make_github_pr_report`.
   It reads the person's connection and counts up to the newest 25 PRs by status.
   Ask for the owner/name if missing. For a time range, another filter or a
   different metric, confirm the available scope before making the report.
   If the read fails, relay the error to the person.
3. For figures already supplied in the conversation, build with `make_creation`,
   kind "data", and put every figure and its label in `what`: whoever
   makes it sees only that. It appears under your reply, so do not say
   it is done before the tool says it is being made.
4. Say what it shows and where the numbers came from.

## Rules

- Four figures that matter beat twelve that are available.
- Every number carries its source. A dashboard nobody can trace is a
  dashboard nobody trusts twice.
- If the data does not answer the question, say so instead of building
  something that looks like an answer.
