# ADR 0017: A worker gets a private harness home, and loopback is closed before delegation ships

Status: Accepted (2026-12-30). The private harness home was tested in spike D and is adopted in the
design. The credential on vigil's loopback routes that act was approved on 2026-12-25, as the setting
`server.loopback_actions = "login"`, which delegation requires (#120). On 2026-12-30 the owner
decided to refuse uncontained runs, and to try the sandbox's own network namespace in addition to
that login. The namespace is built and UNVERIFIED (see the end).

## Context

ADR 0015 mounted the worker's own harness home into the sandbox, writable. Spike D ran that and
found three problems.

1. The owner's harness home holds the owner's MCP configuration, with credentials in it, and the
   worker could read it.
2. The same home holds folders that the harness loads code from: hooks and MCP server definitions.
   A worker could write there, and the owner's next unsandboxed session would run what it wrote.
3. The network is open because the worker needs its model, and that includes the machine's own
   loopback. vigil's existing resume and start routes accept loopback without a login, so a
   contained worker could ask vigil to start an unconfined session.

It also found that an uncontained Antigravity worker reads and writes under `/tmp`, outside the
workspace, without raising a permission request, and that under WSL2 it can run Windows programs.

## Decision

1. **Each run gets its own harness home**: an empty folder mounted where the owner's would be,
   with only the harness's sign-in files mounted into it, read-only. Tested in 13 runs.
2. The owner's skills, MCP servers, saved tool grants, and global rules are therefore absent from a
   worker. That is intended.
3. **Delegation does not ship with loopback open.** Proposed: give the sandbox its own network
   namespace with a user-mode helper that does not forward to the host, and require a credential
   on vigil's own loopback routes that act while delegation is enabled.
4. **Proposed: refuse to run without containment**, replacing point 4 of ADR 0015.

## Consequences

- A worker cannot read the owner's MCP credentials or plant code in the owner's harness home.
- The observe adapter never sees a worker's transcript, so it needs no rule to skip it.
- A worker can still read its own sign-in files and send them anywhere. That is unchanged.
- What happens when the sign-in must be refreshed during a run is UNVERIFIED, and the names of the
  sign-in files are undocumented.
- A network helper is one more thing to install on a dev machine, and that route is UNVERIFIED.
- Requiring a credential on loopback routes changes today's behavior for the owner's own scripts,
  which is why it is the owner's decision.

## Alternatives

- **Mount the owner's harness home read-only.** Still exposes the MCP credentials.
- **Leave loopback open and document it.** Every local service becomes reachable by whatever a
  worker is talked into doing.
- **Close only vigil's routes.** Covers vigil and nothing else on the machine.

## Decided on 2026-12-30

- **Point 3.** Both. The network namespace is made by `pasta` (the package `passt`), which starts
  bubblewrap in it. pasta connects the two loopbacks unless told not to, so vigil turns off port
  forwarding both ways and the address that leads to the host. Names are asked of an address that
  pasta answers, because the machine's own resolver often listens on loopback. `slirp4netns` was
  not chosen: it has to be attached to a sandbox that already runs, where pasta wraps a command.
- **Point 4.** Refuse. The same holds for pasta: without it no worker starts, so that a missing
  helper cannot quietly open loopback again.
- **UNVERIFIED until the owner runs `scripts/manual/probe_sandbox.py`:** that the namespace keeps a
  worker off the host's loopback, and that a harness reaches its model through it. If it cannot be
  made to work, delegation goes back to a shared network with the login as the only guard, by a
  change to this record.
- **What the namespace does not cover:** a service that listens on every address of the machine, by
  an address that the sandbox does not have itself, and the local network.
- The environment is emptied before pasta and bubblewrap start, not only for the worker. A process
  of bubblewrap's stays in the sandbox and keeps the environment that it was started with.
