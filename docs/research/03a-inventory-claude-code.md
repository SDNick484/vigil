# Claude Code inventory: what it leaves behind, and what it exposes

## Version and method

- **Version:** `claude --version` reports 2.1.355, a native ELF binary at `/opt/bin/claude`. Checked 2026-12-23, on Linux under WSL2.
- **Docs:** 238 pages listed in <https://code.claude.com/docs/llms.txt>, downloaded the same day. Page names below are relative to `https://code.claude.com/docs/en/`, so `hooks` means `https://code.claude.com/docs/en/hooks`.
- **Disk:** scripts tallied record types and key names over 32 session transcripts and 149 subagent transcripts (232 MB). No content was read into this report.
- **Live probes:** six headless runs (the budget) in a scratch folder, with `--model haiku`, `--setting-sources project`, and scratch hooks. A poller read the session registry and transcripts every 30 ms. A local HTTP sink received HTTP hooks and OTLP.

| Run | Purpose | Outcome |
| - | - | - |
| 1 | Permission prompt, all hooks | Good |
| 2 | Foreground subagent, `AskUserQuestion`, transcript, OTel | Good |
| 3 | `--resume --fork-session` | Good |
| 4 | Background subagent needing permission | Confounded: the driver closed stdin, so there was no permission host and the call was denied |
| 5 | Repeat of 4 | Void: the model never launched the agent |
| 6 | Repeat of 4 | Good |

**Limit that matters:** every live probe was headless (`claude -p` with stream-json). No interactive terminal prompt was triggered. Interactive behavior below comes from the docs, from existing files, and from passively watching sessions that were already running.

Tags: **BINARY** (VERIFIED-BINARY: `--help` output or a live probe of 2.1.355), **DISK** (VERIFIED-DISK: real files here), **DOCS** (VERIFIED-DOCS, with the page), and **UNVERIFIED**.

## 1. Session transcripts

**Layout**

- `<claude-home>/projects/<project>/<session-uuid>.jsonl`, one JSON object per line. DISK, DOCS (`sessions`).
- `<project>` is the working directory with non-alphanumeric characters replaced by `-`, cut at 200 characters plus a hash. DOCS (`sessions`).
- Beside it, `<session-uuid>/` can hold `subagents/`, `tool-results/`, `workflows/`, and `custom-title.json`. DISK. Also `mcp-tasks/`. DOCS (`claude-directory`).
- Set-aside copies can appear as `<session>.orphaned-<timestamp>-<suffix>.jsonl` and `<session>.jsonl.superseded-<timestamp>`. DOCS (`claude-directory`); none on this disk.
- `CLAUDE_CONFIG_DIR` moves everything, and `CLAUDE_CODE_PROJECT_DIR_NAME` overrides the project folder name. DOCS (`env-vars`).

**Stability.** The docs say the entry format "is internal to Claude Code and changes between versions, so scripts that parse these files directly can break on any release" (`sessions`). Treat it as best effort.

**Record types seen.** DISK, versions 2.1.304, 2.1.308, 2.1.312, 2.1.325, and 2.1.355:

| Group | Types |
| - | - |
| Conversation | `user`, `assistant`, `attachment`, `system` |
| `system` subtypes | `turn_duration`, `stop_hook_summary`, `away_summary`, `bridge_status`, `informational`, `compact_boundary`, `local_command` |
| Request recording | `api-request`, `api-request-blob`, `api-request-shape`, `api-request-route` |
| Session state | `mode`, `permission-mode`, `last-prompt`, `session-owner`, `atis-latch`, `worktree-state`, `relocated`, `cost-state` |
| Names | `ai-title`, `custom-title`, `agent-name` |
| Queue and tools | `queue-operation`, `tools-used`, `call-started`, `data-flow-records` |
| Links and files | `pr-link`, `bridge-session`, `file-history-snapshot`, `file-history-delta`, `derived-from` |

