# Hormesis Workspace as prior art for vigil

Read-only source study. Nothing was installed, built, or run, so every "measured" claim below is Workspace's own, quoted from its comments or docs. vigil has not reproduced any of them.

- **Commit studied:** `38345719e52b1068c01c80c95e5b1a3a898ad5f7` (2026-12-13), `main` of the SDNick484 fork. App version 1.0.6.
- **Paths** are relative to the Workspace repo root. `S/` means `src/main/services/`, `V/` means `src/renderer/views/`, `SH/` means `src/shared/`, and `VH/` means the `home` folder inside `V/`.
- **UNVERIFIED** marks anything inferred and not read in code.
- Many comments cite evidence files under `tmp/next191/`. Those are not in the public repo, so the underlying measurements cannot be checked.
- Harness versions named here are those Workspace tested. Re-verify each one against the installed version before relying on it.

### Fork versus upstream

Only the fork is configured as a remote. The split comes from `docs/linux-port-baseline.md` (baseline commit `6576ebf`, upstream 1.0.6) and the commit log.

- **Fork-specific:** the Linux port, the Linux CI job, Linux process naming, Linux window chrome, Antigravity on Linux, and the temporary-directory allowlist tests.
- **Upstream:** everything else in this document, as far as the log shows. The authorship of Linux `/proc/<pid>/environ` reading and the missing-`lsof` handling is UNVERIFIED.

Linux lessons from the port, all relevant to vigil:

- `ps comm` is a name cut to 15 characters, never a path.
- ext4 reuses inodes, so an inode alone does not identify a file generation.
- `ps -E` for environment is macOS only.

## 1. What Workspace is

Workspace is an Electron desktop app that hosts ordinary `claude` and `codex` processes in its own pseudo-terminals and draws them on one map. The main process (`src/main/`) owns the terminals, the services, and an Express API on loopback port 7020. A React renderer draws the UI through a preload bridge. A separate stdio MCP server (`mcp-server/`) runs beside each agent and proxies tool calls to that API. State is one SQLite database plus many JSON stores in the app's user-data folder, with capped scrollback journals per pane. Agents report back through installed Claude Code and Codex hooks, a chained Claude statusline, transcript files, and the terminal byte stream. It is large: about 3,850 tracked files and 493,000 lines. `S/pty-manager.ts` alone is 7,609 lines.

**The structural difference from vigil:** Workspace owns the terminal. Much of its state detection, and all of its typing into agents, depends on that. vigil observes from outside, so only the file, hook, and process signals transfer.

## 2. Home map

### Data model

| Element | Definition | Where |
|---|---|---|
| Node | Project, group, run, agent, or graph node. An agent has pane id, session id, state, role, spawner, and what it waits on | `V/home-map-model.ts:14-85`, `V/home-layout-engine.ts:27-65` |
| Hand-off record | `{id, at, source, target, kind, status, text, replyTo, taskId, closed, reported, delivery}` | `SH/agent-interactions.ts:13-67` |
| Record kinds | `message`, `delegation`, `review`, `reply` | `SH/agent-interactions.ts:19` |
| Record status | `pending`, `delivered`, `failed`, `uncertain`, `withdrawn` | `SH/agent-interactions.ts:21` |
| Edge | Drawn from a message pair, a spawn, or graph structure, with count, opacity, unresolved, and cross-project flags | `V/home-map-model.ts:257-271` |

**Hand-offs are declared, not detected.** The sender calls `workspace.agents.queueInput` with `interactionKind` (`mcp-server/server.ts:1159-1182`), and the API writes the record (`S/api-server.ts:781`). A spawn edge uses the recorded spawner, else the first delegation the pane received (`V/home-map-model.ts:610-621`). Work passed through a shared file or by the human pasting text draws no line.

Three record ideas are worth copying:

- **Delivery is separate from acknowledgement, and both from completion** (`SH/agent-interactions.ts:33-66`). "Delivered" never implies "done".
- **Roles outlive sessions.** An endpoint stores the role it held, so old edges still read after both sessions rotate (`:8-11`).
- **A task id survives retries**, so several receipts form one row of work (`:47-53`).

**Who is waiting on whom** is a pure 121-line function, `SH/handoff-wait.ts`. An idle agent reads "waiting on X" only while its delegation is open, X has sent nothing back, and X has not finished a turn since. "ACK, waiting" does not count as an answer (`SH/handoff-owed.ts:4-20`). The horizon is 72 hours. That file exists because three readers had disagreed about what "still owed" meant.

### Layout and rendering

