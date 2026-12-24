# vigil audit: what exists, and what it takes to become a fleet view

Audited at commit `79d4e8c` (version 0.2.0) on 2026-12-23, read-only. Paths are relative to `src/vigil/` unless they start with a top-level folder. Claims that code could not confirm are marked UNVERIFIED.

## Executive summary

1. **Verdict: extend vigil. I found no blocking reason to build separately.** The security layer, deployment, and test discipline are worth keeping. The domain model and the sync layer are not yet what the mission needs.
2. Hub mode, push, scoped credentials, Cloudflare Access, peers, `vigil analyze`, and the `session-retro` skill are all real, wired in, and tested. None is a stub.
3. **The hub keeps no history.** It holds one latest snapshot per machine in one JSON file, with no database (`hub.py:378-516`).
4. **There are no events anywhere.** Push replicates state. There is no sequence, cursor, outbox, or backfill, so whatever happens between two snapshots is never sent.
5. **There is no harness concept.** The schema, live state, resume, flags, links, and templates all assume Claude Code.
6. Live state comes from polling `claude agents --json`. At the hub it can be 15 minutes old by default without being marked stale.
7. **Observe and control are not separate.** One `full` scope covers both, loopback needs no credential, control is on by default, and there is no audit log.
8. Text leaves the machine unredacted: prompt and reply snippets, notes, folders, and transcript paths.
9. The browser has no live channel. The UI is a set of static lists, so a topology view is new work beside it, not an extension of it.
10. Tests: 1,756 collected, 130 s, 97% line coverage. 7 failed on the audit machine, all from the environment (section 9). Nothing in the suite detects a new Claude Code format.

## 1. What vigil does today

Maturity: **solid** means complete, tested, and with failure handling. **Partial** means it works with a gap named here.

### CLI (`cli.py:22-33`)

| Command | Does | Maturity |
| --- | --- | --- |
| `scan` | Incremental index update | Solid |
| `ls`, `show` | List sessions, show one | Solid |
| `resume` | Resume in the background or tmux, and open a terminal | Solid |
| `serve` | Web UI, API, watcher, and push loop | Solid |
| `usage` | Features and flags used, against the installed catalog | Solid |
| `review` | Paid one-shot review of a session through `claude -p` | Solid |
| `analyze` | Content-free report on a session or project; `--print-skill` prints `session-retro` | Solid |
| `setup`, `doctor`, `upgrade` | Service files, diagnosis, upgrade plan | Solid; `upgrade` is among the least covered |

### Pages

| Page | Notes |
| --- | --- |
| `/` | Sessions by project with search, status, "needs you" labels, and peers or machines. Static until reloaded |
| `/sessions/{id}`, `/peers/{peer}/sessions/{id}` | Last exchange, resume, metadata, token numbers, reviews |
| `/machines/{name}/sessions/{id}` | Hub only: links to join or resume elsewhere, and a command to copy |
| `/sessions/{id}/analysis`, the peer mirror, and `/projects/analysis` | Analysis reports |
| `/usage` | Usage report, local only |
| `/start` | Confirm page for a new session with a prompt |
| `/login`, `/logout`, `/static/*`, `/docs` | Support |

### API

- Reads under `/api/v1`: `sessions`, `sessions/{id}`, its `reviews`, `numbers`, and `analysis`, `projects`, `usage`, `catalog`, `peers`, `machines`, `health`, `analysis`, `reviews/{id}`, and `reviews/{id}/suggestions/{i}/change` (`web/api.py:241-405`, `web/review.py:409-645`, `web/analysis.py:36-142`).
- Actions, all POST and outside `/api/v1`: resume, restart-remote, meta, review, four suggestion actions, and `/start`, with `/peers/{peer}/...` mirrors for all but metadata and `/start`.
- Ingest: `PUT /ingest/{name}/sessions` and `POST /ingest/{name}/heartbeat` (`web/ingest.py:77,121`).
- `/healthz`: status and commit only, no credentials.
- `/api/v1/usage` and `/api/v1/catalog` are missing from the README endpoint table.

### Status of the parts the brief asked about

