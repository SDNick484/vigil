# Session profile: what one machine's Claude Code history looks like

## Method

- **Scanned**: every `*.jsonl` under the Claude home's `projects` tree, read-only, in one snapshot taken 2026-12-24 01:25 UTC (late 2026-12-23 local). Installed Claude Code at that time: 2.1.355.
- **One machine only.** This is the desktop. The laptop's history is not here, so nothing below describes cross-machine load.
- **Small sample**: 32 sessions. Percentiles over sessions are rough, and p95 is close to "the second largest".
- **Not pristine**: one session was live during the scan (the one that commissioned this report, with 8 subagents). It is included. It accounts for all the 2.1.355 rows, and for 9 tool calls with no result yet.
- **Transcripts expire.** The prompt history file names 56 sessions since late September. 25 of them no longer have a transcript, and 24 of those 25 are older than 30 days. `cleanupPeriodDays` is not set, so this looks like the default cleanup (inferred, not confirmed). In effect the sample is the last 30 days plus three older sessions.
- **Definitions**
  - *Active time*: sum of gaps under 5 minutes between consecutive timestamps. A single tool call longer than 5 minutes therefore counts as idle.
  - *Assistant turn*: one API response, meaning one distinct `message.id`, not one record.
  - *Session tree*: the main transcript plus its subagent transcripts.
  - *Percentiles*: linear interpolation. Days and weeks are local time.
- Only aggregates were printed. Projects are lettered by record count.

### Layout found

| Path below a project folder | Files | Content |
|---|---|---|
| `<session>.jsonl` | 32 | main transcript |
| `<session>/subagents/agent-*.jsonl` plus `.meta.json` | 139 + 139 | subagents |
| `<session>/subagents/workflows/<run>/agent-*.jsonl` plus `.meta.json` | 10 + 10 | workflow agents |
| `<session>/subagents/workflows/<run>/*.jsonl` (not `agent-*`) | 2 | workflow journal (`launched`, `started`, `result`) |
| `<session>/workflows/` | 4 | workflow script and state |
| `<session>/tool-results/*.txt` | 45 | oversized tool output |

The project's current subagent reader (`analysis/subagents.py`) lists only the direct `subagents/` folder, so it does not see the 10 workflow agents.

## 1. Volume

| Measure | Value |
|---|---|
| Project folders with transcripts | 21 (1 is a worktree folder) |
| Sessions | 32 |
| Subagent transcripts | 149 (139 direct, 10 workflow) |
| Records | 48,086 |
| Bytes | 221.7 MB (main 81.3, subagents 140.3) |
| Date range | 2026-10-22 to 2026-12-24 UTC |
| Active days | 18 of 64 |

Subagent files hold 63% of the bytes.

**Sessions per week.** "On disk" is by first record in a surviving transcript. "Prompt history" counts distinct sessions with a prompt that week, and is the better trend line because it outlives transcripts.

| ISO week | 39 | 40 | 41 | 42 | 43 | 44 | 45 | 46 | 47 | 48 | 49 | 50 | 51 | 52 (partial) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| On disk | 0 | 0 | 0 | 0 | 1 | 0 | 0 | 1 | 1 | 9 | 1 | 12 | 6 | 1 |
| Prompt history | 3 | 3 | 3 | 3 | 2 | 0 | 1 | 10 | 2 | 9 | 1 | 14 | 7 | 1 |

**Projects** are uneven. A: 9,258 records, 3 sessions, 49 subagents. B: 8,756 records, 1 session, 21 subagents. C: 4,528 records, 3 sessions, 6 subagents. The other 18 share the remaining 53%; no project has more than 3 sessions.

**Claude Code versions** (records with no `version` take the last one seen in their file):

| Version | Main sessions | Records |
|---|---|---|
| 2.1.304 | 1 | 74 |
| 2.1.308 | 1 | 46 |
| 2.1.312 | 11 | 14,450 |
| 2.1.325 | 19 | 32,792 |
| 2.1.355 | 1 | 558 |
| none seen yet | n/a | 166 |

One session spans two versions, so a version belongs to a record, not to a session.

**Models** (6,558 distinct responses):

