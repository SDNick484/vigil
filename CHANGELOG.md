# Changelog

All notable changes to this project are recorded here, in the style of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Add one line per change under
`[Unreleased]`.

## [Unreleased]

### Added
- A scorecard of handed-off work, at `/scorecard` and `GET /api/v1/scorecard`: per harness, model, and kind of task, the runs, their median and total time, tokens, denied requests, and what became of them. A hub answers from its own rollups; upgrade it for its own page (fleet migration 0009) (#124).
- A Gentoo ebuild for the release, `dev-util/vigil-0.3.0` (`~amd64`), beside the live one.
- The live page has its look, a signal panel: finished subagents fold into a numbered loop over their parent's line, a machine's sleep is a gap, a worker's line is two rails, and what needs you is a card, first on a phone. `GET /api/v1/lanes` has `folds` and `sleeps`, with sessions that are over last and the newest subagent first. CI runs the page's script in node (#118).
- `vigil doctor` checks each of vigil's own databases for damage, `vigil doctor --repair` backs up a damaged one and builds its indexes again, and the service's log says that a store is damaged in place of `DatabaseError` (#175).
- A "needs you" list above the lines of the live page and at `GET /api/v1/needs-you`, on a machine and on a hub: open permission prompts and questions, turns that ended with what looks like a question, and runs that failed, timed out, or stalled, each with its reason and whether it was reported or inferred. Upgrade the hub before the machines (fleet migration 0007).
- The sandbox for a delegated worker (`vigil.delegate.sandbox`), which nothing uses yet: bubblewrap with a harness home made for the run, an environment that starts empty, and a network without this machine's loopback. Where it cannot start, vigil will start no worker (#122).
- `vigil doctor` says whether that sandbox starts on this machine, and how to install what it needs. While `delegate.enabled` is off, one that does not start is only a warning (#122).
- `scripts/manual/probe_sandbox.py`, run by hand, tries to get out of the sandbox and says what it hides (#122).
- `vigil delegate`: a Claude Code session can hand a bounded task to a contained Antigravity worker, and take or discard the measured result. Off unless `[delegate] enabled = true` and the repository is in `[[delegate.allow]]`. What the policy does not cover waits for `vigil delegate answer` at a terminal. Upgrade a hub before the machines: an older one drops the event with the hash of the task (#123).
- A delegated worker reads and edits the files of its workspace without waiting for the owner, when every path that the request names is in the workspace and not in its `.git` folder: with a harness home of its own, Antigravity asks about them (#123).
- `scripts/manual/hand_off.py`, run by hand, makes one real hand-off with a request to answer, and reports it without any text of yours (#123).

### Fixed
- A delegated worker is signed in with `agy` 1.6.1 and 1.6.7 too: it gets their empty marker file, and the address of a session bus that is not there, never the real one.
- `vigil delegate run` says that the worker is not signed in (`not-signed-in`), and why a sign-in in the desktop's keyring does not reach it, in place of an answer that vigil does not understand.
- Two tests of what is sent to a hub no longer fail now and then on a busy machine: they looked for the touches of a call a moment before they were stored.
- `vigil serve` binds its port before it starts anything: on a taken port it says who holds it and exits with status 3, without opening a database beside the running service.
- `vigil upgrade` and `vigil setup` no longer start the systemd or OpenRC service beside a vigil that it did not start, such as one run by hand: they say how to stop that one and start the service, and exit with status 1.

## [0.3.0] - 2026-12-25

### Added
- `scripts/privacy_check.py` and a `privacy` CI job keep private details out of the repository: built-in patterns for LAN addresses, personal mail addresses, and real home directories, plus the owner's own terms from `PRIVACY_LIST`, which a finding names by number only.
- The Alpine hub can be deployed by [ha-deploy](https://github.com/SDNick484/ha-deploy) in release mode: `deploy/app.toml`, a build script, and a rehearsal with the real deployer in CI (the `release` job).
- The fleet store (`fleet.db`) and a collector that fills it with content-free events from this machine's Claude Code sessions, off unless `[fleet] enabled = true`.
- An outbox that sends those events to the hub in `[hub]`, and `POST /ingest/{name}/events` on the hub, which stores them and answers with its cursor.
- Live view (experimental): the `/live` page, `GET /api/v1/lanes`, `GET /api/v1/fleet/cursor`, and the change stream `GET /api/v1/stream`.
- `fleet` in `GET /api/v1/health`: whether the collector and the event sender run, why the last batch failed, and how many events the hub dropped.
- The live view ends a session that leaves Claude Code's list of running sessions, with its unfinished subagents, and shows a run that goes on after its end as one line with a break; a session never seen running is probably idle, and a hub ignores times more than a day ahead of its clock (fleet migration 0004).
- Format drift: `adapter.drift` events with counts by name, "unverified version" on the live page, a drift check in `vigil doctor`, and `scripts/make_fixture.py`, which turns a transcript into a fixture with no content.
- `hub.share` (`snippets`, `titles`, or `none`) sets how much session text a machine pushes to its hub, and every pushed string but ids, times, states, and links is scrubbed: the home path becomes `~` and what looks like a credential `[redacted]`.
- `fleet.db` stays small: event detail expires after 30 days on a hub and 45 days on a machine, a rollup of each finished run stays, a hub limits what one machine may store (`hub_mode.max_events_mb`, default 100), `vigil doctor` reports sizes and unsent events, and `GET /api/v1/lanes?end=` answers for older windows (fleet migration 0002).
- The `observe` scope, which opens the pages, the API, and the live stream and can change nothing; an optional `name` for each `[[server.tokens]]` entry; and an audit log of every control action, chained by hash, copied to the hub with the live view on, and checked by `vigil audit verify`. An action that cannot be recorded is refused.
- The workspaces of delegations (`vigil.delegate`), which nothing uses yet: a fresh copy of an allowed repository for a worker, and fetching, measuring, taking, and discarding its work without running a program the worker left there.
- The treemap of a repository (`vigil.touches.layout`) and the list of its files (`vigil.touches.repository`), which git makes without reading the programs that the repository's configuration names (#147).
- A parser that tells which files, and which of their lines, a shell command read, searched, or removed, and gives up on what it is not sure of (`vigil.touches.shell`) (#147).
- A store for which files, and which of their lines, agents read and edit (`touches.db`, `vigil.touches`), kept on the machine for 24 hours, never sent to a hub, and turned off with `fleet.touches = false`. The collector fills it from Claude Code's transcripts, subagents included (#147).
- The map (experimental): `/map` and `GET /api/v1/map` draw a repository as a treemap and light the files, and the lines in them, that agents read, search, and edit, with a mark on a failed edit, a file that is not committed, and a file that more than one agent used. It exists on the dev machine only: a hub answers 404, and a `read` token gets 403 (#147).
- The map is drawn by `vigil.maps` from plain data, and `vigil.touches` only gathers it, so that a hub can draw one too. No answer changes. Decision: ADR 0019 (#158).
- A hub takes map data, `POST /ingest/{name}/map`, with the machine's `push` credential. It keeps it in a file of its own, `maps.db`, for 24 hours and out of the deploy snapshots, and refuses a message that holds anything but relative paths, sizes, line numbers, times, and ids (#158).
- `/map` and `GET /api/v1/map` exist on a hub too, for the repositories that machines share, with the projects grouped by machine, and with the time of the last data and whether the machine is still in contact (#158).
- `[hub] maps` lists the repositories whose map a machine sends to its hub, so that `/map` there shows them; none by default. Only the names and sizes of the files that git lists are sent, and what agents did in them, never contents or commands. `vigil doctor` and `hub.maps` in `GET /api/v1/health` say what is not sent and why (#158).
- Antigravity CLI is a second harness, which vigil only observes: its sessions are in the list and on the live page, with subagents, tool calls, and tokens, and are open while a process holds their lock. It cannot say that a session waits for you, and the page says so. `harness.antigravity.home` sets its folder (#119).
- `harness.antigravity.read_summaries` (off by default) lets vigil say that an Antigravity session waits for you, from one flag in a copy, in memory, of a database that also holds message text; the file itself is never opened as a database (#119).
- `scripts/make_antigravity_fixture.py` turns Antigravity conversations into fixtures with no content (#119).
- The map shows the files that Antigravity CLI's `read_file`, `write_file`, and `edit_file` calls use, without lines, which its transcripts do not give. What its shell commands used is not shown (#147).
- `server.loopback_actions = "login"` (default `"open"`, which changes nothing): Resume, Restart, Start, Review, Apply, and every other request that is not a plain read then needs a login or a `full` token from `127.0.0.1` too, and `vigil login-token` prints a one-time link that logs a browser on this machine in (#120).
- `[delegate] enabled`, which nothing uses yet: vigil refuses a config that turns it on without `server.loopback_actions = "login"` (#120).

### Changed
- Resume and Restart with Remote Control, from the web, a peer, and `vigil resume`, no longer treat a session that could not be listed as not running: they ask Claude Code's session registry, and when that cannot tell either, they start nothing until you choose to go on (#138).
- Analysis refuses a session of another harness than Claude Code (409 from the API), and `vigil analyze --last`, project reports, and the usage page count Claude Code's sessions only (#119).
- **Behavior change when you turn it on:** with `server.loopback_actions = "login"`, a script that posts to vigil on `127.0.0.1` must send `Authorization: Bearer <full token>`, and each browser on the machine logs in once every 30 days (#120).
- The access log of `vigil serve` leaves out the query of `/login`, which could hold a prompt on its way to `/start` (#120).
- The test suite never opens your own vigil data: one test did, and would have given your index the migrations of the code under test (#110).
- The index can hold sessions of more than one harness: it is rebuilt on first start (migration 0009), every row is kept, and what you typed (labels, notes, pins, and archived marks) is also kept as it was in the table `session_meta_before_0009`. Restart `vigil serve` after the upgrade; an older vigil cannot write to the new index (#110).
- Sessions in the JSON API, in `--json` output, and in what a machine pushes have a `harness` (`claude-code` when a machine does not send it). Resume, restart, and review refuse a session of another harness, and pages name the harness only when there is more than one (#110).
- The modules that know Claude Code's files and command line are under `vigil.harness.claude`, behind the `vigil.harness.Harness` protocol. `vigil.claude_cli`, `vigil.transcript`, `vigil.catalog`, `vigil.history`, `vigil.remote`, and `vigil.waiting` re-export them for one release (#109).
- The design allows a map of the files that agents read and edit, on the dev machine only: file paths and line numbers are local data and never events (ADR 0018, #147). Nothing uses it yet.
- `deploy/alpine/vigil.initd` runs the release `/opt/vigil/current` links to when there is one, else the plain install, and starts `python -m vigil serve`.
- `deploy/alpine/install.sh` refuses, and changes nothing, on a host where ha-deploy deploys the hub (`/opt/vigil/current` exists).
- `/healthz` and `/api/v1/health` report the commit from a `COMMIT` file that also names the repository on a second line, as ha-deploy writes it; the repository is not shown.
- `vigil serve` ends open streams when it stops, so an open live page does not hold up a restart.
- A failed, slow, or unreadable look at the live sessions gives every session the status `unknown`, never `idle`, and the sessions page counts unknown sessions apart from idle ones. Machines send `unknown` to a hub, so upgrade the hub first (a hub of 0.2.0 or later already accepts it).
- What a live session is waiting for is read from `waitingFor` in Claude Code's registry file, so a menu you opened no longer shows as waiting on you.
- Fleet events: an agent type that is not a plain identifier is labeled with its ASCII letters and digits, or `custom-<hash>` when it has none or holds a path separator, and such a tool name is labeled `custom-<hash>`, instead of having no label.
- The session record that the API serves, a machine pushes, and a hub and a peer read has one definition (`vigil.wire`); the wire format is the same, and a hub takes a snapshot with a `status` it does not know as `unknown` instead of refusing it.
- On a Claude home on a Windows drive under WSL2, the service polls only the running sessions instead of the whole tree, and `vigil doctor` says which mode it is in (#125).
- The live view reads a very large transcript a few megabytes at a time, so its first read no longer holds up what running sessions are doing (#125).
- The live view leaves an agent's file alone once it has not been written for two minutes, whatever its meta file says, and looks at it again once in 5 to 60 seconds, less often the longer it has been quiet: few agents of a workflow are ever marked finished, so a session with hundreds of them had every file looked at twice a second. An agent that writes again is read by every pass again.
- Opening a database reads the bundled migration files once in a process, not at every open: the live view opens its store twice a second.
- A change to one transcript no longer causes work over the whole Claude home. Where change notifications arrive, the index scans the transcript that changed and nothing for an agent's file, where it scanned every transcript for each. The live view reads the files that changed, and sweeps everything only after a scan of everything, where it swept once in 30 seconds while any session wrote.
- The live view's collector opens its store once and keeps the connection, not one open at every pass: where the data folder is on a Windows drive under WSL2, an open cost 6 ms of CPU, twice a second, and each pass read its pages again. A pass that fails, or a store that was deleted or replaced, still leads to a new open at the next pass.
- The live view no longer reads the events of every run that never ended to find the sessions that did: a run records that it was listed as running, so a pass costs the same however many such runs collect (fleet migration 0005).
- The events of a run that never got an end expire too: once its whole session has been quiet for as long as events are kept, and Claude Code does not list it as running, the run gets a summary that ends at its newest event, marked `guessed` there and in `GET /api/v1/lanes`. A hub goes by the age of the events alone. The live page draws such runs as before (fleet migration 0006, #139).

### Fixed
- The map is no longer empty after an upgrade from a version that did not keep which files agents used, although they worked all day: the collector reads the transcripts of the last 24 hours again, once, to fill `touches.db`.
- A map with nothing to draw says whether vigil knows of no file use at all, or only of files outside git repositories (`elsewhere` in `GET /api/v1/map`), where it said that no agent had used a file.
- CI's rehearsal of a release no longer fails now and then with `fatal: hardlink different from source`: a push left git's maintenance running in the repository that the next step cloned.

## [0.2.0] - 2026-12-21

### Added
- `waiting_on` on every session (`permission`, `question` or `reply`, else null): what a live session that has stopped waits for, read from the end of its transcript; the sessions page shows it as a label, lists the sessions that need you first and counts them in its summary line, and peers and the hub carry it.
- `vigil upgrade [--ref REF] [--dry-run] [--no-restart]`: upgrade vigil the way it was installed (`install.sh` venv, other venv, pipx; refuses a system package and names `emerge -u dev-util/vigil` on Gentoo), then restart the `vigil setup` service.
- `install.sh`: POSIX installer and upgrader (private venv, `~/.local/bin` link, `vigil-install.toml`, hands off to `vigil setup`), with `--ref`, `--yes`, `--no-setup`, `--dry-run`, `--uninstall` and `--purge`; shellcheck runs in CI.
- Live Gentoo ebuild `dev-util/vigil-9999` in `packaging/gentoo`, with a test that keeps its `RDEPEND` in step with `pyproject.toml`, and a CI syntax check.
- Design and plan for analysis in the browser: session and project analysis pages, a verdict on Review, and the hub's link to each machine.
- Design and plan for session and project analysis (`vigil analyze`) and the `session-retro` skill.
- Design for the install script, `vigil upgrade` and the live Gentoo ebuild.
- Package scaffold, TOML config loading with validation, `vigil` CLI skeleton and CI.
- systemd, OpenRC and XDG autostart service files in `contrib/`, with install, run and config documentation.
- Tolerant, incremental transcript parser (`vigil.transcript`) with sanitized real fixtures.
- SQLite index with numbered migrations, incremental transcript scanner, project grouping by git remote, and session queries (`vigil.index`, `vigil.projects`).
- Detect installed `claude` capabilities (`--bg`, `attach`, `agents --json`) and live sessions, with fixtures captured from Claude Code 2.1.312.
- Feature catalog (`vigil.catalog`): flags and subcommands parsed from the installed `claude --help`, stored per Claude Code version (migration 0002).
- Opt-in launch history from shell history (`vigil.history`): bash, zsh and fish history, `claude` invocations only, subcommand and flag names only.
- Resume launcher (`vigil.resume`, `vigil.terminal`): `claude --bg` with tmux fallback, terminal detection (config template, WSL Windows Terminal, `$TERMINAL`, known terminals), refusals for open sessions, missing folders and missing tools.
- CLI commands `vigil scan`, `ls`, `show` and `resume`, with `--json` output (`vigil.serialize.session_to_dict`) that the API reuses.
- Web service (`vigil serve`): JSON API under `/api/v1`, resume and metadata POST actions, a loopback `Host` and same-origin guard, and a transcript watcher that keeps the index current.
- Web pages: sessions list grouped by project with live search, session detail with last exchange, resume command, chain and label/note/pin/archive editing; htmx vendored, no external requests.
- Usage report (`vigil usage`, `GET /api/v1/usage`, `GET /api/v1/catalog`, `/usage` page): what you use inside sessions, how you launch `claude` (short flags counted as their long names), and which flags and subcommands of the installed version you have never tried.
- Remote access (v2): optional non-loopback bind (`server.bind`) behind a token (`server.token_file`, mode 0600), bearer auth for API clients, a `/login` page with a signed HttpOnly, SameSite=Strict session cookie for browsers, `server.allowed_hosts`, and no terminal for remote resume.
- Peers (v2): `[[peers]]` and `machine` in the config, a merged sessions list with a machine column, stale last-known sessions for offline peers (cached in the data dir), peer session pages, Resume forwarded to the owning peer (`POST /peers/{name}/sessions/{id}/resume`), and `GET /api/v1/peers`; httpx is now a runtime dependency.
- Sessions page: active projects open on top, quiet projects collapsed to one line, idle sessions folded, a status summary, and phone-first rows.
- Index each session's Remote Control link (`remote_url`) and whether a live session is busy.
- Join from a phone: Resume from another device opens the session's Remote Control link; Open button for live sessions with a link.
- Restart with Remote Control for background sessions without a link, after a confirm warning.
- One flag allow-list with value rules (`vigil.flags`), used by config and every launch.
- Session page: where the tokens went (per-turn tokens, cache hits, largest tool outputs, compactions).
- Session reviews: Claude reads a non-persisted fork of a session and suggests flags, project file changes and habits; stored per session; `vigil review`.
- Act on flag suggestions: resume or start a new session with them, or add them to `resume.default_flags`.
- Apply project file suggestions to `CLAUDE.md` and `.claude/settings.json` after a preview.
- Reviews and their actions work on peer sessions, run by the peer.
- `vigil setup`: picks and installs XDG autostart, a systemd user unit or an OpenRC user service (`--method`, `--dry-run`, `--yes`, `--no-start`), starts vigil and checks that it answers, and `--remove` undoes only what it wrote; the service templates now ship inside the package (`contrib/` keeps identical copies).
- `vigil doctor`: read-only checks (Python, `vigil` and `claude` on `PATH`, Claude home, index, config, display and terminal, port, autostart or service) with a fix for each problem; `--json`; exits 1 on a problem, and a broken config is reported as a problem instead of stopping it.
- `remote_urls` on every session: each Remote Control link its transcript recorded, oldest first.
- Scoped access tokens: `[[server.tokens]]` with scope `read`, `push` (bound to one machine) or `full`; the login cookie is now SameSite=Lax.
- `[server.access]`: verify Cloudflare Access assertions on proxied requests and map emails and service tokens to scopes.
- Hub mode (`mode = "hub"`): no index or `claude`; machines push their sessions to `PUT /ingest/{name}/sessions` with a `push` credential.
- Hub listing: `/api/v1/sessions` across machines with `stale`, `received_at`, `resume_url` and `machine_url`; `/api/v1/machines`; health `mode`; the hub's sessions and session pages.
- `[hub]`: `vigil serve` pushes this machine's sessions to a hub, with live state probed every `hub.live_interval` seconds.
- `deploy/alpine/`: install a hub on Alpine (OpenRC, standalone Python 3.14 via uv), and a README section on running a hub.
- Live sessions stand out on the sessions lists and session pages, local and hub: green "background · attachable" with a Copy attach button (`claude attach <job id>`), amber "in terminal", and a box on the session page saying how to get back in.
- Analysis core (`vigil.analysis`): turns, prompts, exchanges and tool calls read from a transcript, with handmade fixtures.
- Session analysis report: summary and detail, with subagents, hooks, permissions, compactions and pull request links; content-free by test.
- Analysis reports are cached per session in the index, keyed on the transcript's and subagent files' size and modification time.
- `vigil analyze ID|--last [--cwd PATH] [--exclude ID] [--full] [--json]` and `GET /api/v1/sessions/{id}/analysis`: what a session's transcript records, without its content.
- A peer's session can be analysed by that peer (`/peers/{name}/api/v1/sessions/{id}/analysis`); its answer is checked and cleaned before it is served.
- `vigil analyze --project KEY [--since WHEN] [--until WHEN]` and `GET /api/v1/analysis`: a project's sessions side by side, with totals that count forked and copied history once.
- `session-retro` skill for Claude Code (install by hand: `vigil analyze --print-skill`), which discusses a session or a project from `vigil analyze`.
- A session's analysis page in the browser (`/sessions/{id}/analysis`, and `/peers/{name}/sessions/{id}/analysis` for a peer's session, which now has 30 seconds to answer), linked from the session page and ending in the review block.
- Hub: each session links to its analysis page on the machine that ran it ("Analysis on laptop"), and the README explains serving a machine on the LAN, with Windows 11 WSL2 steps.
- A project's analysis page in the browser (`/projects/analysis?project=KEY&since=&until=`), linked from a session's analysis page: this machine's sessions of the project over a window, with totals, breakdowns, and one line per day.
- Review gives a verdict: "Ran efficiently" with a short why, or "Could go better" with ranked suggestions, from a prompt that now carries the session's analysis; shown on the session page, the analysis page, `vigil review` and through peers (migration 0008).
- Start a new session from a prompt another tool hands over: `GET /start` (a confirm page that starts nothing) and `POST /start` (its Start button, browser only), in the folder of an indexed session, with the prompt as one argument after `--` and never stored or logged; `GET /api/v1/machines` carries `machine_url`.
- `GET` and `HEAD /healthz`: the status and the running commit, without credentials (that exact path only), so a monitor can check a hub or a machine and see whether an upgrade took.
- `commit` in `GET /api/v1/health`: the commit vigil was installed from, looked up at startup; null when it is not known.
- `deploy/alpine/install.sh` records the commit of an unmodified git checkout in `/opt/vigil/COMMIT`, and removes an old one otherwise.
- A CI `audit` job that fails on any known advisory in vigil's runtime dependencies (`pip-audit`), run on every push and pull request, weekly, and by hand.
- Dependabot updates for the GitHub Actions, weekly and in one group, and a "Releasing" section in `CONTRIBUTING.md`.

### Changed
- Version 0.2.0, the first tagged release.
- CI pins every action to a commit, on Node 24 releases (`actions/checkout` 5 and `actions/setup-python` 6), with a read-only token and a time limit on each job.
- Install guide rewritten step by step: install without pipx (a virtual environment), checks after each step, which way to keep vigil running, upgrade, uninstall and troubleshooting; the service files also look for `claude` in `/opt/bin`.
- `tomlkit` is now a runtime dependency, and the first scan after upgrading re-reads every transcript once (migration 0004).
- `deploy/alpine/install.sh` restarts the hub when it is already running, so an upgrade no longer leaves the old code serving the new templates (every page failed with a 500).
- A mistyped command or choice now gets a suggestion (`vigil ugprade`: "maybe you meant 'upgrade'?").

### Fixed
- The map answers when an agent searched a folder whose path is a file in another worktree of the repository; it failed with an error (#158).
- A session started with a local command such as `/model` (or a `!` bash-mode command) is named after the first typed prompt, and command output is no longer taken for a prompt.
- Resume, Restart with Remote Control and the attach command shown pass `claude attach` and `claude stop` the 8-character job id they require, not the full session id they refuse (Resume's attach command had been wrong since v1).
- After `claude --bg`, vigil follows the session that actually started (its job id from the output, its full id from `claude agents --json`): a copy of a background session resumed with flags (the answer says so with `copy_of`), or a new session's own id, since `--bg` ignores `--session-id`.
- Reviews load no MCP servers (`--strict-mcp-config`); a project's `.mcp.json` servers had been started for each review.
- `vigil setup`, `vigil doctor` and `vigil upgrade` no longer take a closed port that does not answer (WSL2 mirrored networking drops the connection) for one in use by something else; the port is free when vigil can bind it.
- `vigil setup --method openrc` makes `~/.config/rc/runlevels/default` before `rc-update --user add`, which rejected the runlevel when no OpenRC user session had run yet (no `pam_openrc`, as under WSL).
- Under WSL, `vigil setup` puts the folder of Windows Terminal (`wt.exe`, found on PATH or in `%LOCALAPPDATA%\Microsoft\WindowsApps`) last on the service's PATH and passes `WSL_DISTRO_NAME`, so Resume opens a terminal; the service had no Windows folders on PATH and Resume started the session without one.
- Tests: three tests no longer depend on the day they run or on the checkout's path (two read fixed-date fixtures against today's date and began failing weeks later; one failed in a folder whose path contains `start`).
