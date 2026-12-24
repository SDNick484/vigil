# 03c. Harness inventory: Aider, Goose, Cursor CLI and Grok Build, Pi, and a lighter sweep

Checked 2026-12-23. Claude Code, Codex CLI, Gemini CLI and Antigravity, and opencode are covered in sibling documents.

## How to read this

**None of these harnesses is installed on the machine where this was written, and none was run.** Everything here comes from official docs, changelogs, and source. Before an adapter ships, its format claims need a recorded fixture from a real install.

| Tag | Meaning |
|---|---|
| VERIFIED-SOURCE | Read in the vendor's source at the tag or commit named in the section |
| VERIFIED-DOCS | Stated in official docs or changelog on the date named |
| INFERRED | Follows from source or docs that were read, but the behavior itself was not observed |
| UNVERIFIED | Believed or reported, not confirmed |

A tag covers the paragraph or table row it ends. "None found" means a search of the source or docs returned nothing, which is weaker than a vendor saying the feature does not exist. For closed-source tools (Cursor CLI, Grok Build 2.x, Copilot CLI, Amp, Kiro, Droid, and Junie), docs and changelogs are the ceiling.

## Findings that change the plan

1. **Cursor CLI is being folded into Grok Build.** `cursor.com/docs` now redirects to `docs.grok.com/build`. The older CLI still ships, but an adapter should target Grok Build.
2. **Grok Build loads Claude Code hooks from `~/.claude/settings.json` by default**, so a Claude Code hook that vigil asks its owner to install may also fire from Grok sessions. The hook receiver must identify the sending harness and not assume Claude Code. Copilot CLI documents the same for hooks in a repository's `.claude/settings.json`, but not for the one in the home directory.
3. **Two harnesses publish live-session registries**: Grok Build (`~/.grok/active_sessions.json`) and Qwen Code (`~/.qwen/sessions/<pid>.json`). Qwen's is documented for outside programs and comes with a cross-session message inbox.
4. **"Blocked on a human" is usually available, but rarely from the transcript alone.** Grok Build writes it to a plain file. Goose probably writes it to SQLite. Most others need a hook.
5. **ACP does not attach to someone else's terminal session.** An ACP client normally sees and controls sessions on its own connection. It suits agents that vigil launches, not agents already running in a terminal.

---

# Part 1: in depth

## 1. Aider

**Identity.** Aider-AI/aider, Apache-2.0, Python. Install with pip, pipx, or uv as `aider-chat`. PyPI's latest is 0.86.2 (2026-02-12), which requires Python >=3.10,<3.13. The last commit on `main` was 2026-05-22 (`5dc9490`), so treat it as dormant. It works with most model providers through API keys. VERIFIED-SOURCE ([repo](https://github.com/Aider-AI/aider), [PyPI](https://pypi.org/project/aider-chat/)).

**On disk.** VERIFIED-SOURCE (`aider/io.py`, `aider/args.py` at `5dc9490`), except as tagged.

| File | Content |
|---|---|
| `.aider.chat.history.md` in the git root | Markdown, appended as the chat proceeds. Starts each run with `# aider chat started at <time>`. Tool output is block-quoted. |
| `.aider.input.history` in the git root | Prompt history |
| `--llm-history-file <file>` (opt-in) | Role, ISO timestamp, and content of LLM traffic |
| `--analytics-log <file>` (opt-in) | JSONL `{event, properties, user_id, time}`. Which token and cost properties it carries is UNVERIFIED. |
| `.aider.conf.yml` | Config, in the home directory, git root, or current directory. UNVERIFIED (from memory). |

There is one history file per repository, with no session id, and concurrent runs share it. No pid, lock, or socket file was found.

**Subagents.** None found.

**Observe.** Tailing the Markdown is the only passive route. It gives prompts, replies, and some tool output, with no ids and no reliable structure. There are no hooks, OTel, or API server; `--gui` is a Streamlit app. Confirm questions reach the history only after they are answered, so a pending one is invisible. VERIFIED-SOURCE.

**Waiting on the human.** `--notifications` with `--notifications-command <cmd>` runs a shell command when Aider next needs input after an LLM call. The command gets no payload, so "finished" and "needs approval" look identical, and only the first prompt after each LLM call fires. VERIFIED-SOURCE (`ring_bell`, `llm_started`, `confirm_ask` in `aider/io.py`).

**Control.** Headless is `--message` or `--message-file`, with `--yes-always`; output is text only. `--restore-chat-history` reloads history, but there is no resume by id. The Python `Coder` class can be scripted without a stability promise. `--watch-files` makes Aider act on AI comments saved into source files, which is the one outside injection path. No MCP (client or server) or ACP was found. VERIFIED-SOURCE.

**Usage and instructions.** Token and cost lines are printed as text. No automatic `AGENTS.md` loading was found; conventions files are passed with `--read`.

**Stability risk.** Low churn because development has nearly stopped. The risk is abandonment.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Aider | 0.86.2, main `5dc9490` | Markdown per repo, incremental | low latency, poor fidelity | none; notification command only | none found | none | none (text) | notification command, no reason or id | n/a | `--message` | history reload only | unofficial Python | none found | none found | none found | `--watch-files` comments only | no | printed text | session id, pending approval, tool structure | VERIFIED-SOURCE |

## 2. Goose

