# Spikes for the fleet view

Throwaway code from four spikes run on 2026-12-23. It lives on this branch only and is never
merged. The verdicts are in `docs/research/spike-*.md`, and the design that uses them is
`docs/design.md`.

| Folder | Spike | Verdict |
| --- | --- | --- |
| `a/` | Live events from Claude Code: a polling collector and a sleep watcher | `docs/research/spike-a-claude-live.md` |
| `b/` | An Antigravity observe adapter, with a placeholder fixture | `docs/research/spike-b-antigravity-observe.md` |
| `c/` | Three live view prototypes and the fixture they share. Open an `index.html` from disk | `docs/research/spike-c-view-bakeoff.md` |
| `d/` | Delegation to a contained Antigravity worker: runner, sandbox, safe git, and a hostile workspace | `docs/research/spike-d-delegation.md` |

Nothing here is linted, typed, or tested, and none of it is imported by vigil. The fixtures hold
structure, names, counts, and times only, with every name replaced by a placeholder.