- One SVG scene, with HTML cards inside `foreignObject` (`V/HomeActivityMap.tsx:2518`).
- Layout is pure and deterministic, with no DOM, clock, or randomness (`V/home-layout-engine.ts:16-25`).
- `V/home-layout-graph.ts` (855 lines) holds the algorithms:
  - Edges are lifted to the level where their endpoints are siblings (`:43`).
  - Layers use Sugiyama ordering with barycenter sweeps (`:69`).
  - Placement is greedy, scored on wire length and shape (`:297`).
  - Wires are routed orthogonally (`:406` onward).
- Edge weights: manages 4, dependency or verification 3, messages by log volume and recency (`:25-37`).
- Semantic zoom has four stops with 10% hysteresis. Cards shrink to chips, slivers, then dots (`src/renderer/lib/home-lod.ts:1-15, 88-134`).

### What makes it legible, and what does not

**Helps:**

- **Wire decay.** The maintainer found too many lines. At rest, 139 of 143 wires were spawn lines. A wire now stays only if there was traffic in the last 60 minutes, someone is waiting, or it is active run structure (`VH/wire-decay.ts:12-30`, `SH/wire-quiet.ts:3`). Selecting or hovering a card reveals its own wires.
- **Containers for project and group**, with the lead at the top.
- **Stable positions.** Cards do not move at rest, and width changes never shift the top-left corner (`V/home-traffic.ts:33-46`).
- **Folding** of sleeping agents into a count.

**Hurts:**

- Free-form manual layout drives most of the complexity. The layout comments record repeated fixes for voids, tall columns, and jumping cards.
- One layout drift placed a region at about 1e9 units and crashed the page through an unbounded spatial index (`V/home-layout-graph.ts:415-422`).
- Text, zoom, card size, and saved geometry are coupled, which needs dozens of files under `VH/`.

**For vigil:** use fixed containers (machine, project, agent) with automatic layout and no dragging. Draw only live waits and recent traffic. That should keep most of the value for a small part of the code (UNVERIFIED until prototyped).

## 3. "Needs you"

### What may enter

Only four kinds count as an ask (`SH/needs-you-class.ts:5-21`):

1. `question`: a real question tool call, a turn that ended on a question, or a question handed up by a lead.
2. `permission`: a prompt only the human can answer.
3. `judge`: a decision card.
4. `escalation`: an explicit escalation with a declared need. The needs are decision, secret, payment, legal, real-world, publish, and review (`:24`).

Everything else is classed `health`, `liveness`, `routing`, or `status`, and never interrupts. This rule came from complaints about false alerts, mostly from Codex.

### Detection per harness

| Item | Claude Code | Codex |
|---|---|---|
| Permission | `PermissionRequest` hook, `Notification` hook | `PermissionRequest` hook is **not** enough. Needs the "Action Required" title or a blocked status report |
| Question tool | `AskUserQuestion`, which arrives as a permission-worded notification | `request_user_input`, seen at `PreToolUse` |
| Turn ended on a question | `Stop` payload text through a classifier | `notify` payload text through the same classifier |
| Refused call | `PermissionDenied` hook, or a transcript pattern | Guardian verdicts in child rollouts |

### Deduplication and clearing

- **Clear on proof, never on recency.** A prompt is retired when the `tool_result` for that exact call lands in the transcript (`S/permission-approvals.ts:39-62`). Without proof the row stays.
- **One item per pane for refusals**, naming every action still refused (`S/permission-refusals.ts:11-12`). It closes when the human types, or when the agent moves on.
- **Identity is the pane, not the process.** Sleep, wake, and restart are not answers (`S/question-coordinator.ts:178-182`).
- **"Not a question"** on an inferred ask teaches a rule per agent and kind. On an explicit ask it only closes the item (`S/needs-you-reroute.ts:44-46, 101-103`). Rules can be undone, and they lapse.
- **Calm asks.** If the agent's own status report says it is not blocked, an inferred ask stays listed without an alert (`SH/needs-you-class.ts:33-55`).
- **Orphaned asks.** If the asker is gone, its item can wake it, resume it, show its transcript, or transfer to the lead (`S/needs-you-asker.ts:5-21`).

### How answers flow back

- **Claude permission:** the hook long-polls the API. A decision is printed as hook output. The in-terminal dialog stays live beside it, and the first answer wins. If anything fails, the hook prints nothing and the prompt remains in the terminal (`S/permission-approvals.ts:11-20`). **This is the best remote-answer channel found, because it fails safe and needs no terminal.**
- **Routing:** an allowlisted request goes to the lead for 3 minutes, then to the human's card for 10 minutes, then back to a plain notice (`:22-32`). Founder-only classes skip the lead.
- **Codex permission:** observe only. The human answers in the terminal (`:34-37`).
- **Questions:** the owning lead can answer. After a window the question reaches the human. Durable state lives in the owner's inbox, not a second journal (`S/question-coordinator.ts:24-48`).

### Attention policy

`SH/attention-policy.ts` (182 lines, pure) maps an item, the rules, and the clock to a channel: now, next-sitting, digest, board, or mute. Every decision carries a rule id and one sentence saying why. The most specific rule wins.