**Identity.** The repo is now [`aaif-goose/goose`](https://github.com/aaif-goose/goose), and `block/goose` redirects there. `GOVERNANCE.md` says it was "Founded by Block and now stewarded by AAIF (Agentic AI Foundation)" and is a Series of LF Projects, LLC. AAIF describes itself as a [Linux Foundation project](https://aaif.io/). Apache-2.0, Rust, with a CLI and a desktop app. Checked version 1.64.0 (2026-12-17, `360f14e`). It supports many providers, including local models. VERIFIED-SOURCE.

**On disk.** VERIFIED-SOURCE.

| Path | Content |
|---|---|
| `~/.config/goose/config.yaml` | Config ([docs](https://goose-docs.ai/docs/guides/config-files)) |
| `~/.local/share/goose/sessions/sessions.db` | SQLite in WAL mode, schema version 18 |
| `~/.local/state/goose/logs/{cli,server}/<date>/` | Logs, kept two weeks |
| `llm_request.0.jsonl` to `llm_request.9.jsonl` in the logs directory | Raw requests and responses, so sensitive |

Tables that matter:

- `sessions`: `id` (`YYYYMMDD_N`), `session_type` (`user`, `scheduled`, `sub_agent`, `hidden`, `terminal`, `gateway`, `acp`), `working_dir`, `updated_at`, token and accumulated cost columns, `provider_name`, `goose_mode`, and `parent_session_id`.
- `messages`: `message_id`, `session_id`, `role`, `content_json`, `created_timestamp`, and `metadata_json`.
- `usage_ledger`: model, tokens, cost, cost source, and whether the call was a compaction.

Messages are written during the turn, one whole message at a time. No pid or live-session file was found.

**Subagents.** Each is its own `sessions` row with `session_type = sub_agent` and a `parent_session_id`, so the tree can be read directly. Subagents are disabled in the approve and smart approve modes. VERIFIED-SOURCE.

**Observe.**

- *Database polling*: near live per message, with full tool requests and responses. Open it read-only.
- *Hooks*: Open Plugins format, in `~/.agents/plugins/<name>/hooks/hooks.json` or the same path in a project. Events include `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `PreToolUse` (can block), `PostToolUse`, `PostToolUseFailure`, `BeforeShellExecution`, `AfterFileEdit`, and `Stop`. Payloads carry `session_id`, `working_dir`, `tool_name`, `tool_input`, `tool_output`, and `tool_call_id`. There is no notification, permission request, or subagent event. VERIFIED-SOURCE (`crates/goose/src/hooks/mod.rs`).
- *OTel*: traces, metrics, and logs over OTLP. Message content is off unless `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`. VERIFIED-SOURCE.
- *Headless stream*: `goose run --output-format stream-json` emits `Message`, `Notification`, `Error`, and `Complete` (tokens and `cost_usd`). VERIFIED-SOURCE (`StreamEvent`).

**Waiting on the human.**

- *Approval*: Goose builds an assistant message with action-required content (request id, tool name, and arguments), and it goes through the same path that saves messages. An unanswered one in `messages` should therefore mean "blocked on approval". INFERRED (`crates/oi-kit-agent/src/tool_approval.rs`); test this first.
- *Finished*: the `Stop` hook. VERIFIED-SOURCE.
- *Over ACP*: `session/request_permission`. VERIFIED-SOURCE.

The default mode is `auto`, which approves tool calls, so approval waits occur only in the other modes.

**Control.** VERIFIED-SOURCE unless tagged.

- Headless: `goose run -t`, `-i`, or `--recipe`. Resume: `goose session --resume` and `goose run -r`. No fork command was confirmed.
- `goose acp` is an ACP agent over stdio. `goose serve` offers ACP over HTTP and WebSocket on `127.0.0.1:3284`, with a secret in `X-Secret-Key`, `session/list`, `session/load`, and an unstable steering method.
- Approval answers are held in process memory. Writing to the database cannot answer a terminal prompt; only the client that owns the session can. INFERRED.
- MCP client: stdio and Streamable HTTP, with OAuth code present. `goose mcp <name>` runs bundled servers and does not expose Goose itself as an MCP server.
- Modes: `auto`, `approve` (`chat` is now an alias), and `smart_approve`.

**Usage and instructions.** Tokens and cost are in SQLite. No provider quota was found. It reads `.goosehints` and `AGENTS.md`, and supports skills, plugins, recipes, and a scheduler.

**Stability risk.** Medium. The schema has reached version 18, and session storage moved from JSONL to SQLite earlier. Gate the adapter on schema version.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Goose | 1.64.0 | SQLite WAL, yes, per message | near live by polling, high | PreToolUse (block), PostToolUse, Stop, SessionStart/End; no permission event | traces, metrics, logs; content opt-in | `goose serve` (HTTP, WebSocket) | `stream-json` | action-required row (INFERRED); Stop hook; ACP request | yes, `parent_session_id` | `goose run` | resume yes, fork unconfirmed | ACP rather than a separate SDK | no (bundled servers only) | stdio, Streamable HTTP | yes, stdio, HTTP, WebSocket | only via its ACP server | only by the owning ACP client | tokens and cost yes, quota none found | token deltas in terminal sessions, live pid | VERIFIED-SOURCE |

## 3. Cursor CLI, now Grok Build

**What happened.** `cursor.com/docs` redirects to `docs.grok.com/build`. The official [What's new page](https://docs.grok.com/build/whats-new) says "The new Grok Build CLI combines the best of the two CLIs, the Grok CLI and the `agent` CLI". VERIFIED-DOCS. A [third-party write-up](https://www.testmuai.com/blog/cursor-is-now-grok-build/) dates the rename to 2026-11-30, quotes the vendor as saying automations that call `agent` keep working, and found no sunset date. The primary announcement was not read, so those details are UNVERIFIED.

`cursor-agent update --channel grok` moves an install to the new CLI, and `--channel cursor` moves it back. VERIFIED-DOCS.

### 3a. Legacy Cursor CLI

**Identity.** Closed source. Installer version 2026.12.23-045d656, from `https://cursor.com/install`. It installs `~/.local/bin/agent` and `~/.local/bin/cursor-agent`, both links into `~/.local/share/cursor-agent/versions/`. It uses a Cursor account or `CURSOR_API_KEY`. VERIFIED-SOURCE (installer script). The live docs are gone, so CLI claims below come from Wayback Machine copies dated 2026-10-25 to 2026-11-23 and are tagged VERIFIED-DOCS on that basis.

**On disk.** The session store is not documented. A `~/.cursor/chats` SQLite layout is often mentioned, but it is UNVERIFIED. Hook payloads include `transcript_path` when transcripts are enabled, which is the only documented pointer to a transcript.

**Observe.**

- *Hooks*: `.cursor/hooks.json` or `~/.cursor/hooks.json`. Events include `sessionStart`, `sessionEnd`, `preToolUse`, `postToolUse`, `subagentStart`, `subagentStop`, `beforeShellExecution`, `beforeMCPExecution`, `afterFileEdit`, and `stop`. Payloads include `conversation_id`, `workspace_roots`, `transcript_path`, and **`user_email`**, which a collector must drop. The docs describe the desktop app; which events fire in the CLI is UNVERIFIED.
- *Headless stream*: `agent -p --output-format stream-json` emits `system/init`, `user`, `assistant`, `tool_call` started and completed, and `result`. No usage fields are documented.

**Waiting on the human.** `stop` means finished. No hook for a pending approval was found. Over ACP, `session/request_permission`, `cursor/ask_question`, and `cursor/create_plan` are explicit.

**Control.** `agent -p` (with `--force`), `--resume <id>`, `--continue`, and `agent ls`. `agent acp` runs an ACP agent over stdio. MCP client over stdio, HTTP, and SSE, with OAuth, configured in `.cursor/mcp.json`. No local server for attaching to a live session was found. It reads `.cursor/rules`, `AGENTS.md`, and `CLAUDE.md`.

### 3b. Cloud agents, as seen from a local machine

Cloud agents run remotely, so a local collector sees nothing by default. The [cloud API](https://docs.grok.com/build/agents-window/cloud-agent/api/endpoints) streams a run over SSE (`status`, `assistant`, `thinking`, `tool_call`, `result`, `error`, and `done`) and resumes with `Last-Event-ID`. [Webhooks](https://docs.grok.com/build/agents-window/cloud-agent/api/webhooks) currently send only `statusChange`. A hub could poll this API with a key, with no collector involved.

The exception is [My Machines](https://docs.grok.com/build/agents-window/cloud-agent/self-hosted/my-machines): tool calls run on the owner's machine while the agent loop stays in the cloud. User hooks run there, but the docs do not promise a local transcript. VERIFIED-DOCS.

### 3c. Grok Build

**Identity.** Vendor is SpaceXSI (xAI). The current product is 2.x; 2.0.13 was the highest version on the changelog page. The source at [`xai-org/grok-build`](https://github.com/xai-org/grok-build) is Apache-2.0 Rust, but it stops at 1.0.45 (`2bdd1d6`, 2026-09-29), before the 2.0 harness change. **On-disk details below come from 1.0.45 source and must be rechecked against 2.x.** The Linux build needs glibc 2.28 or newer, so it will not run on Alpine. It uses a SpaceXSI account or `XAI_API_KEY`.

**On disk.** VERIFIED-SOURCE for 1.0.45.

| Path | Content |
|---|---|
| `~/.grok/active_sessions.json` | Open terminal sessions: `session_id`, `pid`, `cwd`, and `opened_at`. Can be stale after a crash, so check the pid. |
| `~/.grok/sessions/<encoded-cwd>/<session-id>/events.jsonl` | Lifecycle events, appended as they happen |
| same directory, `updates.jsonl` | ACP updates, the authoritative conversation record |
| same directory, `summary.json`, `chat_history.jsonl`, `plan.json`, `signals.json` | Index entry, history, plan, and token signals |
| same directory, `subagents/` | Child metadata; children are ordinary sessions |

`events.jsonl` includes `turn_started`, `phase_changed` (including a `permission_prompt` phase), `tool_started`, `tool_completed`, `permission_requested`, `permission_resolved` (with `wait_ms`), and `turn_ended`. For passive tailing, this is the best source in this document.

**Observe.**

- *Hooks*: `~/.grok/hooks/*.json` and trusted project hooks, as commands or HTTP. Events include `PreToolUse` (can block), `PostToolUse`, `PermissionDenied`, `Stop`, `StopFailure`, `SubagentStart`, `SubagentStop`, and `Notification` (`permission_prompt`, `idle_prompt`, `task_complete`, and `elicitation_dialog`). Payload keys are camelCase. It also loads `~/.claude/settings.json` and `~/.cursor/hooks.json` hooks by default. VERIFIED-DOCS and VERIFIED-SOURCE.
- *Notification commands*: `[[ui.notifications.hooks]]` with `$GROK_EVENT`, `$GROK_MESSAGE`, and `$GROK_SESSION_ID`. VERIFIED-DOCS.
- *OTel*: alpha, enabled with `GROK_EXTERNAL_OTEL=1`. Prompts and tool content are off by default. The account email is attached under OAuth, so strip it. VERIFIED-DOCS. A separate enterprise export sends from the vendor's servers and needs a public endpoint.
- *Headless stream*: `grok -p --output-format streaming-json`. The `json` form includes usage, `total_cost_usd`, and `sessionId`. VERIFIED-DOCS.

**Control.**

- Headless with `grok -p`; resume with `-r` or `-c`; `--fork-session`. VERIFIED-DOCS.
- `grok agent stdio` is ACP over stdio. `grok agent serve` is ACP over WebSocket on `127.0.0.1:2419` with a secret. VERIFIED-DOCS.
- An optional leader process at `~/.grok/leader.sock`, off by default, lets several clients share sessions. Permission requests, questions, and plan approvals go to every subscriber, and the first answer wins. This is a real path for answering a live session from outside, but the protocol is internal. VERIFIED-SOURCE (`leader/server.rs`, 1.0.45).
- MCP client over stdio and HTTP with OAuth, in `~/.grok/config.toml`; it also reads `~/.claude.json`, `.cursor/mcp.json`, and `.mcp.json`. VERIFIED-DOCS.
- Its built-in agent messages stay within one session, and are marked as never being a request or approval from the owner. That is a good precedent for vigil's mailbox. VERIFIED-DOCS.
- SDK: `@cursor/sdk` for TypeScript, and a Python SDK, both supporting local and cloud runs. VERIFIED-DOCS.

**Usage and instructions.** `grok usage <session-id> [turn]` prints saved token and cost totals (1.0.45 source docs). `/usage` shows account credits interactively. It reads `AGENTS.md` and supports skills and plugins.

**Stability risk.** High. The product was just merged, the public source is behind, and store paths may have moved in 2.x.

**CAPABILITY ROWS**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Cursor CLI (legacy) | 2026.12.23-045d656 | undocumented | unknown | preToolUse, postToolUse, subagentStart/Stop, stop (CLI subset UNVERIFIED) | enterprise server-side export only | none found | `stream-json` | `stop` hook for finished; approval only over ACP | by hook (CLI UNVERIFIED) | `agent -p` | resume yes, fork unknown | `@cursor/sdk` | none found | stdio, HTTP, SSE | yes, stdio | none found | only by the owning ACP client | not in stream docs | pending approval in the terminal, store layout | VERIFIED-DOCS (archived) |
| Grok Build | docs 2.x, source 1.0.45 | JSONL per session, yes, per event | live, high | Notification, Stop, PreToolUse (block), SubagentStart/Stop | alpha; content opt-in | `agent serve` (WebSocket); optional leader socket | `streaming-json` | `permission_requested` in `events.jsonl`; Notification hook | yes, child sessions and hooks | `grok -p` | resume and fork | TypeScript, Python | none found | stdio, HTTP, OAuth | yes, stdio, WebSocket | leader socket (internal, off by default) | leader socket, first answer wins | tokens and cost yes; credits interactive | cloud runs, 2.x store changes | VERIFIED-DOCS for 2.x, VERIFIED-SOURCE for 1.0.45 |

## 4. Pi

**Identity.** The repo is [`earendil-works/pi`](https://github.com/earendil-works/pi), moved from `badlogic/pi-mono`. The npm package is `@earendil-works/pi-coding-agent`; the old `@mariozechner/pi-coding-agent` is deprecated. MIT, TypeScript. Checked version 1.11.0 (2026-12-21, `968e938`). It works with API keys and with several subscriptions, including ChatGPT and Copilot. VERIFIED-SOURCE.

**On disk.** VERIFIED-SOURCE (`docs/session-format.md`).

- Config is in `~/.pi/agent/` (`settings.json`, `mcp.json`, `models.json`, `auth.json`, and `trust.json`), with project settings in `.pi/`.
- Sessions are in `~/.pi/agent/sessions/--<path>--/<timestamp>_<session-id>.jsonl`. The format is documented and at version 3.
- Entries form a tree through `id` and `parentId`. Types include `message`, `model_change`, `compaction`, `branch_summary`, `custom`, and `session_info`. Assistant messages carry usage, cost, model, and `stopReason`.
- Entries are appended when complete. A tool call appears when the assistant message ends, and its result when the tool ends.
- No pid, lock, or socket file was found.

**Subagents.** Not built in. An example extension starts separate `pi` processes, so what appears on disk depends on the extension. VERIFIED-SOURCE.

**Observe.** Tailing the JSONL gives high per-message fidelity. There are no shell hooks; the equivalent is a TypeScript extension in `~/.pi/agent/extensions/`, running in-process. Useful events are `session_start`, `session_shutdown`, `agent_start`, `agent_settled`, `tool_execution_*`, `tool_call` (can block), `ui_prompt_start`, and `ui_prompt_end`. No OTel exporter was found; the telemetry package holds contracts only. `pi --mode json` is a documented event stream. VERIFIED-SOURCE.

**Waiting on the human.** Pi has no approval prompt for each tool call by design, so the usual wait is a finished turn: an assistant message with `stopReason` of `stop`, or `agent_settled`. If an extension opens a dialog, `ui_prompt_start` reports it, but only to another extension. VERIFIED-SOURCE.

**Control.** VERIFIED-SOURCE.

- `pi --print`, `pi --mode json`, and `pi --mode rpc`. RPC is JSONL over stdin and stdout, with `prompt`, `steer`, `follow_up`, `abort`, `get_state`, `get_session_stats`, `fork`, `switch_session`, and `extension_ui_request` with its response.
- TypeScript SDK and `RpcClient`.
- **Live injection**: an extension can call `pi.sendUserMessage(...)` with `deliverAs` set to `steer` or `followUp`. A small vigil extension could therefore both report and deliver messages in an ordinary terminal session.
- MCP client is built in: stdio and Streamable HTTP, with OAuth; SSE is rejected. No MCP server mode or ACP was found.
- No built-in sandbox.

**Usage and instructions.** Tokens and cost are in each assistant message. No subscription quota was found. It reads `AGENTS.override.md`, `AGENTS.md`, and `CLAUDE.md`, plus skills in `.agents/skills` and `.pi/skills`.

**Stability risk.** Medium. Releases are frequent, but the session format is documented, versioned, and migrated.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Pi | 1.11.0 | JSONL v3, yes, per message | near live, high | in-process extension: tool_call (block), agent_settled, ui_prompt_start/end | none found | RPC over stdio only (web apps experimental) | `--mode json` | `stopReason: stop`; `ui_prompt_start` by extension; no built-in approvals | not built in | `--print`, `--mode json` | resume and fork | TypeScript, RPC | none found | stdio, Streamable HTTP, OAuth | none found | yes, by extension | RPC mode, or an extension that owns the dialog | tokens and cost yes, quota none found | live pid, token deltas without an extension | VERIFIED-SOURCE |

---

# Part 2: lighter sweep

## 5. GitHub Copilot CLI

Closed binary, npm `@github/copilot`, checked at 1.0.129 (2026-12-18). VERIFIED-DOCS ([config directory](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-config-dir-reference), [hooks](https://docs.github.com/en/copilot/reference/hooks-reference), [changelog](https://github.com/github/copilot-cli/blob/main/changelog.md)).

- **Store**: `~/.copilot/session-state/<id>/events.jsonl`, plus `session-store.db` for indexing. The docs call the database internal. Logs are `~/.copilot/logs/process-<timestamp>-<pid>.log`, which gives a pid hint.
- **Hooks**: `notification` fires for `permission_prompt`, `elicitation_dialog`, `agent_idle`, and others. **`permissionRequest` can return allow or deny**, so an outside program can answer. It fires before the rules engine, so it is not proof that a person is being asked; use `notification` for that. A `notification` hook can also inject a user message through `additionalContext`.
- **OTel**: OTLP, or a local file through `COPILOT_OTEL_FILE_EXPORTER_PATH`.
- **Control**: `-p --output-format json`, `--resume`, `--continue`, and `--acp` over stdio or TCP (public preview). The [SDK](https://github.com/microsoft/copilot-sdk) has events for permission requests, questions, idle, subagents, and quota. Some, including `session.idle`, are never written to disk.
- It accepts Claude Code hook names, loads hooks from a repository's `.claude/settings.json`, and reads `AGENTS.md` and `CLAUDE.md`.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Copilot CLI | 1.0.129 | JSONL event log, incremental (INFERRED) | probably live; file schema not documented as stable | notification, permissionRequest (answer), agentStop, subagentStart/Stop | yes, OTLP or file | ACP over TCP; SDK server | JSONL | notification `permission_prompt`, `elicitation_dialog`, `agent_idle` | yes, hooks | `-p` | resume yes, fork unknown | six languages | unknown | stdio and remote with OAuth (details not read) | yes, stdio, TCP | notification hook output; `/remote` is vendor only | yes, permissionRequest hook | SDK events include usage and quota | idle state in the file | VERIFIED-DOCS |

## 6. Qwen Code

Apache-2.0, TypeScript, [QwenLM/qwen-code](https://github.com/QwenLM/qwen-code), checked at 0.31.0 (2026-12-22, `32afa1e`). It is the most open of all of these to outside programs. VERIFIED-SOURCE.

- **Store**: `~/.qwen/projects/<sanitized-cwd>/chats/<sessionId>.jsonl` by default. A sidecar, `<sessionId>.runtime.json`, holds pid, process start, cwd, and version, and its source comment says it is for outside observers.
- **Live registry**: `~/.qwen/sessions/<pid>.json`, with session id, cwd, kind, socket path, and token. The token is a credential and must never leave the machine.
- **Cross-session inbox**: a documented Unix socket protocol (`docs/users/features/cross-session-protocol.md`). It has delivery receipts (`held`, `delivered`, `denied`, `refused`, and others), rate limits, and review by the receiving owner. Messages reach the model inside a marked envelope that states the sender's authority. **Read this before designing vigil's mailbox.**
- **Dual output**: `--json-file` streams events beside a normal terminal session, and `--input-file` accepts prompts and approval answers. Both must be set at launch.
- **Hooks**: `PermissionRequest`, `Notification` (`permission_prompt` and `idle_prompt`), `Stop`, `SubagentStart`, and `SubagentStop`.
- **Server**: `qwen serve`, HTTP with SSE on `127.0.0.1:4170`, replay by `Last-Event-ID`, and first-responder approvals. **It has no authentication on loopback by default.**
- Also: OTel with a `logPrompts` setting, ACP, SDKs, and MCP over stdio, HTTP, and SSE.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen Code | 0.31.0 | JSONL plus pid sidecar, yes | near live, high | PermissionRequest, Notification, Stop, SubagentStart/Stop | yes; prompt logging configurable | `qwen serve` (HTTP, SSE) | `stream-json`; dual output beside the terminal | Notification hook; `control_request` in dual output | yes, hooks | `-p` | resume yes, fork not checked | TypeScript, Python, Java | unknown | stdio, HTTP, SSE, OAuth | yes | yes, inbox socket or `--input-file` | yes, `--input-file` or serve | tokens yes, quota unknown | little; registry can be stale after a crash | VERIFIED-SOURCE |

## 7. Crush

Charm, Go, FSL-1.1-MIT (source available, converting to MIT later), [charmbracelet/crush](https://github.com/charmbracelet/crush), checked at 1.1.0 (2026-12-17, `fab3133`). VERIFIED-SOURCE.

- **Store**: SQLite `crush.db`, in the project's `.crush/` by default. A collector has to discover each project. Migrations are frequent.
- **Hooks**: 13 events. `PermissionRequest` fires when the prompt is shown, and `PermissionResult` when it is resolved, which gives an exact blocked interval. Both only observe. `PreToolUse` can block. `TurnEnd` marks the end of a turn. There is no subagent event.
- **Server**: off by default (`CRUSH_CLIENT_SERVER=1`). HTTP over a Unix socket with SSE events, documented in `docs/server/api`. Clients can grant permissions and answer questions, and the first answer wins.
- **Channels** (experimental): a chosen MCP server can push messages into a live session, a natural fit for a mailbox server.
- No OTel support or ACP was found.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Crush | 1.1.0 | SQLite per project; write timing not checked | probably good by polling; not checked | PermissionRequest, PermissionResult, TurnStart/End, PreToolUse (block) | none found | HTTP and SSE on a Unix socket, opt-in | unknown | PermissionRequest hook; server event | unknown; no hook | `crush run` | continue yes, fork unknown | unknown | unknown | yes (transports not checked) | none found | server mode; experimental channels | yes, server mode | `crush stats`; quota unknown | live state without hooks or server | VERIFIED-SOURCE, partial |

## 8. Cline CLI

Apache-2.0, TypeScript, [cline/cline](https://github.com/cline/cline), npm `cline` 3.0.77 (2026-12-16). VERIFIED-DOCS (docs in the repo at VS Code tag v4.1.30).

- **Store**: `~/.cline/data/sessions/`, one folder of messages per session, with an index at `~/.cline/data/db/sessions.db`.
- **Hub**: a local daemon on port 25463 that starts when needed, with a dashboard that can drive sessions. Its wire protocol and authentication were not read.
- **Stream**: `--json` prints `agent_event`, `hook_event`, `team_event`, and `run_result` lines.
- **Approvals**: tools are auto-approved by default, so waiting for approval is rare.
- **Hooks**: through SDK plugins (`beforeTool`, `afterRun`, and others). ACP is available with `--acp`.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Cline CLI | 3.0.77 | message folders plus SQLite index; incremental unknown | unknown | plugin hooks: beforeTool, afterRun; no approval hook found | mentioned for enterprise; CLI unknown | hub daemon, port 25463 | `--json` | unknown outside ACP | team events in the stream | prompt argument | history yes, fork unknown | yes | unknown | yes (transports not checked) | yes | hub dashboard; API not read | unknown | usage in `run_result`; quota unknown | not established | VERIFIED-DOCS, partial |

## 9. Kilo Code CLI

MIT, TypeScript, [Kilo-Org/kilocode](https://github.com/Kilo-Org/kilocode), `@kilocode/cli` 7.11.3 (2026-12-23). Its README says "Kilo CLI is a fork of OpenCode". It keeps the opencode server, SDK, ACP, and session code, but stores data in `kilo.db` under `$XDG_DATA_HOME/kilo`. The `permission.asked` and `question.asked` events are present. **Treat it as an opencode adapter with a different path**, and test for divergence. VERIFIED-SOURCE for those facts; adapter reuse is INFERRED.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Kilo CLI | 7.11.3 | SQLite `kilo.db`; see opencode | see opencode | plugins; see opencode | unknown | `kilo serve` | `kilo run`; format not checked | `permission.asked`, `question.asked` events | see opencode | `kilo run` | see opencode | yes, generated | unknown | see opencode | yes | see opencode | see opencode | `kilo stats` | see opencode | VERIFIED-SOURCE, partial; rest INFERRED |

## 10. Factory Droid

Closed source, npm `droid` 1.41.0 (2026-12-23). VERIFIED-DOCS ([hooks](https://docs.factory.com/harness/hooks.md), [CLI](https://docs.factory.com/droid-cli/cli-reference.md), [exec](https://docs.factory.com/droid-exec/overview.md)).

- **Store**: hook payloads give a `transcript_path` under `~/.factory/projects/`, ending in `.jsonl`. The record format was not found in the pages read.
- **Hooks**: close to Claude Code's names and payload. `Notification` sends `permission_prompt`, `elicitation_dialog`, and `idle_prompt` (after a minute at rest). `Stop`, `SubagentStop`, and `PreToolUse` (can approve or block) are present; `PermissionRequest` is explicitly unsupported.
- **Control**: `droid exec` with `json`, `stream-json`, `stream-jsonrpc`, or `acp` output; `--resume`; `--fork`; an SDK; and a daemon.
- **Privacy**: session contents sync to the vendor's cloud unless turned off, for example with `--no-cloud-sync`.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Factory Droid | 1.41.0 | JSONL; incremental and format undocumented in pages read | unknown | Notification, Stop, SubagentStop, PreToolUse (approve or block) | yes, own collector; details not read | `droid daemon`; protocol not read | `stream-json`, `stream-jsonrpc` | Notification hook | SubagentStop hook | `droid exec` | resume and fork | yes | unknown | HTTP confirmed; stdio not checked | yes, `droid exec` | vendor remote control; local unknown | partly, PreToolUse; or JSON-RPC owner | unknown | transcript schema | VERIFIED-DOCS |

## 11. Kiro CLI

Closed source, AWS. The docs mention CLI 3.6; the exact latest version was not determined. VERIFIED-DOCS ([hooks](https://kiro.dev/docs/hooks/types.md), [sessions](https://kiro.dev/docs/cli/chat/session-management.md), [headless](https://kiro.dev/docs/cli/headless.md)).

- **Store**: a "local database" under `~/.kiro/`, saved every turn. No schema is documented.
- **Hooks** (V3 harness): `PermissionRequest` runs just before the prompt appears and can answer allow or deny, so it is both the waiting signal and the control point. Agent Stop, Subagent Stop, Session Start, and Session End are also available.
- **Control**: `kiro-cli chat --no-interactive --output-format stream-json`, `--resume-id`, and ACP.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Kiro CLI | docs through 3.6 | local database, per turn, undocumented | poor to unknown | PermissionRequest (answer), Agent Stop, Subagent Stop | unknown | unknown | `stream-json` (V2, V3) | PermissionRequest hook (V3, 3.4.0 or later) | Subagent Stop hook (V3) | `--no-interactive` | resume yes, fork unknown | unknown | unknown | yes (transports not checked) | yes | unknown | yes, PermissionRequest hook | unknown | store schema | VERIFIED-DOCS |

## 12. Amp

Closed source, npm `@sourcegraph/amp` 0.0.1798041645-g10a51e (2026-12-23). VERIFIED-DOCS ([streaming JSON](https://ampcode.com/docs/markdown/cli/streaming-json), [plugin API](https://ampcode.com/docs/markdown/plugin-api), [cross-client access](https://ampcode.com/docs/markdown/cli/remote-control)).

- **Store**: threads are available across clients through the vendor's service. No local transcript is documented, so file tailing is not a plan.
- **Plugins**: TypeScript, in `.amp/plugins/` or `~/.config/amp/plugins/`. Events are `session.start`, `agent.start`, `agent.end`, `tool.call` (can intervene), and `tool.result`. `ctx.thread.append` adds a user message to the live thread, so a plugin could observe and inject.
- **Stream**: `amp --execute --stream-json`, close to Claude Code's stream shape, with usage and `parent_tool_use_id`.
- **Waiting**: `agent.end` for finished. No approval event was found.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Amp | 0.0.1798041645 | vendor service; no local store documented | none | plugin: agent.start/end, tool.call, tool.result | unknown | none found | `--stream-json` | `agent.end`; no approval event found | `parent_tool_use_id` in the stream | `--execute` | thread continue; fork unknown | TypeScript, Python | unknown | yes (transports not checked) | none found | yes, plugin `thread.append` | unknown | tokens in the stream; quota unknown | everything local without a plugin | VERIFIED-DOCS |

## 13. Junie CLI

Closed source, JetBrains. GitHub release build 4433.1 (2026-12-23). VERIFIED-DOCS ([hooks](https://junie.jetbrains.com/docs/junie-cli-hooks.html), [ACP](https://junie.jetbrains.com/docs/junie-cli-acp.html), updated 2026-12-21).

- **Hooks** in `~/.junie/config.json`: `SessionStart`, `SessionEnd`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, `Stop`, and `StopFailure`. `PermissionRequest` can reject a prompt; its allow behavior was not read closely.
- Sessions are saved with usage data, but the store path is not documented in the pages read.
- ACP with `--acp true`. `/usage` shows cost and balance interactively.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Junie CLI | build 4433.1 | saved, path undocumented | unknown | PermissionRequest, PreToolUse, Stop, StopFailure | unknown | unknown | unknown | PermissionRequest and Stop hooks | unknown | yes, `-p` | resume via `/history`; fork unknown | unknown | unknown | yes (transports not checked) | yes | vendor `/remote` only | likely, PermissionRequest hook (deny confirmed) | `/usage`, interactive | store | VERIFIED-DOCS, partial |

## 14. Kimi Code CLI (newer, notable)

Moonshot AI, MIT, TypeScript, [MoonshotAI/kimi-code](https://github.com/MoonshotAI/kimi-code) 2.11.0 (docs read at `52368f0`). It replaces the archived Python `kimi-cli`. VERIFIED-DOCS (docs in the repo).

- **Store**: `~/.kimi-code/sessions/<workspaceId>/<sessionId>/agents/main/wire.jsonl`. **Each subagent has its own `agents/agent-N/wire.jsonl`**, and `session_index.jsonl` indexes them all. Lock files under `locks/sessions/` mark sessions being written.
- **Hooks**: `PermissionRequest` ("just before waiting for user approval"), `PermissionResult`, `Stop`, `SubagentStart`, `SubagentStop`, and a 60-second `SessionHeartbeat`, which is rare and useful for liveness.
- **Control**: `-p --output-format stream-json`, `kimi web`, and `kimi acp`.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Kimi Code | 2.11.0 | JSONL per agent; incremental likely, not checked | probably high; not checked | PermissionRequest, PermissionResult, Stop, SubagentStart/Stop, SessionHeartbeat | unknown | `kimi web`; API not read | `stream-json` | PermissionRequest hook | yes, separate files and hooks | `-p` | resume yes; `forkedFrom` is recorded | Node package in repo | unknown | yes (transports not checked) | yes, stdio | unknown | unknown; the hook only observes | Stop payload has usage; quota unknown | not established | VERIFIED-DOCS |

## 15. OpenHands CLI: drop

MIT, Python, 1.16.0 (2026-05-08). A commit on 2026-08-11 marks the CLI "no longer actively maintained" ([repo](https://github.com/OpenHands/OpenHands-CLI)). The main OpenHands project is active (v1.59.0, 2026-12-23), but it is a different product and was not examined.

**CAPABILITY ROW**

| harness | version checked | session store (format, incremental?) | tail latency/fidelity | hooks (events that matter) | OTel | local API/server | headless event stream | waiting-on-human signal | subagents visible? | headless run | resume/fork | SDK | acts as MCP server | MCP client (transports) | ACP | inject into live session | answer approval externally | usage/quota readable | not observable | evidence grade |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| OpenHands CLI | 1.16.0 | `~/.openhands/conversations`, format not read | unknown | unknown | unknown | unknown | unknown | unknown | unknown | unknown | unknown | unknown | unknown | yes, `mcp.json` (transports not checked) | code present | unknown | unknown | unknown | not dug; unmaintained | VERIFIED-SOURCE, minimal |

## 16. Seen but not inventoried

- **Mistral Vibe** 3.2.9 (Apache-2.0, active): stores `messages.jsonl` and `meta.json` per session, and ships `vibe-acp`. A reasonable later candidate.
- **oh-my-pi** 19.8.12 (MIT, active): not examined; whether Pi's session format carries over is unknown.
- **Warp** (AGPL-3.0, active): a terminal environment, not a single CLI harness. Out of scope here.

---

# Part 3: ranking and conclusions

The order is a judgment from the evidence above, not a measurement. Harnesses examined less closely could move.

## Observability of an ordinary terminal session

| Rank | Harness | Why |
|---|---|---|
| 1 | Grok Build | Live registry, and permission waits in a plain JSONL file. Store needs rechecking on 2.x. |
| 2 | Qwen Code | Live registry, JSONL, and notification hooks |
| 3 | Kimi Code | A file per subagent, permission hooks, and a heartbeat |
| 4 | Copilot CLI | Event log, rich hooks, and OTel to a file |
| 5 | Goose | One database with parentage and cost; the approval signal is unproven |
| 6 | Pi | Documented JSONL; an extension fills the gaps |
| 7 | Crush | Exact permission hooks; a separate database per project |
| 8 | Kilo CLI | As good as opencode, if the fork has not diverged |
| 9 | Factory Droid | Good notification hooks; undocumented transcript |
| 10 | Kiro CLI | Good permission hook; opaque store |
| 11 | Cline CLI | Hub and store exist; the approval signal was not found |
| 12 | Junie CLI | Hooks only |
| 13 | Cursor CLI (legacy) | Undocumented store, and no approval hook |
| 14 | Amp | Needs an in-process plugin |
| 15 | Aider | Markdown and a bell |

OpenHands CLI is unranked because it is unmaintained and was not dug into.

## Controllability

| Tier | Harnesses | What is possible |
|---|---|---|
| Can reach a live terminal session through a documented route | Qwen Code, Pi (extension), Crush (server mode), Copilot CLI (hooks) | Deliver a message, answer an approval, or both. Each needs setup in advance except Qwen's inbox, whose default may hold a message for its owner's review. |
| Same, but internal, partial, or unread | Grok Build (leader socket), Amp (plugin), Kiro CLI (approval hook), Factory Droid (`PreToolUse`), Junie CLI (approval hook), Cline CLI (hub) | Possible, with more risk or more research |
| Full control only when vigil launches the session | Goose, Kimi Code, Kilo CLI (pending the opencode findings), Cursor CLI (legacy) | ACP or a server |
| Effectively none | Aider | One-shot runs only |

## Where an adapter is cheap, and where it is hopeless

- **Cheap**: Pi (documented JSONL), Qwen Code (files made for observers), Kilo CLI (if the opencode adapter exists), and Goose (one database).
- **Cheap once a 2.x fixture exists**: Grok Build.
- **Cheap through a shared hook receiver**: Copilot CLI, Kimi Code, Crush, Factory Droid, Kiro CLI, and Junie CLI. Field names and casing differ, so each needs a mapping.
- **Not worth it**: Aider, legacy Cursor CLI, and OpenHands CLI.
- **Only with an in-process plugin**: Amp.

**Suggestion for the second-harness spike**, subject to what the Codex and opencode documents find: Pi if the goal is the most dependable format, or Qwen Code if the goal is to prove coordination as well. Neither is installed yet.

## Common denominators

| Mechanism | Who has it | What it is good for |
|---|---|---|
| MCP client | Every harness here except Aider. Transports were confirmed for Goose, Cursor CLI, Grok Build, Pi, and Qwen Code; all five support stdio and an HTTP transport. | The mailbox. The agent must choose to call it, so it is pull, not push. |
| Hook vocabulary close to Claude Code's (`PreToolUse`, `Stop`, and similar) | Grok Build, Qwen Code, Copilot CLI, Crush, Factory Droid, Kimi Code, Goose, and Junie CLI; Kiro CLI and Cursor CLI are near variants | One hook receiver with small per-harness mappings |
| A hook for a pending approval | Grok Build, Qwen Code, Copilot CLI, Crush, Factory Droid, Kimi Code, Kiro CLI, and Junie CLI | The "blocked on the owner" light |
| ACP agent mode | Goose, Cursor CLI, Grok Build, Copilot CLI, Qwen Code, Cline CLI, Kilo CLI, Factory Droid, Kiro CLI, Junie CLI, and Kimi Code. None found in Aider, Pi, Crush, or Amp. | Sessions that vigil launches, not ones it finds |
| `AGENTS.md` | Confirmed for Goose, Cursor CLI, Grok Build, Pi, Copilot CLI, Qwen Code, Crush, Droid, Amp, and Kimi Code; not checked for the rest; not found in Aider | Telling agents that the mailbox exists |
| JSON event stream in headless mode | Every ranked harness except Aider; unconfirmed for Crush, Kilo CLI, and Junie CLI | Runs that vigil starts |

No single mechanism covers both observation and control everywhere. A practical adapter has three optional parts: a store reader, a hook mapping, and a launcher.

## Open questions to settle with real installs

1. Does Goose save the approval request before the owner answers, and how soon is it visible to another reader?
2. Do Grok Build 2.x sessions still write `active_sessions.json` and `events.jsonl` as 1.0.45 did?
3. Do Claude Code hooks fire in Grok Build and Copilot CLI with their defaults, and what identifies the sender?
4. Is Copilot's `events.jsonl` written live, and does it record permission requests?
5. Which Cursor hook events fire in the legacy CLI? Worth asking only if legacy support is wanted.
