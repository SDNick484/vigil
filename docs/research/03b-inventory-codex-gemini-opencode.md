# Inventory: Codex CLI, Gemini CLI, Antigravity CLI, and opencode

Checked on 2026-12-23. Scope: what each harness leaves on disk, what it exposes for observation, and what it exposes for control.

## How to read this

**Codex and Gemini CLI are not installed in this Linux environment.** Their sections are docs-and-source research, and nothing about them was run.

**opencode 2.6.6 was installed after the first draft.** Its help pages, one status query, directory listing, and binary strings were then checked, along with the matching source tag. No service was started, no session was run, and no database was opened.

No section claims tested latency or tested end-to-end behavior.

**Antigravity CLI (`agy` 1.6.3) is installed.** It was inspected with its help output, read-only status commands, directory structure, and official docs. No prompt was run and no server was started. It is closed source, so source verification is not possible.

| Tag | Meaning |
|---|---|
| VERIFIED-SOURCE | Read in the source at the tag named in the section |
| VERIFIED-DOCS | Stated in official docs, read on 2026-12-23 |
| VERIFIED-DISK | Seen in the directory structure, key names, or enum values on this machine |
| VERIFIED-BINARY | Seen in the installed `agy` or `opencode`: help, status output, changelog, or strings in the binary |
| UNVERIFIED | Inferred, or not found. Test it before relying on it |

A tag at the start of a section or bullet covers what follows until another tag appears. "None found" means a search came up empty, which is weaker than proof of absence.