## 4. How it observes agents

### Adapter contract

`S/agent-adapters/types.ts:63-102` defines a small interface: name, binary, `matchProcess`, `spawnCommand`, and optional session, list, read, and path methods. The registry holds Claude, Codex, and a feature-flagged Google Antigravity (`S/agent-adapters/index.ts:28-34`). **There is no adapter for Gemini CLI, opencode, or Aider**, although a header comment mentions Gemini and Aider. vigil gets no help there.

### Signal by state

| State | Claude Code | Codex | Reliability |
|---|---|---|---|
| Working | `UserPromptSubmit`, `PreToolUse`, `PostToolUse` | Same hooks (`S/codex-hooks.ts:194`) | Good |
| Blocked on permission | `PermissionRequest` | Hook plus title or status report | Good for Claude, poor from the Codex hook alone |
| Turn ended | `Stop` | `notify` with `agent-turn-complete` | Good, but a turn end is not completion |
| Waiting on own background work | Process tree plus schedule records in the transcript | Process tree | Heuristic, positive evidence only |
| Compacting | `PreCompact` and `PostCompact`, `compact_boundary` record | Item and event records for compaction | Good, with a 10-minute lease |
| Interrupted | Hook process killed, or transcript | `Interrupt` hook | Mixed |
| Stuck | No transcript write and no output for 20 minutes | Same | Heuristic |
| Launch failed | Not applicable | "unexpected argument" text | Good, terminal only |

### The central state classifier

`SH/agent-busy.ts` (455 lines, pure) is the single definition of state. Every counter and dot derives from it (`:1-14`). Order of precedence is gone, starting, blocked, working, awaiting, and idle (`:264-305`). Lessons:

- **Output recency does not mean work.** A parked Claude permission prompt repaints a blinking glyph at about 100 to 130 bytes per second. A resumed agent produced 266 to 11,527 (`:104-149`, Claude 2.1.221).
- **Progress means a hook boundary or a transcript write**, not terminal bytes (`SH/pulse.ts`, `aliveAt`).
- **"Starting" must expire to "unknown"** after 90 seconds (`:189`).
- Unknown is a real state. It is never shown as idle and never flagged as a fault.

### Claude Code: hard-won lessons

**Finding the session**

- `<config>/sessions/<pid>.json` names the conversation of a live process (`S/claude-discovery.ts:434-439, 482`). Claude does not hold the `.jsonl` open, so `lsof` finds nothing.
- If `lsof` is used at all, pass `-n -P`. Without them one probe took 30.06 s against 0.03 s, and 526 processes piled up (`:442-448`).
- "Newest `.jsonl` in the folder" gives the wrong session when two agents share a directory (`:414-428`).
- The project folder name replaces every non-alphanumeric character with `-` (`:815-835`). That is lossy, so read `cwd` from the transcript.
- Do not read a fixed-size head to find `cwd`. One real first line was 17,946 bytes, and the first `cwd` was at byte 36,200 (`:1167-1190`). Read complete lines, and fail closed on null.
- `--resume` is scoped to the working directory, and worktree sessions live under the worktree's folder (`:922-955`).
- Titles come from `ai-title` records near the tail. A `custom-title` record wins (`:1271-1290`).
- Several config roots can exist, so key everything by root.

**Hooks**

- The payload is JSON on stdin. `CLAUDE_NOTIFICATION_MESSAGE` is never populated (`S/hook-toast-script.ts:551-556`).
- `CLAUDE_PID` is set for hooks (measured on 2.1.287, `:74-76`). A nested `claude -p` inherits the environment and runs every hook, so it must be identified and rejected (`S/pane-claude-process.ts:1-12`).
- **Answering a permission prompt fires no hook.** `PostToolUse` is the fact that clears "blocked" (`S/hook-toast-script.ts:504-510`).
- `PermissionRequest` runs beside the dialog (2.1.281). Yes in the terminal leaves the hook running. No or Esc kills the hook process, so a dropped long poll is a signal (`:433-502`).
- `Stop` carries `last_assistant_message` (2.1.220). Fall back to the transcript tail, skipping `isSidechain` records (`:582-657`).
- `PermissionDenied` exists only in newer versions, and only in auto mode. The transcript pattern at `:665` covers the rest.
- `Notification` mixes real prompts with idle nudges. A resumed session fires a nudge about 60 seconds later, suppressed for 180 seconds (`SH/agent-busy.ts:393-455`).
- `agent_id` in a payload marks a subagent.
- Plain stdout from `UserPromptSubmit` becomes model context. Print JSON or nothing.
- An async hook is killed at its timeout, 600 seconds by default (2.1.289), so long polls need an explicit one (`S/hook-toast-script.ts:45-49`).