| Model | Responses | Share |
|---|---|---|
| Opus 5.5 | 3,994 | 60.9% |
| Sonnet 5.5 | 1,082 | 16.5% |
| Haiku 5.5 | 830 | 12.7% |
| Fable 5.2 | 634 | 9.7% |
| Opus 5.6 | 13 | 0.2% |
| synthetic (API error rows) | 5 | 0.1% |

## 2. Record anatomy

| `type` | Count | Share | Median bytes | p95 bytes | Total MB | `timestamp`? |
|---|---|---|---|---|---|---|
| assistant | 12,297 | 25.6% | 2,797 | 9,537 | 47.5 | yes |
| user | 7,672 | 16.0% | 2,844 | 30,543 | 60.6 | yes |
| api-request | 6,595 | 13.7% | 1,624 | 1,727 | 11.5 | yes |
| attachment | 5,358 | 11.1% | 1,490 | 63,145 | 55.5 | yes |
| api-request-blob | 3,456 | 7.2% | 1,967 | 40,792 | 25.6 | no |
| queue-operation | 1,980 | 4.1% | 801 | 3,186 | 2.1 | yes |
| last-prompt | 1,327 | 2.8% | 196 | 343 | 0.3 | no |
| atis-latch | 1,304 | 2.7% | 83 | 83 | 0.1 | no |
| mode | 1,302 | 2.7% | 83 | 83 | 0.1 | no |
| permission-mode | 1,299 | 2.7% | 102 | 102 | 0.1 | no |
| bridge-session | 1,266 | 2.6% | 267 | 267 | 0.3 | no |
| ai-title | 1,247 | 2.6% | 117 | 127 | 0.1 | no |
| session-owner | 973 | 2.0% | 187 | 187 | 0.2 | no |
| system | 575 | 1.2% | 460 | 723 | 0.3 | yes |
| pr-link | 441 | 0.9% | 225 | 241 | 0.1 | yes |
| tools-used | 270 | 0.6% | 155 | 305 | <0.1 | no |
| api-request-shape | 255 | 0.5% | 57,938 | 99,677 | 16.9 | yes |
| file-history-snapshot | 253 | 0.5% | 236 | 1,597 | 0.1 | no |
| file-history-delta | 67 | 0.1% | 402 | 528 | <0.1 | yes |
| cost-state | 42 | 0.1% | 881 | 1,210 | <0.1 | no |
| data-flow-records | 29 | 0.1% | 328 | 582 | <0.1 | no |
| call-started | 14 | <0.1% | 618 | 906 | <0.1 | yes |
| api-request-route, agent-name | 12 each | <0.1% | 124, 119 | 124, 119 | <0.1 | no |
| custom-title, started, result | 10 each | <0.1% | 123, 163, 2,533 | 123, 178, 6,378 | <0.1 | no |
| relocated, worktree-state | 4 each | <0.1% | 144, 510 | 144, 510 | <0.1 | no |
| launched | 2 | <0.1% | 20 | 20 | <0.1 | no |

The four `api-request*` types are 21% of records and 54 MB (24% of bytes). They describe API requests, not agent activity.

**`system` subtypes**: turn_duration 381, stop_hook_summary 85, away_summary 60, bridge_status 29, informational 10, compact_boundary 8, local_command 2.

**`attachment` subtypes** (31 seen, top 10): deferred_tools_record 1,532; queued_command 657; prompt_snapshot 362; environment 352; deferred_tools_delta 306; date 195; mcp_instructions_delta 191; model 189; remote_session_change 184; and session_context 182.

### Top-level keys

