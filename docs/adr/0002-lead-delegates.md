# ADR 0002: The lead agent hands out work; observation is the foundation

Status: Accepted (2026-12-23). The owner chose this in the brainstorm.

## Context

The owner works almost entirely in Claude Code and expects that to continue. The aim is to hand
bounded work to Antigravity, and later to opencode and local models. The session history showed
one harness in use, automatic permission mode, and three permission prompts in a month, so a pure
monitoring tool would mostly watch one harness.

Three shapes were put to the owner: the lead delegates, the owner dispatches from a page, or agents
message each other as peers.

## Decision

1. **North star:** Claude Code leads. From one place the owner hands bounded work to other agents,
   sees all of it on every machine, and knows whether it was worth it.
2. **The lead delegates.** A Claude Code session hands a task to a worker through vigil and reviews
   the result.
3. **Order of harnesses:** Claude Code, then Antigravity, then opencode and others.
4. **v1 cut:** event history, a harness seam with two adapters, delegation, a live view, a "needs
   you" list, a scorecard, and two bug fixes.
5. **Not now:** a peer mailbox, leases, a contention map, hand-offs across machines, approving from
   the hub, a free-form map, other harnesses, an OTLP receiver, A2A, and an MCP server.

## Consequences

- Observation is built first, because a hand-off nobody can see cannot be trusted.
- The Antigravity adapter moves ahead of opencode, although opencode is easier to observe.
- The contention map leaves v1. A separate workspace per task removes most collisions.
- No MCP server is needed for v1, so the shared MCP server code is not pulled in yet.
- The scorecard is what tells the owner which work is worth handing out.

## Alternatives

- **The owner dispatches from a page.** Kept for after v1. It reuses the same machinery.
- **Peers with a mailbox.** MCP tools are pull-only, and an idle agent never checks a mailbox.
  Nothing the owner described needs it.