**Reading transcripts** (`S/agent-activity/tail.ts`, `parser.ts`)

- Bound each read to 256 KiB, retain the partial last line, and check identity plus a head hash to notice a rewrite.
- Pair `tool_use` with `tool_result` by id. Skip sidechains and foreign session ids.

### Codex: hard-won lessons

**Rollout files**

- Path is `~/.codex/sessions/YYYY/MM/DD/rollout-<timestamp>-<uuid>.jsonl`. The first line is `session_meta` with id and `cwd` (0.144.5).
- That line is 20 to 30 KB, because it embeds the base instructions. Read 64 KiB, then up to 1 MiB (`S/codex-discovery.ts:54-63`).
- The `state_N.sqlite` filename is schema-versioned. Rollouts are the more stable interface (`:22-24`).
- The rollout is created lazily, at the first turn (`:181-186`). A new session has no file.
- The date folder is the session's **start** day. Find long-running sessions by modification time.
- Filter out guardian, subagent, internal, review, and title-generation threads (`:124-129`).
- No reliable process-to-session mapping exists (`S/agent-adapters/codex.ts:51-56`). Workspace binds by `cwd` plus start time, earliest unclaimed first.
- Skip leading user records that start with `<` when looking for the first real prompt (`:441-470`).

**Hooks and prompts**

- `~/.codex/hooks.json` supports `UserPromptSubmit`, `PermissionRequest`, `PreToolUse`, `PostToolUse`, and `Interrupt` (`S/codex-hooks.ts:18`). The user must trust the hooks on a Codex screen first.
- **`PermissionRequest` also fires when Codex's own reviewer will decide.** Human need is shown by the title `[ ! ] Action Required` (0.172.0, `SH/codex-human-wait.ts:1-47`). One pane waited 8 hours unnoticed.
- Reviewer verdicts are in guardian child rollouts, matched by an action hash (`S/codex-approval-evidence.ts:57-111`).
- `notify` in `config.toml` passes JSON as the **last argument**, and only for `agent-turn-complete`.
- Codex starts MCP servers with a scrubbed environment. Identity needs an explicit `env_vars` pass-through.

**Launch**

- Resume is the subcommand `codex resume <id>`. Version 0.155.1 rejects `--resume`. That left 29 panes looking idle for 15 hours (`S/agent-liveness.ts:4-31`).
- Match a process on the basename of argv[0] only. A looser pattern matched an editor opening a file named `codex`.

**vigil consequence:** the best Codex "needs a human" signal is a terminal title, which vigil cannot see from outside. Options are a wrapper, tmux's pane title, or an honest "may need you" state driven by the hook plus elapsed time. tmux exposing this title is UNVERIFIED.

### Antigravity

Transcripts are at `~/.gemini/antigravity-cli/brain/<uuid>/.system_generated/logs/transcript.jsonl` (1.4.12 and 1.5.3). They have no completion record, so file growth is the only activity signal (`S/agent-adapters/antigravity.ts`). The contract is provisional.

### OSC 7501, the Program Status Protocol

Agents can report `working`, `idle`, `done`, `blocked`, or `error` as a terminal escape sequence, with a kind of permission, question, or auth (`S/program-status.ts`, revision 0.4). It is the cleanest cross-harness signal found, but only the terminal's owner sees it. Workspace validates the free-text message and then discards it as untrusted.

### Process scanning costs

- Share one `ps` for all adapters, and let the first match win (`S/agent-adapters/index.ts:151-379`).
- Cache by pid **and** command, bound concurrency, and back off on failures. An early version spawned about 100 processes every 15 seconds.
- Bound parallel `stat` calls. More than 2,000 hit the file limit (`S/claude-discovery.ts:93-97`).

## 5. Cross-provider review before merge

Two mechanisms exist.

**Agent graphs** (`S/agent-graph/engine.ts`, 722 lines) are a pure reducer: `step(graph, state, event)` returns new state and actions.

- A verifier receives the producer's brief and recent transcript (`S/agent-graph/runner.ts:982-998`). It must end with `VERDICT: PASS`, or `VERDICT: FAIL` plus a reason.
- A shell gate that exits nonzero is a FAIL whatever the verdict says (`engine.ts:37-38`).
- FAIL returns the exact complaint to the producer. The default is 3 attempts, then the human is asked.
- **A malformed verdict is `incomplete`, not a rejection.** It spends the reviewer's budget of 2, not the producer's (`engine.ts:41-45, 240-275`).
- **A PASS binds to the exact commit and tree reviewed.** If the work changed during review, the reviewer is re-briefed (`:46-49, 78-80`).

**Lanes** (`S/lanes/`, `docs/PLAN-LANES.md`) are the merge path.

