# ADR 0015: vigil contains a worker itself, and starts none that it cannot contain

Status: Accepted (2026-12-23), with the design. Raised by an independent review of the design.
Tested in spike D, which confirmed the approach and changed point 2. ADR 0017 holds the changes.
Point 4 was reversed by the owner on 2026-12-30: vigil refuses to run a worker uncontained.

## Context

The human gate (ADR 0011) answers a worker's requests by policy: edits inside the workspace, and
commands on an allowlist such as `pytest`. Those two rules together allow anything. A worker can
write a test file and then run the tests, and the test file runs as the owner's user with no
request to the owner. Better permission requests do not help, because both requests are within
policy.

The first draft relied on Antigravity's own sandbox, which is undocumented in detail and untested.

bubblewrap builds an unprivileged sandbox from Linux namespaces. It is not installed on the
research machine. Unprivileged user namespaces are available there.

## Decision

1. `vigil delegate run` starts the worker inside a bubblewrap sandbox of vigil's own making.
2. Inside it: the workspace is writable, the worker's own harness home is writable, system
   directories are read-only, and the rest of the owner's home directory is absent.
3. The network stays open. The worker needs its model.
4. **A worker that is not contained gets no command approved by policy.** Every command waits for
   the owner. The result and the live view mark the run "uncontained".
5. vigil does not depend on the worker's own sandbox. Where one exists, it is a second layer.

## Consequences

- An allowlisted command can run the worker's code, and that code can reach only the workspace, the
  worker's harness home, and the network.
- Delegation gains a dependency on dev machines: bubblewrap, and unprivileged user namespaces.
- A contained worker can still read its own harness's credentials and send what it can read to any
  host. Containment limits reach. It does not stop exfiltration of what remains in reach.
- A repository that needs tools from the home directory (a user-level toolchain, a package cache)
  needs explicit read-only binds in the policy. Each one widens the sandbox, and the policy shows
  it.
- Whether `agy` works inside the sandbox is unknown. If it does not, delegation still runs, slowly,
  with the owner approving every command, unless the owner decides it should refuse instead.

## Alternatives

- **Rely on the worker's sandbox.** Different for every harness, and unverifiable for a closed one.
- **No command allowlist at all.** Safe, but a worker that cannot run tests without asking is of
  little use.
- **A container per worker.** Stronger isolation and heavier setup. bubblewrap gives most of it with
  one small binary and no daemon.
- **A separate OS user for workers.** A real boundary, but it needs root to set up and complicates
  harness sign-in.

## After spike D

- `agy acp` ran inside bubblewrap in 14 runs. A test file that a worker wrote and ran under the
  allowlist could not reach outside the sandbox.
- **Point 2 is replaced.** The worker gets a private harness home, not the owner's (ADR 0017).
- **Point 3 needs a limit.** An open network includes the machine's own loopback (ADR 0017).
- **Point 4 is weaker than it reads.** An uncontained worker reads and writes under `/tmp` without
  raising a request. Spike D recommends refusing to run uncontained. The owner decides.

## Decided on 2026-12-30

- **Point 4 is reversed.** bubblewrap is a requirement of delegation. When it is missing or cannot
  start, vigil says so, with the command that installs it, and starts no worker. There is no
  uncontained mode, so nothing marks a run "uncontained".
- **Point 3 has its limit.** The sandbox gets a network of its own, without the machine's loopback
  (ADR 0017).
- `vigil.delegate.sandbox` builds the command line, and `vigil doctor` starts a sandbox to say
  whether containment works on a machine.