| Type | On every record | On some records (main ones) |
|---|---|---|
| assistant | parentUuid, isSidechain, message, requestId, type, uuid, timestamp, perTurnEffort, userType, entrypoint, cwd, sessionId, version, gitBranch | requestRef, requestedModel, effort, apiBlockIndex, advisorModel, serverClassifierRequest (all but the 5 error rows); agentId, attributionAgent (subagents); thinkingDurationMs, thinkingDisplay, toolInputStreamMs, wireToolInputs, attributionSkill, attributionPlugin, attributionMcpServer, attributionMcpTool, sessionKind, and the error group (error, apiErrorStatus, apiErrorType, quotaLimits, isApiErrorMessage) |
| user | parentUuid, isSidechain, type, message, uuid, timestamp, userType, entrypoint, cwd, sessionId, version, gitBranch | promptId (all but 3); toolUseResult, sourceToolAssistantUUID, permissionDecision, sandboxed (tool results); origin, promptSource, permissionMode, turnOrigin, turnPosition (prompts); agentId, isMeta, toolDenialKind, isCompactSummary, toolEndsTurn |
| attachment | parentUuid, isSidechain, attachment, type, uuid, timestamp, userType, entrypoint, cwd, sessionId, version, gitBranch | agentId, rendered, renderedRole, slug, sessionKind |
| system | parentUuid, isSidechain, type, subtype, timestamp, uuid, userType, entrypoint, cwd, sessionId, version, gitBranch | durationMs, messageCount, pendingBackgroundAgentCount (turn_duration); compactMetadata, logicalParentUuid (compact_boundary); hook* (stop_hook_summary); url (bridge_status) |
| queue-operation | type, operation, timestamp, sessionId | content, reason, commandUuid, deliveryId |
| api-request | type, sessionId, id, timestamp, version, querySource, shapeHash, params, keep, tail, cacheControl, requestDigest | base, agentId, thread, echoWireToolInputs |
| cost-state | type, sessionId, totalCostUSD, totalAPIDuration, totalAPIDurationWithoutRetries, totalToolDuration, totalLinesAdded, totalLinesRemoved, totalDuration, startTime, modelUsage, hasUnknownModelCost | none |
| pr-link | type, sessionId, prNumber, prUrl, prRepository, timestamp | none |
| small state rows (mode, permission-mode, ai-title, atis-latch, bridge-session, last-prompt, tools-used, agent-name, custom-title, session-owner) | type, sessionId, plus one to five payload keys | lastPrompt is missing on 33 of 1,327 |

### Schema drift

Only 2.1.312 and 2.1.325 have enough records to compare properly. 2.1.355 is one session, so an absence there means little; a key present on 100% of its rows is a real addition.

| Version | Appeared | Evidence |
|---|---|---|
| 2.1.325 | `session-owner` type | 0 in 2.1.312, 942 here |
| 2.1.325 | assistant: `madeBy`, `promptCacheRequested` | 0% to 100% |
| 2.1.325 | assistant: `toolInputStreamMs` | 0% to 54% |
| 2.1.325 | user: `turnPromptId`, `mcpCallNotReadOnly` | 0% to 5% and 1% |
| 2.1.355 | `call-started`, `data-flow-records`, `api-request-route`, `worktree-state`, and `relocated` types | 0 earlier; the last two may only reflect a worktree being used |
| 2.1.355 | `dataFlowOn` on user, assistant, and attachment | 0% to 100% |
| 2.1.355 | `toolLimits`, `toolResultScreened`, `rowSource`, `brief` | 0% to between 10% and 81% |
| 2.1.355 | api-request: `thread`, `echoWireToolInputs` | 0% to 100% |

No always-present key was removed between 2.1.312 and 2.1.355. `agent-name` stops after 2.1.312 and `custom-title` after 2.1.308, but both depend on how a session was started. `stop_hook_summary` is missing from 2.1.312 and present before and after, which could be hook configuration as easily as a format change.

`call-started` (14 rows: Bash 10, Skill 3, EnterWorktree 1) carries a tool use id, a tool name, and a timestamp. It covers only some calls, so it is not a general "tool started" signal.

## 3. Session shape

| Per session (n=32) | Min | p25 | Median | p75 | p95 | Max |
|---|---|---|---|---|---|---|
| Wall clock, hours | <0.01 | 0.93 | 2.97 | 14.7 | 59.7 | 109.5 |
| Active, main only, minutes | 0.3 | 11.5 | 32.7 | 54.5 | 138 | 238 |
| Active, whole tree, minutes | 0.3 | 11.5 | 38.1 | 59.8 | 186 | 256 |
| Human prompts | 0 | 2 | 4 | 8.3 | 17.5 | 39 |
| Assistant turns, main | 0 | 23 | 61 | 127 | 241 | 290 |
| Tool calls, main | 0 | 22 | 58 | 144 | 209 | 270 |
| Tool calls, whole tree | 0 | 22 | 95 | 233 | 785 | 1,456 |
| Size of tree, MB | 0.02 | 1.1 | 3.9 | 7.0 | 22.9 | 47.9 |