- States run assigned, working, delivered, reviewing, passed or failed, staged, and shipped. Maximum 3 rounds.
- Only the recorded reviewer can pass a lane, and only a green gate unlocks it. An agent saying "done" changes nothing.
- Lanes of tier 2 or higher need a reviewer from the other provider (`S/lanes/service.ts:556-579`). If none can start, a same-provider waiver is recorded with its reason. A waiver never replaces a verdict.
- Handoffs carry pointers (branch, commit, report path), never pasted diffs or transcripts.

**Cost:** the plan estimates under 1,000 tokens of harness text per lane. The capacity plan uses about 28% of tokens for reviews as an example. Both are the project's own figures.

**For vigil:** the lane record fits a dispatch board better than the graph engine. The two approaches disagree about sending transcripts to reviewers. Prefer the lane version: diff, report, and gate output.

## 6. Capacity, sleep and wake, stuck checks, and monitors

### Usage readings

| Source | Method | Notes |
|---|---|---|
| Claude, active | Chained statusline script reads `rate_limits` and `context_window` (`S/claude-statusline-script.ts`) | Opt-in, forwards numbers only, runs the user's existing statusline unchanged |
| Claude, idle | `claude --print /usage` with hooks, tools, MCP, and persistence disabled (`S/accounts/idle-usage-reader.ts:16-18`) | Rejected if any tokens were spent. Off by default |
| Codex | Newest `token_count` record with `rate_limits` in the rollout (`S/codex-usage.ts:47-85`) | Labelled undocumented. An unknown shape is an error, never a partial reading |

Readings are kept per session, never pooled, and go stale after 10 minutes. `S/accounts/capacity.ts` (294 lines) estimates time to the limit with a bootstrap error band, and needs at least 6 intervals.

### Sleep and wake

- Sleep kills the process and keeps the conversation id. Wake is a deferred resume (`S/agent-suspension.ts:1-15`).
- An agent that owes anything never sleeps in the background: open hand-off, lane, or uncommitted work. Unknown obligations count as owing (`:60-75`). The rule was added after a sweep retired a reviewer that still owed three rulings.
- Idle floor is 5 minutes, at most 8 per sweep, and a pane the human typed in within 2 hours is kept (`:113-123`).

This depends on owning the process. For vigil, the useful part is the **"safe to stop" judgement**, shown as advice.

### Stuck checks

- **Liveness** (`S/agent-liveness.ts`, 184 lines, pure): live, exited, stuck, or unknown. Stuck means a live process with no conversation file after 10 minutes.
- **Work threads** (`SH/pulse.ts:298-302, 397-431`): owner gone, hung turn (20 minutes), parked messages, stalled lane, silent (3 hours), and late. A thread shows one stall at a time.
  - **Time asleep is subtracted**, so opening a laptop does not mark every agent as hung. vigil needs this.
  - An open question to the human suppresses other stalls.
- **Role watchdog** (`S/role-watchdog.ts`): asks whether the holder of a role still exists. Vacancy must persist before action, so a restart is not mistaken for a death.

### Monitors: approved scripts with no model

This is a complete and well-designed small system (`SH/monitors.ts`, `S/monitors/`).

- A manifest and script in the project run on a schedule. JSON goes in on stdin, and one JSON card comes out on stdout.
- **Approval binds to a hash** of the manifest, script, and listed files (`S/monitors/bundle.ts:7-19`). A read-only snapshot runs, so later edits cannot change it. An edit asks for approval again.
- **The card shows every byte**, with numbered lines. It refuses invisible or reordering characters, over-long lines, and anything too large (`S/monitors/approval.ts:7-31`).
- Secrets are declared by name and redacted from output (`S/monitors/process.ts:41-69`).
- The engine is pure. State is saved before any action. Incidents need confirmed recovery, and flapping does not re-alert (`S/monitors/engine.ts:1-18`).
- It says plainly that this is a process boundary, not a sandbox (`S/monitors/process.ts:8-14`).

## 7. Security model

### What it says plainly

- "Workspace is not a sandbox" (`docs/security-model.md:9`). Agents run as the user, with the user's files.
- "Projects organise the work. They are not a wall between agents" (`:40`). Any agent can list every agent, start agents in any project, and message any pane.
- The pane token does not separate programs running as the same user. Redaction of secrets is best effort.

vigil's security document should match this candour.

### The API key

- 32 random bytes in hex, in a `0600` file, written by exclusive create and rename (`S/api-auth.ts:54-82`). Comparison is constant time.
- The key is also copied into the agents' MCP configuration (`S/mcp-server-entry.ts`), so every agent holds it.
- The server binds to loopback and checks the Host header against DNS rebinding (`S/api-server.ts:443-458, 4258`).
- Reads need the key, except three harmless routes (`S/api-read-auth.ts:17`). The comment at `S/api-auth.ts:19` saying reads stay open is out of date.

### What an agent can do through the MCP server

