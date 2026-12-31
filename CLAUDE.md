# CLAUDE.md

vigil: a local service, web UI and CLI that index, resume and report on Claude Code sessions.
Design: `docs/superpowers/specs/2026-11-15-vigil-design.md`. Plan: `docs/superpowers/plans/2026-11-15-vigil.md`.

## Verification gate

CI runs exactly this; run it before every commit:

    ruff check . && ruff format --check . && mypy && pytest

## Global Constraints

- `requires-python = ">=3.14"`; CI runs on Python 3.14 only.
- Distribution name `vigil-sessions`; import package `vigil`; console script `vigil`. src layout (`src/vigil/`).
- License MIT.
- Linux only. WSL2 counts as Linux.
- vigil never writes, renames or deletes anything under the Claude home (`~/.claude` or the configured `claude_home`), or under the home of any other agent harness it reads. Tests assert this with a read-only fixture tree.
- vigil may write only `CLAUDE.md` and `.claude/settings.json` in a project folder, only on a confirmed Apply, and its own config file (`resume.default_flags`, only on "Always use").
- No code or concepts specific to any private tool; other tools integrate through the public API.
- Binds to `127.0.0.1` unless remote access is configured (`server.token_file`, `[[server.tokens]]` or `[server.access]`).
- Resume may only run `claude` (or `tmux` in fallback) against a session ID present in the index. vigil may also start a new session, only in the cwd of an indexed session; a new session may carry one prompt, only from the confirm page (`GET /start`, `vigil.web.start_pages`) after a confirmed POST (`POST /start`): the prompt is one argv element after `--`, never passed through a shell, never stored or logged, at most 4000 characters, with no control characters but newline and tab, and not starting with `-` (`vigil.resume.check_prompt`). The only extra flags are those in `resume.default_flags`, and every flag vigil adds to a `claude` command line (config, launcher, review suggestions) goes through `vigil.flags`: `--remote-control`, `--name`, `--model`, `--effort`, `--permission-mode` (never `bypassPermissions`), `--agent`, `--worktree`, `--chrome`, `--no-chrome`, `--ide`, `--verbose`, `--brief`, each with a value rule; nothing else is allowed.
- vigil may run `claude stop <job id>` only for Restart with Remote Control, after the author confirms. `claude attach` and `claude stop` take the 8-character job id (`vigil.resume.short_id`), never a full session ID; the session ID is validated first.
- `vigil delegate` may run a registered harness adapter's binary (`vigil.config.WORKERS`: Antigravity CLI), only from the command line, only with `[delegate] enabled = true`, only for a repository and harness in `[[delegate.allow]]`, and only in the sandbox (`vigil.delegate.sandbox.worker_command`): where that does not start, no worker does. It is refused inside a worker and on a hub, which never imports what starts one, and no HTTP route starts, answers, takes, or discards a delegation. What the policy does not cover is refused or waits for `vigil delegate answer`, which needs a terminal.
- For a delegation, vigil may create and delete refs under `refs/vigil/` in an allow-listed repository, and, on `vigil delegate take`, create the one branch `delegate/<id>`, with the objects these need. It never touches the working tree, the index, or the configuration of that repository, and never merges, pushes, or checks out.
- A delegation's task, title, log, requests, and result are stored only in its folder in vigil's data directory, mode 0600, and are pruned with its workspace. Of these only the task's SHA-256 leaves the machine, in one event (`handoff.changed`, `vigil.handoff.task_sha256`), and it is in no audit row.
- vigil adds `--remote-control` to every session it starts.
- Indexed transcript text is truncated to 500 characters per field; full transcripts are read from disk on demand and never copied elsewhere.
- Shell history: opt-in (`usage.shell_history`, default `false`); keep only `claude` invocations; store subcommand and flag names and a timestamp only, never values or prompts.
- No hardcoded list of Claude Code features; the catalog comes from the installed binary's `--help`.
- Default port `7787`, configurable.
- Config at `$XDG_CONFIG_HOME/vigil/config.toml`; data at `$XDG_DATA_HOME/vigil/index.db`.
- Verification gate (CI runs exactly this): `ruff check . && ruff format --check . && mypy && pytest`.
- Tests never launch a real Claude session or a real terminal; they put fake `claude`, `tmux`, terminal and `wt.exe` executables on `PATH` that record their argv and cwd.
- Every PR updates `CHANGELOG.md` under `[Unreleased]` (one line per change).
- Session reviews run only `claude -p --resume <id> --fork-session --no-session-persistence --tools "" --strict-mcp-config --output-format json --json-schema <schema> --max-budget-usd <budget> [--model <model>] <prompt>` (`vigil.review.runner.review_argv`), in the session's folder, against a session ID present in the index; the fork is never persisted and has no tools, and no MCP server loads (not even a project's `.mcp.json`). The review command line is exactly the one in the spec plus `--model`; changing its flags needs the author's approval. Review suggestions are untrusted: every text field is cut to 500 characters, and they act only through the allow-lists.
- Peers forward Resume, Restart with Remote Control, Review and every suggestion action, and apply the same checks as for a local request.
- `GET` and `HEAD /healthz` (that exact path) is the only page or API route that answers without credentials, apart from login, logout and static files (`vigil.web.security`). Its body holds the status and the commit only: no version, mode, names, counts or paths.
- Hub mode (`mode = "hub"`) must start and serve without `claude` or a Claude home, and never runs `claude`.
- Ingest (`/ingest/*`) accepts only `push` credentials, each bound to one machine name.
- Analysis (`vigil.analysis`) reports names, ids, counts, sizes, timings, line numbers and validated GitHub pull request links only, never transcript content; every string goes through its cleaner. Its cache holds the same and nothing more.
- vigil ships the `session-retro` skill as package data and prints it on request; it never installs it. Analysis is local and peer-forwarded; a hub neither computes nor stores it.
- A hub never runs any agent binary, and has no route that starts, answers, or messages an agent.
- Ingest also accepts `POST /ingest/{name}/events`, a batch of fleet events, under the same `push` rule. The hub drops an event that fails the allow-list or the shape rules and stores the rest of the batch; it refuses a batch only for a malformed envelope, an event that names another machine, or a machine whose stored events have reached `hub_mode.max_events_mb`.
- Ingest also accepts `POST /ingest/{name}/map`, the map data of the repositories a machine shares (ADR 0019), under the same `push` rule. `vigil.maps.wire` takes a message of exactly its shape or none of it. The hub keeps it in `maps.db` alone, for 24 hours by its own clock, and nothing under `vigil.maps` runs git or loads `vigil.touches`.
- Fleet events (`vigil.fleet`) carry names, ids, counts, kinds, and times only: attribute keys come from one allow-list (`vigil.fleet.events.ATTRS`), and for anything else the machine drops the attribute, and the hub drops the event.
- The fleet collector and the event sender run only with `[fleet] enabled = true`, and never on a hub. With it off, a local vigil starts neither, and creates `fleet.db` only when an audited action is recorded.
- Which files an agent used (touches, `vigil.touches`) is never an event (`docs/adr/0018-touches-stay-local.md`): paths and line numbers only, in `touches.db` on the dev machine, for 24 hours. Nothing that sends (`vigil.fleet.outbox`, `vigil.push`) and nothing a hub runs imports what reads it, and a hub never creates it. One module sends any, `vigil.touches.share`: the map of the repositories listed one by one in `[hub] maps`, none by default (`docs/adr/0019-listed-repositories-on-the-hub.md`). It sends only paths that git lists there and that the scrubber leaves as they are, runs git in no other repository, and says nothing of any.
- What knows a harness's files and command line is under `vigil.harness.<name>`, behind the protocol `vigil.harness.Harness`. The scanner, the collector, and the watcher get an adapter from `vigil.harness.adapters` and name no adapter's module; `tests/test_harness_contract.py` lists the modules that may, and holds the tests every adapter must pass.
- Antigravity CLI (`vigil.harness.antigravity`): the sessions its owner runs are observed only, with no action and no analysis. Its launcher (`vigil.harness.antigravity.launch`) is for `vigil delegate run` alone. Its databases are never opened in place, not even to read. Only with `harness.antigravity.read_summaries` (default `false`) are the bytes of `conversation_summaries.db` and its `-wal` file read into memory (`vigil.harness.antigravity.summaries`), and only the conversation id and the waiting flag are asked of that copy: never a text column, and nothing of it is written anywhere. A lock file there means nothing unless `/proc/locks` shows it held.
- Fleet events are deleted only by retention (`vigil.fleet.retention`), and only when their run has ended, or has no end and is over by the rule of `_quiet` there (its rollup is then marked as guessed, and no end is recorded), its rollup holds what they add, and, on a machine that sends to a hub, the hub has acknowledged them. Retention takes the time from a clock that is passed in, and never changes a cursor's `seq`.
- Every control action (Resume, Restart with Remote Control, Start, Review, Apply, and Always use; on the web and from the command line), and every step of a delegation, with the hash of `[delegate]` as its policy, writes a row to the hash-chained audit log (`vigil.fleet.audit`, table `audit` in `fleet.db`) before it has any effect, and is refused when the row cannot be written. A row holds ids, a project's name, and the actor (a token's name, `loopback`, `login`, `cli`, or the Access identity): never a credential, and nothing about a prompt, not its hash or its length. A hub writes no row of its own.
- An `observe` credential may only GET and HEAD, by one rule in `vigil.web.security.authorize` that does not look at the path, and has no ingest route.
- The live page (`GET /live`) is served under the strict content security policy `vigil.web.fleet.LIVE_CSP`, with no inline script or style.
- `vigil doctor` only reads. `vigil doctor --repair` (`vigil.index.health.repair`) may write only in vigil's own data folder, and only to a database of `vigil.paths` that `PRAGMA integrity_check` finds damaged: a backup beside it, never over a file that exists, and then its indexes (`REINDEX`), kept only when the check then finds nothing. It does so only after the author confirms (or `--yes`), and only while no vigil answers on the configured port and no other program has the file open. It deletes no row, moves or recreates no file, never opens a database of another harness, and is not a control action of the audit log.

## Append points

Add one entry per line; do not rewrite what is there.

- `COMMANDS` in `src/vigil/cli.py`: register a CLI command by appending one line.
- `tests/conftest.py`: add fixtures at the end.
- `CHANGELOG.md`, under `[Unreleased]`: one line per change.
- `src/vigil/index/migrations/`: add a new numbered migration file; never edit an applied one.
- The router list in `src/vigil/web/app.py`: include a new router by appending one line.

## Workflow

- PRs: `Closes #N`, one PR per issue.
- Conventional commit messages.
- The repository is public: no real user names, home paths, hostnames, emails, tokens or real
  session content in any committed file, fixtures included. Use placeholders.
