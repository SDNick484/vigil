# Spike A: live events from Claude Code

Measured 2026-12-23 with Claude Code 2.1.355, `watchfiles` 1.3.0, and Python 3.14.10, on Linux under WSL2 with the Claude home on a Windows drive (`9p` mount). One machine, small samples, `--model haiku`.

## Verdict

1. **Use the registry, the transcripts, and the subagent meta files, and read them by polling.** Together they covered every event in the list, for sessions vigil did not start and with no configuration. A throwaway collector polling every 250 ms printed 63 of 63 expected events, median 186 ms and worst 372 ms after the event.
2. **Do not rely on file watching here.** Inotify delivered nothing on the Windows drive, for writes from Linux or from Windows. `watchfiles` hides this: on WSL it silently switches to polling the whole tree, which cost about 8% of a core.
3. **The registry behaves in a real terminal as it did in headless probes.** All 21 prompts and questions opened, and all 22 answers cleared, within 90 ms.
4. **Hooks are not worth asking the owner to install for v1.** They are faster by about 0.1 s, which a live page does not need, and they have gaps of their own. The one thing they add is which subagent and which tool a prompt belongs to. Reconsider them if remote approval is wanted.
5. **OpenTelemetry is not a live source.** It never reports a start, and it carries the account's email address.
6. **Do not build sleep detection on `CLOCK_BOOTTIME` minus `CLOCK_MONOTONIC` under WSL2.** I expect it to stay at zero. Compare wall time with monotonic time, and also check for a long tick.

**Still UNVERIFIED**

- What the clocks do across a real sleep. The owner needs to run `spikes/a/sleepwatch.py` (see question 4).
- Workflow agents live. The collector reads `subagents/workflows/wf_*/` and parsed the existing files, but no workflow was run during the spike.
- Inotify when the Claude home is on a native Linux filesystem. Inotify worked on ext4 in the control test, but not with a real Claude home.
- `sandbox request` and `worker request` in `waitingFor`, background (`--bg`) sessions, and auto permission mode. All runs used the default mode.
- Load with many busy sessions at once.

## What contradicts the design

| Design | Found | Suggested change |
| - | - | - |
| Section 8: compare the two clocks to detect sleep | Both exist and differ by 0. Nothing in the guest is expected to record the sleep | Make the "fallback" the main method |
| Section 6: `id` hashes the source identity and the record's own id | A fork copies its source's records. In a test fork, 129 of 180 records and 20 of 21 message ids were copies. If the id includes the session, usage counts twice | Key usage on the message id and tools on the call id, without the session. Skip copied records |
| Section 11: `waitingFor` admits an item | `waitingFor` is also `dialog open` when a person opens `/model` themselves | Admit only `permission prompt` and `input needed`, plus the untested values once seen |
| Section 11: "nothing is running in the background" from `pendingBackgroundAgentCount` | That count was absent when a background **shell** was running. The registry said `shell` | Use the registry status as well |
| Section 7: `claude agents --json` as the fallback | It reports `shell` as `busy` | Acceptable as a fallback, but it cannot tell the two apart |
| Section 6: `permission.resolved` has an outcome | The registry shows that a prompt closed, not how | Emit it at once, and take the outcome from the transcript's tool result |
| Section 6: `permission.requested` names a tool | The registry names neither the tool nor the agent | Join with open tool calls, and leave it empty when more than one is open |

## 1. Sources compared

Four headless sessions with 34 turns. Each row is delay after the matching line on stream-json, in ms, as median (max). Negative means earlier than the stream. A dash means the source has no such signal. OTel ran with a 1 s export interval in three sessions and the default 5 s in one.

| Event | n | Registry | Transcript or meta | Hook | OTel |
| - | - | - | - | - | - |
| Session start, from process launch | 4 | 173 (182) | 471 (1232) | 180 (187), command hook only | 1185 (5156), first record |
| Session end, from stdin close | 4 | 13 (16) | 36 (74), `cost-state` | 22 (115) | - |
| Turn end | 34 | 15 (18), **30 of 34** | 22 (71) | -5 (-4) | 434 (4368) |
| Tool start | 35 | - | 159 (409) | 18 (241) | **-** |
| Tool end | 31 | - | 120 (198) | -2 (-1) | 997 (4999) |
| Tool end, denied by a person | 4 | - | 132 (195) | **0 of 4** | `tool_decision` only |
| Subagent start, foreground | 4 | - | meta 118 (140) | 2 (2) | - |
| Subagent start, background | 4 | - | meta 50 (113) | 3 (4) | - |
| Subagent stop, foreground | 4 | - | meta 44 (106) | -12 (-12) | 412 (4159) |
| Subagent stop, background | 4 | - | meta 66 (127) | -2 (-2) | 457 (990) |
| Permission opens | 16 | 13 (18) | 28 (148), the tool call only | 1 (1) | - |
| Permission closes | 16 | 14 (25) | 702 (1328), when the tool ends | 1054 (1138), 12 of 16 | 1003 (5003) |
| Question opens | 4 | 13 (19) | 103 (117) | 1 (1) | - |
| Question closes | 4 | 17 (24) | 118 (133) | 4 (5) | 1004 (5003) |