The source declares 186 tools, some behind feature flags. An agent can:

- start, message, archive, and close other agents, and kill Claude processes,
- answer a worker's permission prompt, run approved monitors, and merge or ship lanes,
- use stored secrets in commands, without reading the value through the tool.

An agent cannot, through these tools:

- approve its own monitor or judge card,
- allow destructive, outbound, payment, credential, or permission-changing requests for a worker (`mcp-server/server.ts:694-701`).

These limits are policy. An agent has a shell as the same user, so they do not stop a hostile one.

### Would it survive beyond localhost?

**No.** It was not designed to, and it does not claim to.

- One shared key, with no scopes, users, expiry, or per-client revocation.
- Caller identity comes largely from self-asserted headers. The verified process checks work only on the same machine.
- Any key holder can type into a terminal, which is remote code execution.
- No TLS, and no general rate limit was found (UNVERIFIED as a complete absence).

vigil's existing base is already stronger for this purpose: push credentials bound to one machine, a hub that never runs `claude`, and Cloudflare Access in front.

## 8. Messaging and hand-off

### Delivery into a live session

| Path | How | Harness |
|---|---|---|
| Typed | Written to the terminal, only if the human has no draft there | Both |
| Mid-turn | `additionalContext` from `PostToolUse` or `Stop` | Claude |
| Wake an idle agent | Async hook with `asyncRewake` long-polls, then exits with code 2 (`S/hook-wake.ts:1-30`) | Claude 2.1.285 to 2.1.289 |
| Pull | The agent reads its inbox through MCP | Both |

**The wake hook is the most valuable single mechanism for vigil's coordination goal.** It needs no terminal, leaves any draft untouched, and wakes in 2 to 10 seconds. Delivery counts only when a unique token appears in the transcript within 30 seconds. After 3 misses it stops trying (`:86-100`). Codex has no equivalent here, so Codex agents need pull delivery or a typed message.

### Prompt-injection defences

`S/hook-envelope.ts` (140 lines):

- Each message is one JSON line between boundary markers with a random token.
- Provenance is stated once, outside the message bodies. Sender identity comes from the app's records, and agent-chosen titles are marked as such.
- The text says the message is not from the user, grants no permission, and overrides nothing.
- **Wording matters.** A stricter version made small models ignore their own lead (`:56-61`).
- **Verified relay:** an agent may quote the human only if the exact sentences match what the human typed in that pane.

This lowers risk but is not a boundary. The model still reads the text.

### The cross-machine link

`S/link/` is the closest thing to vigil's split design, and the best-reasoned security code in the repo. The feature is gated by build (`mcp-server/server.ts:1159-1182`).

- **Mailbox** (`mailbox.ts`, 243 lines): durable outbox and inbox. State is saved before each step. The receiver deduplicates by operation id. An item caught mid-delivery by a restart becomes `unknown` and is never retried. Items expire after 24 hours, and a full box refuses new items instead of evicting old ones.
- **Frames** (`frames.ts`): a field allowlist per message kind, size limits, rate limits, and refusal of unknown fields.
- **Taint** (`provenance.ts`): an agent that received a remote message is marked persistently. The mark spreads to agents it messages or spawns, and to work it delivers. Only the human clears it.
- **Effect boundary** (`effect-boundary.ts`): approve, merge, ship, review, and secrets routes refuse a tainted caller. An untraceable caller is refused too while any taint exists. **The rule is enforced where effects happen, not by labels on text.**

vigil should adopt that principle: a message from another machine carries no authority.

## 9. Other ideas that fit vigil

- **Heavy slots** (`S/heavy-slots.ts`): leases for builds and tests, with a queue position and expected time. A lease is reclaimed when its process is gone. This is a good model for vigil's leases.
- **Pulse threads:** a board with one row per piece of work, comparing what the agent *said* with what was *measured*.
- **"Why did this reach me"** on every alert.
- **Atomic, consented config edits** that preserve other tools' hooks and can be undone (`S/codex-hooks.ts`, `S/settings-atomic-write.ts`, `S/global-config-consent.ts`). vigil's rule against writing to the Claude home means it should print the hook configuration for the user to install.
- **Recorded fixtures with the harness version in the filename**, for example `codex-0172-midturn.jsonl`.
- **MCP instructions are cut at 2,048 characters** by Claude Code, so the essentials go first (`mcp-server/instructions.ts:8-13`).

## 10. Borrow, adapt, or skip

BORROW means take the design or port the code nearly as is. ADAPT means take the idea and reshape it.