| Property | Sessions | How it was detected |
|---|---|---|
| Compacted | 8 (25%) | `compact_boundary`; all 8 were automatic, once each. Tokens before: 221,515 to 428,139. After: 18,151 to 34,249. Took 39 to 98 s |
| Resumed or continued | at least 3 (9%) | No resume marker exists. 3 sessions have timestamped records after a `cost-state` row, which appears to be written at exit |
| Idle gap over 1 h, then continued | 16 (50%) | 4 (13%) had a gap over 24 h |
| Forked sessions | 0 found | No main transcript shares a `uuid` with another. Forked *subagents* exist (5) |
| Headless or SDK | 1 (3%) | `promptSource` or `querySource` is `sdk` |
| Background session | 1 (3%) | `sessionKind: bg` |
| Started from the desktop app | 1 (3%) | `entrypoint: claude-desktop`; the rest are `cli` |
| Run in a worktree | 2 (6%) | `cwd` contains a worktrees folder |
| Changed `cwd` mid-session | 15 (47%) | more than one `cwd` |
| Changed branch mid-session | 15 (47%) | more than one `gitBranch` |
| Remote Control bridge | 26 (81%) | `bridge-session` |
| Linked a pull request | 17 (53%) | `pr-link` |
| No assistant turn at all | 2 (6%) | opened and left |

Every recorded `permissionMode` is `auto`.

## 4. Subagent fan-out

17 of 32 sessions (53%) used subagents.

| Measure | Min | p25 | Median | p75 | p95 | Max |
|---|---|---|---|---|---|---|
| Subagents per session that has any (n=17) | 1 | 3 | 4 | 9 | 26.4 | 48 |
| Peak concurrent in one session (n=17) | 1 | 1 | 2 | 4 | 8.2 | 9 |
| Duration, first to last record, minutes (n=149) | 0.1 | 1.7 | 4.9 | 11.0 | 35.9 | 233 |
| Assistant turns per subagent | 1 | 6 | 16 | 35 | 86 | 248 |
| Tool calls per subagent | 2 | 7 | 17 | 37 | 90 | 268 |
| Output tokens per subagent | 400 | 6,803 | 17,610 | 31,010 | 83,790 | 156,200 |
| All tokens per subagent (mostly cache reads) | 19 k | 307 k | 1.27 M | 3.75 M | 13.5 M | 42.2 M |

- **Peak concurrency by session**: 9, 8, 8, 5, 4, 3, 3, then five sessions at 2, and five at 1. Counting only active windows changes one 8 to a 7. The live session is one of the 8s.
- **Time at each width** (active windows): 1 subagent 7.16 h, 2 for 1.48 h, 3 to 5 for 0.91 h, and 6 to 9 for 0.75 h. Wide fan-out is brief, about 7% of subagent time.
- **Width per API response** (108 dispatching responses): 1 call 89 times, 2 calls 9, 3 calls 3, 4 calls 6, and 8 calls once.
- **Width per prompt** (35 prompts that dispatched): median 1, p75 4, p95 8.9, max 41. The 41 were spread over a long run, not launched together.
- **Nesting**: 143 at depth 1, 6 at depth 2 (all in `parentAgentId`), none deeper.
- **Shape**: 133 background, 16 foreground (`requestShape`).
- **Types**: general-purpose 119, custom or plugin 18, web-fetch 6, fork 5, and Explore 1.
- **Model**: 81 of 149 (54%) differ from what the main thread was using when they started. Children ran Opus 5.5 (58), Sonnet 5.5 (55), Haiku 5.5 (18), Fable 5.2 (10), and Opus 5.6 (8). None changed model midway.
- **Own worktree**: 6.
- **Workflows**: 2 runs in 1 session, 10 agents. **Agent teams**: no team records seen. `SendMessage` was called 38 times, and 104 main-thread turns that ended were followed by a `peer` message.
- **Linking**: all 139 direct subagents have a meta `toolUseId` that resolves to a recorded call. The 10 workflow agents have none.
- **Ending**: `finished: true` on 130 of 149; the other 19 lack the key. It is never `false`.
- 20 subagents had an internal gap over 5 minutes, and 2 had one over an hour, so silence is not an end signal.