Registry and transcript figures include the test poller's own delay, so they are upper bounds. With a tighter reader (8 ms per pass), a tool result reached the transcript 105 ms after the stream (median, n = 18) and a tool call 128 ms after it (n = 18, worst 877 ms).

**Gaps to know about**

- **Turn end, registry.** The four misses are turns that ended with a background subagent still running. The registry stays `busy`, which is arguably right, but only the transcript or the `Stop` hook marks the turn.
- **Transcript.** An open tool call looks the same whether the tool is running or waiting for a person. Only the registry tells them apart.
- **Hooks, closing edge.** `PermissionRequest` has no counterpart. `PostToolUse` arrives when the tool ends, and never after a denial.
- **Hooks, session start.** HTTP hooks on `SessionStart` never arrived (0 of 8). The command hook beside them did (8 of 8).
- **Hooks, phantom subagents.** In a terminal, `SubagentStop` also fired about 1 s after most turns with an empty `agent_type`, no `SubagentStart`, and no meta file. Ignore those.
- **Hooks, cost.** A command hook using `curl` arrived 12 ms after its HTTP twin (30 against 18 ms).
- **OTel privacy.** Records carried `user.email`, `user.account_id`, `user.account_uuid`, `user.id`, and `organization.id`.

## 2. A real terminal

Claude Code ran in a pseudo-terminal in default permission mode, and keys were sent to answer. In ms:

| Edge | n | Min | Median | Max |
| - | - | - | - | - |
| Enter on a prompt, to registry `busy` | 24 | 28 | 41 | 64 |
| Dialog drawn, to registry `waiting` read | 21 | -15 | 4 | 26 |
| Key pressed, to registry cleared read | 22 | 21 | 37 | 90 |
| Dialog drawn, to `PermissionRequest` hook | 21 | -23 | -17 | -6 |

| Situation | Registry shows |
| - | - |
| Permission prompt, including one from a background subagent | `waiting`, `permission prompt` |
| `AskUserQuestion` | `waiting`, `input needed` |
| `/model` opened by the person | `waiting`, `dialog open` |
| Esc on a prompt | Straight to `idle`. The transcript says `user-rejected`; the only hook is `Interrupt` |
| Two parallel calls that both need approval | Two separate `waiting` periods, 0.3 s apart |
| Turn ended, background shell still running | **`shell`** |
| The same, in a headless run | `idle` |
| Turn ended, background subagent still running | `busy` |
| `!sleep 5` typed by the person | `busy` |
| `/clear` | Same process and file, new `sessionId`. The old session must be ended |
| Process killed | File stays, last status kept. Detect it with the pid and `procStart` |

- `status: "shell"` means that the turn is over and a background shell is still running. Treat it as idle with background work.
- The `Notification` hook came 6.0 s after the one prompt held open long enough to trigger it.
- Torn reads happen: 10 unparsable reads against 221 recorded state changes. Keep the last good value and read again.
- A subagent whose session was killed never gets `finished` (2 of 2). End its run when its session ends.

## 3. File watching on the Windows drive

**Control test.** The same script appended to a file and created another, in a scratch folder on each filesystem.

| Watcher | ext4 | `/mnt/c`, written from Linux | `/mnt/c`, written from Windows |
| - | - | - | - |
| Raw inotify | All events | None | None |
| `watchfiles`, `force_polling=False` | All events | None | None |

The watches were accepted without an error, so the failure is silent. With a live session, `watchfiles` with `force_polling=False` saw no events in 58 s, while a tight poller saw the session's files change throughout.

`watchfiles` turns polling on by itself when the kernel name contains `microsoft-standard`. That is why vigil's current watcher works here.

**Polling.** Delay is after a tight reference reader. CPU is a share of one core.

| Method | Registry, median (max) ms | Transcript, median (max) ms | Missed | CPU |
| - | - | - | - | - |
| Poll registry and a few transcripts, 250 ms | 187 (246) | 69 (238) | 0 of 68 | 0.4% to 1.5% |
| The same, 1 s | 792 (982) | 406 (849) | 0 of 75 | 0.2% to 0.7% |
| `watchfiles` default, whole tree (138 folders, 481 files) | not measured cleanly | not measured cleanly | n/a | 8.5% |

- The lower CPU figure is from a run with 6 or 7 files and the higher one from a run with 12. Windows' own share of the file server work was not measured.
- Poll live sessions only, at 250 ms, and sweep the whole tree rarely. Skipping registry files whose pid is gone matters, because most of them are stale.
- vigil's current watcher probably pays the 8.5% today. That is separate from this project and worth its own issue.

## 4. Sleep detection under WSL2

Both clocks exist and their difference is 0 after 6 days of uptime. The Windows event log shows no sleep in that time, so this says nothing about a sleep.

