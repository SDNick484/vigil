# Architecture decision records

One decision per file. A record is short: what was decided, why, and what it costs. The design that
ties them together is `docs/design.md`.

Status words: **Accepted** means the owner decided it. **Proposed** means the designer made the
call and it awaits the owner's approval of the design.

| # | Decision | Status |
| --- | --- | --- |
| [0001](0001-extend-vigil.md) | Extend vigil instead of building a separate app | Accepted |
| [0002](0002-lead-delegates.md) | The lead agent hands out work; observation is the foundation | Accepted |
| [0003](0003-event-log.md) | An append-only event log with borrowed names | Proposed |
| [0004](0004-harness-adapters.md) | Harness adapters declare what they can observe and control | Proposed |
| [0005](0005-outbox.md) | A collector outbox that the hub's cursor drives | Proposed |
| [0006](0006-hub-storage.md) | Hub history in SQLite, with detail that expires | Proposed |
| [0007](0007-live-view.md) | Server-sent events and a layout computed on the server | Proposed |
| [0008](0008-native-hub.md) | The hub stays a native OpenRC service, not a container | Proposed |
| [0009](0009-control-stays-local.md) | Control stays on the dev machine; the hub only observes | Proposed |
| [0010](0010-delegate-from-cli.md) | Delegation runs from the CLI, in an isolated clone | Proposed |
| [0011](0011-human-gate.md) | The human gate: policy at hand-off, the owner at the edges | Accepted |
| [0012](0012-redaction.md) | Content stays on the machine; redaction at the collector | Proposed |
| [0013](0013-untrusted-results.md) | A worker's output is untrusted input | Proposed |
| [0014](0014-antigravity-second.md) | Antigravity is the second adapter, driven over ACP as a worker | Accepted in part |
| [0015](0015-containment.md) | vigil contains a worker itself, and approves no command for an uncontained one | Proposed |
