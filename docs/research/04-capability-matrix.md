# Capability matrix: what each harness lets vigil see and drive

Synthesized on 2026-12-23 from the three inventory reports (`03a`, `03b`, `03c`) and the standards survey (`05`). Each cell is a summary; the evidence and its grade are in the source report.

**Evidence grades.** `binary`: checked against the installed program on the research machine. `source`: read in the project's source at a pinned version. `docs`: official documentation only. Nothing here was measured in a real interactive terminal session: the Claude Code probes were headless, and no prompt was run in any other harness. Latency figures for harnesses other than Claude Code are untested.

Installed on the research machine: Claude Code 2.1.355, Antigravity CLI 1.6.3, and opencode 2.6.6. Everything else is from source or docs.

## Tier 1: the harnesses worth an adapter first

### Observable

| | Claude Code 2.1.355 | Antigravity CLI 1.6.3 | opencode 2.6.6 | Codex CLI 0.180.0 |
| --- | --- | --- | --- | --- |
| Evidence | binary, disk, docs | binary, disk, docs; no prompt run | binary (help, one status query) and source; no prompt run, service never started | source and docs |
| Session store | JSONL per session, appended per record | JSONL transcript plus SQLite summaries | SQLite with an event log; schema is internal | JSONL rollout plus SQLite |
| Tail the store | About 0.2 s typical, early blocks of a long message can lag; highest detail; format declared internal | Per step; untested | Not advised; use the API | Per item; approvals are never written |
| Live state without any setup | `claude agents --json` and `sessions/<pid>.json`: `busy`, `idle`, `waiting`, plus `waitingFor`; under 0.1 s | None documented; the shared server's protocol is private | HTTP and SSE service on localhost, started on first use, found through `service.json` (URL and password); replayable event log (experimental endpoint) | App-server JSON-RPC on a shared socket (not available when its home is on a Windows mount under WSL2) |
| Hooks | Rich: tool start and end, permission request, subagent start and stop, stop, notification; tens of ms | Tool start and end, stop, pre-invocation; no permission event | In-process plugins: tool, permission, session | Tool start and end, permission request, stop, subagent start and stop |
| OpenTelemetry | Logs, metrics, beta traces; no start events; content redacted by default but account identity is not | None found | Logs and traces | Logs, traces, metrics |
| Headless event stream | `stream-json`, including task events for subagents | `stream-json` | `run --format json` | `exec --json` |
| Waiting on the human | **Strong.** `waitingFor` names the reason; the permission hook adds what is asked | **Medium.** Status line input has `tool_confirmation_pending` and `agent_state`; needs the user's status line slot | **Strong.** `permission.asked` and question events, plus pollable lists | **Strong** with setup: permission hook or app-server flags; nothing in files |
| Subagents | Own files with parent ids and depth; workflow agents in a separate folder | Own conversation with a parent id | Child sessions | Own thread with a parent id |
| Usage and quota | Plan percentages only through the status line or a hosted run; tokens in transcripts | `agy usage`, and the status line input | Tokens and cost; no vendor quota | Tokens and rate-limit state in rollouts |
| Not observable | Dialog options, unsent typing, cloud sessions, crash versus clean exit (inferred) | Approvals by hook, the shared server's events | Standalone and ACP runs, `run` while the service is down, missed ephemeral events | Approval waits from files |

### Controllable

| | Claude Code | Antigravity CLI | opencode | Codex CLI |
| --- | --- | --- | --- | --- |
| Headless run | Yes | Yes, multi-turn over stdin | Yes | Yes |
| Resume and fork by id | Both | Both | Both | Both |
| SDK | TypeScript, Python | Python | TypeScript | TypeScript, Python |
| MCP client (for a mailbox) | stdio, HTTP | stdio, HTTP | stdio, HTTP | stdio, HTTP |
| Acts as an MCP server | Yes | None found | None found | Removed |
| ACP agent | Through an adapter | Yes, native; reopens saved conversations | Yes, native | Through an adapter |
| Message into a live session | Yes: per-session socket (format undocumented), channels (preview flag), Remote Control | No documented path | Yes: HTTP prompt, steer, or queue | Yes: `codex queue`, app-server |
| Answer an approval from outside | Yes, by a permission hook installed beforehand, or as the host | Only for sessions launched over ACP | Yes: HTTP reply | Yes: app-server client or hook |
| Wake an idle agent | Async hook, socket message, or channel | None found | HTTP prompt | `codex queue` |