- Most non-conversation records have no `version`, `uuid`, or `timestamp`.
- `attachment.type` has over 30 values. The useful ones for vigil are `queued_command` (task notifications and queued prompts), `hook_success`, `hook_permission_decision`, `deferred_tools_delta`, `mcp_instructions_delta`, `agent_listing_delta`, and `skill_listing`.
- **Privacy:** the request-recording types hold the system prompt, tool definitions, and request parameters, and take about 24 percent of transcript bytes here. A collector should drop them first.

**Common keys** on conversation records: `uuid`, `parentUuid`, `isSidechain`, `timestamp`, `sessionId`, `version`, `cwd`, `gitBranch`, `entrypoint`, `userType`. DISK.

**Linkage and lifecycle**

| Event | How it shows up | Tag |
| - | - | - |
| Threading | `parentUuid` to `uuid`; tool results also carry `sourceToolAssistantUUID` | DISK |
| Compaction | `system/compact_boundary` with null `parentUuid`, a `logicalParentUuid`, and `compactMetadata` (`trigger`, `preTokens`, `postTokens`, `durationMs`), plus a `user` record with `isCompactSummary` | DISK |
| Resume | Same file, same session id; `SessionStart` has `source: "resume"` | DOCS (`hooks`) |
| Fork | New file and session id. All 31 source `uuid`s were copied. A `derived-from` record holds `sessions: [{type, id, via}]`, and copied assistant records carry `requestSessionId` | BINARY (run 3) |
| Worktree move | `worktree-state` and `relocated` (`relocatedCwd`); the transcript moves to the new directory's project folder | DISK, DOCS (`worktrees`) |
| Same session in two processes | Both write one file and messages can be lost | DOCS (`sessions`) |

No transcript that predates the probes has a `derived-from` record, so it is either recent or rare. The `SessionStart` hook for a fork says `source: "fork"` but does **not** name the source session. BINARY.

**Tool calls.** One API response spans several `assistant` records, one per content block, sharing `message.id`. A call is a `tool_use` block (`id`, `name`, `input`, `caller`). The result is a `user` record with a `tool_result` block (`tool_use_id`, `is_error`), a tool-specific `toolUseResult`, and a `permissionDecision` (`decision`, `source`, `reasonType`). Denials add `toolDenialKind`: `automode-blocked`, `permission-rule`, or `user-rejected`. DISK.

**Usage and model.** `message.usage` has `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`, `cache_creation` (5 minute and 1 hour), `output_tokens_details.thinking_tokens`, `server_tool_use`, `service_tier`, and `speed`. It repeats on every record of a message, so count once per `message.id`. The model is `message.model`; `requestedModel` and `effort` sit beside it. `cost-state` holds session totals, including `totalCostUSD` and `modelUsage`. DISK.

**Who started the turn.** `promptSource` (`typed`, `queued`, `system`, `sdk`, `suggestion_accepted`) and `origin.kind` (`human`, `task-notification`, `peer`, `coordinator`). DISK.

**Freshness,** measured over about a minute on busy real sessions. DISK:

| Record | Median lag | Worst seen |
| - | - | - |
| `user` (tool results, prompts) | 0.13 s | 0.35 s |
| `assistant`, newest block in a write | 0.18 s | 2.7 s |
| `assistant`, oldest block in a write | 3.8 s | 118 s |

Blocks of one message appear to be written together, so an early block can sit unwritten while the rest streams. When a question opened (run 2), the assistant record was on disk about 0.1 s later. Hooks are warned that the transcript "may lag the in-memory conversation" (`hooks`).

**Schema drift.** The core keys were identical in all five versions. Drift is additive: 2.1.325 added `madeBy`, `promptCacheRequested`, and `toolInputStreamMs`; 2.1.355 added `dataFlowOn`, `toolLimits`, `toolResultScreened`, and `rowSource`. Older versions have only one session each, so "first seen" is approximate.

## 2. Subagents, workflows, and teams

