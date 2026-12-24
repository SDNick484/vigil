# ADR 0004: Harness adapters declare what they can observe and control

Status: Accepted (2026-12-23), with the design.

## Context

vigil assumes Claude Code in its schema, live state, resume, links, and templates. Harnesses differ
widely in what they expose. Claude Code reports a waiting session and its reason through a registry
file. Antigravity has no documented waiting signal for a session in a terminal, but reports
permission requests over ACP for a session its client started.

A view that treats a missing signal as "idle" would be wrong in the way that matters most.

## Decision

1. One `Harness` protocol at the seam between the scanner and the index: `detect`, `sources`,
   `parse`, `live`, and an optional `launcher` (`docs/design.md`, section 7).
2. Each adapter declares a `Capabilities` record. Views read it and say "cannot report waiting"
   where that is true.
3. `live()` returns `None` when it could not tell. `None` becomes `unknown`, never `idle`.
4. Each adapter states the harness versions its fixtures cover. Outside that range it still runs,
   the UI marks the version unverified, and drift counts show what changed.
5. Adapters read and never write under any harness home. They do not open a harness's SQLite files
   in place.
6. Observing and launching are separate. An adapter with no launcher is observe only.
7. Hooks are optional. vigil prints their configuration and the owner installs it.

## Consequences

- The existing Claude Code modules move under `vigil.harness.claude`, with no change in behavior.
- Sessions get a `harness` column and a compound key, which rebuilds tables on dev machines.
- A new harness is one package and one fixture folder.
- Format changes in a harness show up as drift instead of silently missing data.

## Alternatives

- **A base class with shared parsing.** Rejected: the harness formats share almost nothing.
- **One generic "JSONL tail" adapter with configuration.** Rejected: every harness needs its own
  rules for ids, subagents, and usage.
