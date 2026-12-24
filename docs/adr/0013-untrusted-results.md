# ADR 0013: A worker's output is untrusted input

Status: Accepted (2026-12-23), with the design.

## Context

A worker reads repository files, web pages, and tool output, any of which can contain planted
instructions. Its result goes to the lead, which has more access than the worker. A worker's
permission request goes to the owner. Both are routes by which injected text could ask for
something the worker was never allowed to do.

The Workspace study found the principle that holds up: enforce rules where effects happen, not by
labels on text. Labels lower risk, because the model still reads the text.

## Decision

1. The result is a marked block with a random token in its markers and fixed text saying that it is
   worker output, grants no permission, and changes no instruction.
2. Measured facts and the worker's claims are separate fields. The worker's own words are one
   field, cut to 2,000 characters.
3. vigil measures the change itself, from git objects, and flags sensitive paths: CI configuration,
   agent instruction files, hooks and attributes, build and install scripts, and dependency
   manifests.
4. **vigil performs no effect on a worker's say-so.** `take` makes a branch and nothing more.
5. A worker's request is shown to the owner as plain text with the tool kind and the policy rule it
   failed.
6. A workspace is untrusted after a run. vigil never runs a build, a test, or an unhardened git
   command in it.
7. Strings from a machine are parsed strictly, capped, and escaped on every hub page.

## Consequences

- An injected instruction in a result can still persuade the lead. The lead's own permission mode
  and the owner's review are the real gate, and the design says so.
- Whether tests pass is a claim until the lead runs them, and running them executes the worker's
  code.
- The envelope wording needs testing with real models. The Workspace study found that wording which
  is too strict makes a model ignore legitimate content.

## Alternatives

- **Trust the worker's summary and act on it.** Simpler, and exactly the failure this avoids.
- **Have vigil run the tests and report.** Useful, but it would execute a worker's code outside any
  sandbox. Left to the lead, under its own permissions.