**Expectation (inferred, not measured).** `CLOCK_BOOTTIME` moves ahead only when the Linux kernel itself suspends. When Windows sleeps, the virtual machine is frozen from outside, so Linux has nothing to count. Either both clocks stop and wall time later jumps ahead of them, or all three jump together. In neither case do boot and monotonic time diverge.

**Test for the owner.** In the WSL terminal, from the folder that holds the script, run:

    python3 sleepwatch.py | tee sleepwatch.log

Put Windows to sleep for at least 5 minutes, wake it, wait 2 minutes, and press Ctrl+C.

| Output | Meaning |
| - | - |
| `JUMP` with only `wall` large | Expected. Use wall minus monotonic |
| `JUMP` with all three large | Use a long tick as the signal |
| `JUMP` with `wall` and `boot` large | The design's method works after all |
| No `JUMP` | Neither method works |

A process that is stopped and continued also makes all three jump (checked with a 14 s stop), so a long tick alone does not prove a sleep.

## 5. The throwaway collector

`spikes/a/collector.py`, polling every 250 ms, against one headless session with 9 prompts:

| Event | Seen | Median ms | Max ms |
| - | - | - | - |
| `session.started`, from process launch | 1 of 1 | 342 | 342 |
| `tool.started` | 13 of 13 | 231 | 372 |
| `tool.finished` | 13 of 13 | 189 | 279 |
| `permission.requested` | 8 of 8 | 201 | 262 |
| `permission.resolved` | 8 of 8 | 203 | 255 |
| `turn.finished` | 11 of 11 | 97 | 234 |
| `agent.started` | 4 of 4 | 96 | 228 |
| `agent.finished` | 4 of 4 | 227 | 247 |
| `session.ended` | 1 of 1 | 27 | 27 |

In a terminal session, three prompts were reported 26 to 177 ms after the dialog was drawn, and a killed process was reported after 185 ms.

- **Stable ids: yes.** Two scans gave identical ids. Reading the files in the opposite order gave the same 583 events.
- **Usage counted once: yes.** 258 usage records became 218 events for 218 message ids. Over the whole history, 6,932 messages had 13,181 usage records, and the figures never differed within a message.
- **Forks.** Copied assistant records name their source in `requestSessionId`. Copied `user` records do not, so the collector matches tool results by call id. The first version got this wrong.
- **Resume** keeps the session id and the file.
- **Full history** (about 230 MB) took 2.5 s of CPU and gave 23,227 events. It found one record type missing from the inventory: `declined-call`.

**Limits.** Registry states between two polls are lost, and cannot be replayed after a restart. Meta files hold no times, so `agent.started` and `agent.finished` use the time they were read, which changes on a rescan although the id does not. Take the times from the agent's transcript instead.

## 6. Lead identity

A script run through the Bash tool recorded variable names and hashed values.

| Variable | Main agent | Foreground subagent | Background subagent |
| - | - | - | - |
| `CLAUDE_CODE_SESSION_ID` | Matches stream-json and the transcript name | Same value | Same value |
| `CLAUDE_PID`, `CLAUDE_CODE_MESSAGING_SOCKET`, `CLAUDE_CODE_CHILD_NOTES_DIR` | Set | Same value | Same value |
| `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_CODE_SESSION_ATTENDED` | Set | Same value | Same value |
| `CLAUDECODE`, `CLAUDE_CODE_CHILD_SESSION`, `AI_AGENT` | Set | Same value | Same value |

- `CLAUDE_CODE_SESSION_ID` is enough to identify the lead **session**.
- **Nothing identifies a subagent.** `vigil delegate run` cannot tell whether the main agent or a subagent called it.
- `CLAUDE_CODE_MESSAGING_TOKEN` is also in the environment and is a secret. A worker started by the lead would inherit it, so the runner should pass a short list of allowed variables.
- In a terminal session, `CLAUDE_PID` matched the registry's pid, and after `/clear` a command saw the new session id, which matched the registry too.

## Method notes

- Hooks came from a `--settings` file in the scratch folder, and OTel from environment variables, both to a local sink. No settings file under `<claude-home>` was edited.
- Inherited `CLAUDE*` variables were removed, and user settings and MCP servers were left out (`--setting-sources project --strict-mcp-config`), so startup times here may be lower than in daily use.
- An early watcher comparison was discarded, because its "inotify" was really `watchfiles` polling and its reference reader was slow.
- One interrupt test may have hit a turn that had already ended. The Esc results above come from the prompts and from a running tool.

## Leftovers

- 12 project folders with 14 transcripts under `<claude-home>/projects/`. Their names end in `vigil-spike-a-` plus `h1` to `h4`, `t1` to `t4`, `wa`, `wb`, `wc`, or `x1`.
- 2 stale registry files, `1477893.json` and `1517655.json` in `<claude-home>/sessions/`, from the two sessions killed on purpose. Each has a `.key` file beside it.
- 4 trusted-folder entries (`t1` to `t4`) that Claude Code added to its own `.claude.json`, because the terminal runs had to accept the trust dialog.
- A temporary folder in the Windows user's temp directory was created for the control test and removed.
- Every process started for the spike was stopped.