| Part | Exists | Complete for its own spec | Complete for the mission |
| --- | --- | --- | --- |
| Hub mode | Yes | Yes | No: no history and no events |
| Push and ingest | Yes | Yes | No: snapshots only |
| Peers | Yes | Yes | Partly: needs direct reachability and a `full` token |
| `vigil analyze` | Yes | Yes | Good source of per-turn, tool, and subagent facts; Claude only, computed on demand |
| `session-retro` skill | Yes, printed and never installed | Yes | Unrelated to live view |

**Partial features:**

- **Resume chains do nothing on real data.** The parser never sets `previous_session_id`; the fixture notes say no record names a previous session (`tests/fixtures/README.md`), and only tests set the column. `link_chains` refuses to guess (`index/scanner.py:265-269`), so every chain has one session.
- **Forks** copy history under a new id. Project analysis deduplicates them; the index and usage counts do not.
- **Windows-side WSL2 network steps** are documented as not yet run on a real desktop (README).

## 2. Data model

### Local index: SQLite, 8 migrations

| Table | Columns | Written by | Read by |
| --- | --- | --- | --- |
| `sessions` | `session_id` (primary key), `cwd`, `git_branch`, `version`, `title`, `first_prompt`, `last_user`, `last_assistant`, `started_at`, `last_activity_at`, `message_count`, `previous_session_id`, `machine`, `project_key`, `project_label`, `chain_id`, `transcript_path`, `remote_url`, `remote_url_at`, `remote_urls` | `index/scanner.py:198` | `index/queries.py`, then everything |
| `session_models` | `session_id`, `model` | Scanner, deleted and rewritten on each update | Queries, usage |
| `session_features` | `session_id`, `kind`, `name`, `count` | Scanner, same | `usage.py` |
| `file_state` | `path`, `size`, `mtime_ns`, `offset` | Scanner | Scanner |
| `session_meta` | `session_id`, `label`, `pinned`, `archived`, `note`, `updated_at` | `queries.set_meta` | Queries |
| `launches` | `id`, `at`, `source` (`vigil` or `shell`), `subcommand`, `flags` (names only), `session_id` | `resume.py:521`, `history.py:294` | Usage, reviews |
| `history_state` | Shell history read positions | `history.py` | `history.py` |
| `catalog` | `version`, `kind`, `name`, `short`, `parent`, `description` | `catalog.py:141` | Usage, flag checks |
| `reviews` | `id`, `session_id`, `machine`, `created_at`, `finished_at`, `claude_version`, `model`, `cost_usd`, `status`, `numbers`, `suggestions`, `advice`, `error`, `verdict_efficient`, `verdict_summary` | `review/store.py` | Review pages and API |
| `session_analysis` | `session_id`, `format`, `fingerprint`, `computed_at`, `report` | `analysis/cache.py` | Analysis pages and API |
| `schema_migrations` | Applied migrations | `index/db.py` | `index/db.py` |

What the model lacks:

- A `harness` column. The first design named a `source` field on sessions; it was never built.
- Tables for agents, subagents, turns, tool calls, or events. Subagents appear only inside analysis reports.
- Any time series. Each update overwrites the previous state.
- A compound key. `session_id` alone is the key, so ids from two harnesses share one namespace.

### Hub

The hub has no SQLite. `HubStore` keeps a dictionary in memory and `<data>/hub/<name>.json` per machine (mode 0600, atomic replace). Each push replaces the whole snapshot (`hub.py:432`). Limits: 30 days (`push.py:53`), 500 sessions, and 8 MiB (`hub.py:40-41`). A session that ages out on the machine disappears from the hub.

### Truncated or deliberately not stored

- Title, first prompt, last user text, and last assistant text are cut to 500 characters (`transcript.py:67,331`). The hub cuts every string to 500 again (`hub.py:113`).
- Never stored: full transcripts, `/start` prompts, flag values, shell history values, and transcript content in analysis reports.
- **Sent to the hub with no redaction:** `cwd`, `transcript_path` (which contains the home directory), branch, project key, prompt and reply snippets, label, note, and Remote Control links (`serialize.py:23`, `push.py:77-84`). There is no secret scrubber in the codebase. A token pasted at the start of a prompt reaches the hub's disk.