- **Files:** `<session>/subagents/agent-<id>.jsonl` with `agent-<id>.meta.json`. Every record has `isSidechain: true`, the **parent's** `sessionId`, and an `agentId`. DISK.
- **Meta keys:** `agentType`, `description`, `model`, `toolUseId`, `spawnDepth`, `requestShape` (`background` or `foreground`), `isBuiltIn`, `finished`, and sometimes `parentAgentId`, `isFork`, `worktreePath`, `worktreeBranch`, and `workflowPhase`. DISK.
- **Live flag:** agents that were still running had no `finished` key, and completed ones had `finished: true`. DISK. How a crashed agent looks is UNVERIFIED.
- **Link to the parent call:** `meta.toolUseId` equals the `Agent` call's `tool_use` id. The call's `toolUseResult.agentId` gives the reverse link. For a background agent that result arrives at launch (`isAsync`, `outputFile`, `status`). DISK.
- **Nesting:** `spawnDepth: 2` with `parentAgentId`. All nested files sit flat in the same folder. DISK. The default limit is three layers. DOCS (`sub-agents`).
- **Workflows:** agents are one level deeper, in `subagents/workflows/wf_<id>/`, with a `journal.jsonl` (`launched`, `started`, `result`). The run summary is `<session>/workflows/wf_<id>.json`. These meta files have `workflowPhase` and no `toolUseId`. DISK.
- **Teams:** experimental, off by default, and absent here. Config is `~/.claude/teams/<team>/config.json`, mailboxes are `inboxes/<agent>.json`, and tasks are in `~/.claude/tasks/<team>/`. DOCS (`agent-teams`).

## 3. Agents, skills, plugins, and commands

| Item | Locations | Shown in the transcript by |
| - | - | - |
| Agents | `agents/*.md` in `~/.claude` or `.claude`, plugins, `--agents` | `Agent` call's `subagent_type`, `attributionAgent`, meta `agentType` |
| Skills | `skills/<name>/SKILL.md` in the same places, plus synced skills | `Skill` call, `attributionSkill`, `invoked_skills` attachment |
| Commands | `commands/*.md`, same mechanism as skills | `<command-name>` in a user prompt |
| Plugins | `~/.claude/plugins/`, `installed_plugins.json` | `attributionPlugin`, and names like `plugin:agent` |
| Workflows | `workflows/*.js` | `Workflow` call and the `wf_` files |

All are Markdown with YAML frontmatter, except workflows. DOCS (`claude-directory`), DISK. `~/.claude.json` also keeps `skillUsage` and `pluginUsage` counters. DISK.

## 4. Hooks

**Handler types:** `command`, `http`, `mcp_tool`, `prompt`, and `agent` (experimental). Matching hooks run in parallel. DOCS (`hooks`). `command` and `http` were exercised. BINARY.

**Where configured:** user, project, and local settings, managed settings, plugin `hooks/hooks.json`, skill frontmatter, and agent frontmatter. They merge. DOCS (`hooks`). `--settings` also works. BINARY. They also fire inside subagents, with `agent_id` and `agent_type`. BINARY.

**Async:** `async: true` works on command hooks only and cannot block. `asyncRewake` wakes Claude on exit code 2. DOCS (`hooks`).

**Common input:** `session_id`, `prompt_id`, `transcript_path`, `cwd`, `hook_event_name`. Tool events add `permission_mode`, `effort`, `model`, and `context_window`. BINARY.

