# Architecture decision records

One decision per file. A record is short: what was decided, why, and what it costs. The design that
ties them together is `docs/design.md`.

Status words: **Accepted** means the owner decided it or approved it with the design. **Proposed**
means it awaits the owner.

| # | Decision | Status |
| --- | --- | --- |
| [0001](0001-extend-vigil.md) | Extend vigil instead of building a separate app | Accepted |
| [0002](0002-lead-delegates.md) | The lead agent hands out work; observation is the foundation | Accepted |
| [0003](0003-event-log.md) | An append-only event log with borrowed names | Accepted |
| [0004](0004-harness-adapters.md) | Harness adapters declare what they can observe and control | Accepted |
| [0005](0005-outbox.md) | A collector outbox that the hub's cursor drives | Accepted |
| [0006](0006-hub-storage.md) | Hub history in SQLite, with detail that expires | Accepted |
| [0007](0007-live-view.md) | Server-sent events and a layout computed on the server | Accepted |
| [0008](0008-native-hub.md) | The hub stays a native OpenRC service, not a container | Accepted |
| [0009](0009-control-stays-local.md) | Control stays on the dev machine; the hub only observes | Accepted |
| [0010](0010-delegate-from-cli.md) | Delegation runs from the CLI, in an isolated clone | Accepted |
| [0011](0011-human-gate.md) | The human gate: policy at hand-off, the owner at the edges | Accepted |
| [0012](0012-redaction.md) | Content stays on the machine; redaction at the collector | Accepted |
| [0013](0013-untrusted-results.md) | A worker's output is untrusted input | Accepted |
| [0014](0014-antigravity-second.md) | Antigravity is the second adapter, driven over ACP as a worker | Accepted |
| [0015](0015-containment.md) | vigil contains a worker itself, and approves no command for an uncontained one | Accepted |
| [0016](0016-adapters-poll.md) | Adapters poll; file watching is an optimization, never a dependency | Accepted |
| [0017](0017-private-harness-home.md) | A worker gets a private harness home, and loopback is closed before delegation ships | Proposed |
| [0018](0018-touches-stay-local.md) | File touches are local data, not events | Accepted |
| [0019](0019-listed-repositories-on-the-hub.md) | The map of a listed repository goes to the hub | Accepted |
