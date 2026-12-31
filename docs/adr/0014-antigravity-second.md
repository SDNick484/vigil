# ADR 0014: Antigravity is the second adapter, driven over ACP as a worker

Status: Accepted (2026-12-23). The owner chose Antigravity as the first worker and approved driving
it over ACP with the design. Spikes B and D confirmed both halves with `agy` 1.6.4 and changed two
points, noted at the end.

## Context

The research rated opencode the easier harness to observe: it reports approvals and questions over
a local API. Antigravity CLI (1.6.3 was checked) has no documented waiting signal for a session in
a terminal, other than data piped to the owner's one status line command. Its shared server uses a
private protocol.

The owner wants Antigravity as the first worker. For a worker, observability is different: vigil is
the parent process.

Antigravity's plain headless mode (`agy -p`) denies unapproved tools quietly and still exits 0, and
it rejects permission answers over its stream. `agy acp` speaks the Agent Client Protocol over
standard input and output and forwards permission requests to its client.

## Decision

1. Antigravity is the second adapter.
2. **Observe:** read its JSONL transcripts and presence files only. A session the owner runs in a
   terminal shows history and whether it is running. Its waiting state is `unknown`, and the UI
   says so.
3. **Launch:** drive `agy acp` as a child of `vigil delegate run`. Permission requests arrive at
   vigil and are answered by policy or by the owner.
4. The ACP client dependency sits in an optional extra, so the hub never installs it.
5. Never open Antigravity's SQLite files in place, never call its private server, and never use the
   owner's status line slot without being asked.

## Consequences

- A worker's state is exact, because vigil sees every request and every update.
- An Antigravity session in a terminal is a second-class citizen in the "needs you" list until the
  owner opts into a status line bridge, which is not in v1.
- Antigravity ships almost daily and has no public source. The adapter will drift, and the drift
  counts exist to show it.
- The same launcher should work for opencode and other ACP agents later, with their own quirks.

## Alternatives

- **opencode first.** Better signals, but not what the owner asked for. It is next.
- **`agy -p` with a permissive mode.** Simple, but the choice is between quiet denial and skipping
  permissions entirely.
- **The private server.** Undocumented, and its token grants control as well as observation.

## After the spikes

- **Point 2.** A waiting signal does exist on disk, in the summaries database, which also holds
  message text. The adapter still reads only transcripts, subagent link files, and presence locks.
  Whether it may also read that database, in memory and as an optional source, was left to the
  owner, who decided on 2026-12-25: yes, off by default (`harness.antigravity.read_summaries`,
  design section 17). A presence lock is read from `/proc/locks`. The lock file alone
  means nothing, because it stays after the process is gone.
- **Point 4.** No client dependency is needed. vigil's own ACP client is about 100 lines of
  standard library code, and refuses what it does not recognize. The published SDK works, and it
  drops fields that are not in its schema.
- `agy acp` forwards structured permission requests (66 seen). It does not ask about reads and
  edits inside the workspace, and it ends the turn when a request is denied.
- Antigravity updated itself from 1.6.3 to 1.6.4 during the spikes.
- Later, with a harness home made for the run, `agy` 1.6.4 did ask about an edit inside the
  workspace (2026-12-31). The policy allows it there by ADR 0011, point 4.