## 5. Tool-call mix

6,744 calls, 37 distinct tool names. 98 calls (1.5%) were MCP, across 6 servers: tracker 71%, home automation 8%, an unnamed connector 7%, virtualization host 6%, network 5%, and storage 2% of MCP calls.

Duration is result timestamp minus call timestamp, so it includes any wait for approval. Only 19 built-in names exist, so this is the full list rather than a top 25.

| Tool | Calls | Share | Errors | Median s | p95 s |
|---|---|---|---|---|---|
| Bash | 5,127 | 76.0% | 3.0% | 1.11 | 62.0 |
| Monitor | 418 | 6.2% | 1.2% | 0.67 | 1.3 |
| Read | 210 | 3.1% | 0% | 0.15 | 0.6 |
| Edit | 165 | 2.4% | 1.2% | 2.19 | 13.7 |
| SubagentHandback | 156 | 2.3% | 0% | 0.12 | 0.4 |
| Write | 151 | 2.2% | 1.3% | 0.21 | 5.4 |
| Agent | 148 | 2.2% | 0% | 0.28 | 41.2 |
| ToolSearch | 77 | 1.1% | 0% | 0.01 | 0.6 |
| SendMessage | 38 | 0.6% | 0% | 0.11 | 2.7 |
| Skill | 36 | 0.5% | 0% | 0.06 | 0.4 |
| TaskStop | 33 | 0.5% | 3.0% | 0.01 | <0.1 |
| WebFetch | 32 | 0.5% | 6.2% | 1.51 | 11.1 |
| WebSearch | 20 | 0.3% | 0% | 6.67 | 8.0 |
| AskUserQuestion | 15 | 0.2% | 13.3% | 148 | 5,007 |
| StructuredOutput | 10 | 0.1% | 0% | <0.01 | <0.1 |
| `bash` (wrong case, always fails) | 4 | 0.1% | 100% | <0.01 | <0.1 |
| ReadNotifications | 3 | <0.1% | 0% | 0.03 | <0.1 |
| Workflow | 2 | <0.1% | 0% | 423 | 793 |
| EnterWorktree | 1 | <0.1% | 0% | 0.24 | 0.24 |
| MCP, all servers | 98 | 1.5% | 0% | 2.91 | 5.7 |

- **Overall**: median 0.79 s, p75 3.1 s, p95 47 s. 285 calls took over 1 minute and 23 over 5 minutes. 2.6% were flagged as errors.
- **Background work is under-reported here.** 180 Bash calls moved to a background task, and background agents and monitors return at once. Their real run time is not in the call-to-result gap.
- **Parallel calls**: 5,690 of 6,130 tool-using responses (93%) make one call; the most is 10.
- **Permissions**: 6,695 results carry `permissionDecision`: 6,685 accept and 10 reject. The source was config for 6,676, the user for 16 (13 of them question answers), and a hook for 3. `toolDenialKind` appears 11 times: 6 blocked by auto mode, 4 by a permission rule, and 1 by the user.

## 6. Tokens

**Count each `message.id` once.** One response is written as several `assistant` records, one per content block, each repeating the same `usage`. Summing records gives 1.96 billion tokens, against 1.05 billion when deduplicated. Forked subagents also copy earlier responses into their own files (35 duplicate copies), so dedupe across files as well.

| Deduplicated | Input | Output | Cache creation | Cache read | Total |
|---|---|---|---|---|---|
| Main thread | 6,209 | 2.07 M | 10.97 M | 551.7 M | 564.8 M |
| Subagents | 7,976 | 3.65 M | 17.65 M | 462.5 M | 483.8 M |
| **All** | **14,185** | **5.72 M** | **28.62 M** | **1,014.2 M** | **1,048.6 M** |

Subagents produce 64% of output tokens and 46% of all tokens. Cache reads are 97% of the total.

| Model | Output | Cache creation | Cache read | Total |
|---|---|---|---|---|
| Opus 5.5 | 3.75 M | 17.42 M | 711.0 M | 732.2 M |
| Fable 5.2 | 0.55 M | 4.09 M | 114.1 M | 118.7 M |
| Haiku 5.5 | 0.48 M | 1.83 M | 96.5 M | 98.8 M |
| Sonnet 5.5 | 0.94 M | 4.75 M | 92.4 M | 98.1 M |
| Opus 5.6 | 0.01 M | 0.53 M | 0.3 M | 0.8 M |