| Event | Extra input fields | Can block or steer | Tag |
| - | - | - | - |
| `SessionStart` | `source`; on resume and fork also `seconds_since_last_response`, `context_tokens`, `prompt_cache_likely_expired`, `estimated_cache_write_usd` | Context | BINARY |
| `SessionEnd` | `reason` | No | BINARY |
| `UserPromptSubmit` | `prompt` | Block, context | BINARY |
| `PreToolUse` | `tool_name`, `tool_input`, `tool_use_id` | Allow, deny, ask, defer, rewrite | BINARY |
| `PermissionRequest` | `tool_name`, `tool_input`, `permission_suggestions`; **no** `tool_use_id` | Allow or deny | BINARY |
| `PostToolUse` | the call, plus `tool_response`, `duration_ms` | Feedback only | BINARY |
| `PostToolBatch` | `tool_calls` | Block | BINARY |
| `PostToolUseFailure` | the call, plus `error`, `is_interrupt`, `duration_ms` | Context | DOCS |
| `PermissionDenied` | the call, plus `reason` | `retry` hint | DOCS |
| `Notification` | `message`, `notification_type` | No | BINARY |
| `MessageDisplay` | `turn_id`, `message_id`, `index`, `final`, `delta` | Display only | BINARY |
| `SubagentStart` | `agent_id`, `agent_type`; **no** `tool_use_id` | Context | BINARY |
| `SubagentStop` | plus `agent_transcript_path`, `last_assistant_message`, `background_tasks`, `session_crons` | Block | BINARY |
| `Stop` | `stop_hook_active`, `last_assistant_message`, `background_tasks`, `session_crons` | Block | BINARY |
| `StopFailure` | `error`, `error_details` | No | DOCS |
| `Interrupt` | `source`, `reason`, `via` | No | DOCS |
| `TaskCreated`, `TaskCompleted` | `task_id`, `task_subject` | Block | DOCS |
| `TeammateIdle` | `teammate_name` | Block | DOCS |

Also documented: `Setup`, `UserPromptExpansion`, `PreSkillShellCommand`, `InstructionsLoaded`, `ConfigChange`, `CwdChanged`, `DirectoryAdded`, `FileChanged`, `WorktreeCreate`, `WorktreeRemove`, `PreCompact`, `PostCompact`, `PreModelSwitch`, `PostModelSwitch`, `Elicitation`, and `ElicitationResult`. DOCS (`hooks`).

**Which hook best says "waiting on the human"?**

| Situation | Best hook | Timing |
| - | - | - |
| Permission prompt | `PermissionRequest` | Immediate. BINARY |
| Question | `PermissionRequest` with `tool_name: "AskUserQuestion"` | Immediate. BINARY |
| Turn finished | `Stop` with empty `background_tasks` | Immediate. BINARY |
| Sandbox network request | `Notification`, type `permission_prompt` | About 6 s; `PermissionRequest` does not fire. DOCS |
| MCP elicitation | `Elicitation` | DOCS |

- `Notification` with `permission_prompt` arrived 6.0 s after both a permission prompt and a question. BINARY. In a terminal each keystroke defers it. `idle_prompt` comes at about 60 s. DOCS.
- `PermissionRequest` says a prompt opened, never that it closed. Another hook may also answer it, so nobody ever sees a prompt. The registry in section 7 gives both edges and needs no configuration.
- Cost: HTTP hooks reached the sink about 30 ms sooner than a Python command hook. A synchronous hook delays the session until it returns, and the default timeout is 600 s, so set a short one. HTTP connection failures do not block. DOCS.
- `web-fetch` subagents skip `SubagentStart` and `SubagentStop` unless the hook is in managed settings. DOCS.

## 5. MCP

- **Configured in:** `~/.claude.json` (`mcpServers` for user scope, `projects.<path>.mcpServers` for local scope), `.mcp.json`, plugins, managed settings, `--mcp-config`, and claude.ai connectors. DOCS (`mcp`), DISK.
- **Used by a session:** calls are named `mcp__<server>__<tool>`; assistant records carry `attributionMcpServer` and `attributionMcpTool`. Servers that failed or need sign-in are listed in `deferred_tools_delta` (`failedMcpServers`, `needsAuthMcpServers`, `pendingMcpServers`). DISK. In stream-json, `system/init` lists `mcp_servers` and `tools`. BINARY.
- **`claude mcp serve`:** a stdio server that exposes Claude Code's **tools** (Read, Edit, Bash, and so on), not its sessions or its agent loop. The client must do its own confirmation. DOCS (`mcp`). The exact tool list was not probed. It does not help vigil observe or control sessions.