## 3. How it reads sessions

| Step | Behavior | Limits |
| --- | --- | --- |
| Discover | `projects/*/*.jsonl` under one Claude home (`index/scanner.py:56-58`) | One root, one harness. Subagent files are skipped on purpose |
| Parse | From the stored byte offset, whole lines only, unknown records ignored (`transcript.py`) | Remaining bytes are read into memory at once |
| Watch | inotify, 1 s debounce, rescan every 600 s (`web/watcher.py`) | A change rescans the whole tree. Cheap: 12 ms for 1,000 unchanged small files (measured) |
| Live state | `claude agents --json`, 5 s timeout, 5 s cache (`web/__init__.py:69-78`) | Runs only when a page or API call asks, or from the push timer |
| Waiting | Last 128 KiB of the transcript plus live status (`waiting.py`) | Returns nothing when in doubt |
| Subagents | `analysis/subagents.py`, on demand | Not in the index, the list, or the hub |

**Live-state defect.** `LiveStatus.get` uses `live_sessions`, which returns an empty dictionary on failure (`claude_cli.py:172-178`), and it records the check as successful. A failed or slow probe therefore shows every session as idle. `probe` handles this correctly; `get` does not.

### Assumptions to verify against Claude Code 2.1.355

Fixtures come from 2.1.312. Analysis record shapes and `waiting` were observed on 2.1.325. Everything below is UNVERIFIED for 2.1.355.

**Files**

1. Transcripts are at `<claude-home>/projects/<encoded-cwd>/<session-id>.jsonl`, append-only, one JSON object per line.
2. Folder-name encoding is lossy, so `cwd` comes from records.
3. `-p --resume` appends to the same file. A fork writes a new file with copied records, the same `uuid` values, and a new `sessionId`.
4. Subagents are at `<session-id>/subagents/agent-<id>.jsonl` with a `.meta.json` (`agentType`, `model`, `toolUseId`, `spawnDepth`, `requestShape`, `finished`). They carry the parent's `sessionId`, and every record is a sidechain record.

**Records**

5. Common fields: `sessionId`, `cwd`, `gitBranch`, `version`, `timestamp`, `uuid`, `type`.
6. Types used: `user`, `assistant`, `system`, `custom-title` (`customTitle`), `attachment`, `permission-mode`, `pr-link` (`prUrl`), `cost-state`.
7. Markers: `isSidechain`, `isMeta`, `isCompactSummary`, `promptSource: "system"`, `permissionMode: "plan"`, `turnOrigin`, `origin.kind`.
8. `message` holds `id`, `model`, `usage`, `content`, and `stop_reason`. Blocks are `text`, `tool_use`, and `tool_result` (`tool_use_id`, `is_error`).
9. One API response may span several records that share `message.id` and repeat `usage`.
10. Usage keys: `input_tokens`, `output_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`. Placeholder models start with `<`.
11. Tags in text: `<command-name>`, `<command-args>`, `<bash-input>`, and the `local-command` and `bash` stdout and stderr tags. Interrupts start with `[Request interrupted by user`.
12. Tool names: `mcp__server__tool`; `Skill` with `skill`; `Agent` or `Task` with `subagent_type`; `AskUserQuestion` means a question is pending.
13. System subtypes: `bridge_status` (`url`), `turn_duration` (`durationMs`, `pendingBackgroundAgentCount`), `compact_boundary` (`compactMetadata`), `stop_hook_summary`, and `model_refusal_*`.
14. Attachments: `hook_*` (`hookEvent`, `hookName`, `durationMs`, `exitCode`) and `queued_command` (with `<task-id>` and `usage`).
15. Tool results: `permissionDecision`, `toolDenialKind`, and `toolUseResult` (`backgroundTaskId`, `isAsync`, `interrupted`, `timedOutAfterMs`, `agentId`, and token, tool, and duration totals).
16. Assistant extras: `requestedModel`, `effort`, `thinkingDurationMs`, `attributionSkill`, `attributionMcpServer`, `attributionPlugin`, `isApiErrorMessage`, `error`.
17. `cost-state` holds total cost, durations, lines added and removed, and `modelUsage` per model.
18. Remote Control links match `https://claude.ai/code/<id>` (`transcript.py:79`).