Per session tree (deduplicated within a file only, which overstates the few trees with forks):

| | p25 | Median | p75 | p95 | Max |
|---|---|---|---|---|---|
| Input | 51 | 204 | 465 | 1,682 | 3,122 |
| Output | 15.8 k | 102 k | 239 k | 633 k | 1.07 M |
| Cache creation | 138 k | 383 k | 972 k | 3.50 M | 5.52 M |
| Cache read | 1.83 M | 11.7 M | 32.9 M | 138 M | 206 M |

**Per hour of active time** (29 trees with at least 5 active minutes): output median 157 k, p95 413 k, max 443 k; all tokens median 20 M, p95 74 M.

**Cost**: 23 sessions have `cost-state` rows. Taking the largest `totalCostUSD` in each: median 7.50, p75 16.87, max 81.81, sum 296.90 USD, as recorded by Claude Code and not checked against prices or a bill. The value never decreased within a session. Nine sessions have none.

## 7. Concurrency across sessions

Share of the 26.2 hours when at least one thing was active (5-minute windows):

| At once | Sessions | Distinct projects | Agent threads (main plus subagents) |
|---|---|---|---|
| 1 | 90.4% | 90.4% | 67.4% |
| 2 | 9.4% | 9.3% | 19.3% |
| 3 | 0.2% | 0.2% | 6.1% |
| 4 to 5 | none | none | 3.3% |
| 6 to 8 | none | none | 3.6% |
| 9 to 11 | none | none | 0.3% |
| **Maximum** | **3** | **3** | **11** |

Widening the idle threshold to 15 minutes still gives a maximum of 3 sessions. Counting sessions as open from first to last record also gives 3. The maximum of 11 threads did not come from the live session.

## 8. Waiting

A main-thread response with `end_turn` followed by a new message was answered by the human 175 times, by a `peer` (another agent) 104 times, and by a task notification 72 times. So half of ended turns were not waiting for the human.

| Gap until the human replied (n=175), minutes | p25 | Median | p75 | p95 | Max |
|---|---|---|---|---|---|
| | 1.7 | 3.9 | 17.3 | 416 | 6,112 (4.2 days) |

73 (42%) exceeded 5 minutes, 25 (14%) exceeded 1 hour, and 9 (5%) exceeded 8 hours. A last turn that was never answered is not counted.

- **Turn length** (381 `turn_duration` rows): median 0.7 minutes, p75 2.7, p95 20.6, max 240.
- **Turn ended with background agents still running**: 137 of 381 (36%), from `pendingBackgroundAgentCount`.
- **Questions**: 15 `AskUserQuestion` calls, median wait 148 s, longest 3.2 h.
- **Permission prompts**: no record marks a prompt being shown. 16 results have a user decision as their source, but 13 of those are answers to `AskUserQuestion`, so only 3 real approvals (2 Read, 1 Workflow) were seen. A pending prompt is therefore invisible in the transcript until it is answered. The `PermissionRequest` and `Notification` hooks are the likely live source (not tested here).

## 9. Event rates and sizing

"Eventful" keeps user, assistant, system, queue-operation, pr-link, call-started, started, and result. Records with no timestamp take the last one before them.

| | All records | Eventful |
|---|---|---|
| Total | 48,064 | 22,979 |
| Per active hour, by session tree: median / p95 | 1,342 / 3,854 | 527 / 1,638 |
| MB per active hour, raw: median / p95 | 6.5 / 15.1 | 3.0 / 8.4 |
| Machine-wide records per minute: median / p95 / peak | 24 / 110 / 426 | 11 / 53 / 300 |
| Per active day: median / p95 / max | 1,060 / 7,848 / 8,820 | 424 / 3,758 / 5,124 |
| Raw MB per active day: median / max | 5.4 / 47.9 | 1.9 / 22.0 |

(22 records in files with no timestamp at all are left out.)

**Estimate for this machine**, one row per record, content stripped, before indexes:

