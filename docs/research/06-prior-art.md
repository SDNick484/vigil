# Prior art: observing and coordinating AI coding agents

Survey date: 2026-12-23. Nothing was installed or run.

**How to read the evidence.** Repository facts (license, last commit, release, commit counts) come from the GitHub API on the survey date. Feature claims come from each project's README or docs, so they are the author's claims, not tested behavior. Coverage percentages and verdicts are judgment. Anything not confirmed is marked UNVERIFIED. "30d" is commits to the default branch since 2026-11-23.

## 1. Direct answer

**Does one tool already do 80% of this? No.** No surveyed project covers SEE, UNDERSTAND, and COORDINATE together for sessions started in the owner's own terminals.

**Do several together get close? Yes, about 75% on paper**, with four stores, four UIs, and no shared identity for a session:

| Pillar | Closest existing piece | What it already does |
| --- | --- | --- |
| SEE | [Claude Code Agent Monitor (CCAM)](https://github.com/hoangsonww/Claude-Code-Agent-Monitor) | Hooks plus transcripts, waiting reasons, subagent trees, alerts, web push, SQLite, Docker, and push ingestion for machines behind NAT |
| UNDERSTAND | [agentsview](https://github.com/kenn-io/agentsview) | 50+ harness parsers, cost, health grades, retry and churn detection, concurrency report, and multi-machine sync |
| COORDINATE | [hcom](https://github.com/aannoo/hcom) or [MCP Agent Mail](https://github.com/Dicklesworthstone/mcp_agent_mail_rust) | Cross-harness messaging, or mailbox plus file leases |
| Cross review | [roborev](https://github.com/kenn-io/roborev) | Reviews every commit in the background with a chosen agent |

**The uncomfortable part.** CCAM is close to the SEE half of the plan, in the same shape: collector input, hub, SQLite, browser, and phone push. agentsview is ahead of vigil on UNDERSTAND and shipped 795 commits in the last 30 days. Vigil will not win on parser count or on analytics breadth.

**The honest case for still extending vigil:**

1. It already has the hub, push credentials bound to a machine, Cloudflare Access, resume, and a security posture the owner wrote and trusts. CCAM adds Node, a very wide surface (launching agents, editing config, 103 MCP tools), and covers three harnesses.
2. The valuable part is the join: live state, history, leases, and dispatch keyed to one session identity. The combination above cannot do that without glue about as large as the feature.
3. Several features have no good implementation anywhere (section 8).

**The case against, which should be tested before building.** If the real need is only "see my Claude sessions and answer them from a phone", Remote Control plus the Claude app does that today with no code. If it is only "history across harnesses", run agentsview.

**Recommendation:** extend vigil, but narrow it. Build the live cross-harness state model, the needs-me list, the contention map, and gated coordination. Spend one evening running CCAM and agentsview against real sessions first, and cut any vigil feature that they already do well enough.

## 2. Landscape changes that affect the design

- **Cursor was renamed Grok Build on 2026-11-30** after an acquisition that closed in August ([The Decoder](https://the-decoder.com/spacexsi-absorbs-cursor-into-grok-build-retiring-the-brand-it-bought-for-60-billion-in-august/)). Cursor docs now redirect to docs.grok.com, and those docs still call the CLI [`cursor-agent`](https://docs.grok.com/build/agents-window/cloud-agent/self-hosted/my-machines.md). An adapter named "Cursor CLI" needs a rename and a recheck.
- **Gemini CLI lost its consumer tiers on 2026-06-18** in favor of Antigravity CLI ([Google](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)). The repo is still active (v0.74.1, 2026-12-17) and paid API keys are reported to work. Choose between Gemini CLI and Antigravity by the account in use.
- **Aider is quiet**: last commit 2026-05-22, last release 2025-08-09 ([repo](https://github.com/Aider-AI/aider)). It should be last in the adapter order.
- **Codex CLI, opencode, Goose, and Pi are all very active** ([Codex](https://github.com/openai/codex), [opencode](https://github.com/anomalyco/opencode), [Goose](https://github.com/aaif-goose/goose), [Pi](https://github.com/earendil-works/pi)).

## 3. Native vendor features

### Claude Code

| Feature | What it gives | What remains |
| --- | --- | --- |
| [Agent view](https://code.claude.com/docs/en/agent-view.md), research preview | `claude agents`: sessions grouped by needs input, working, and done, with peek, reply, and PR status | One machine. Interactive sessions appear in the view only after being backgrounded. Subagents and teammates are not rows |
| [`claude agents --json`](https://code.claude.com/docs/en/agent-view.md#list-sessions-as-json) | Supported state for scripts: `status`, `state`, and `waitingFor` (`permission prompt`, `input needed`, and others). Lists interactive sessions too | Poll only. No history |
| [Remote Control](https://code.claude.com/docs/en/remote-control.md) and [mobile](https://code.claude.com/docs/en/mobile.md) | Drive a local session from phone or browser, answer prompts, and get push notifications | Claude only, needs a claude.ai subscription, and goes through Anthropic |
| [Cross-session messaging](https://code.claude.com/docs/en/cross-session-messaging.md) | Sessions message each other on one machine, across machines, and in the cloud. A peer message never counts as consent | Claude only. Cross-machine traffic goes through Anthropic. No leases |
| [Agent teams](https://code.claude.com/docs/en/agent-teams.md), experimental and off by default | Lead, teammates, shared task list, and JSON mailboxes | Claude only. Teammates are not isolated in worktrees |
| [Projects](https://code.claude.com/docs/en/claude-projects.md), public beta | Parallel cloud threads with an overview of what needs you | Mostly cloud |
| [`/insights` and `/usage`](https://code.claude.com/docs/en/commands.md) | HTML report on local sessions; plan limits, with attribution to subagents and MCP servers | One machine, on demand |
| [OpenTelemetry](https://code.claude.com/docs/en/monitoring-usage.md) | Metrics, events, and beta traces that link a prompt to its API calls and tools | Needs a backend. Traces are off by default |

**Plainly:** for one person using only Claude Code, Anthropic ships most of the live half of SEE. By judgment that is 65 to 75%. What it leaves is cross-harness state, one self-hosted view of all machines, durable history, contention, and any view of a machine that is asleep.

### Other vendors

- **Codex / ChatGPT.** [Remote connections](https://learn.chatgpt.com/docs/remote-connections) let a phone start threads, approve actions, and receive notifications. The docs list only macOS and Windows desktop app hosts, so this path does not cover Gentoo. Whether plain CLI sessions appear is not stated.
- **Grok Build (formerly Cursor).** The Agents Window manages local and cloud agents. [My Machines](https://docs.grok.com/build/agents-window/cloud-agent/self-hosted/my-machines.md) supports Linux, but the agent loop runs in the vendor's cloud. Visibility of locally started CLI sessions is not documented there.
- **GitHub Copilot.** [Remote control](https://docs.github.com/en/copilot/concepts/agents/copilot-cli/about-remote-control) for Copilot CLI approves tools and answers questions from the web or phone. Agent HQ also hosts Claude and Codex agents on GitHub ([secondary source](https://www.i-programmer.info/news/105-artificial-intelligence/18651-github-adds-claude-and-codex-to-agent-hq.html)). Neither is documented as showing other vendors' local CLI sessions.
- **Google Jules** is winding down in favor of Antigravity ([TechRadar, 2026-11-02](https://techradar.com/pro/google-kills-off-jules-its-ai-coding-agent-which-promised-to-do-all-the-jobs-you-didnt-want-to)).

**Pattern:** each vendor is building a fleet view of its own agents. None has a reason to show a rival's local sessions on a server the user owns. That is the durable opening.

## 4. Top 10 closest to the mission

Coverage is a rough judgment against the full wish list for each pillar.

| Rank | Project | SEE | UNDERSTAND | COORDINATE | Verdict |
| --- | --- | --- | --- | --- | --- |
| 1 | CCAM | 65% | 40% | 10% | BORROW, and trial it |
| 2 | agentsview | 45% | 70% | 5% | USE alongside, or BORROW |
| 3 | Claude Code native | 45% (Claude only) | 25% | 35% | USE as a data source |
| 4 | hcom | 35% | 10% | 50% | BORROW |
| 5 | Agent Deck | 40% | 10% | 40% | BORROW |
| 6 | Sugar | 40% | 25% | 50% | BORROW |
| 7 | MCP Agent Mail (Rust) | 15% | 10% | 60% | BORROW the design only |
| 8 | HAPI | 40% | 5% | 25% | BORROW |
| 9 | Orca | 45% | 10% | 50% | IGNORE as a base |
| 10 | Okto Nexus | 20% | 10% | 60% | BORROW |

### 1. CCAM

- **Does well:** live board for Claude Code, Cursor, and Codex. It shows waiting reasons with elapsed time, nested subagents, tool flow, concurrency, compaction, and cost. It has inactivity, stuck-agent, and token alerts, signed webhooks, and VAPID web push.
- **Multi-machine:** pulls over SSH, or accepts [push ingestion](https://github.com/hoangsonww/Claude-Code-Agent-Monitor/blob/master/docs/HOOKS.md) from roaming laptops behind NAT. I found the server contract but no shipped push client.
- **Misses:** opencode, Goose, Pi, Gemini, and Aider; contention; leases; mailbox; run comparison.
- **Architecture:** hooks plus transcript scans, to Express and SQLite, to React over WebSocket.
- **Facts:** MIT, TypeScript, v2.5.1 (2026-12-07), 25 commits in 30d, mostly one author. Docker, no systemd needed. Memory use UNVERIFIED.
- **Verdict:** BORROW the ingest contract, waiting reasons, and alert rules. It is the best yardstick for vigil's live view.

### 2. agentsview

- **Does well:** reads 50+ agents, including Codex, Gemini CLI, opencode, Aider, Goose, Cursor, and Pi. Offers search, cost, recent edits, friction log, and MCP access. [Session Intelligence](https://agentsview.io/docs/session-intelligence/) grades sessions using retries, edit churn, failure streaks, and context pressure.
- **Multi-machine:** [HTTP or SSH pull, single-session push](https://agentsview.io/docs/remote-access/), PostgreSQL, or ClickHouse. Offline hosts are skipped.
- **Misses:** its [Activity page](https://agentsview.io/docs/activity/) is a historical report with no blocked or waiting state. I found no alerts, run comparison, replay, or coordination in the docs.
- **Architecture:** transcript files, to a Go daemon with SQLite, to Svelte with SSE.
- **Facts:** MIT, Go, v0.53.0 (2026-12-22), 795 commits in 30d. Docker image and PyPI package. Its background service uses systemd, but the daemon runs without it.
- **Verdict:** USE it alongside for cross-harness history, or BORROW its MIT parsers as the reference for each on-disk format. Embeddings are opt-in, so the no-vector rule holds.

### 3. Claude Code native

See section 3. **Verdict:** USE `claude agents --json`, hooks, and transcripts as inputs. Link to Remote Control for steering instead of rebuilding a chat client.

### 4. hcom

- **Does well:** agents message, watch, spawn, fork, and resume each other across 13+ CLIs. Messages arrive between tool calls or wake an idle agent. It has event subscriptions, including `collision` and `blocked`.
- **Misses:** a web hub, history analytics, and leases. Hooks are active only for agents launched with `hcom` in front, although it can resume sessions started elsewhere.
- **Security:** its [policy](https://github.com/aannoo/hcom/blob/main/SECURITY.md) says every enrolled device has full authority, with no scoped roles, and that a peer can launch and drive agents.
- **Architecture:** hooks to local SQLite and back; optional encrypted MQTT relay.
- **Facts:** MIT, Rust, v0.7.31 (2026-10-21), 1 commit in 30d.
- **Verdict:** BORROW delivery through hooks and event subscriptions. Do not copy the trust model.

### 5. Agent Deck

- **Does well:** a TUI, CLI, and web UI for 15+ harnesses in tmux, with running, waiting, idle, and error states from hooks or the screen. Adds SSH remotes and a handoff command that carries a Claude conversation into Codex.
- **Misses:** sessions outside its tmux, durable analytics, contention, and leases. It calls itself a research preview where you secure the setup.
- **Facts:** MIT, Go, [repo](https://github.com/asheshgoplani/agent-deck), v1.16.46 (2026-12-20), 362 commits in 30d.
- **Verdict:** BORROW its status-source table per harness and the handoff packet.

### 6. Sugar

- **Does well:** a durable SQLite queue with atomic claim, lease, heartbeat, and a reaper that requeues work from dead workers. Append-only event history, evidence ledger, spend attribution, web dashboard, and MCP.
- **Misses:** agents must work through its queue; ordinary terminal sessions are not the center. Multi-machine use without the team edition is UNVERIFIED.
- **Facts:** [repo](https://github.com/roboticforce/sugar), Python, custom license (review before reuse), v3.11.4 (2026-12-01), 100 commits in 30d.
- **Verdict:** BORROW the queue semantics for a dispatch board.

### 7. MCP Agent Mail (Rust)

- **Does well:** the reference design for mailbox plus file reservations: identities, threads, acknowledgements, TTL globs, and a git pre-commit guard that blocks commits touching another agent's reservation. Includes a web UI and human overseer messages.
- **Misses:** session observation and cost. It has 47 MCP tools, which is heavy for context and for review.
- **License:** MIT with a rider that grants no rights to OpenAI, Anthropic, their affiliates, or anyone acting on their behalf, and that must travel with derivatives. It is not a plain MIT license.
- **Facts:** Rust, [repo](https://github.com/Dicklesworthstone/mcp_agent_mail_rust), v0.3.41 (2026-11-21), 578 commits in 30d. The [Python original](https://github.com/Dicklesworthstone/mcp_agent_mail) is deprecated.
- **Verdict:** BORROW the concepts and copy no code. Vendoring would put the rider into an MIT repo.

### 8. HAPI

- **Does well:** wraps ten or so harnesses, hands control between terminal and phone, approves from the phone, and lets agents on one hub message each other. The [hub](https://hapi.run/docs/guide/how-it-works) uses SQLite, supports several machines, and can sit behind a tunnel.
- **Misses:** topology, cost, history analysis, and contention. Sessions must start through `hapi`.
- **Facts:** AGPL-3.0, TypeScript, [repo](https://github.com/tiann/hapi), v0.37.3 (2026-12-07), 258 commits in 30d.
- **Verdict:** BORROW the approval flow. If steering several harnesses by phone becomes the main need, USE it. AGPL code must not enter vigil.

### 9. Orca

- **Does well:** the largest open agent IDE found: worktrees, orchestration, mobile app, usage limits, and any CLI agent. [`orca serve`](https://orca.dev/docs/remote-servers) runs headless on Linux without systemd or Xvfb.
- **Misses:** it is where agents run, not an observer. The server-only build has no paired web client. The docs read did not say whether outside sessions appear.
- **Facts:** MIT, TypeScript, [repo](https://github.com/stablyai/orca), v1.4.321 (2026-12-23), 12,884 commits in 30d.
- **Verdict:** IGNORE as a base, because it wants to be the workplace. Do not compete with it on running agents.

### 10. Okto Nexus

- **Does well:** a local MCP hub with inbox leases, redelivery, acknowledgements, single-winner handoffs, scoped permissions, human approvals, SSE, and a dashboard. Python and one SQLite database, so it is the closest architectural match to vigil's stack.
- **Misses:** cost, transcripts, and small scope. Embeddings appear in its architecture.
- **Facts:** [repo](https://github.com/OktoLabsAI/okto-nexus), custom license (review), last commit 2026-11-10, none in 30d, 103 stars.
- **Verdict:** BORROW the message-versus-handoff split. Activity is too thin to depend on.

## 5. Other projects

Format: license, language, last release or commit, observation method, then verdict.

### Viewers and usage analyzers

- **[ccusage](https://github.com/ccusage/ccusage)**: MIT, Rust, v20.1.4 (2026-12-20). Reads local files for 20 harnesses and reports tokens and cost. No sessions-in-flight view. USE as a cross-check for vigil's cost numbers.
- **[Omnilogue](https://github.com/jhlee0409/omnilogue)** (was claude-code-history-viewer): MIT, TypeScript, v2.2.6 (2026-12-15). Desktop and web history across many harnesses. IGNORE, agentsview covers it.
- **[claude-code-log](https://github.com/daaain/claude-code-log)**: MIT, Python, 1.8.0 (2026-11-15). Renders transcripts to HTML or Markdown. BORROW rendering ideas for replay.
- **[claude-devtools](https://github.com/matt1398/claude-devtools)**: MIT, TypeScript, v0.6.0 (2026-12-19). Best per-session inspector found: per-turn context attribution in seven categories and subagent execution trees. Docker available. BORROW context attribution.
- **[coding_agent_session_search](https://github.com/Dicklesworthstone/coding_agent_session_search)**: custom license, Rust, v0.12.0 (2026-12-07). Search over 30+ providers. IGNORE.
- **[tokscale](https://github.com/junhoyeo/tokscale)**: MIT, Rust, v4.27.2 (2026-12-22). Token tracking with a public leaderboard. IGNORE.
- **[Claude Code Usage Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor)**: MIT, Python, v4.0.2 (2026-12-16). Terminal usage forecasts. BORROW burn-rate prediction.
- **[CodexBar](https://github.com/steipete/CodexBar)**: MIT, Swift, v0.88.2 (2026-12-23). Quota and reset times across providers, as a menu bar app. BORROW its provider quota methods; Linux support UNVERIFIED.
- **[claude-code-transcripts](https://github.com/simonw/claude-code-transcripts)**: Apache-2.0, Python, last commit 2026-02-12. Publishes transcripts as pages. IGNORE.
- **[VibeCockpit](https://github.com/njannasch/vibecockpit)**: MIT, Go, v0.20.1 (2026-12-02), 1 star. Similar aim to vigil's index. IGNORE.
- **[Entire CLI](https://github.com/entireio/cli)**: MIT, Go, v0.14.1 (2026-12-15). Links captured sessions to git commits. BORROW commit-to-session provenance.

### Live monitors and telemetry

- **[agents-observe](https://github.com/simple10/agents-observe)**: MIT, TypeScript, v0.9.12 (2026-07-22), no commits in 30d. Hooks to SQLite to React, with session replay. BORROW the thin hook that keeps harness logic out of the server.
- **[claude-code-hooks-multi-agent-observability](https://github.com/disler/claude-code-hooks-multi-agent-observability)**: no license, last commit 2026-02-08. The original hooks demo. IGNORE; without a license, code cannot be reused.
- **[abtop](https://github.com/graykode/abtop)**: MIT, Rust, v0.5.5 (2026-09-14). Reads process and file state for Claude Code, Codex, and opencode. Shows context, limits, child processes, and orphan ports, with a `--json` snapshot. BORROW zero-setup process discovery and orphan ports.
- **[Agent Flow](https://github.com/patoles/agent-flow)**: Apache-2.0, TypeScript, v0.9.7 (2026-12-16). Live node graph plus a file attention heatmap. BORROW the heatmap.
- **[Pixel Agents](https://github.com/pixel-agents-hq/pixel-agents)**: MIT, TypeScript, v1.7.0 (2026-12-14). Agents as characters. IGNORE, but it shows that personality attracts users.
- **[ClawMetry](https://github.com/vivekchand/clawmetry)**: MIT core, Python, 33 runtimes. Claude Code, Codex, and most others need the closed paid companion. Has loop and repeated-failure signals. IGNORE on cost and closed parts.
- **[Karma](https://github.com/JayantDevkar/claude-code-karma)**: Apache-2.0, Python, v0.2.0 (2026-05-19). Claude dashboard. IGNORE.
- **[claude-code-otel](https://github.com/ColeMurray/claude-code-otel)**: MIT, last commit 2025-06-17. Grafana stack. IGNORE, stale.
- **[Langfuse](https://github.com/langfuse/langfuse)**: mixed license, very active, with a [Claude Code plugin](https://github.com/langfuse/claude-observability-plugin). **[Phoenix](https://github.com/Arize-ai/phoenix)**: Elastic License 2.0, with [tracing for coding harnesses](https://github.com/Arize-ai/coding-harness-tracing). **[Laminar](https://github.com/lmnr-ai/lmnr)**: Apache-2.0. All are LLM trace tools, not fleet views, and likely too heavy for the shared hub (footprints UNVERIFIED). IGNORE; keep an OTLP export as an option.
- **[Grafana agento11y](https://github.com/grafana/agento11y)**: Apache-2.0, active. Aimed at Grafana Cloud. IGNORE.
- **[Helicone](https://github.com/Helicone/helicone)** (last release 2025-08-21) and **[AgentOps](https://github.com/AgentOps-AI/agentops)** (last commit 2026-06-25): slow, and need a proxy or SDK. IGNORE.

### Session managers and remote access

- **[Agent of Empires](https://github.com/agent-of-empires/agent-of-empires)**: MIT, Rust, v1.31.0 (2026-12-23). tmux sessions with a TUI, web dashboard, HTTP API, worktrees, and sandboxes. The best launcher to pair with vigil. USE if a launcher is wanted.
- **[herdr](https://github.com/herdrdev/herdr)**: Apache-2.0, Rust, v0.9.5 (2026-10-14). Multiplexer that marks each pane working, blocked, or idle, combines SSH machines, and has a socket API. BORROW; a possible status source later.
- **[Paseo](https://github.com/getpaseo/paseo)**: Apache-2.0 per its license text, TypeScript, v0.22.4 (2026-12-23). Daemon per machine; desktop, mobile, and web clients. Agents launch through it. IGNORE as a base; closest rival to Orca.
- **[Happy](https://github.com/slopus/happy)**: MIT, 1,559 commits in 30d. Encrypted phone client for Claude and Codex. IGNORE, native Remote Control or HAPI fits better.
- **[Codeman](https://github.com/Ark0N/Codeman)**: MIT, TypeScript, v1.53.0 (2026-12-14). tmux web dashboard for eleven CLIs that resumes when a usage limit resets. BORROW resume-on-reset.
- **[CodeRail](https://github.com/wiva-hq/CodeRail)**: Apache-2.0, TypeScript, last commit 2026-11-05. One container plus outbound-only bridges, with roles, audit, and push approvals. Closest match to the hub and collector topology. BORROW its [security model](https://github.com/wiva-hq/CodeRail): checks on both server and machine.
- **[Claude Squad](https://github.com/smtg-ai/claude-squad)**: AGPL-3.0, Go, v1.0.20 (2026-08-20), and **[CCManager](https://github.com/kbwo/ccmanager)**: MIT, v4.4.11 (2026-10-27). Neither had commits in 30d. IGNORE.
- **[workmux](https://github.com/raine/workmux)**: MIT, Rust, v0.1.290 (2026-12-21). Worktrees plus tmux windows. BORROW worktree lifecycle for dispatch.
- **[Nimbalyst](https://github.com/Nimbalyst/nimbalyst)**, **[Emdash](https://github.com/generalaction/emdash)**, **[Paradev](https://github.com/ParadevAI/Paradev)** (was Superset), **[Sculptor](https://github.com/imbue-ai/sculptor)**, and **[xum](https://github.com/coder/xum)** (was mux): active desktop workspaces that own the agents. IGNORE as a group.
- **[cmux](https://github.com/manaflow-ai/cmux)**: GPL-3.0 with BUSL server parts, macOS only. IGNORE.
- **[CloudCLI](https://github.com/siteboon/claudecodeui)** (claudecodeui): AGPL-3.0, v1.37.14 (2026-12-21). Web client for several CLIs. IGNORE.
- **[VibeTunnel](https://github.com/amantus-ai/vibetunnel)**: MIT, last commit 2026-08-05. Browser terminal. IGNORE.
- **[HumanLayer](https://github.com/humanlayer/humanlayer)**: Apache-2.0. Daemon plus plugins that mirror sessions; reference self-hosting is on AWS. IGNORE, too heavy.

### Orchestrators, boards, and coordination

- **[Foremerge](https://github.com/naw103/foremerge)**: Apache-2.0, Rust, v1.0.0 (2026-12-14). Agents declare intent on a symbol, and rules flag clashes before code is written. State sits in the shared git directory, so all worktrees see it. Warns and never locks. Cross-machine use is paid. BORROW intent plus advisory claims; strong candidate to USE as is on one machine.
- **[roborev](https://github.com/kenn-io/roborev)**: MIT, Go, v0.80.0 (2026-12-23). Post-commit review by any agent, with findings fed back into the active session. USE instead of building cross-harness review.
- **[beads](https://github.com/gastownhall/beads)**: MIT, Go, v1.4.2 (2026-12-21), **[Backlog.md](https://github.com/MrLesk/Backlog.md)**: MIT, v2.0.6 (2026-12-23), and **[kata](https://github.com/kenn-io/kata)**: MIT, v0.28.0 (2026-12-23). Task stores for agents. The owner already uses GitHub issues. IGNORE.
- **[Gas Town](https://github.com/gastownhall/gastown)**: MIT, Go, v1.2.1 (2026-06-06). Now points users to [Gas City](https://github.com/gastownhall/gascity) (v1.5.3, 2026-12-16). Mayor, workers, merge queue, and watchdogs. BORROW stall watchdogs and the merge queue; IGNORE the worldview.
- **[Multica](https://github.com/multica-ai/multica)**: modified Apache license with hosting limits, Go, v0.17.2 (2026-12-23). Shared board with daemons per machine. Its README says a solo developer is probably better served elsewhere. IGNORE.
- **[Mission Control](https://github.com/builderz-labs/mission-control)**: MIT, TypeScript, v2.4.1 (2026-12-18). SQLite control plane with tasks, approvals, and spend. Labels itself alpha. BORROW the review gate.
- **[Agent Orchestrator](https://github.com/OrchestratorInc/agent-orchestrator)**: Apache-2.0, v0.16.2 (2026-12-19), and **[Paperclip](https://github.com/paperclipai/paperclip)**: MIT, v2026.1221.0. Large "run my agents" platforms. IGNORE.
- **[CLI Agent Orchestrator](https://github.com/awslabs/cli-agent-orchestrator)**: Apache-2.0, Python, v2.6.0 (2026-12-07). Supervisor and workers across CLIs in tmux, with a web UI. BORROW provider launch profiles for headless dispatch.
- **[ruflo](https://github.com/ruvnet/ruflo)** (was claude-flow): MIT, active. Swarm framework with memory features far beyond scope. IGNORE.
- **[ntm](https://github.com/Dicklesworthstone/ntm)**: custom license, Go. tmux control plane tied to Agent Mail. IGNORE.
- **[Cotal](https://github.com/Cotal-AI/Cotal)**: Apache-2.0, 3,547 commits in 30d. Pub/sub for agents on NATS. IGNORE, needs a broker and changes too fast.
- **[Agent Relay](https://github.com/AgentWorkforce/relay)**: Apache-2.0, Rust, v18.25.0 (2026-12-21). Messaging infrastructure. IGNORE.
- **[claude-peers-mcp](https://github.com/louislva/claude-peers-mcp)**: MIT, last commit 2026-04-26. Overtaken by native messaging. IGNORE.
- **[OpenHands](https://github.com/OpenHands/OpenHands)**: MIT, v1.59.0 (2026-12-23). A harness and platform of its own. IGNORE.
- **[Symphony](https://github.com/openai/symphony)**: Apache-2.0, last commit 2026-09-15. A spec for turning tracker items into runs with proof of work. BORROW the proof-of-work checklist.
- **[Task Master](https://github.com/eyaltoledano/claude-task-master)**: MIT with Commons Clause, last commit 2026-04-23. IGNORE, stale.
- **Hormesis Workspace**: covered by a separate study.

### Notification and approval relays

- **[ntfy](https://github.com/binwiederhier/ntfy)**: Apache-2.0, Go, v2.39.0 (2026-12-22). Self-hosted push with action buttons. USE as an outbound channel.
- **[claude-remote-approver](https://github.com/yuuichieguchi/claude-remote-approver)** (75 stars, last commit 2026-03-02), **[hookline](https://github.com/tsyche/hookline)** (v1.8.0), and **[claude-ntfy-hook](https://github.com/adrian-gomez/claude-ntfy-hook)**: small hook scripts that send allow or deny buttons through ntfy. BORROW hookline's grace period, which pings the phone only if the terminal goes unanswered. On a public ntfy topic, whoever can publish to it may be able to approve commands.
- **[cc-connect](https://github.com/chenhg5/cc-connect)**: no license detected, Go, v1.5.5 (2026-12-04). Bridges agents to chat apps. IGNORE.

### Loop detection and replay

[stallwatch](https://github.com/shouvikkkk/stallwatch), [agent-rr](https://github.com/aspldog/agent-rr), and [agentplay](https://github.com/syedazeez337/agentplay) have two stars or fewer each. BORROW stallwatch's idea of pricing the wasted tokens. There is no established leader here.

## 6. Ideas worth stealing

1. **Waiting reason plus elapsed time**, not a generic "idle" (CCAM; `waitingFor` in Claude Code).
2. **`claude agents --json` as the first source of Claude state**, with hooks for speed (Claude Code docs).
3. **Offset-checked transcript chunks and idempotent batches** keyed by session, event type, and id, so a sleeping laptop can resend safely (CCAM).
4. **A pushed session can never take over one owned by another source** (CCAM).
5. **Separate secrets for local hooks and internet-facing ingest**, with query-string tokens refused (CCAM).
6. **A thin, fire-and-forget hook per harness, with a neutral server** (agents-observe).
7. **Show where each status came from**: hook, process, transcript, or screen (Agent Deck's table).
8. **Deterministic health signals**: three identical calls in a row, three edits to one file in a short window, failure streaks, and mid-task compactions (agentsview).
9. **Price the waste of a loop** (stallwatch).
10. **Advisory leases with TTL and a git hook at commit time**, so a dead agent cannot block the fleet (Agent Mail).
11. **Declare intent, not just files**: "replace" versus "extend" on a symbol catches clashes git merges cleanly (Foremerge).
12. **Coordination state in the shared git directory**, so every worktree sees it without setup (Foremerge).
13. **Separate messages from handoffs**: a message informs, while a handoff has one owner, a lease, and a verified state (Okto Nexus).
14. **A peer message never counts as consent**, and hold messages when permission modes differ (Claude Code messaging).
15. **Claim, lease, heartbeat, and reaper** for dispatched tasks (Sugar).
16. **Grace period before a phone ping, and suppression while at the keyboard** (hookline; Claude Code presence file).
17. **Resume when a usage limit resets** (Codeman).
18. **Feed review findings back into the live session**, not only into a PR (roborev).
19. **Outbound-only collectors, with permission checks on both hub and machine** (CodeRail).
20. **Orphan ports and child processes left by agents** (abtop).

## 7. Graveyard lessons

| Project | What happened | Lesson |
| --- | --- | --- |
| [Claude Code Viewer](https://github.com/d-kimuson/claude-code-viewer/issues/251) | Archived December 2026. The author says Claude's own TUI and desktop app now cover the need. The final release fixed a [high-severity flaw](https://github.com/d-kimuson/claude-code-viewer/security/advisories/GHSA-93v7-q3x8-fmxm): a website could start Claude with permissions bypassed through DNS rebinding | Do not build a Claude chat UI. Check the Host header, and require auth even on loopback |
| [Vibe Kanban](https://vibekanban.com/blog/shutdown) | Company shut down 2026-04-10: mostly free users, and no business model it liked. Community releases continue; the README says sunsetting | Popularity (29,000 stars) does not keep a dependency alive |
| [Terragon](https://github.com/terragon-labs/terragon-oss) | Shut down by 2026-01-16; code published as a snapshot. Reason UNVERIFIED | Cloud background agents are vendor territory |
| [Omnara](https://github.com/omnara-ai/omnara) | Moved from a Claude phone client to a managed agent platform. Founders reportedly called the CLI wrapper fragile | Do not depend on wrapping or scraping a CLI |
| [AgentAPI](https://github.com/coder/agentapi) | Deprecated and archived; Coder points to its own harness | Terminal emulation as an API is a treadmill |
| [container-use](https://github.com/dagger/container-use) | Archived: no bandwidth to maintain it | Isolation is now a built-in feature elsewhere |
| [Crystal](https://github.com/stravu/crystal) | Deprecated February 2026, replaced by Nimbalyst | Session managers drift into full workspaces |
| [Conductor](https://www.conductor.build/changelog) | Joined Meta, 2026-11-04. Cloud shutdown dates UNVERIFIED | Closed tools can vanish on an acquisition |
| [CodexMonitor](https://github.com/Dimillian/CodexMonitor), [opcode](https://github.com/winfunc/opcode) | No commits since 2026-03-26 and 2026-11-06; opcode's last release was 2025-08-31. Reasons UNVERIFIED | Single-vendor GUIs lose to the vendor's GUI |

**Common thread:** tools that wrapped one vendor's CLI, or sold a nicer window onto it, were absorbed. The active survivors are cross-harness, read files or hooks, or own the whole workspace.

## 8. Gaps: where vigil could be distinctive

"Nobody" here means none of the projects surveyed.

1. **A cross-machine contention map from observation.** Agent Mail, Foremerge, and Sugar know what agents declare. hcom detects collisions among agents it launched. I found nobody deriving "these two sessions touch the same repo, branch, or file" from ordinary sessions across machines and harnesses.
2. **One needs-me list across harnesses, for sessions started anywhere.** CCAM comes closest with three. Most others require launching through them.
3. **Honest state for machines that sleep.** "Last seen 40 minutes ago, was blocked on permission" is different from "idle". Few tools document this at all.
4. **Subagent ROI.** Tools show subagent cost. I found none that asks whether the result was used or the parent redid the work.
5. **Run comparison**: same task, different harness, model, or prompt, compared on cost, time, rework, and outcome. Only small or beta tools try.
6. **Capacity-aware dispatch.** Quota meters and launchers exist separately. I found no tool that picks a harness by remaining capacity across vendors, although some switch accounts within one.
7. **Coordination with a stated threat model for one person.** hcom states plainly that enrollment is total trust. Few treat peer text as untrusted input with a human gate and an audit log.
8. **A small footprint.** The full platforms assume a workstation. A read-mostly hub that fits beside other apps in 3 GB is a real niche.

## 9. What this means for scope

- **Build:** live state model, needs-me list, contention map, sleep-aware presence, and subagent ROI.
- **Build small:** a mailbox and advisory leases as an MCP server with a handful of tools, not 47.
- **Do not build:** a chat client for Claude, a terminal multiplexer, a worktree IDE, a task tracker, a code review engine, or 50 parsers.
- **Defer:** the dispatch board. It is the most crowded area and the one that turns vigil into remote code execution. Prove observation first.
- **Order adapters by evidence:** Codex or opencode second, then Pi or Goose, then Gemini or Antigravity, then Grok Build, with Aider last.

## 10. Limits of this survey

- Nothing was run, so latency, accuracy, and memory use are unknown. CCAM and agentsview memory on a small container is the most useful missing number.
- "I found none" means absent from the README and the docs pages read, not proven absent from the code.
- Vendor behavior for Codex, Grok Build, and Copilot comes from docs and some secondary reporting.
- Star counts are weak evidence and were not used for ranking.