**CLI**

19. `claude --version` starts with `X.Y.Z`.
20. `--help` layout: two-space subcommand indentation, an `--bg` line, and choices written as `(choices: "a", "b")` or `(a, b, c)`.
21. An `agents` subcommand implies `agents --json` works. Entries hold `sessionId`, `kind`, `name`, `cwd`, `status` (`busy`, `idle`, `waiting`), and `startedAt` in epoch milliseconds. Any `kind` but `interactive` is taken as background. The fixtures captured only `interactive` with `busy`.
22. `claude --bg` prints `backgrounded` and an 8-character job id, which is the start of the session id.
23. `attach` and `stop` take that 8-character id.
24. `--bg` ignores `--session-id`, and `--bg --resume` with flags may start a copy.
25. `--remote-control` leads to a `bridge_status` record.
26. `--` ends options.
27. The review flags in `review/runner.py:162-185` exist, and the JSON result has `type`, `subtype`, `is_error`, `result`, `structured_output`, `total_cost_usd`, `errors`, and `modelUsage`.

## 4. Machine-to-machine

### Push (machine to hub)

- **Body:** `{format: 1, machine, generated_at, vigil_version, live_checked_at, sessions: [...]}`, where each session is the object the public API returns.
- **Triggers:** a finished scan or a live probe. It is sent only when the SHA-256 digest of `sessions` changed, at most every 5 s.
- **Otherwise:** a heartbeat with the digest every 60 s. A 409 answer triggers a full resend.
- **Failure:** back-off from 5 s, doubling to 300 s (`push.py:87-99`). HTTP redirects are not followed, and proxy settings are ignored.
- **Cost:** a change to one session resends all of them, and the hub rewrites and syncs the whole file.
- **Offline:** only the newest snapshot is held, in memory. On reconnect the hub gets current state. **Intermediate states are lost.**
- **Staleness:** the machine is marked stale 180 s after its last contact (`config.py:134`), but live state is probed every 900 s by default, 60 s at best (`config.py:164`). A healthy heartbeat can sit beside 15-minute-old status.
- **Compatibility:** unknown fields are ignored. An unknown `status` value (`hub.py:172-174`), a link that is not a Claude link (`hub.py:129-134`), or a different `format` rejects the whole snapshot. Upgrade the hub before the machines.

### Peers (machine to machine)

A vigil pulls each peer's API when a page is viewed, at most every 10 s, and caches it on disk. Actions are forwarded and the peer repeats every check. This needs the peer's `full` token and direct reachability.

### Credentials

| Credential | Can do |
| --- | --- |
| Loopback, no credential | Everything but ingest. POST needs a matching `Origin` header |
| `read` token | GET and HEAD under `/api/v1/` only, no pages |
| `push` token | Its own machine's two ingest endpoints only |
| `full` token | Everything but ingest, including launch, stop, review, and apply. `/start` is refused to bearer tokens |
| Login cookie | As `full`, from a browser, for 30 days |
| Access user in `emails` | As `full` |
| Access service token | The scope configured for it |

Access verification is sound: RS256 only; audience, issuer, and time checks; and a closed failure mode. Proxied requests cannot fall back to a bearer token. Authorization is one function (`web/security.py:407`).

### Distance to "normalized events with backfill"

| Needed | Today |
| --- | --- |
| Authenticated per-machine channel, body caps, strict parsing | Done, reusable |
| Heartbeat, back-off, and health reporting | Done, reusable |
| Normalized event type | Missing |
| Durable outbox with sequence numbers | Missing |
| Hub acknowledgment cursor and idempotent insert | Missing |
| Hub database with retention | Missing |
| Hub-to-browser stream | Missing |
| Hub-to-machine commands | Missing by design; the hub never contacts a machine |

About half the transport exists. The data half does not. Keep the snapshot as the "current state" message and add an event stream beside it.

## 5. Control surface