| Scenario | Rows per 30 days | At 300 bytes | At 600 bytes |
|---|---|---|---|
| Last 30 days, all records | 47,129 | 14 MB | 28 MB |
| Last 30 days, eventful only | 22,585 | 7 MB | 14 MB |
| Busiest 7 days, sustained, all records | 86,220 | 26 MB | 52 MB |

The 64-day average (22,530 per 30 days) is too low to use, because older transcripts have been deleted.

## 10. Structural findings for a live adapter

| Finding | Number | Consequence |
|---|---|---|
| Records with no `timestamp` | 12,832 (27%) | Mostly repeated state rows. Stamp them on arrival |
| Timestamps that go backwards | 1,107 records in 88 of 183 files | Median 45 ms, p95 74 s, max 3.1 h. File order is not time order |
| Cause of large reversals | mostly `queued_command` attachments (196 of the reversals over 5 s) | They carry the time they were queued, not written |
| Duplicate `uuid` inside one file | 0 | Good key within a file |
| `uuid` in more than one file | 67 (37 in two files, 30 in six) | All from forked subagents. Key on file or agent id plus `uuid` |
| Timestamped records with no `uuid` | 9,352 | `api-request` (which has its own `id`), `queue-operation`, `pr-link`, and others need a file offset as key |
| Long silence, then append | longest gap per session: median 1.0 h, p95 54 h, max 102 h | Never close a session on a timeout alone |
| File `mtime` over 1 h after the last timestamp | 18 of 32 main files, up to 53 days | `mtime` does not mean agent activity |
| Records over 100 kB | 69 | attachment 33, user 16, api-request-shape 12, assistant 4, and api-request-blob 4 |
| Records over 1 MB | 1 (a `user` record, 1.29 MB) | Line buffer must not be capped at 1 MB |
| Invalid UTF-8 | 0 lines | |
| Unparseable complete lines | 1 | Skip and count |
| Truncated last line | 0 at the snapshot | Can still happen mid-write |
| Broken `parentUuid` links | 0 | Every non-null parent resolves |

## Implications for the design

1. **Volume is not the constraint.** Tens of thousands of rows and 14 to 52 MB per machine per month fits SQLite on a 3 GB host easily. Two machines at the busiest observed rate would be roughly 1.25 GB a year at 600 bytes, before indexes.
2. **Size ingest for bursts.** The peak was 426 records in a minute, about 7 per second, against a median of 24. Batches every second or two are enough. Reconnect backfill is the larger load: the biggest day was 8,820 records.
3. **Filter at the collector.** Dropping `api-request*`, attachments, and repeated state rows halves both the row count and the raw bytes, before any content is stripped. State rows such as `mode` should be sent only on change.
4. **Draw 10 to 12 lanes well, and list about 50.** Peak was 9 concurrent subagents in a session and 11 threads on the machine, but one session accumulated 48. Finished agents need to collapse. One or two threads is the normal case (87% of active time), so the view must also look right when nearly empty.
5. **Two levels of nesting occur; depth 2 is rare.** Model the tree with a parent id anyway. Read workflow agents from their own folder, as they have no `toolUseId`.
6. **"Turn ended" does not mean "waiting for you".** Half of ended turns were resumed by an agent or a notification, and 36% ended with background agents pending. Use `pendingBackgroundAgentCount` to tell them apart.
7. **Transcripts cannot show a pending permission prompt.** A live "needs you" state needs hooks. Approvals are rare here (3 seen, everything in `auto` mode), so questions and finished turns are the more common reasons to need the human.
8. **Retention is a reason for the hub.** Local transcripts seem to vanish after about 30 days, and 25 of 56 known sessions are already gone. Keeping stripped events for a year or more is cheap; the collector must backfill well inside 30 days.
9. **Reliable fields**: `sessionId`, `uuid` (within a file), `parentUuid`, `message.id`, `usage` (once deduplicated), `version`, `cwd`, tool use ids, and the meta file's `agentType`, `spawnDepth`, `requestShape`, and `toolUseId`. **Unreliable**: `mtime`, file order as time order, `cwd` and `gitBranch` as fixed session attributes, `finished` as the only end signal, and any resume marker.
10. **Expect drift.** Five versions in nine weeks, with new record types and new always-present keys in both recent steps, but no always-present key lost. Ignore the unknown, count it, and keep a recorded fixture per version. Do not carry these concurrency figures over to several machines until the laptop is profiled.
