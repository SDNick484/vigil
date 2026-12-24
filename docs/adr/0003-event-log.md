# ADR 0003: An append-only event log with borrowed names

Status: Accepted (2026-12-23), with the design.

## Context

vigil replicates state: each push replaces the last snapshot. Nothing records what happened between
two snapshots, so there is no history, no timeline, and no way to backfill.

Two published vocabularies exist. The OpenTelemetry GenAI conventions (v0.1.0) have careful names
for models, tokens, and tools, but nothing in them is stable, and they have no name for "waiting on
a person". The Agent Client Protocol has the best words for session state: `running`, `idle`,
`requires_action`, and `unknown`. OpenTelemetry spans are also the wrong shape for a live view: a
span is exported when it ends, so a wait is reported after it is over.

## Decision

1. Store small, append-only events in SQLite and derive current state from them.
2. Use OpenTelemetry GenAI names where they exist, ACP's state words, and `vigil.*` for the rest.
3. Keep the borrowed names in one mapping table, and record the mapping version on every event.
4. Use explicit run and parent ids, not span nesting.
5. Record how each fact is known (`source`), and treat `inferred` as a different kind of fact.
6. Record when a thing happened and when the hub received it, separately.
7. Give every event a stable id derived from its source, so a second read produces the same id.
8. Carry no content: no prompts, replies, tool arguments, results, paths, or commands.

## Consequences

- An upstream rename changes one table, not the database.
- Views can show "waiting since 14:02" while it is still true.
- Exporting to an OpenTelemetry backend later stays cheap.
- Every adapter needs a mapping, because no harness follows the conventions consistently.
- A label a view needs must be produced on the machine and pass the redaction rules.

## Alternatives

- **Private names only.** Shorter and never broken by upstream. Rejected because the borrowed names
  already settle questions such as whether input tokens include cached ones.
- **OTLP as the wire format.** Rejected: it misses the waiting state, three harnesses emit nothing
  usable, and sleeping laptops need a durable queue anyway.