| Action | Command | Guard |
| --- | --- | --- |
| Resume | `claude --bg --resume <id> [flags]`, or tmux (`resume.py:303-308`) | Indexed session, existing folder, allow-listed flags |
| Attach | `claude attach <short id>` in a terminal | Only for a local request |
| New session | `claude --bg [flags] -- <prompt>` (`resume.py:439`) | Folder of an indexed session, at most 4,000 characters, confirm page, browser only |
| Restart with Remote Control | `claude stop <short id>`, then resume | `confirm=yes` and a session lock |
| Review | `claude -p ...` with no tools and no MCP servers (`review/runner.py:162`) | One at a time, budget cap, time limit |
| Apply | Writes project `CLAUDE.md` or `.claude/settings.json` (`apply.py`) | Preview hash, allow-listed keys, symlink and path checks |
| Always use | Writes `resume.default_flags` in vigil's config | Flag allow-list |

- **Allow-list:** `flags.py:17-30` names 12 flags, each with a value rule. `bypassPermissions` is refused.
- **No shell** is used. Everything is an argument list.
- **Peers:** only ids and a preview hash are forwarded.
- **Hub:** action routes answer 404 (`web/__init__.py`, `local_only`).

Boundaries that do **not** exist:

1. **Between local processes and vigil.** Any process of the same user, or any other user on that machine, can reach loopback and set its own `Origin` header. `/start` counts loopback as a browser (`web/start_pages.py:213-221`). A coding agent with shell access could therefore launch another agent through vigil. For an agent running as the same user this adds little, since it could run `claude` directly. For a sandboxed agent that keeps loopback access, it is an escape. This matters most for the coordination half.
2. **Between observing and controlling.** `read` cannot open pages, so a person who only wants to look needs `full`.
3. **An audit trail.** `launches` records resume, start, and attach with flag names, but no actor. Stop, review, apply, and metadata changes are not recorded there.
4. **An off switch.** Control is on by default in local mode.
5. **A repository allow-list.** The rule is "any folder with an indexed session".

## 6. Claude-specific or general

N = harness-neutral. I = Claude-specific but isolatable. E = Claude-specific and entangled.

| Module | Verdict | Reason |
| --- | --- | --- |
| `__init__`, `__main__`, `cli` | N | Entry points; only help text names Claude |
| `transcript` | I | Pure parser with a clean result type, but others import its private helpers |
| `claude_cli` | I | Probes one binary |
| `waiting` | I | Reads Claude records; imported by `serialize` |
| `catalog` | I | Parses `claude --help` |
| `flags` | I | Allow-list for one CLI |
| `history` | I | Matches `claude` in shell history |
| `usage` | I | Depends on the catalog; feature kinds are Claude's |
| `remote` | I | Finds Remote Control links |
| `resume` | **E** | Planning, locking, tmux, terminal, and Claude arguments in one module; `short_id` is imported elsewhere |
| `serialize` | **E** | The wire format calls Claude capabilities, `short_id`, and `waiting` |
| `hub` | **E** | Good store, but validation hard-codes Claude links and statuses |
| `peers` | **E** | Same, and it mirrors review types |
| `push` | N | Transport is neutral; it receives a Claude `LiveStatus` |
| `config`, `config_edit` | I | Mostly neutral; `claude_home`, `claude_aliases`, and flag settings are not |
| `paths`, `projects`, `commit`, `upgrade` | N | No Claude concept |
| `terminal` | N | Opens any argument list |
| `setup` | I | Looks for `claude` on `PATH` |
| `apply` | I | Targets Claude project files |
| `index/db` | N | Connection and migrations |
| `index/scanner` | **E** | Generic incremental logic bound to one glob and one parser |
| `index/queries` | **E** | `SessionRow` carries Claude links and states |
| `analysis/records`, `session`, `subagents`, `sparse` | I | Claude records in, plain facts out |
| `analysis/report`, `project`, `render` | I | Report shape is partly reusable; sections follow Claude concepts |
| `analysis/cache` | N | Fingerprint cache |
| `review/runner`, `schema`, `prompt.txt` | I | One Claude command and its answer |
| `review/numbers` | I | Reads Claude usage records |
| `review/store` | N | Rows; one `claude_version` column |
| `skills/session-retro` | I | About Claude Code sessions |
| `commands/scan`, `serve`, `setup`, `upgrade` | N | Thin |
| `commands/ls`, `show`, `resume`, `usage`, `review`, `analyze`, `doctor` | I | Call Claude modules directly |
| `web/__init__` | **E** | `LiveStatus` in shared state is Claude only |
| `web/app` | N | Wiring; takes one home |
| `web/watcher` | I | One root and one suffix |
| `web/security` | N | Imports one flag from `resume` |
| `web/auth`, `access`, `healthz`, `ingest`, `hub_pages` | N | No Claude concept, apart from what they render |
| `web/api`, `pages` | **E** | Response models and handlers follow the Claude session |
| `web/start_pages`, `review`, `analysis`, `analysis_pages` | I | Features that can stay Claude only |