## 6. Background sessions and tasks

- `claude --bg` starts a session under a supervisor. `claude agents`, `attach`, `logs`, `stop`, `respawn`, and `rm` manage it by short id. BINARY.
- `claude daemon status`, `logs`, and `stop` exist but are not listed in `claude --help`. BINARY.
- **State:** `~/.claude/jobs/<id>/state.json`, `daemon/roster.json`, and `daemon.log`; the short id is the folder name. DISK. `jobs/<id>/timeline.jsonl` holds dated `state` and `detail` rows, which include text derived from the session. DISK.
- The docs say the job files "are not a stable interface" and to use `claude agents --json` (`agent-view`).
- Run transiently, the supervisor exits when idle, and finished sessions are stopped after about an hour. BINARY (help text), DISK (log).
- **Background Bash and agents inside a session:** visible as `run_in_background` calls, `background_tasks` in `Stop`, and `task_*` events in stream-json. DISK, BINARY.

## 7. Live session state

**`<claude-home>/sessions/<pid>.json` is the best source found.** Claude Code writes one per running process.

- **Keys:** `pid`, `procStart`, `sessionId`, `cwd`, `startedAt`, `version`, `kind`, `entrypoint`, `name`, `nameSource`, `status`, `statusUpdatedAt`, `waitingFor`, `messagingSocketPath`, and `bridgeSessionId` when Remote Control is on. DISK, BINARY.
- **`status`:** `busy`, `idle`, and `waiting` were observed live. `shell` appears in several leftover files but is not in the documented list, and its meaning is UNVERIFIED.
- **`waitingFor`:** `permission prompt` and `input needed` were observed. BINARY. Also `sandbox request`, `worker request`, and `dialog open`. DOCS (`agent-view`).
- **Latency:** the change was visible 10 to 90 ms after the permission request, and cleared 30 to 90 ms after the answer. BINARY.

**Traps**

- **Stale files.** 12 of 13 files belonged to dead processes, some still saying `busy`. Check that the pid is alive and that `procStart` matches.
- **Torn reads.** Twice the poller could not read or parse the file for a moment while it was being updated. Retry before concluding that a session ended.
- **Flicker.** `waiting` can last under 100 ms when a prompt is denied automatically (run 4). Debounce alerts.
- **Headless runs look interactive.** `claude -p` has `kind: "interactive"`; only `entrypoint` (`sdk-cli`) tells them apart.
- The `sessions/` folder is documented only in passing, so its format has no promise of stability.

**`claude agents --json` is the supported view of the same data.** It took 0.08 s here. It gives `pid`, `cwd`, `kind`, `startedAt`, `sessionId`, `name`, `status`, `waitingFor`, plus `id` and `state` for background sessions. It omits `entrypoint` and `statusUpdatedAt`. BINARY. `state: "blocked"` always means the session needs a person. DOCS (`agent-view`).

**Other files:** `ide/` lock files (folder empty here), `shell-snapshots/`, `session-env/`, `file-history/`, and `history.jsonl` (typed prompts). `todos/` is legacy and no longer written. `tasks/` holds task lists and is absent here. DISK, DOCS (`claude-directory`).

## 8. Worktrees

- `--worktree [name]` creates `.claude/worktrees/<name>/` on branch `worktree-<name>`. The `EnterWorktree` tool does it mid-session. DOCS (`worktrees`).
- Recorded in `worktree-state` (`worktreePath`, `worktreeBranch`, `originalCwd`, `originalBranch`) and in subagent meta. DISK.
- The transcript moves with the session, so its path is not a stable key. Use the session id.

## 9. OpenTelemetry