## Tier 2: possible later, by observability

All from source or docs; none installed. Detail is in `03c`.

| Harness | Version | Store | Waiting signal | Live API | Inject or answer from outside | Adapter cost |
| --- | --- | --- | --- | --- | --- | --- |
| Grok Build (formerly Cursor's agent) | docs 2.x, source 1.0.45 | JSONL events | `permission_requested` record; notification hook | `agent serve` (WebSocket) | Internal leader socket, off by default | Medium; public source lags the product |
| Qwen Code | 0.31.0 | JSONL plus pid file | Notification and permission hooks | `qwen serve` (HTTP, SSE; no auth on loopback by default) | Yes: inbox socket or input file | Low |
| Copilot CLI | 1.0.129 | JSONL event log | Notification kinds for prompt, dialog, and idle | ACP over TCP | Yes, permission hook | Medium |
| Goose | 1.64.0 | SQLite | Stop hook; pending row inferred | `goose serve` | Only as the owning ACP client | Low for history, weak live |
| Pi | 1.11.0 | JSONL v3 | Turn stop reason; extension events | RPC over stdio | Yes, by extension | Low |
| Crush | 1.1.0 | SQLite per project | Permission hooks; server event | HTTP and SSE on a Unix socket, opt-in | Yes, server mode | Medium |
| Kilo CLI | 7.11.3 | SQLite (opencode fork) | Permission and question events | `kilo serve` | As opencode (inferred) | Low once opencode exists |
| Gemini CLI | 0.74.1 | JSONL with patch records | Notification hook | None | None found | Skip: individual access moved to Antigravity |
| Factory Droid, Kiro CLI, Cline CLI, Junie CLI | various | Undocumented or partly read | Hooks in some | Varies | Varies | Unknown; closed or thinly documented |
| Amp | closed | No local store documented | None found | None | None | Poor |
| Aider | 0.86.2 | Markdown per repo | Notification command only | None | None | Hopeless for live state; no commits since May 2026 |

## Common denominators

- **Every harness but Aider is an MCP client.** A tools-only MCP server is the one coordination surface that reaches all of them. It is pull only: an agent sees its mailbox when it chooses to call a tool.
- **opencode's one service password grants both observing and control**, and several of its read-looking commands start the service. A collector should read `service.json` and call HTTP directly, and vigil must not pass that password on.
- **No standard wake.** Nothing showed an idle agent being woken by an ordinary MCP notification. Waking is per harness: a socket or async hook for Claude Code, HTTP for opencode, `codex queue` for Codex, and nothing documented for Antigravity.
- **Hooks shaped like Claude Code's are widespread**, and eight harnesses have one for a pending approval. Two harnesses also load Claude Code's own hook settings, so a hook receiver must identify which harness is calling.
- **ACP is nearly universal for sessions its client launches**, and useless for watching a session started in a terminal.
- **OpenTelemetry is a history and cost feed, never a live one.** Spans export when they end, so "blocked on the user now" cannot be seen through it.

## Not possible, as far as this research found

1. Watching another vendor's cloud or remote sessions from local files.
2. Seeing the exact options of an open dialog, or text the user has typed but not sent.
3. A pending Claude Code permission prompt from the transcript alone. The registry shows it; the transcript does not.
4. A pending Codex approval from its files. It needs a hook or the app-server.
5. Subscribing to Antigravity's shared server. Its protocol is private.
6. One push mechanism for all harnesses. Claude Code channels need the older MCP protocol revision and MCP Events need the 2026-07-28 one, so a single server entry cannot serve both.
7. Attaching ACP to a live session that something else started.
8. Any hook-based signal without the owner installing the hook. vigil does not write under a harness's home, so it can print the configuration but not apply it.
9. Telling "finished" from "waiting for my reply" with certainty. Both are `idle`; the rest is a classifier.