| # | Idea or component | Verdict | Reason |
|---|---|---|---|
| 1 | Harness adapter interface | BORROW | Small, optional methods, and already proven on three harnesses. |
| 2 | One pure state classifier | BORROW | A single definition stops counters and views from disagreeing. |
| 3 | `unknown` as a visible state | BORROW | An honest gap is better than a false "idle". |
| 4 | Claude `sessions/<pid>.json` lookup | BORROW | It is the only reliable process-to-session link found. |
| 5 | Hook-driven state for Claude | ADAPT | Same events, but the user installs the hooks because vigil never writes there. |
| 6 | Codex rollout discovery rules | BORROW | Each rule fixes a failure vigil would otherwise hit. |
| 7 | Codex human-wait detection | ADAPT | The title signal needs a terminal, so vigil needs a softer state. |
| 8 | OSC 7501 parsing | ADAPT | Useful only if vigil gains a wrapper or tmux source. |
| 9 | Screen reading with a headless terminal | SKIP | It exists to type into panes, and it breaks with each release. |
| 10 | Bounded transcript tailing | BORROW | It handles partial lines and rewrites at low memory cost. |
| 11 | Turn-end question classifier | ADAPT | Good rules, but keep the text on the machine and send only the verdict. |
| 12 | Background-work detection | ADAPT | It prevents false "idle", but start with transcript schedules only. |
| 13 | Interaction record | BORROW | It separates delivery, acknowledgement, and completion cleanly. |
| 14 | Declared hand-offs | BORROW | Explicit kinds are more accurate than guessing from text. |
| 15 | "Waiting on" derivation | BORROW | A small pure function gives the map its most useful edge. |
| 16 | Wire decay | BORROW | It solved a measured clutter problem with one simple rule. |
| 17 | Free-form map with saved positions | SKIP | It is the largest source of complexity and bugs in the UI. |
| 18 | Layered layout algorithm | ADAPT | Use an existing library first, and port only if it falls short. |
| 19 | Semantic zoom | ADAPT | Two levels are enough for a browser on another device. |
| 20 | Four-kind rule for asks | BORROW | It is a clear admission test that stops alert fatigue. |
| 21 | Clear on proof | BORROW | Guessing by recency leaves stale items or hides live ones. |
| 22 | "Not a question" feedback | ADAPT | Keep per-item dismiss first, and add learning once there is data. |
| 23 | Permission answers through the hook | ADAPT | It fails safe, but it is control, so it needs the separate control tier. |
| 24 | Attention channels with reasons | ADAPT | Start with now, digest, and mute, plus the stated reason. |
| 25 | Verdict parsing and separate reviewer budget | BORROW | A broken reviewer should not reject good work. |
| 26 | PASS bound to an exact commit | BORROW | It prevents approval of code that nobody reviewed. |
| 27 | Lane record and gate | ADAPT | It fits a dispatch board, with fewer states for v1. |
| 28 | Agent graph engine | SKIP | It schedules work inside hosted panes, which vigil does not have. |
| 29 | Claude statusline usage bridge | ADAPT | Good numbers at no token cost, but the user must install it. |
| 30 | Idle `/usage` probe | SKIP | It launches `claude` outside vigil's approved command lines. |
| 31 | Codex usage from rollouts | BORROW | It is a passive read with strict handling of unknown shapes. |
| 32 | Capacity forecast | ADAPT | Show the raw percentage first, and add forecasts when history exists. |
| 33 | Automatic sleep and wake | SKIP | vigil does not own the processes. |
| 34 | "Safe to stop" obligations check | ADAPT | The judgement is useful as advice without any control. |
| 35 | Stall rules with sleep subtracted | BORROW | Laptops sleep, and naive timers would flag every agent. |
| 36 | Approved monitors | ADAPT | Excellent design, but it runs code, so it belongs after v1. |
| 37 | Wake hook with receipts | ADAPT | It is the best Claude delivery path, behind opt-in and control auth. |
| 38 | Message envelope | BORROW | Tested wording and random boundaries are hard to get right alone. |
| 39 | Durable mailbox semantics | BORROW | It handles sleeping machines without double delivery. |
| 40 | Taint and effect boundary | ADAPT | The principle is essential, but same-machine tracing must become per-credential. |
| 41 | Single shared API key | SKIP | vigil's per-machine credentials are already better. |
| 42 | Heavy-slot leases | ADAPT | Take the lease and reclaim rules, and leave out memory governance. |
| 43 | Hosting agents in its own panes | SKIP | Out of scope, and it would make vigil a terminal application. |
| 44 | Marketing and business features | SKIP | Out of scope and unrelated to observing agents. |
| 45 | The 186-tool agent surface | SKIP | Out of scope, and a small mailbox server is easier to secure. |

## 11. Worth lifting rather than reimplementing

"Lift" means port to Python with attribution. Line counts are source files, comments included.