- **Enable:** `CLAUDE_CODE_ENABLE_TELEMETRY=1` with `OTEL_METRICS_EXPORTER` and `OTEL_LOGS_EXPORTER`. Traces are beta and also need `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1`. A repository's own settings cannot turn it on. DOCS (`monitoring-usage`).
- **Default intervals:** metrics 60 s, logs 5 s, traces 5 s. DOCS. With 1 s set, events arrived within about 1 s. BINARY.
- **Events received:** `user_prompt`, `assistant_response`, `api_request`, `tool_decision`, `tool_result`, `subagent_completed`, `hook_*`, and `plugin_loaded`. BINARY.
- **Spans received:** `interaction`, `llm_request`, `tool`, `tool.blocked_on_user`, and `tool.execution`. BINARY.
- **Redacted by default:** prompt and response text arrive as `<REDACTED>`, and tool arguments are absent. BINARY. `OTEL_LOG_USER_PROMPTS`, `OTEL_LOG_ASSISTANT_RESPONSES`, `OTEL_LOG_TOOL_DETAILS`, and `OTEL_LOG_TOOL_CONTENT` opt in. DOCS.
- **Not redacted:** `user.email`, account ids, and the organization id were on the exported records. BINARY. Strip them at the collector.
- **As a live feed:** weaker than hooks. Nothing says a tool or subagent has *started*, and `tool.blocked_on_user` is exported only after the wait ends. It is best for cost, tokens, and history.

## 10. Headless and SDK

- `claude -p --output-format stream-json --verbose` emits `system/init`, `system/status`, `assistant`, `user`, `rate_limit_event`, and `result`. `--include-partial-messages` adds `stream_event`, and `--include-hook-events` adds hook events. BINARY.
- Subagents emit `system/task_started` (with `tool_use_id`, `subagent_type`, and `spawn_depth`), `task_progress`, `task_updated`, `task_notification`, and `background_tasks_changed`. This is the cleanest fan-out signal, but only for sessions you host. BINARY.
- `CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS=1` adds `session_state_changed` with `idle`, `running`, or `requires_action`. DOCS (`agent-sdk/typescript`).
- **Input:** `--input-format stream-json` keeps one session open for many messages. BINARY.
- **Permissions:** with `--permission-prompt-tool stdio`, prompts arrive as a `can_use_tool` control request with `tool_use_id`, and `agent_id` for a subagent. Replying `allow` ran the tool. BINARY. The documented forms are an MCP tool or the SDK's `canUseTool`; the literal `stdio` value is not in the CLI reference, so prefer the SDK.
- **Flags confirmed in help:** `--resume`, `--continue`, `--fork-session`, `--session-id`, `--no-session-persistence`, `--permission-prompts`, `--max-budget-usd`, and `--json-schema`. BINARY.
- **Agent SDK (TypeScript and Python)** wraps this protocol and adds typed messages, in-process hooks, `canUseTool`, `interrupt()`, model and mode switching, and in-process MCP servers. DOCS (`agent-sdk/overview` and related pages).

## 11. Remote and cross-session

**Can something outside put a message into a live interactive session? Yes, three ways.**

| Route | How | Caveats |
| - | - | - |
| Cross-session messaging | Each session binds a Unix socket (`messagingSocketPath`); another session's Claude uses `ListAgents` and `SendMessage` | On by default. The docs mention scripts posting to the socket, but document only the auth line, not the message format |
| Channels | An MCP server declaring `claude/channel` sends a notification that becomes a prompt | Research preview. A custom channel needs `--dangerously-load-development-channels` and a confirmation at each launch |
| Remote Control | claude.ai/code or the mobile app | Goes through Anthropic. No API for third-party clients was found in the docs |

Sources: DOCS (`cross-session-messaging`, `channels-reference`, `remote-control`). The sockets exist here. DISK. No message was sent, so delivery is UNVERIFIED.

Messaging already includes useful rules: a peer message is labeled as not from the user, cannot approve anything, and cannot run commands. `crossSessionInbound` can `accept`, `hold`, or `refuse`. `notify_when_idle` sends one notice when a peer finishes. DOCS. On Linux the socket is restricted to the OS user, and the auth token is optional, so **any process running as the same user can post to any session**.

Hooks can also return `additionalContext`, but only when one of their events fires.