**Columns that bake in Claude:** `sessions.remote_url`, `remote_url_at`, `remote_urls`, and `version` (meaning Claude Code's version); `reviews.claude_version`; `session_features.kind` values; all of `catalog`; and `launches` flags.

**Templates that bake in Claude:** `base.html` (link handling), `session_detail.html`, `_session_row.html`, `hub_session.html`, `usage.html`, `_review.html`, `_suggestion_actions.html`, `start.html`, and the analysis templates.

**The session shape is defined five times:** `serialize.session_to_dict`, `api.SessionOut`, `hub.check_session`, `peers.session_from_dict`, and `index/queries.py`. A new field means five edits.

## 7. Refactors before a second harness

### The seam

Put the adapter where the scanner meets the index: `transcript_files` and `parse_transcript` on one side, `_store_facts` on the other. `SessionFacts` is already close to a neutral type. Live state and launching are separate, optional capabilities.

```python
class Harness(Protocol):
    id: str  # "claude-code", "codex", ...

    def sources(self) -> list[Source]: ...  # roots and patterns to watch
    def parse(self, path, offset, prior) -> Parsed: ...  # facts, events, new offset
    def live(self) -> list[LiveAgent] | None: ...  # None means unknown, never "none"

    launcher: Launcher | None  # absent means observe only
```

A hook or telemetry receiver can feed the same event type later, without changing the index.

### Ordered steps

S is under a day, M is a few days, and L is a week or more of ordinary human work. Each leaves vigil working.

| # | Refactor | Files | Size |
| --- | --- | --- | --- |
| 1 | Fix `LiveStatus.get` so failure means `unknown` | `web/__init__.py`, `claude_cli.py`, `serialize.py` | S |
| 2 | Make shared private helpers public; move `short_id` and link patterns out of `resume` and `transcript` | `transcript.py`, `resume.py`, `review/numbers.py`, `analysis/*`, `serialize.py` | S |
| 3 | One session wire schema used by API, push, hub, and peers | `serialize.py`, `web/api.py`, `hub.py`, `peers.py` | M |
| 4 | Move Claude modules under `harness/claude/` behind the protocol | `transcript.py`, `claude_cli.py`, `waiting.py`, `remote.py`, `catalog.py`, `flags.py` | M |
| 5 | Add `harness` to sessions and snapshots, default `claude-code`; make the key harness plus session id | New migration, `index/*`, `serialize.py`, `hub.py`, child tables | M |
| 6 | Scanner and watcher take a list of sources | `index/scanner.py`, `web/watcher.py`, `web/app.py`, `config.py` | M |
| 7 | Generic links (kind, URL, allowed hosts); the hub tolerates unknown statuses | `hub.py`, `peers.py`, `serialize.py`, templates | S |
| 8 | Live state per harness | `web/__init__.py`, `push.py`, `serialize.py`, `web/pages.py` | M |
| 9 | Split `resume.py` into a neutral executor and a Claude argument builder | `resume.py`, `web/api.py`, `web/start_pages.py`, `review/runner.py` | M |

Steps 1 to 8 are enough for an observe-only second harness. Step 9 can wait until control is wanted. The primary key change in step 5 rebuilds tables, and `session_meta` holds user data that cannot be rescanned, so back it up first.

New capability work, after or beside the steps above:

| Work | Size |
| --- | --- |
| Events and agents tables, plus an outbox with a cursor | L |
| Hub store in SQLite with retention, and an event ingest endpoint | L |
| Redaction at the collector | M |
| `observe` and `control` scopes, a control switch, and an audit log | M |
| Server-sent events to the browser | M |
| Topology page | L |

## 8. Global Constraints against the mission

| Constraint | Recommendation |
| --- | --- |
| Resume may only run `claude` or tmux | **Generalize:** only a registered adapter's binary, with that adapter's allow-list |
| New session prompt only from the confirm page | **Keep** for people. Dispatch needs its own rule: approval, repository allow-list, and audit |
| Every session gets `--remote-control` | **Generalize:** Claude adapter only |
| 500-character truncation, transcripts never copied | **Keep**, and add redaction. Events carry metadata and optional short snippets |
| vigil never writes under the Claude home | **Keep and extend** to every harness. Print hook or telemetry setup for the owner to install, as `--print-skill` does |
| Writes only `CLAUDE.md` and `.claude/settings.json` in a project | **Keep** |
| Hub never runs `claude`, and starts without it | **Keep and extend** to every agent binary |
| Ingest is push-only, one credential per machine | **Keep.** Add an event endpoint under the same rule. A mailbox needs a new scope, not a wider `push` |
| No hardcoded list of Claude Code features | **Keep**, per adapter, and optional |
| No code specific to a private tool | **Keep** |
| Analysis is never computed or stored by a hub | **Relax:** the hub may store content-free summaries that machines send |
| Peers forward every action | **Keep for now.** Do not extend to new harnesses until the control design is settled |
| Loopback bind by default, `/healthz` rules | **Keep** |
| Review command is exact | **Keep**, Claude only |
| Shell history opt-in, names only | **Keep** |
| Tests never launch a real session | **Keep.** Put real-agent checks in a separate manual script |
| Linux only, Python 3.14 | **Keep.** It constrains collector installs, not the design |

There is also an unwritten assumption to revisit: local access means full trust. It was reasonable for a resume tool. It is not for a tool that lets agents message and launch each other.

## 9. Tests

| Measure | Result |
| --- | --- |
| Tests | 1,756 (1,749 passed, 7 failed) |
| Run time | 130 s with coverage |
| Line coverage | 97% of 9,156 statements |

| Package | Coverage |
| --- | --- |
| `analysis` | 98.4% |
| `web` | 97.4% |
| Top-level modules | 97.0% |
| `index` | 96.4% |
| `commands` | 95.6% |
| `review` | 92.7% |

**The seven failures come from the environment:**

- Three need `shellcheck`, which is not installed here. CI installs it.
- Three uninstall tests in `tests/test_install_sh.py` hit an `rm` wrapper that the agent session puts on `PATH`. They should be rerun in a plain shell.
- One, `test_no_display_is_a_warning_and_names_why_no_terminal`, runs differently under WSL2, because `terminal.is_wsl` reads the real `/proc/version`. WSL2 is a supported platform, so the test should isolate that.

I did not rerun the seven in a clean environment.

**Fixtures.** `tests/fixtures/transcripts/2.1.312/` holds six real, sanitized sessions and one subagent. Handmade files cover malformed input, Remote Control, and usage. Generated files cover analysis, from shapes seen in 2.1.325. The live-session JSON has one captured entry.

**Format drift is not detected.** Fixtures are static, and the parser ignores what it does not know by design. If a new version renames a field, tests stay green and data goes missing silently. Two things would help: a fixture folder per harness version, and a `doctor` check that reports unknown record types and missing expected fields in recent local files, by name only.

**Weakest areas:** `commands/upgrade.py` (89.5%), `review/runner.py` (89.9%, mostly failure paths), `config_edit.py` (90.5%), `terminal.py` (90.7%), and `apply.py` (92.6%). No test runs a browser, so the inline JavaScript is untested. There is no load test.

## 10. Debt, ranked for this mission

1. **No history at the hub.** Snapshots overwrite each other.
2. **No event model, outbox, or backfill.**
3. **No harness identity** in the schema, wire format, or keys.
4. **Control and observation share one scope**, with loopback trusted, no off switch, and no audit log.
5. **No redaction** before data leaves the machine.
6. **Live state is polled**, is slow to reach the hub, and turns failures into "idle".
7. **No live browser channel.** The only polling is a running review, every 2 s (`web/templates/_review.html:12`).
8. **Session shape defined five times**, with private cross-imports and import cycles worked around in functions.
9. **Subagents are invisible** outside analysis, though they are what a topology view would show most.
10. **Large mixed modules and dead weight:** `analysis/report.py` (1,078 lines), `web/review.py` (954), `peers.py` (904), and the chain feature.

### Frontend fitness

The UI is Jinja2, vendored htmx 2.0.11, 250 lines of CSS, and about 140 lines of inline JavaScript in `base.html`. There is no build step, canvas, SVG, or animation.

- **Good for** lists, detail pages, and forms. Keep it for those.
- **Not fit for** an animated topology. Add one page with its own ES module, fed by an initial JSON state and a stream. The CSS variables for light and dark themes can be reused.
- **Use server-sent events, not WebSockets.** Traffic is one way, and the existing guard covers a GET. For a WebSocket, the guard's loopback path skips the `Origin` check (`web/security.py:254-259`), so a page from another site could open one to the local service.
- Inline scripts and handlers mean a strict content security policy cannot be applied to all pages yet. Only `/start` sends one, and it only restricts framing.

## 11. Deployment

| Piece | What it does |
| --- | --- |
| `install.sh` | Per-user install and upgrade on a dev machine, from git |
| `vigil setup` with `contrib/openrc`, `systemd`, and `xdg` | User-level service. OpenRC user services need OpenRC 0.60 or newer |
| `deploy/alpine/install.sh` | Hub install as root. Uses `uv` to fetch CPython 3.14 for musl; code in `/opt/vigil`, config in `/etc/vigil`, data in `/var/lib/vigil`. Keeps config and data on upgrade |
| `deploy/alpine/vigil.initd` | OpenRC script under `supervise-daemon`, as user `vigil` |
| `deploy/app.toml`, `deploy/release/` | Release-mode deployment by the owner's `ha-deploy` tool, rehearsed in CI in an Alpine 3.24 container |
| `packaging/gentoo` | Live ebuild |

- **Runs on Alpine today:** the hub, natively under OpenRC. **There is no Dockerfile**, so a Docker hub would be new work and would duplicate a tested path. I recommend keeping the native service.
- **Merging may deploy.** `deploy/app.toml:1` says the tool deploys the hub "on every green merge to main". Whether that is switched on at the host is UNVERIFIED. Confirm it before merging anything that changes hub storage or ingest.
- **Schema changes need care there.** `deploy/app.toml` assumes the hub has no index to migrate and allows 60 s to become healthy. A SQLite hub changes that, and a rollback would meet a newer schema.
- **There is no separate collector.** A dev machine runs all of `vigil serve`: web UI, index, watcher, and push. That is acceptable for a first version. A `serve` mode without pages or control could come later.
- The tag `v0.2.0` exists. The CI file says the package is not on PyPI.
- **Privacy:** a search for private address ranges, the owner's local domain, the listed family names, and personal email addresses found nothing in the working tree. History was not searched. The audited commit has no `PRIVACY_LIST` check.

## 12. Verdict

vigil is a sound base, and nothing blocks extending it. Its hard-to-retrofit parts are already good: scoped per-machine credentials, Access verification, strict parsing of untrusted input, argument lists with no shell, incremental reading that never writes to the source, a rehearsed Alpine deployment, and a broad test suite. What is missing is the center of the new product: a harness-neutral agent and event model, durable history, and a live channel. Those are additions beside the current code more than rewrites of it, provided the harness seam and the single wire schema come first. The one existing assumption to change deliberately is trust: today anything on loopback may launch an agent, and that must be settled before any coordination feature ships. A separate app would have to rebuild the security and deployment work, and would still need vigil's Claude reader.