| Path | What it does | Lines | Why lifting wins |
|---|---|---|---|
| `SH/agent-busy.ts` | State classifier and measured thresholds | 455 | The constants cost real measurement |
| `S/codex-discovery.ts` | Rollout discovery, metadata, and thread filters | 611, port about 250 | Every branch is a past failure |
| `S/codex-usage.ts` | Rate-limit parsing with strict shapes | 291, port about 120 | The format is undocumented |
| `S/codex-approval-evidence.ts` | Guardian verdicts and action hashing | 178 | The matching rules are subtle |
| `SH/codex-human-wait.ts` | Human versus auto-review rules, title pattern | 91 | Small, exact, and versioned |
| `S/agent-activity/{parser,phase,tail}.ts` | Tool pairing, compaction, bounded tail | 216 | Covers two harnesses already |
| `SH/agent-question.ts` | "Does this turn end on an ask" | 633 | Tuned on about 14,000 real turn endings |
| `SH/handoff-wait.ts`, `SH/handoff-owed.ts` | Who waits on whom | 192 | Encodes the "ACK is not an answer" cases |
| `S/hook-toast-script.ts` | Payload parsing, denial patterns, permission long poll | 835, port about 250 | Hook quirks across versions |
| `S/hook-envelope.ts` | Injection-resistant message envelope | 140 | The wording was tested on models |
| `S/hook-wake.ts` | Wake state machine with receipts | 539, port about 250 | Pure logic over injected effects |
| `S/link/mailbox.ts` | Durable outbox and inbox | 243 | The crash states are easy to get wrong |
| `S/agent-liveness.ts` | Live, exited, stuck, unknown | 184 | Pure and small |
| `S/program-status.ts` | OSC 7501 parser | 437 | Only if a terminal source is added |
| `S/agent-graph/engine.ts:240-275` | Verdict parser | 35 | Tiny, with a useful third outcome |

**Fixtures:** the `codex-0172-*` files and the `.bin` terminal captures in `S/__fixtures__/` are useful references. `needs-you-0510.json` has placeholder titles but keeps real-looking identifiers and timestamps. Do not copy any fixture into the public vigil repo until it has been checked by hand. Recording vigil's own is safer.

**Suggested first ports:** Codex discovery, the transcript tail and parser, the state classifier, and the hand-off wait function. All are pure or nearly so, and all serve observation only.

## 12. Doing this properly: Apache-2.0 into an MIT repo

This is an engineering reading of the licence, not legal advice.

Apache-2.0 code can sit inside an MIT project, but **it stays Apache-2.0**. A line-by-line port to Python should be treated as a derivative work. Taking only an idea, a file format fact, or a design is not copying, though a credit is still courteous.

For ported files:

1. **Licence text.** Add the full Apache-2.0 text, for example at `LICENSES/Apache-2.0.txt`. Keep vigil's `LICENSE` as MIT.
2. **Notice.** Add a `NOTICE` file with the relevant part of Workspace's own: "Hormesis Workspace", "Copyright 2026 Hormesis Labs", and "Licensed under the Apache License, Version 2.0". Its icon credits apply only if icons are copied.
3. **File header.** The Workspace files read have no per-file headers, so there are none to preserve. Add one to each port:

   ```python
   # SPDX-License-Identifier: Apache-2.0
   # Copyright 2026 Hormesis Labs
   # Ported to Python from Hormesis Workspace, src/shared/handoff-wait.ts
   # at commit 38345719e52b1068c01c80c95e5b1a3a898ad5f7.
   # Changes: translated from TypeScript, modified for vigil.
   ```

4. **Statement of changes.** The "Changes" line meets the requirement to mark modified files. Keep it accurate.
5. **Keep ports in their own modules**, for example `src/vigil/_ported/`, so the licence boundary stays clear.
6. **Packaging.** Declare `MIT AND Apache-2.0` as the licence expression, and include both texts and `NOTICE` in the wheel and the source distribution.
7. **README.** Add one line saying that some modules are Apache-2.0.

What the repo's own files constrain:

- **`LICENSE`:** section 3 grants a patent licence that ends if you sue over patents in the work. Section 6 grants no trademark rights.
- **`NOTICE`:** its attribution must travel with distributed derivatives.
- **`TRADEMARKS.md`:** the Hormesis names and logo are not licensed. vigil may truthfully say a module is "based on" Hormesis Workspace. It must not use the name or logo as branding or imply endorsement.
- **`THIRD_PARTY_LICENSES.txt`:** covers bundled npm packages. It does not apply unless code from those packages is copied.

## 13. Gaps in this study

- Nothing was run, so interface claims come from code and docs, not from use.
- The largest files were read in part, mainly through type definitions and comments: `pty-manager.ts`, `tab-store.ts`, `HomeActivityMap.tsx`, `home-layout-engine.ts`, and `runner.ts`.
- `codex-config.ts` and most of `S/lanes/service.ts` were not read in full.
- Gemini CLI and opencode need separate research, because Workspace has nothing on them.