**Can something outside answer a permission prompt?**

| Route | Session type | Tag |
| - | - | - |
| `PermissionRequest` hook returning `allow` or `deny` | Any session with the hook | DOCS |
| `PreToolUse` hook returning `allow` with `updatedInput.answers`, for questions | Any session with the hook | DOCS |
| Channel declaring `claude/channel/permission` | Interactive, opted in at launch | DOCS |
| `can_use_tool` reply | Sessions you host | BINARY |
| Remote Control | Interactive, by a person | DOCS |
| Cross-session message | Not possible, by design | DOCS |

## 12. Usage and limits

| Source | What it gives | Notes |
| - | - | - |
| Status line input | `rate_limits.five_hour` and `seven_day`, each with `used_percentage` and `resets_at`; also cost and context use | Documented. Subscribers only, after the first response. DOCS (`statusline`) |
| stream-json `rate_limit_event` | `unifiedWindows.five_hour` and `seven_day`, each with `utilization`, `resetsAt`, and `status` | Arrived on an ordinary `allowed` run. BINARY. `unifiedWindows` is not in the documented type |
| Transcript | Tokens per message; `quotaLimits` on a rate-limited error | No percentages before the limit is hit. DISK |
| OTel | Tokens and estimated cost | No plan percentages seen. BINARY |
| `/usage` | Plan bars from an Anthropic endpoint | Interactive. The documented bar cache was not found on disk. DOCS (`costs`) |

Plan percentages come from the server and cover the whole account. Dollar figures are local estimates at list price, not a bill. DOCS (`costs`).

## 13. What cannot be observed

**Not observable from outside**

- Text as it streams in an interactive session, except through a `MessageDisplay` hook.
- The exact options shown in an open dialog. `permission_suggestions` is not an exact list. DOCS (`hooks`).
- What a person has typed but not sent.
- Plan limits, without a status line or a hosted run.
- Sessions run with `--no-session-persistence` leave no transcript, though they do appear in the registry. BINARY.
- Cloud sessions have no local files here; reading them needs claude.ai.

**Only by inference**

- A crash, as opposed to a clean exit: the registry file remains but the pid is dead.
- A hung tool, as opposed to a slow one: only elapsed time.
- Whether a finished turn "needs" the user. `idle` covers both done and waiting for a reply.
- Which subagent raised a prompt, when only the registry is available.

## OBSERVE

| Source | Reveals | Latency | Fidelity | Config change? | Sessions vigil did not start? | Stability risk |
| - | - | - | - | - | - | - |
| `claude agents --json` | Sessions, status, `waitingFor` | Poll interval plus 0.1 s | High for state, no tool detail | No | Yes | Low, documented |
| Registry files | Same, plus `entrypoint` and update time | Under 0.1 s | High; stale and torn files | No | Yes | Medium |
| Transcript tail | Messages, tools, tokens, model | Usually 0.2 s; early blocks can lag many seconds | Highest detail | No | Yes, if persisted | High, declared internal |
| Subagent files and meta | Fan-out tree, type, model, done flag | About 0.1 s at start | High | No | Yes | High |
| `PreToolUse`, `PostToolUse` hooks | Tool start and end, with agent id | Tens of ms | High | Yes | Yes, once hooks load | Low |
| `PermissionRequest` hook | What is being asked | Tens of ms | Opens only, no close | Yes | Yes | Low |
| `SubagentStart`, `SubagentStop` hooks | Agent lifecycle | Tens of ms | No parent call id | Yes | Yes | Low |
| `Stop` hook | Turn end, background work in flight | Tens of ms | High | Yes | Yes | Low |
| `Notification` hook | Prompt or idle | 6 s or 60 s | Deferred by typing | Yes | Yes | Low |
| OTel | Tokens, cost, completed tools | 5 s logs, 60 s metrics | No start events | Yes | Yes | Low; traces are beta |
| stream-json | Everything, including task events | Immediate | Highest | No | **No** | Low to medium |
| Status line | Plan limits, context, cost | 0.3 s debounce, on events | High | Yes, one slot | Yes, interactive | Low |
| Process inspection | Pid, arguments, children | Instant | Low | No | Yes | Low |

