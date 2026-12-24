# Research: from session monitor to agent fleet view

Phase 1 discovery for extending vigil to observe, and later coordinate, AI coding agents across harnesses. Written on 2026-12-23 by parallel research agents, read-only, and synthesized in `04`. Every claim about a harness is tagged with how it was checked; treat anything tagged UNVERIFIED, or checked from docs only, as a hypothesis.

| File | What it answers |
| --- | --- |
| [01-vigil-audit.md](01-vigil-audit.md) | What vigil does today, what is specific to Claude Code, and the refactors a second harness needs |
| [02-workspace-study.md](02-workspace-study.md) | What to borrow, adapt, or skip from Hormesis Workspace, and how to reuse Apache-2.0 code properly |
| [03a-inventory-claude-code.md](03a-inventory-claude-code.md) | What Claude Code 2.1.355 leaves on disk and exposes, checked against the installed binary |
| [03b-inventory-codex-gemini-opencode.md](03b-inventory-codex-gemini-opencode.md) | Codex CLI, Gemini CLI, Antigravity CLI, and opencode |
| [03c-inventory-other-harnesses.md](03c-inventory-other-harnesses.md) | Aider, Goose, Grok Build (formerly Cursor's agent), Pi, and a lighter sweep of eleven more |
| [04-capability-matrix.md](04-capability-matrix.md) | One matrix: how each harness can be observed and driven, and what is not possible |
| [05-standards-protocols.md](05-standards-protocols.md) | MCP, A2A, ACP, and OpenTelemetry: what is implemented today, and two recommendations |
| [06-prior-art.md](06-prior-art.md) | Existing tools, what already covers this, and where the gaps are |
| [07-session-profile.md](07-session-profile.md) | Aggregate numbers from real session history on one machine, for sizing |

Limits that apply to all of it: one machine was sampled, only Claude Code, Antigravity CLI, and opencode were installed, and nothing was observed in a real interactive terminal session.