| Harness | Source checked |
|---|---|
| Codex | [openai/codex](https://github.com/openai/codex/tree/rust-v0.180.0) tag `rust-v0.180.0`, commit `cc8ab2ea` |
| Gemini CLI | [google-gemini/gemini-cli](https://github.com/google-gemini/gemini-cli/tree/v0.74.1) tag `v0.74.1`, commit `b562fd5b` |
| opencode | Installed 2.6.6 binary, plus [anomalyco/opencode](https://github.com/anomalyco/opencode/tree/v2.6.6) tags `v2.6.6` (commit `bd15a6c2`) and `v2.6.7` (commit `e78283a2`) |
| Antigravity | `agy` 1.6.3 binary, `agy changelog` (1.0.0 to 1.6.3), and [antigravity.google/docs](https://antigravity.google/docs) |

**Other AI tools on the Windows side (names only):** Antigravity app, Claude desktop app, Claude Code, GitHub Copilot, VS Code, Ollama, ComfyUI (not a coding agent), and a program entry named Qwen (purpose not checked). No Codex, Cursor, or opencode configuration was found there.

---

## 1. OpenAI Codex CLI

VERIFIED-SOURCE at `rust-v0.180.0` unless noted.

### Identity

- OpenAI, Apache-2.0, Rust. npm `@openai/codex` or a standalone installer script.
- 0.180.0 was released 2026-12-23 and 0.179.0 on 2026-12-17. Stable releases are roughly weekly, with many alphas between.
- Works with a ChatGPT login or an API key, and also Amazon Bedrock, GCP, custom providers, and local Ollama or LM Studio through `--oss`.

### On disk

Everything is under `$CODEX_HOME` (default `~/.codex`).

| Path | What it is |
|---|---|
| `config.toml`, `<name>.config.toml` | Config and profiles. A managed `requirements.toml` can also apply |
| `sessions/` (nested by date) `rollout-<timestamp>-<threadId>.jsonl` | Transcript, appended and flushed item by item during a turn |
| `archived_sessions/` | Archived rollouts. Cold files can become `.zst` (feature off by default) |
| `state_5.sqlite` | `threads` (path, cwd, title, sandbox, approval mode, tokens, git) and `thread_spawn_edges` (parent, child, status) |
| `logs_2`, `goals_1`, `memories_1`, `queue_1`, `thread_history_1` (`.sqlite`) | Other state. `CODEX_SQLITE_HOME` moves all of them |
| `thread-writer-locks/` | One lock file per thread |
| `app-server-control/app-server-control.sock` | Unix socket of the shared daemon |

- Rollout record types: SessionMeta, ResponseItem, EventMsg, TurnContext, Compacted, TokenUsageRecord, WorldState, InterAgentCommunication, and a few more (`history/src/lib.rs`).
- Useful SessionMeta keys: `id`, `session_id` (the root thread), `parent_thread_id`, `forked_from_id`, `cwd`, `originator`, `cli_version`, `source`, `agent_nickname`, `agent_role`, `agent_path`, `model_provider`, `history_mode`.
- There are two history modes, `legacy` and `paginated`, and they persist different event sets.
- MCP results and command output are cut at 64 KiB in durable history.

### Subagents

Each subagent is its own thread with its own rollout and `parent_thread_id`. The edge is also in `thread_spawn_edges`. The full tree can be rebuilt from disk.

### Observe

**File tailing.** Good fidelity for messages, tool calls, and token counts. **It cannot show an approval wait.** The persistence policy (`rollout/src/policy.rs`) never writes ExecApprovalRequest, ApplyPatchApprovalRequest, RequestPermissions, RequestUserInput, ElicitationRequest, ItemStarted, ExecCommandBegin, Error, hook events, or any delta. A function call without output could be a slow tool or a waiting human.

**Hooks.** Stable, on by default, and close to the Claude Code shape.

- Events: SessionStart, SessionEnd, UserPromptSubmit, PreToolUse, **PermissionRequest**, PostToolUse, PreCompact, PostCompact, SubagentStart, SubagentStop, Stop, Interrupt, PreModelRequest, and PostModelRequest.
- Configured in `config.toml`, `hooks.json` in a config folder, or a plugin. Hooks must be trusted first (stored hash).
- Handlers: command, mcp_tool, prompt, or agent, sync or async.
- Common payload keys: `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`, `permission_mode`, `turn_id`, `agent_id`, `agent_type`.
- PreToolUse can decide or rewrite input. **PermissionRequest can return the decision.** Stop can continue the turn.

**Notify program.** Legacy. One event only, `agent-turn-complete`, passed as the last argument.

**OpenTelemetry.** `[otel]` configures logs, traces, and metrics over OTLP HTTP or gRPC. Prompts (`log_user_prompt`) and agent responses (`log_agent_responses`) are opt-in. Repo-local config cannot set it.

**App-server.** JSON-RPC over stdio, unix socket, or WebSocket. This is the richest channel.

- The TUI attaches to, or starts, a shared daemon on the unix socket by default (`daemon_auto_start`). Exceptions include `--no-daemon`, `-c` overrides, `--profile`, and some provider setups.
- **WSL trap:** the shared daemon is also excluded when `CODEX_HOME` is on a Windows-mounted WSL filesystem. HOME is on such a mount here, so a default install would get no socket. Pointing `CODEX_HOME` at a native Linux path should avoid it (UNVERIFIED in practice).
- `codex app-server proxy` pipes stdio to the running socket, and the tool can generate TypeScript bindings.
- Notifications include `thread/started`, `thread/status/changed`, `turn/started`, `turn/completed`, `item/started`, `item/completed`, `thread/tokenUsage/updated`, and `account/rateLimits/updated`.

**Not observable:** approval waits from files, deltas from files, and embedded sessions through the shared socket.

### Waiting on the human

| Case | Signal |
|---|---|
| Approval | `thread/status/changed` with `active` and flag `waitingOnApproval`, or the PermissionRequest hook |
| Question or elicitation | Flag `waitingOnUserInput`, plus `item/tool/requestUserInput` or `mcpServer/elicitation/request` |
| Turn finished | `turn/completed`, the Stop hook, notify, or TurnComplete in the rollout |

### Control

- **Headless:** `codex exec --json`, with `--output-schema`, `--ephemeral`, and resume. Events: `thread.started`, `turn.started`, `turn.completed` (with usage), `turn.failed`, `item.started`, `item.updated`, `item.completed`, `error`.
- **Resume and fork:** `codex resume`, `codex fork`, and matching app-server methods.
- **Inject from outside:** `codex queue --thread <id|name> --message <text> [--resume]`, or `turn/start`, `turn/steer`, `turn/interrupt`, and `thread/inject_items`.
- **Answer an approval from outside:** requests go to every client subscribed to the thread, and pending ones are replayed after `thread/resume`. Exceptions are managed checkpoints that require a human and user-verification prompts. Read in source, not tested live.
- **SDKs:** TypeScript and Python, in the repo.
- **As an MCP server: removed.** `codex mcp-server` went away in [PR #42993](https://github.com/openai/codex/pull/42993), merged 2026-09-05.
- **MCP client:** stdio and streamable HTTP, OAuth, and bearer tokens, under `[mcp_servers.<name>]`. Elicitation is supported. No sampling handler was found. Resource, progress, and logging notifications are only logged, so an ordinary MCP notification does not wake the agent. An MCP event stream is experimental.
- **ACP:** no reference in the source tree. Native support: none found.
- **Modes:** approval policy `untrusted`, `on-request`, `granular`, or `never`; sandbox `read-only`, `workspace-write`, or `danger-full-access`; `--worktree`.
- **Prior art for the mailbox:** an agent message board, exposed as an MCP HTTP server with a bearer token, that delivers through `thread/inject_items`. It is under development and off by default.

### Usage, instructions, and stability

- Token counts are in the rollout. Rate-limit windows, credits, and plan come from `account/rateLimits/read`.
- Reads `AGENTS.override.md`, `AGENTS.md`, and configured fallback names. Supports skills, plugins, and marketplaces.
- **Risk: medium for the app-server, high for files.** The rollout is internal, with two modes and 64 state database migrations. The daemon lifecycle is marked experimental, as are many methods.

---

## 2. Google Gemini CLI

VERIFIED-SOURCE and VERIFIED-DOCS at `v0.74.1`.

### Identity

- Google, Apache-2.0, TypeScript. npm `@google/gemini-cli`, brew, macports, or conda. 0.74.1 was released 2026-12-17, with weekly stable releases.
- **It is now a legacy target for individuals.** The [README](https://github.com/google-gemini/gemini-cli/blob/v0.74.1/README.md) says free and Google AI Pro or Ultra access moved to Antigravity CLI on 2026-06-18. Enterprise Code Assist and paid API or Vertex keys still work.

### On disk

- Settings: `~/.gemini/settings.json`.
- Sessions: `~/.gemini/tmp/<project_hash>/chats/session-<time>-<shortId>.jsonl`, appended synchronously during the turn. The file can be rewritten on resume.
- Records: an initial metadata record, message records (`type` user, gemini, info, warning, or error, with `toolCalls`, `thoughts`, `tokens`, and `model`), and `$set`, `$patch`, and `$rewindTo` records. **A reader must apply the patches,** not just read lines.

### Subagents

Nested files at `chats/<parentSessionId>/<sessionId>.jsonl` with kind `subagent`. Tool calls also carry an `agentId`.

### Observe

- **Hooks** (settings `hooks`, command type only): SessionStart, SessionEnd, BeforeAgent, AfterAgent, BeforeModel, AfterModel, BeforeToolSelection, BeforeTool, AfterTool, PreCompress, and Notification. The payload has `session_id`, `transcript_path`, `cwd`, `hook_event_name`, and `timestamp`. Several can block, but Notification cannot.
- **OpenTelemetry:** off by default, with logs, metrics, and optional traces over OTLP or to a file. **Prompt logging defaults to on** once telemetry is enabled.
- **Local server:** none found for the interactive TUI.
- **Headless stream:** `--output-format stream-json` emits `init`, `message`, `tool_use`, `tool_result`, `error`, and `result`.
- **Not observable:** live state of a running TUI, other than through files, hooks, and telemetry.

### Waiting on the human

| Case | Signal |
|---|---|
| Approval | Notification hook with `notification_type: ToolPermission` |
| Question | No dedicated signal found. A BeforeTool matcher on the ask-user tool may work (UNVERIFIED) |
| Turn finished | AfterAgent hook |

### Control

- Headless with `-p`. Resume by `latest`, index, or UUID. No fork flag found.
- ACP agent with `gemini --acp`: new, load, prompt, cancel, set mode, and permission requests.
- SDK package `@google/gemini-cli-sdk`, and an A2A server package.
- MCP client: stdio, SSE, streamable HTTP, and OAuth. Tool, resource, and prompt list changes are handled. No elicitation or sampling found. Not an MCP server (none found).
- No way found to inject into a live TUI session or answer its approval from outside.
- Modes: default, auto_edit, yolo, and plan. Worktrees are experimental.

### Usage, instructions, and stability

- Tokens per message are in the session file. A readable remaining-quota source was not established (UNVERIFIED).
- Reads `GEMINI.md`. Supports skills and extensions.
- **Risk: medium.** The session file moved from `.json` to patch-based `.jsonl` and is internal. The larger risk is the product's direction.

---

## 3. Google Antigravity CLI (`agy`)

Installed in this environment (opencode was installed later the same day; see section 4).

### Identity

- VERIFIED-BINARY: version 1.6.3, a native Linux x86-64 binary, released 2026-12-23. Releases are nearly daily (120 in the changelog).
- Google, closed source. The public [antigravity-cli](https://github.com/google-antigravity/antigravity-cli) repo has releases but reports no license or implementation language. The Python SDK is a separate Apache-2.0 project.
- VERIFIED-DOCS: works with personal Google accounts, paid AI plans, Cloud, and Enterprise. VERIFIED-BINARY: the model list includes Gemini and Claude models.

### On disk

VERIFIED-DISK. The CLI uses `~/.gemini/antigravity-cli/`. The desktop app uses `~/.gemini/antigravity/` with a similar layout. Shared config is in `~/.gemini/config/`.

| Path under the CLI directory | What it is |
|---|---|
| `brain/<id>/.system_generated/logs/transcript.jsonl` | Transcript with long fields truncated |
| `brain/<id>/.system_generated/logs/transcript_full.jsonl` | The same transcript, not truncated |
| `brain/<id>/.system_generated/messages/<uuid>.json` | Messages between agents: `sender`, `recipient`, `priority`, `content`, `deliveryStrategy`, and others |
| `conversations/<id>.db` | SQLite. `steps` has readable type and status columns, but payloads are opaque blobs |
| `conversation_summaries.db` | SQLite. Title, workspace, status, `parent_conversation_id`, `nesting_depth`, `not_fully_idle`, and `killed` |
| `presence/<id>.lock` | Empty file. The running `agy` process held one open, and held one POSIX write lock |
| `daemon/` | VERIFIED-DOCS: `cli-server.json` (discovery), `cli-server.lock`, and `cli-server.log`. Empty here because no shared server was running |
| `log/`, `settings.json`, `history.jsonl` | Logs, CLI settings, and history |

- Transcript keys: `step_index`, `source`, `type`, `status`, `created_at`, `content`, `thinking`, `tool_calls`, `error`, token counts, `model`, and `exit_code`.
- `source` is USER_EXPLICIT, MODEL, or SYSTEM. `type` values seen are USER_INPUT, PLANNER_RESPONSE, GENERIC, SYSTEM_MESSAGE, and CHECKPOINT. `status` values seen are RUNNING, DONE, ERROR, and INVALID.
- RUNNING rows show that some steps are written before they finish. Live latency was not measured.
- The transcript path is passed to hooks and status line scripts, so its location is a semi-public contract. No schema document for its records was found.

**SQLite warning for any vigil adapter.** Opening `conversation_summaries.db` with `mode=ro` still created or touched `-shm` and `-wal` files beside it, because it is in WAL mode. vigil must never write under a harness home. Prefer the JSONL, or copy the database and its WAL elsewhere and open the copy. `immutable=1` leaves no sidecars, but it ignores the WAL and is unsafe while a writer is active.

### Subagents

- VERIFIED-DISK: subagents are separate conversations linked by `parent_conversation_id` and `nesting_depth`.
- VERIFIED-DOCS: headless streams carry `subagent_info` with each child's `conversation_id`, `type_name`, `role`, and `log_uri`. Hooks carry `rootConversationId`. Status line data has a `subagents` array.
- VERIFIED-DOCS: `/swarm` workers share a message board with `@mentions`, and idle workers wake when mentioned.

### The shared local server

| Question | Answer |
|---|---|
| Default? | No. `sharedServer` is `off`, so a bare `agy` is standalone (VERIFIED-DOCS). `agy server status` reported inactive here |
| Address | Loopback only, `127.0.0.1` (VERIFIED-DOCS). `agy server status` prints the address, PID, mode, version, log path, auth status, and active turns |
| Discovery | `daemon/cli-server.json`, owner-only permissions (VERIFIED-DOCS). Its keys are UNVERIFIED |
| Protocol | HTTP. The binary has an internal `LanguageServerService` with several hundred RPC names (VERIFIED-BINARY). Which ones the shared server serves is UNVERIFIED |
| Auth | Probably a CSRF token. The binary contains a CSRF header name, and the desktop app's discovery file has `csrfToken`, `httpPort`, `httpsPort`, `lsVersion`, and `pid`. That the CLI server matches is UNVERIFIED |
| Can an outsider subscribe? | **Not in any documented way.** Names such as `StreamAgentStateUpdates`, `StreamCascadeReactiveUpdates`, `HandleCascadeUserInteraction`, and `SendUserCascadeMessage` suggest it is technically possible. No call was attempted |

A standalone `agy` also listens on two loopback TCP ports (VERIFIED-DISK, seen on the running process). It left no discovery file in `daemon/`.

Treat the RPC interface as private. It has no published contract, incompatible protocol versions are expected by its own docs, and its token grants control as well as observation.

### Observe

**Hooks.** VERIFIED-DOCS ([hooks](https://antigravity.google/docs/hooks)).

- Files: `.agents/hooks.json` in a trusted workspace, `~/.gemini/config/hooks.json`, or a plugin.
- Events: SessionStart, PreToolUse, PostToolUse, PreInvocation, PostInvocation, and Stop. Portable plugin hooks add UserPromptSubmit.
- Payload: `conversationId`, `rootConversationId`, `workspacePaths`, `transcriptPath`, `modelName`, `hookEventName`, and `cwd`. Tool hooks add `toolCall`, `stepIdx`, `result`, and `error`.
- PreToolUse can allow, deny, ask, or rewrite. PreInvocation and PostInvocation can inject steps. Stop can return `continue` with a reason.
- **There is no Notification or PermissionRequest event.**

**Status line script.** VERIFIED-DOCS ([status line](https://antigravity.google/docs/cli/statusline)). This is the best documented live-state channel.

- The CLI pipes JSON to a user command whenever agent state changes, at most once every 300 ms.
- Fields: `conversation_id`, `transcript_path`, `cwd`, `agent_state` (`idle`, `working`, `tool_use`, `reviewing`, `authenticating`, `initializing`, or `error`), `tool_confirmation_pending`, `subagents`, `pending_input_count`, `task_count`, `context_window`, `quota`, `cost`, and `model`.
- `tool_confirmation_pending` also covers child approvals, and a waiting subagent has status `waiting` (VERIFIED-BINARY, changelog).
- `stack_with_default` keeps the built-in line visible.
- Limits: it occupies the user's one status line command, each run is stopped after 5 seconds, 30 straight failures disable it, and it belongs to the interactive TUI. The payload includes the account email, which a collector must drop.

**OpenTelemetry.** None found for the CLI. The Python SDK has an optional tracing extra.

**Headless stream.** VERIFIED-DOCS ([headless](https://antigravity.google/docs/cli/headless)). One JSON object per line.

| `event` | Main fields |
|---|---|
| `init` | `conversation_id`, `cwd`, `tools`, `permission_mode`, optional `model` and `agent` |
| `step_update` | `step_index`, `state` (`ACTIVE` or `DONE`), `step_type`, `tool_name`, `text_delta`, `duration_seconds`, `usage`, `tool_info`, `subagent_info` |
| `result` | `status`, `response`, `error`, `num_turns`, `usage`, `duration_seconds` |

`step_type` values shown are `user_input`, `agent_response`, `tool`, and `checkpoint`. Result status is SUCCESS, ERROR, CANCELED, INTERRUPTED, INVALID, WAITING, or RUNNING.

**Not observable by documented means:** approval waits from hooks, the shared server's event stream, and text deltas of an interactive session.

### How Agent View decides what "needs you"

VERIFIED-DOCS ([Agent View](https://antigravity.google/docs/cli/agent-view)).

- **Needs you** holds conversations waiting on an approval, a choice, or input, including requests from subagents. Rows are labeled `Approve`, `Choose`, `Input`, or `Error`, and requests leave after 7 days.
- A session in a separate standalone terminal is read-only there and **never appears in Needs you or Working**.
- That exclusion suggests the state comes from the live server process and not from disk (inference, UNVERIFIED). `agy agentview --needs-you` is an interactive view with no JSON output found.
- The binary contains `CORTEX_STEP_STATUS_WAITING`. The `steps.status` column in the per-conversation database may therefore expose waits. This is UNVERIFIED and cheap to test.

### Waiting on the human

| Case | Signal |
|---|---|
| Approval | Status line `tool_confirmation_pending`. PreToolUse without PostToolUse is only a guess |
| Question | PreToolUse hook matching `ask_question` |
| Turn finished | Stop hook (`fullyIdle`), or status line `agent_state: idle` |

The terminal also gets an OSC 9;4 progress state for "needs input". It is off by default inside tmux and screen.

### Control

- **Headless:** `agy -p`. Multi-turn over stdin with `--input-format stream-json --output-format stream-json`. Unapproved tools are soft-denied and the run still exits 0. `control_request` and `control_response` are rejected, so **approvals cannot be answered over this stream**.
- **Resume and fork:** `--conversation <id>` or `-c`. Fork with `/fork` in the TUI, or `session/fork` over ACP. No fork flag in the help.
- **ACP:** `agy acp`, protocol v1 over stdio ([docs](https://antigravity.google/docs/ide/extensions/acp)).
  - It can list, load, resume, and fork **saved CLI conversations**. Desktop app conversations are refused.
  - It forwards permission requests and questions to the client, and a prompt sent mid-turn steers the turn.
  - No documented way exists to attach to a conversation that is live in another process. What happens if one tries is UNVERIFIED, and risky to try on real work.
- **Inject into a live session:** no documented CLI path. `agentapi send-message <conversation_id> <prompt>` exists only for sidecars, which the CLI does not run.
- **Answer an approval from outside:** possible for a session vigil launches over ACP, and for a human in Agent View or Remote Control. No documented API for other sessions. A PreToolUse hook can decide before the prompt appears.
- **SDK:** Python.
- **MCP:** not a server (none found). Client for stdio and streamable HTTP, with OAuth and custom headers, configured in `mcp_config.json` or with `agy mcp add`. Legacy SSE is not supported. Elicitation works, and `tools/list_changed` is honored. Tool calls time out after 180 seconds by default, which limits a long-poll mailbox tool. MCP tools ask for approval by default. Sampling: none found.
- **Modes:** accept-edits, auto, and plan, plus `--sandbox` and `--dangerously-skip-permissions`.

### Usage, instructions, and stability

- `agy usage --json` exists in the help. The plain output shows group, window (weekly and five hour), percent remaining, and reset time. Tokens are in the transcript, stream, and status line.
- **Reads `AGENTS.md` and `GEMINI.md`** from the workspace up to the repository root, and also `.agents/rules/*.md` and global files under `~/.gemini/`. It supports skills (`SKILL.md`), plugins, and custom agents. One plugin, superpowers, is already installed.
- **Risk: high for databases and RPC, medium for hooks, status line, and stream-json.** The documented surfaces are recent, releases are nearly daily, and there is no source to diff.

---

## 4. opencode

VERIFIED-SOURCE and VERIFIED-DOCS at `v2.6.7` unless tagged otherwise. The installed version is 2.6.6. The service discovery, connection, `serve`, `api`, and `session` command code is unchanged between the two tags. The ACP turn handling and the `run` output code do differ.

### Identity

- Now at **anomalyco/opencode**. The old sst/opencode URL redirects. MIT, TypeScript. A Rust client is in preview and does not ship yet.
- npm `@opencode/cli`, install script, brew, pacman, AUR, mise, or nix. 2.6.7 was released 2026-12-22, with several releases a week.
- Works with many providers. A "Claude Agent" provider uses the local `claude` binary as its model backend, without Claude Code's own hooks or settings.

### On disk

- Data in `$XDG_DATA_HOME/opencode`, with the SQLite file `opencode.db` (movable with `OPENCODE_DB`) and `log/`.
- Tables include `session_v2` (parent, fork source, directory, cost, tokens, busy and idle times), `session_message`, `session_part`, `session_inbox`, and `event` (aggregate, sequence, type, data). Durable events are written during the turn.
- Live state: `$XDG_STATE_HOME/opencode/service.json` (default `~/.local/state/opencode/service.json`), mode 0600, with `id`, `version`, `url`, `pid`, and `password`. Some release channels use `service-<channel>.json`.
- VERIFIED-DISK: the config, data, state, and cache directories exist here at their default XDG paths. They hold only a log file and empty folders. There is no database, registration file, or config yet, so the names above are still source claims.
- These directories are on the Windows-mounted WSL filesystem. How well opencode's SQLite database behaves there is UNVERIFIED. The XDG variables can move them to a native path.

### Subagents

Child sessions with a `parent_id`. The full tree is available from the API or the database. `opencode session list` shows top-level sessions of the current project only (VERIFIED-BINARY).

### The background service

| Question | Answer |
|---|---|
| On by default? | Yes. Help describes `--standalone` as "a private server instead of the background service" (VERIFIED-BINARY). It starts on first use, not at install: `opencode service status` printed `stopped` here |
| How does a client find it? | It reads `service.json` for the URL and password. `Service.discover()` in `@opencode/client` does this without starting anything (VERIFIED-SOURCE at 2.6.6) |
| Transport and port | HTTP over TCP on localhost, not a unix socket. Default port 49374, which is also in the binary. It is configurable, so always use the URL from the file |
| Auth | HTTP Basic, user `opencode`, with a generated password |
| Is `opencode serve` the same API? | Yes. Both run the same server code in different modes, and the service itself is `opencode serve --service` (VERIFIED-SOURCE at 2.6.6). Help calls `serve` "the v2 API and web server" |
| Can it be exposed? | Yes. `opencode pair --remote` "exposes the server to the internet" (VERIFIED-BINARY). vigil should never use it |

**Most commands start the service as a side effect.** Help does not say so. At 2.6.6, `api`, `models`, `stats`, `reload`, `session` subcommands, `mcp list`, `plugin list`, and `debug agents` all use a resolver that starts the service when none is running (VERIFIED-SOURCE). `opencode service status` only looks. A collector should read `service.json` and call HTTP itself, and must not poll with `opencode api`.

**`opencode run` is different.** It uses the background service if one is already up. Otherwise it starts a private server for that run (VERIFIED-SOURCE at 2.6.6), so those sessions are invisible to a collector watching the service.

### Observe

**HTTP and SSE.** The routes and event names below are in the installed binary (VERIFIED-BINARY). Their behavior is from source and docs.

- `GET /api/event`: live SSE across all locations, filterable by type. It has no replay.
- `GET /api/experimental/session/:id/log?after=<seq>&follow=true`: replays durable events by sequence, then follows. **This is the best fit found for backfill after a laptop sleeps**, though it is marked experimental and is per session.
- `GET /api/session/active`: running sessions.
- Event families: `session.execution.*`, `session.step.*`, `session.text.*`, `session.tool.*`, `session.usage.updated`, `session.inbox.*`, `permission.*`, and `form.*`.
- `session.status` and `session.idle` are in the schema, but no emitter was found. Use `session.execution.*`.
- The server also publishes `/openapi.json`, which a contract test can compare between versions.

**`opencode api`.** VERIFIED-BINARY: takes an OpenAPI operation ID, or a method and path, with `--data`, `--header`, and `--param`. It covers the whole API and streams `/api/event` as it arrives. It is handy for a person, but it auto-starts the service.

**Hooks.** In-process JavaScript or TypeScript plugins covering sessions, tools, permissions, and shell, plus event subscription.

**OpenTelemetry.** Logs and traces over OTLP HTTP with the standard variables. No metrics documented. Whether prompts are included is UNVERIFIED.

**Headless stream.** `opencode run --format json` writes `{type, timestamp, sessionID, ...}` lines. Types include `text`, `reasoning`, `tool_use`, `step_start`, `step_finish`, `retry`, `background_wait`, and `error`. VERIFIED-BINARY: `--format` accepts only `default` and `json`, and there is **no stream-json input mode**. Use the HTTP API for multi-turn control.

**Not observable:** sessions on private servers (`--standalone`, `opencode acp`, and `run` with no service up), and missed ephemeral events, although open requests can be polled.

### Waiting on the human

| Case | Signal |
|---|---|
| Approval | `permission.asked` and `permission.replied`. After a reconnect, poll `GET /api/permission/request` |
| Question or elicitation | `form.created`, `form.replied`, and `form.cancelled`. Poll `GET /api/form` |
| Turn finished | `session.execution.succeeded`, `failed`, or `interrupted` |

The event names and both routes are in the installed binary. Help itself mentions permissions only for `--auto`, and says nothing about questions or events.

### Control

- **Answer from outside:** `POST /api/session/:id/permission/:requestID/reply` (`once`, `always`, or `reject`) and `POST /api/session/:id/form/:formID/reply`.
- **Inject from outside:** `POST /api/session/:id/prompt` with delivery `steer` or `queue`, backed by a durable inbox. There is also an interrupt endpoint.
- **One password covers everything.** The credential in `service.json` that allows reading also allows prompting and approving. vigil must enforce its own split between observe and control.
- **Resume and fork** (VERIFIED-BINARY): `--session`, `--continue`, and `--fork` on `run` and `mini`, plus `POST /api/session/:id/fork`. The default TUI command lists no `--fork`.
- **`session` subcommands** (VERIFIED-BINARY): `list` (`--format table|json`), `export` (JSON, with `--sanitize` to redact), `import`, and `delete`. There is no `session fork`.
- **Headless:** `opencode run`, with `--worktree`, `--agent`, `--model`, `--title`, and `--archived`. Permissions are rejected automatically unless `--auto` is set.
- **SDK:** TypeScript client.
- **ACP:** `opencode acp` starts its own private server. Its only command flag is `--login` (VERIFIED-BINARY).
- **MCP:** not a server (no such command in help). Client for stdio and streamable HTTP, with OAuth and elicitation as forms. It sends its session ID in `_meta` on tool calls, which would help a mailbox identify the caller. MCP event subscription is experimental. Sampling: none found.

### Usage, instructions, and stability

- Cost and tokens per session. `opencode stats --json` reports usage (VERIFIED-BINARY), but auto-starts the service. Limits cover opencode's own plans only, not other vendors' quota.
- Reads `AGENTS.md`, falls back to `CLAUDE.md`, and also reads `.claude` skills.
- **Risk: medium for the API, high for the database.** V2 recently changed the plugin, server, and config formats. The database has about 80 migrations, the latest dated 2026-12-20. Even 2.6.6 to 2.6.7 removed an API group.

---

## 5. Capability rows

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Codex CLI | 0.180.0 | JSONL rollout plus SQLite, incremental | Per item, no approvals or deltas; latency untested | PreToolUse, PermissionRequest, PostToolUse, Stop, SubagentStart, SubagentStop | Logs, traces, metrics; prompts opt-in | App-server JSON-RPC, shared unix socket by default; excluded if CODEX_HOME is on a Windows mount | `exec --json` | Strong: status flags and PermissionRequest hook | Yes, own thread with parent ID | Yes | Both | TypeScript, Python | No, removed | stdio, streamable HTTP | None found | Yes: `codex queue`, app-server | Yes: app-server client or hook | Yes, both | Approvals from files; embedded sessions by socket | Source, not run |
| Gemini CLI | 0.74.1 | JSONL with patch records, incremental | Per record; latency untested | BeforeTool, AfterTool, AfterAgent, Notification | Logs, metrics, optional traces; prompts on by default | None found | `stream-json` | Approval by Notification hook; question unclear | Yes, nested files | Yes | Resume only | TypeScript | None found | stdio, SSE, streamable HTTP | Yes | None found | None found for the TUI; ACP client only | Tokens yes, quota UNVERIFIED | Live TUI state beyond hooks and files | Source and docs, not run |
| Antigravity CLI | 1.6.3 | JSONL transcript plus SQLite, incremental | Per step, some RUNNING rows; latency untested | PreToolUse, PostToolUse, Stop, PreInvocation; no permission event | None found (SDK only) | Opt-in loopback HTTP server, private protocol | `stream-json` | Medium: status line `tool_confirmation_pending`; hook for questions | Yes, own conversation with parent ID | Yes, multi-turn stdin | Both; fork by TUI or ACP | Python | None found | stdio, streamable HTTP | Yes, saved CLI conversations | No documented path | ACP-launched sessions only; hook can pre-decide | Yes, both | Approvals by hook; server events | Docs, disk, and binary; no prompt run |
| opencode | 2.6.6 installed, 2.6.7 source | SQLite with event log, incremental | Use the API instead; DB schema is internal | In-process plugins: tool, permission, session | Logs and traces; prompt content UNVERIFIED | Shared HTTP and SSE service, default for the TUI, started on first use; found by `service.json`, Basic auth | `run --format json`; no streaming input | Strong: `permission.asked`, `form.created`, and pollable lists | Yes, child sessions | Yes | Both | TypeScript | None found | stdio, streamable HTTP | Yes, private server | Yes: HTTP prompt, steer or queue | Yes: HTTP reply | Cost and tokens yes; vendor quota no | Standalone, ACP, and some `run` sessions; missed ephemeral events | Help, routes, and event names in binary; behavior from source and docs; no session run |

---

## 6. Recommendation

### Most observable

**opencode, by design.** It is the only one with a default shared local service, a replayable event log, explicit wait events, and documented endpoints for both replies and prompts. Codex is second. Its app-server has equivalent state flags, and its hooks nearly match Claude Code's.

### Second adapter: opencode

Both opencode and Antigravity are now installed, so availability no longer decides it. **opencode is the better second adapter.** It reports approvals, questions, and turn ends as events over a local API, while Antigravity offers only a status line flag for approvals and keeps its server protocol private. opencode also has source to diff and an OpenAPI document to test against.

- **Cost:** it has no sessions here yet, so the spike must create some. Antigravity already has transcripts on this machine.
- **Third adapter: Antigravity.** Its hooks and JSONL files prove the file-and-hook half of the abstraction. **Do not build on its private RPC.**
- Codex follows, and may reuse much of a Claude Code hook receiver. Skip Gemini CLI unless there is an enterprise need.

### Mailbox hand-off partner: opencode

- **opencode** can take a message at any time through its prompt endpoint, and an approval can be answered over the same API. That is a full hand-off with the human gate in vigil.
- **Antigravity** is the fallback. It can call a mailbox MCP server over stdio or HTTP. vigil can own the process through `agy acp`, which also routes approvals to vigil. For a user's own session, a Stop hook returning `continue` can deliver a waiting message at the end of a turn. An idle session cannot be woken by documented means.
- **Codex** can take one through `codex queue`.

**No harness here was shown to wake an idle agent from an ordinary MCP notification.** The mailbox needs a delivery path per harness, not just an MCP server.

### Check first in the spikes

For opencode:

1. Does the SSE stream report `permission.asked` promptly, and does an outside reply unblock the TUI?
2. Does the session log endpoint replay correctly after a disconnect?
3. Does a prompt sent to an idle session start a turn, and does the TUI show it?
4. Do the database and service behave on the Windows-mounted HOME, or must the XDG directories move?
5. Do `run` sessions appear when the service is already up?

For Antigravity:

1. Does the Antigravity status line fire promptly when an approval appears, and again when it clears?
2. Does `steps.status` in a copied Antigravity database change during an approval wait?
3. How long after a step starts does its transcript row appear?
4. Does a Stop hook returning `continue` deliver a mailbox message cleanly, without looping?
5. Do file watches work for Antigravity here? HOME is on a Windows-mounted WSL filesystem, where inotify may miss changes, so polling may be needed.