## CONTROL

| Mechanism | Can do | Preconditions | Verified how |
| - | - | - | - |
| Headless run | Start work, get structured output | Folder is trusted implicitly | BINARY |
| Resume | Continue a session | Not running elsewhere | DOCS; exercised only with a fork |
| Fork | Branch a session safely | Persisted transcript | BINARY |
| Agent SDK | Host sessions with full control | You start the session | DOCS; the protocol under it, BINARY |
| MCP server mode | Use Claude Code's tools | Client does its own approval | DOCS |
| MCP client | Give agents vigil tools, such as a mailbox | Server configured in the session | DOCS |
| Remote Control | A person steers from the web or phone | Subscription, session still running | DOCS |
| Message injection by socket | Send text to a live session | Same OS user; message format undocumented | DOCS, UNVERIFIED here |
| Message injection by channel | Push events, relay prompts | Preview flag at launch | DOCS |
| Permission answering by hook | Allow, deny, or rewrite a call | Hook configured beforehand | DOCS |
| Permission answering by host | Same | You host the session | BINARY |
| Stop | `claude stop <id>` | Background sessions only | BINARY (help) |
| Interrupt | SDK `interrupt()`, or Esc | Host or terminal | DOCS |

## Corrections to vigil's current assumptions

1. **Background subagent prompts are missed (reproduced).** `waiting.py` needs the main transcript to end in an open tool call. When a background subagent asks for permission, the main transcript ends in plain text, so `classify_tail` returns `reply` and vigil shows no label. In run 6 the session said `waiting` and `permission prompt`, and vigil's own code returned `None`. Use `waitingFor`.
2. **`waitingFor` is ignored.** `claude_cli.py` reads `status` but not `waitingFor`, which names the reason directly. The transcript should only add detail.
3. **Forks do name their source.** `transcript.py` says a fork never does, based on 2.1.312. In 2.1.355 there is a `derived-from` record, so chains need no guess for new forks.
4. **Headless runs count as interactive.** `claude -p` reports `kind: "interactive"`, so vigil's own review runs can appear as live interactive sessions. The JSON listing lacks `entrypoint`; the registry has it.
5. **Workflow agents are skipped.** `analysis/subagents.py` lists only `subagents/`, not `subagents/workflows/wf_*/`. Ten such files exist here.
6. **Nesting is only partly read.** `parentAgentId` is not used, so a depth 2 agent cannot be placed under its parent.
7. **Set-aside transcripts could be indexed.** The scanner's `projects/*/*.jsonl` pattern matches the documented `.orphaned-` names. Such a file could overwrite the real session's row, since rows are keyed by session id. This is from reading the code; no such file exists here.
8. **`status: "shell"` is unknown to vigil.** If the JSON listing passes it through, vigil would treat it as not busy.

Still correct: tolerant parsing, ignoring a partial last line, first `cwd` seen, `isMeta` handling, `bridge_status` URLs, and 8 character job ids.

## Open questions for a live spike

1. Do the registry and `PermissionRequest` behave the same in a real terminal prompt? All live probes were headless.
2. What does `status: "shell"` mean, and does `claude agents --json` report it?
3. What message format does the inbox socket accept, and how does a message from a script appear to the receiving session?
4. Does a `PermissionRequest` hook that waits for a remote answer leave the terminal dialog usable meanwhile? This decides whether vigil can offer remote approval.
5. Do running sessions pick up a newly added hook? The docs say edits to hooks in settings files are "normally picked up automatically by the file watcher" (`hooks`); confirm it here, given that the Claude home is on a Windows drive.
6. How does file watching perform when the Claude home is on a Windows drive under WSL2? These probes polled.
7. What does a killed subagent's meta file look like?
8. Can vigil share the single status line slot with a user's own status line to read plan limits?
