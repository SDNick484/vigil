# ADR 0001: Extend vigil instead of building a separate app

Status: Accepted (2026-12-23). The owner decided this before the research, on the condition that
the audit found no blocking reason. It found none.

## Context

The goal is to see AI coding agents across machines and harnesses, and to let a lead agent hand
work to others. vigil already indexes Claude Code sessions, pushes them to a hub, and serves pages
behind scoped credentials.

The audit (`docs/research/01-vigil-audit.md`) found that the parts that are hard to add later are
already sound: per-machine push credentials, access proxy verification, strict parsing of untrusted
input, argument lists with no shell, read-only incremental reading, a rehearsed Alpine deployment,
and 1,756 tests. It also found that the center of the new product is missing: there is no harness
concept, no event history, and no live channel.

## Decision

Build the fleet view and delegation inside vigil, on a long-lived branch, merged to `main` in steps
that each leave vigil working (`docs/design.md`, section 15).

## Consequences

- The security, deployment, and test work is reused.
- The Claude Code modules must move behind a harness seam before a second harness is added.
- The session shape is defined five times today and must become one schema first.
- Every step must keep the existing pages, API, push, and peers working. The owner uses them.

## Alternatives

A separate app would start clean, but it would have to rebuild the credential and deployment work
and would still need vigil's Claude Code reader.
