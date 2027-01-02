# vigil

vigil is a local service, web UI and CLI for Claude Code. It indexes every Claude Code session on
a Linux machine, lets you resume one with a click in the right folder, and shows your Claude Code
usage against what the installed version offers. `claude agents` shows live sessions only; vigil
adds history, resume across projects and usage.

## Install

Setting vigil up takes about five minutes. You install it, check that it can read your sessions,
then let `vigil setup` keep it running. Every step below runs as your own user, with no `sudo`.

### What you need

- **Linux.** WSL2 counts.
- **Python 3.14 or newer.** Check with `python3.14 --version`. If it's missing, install it from
  your distribution; on Gentoo that's `emerge --ask dev-lang/python:3.14`. Your system's default
  `python3` can stay as it is.
- **git**, because vigil is installed straight from GitHub until the first release reaches PyPI.
- **Claude Code** (`claude`) on your `PATH`, so that sessions can be resumed. Indexing and
  browsing work without it.

### Step 1: install vigil

**Recommended: the install script.** It needs Python 3.14 or newer and git, runs as your own user
(it refuses to run as root and never uses `sudo`), and ends with a `vigil` command in
`~/.local/bin`, in its own private Python environment (`~/.local/share/vigil-venv`), so nothing it
installs touches your system Python. It never edits your shell files; if `~/.local/bin` is not on
your `PATH` it prints the line to add and which file it goes in.

    curl -fsSL https://raw.githubusercontent.com/SDNick484/vigil/main/install.sh | sh

If you would rather read it first, download it, read it, then run it:

    curl -fsSLO https://raw.githubusercontent.com/SDNick484/vigil/main/install.sh
    less install.sh
    sh install.sh

On a first install the script then offers to run `vigil setup` ([Step 3](#step-3-vigil-setup)),
which asks before it changes anything. Run the script again at any time to upgrade: it installs
the newest version of the same ref and restarts vigil if it is running (a systemd or OpenRC user
service is not restarted for you; the script prints the command).

- `--ref REF` installs a branch, tag or commit instead of `main`; a later run without `--ref`
  keeps the one you chose.
- `--yes` does not ask before going ahead; `--no-setup` skips `vigil setup`.
- `--dry-run` prints every action and changes nothing.
- `--uninstall` runs `vigil setup --remove`, then removes the environment and the link;
  `--purge` also removes vigil's own data and config (`~/.local/share/vigil`, `~/.config/vigil`).
  It never touches `~/.claude`.
- It refuses, and says why, if a `vigil` outside `~/.local/bin` is on your `PATH` or pipx already
  has `vigil-sessions`: upgrade or remove that install with the tool that made it.

If you use the script, skip to [Step 2](#step-2-check-that-it-works). The two manual ways below do
the same job by hand. Pick **one** of them.

**Manual, with pipx**, if your distribution has it:

    pipx install --python python3.14 git+https://github.com/SDNick484/vigil

**Manual, without pipx**, using a plain virtual environment. This is the way to go on Gentoo and
anywhere else pipx isn't packaged:

    python3.14 -m venv ~/.local/share/vigil-venv
    ~/.local/share/vigil-venv/bin/pip install git+https://github.com/SDNick484/vigil
    mkdir -p ~/.local/bin
    ln -sfn ~/.local/share/vigil-venv/bin/vigil ~/.local/bin/vigil

Don't use `pip install --user` or `sudo pip install` instead. Most distributions block both to
protect the system Python, and the virtual environment above does the same job safely.

The package is called `vigil-sessions` (that's what pip and pipx list); the command is `vigil`.

### Step 2: check that it works

    vigil --version

This prints something like `vigil-sessions 0.3.0`. If you get `vigil: command not found`,
`~/.local/bin` isn't on your `PATH` yet: add `export PATH="$HOME/.local/bin:$PATH"` to
`~/.bashrc` (or your shell's equivalent) and open a new terminal.

Then let vigil read your sessions. It only ever reads `~/.claude` and never changes anything
there:

    vigil scan
    vigil ls

`vigil scan` reports something like `Scanned 53 transcripts: 53 read, 53 sessions updated,
0 errors.` and `vigil ls` lists your most recent sessions with their project, branch and short id.
The first scan of a large history can take a few seconds; after that, only new lines are read.

### Step 3: `vigil setup`

    vigil setup

This is the recommended way to keep vigil running. It looks at your machine and recommends one
method: XDG autostart when it finds a desktop session, otherwise a systemd user unit, otherwise an
OpenRC user service (OpenRC 0.60 or newer). It then shows what it will write and where, and asks
before it does anything. Say yes and it writes the file with the full path to `vigil` (and, for the
services, a `PATH` that includes the folder `claude` is in), starts vigil, and prints the address
once vigil answers, usually <http://127.0.0.1:7787/>.

- `vigil setup --dry-run` only prints what it would do. `--yes` skips the question.
  `--method autostart|systemd|openrc` picks the method yourself. `--no-start` installs without
  starting vigil now.
- For the services, setup never starts one beside a vigil that the service did not start (see
  [Upgrade](#upgrade)).
- If a different file is already there, setup shows the difference and asks before replacing it,
  even with `--yes`. The one exception is a file setup wrote itself (it carries a line saying so),
  which `--yes` replaces after showing the difference.
- `vigil setup --remove` stops vigil and removes what setup installed, and only that: a file
  without setup's line, such as one you copied from `contrib/`, is left alone.
- setup refuses to run as root, never uses `sudo`, writes only under `~/.config/autostart`,
  `~/.config/systemd/user` and `~/.config/rc`, and never edits your shell files. If `~/.local/bin`
  is not on your `PATH`, it tells you which line to add and where.

If you would rather do it by hand, or setup finds no method it can use, follow [Run](#run) below.
If anything does not work, `vigil doctor` explains what is wrong (see
[Troubleshooting](#troubleshooting)).

### Step 4: try the web UI

If you ran `vigil setup`, vigil is already running: open <http://127.0.0.1:7787>. Otherwise start
it for now with:

    vigil serve

You should see your sessions grouped by project, with a search box and a **Resume** button on
each row. The summary line above them counts the sessions that need you (stopped at a permission
prompt or a question; shown only when there are any), then the running, background, and idle ones (and
the unknown ones, when there are any: vigil could not ask `claude` which sessions are live);
those sessions, and their projects, come first, and a live session that has stopped says what it
waits for: "needs permission", "asked a question" or "waiting for your reply". Press `Ctrl-C` in the terminal to stop `vigil serve`. vigil only listens on
`127.0.0.1`, so other machines can't reach it (see [Remote access](#remote-access) if you want
them to).

**Resume** and **Restart with Remote Control** first find out whether the session is running, so
that it is never started twice. They ask `claude agents --json`; when that fails, they read Claude
Code's registry of running processes (`~/.claude/sessions/`). When neither answers (or the registry
cannot be read whole), nothing is started: vigil says it could not tell, and goes on only if you
choose **Resume anyway** or **Restart anyway**. A restart then still runs `claude stop`, and starts
the session again only if that succeeds. `vigil resume` asks `Resume anyway? [y/N]` at a terminal
and refuses without one; `--print` prints the commands with a warning. A new session (**Start**)
has nothing to look up, so it never asks. A session on a [peer](#peers) is checked by the peer,
which needs a version that asks: an older one goes on as if the session were not running.

### Gentoo

On Gentoo, install vigil with `emerge` instead of the steps above. An ebuild for the latest release
and a live one (`dev-util/vigil-9999`) are in [`packaging/gentoo`](packaging/gentoo/README.md),
which also says how to add the overlay that carries them. Then run `vigil setup` as your own user.

## Run

`vigil setup` ([Step 3](#step-3-vigil-setup)) does everything in this section for you. To do it by
hand instead, start vigil with your desktop or as a user service. All three options below run
`vigil serve` as you, from `~/.local/bin/vigil`. The files are in `contrib/`; the copies `vigil
setup` fills in are in the package, and a test keeps the two identical.

| You use | Choose | Resume opens a terminal window? |
| --- | --- | --- |
| A graphical desktop (MATE, GNOME, KDE, Xfce, …) | **XDG autostart** (recommended) | Yes |
| systemd, and want it running without logging in | systemd user service | Usually not: shows the command to paste |
| OpenRC 0.60 or newer, and want it running without logging in | OpenRC user service | No: shows the command to paste |

Resume opens a terminal window only when vigil can see your display. Autostart runs inside your
desktop session, so it can. A user service starts outside it and normally can't, so Resume starts
the session in the background and shows you the `claude attach …` command to run yourself.

### XDG autostart (desktop sessions)

From a clone of this repository (`git clone https://github.com/SDNick484/vigil`), run:

    mkdir -p ~/.config/autostart
    sed "s|^Exec=vigil serve|Exec=$HOME/.local/bin/vigil serve|" \
        contrib/xdg/vigil.desktop > ~/.config/autostart/vigil.desktop

The `sed` writes the full path to `vigil` into the entry. Desktop sessions often don't have
`~/.local/bin` on their `PATH`, because it's usually added in `~/.bashrc`, which they don't read.

vigil now starts each time you log in. To start it right away without logging out:

    setsid -f ~/.local/bin/vigil serve >/dev/null 2>&1

To stop it, run `pkill -f "vigil serve"`. To turn autostart off, delete
`~/.config/autostart/vigil.desktop`.

### systemd user service

    mkdir -p ~/.config/systemd/user
    cp contrib/systemd/vigil.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now vigil.service

Check it with `systemctl --user status vigil`, and read its log with `journalctl --user -u vigil`.

### OpenRC user service

    mkdir -p ~/.config/rc/init.d
    install -m 755 contrib/openrc/vigil ~/.config/rc/init.d/vigil
    rc-service --user vigil start
    rc-update --user add vigil default

Set `vigil_bin` or `vigil_args` in `~/.config/rc/conf.d/vigil` to change the binary or pass flags.

Both service files look for `claude` (and `tmux`, if you use the tmux launcher) in
`~/.local/bin`, `/usr/local/bin`, `/usr/bin`, `/bin` and `/opt/bin`, where Gentoo installs
Claude Code. If `claude` is somewhere else (`command -v claude` tells you where), add its folder
to the `PATH` line in the file.

## Upgrade

    vigil upgrade

It works out how vigil was installed and upgrades it that way, then restarts it if `vigil setup`
installed a service or autostart entry for it. It prints the version before and after.

- **`install.sh` or another virtual environment:** pip upgrades vigil in that environment, from the
  ref `install.sh` recorded (`--ref REF` chooses another; the default is `main`).
- **pipx:** `pipx install --force` from the same ref.
- **A package manager (for example `emerge`):** `vigil upgrade` refuses and names the command to
  use, such as `emerge -u dev-util/vigil` on Gentoo.

`vigil upgrade --dry-run` shows what it would run and changes nothing; `--no-restart` upgrades
without restarting. If vigil is not running as a service, there is nothing for it to restart.

With a systemd or OpenRC service and a vigil answering on the port, `vigil upgrade` stops the
service first and starts it only if the port then falls silent. A vigil that still answers was not
started by the service (for example a `vigil serve` you ran by hand), so nothing is started beside
it: the new version is installed, the exit status is 1, and the two commands to run are printed, one
to stop that vigil and one to start the service. `vigil setup` follows the same rule.

To do it by hand, fetch the latest version the same way you installed it, then restart vigil.

- **pipx:** `pipx install --force --python python3.14 git+https://github.com/SDNick484/vigil`
- **Virtual environment:**
  `~/.local/share/vigil-venv/bin/pip install --upgrade --force-reinstall git+https://github.com/SDNick484/vigil`

To restart:
- **Autostart:** `pkill -f "vigil serve"`, then start it again with the `setsid` line above.
- **systemd:** `systemctl --user restart vigil`.
- **OpenRC:** `rc-service --user vigil restart`.

The index and your labels, notes and pins are kept.

**Upgrading from a version without Remote Control links:** the first scan afterwards (which
`vigil serve` runs when it starts) reads every transcript again from the start, once, to find
each session's link. On a large history that scan takes longer than usual; nothing is lost. This
version also needs `tomlkit`, which the commands above install along with it.

## Uninstall

1. Run `vigil setup --remove`. It stops vigil and removes the autostart entry or service file that
   `vigil setup` installed. If you installed one by hand, stop vigil (see **To restart** under
   [Upgrade](#upgrade)) and remove that file yourself.
2. Remove the program:
   - **pipx:** `pipx uninstall vigil-sessions`
   - **Virtual environment:** `rm -r ~/.local/share/vigil-venv ~/.local/bin/vigil`
3. If you want, remove its data and settings: `rm -r ~/.local/share/vigil ~/.config/vigil`.

Your Claude Code sessions in `~/.claude` are untouched: vigil never writes there.

## Troubleshooting

Start with `vigil doctor`. It checks, without changing anything (only `--repair` does), your Python version, where
`vigil` and `claude` are and whether their folders are on `PATH`, that vigil can read the Claude
home and write its index, how the service notices changed transcripts, that the config loads, whether a display and a terminal for Resume are
available, whether the port is free or already answered by vigil, and whether an autostart entry
or user service is installed and points at a file that exists. With a fleet store, it also checks
[its size](#what-is-kept-and-for-how-long) and what waits to be sent. It starts the
[sandbox of a delegated worker](#containment-of-a-delegated-worker) for a moment to see whether it
works here; that it does not is only a warning while delegation is off. It has SQLite check each of
vigil's own databases for damage, which takes about a second for 100 MB. It prints one line per check
(`ok`, `warning` or `PROBLEM`), says how to fix each problem, and exits 1 if there is one;
`vigil doctor --json` prints the same as data. The list below covers the same ground by hand.

- **`vigil: command not found`.** `~/.local/bin` isn't on your `PATH`; see
  [Step 2](#step-2-check-that-it-works).
- **Resume says `claude` is not on PATH.** The service can't see Claude Code. Find it with
  `command -v claude`, then add that folder to the service file's `PATH` line (Gentoo's
  `/opt/bin` is already there), or use XDG autostart, which inherits your login `PATH`.
- **Resume shows a command but no window opens.** vigil can't see your display, which is normal
  for a user service. Run the command it shows, or switch to XDG autostart. To choose the
  terminal yourself, set `resume.terminal_command` (see [Configuration](#configuration)).
- **`address already in use` from `vigil serve`.** vigil (or something else) is already using port
  7787. Run `pkill -f "vigil serve"` to stop vigil, or set `port` in the config file.
- **The log says `a store is damaged`, or `vigil doctor` says that a database is.** A crash or a full
  disk can leave an index that no longer matches its table. Stop vigil, then run
  `vigil doctor --repair`. It asks first (`--yes` skips the question), copies each damaged file to
  a new one beside it, named after the file and the time (`fleet.db.20260102T030405Z.bak`, and
  `...bak-wal` if a crash left a log), has SQLite build the indexes again, and checks the file once
  more. It changes nothing while a vigil answers on the configured port, while another program has
  the file open, or when it cannot make the backup. It deletes no row. When that does not help, it
  says so, exits 1, and leaves the file as it was. vigil never deletes a backup, which holds all
  that the file held, file names in `touches.db` and `maps.db` included: delete it once all is well.
- **A session is listed under the wrong name after an upgrade.** Names are worked out when a
  transcript is read, and old entries keep the name they were given. To rebuild the index, stop
  vigil, run `rm ~/.local/share/vigil/index.db` and then `vigil scan`. This also clears labels,
  notes and pins.

## Configuration

vigil reads `$XDG_CONFIG_HOME/vigil/config.toml` (`~/.config/vigil/config.toml` when
`XDG_CONFIG_HOME` is unset). The file is optional and so is every key. An unknown key, a wrong
type or a disallowed value stops vigil with an error that names it. The index is kept in
`$XDG_DATA_HOME/vigil/index.db` (`~/.local/share/vigil/index.db` by default).

| Key | Default | Meaning |
| --- | --- | --- |
| `claude_home` | `"~/.claude"` | Claude Code's data folder. vigil only reads it and never writes there. |
| `port` | `7787` | Port for `vigil serve`, 1 to 65535. |
| `resume.default_flags` | `[]` | Flags added to every resume (vigil always adds `--remote-control` itself). Only `--remote-control`, `--name`, `--model`, `--effort`, `--permission-mode` (not `bypassPermissions`), `--agent`, `--worktree`, `--chrome`, `--no-chrome`, `--ide`, `--verbose` and `--brief` are allowed, each with a value its rule accepts, e.g. `["--model", "opus"]`. |
| `resume.terminal_command` | unset | Command template that opens a terminal. Must contain `{attach}`, e.g. `"mate-terminal -- {attach}"`. Unset means `$TERMINAL`, then a list of known terminals. |
| `resume.launcher` | `"auto"` | `"auto"` uses `claude --bg` when the installed `claude` supports it and falls back to tmux; `"bg"` and `"tmux"` force one. |
| `resume.remote_link_timeout` | `30` | Seconds, 1 to 300, to wait for a session's Remote Control link after Resume starts it for a request from another device. |
| `usage.shell_history` | `false` | Read your shell history to see how you launch `claude`. Off unless you turn it on. |
| `usage.history_files` | `[]` | History files to read. Empty means the default bash, zsh and fish locations. A leading `~` is expanded. |
| `usage.claude_aliases` | `[]` | Extra command names to count as `claude`, e.g. `["cl"]`. |
| `review.max_budget_usd` | `3.0` | Most a [session review](#session-reviews) may spend, in USD, 0.05 to 50 (`claude --max-budget-usd`). Claude Code checks it after each turn, so a review can go a little over. A review typically costs about $0.20 to $1 with Sonnet; Claude Code's own system prompt is most of that. |
| `review.model` | `"sonnet"` | Model for session reviews (`claude --model`); `""` uses Claude Code's default. Same rule as `--model` in `resume.default_flags`. |
| `server.bind` | `"127.0.0.1"` | IP address `vigil serve` listens on (`--host` overrides it). Any other address needs remote access (`server.token_file` or `server.tokens`); see [Remote access](#remote-access). |
| `server.token_file` | unset | File holding the access token, which turns remote access on. Must be an absolute path (a leading `~` is expanded) to a file you own with mode 0600 (0400 is fine too). |
| `server.allowed_hosts` | `[]` | Extra host names remote clients may reach vigil by (the `Host` header, without port; IPv6 in brackets), e.g. a Tailscale name. Needs remote access (`server.token_file` or `server.tokens`). |
| `server.tokens` | `[]` | More access tokens, each with a scope, as `[[server.tokens]]` tables; any of them turns remote access on. See Scopes under [Remote access](#remote-access). |
| `server.tokens[].file` | required | File holding the token. Same rules as `server.token_file`. |
| `server.tokens[].scope` | required | What the token may do: `"read"`, `"observe"`, `"push"`, or `"full"`. |
| `server.tokens[].machine` | unset | The one machine a `"push"` token may push for (required for `"push"`, not allowed otherwise): 1 to 63 letters, digits, `-` and `_`. |
| `server.tokens[].name` | unset | What the [audit log](#audit-log) calls whoever used the token: 1 to 63 letters, digits, `-`, and `_`, different for each token, and not `loopback`, `login`, `cli`, or `unknown`. Without it, the token's place in the config, such as `server.tokens[1]`. |
| `server.loopback_actions` | `"open"` | `"login"` makes everything but reading need a login or a `full` token from this machine too; see [A login on this machine](#a-login-on-this-machine). Does not turn remote access on. Not allowed with `mode = "hub"`. |
| `server.access` | unset | Cloudflare Access verification, as a `[server.access]` table; it turns remote access on, and then every proxied request needs a valid Access assertion. See Behind Cloudflare Access under [Remote access](#remote-access). |
| `server.access.team_domain` | required | Your team's domain, `<team>.cloudflareaccess.com` (no scheme or path). The signing keys come from `https://<team_domain>/cdn-cgi/access/certs`. |
| `server.access.aud` | required | The Access application's audience (AUD) tag, or a list of tags; an assertion must name one of them. |
| `server.access.emails` | `[]` | User emails (any case) that get `full` access when signed in through Access. |
| `server.access.service_tokens` | `[]` | Access service tokens, as `[[server.access.service_tokens]]` tables. |
| `server.access.service_tokens[].client_id` | required | The service token's client ID (`<id>.access`). Each may be listed once. |
| `server.access.service_tokens[].scope` | required | What the service token may do: `"read"`, `"observe"`, `"push"`, or `"full"`. |
| `server.access.service_tokens[].machine` | unset | As `server.tokens[].machine`: required for `"push"`, not allowed otherwise. |
| `machine` | host name | What the machine column calls this machine when [peers](#peers) are listed. 1 to 63 printable characters. With `[hub]` it is required and is the name this machine pushes as: 1 to 63 letters, digits, `-` and `_`. |
| `peers` | `[]` | Other machines' vigil services whose sessions this one lists, as `[[peers]]` tables; see [Peers](#peers). |
| `peers[].name` | required | The peer's name in the machine column and in URLs: 1 to 63 letters, digits, `-` and `_`. Unique, and not the same as `machine`. |
| `peers[].url` | required | The peer's vigil, `http(s)://host[:port]` with no path, e.g. `"http://desktop.example-tailnet.ts.net:7787"`. |
| `peers[].token_file` | required | File holding that peer's access token (its own `server.token_file` token). Same rules: an absolute path (a leading `~` is expanded) to a file you own with mode 0600 or 0400. |
| `mode` | `"local"` | `"hub"` makes this vigil a hub: it indexes nothing, never runs `claude`, needs no Claude home, and keeps the sessions the machines in `machines` push to it (`PUT /ingest/{name}/sessions`, see [API](#api)). Not allowed together with `peers`. |
| `hub_mode.public_url` | unset | Only with `mode = "hub"`: the hub's public address, `https://host[:port]` with no path, e.g. `"https://hub.example.com"`; used to build links to the hub's pages. |
| `hub_mode.stale_after` | `180` | Only with `mode = "hub"`: seconds, 30 to 3600, after which a machine that has neither pushed nor sent a heartbeat is shown as stale. |
| `hub_mode.max_events_mb` | `100` | Only with `mode = "hub"`: megabytes, 1 to 10000, that the stored [live view](#live-view-experimental) events of one machine may take. More are refused (507) until old ones expire; the machine keeps them and sends them later. |
| `machines` | `[]` | Only with `mode = "hub"`: the machines allowed to push to this hub, as `[[machines]]` tables. A push for any other name is refused. |
| `machines[].name` | required | The name the machine pushes as: 1 to 63 letters, digits, `-` and `_`, unique. A `push` token for it names the same machine. |
| `machines[].url` | unset | The machine's own vigil, `http(s)://host[:port]` with no path, e.g. `"http://laptop.example-tailnet.ts.net:7787"`; used for links only, the hub never connects to it. |
| `hub` | unset | A hub to push this machine's sessions to, as a `[hub]` table: `vigil serve` sends them when they change (at most every 5 seconds) and a heartbeat every minute. Needs `machine`; not allowed with `mode = "hub"`. |
| `hub.url` | required | The hub, `http(s)://host[:port]` with no path, e.g. `"https://hub.example.com"`. Credentials are sent there and nowhere else; redirects are not followed. |
| `hub.token_file` | unset | File holding the hub's `push` token for this machine, sent as `Authorization: Bearer` (a hub reached directly). Same rules as `server.token_file`. Give this or the Access pair below, not both. |
| `hub.access_client_id` | unset | A Cloudflare Access service token's client ID, sent as `CF-Access-Client-Id` (a hub behind Access). Needs `hub.access_secret_file`. |
| `hub.access_secret_file` | unset | File holding that service token's secret, sent as `CF-Access-Client-Secret`. Same rules as `server.token_file`. |
| `hub.live_interval` | `900` | Seconds, 60 to 3600, between the push loop's own checks of which sessions are live (`claude agents --json`); a check made for a page in between is used too. |
| `hub.share` | `"snippets"` | How much session text is pushed: `"snippets"` (titles, prompt and reply snippets, and notes), `"titles"`, or `"none"`. See [What the hub holds](#what-the-hub-holds). |
| `hub.maps` | `[]` | The repositories whose [map](#map) is sent to the hub, with their file names: at most 20 folders, each the top folder of one repository, such as `["~/src/example-app"]`. No wildcards. See [The map on the hub](#the-map-on-the-hub). |
| `harness.antigravity.home` | `~/.gemini/antigravity-cli` | The folder of [Antigravity CLI](#antigravity-cli), which vigil only observes. Nothing happens while it holds no sessions. |
| `harness.antigravity.read_summaries` | `false` | Read a copy, in memory, of Antigravity's summaries database, for the flag that says that a session [waits for you](#antigravity-cli). The database also holds titles and message text, which vigil does not ask for. |
| `delegate.enabled` | `false` | Let a Claude Code session [hand tasks to a worker](#handing-a-task-to-a-worker). `true` needs `server.loopback_actions = "login"`, or vigil does not start. Nothing of `[delegate]` is allowed with `mode = "hub"`. |
| `delegate.max_concurrent` | `2` | How many workers may run at once, 1 to 10. |
| `delegate.max_minutes` | `30` | How long a worker may take, 1 to 240. The time that a request waits for you does not count. |
| `delegate.approval_timeout_minutes` | `15` | How long a request waits for you before it is denied, 1 to 240. |
| `delegate.allow` | `[]` | The repositories that may be worked on, as `[[delegate.allow]]` tables. No others are. |
| `delegate.allow[].repo` | required | The top folder of the repository, an absolute path (a leading `~` is expanded). No wildcards, and each once. |
| `delegate.allow[].harnesses` | required | Who may work on it. Only `"antigravity"` can be a worker. |
| `delegate.allow[].commands` | `[]` | The commands a worker may run without asking you, each as its first words: `"git status"` covers `git status --short`. Plain words only. |
| `fleet.enabled` | `false` | Collect content-free events about this machine's agents for the [live view](#live-view-experimental), and send them to the hub when `[hub]` is set. A hub collects nothing itself and ignores it. |

Example:

    port = 7787

    [resume]
    default_flags = ["--remote-control"]
    terminal_command = "mate-terminal -- {attach}"

    [usage]
    shell_history = true
    claude_aliases = ["cl"]

### Shell history

The usage report can show which `claude` flags and subcommands you launch with, but only if you
opt in with `usage.shell_history = true` as above. vigil then reads your bash, zsh (plain and
extended format) and fish history, keeps only lines that run `claude` (directly, by path, through
`env`, or through an alias listed in `usage.claude_aliases`) and stores the subcommand and flag
names with a timestamp. Flag values and prompt text are never stored, and every other line is
discarded as it is read. To read history from somewhere else, list the files in
`usage.history_files`.

## API

`vigil serve` also serves a JSON API. It is the integration point for other tools: read sessions
from it rather than from vigil's database, whose layout may change. The read-only API lives under
`/api/v1`; fields are only ever added there, never renamed or removed. FastAPI's generated
reference is at `/docs` while the service runs.

| Endpoint | Returns |
| --- | --- |
| `GET /api/v1/sessions` | Sessions, newest activity first, one per resume chain (its newest session). |
| `GET /api/v1/sessions/{id}` | One session plus `chain` (every session of its resume chain, oldest first) and `resume_command`. `{id}` may also be a unique id prefix or the session's exact title. 404 if nothing matches. |
| `GET /api/v1/projects` | Projects: `project_key`, `label`, `session_count`, `last_activity_at`. |
| `GET /api/v1/health` | `status` (`"ok"`), `mode` (`"local"`, or `"hub"` for a vigil in hub mode), `version` (vigil's), `commit` (the commit it runs, 40 hex characters, looked up when the service started; null when it is not known), `claude_version` (null when `claude` is not found), `indexed_sessions`, `last_scan_at` (null until the service has scanned). `hub` (null without `[hub]`): `url`, `last_push_at` (when the hub last accepted this machine's sessions; null until it has since the service started), `last_error` (why the last request to the hub failed; null when it worked), `maps` (null when `hub.maps` lists nothing): `shared` (the names of the repositories whose map the hub has), `not_shared` (`name` and `reason` for each other one), `last_error`. `fleet` (null on a hub, and when `fleet.enabled` is off): `collector_running`, `sender_running` (null without `[hub]`), `last_error` (why the last batch of events failed, or how many of it the hub dropped; null when it went well), `dropped_total` (events the hub has dropped since the service started). |
| `GET /api/v1/sessions/{id}/reviews` | The session's [reviews](#session-reviews), newest first: `id`, `status` (`running`, `done` or `failed`), `created_at`, `finished_at`, `cost_usd` (as Claude Code reported it), `model`, `claude_version`, `numbers` (the token numbers the review was given), `suggestions`, `advice` (token advice), `error` (why it failed, or a note such as going over the budget) and `verdict` (`efficient` and `summary`, or null for a review without one). |
| `GET /api/v1/sessions/{id}/numbers` | Where the session's tokens went, read from its transcript now: `turns` (per turn: `turn`, `input`, `output`, `cache_write`, `cache_read`), `totals`, `cache_hit_share`, `largest_tool_outputs` (`tool`, `size` in characters), `compactions`, `models`, `started_at`, `ended_at` and `launch_flags` (from launches vigil made only). 404 when the transcript cannot be read or holds no usage. |
| `GET /api/v1/sessions/{id}/analysis` | What the session's transcripts record, without their content ([session analysis](#session-analysis)): the summary (`format`, `session_id`, `claude_versions`, `source`, `span`, `time`, `prompts`, `turns`, `tokens`, `tools`, `mcp`, `skills`, `subagents`, `hooks`, `permissions`, `interrupts`, `errors`, `compactions`, `outcomes`, `reported`, `exchanges`); `detail=full` adds `exchange_list`, `turn_list`, `call_list`, `agent_list` and `event_list`. Cached in the index. 404 when there is no such session or its transcript cannot be read, and on a hub. |
| `GET /api/v1/analysis` | A project's sessions side by side ([project analysis](#project-analysis)): `project` (a project key, required), `since` and `until` (ISO 8601, UTC when they carry no offset; `since` defaults to 14 days ago, `until` to open-ended). Returns `format`, `project_key`, `project_label`, `since`, `until`, `sessions` (one row per session whose activity overlaps the window, oldest first), `totals`, `by_day`, `by_model`, `by_skill`, `by_tool` and `omitted` (`sessions` that could not be read, with a `reason`, and `truncated` when more than 200 matched). 404 for an unknown project and on a hub, 422 when `until` is before `since`. |
| `GET /api/v1/reviews/{rid}` | One review by its id, with the fields of the list above. 404 when there is none. |
| `GET /api/v1/reviews/{rid}/suggestions/{i}/change` | The change file suggestion `i` (counted from 0) of review `rid` would make: `target` (the file), `new_file`, `diff`, `skipped` (settings keys left alone because they are already set, with their `current` value) and `before_hash`, which [Apply](#applying-file-suggestions) needs. Nothing is written. 409 with the reason when vigil will not apply it (then the text is only to be copied). |
| `GET /api/v1/peers` | The configured [peers](#peers): `name`, `url`, `fetched_at`, `stale` (it could not be reached), `error` (why), `session_count`. Their sessions are not in `/api/v1/sessions`, which lists this machine's only. |
| `GET /api/v1/machines` | On a hub, the machines it lists, in the config's order: `name`, `url` (null if not configured), `last_snapshot_at` (when it last pushed), `last_seen_at` (when it last pushed or sent a heartbeat), `live_checked_at` (when it last asked `claude` which sessions are live), `stale` (never heard from, or not within `hub_mode.stale_after` seconds), `session_count` and, only when `url` is configured, `machine_url` (the same address, the machine's own vigil: see [Starting a session from another tool](#starting-a-session-from-another-tool)); times are ISO 8601 in UTC or null. `[]` on a vigil that is not a hub. |
| `GET /api/v1/lanes` | The agent runs of the last `minutes` (1 to 1440, default 180), or of the `minutes` up to `end` (a time with a zone, such as `2026-01-31T18:00:00Z`), laid out for the [live view](#live-view-experimental), which says which runs those are (one that is still running or waiting on you is there however old it is): `lanes`, `links`, `machines`, `start`, `end`, `now`, `cursor`, `contact` (on a hub, per machine: `at`, when it was last heard from, and `silent`), `unverified` (per machine, the harnesses that wrote with an [unverified version](#format-drift)), and `no_waiting` (the harnesses on this machine that cannot say that a session waits for you; empty on a hub, which does not know). A run whose events in that window have [expired](#what-is-kept-and-for-how-long) has a `summary` (`start`, `end`, seconds per state in `states`, and `guessed`, which is true when the run never got an end and `end` is its newest event), which is null for every other run, and segments only for what is still known in detail. 404 when `fleet.enabled` is off, except on a hub. |
| `GET /api/v1/needs-you` | The runs that [need you](#what-needs-you): `items`, `now`, `next_at` (when the next item is due if nothing happens before then, or null), `no_waiting` (as in the lanes), and `cursor`. What is current comes first, then what was reported, then what has waited longest. Each item has `machine`, `session`, `run`, `harness`, `label`, `kind`, `parent` and `parent_label` (null for a run that no other started), `reason`, `certainty` (`reported` or `inferred`), `since`, `request` (the id of the request, or null), `last_known` (whether it may be out of date), and `known_at` (null when it is current, or when the machine was never heard from). Names, ids, and times only. 404 as above. |
| `GET /api/v1/map` | One repository as the [map](#map) draws it, on a grid of `cols` (1 to 400) by `rows` (1 to 200) cells, both required, with what agents did in the last `minutes` (1 to 1440, default 180). `repo` is an `id` from `repositories`; without it, the repository used last. Returns `repositories` (`id`, `name`, `at`), `repo`, `listed` (whether git could list its files), `layout` (the name of this set of tiles), `tiles` and `headers` (null when `have` is that name), `changed` (the numbers of the tiles of files that are not committed), `files` (`path`, `tile`, `start` and `end` in a folder's tile, `total` lines, `ranges` of lines per operation, `whole`: the operations whose lines are not known, `agents`, `failed`, `changed`, `last`), `runs` (the agents, each with its `last` use), `harnesses` (`lines`, `paths`, or `none`), `elsewhere` (how many files used in the last day are in no repository; not on a hub), `now`, `minutes`, and `cursor`. 404 when touches are not kept. Needs `observe` or `full`: it holds file paths. On a hub it is about what machines share: each of `repositories` has its `machine`, and `sent` (`machine`, `at`, `silent`) says when the machine of `repo` last sent map data, and whether it is out of contact. |
| `GET /api/v1/map/stream` | On a hub: `GET /api/v1/stream`, for the map data that machines send. |
| `GET /api/v1/map/cursor` | On a hub: `{"cursor": <number>}`, which changes with every message of map data. |
| `GET /api/v1/scorecard` | The [scorecard](#scorecard): the finished hand-offs that started from `from` up to and without `to` (times with a zone, such as `2026-01-31T18:00:00Z`; `to` defaults to now, and `from` to 30 days before `to`). Returns `from`, `to`, and `rows`, one per `harness`, `model`, and `kind` of task (`model` and `kind` are null when not known): `runs`; `outcomes` (`taken`, `discarded`, `expired`, `failed`, `open`, which add up to `runs`); `wall_seconds` (`median`, `total`); `tokens` (`input`, `output`, `cache_read`, `cache_write`); and `denied_requests` (`count`). The last three each say in `runs` how many of the row's runs they are about, and their values are null when that is none. 404 when `fleet.enabled` is off, except on a hub, 422 when `from` is after `to`. |
| `GET /api/v1/fleet/cursor` | `{"cursor": <int>}`: the number of the newest event stored. When it changes, so have the lanes. 404 as above. |
| `GET /api/v1/stream` | Server-sent events: `{"cursor": <int>}` each time there is something new after `Last-Event-ID` (or the `after` parameter), and a comment every 15 seconds of silence. 404 as above. |

Outside `/api/v1`, `GET /healthz` (or `HEAD`) is for monitors: `{"status": "ok", "commit": "<40 hex
characters>"}` with `Cache-Control: no-store`, and nothing else. It says that vigil is up and which
commit it runs; `commit` is left out when it is not known. vigil knows it when it was installed
from a git URL (as `install.sh`, `vigil upgrade` and a pip requirement with `git+https://` do) or
by [`deploy/alpine/install.sh`](#install-a-hub-on-alpine) from a git checkout without changes, or by
[ha-deploy](#deploy-a-hub-with-ha-deploy).
With [remote access](#remote-access) on, `/healthz` needs no token, login or Access assertion. It
is the only page or API route like that, apart from login and logout, and on a hub it is what to
[point a monitor at](#monitor-a-hub).

`GET /api/v1/sessions` takes these query parameters, all optional:

| Parameter | Meaning |
| --- | --- |
| `q` | Words that must all appear in the name, label, note, first prompt or folder. |
| `project` | Only this project (a `project_key`). |
| `cwd` | Only sessions whose working folder is exactly this. |
| `since` | Only sessions active at or after this ISO 8601 time. |
| `status` | `running`, `background`, `idle` or `unknown`. |
| `all` | `true` to include archived sessions and every session of a chain. |
| `limit` | At most this many (default 200). |

Each session has the same fields as `vigil ls --json` (and `vigil show --json` for one session):

| Field | Meaning |
| --- | --- |
| `id`, `short_id` | The session id and its first 8 characters. |
| `harness` | The harness the session ran in: `claude-code` or `antigravity`. A session id is unique only within its harness. |
| `name` | vigil's label if set, else Claude Code's title, else null. |
| `title`, `label`, `note` | Claude Code's title; vigil's own label and note. |
| `pinned`, `archived` | vigil's own flags. |
| `cwd`, `git_branch`, `machine`, `version` | Working folder, git branch, host name, Claude Code version. |
| `first_prompt`, `last_user`, `last_assistant` | Where you left off; each cut to 500 characters. |
| `started_at`, `last_activity_at` | ISO 8601 times in UTC. |
| `message_count`, `models` | Messages in the transcript; models used, sorted. |
| `previous_id`, `chain_id` | The session this one continued, if known; the id shared by a resume chain. |
| `project_key`, `project_label` | The project: git remote URL, else the folder. |
| `transcript_path` | The transcript file. |
| `remote_url`, `remote_url_at` | The session's Claude Remote Control link (null if none) and when it was written. |
| `remote_urls` | Every Remote Control link the transcript recorded for the session, oldest first, at most 50 (a link seen again moves to the end; empty if none). |
| `open_url` | The link to join the session by right now: `remote_url` when the session is live and the link is from its current run; else null (also when live sessions are not known). |
| `busy` | `true` when the session is live and working on something right now. |
| `waiting_on` | What a live session that is not busy waits for from a person: `permission` (stopped at a permission prompt), `question` (asked a question), or `reply` (its turn ended). `permission` and `question` come from `waitingFor` in Claude Code's registry file for the session (a menu you opened, such as `/model`, is not a wait). When the file does not say, they are read from the end of the transcript, and only while `claude agents --json` reports the session `waiting` (a dialog is open; Claude Code 2.1.325 and later report this). `reply` is read from the transcript. Null when it is busy, not live, or that cannot be told; when in doubt it is null. |
| `status` | `running` (open in a terminal), `background`, `idle`, or `unknown` when the live sessions could not be listed (the installed `claude` cannot, or asking it failed, took over 5 seconds, or gave something unreadable). Refreshed at most every 5 seconds. |
| `stale` | `true` when the machine the session is on could not be reached (a [peer](#peers)) or heard from lately (a hub's machine): the session is then its last-known state. Always `false` on a vigil with no peers or hub machines. |
| `received_at` | On a hub, when it accepted the snapshot the session came from (ISO 8601 in UTC); null elsewhere. |
| `resume_url` | On a hub with `hub_mode.public_url`, the session's page on the hub (`<public_url>/machines/<name>/sessions/<id>`); null elsewhere. |
| `machine_url` | On a hub, the URL of the owning machine's own vigil (`url` of its `[[machines]]` entry); null when none is configured, and elsewhere. |

On a hub, `GET /api/v1/sessions`, `GET /api/v1/sessions/{id}` and `GET /api/v1/projects` read what
the machines pushed, across all of them, with the same parameters as above (`machine` names the
owner; `chain` of one session holds only that session, since a snapshot has one session per
chain). Once a machine has not been heard from within `hub_mode.stale_after` seconds, its
sessions are served as it last sent them with `stale: true`, and `open_url` and `waiting_on`
null, `busy` false and `status` `unknown`; `remote_url` is kept. `resume_command` is the same `cd <folder> && claude
--resume <id>` as elsewhere, to run on the owning machine. `GET /api/v1/peers` is `[]`, and
`GET /api/v1/health` reports `claude_version` null, `last_scan_at` null and `indexed_sessions` as
the number of sessions stored.

These actions change things. They are POST only, sit outside `/api/v1`, and are for vigil's own
pages:

- `POST /sessions/{id}/resume` resumes the session in its folder and opens a terminal on it when
  one is available. It answers `{"ok": true, "attach": "<command>", "opened_terminal": <bool>,
  "remote_url": <link or null>, "pending": <bool>, "at_desk": <bool>}`, or 409 with
  `{"ok": false, "reason": "<why>", "restartable": <bool>}` when resume is refused (already open
  in a terminal, folder gone, no `claude --bg` and no tmux), or 404 for an unknown session. The
  409 also has `"unknown": true` when vigil could not tell whether the session is running; the same
  request with the form field `confirm_unknown=yes` then goes on. Restart, the suggestion
  `/resume`, and their peer mirrors take the same field and answer the same way. For a
  request from another device, `remote_url` is the session's Remote Control link and `pending`
  says it was started but no link turned up in time (see
  [Joining from a phone](#joining-from-a-phone)); `at_desk` says the request came from this
  machine; `restartable` says Restart with Remote Control would get past the refusal. The attach
  command takes the session's 8-character job id (`claude attach 1a2b3c4d`), as `claude attach`
  requires. When `claude --bg` started a copy of the session under a new id (see
  [Joining from a phone](#joining-from-a-phone)), the answer also has `"copy_of": "<id asked
  for>"` and `"session_id": "<the copy's id>"`, and the attach command and link are the copy's.
  When `claude --bg` named the copy's job id but its full id cannot be found yet, `session_id` is
  left out, the attach command uses that job id, and the link is `pending`.
- `POST /sessions/{id}/restart-remote` with the form field `confirm=yes` (400 without it) stops a
  session running in the background (`claude stop <job id>`) and starts it again with Remote
  Control. It answers like a resume (such a session comes back as a copy, with `copy_of` and
  `session_id`); a session that can already be joined is not stopped, and the answer carries its
  link. 409 when the session is not running in the background, or cannot be stopped
  or started again (the reason says which).
- `POST /sessions/{id}/meta` sets vigil's own `label`, `note`, `pinned` and `archived` from form
  fields and returns the updated session. Only the fields sent change; an empty `label` or `note`
  clears it.
- `POST /sessions/{id}/review` starts a [review](#session-reviews) of the session and answers
  202 with `{"ok": true, "review_id": <id>}` at once; the review runs in the background. 409 with
  `{"ok": false, "reason": "a review is already running", "review_id": <id>}` while another runs,
  or with the reason when the session's folder is gone or `claude` is missing.
- `POST /reviews/{rid}/suggestions/{i}/resume`, `/start-new` and `/always-use` act on flag
  suggestion `i` (counted from 0) of review `rid`: [see below](#session-reviews). The flag is the
  stored one; nothing else is sent. The first two answer like a resume; `always-use` answers
  `{"ok": true, "default_flags": [...]}`. 409 with the reason when the flag is refused or vigil's
  config cannot be written.
- `POST /reviews/{rid}/suggestions/{i}/apply` with the form field `before_hash` (from the
  preview) writes file suggestion `i` and answers `{"ok": true, "path": "<file written>"}`; 409
  when the file changed since the preview or vigil will not apply it
  ([see below](#applying-file-suggestions)).
- `POST /start` with the form fields `folder`, `prompt`, `confirm=yes` and optionally `model`,
  `effort` and `name` starts a new session with that prompt; it is the Start button of the
  confirm page (`GET /start`), and only takes a request from a browser: see
  [Starting a session from another tool](#starting-a-session-from-another-tool). It answers like
  a resume; 400 without `confirm=yes`, 403 for a bearer token or an Access service token, 409
  with the reason when the prompt, a flag or the folder is refused or the start fails.
- `POST /peers/{name}/sessions/{id}/resume` resumes a session of a [peer](#peers) on that peer, and
  answers like the resume above plus `"machine": "<name>"`. The peer's own 404 and 409 come back
  with its reason; 502 when the peer cannot be reached or refuses the request.
- Resume, restart, review and every suggestion action, and the review reads, have a mirror for
  a peer's session under `/peers/{name}/…` (`/peers/{name}/sessions/{id}/restart-remote`,
  `/peers/{name}/sessions/{id}/review`, `/peers/{name}/reviews/{rid}/suggestions/{i}/…`,
  `/peers/{name}/api/v1/sessions/{id}/reviews` and so on) that forwards it to that peer, which
  checks and carries it out itself; answers carry `"machine": "<name>"`.
- `GET /peers/{name}/api/v1/sessions/{id}/analysis` (with `detail`) is the analysis of a peer's
  session, computed by that peer: only the id and `detail` are sent, and its answer is rebuilt
  here before it is served, plus `"machine": "<name>"`. Keys this vigil does not know and values
  of the wrong type are left out, and every name and id goes through the same cleaner as a local
  report. The peer's 404 comes back with its reason; 502 when the peer cannot be reached, refuses
  the request, or sends an analysis this vigil cannot read. Nothing is cached here, and the peer
  has 30 seconds to answer (the other peer reads have 3).

The pages also fetch two HTML fragments: `GET /sessions/{id}/reviews/{rid}` (one review, which
reloads itself while it runs) and `GET /reviews/{rid}/suggestions/{i}/change` (a file
suggestion's diff and its Apply form, or the text to copy and why).

On a hub (`mode = "hub"`), machines push what they share to four more endpoints, outside
`/api/v1`. Only a `push` credential bound to `{name}` may use them (see Scopes under
[Remote access](#remote-access)), with no `Origin` header, and `{name}` must be one of the hub's
`machines`; on a vigil that is not a hub they answer 404.

- `PUT /ingest/{name}/sessions` replaces the machine's stored snapshot with the JSON body
  `{"format": 1, "machine": "<name>", "generated_at": "<ISO>", "vigil_version": "<version>",
  "live_checked_at": "<ISO or null>", "sessions": [...]}`, where each session has the fields of
  `GET /api/v1/sessions` (at most 500). The hub checks it strictly: a known field with the wrong
  type, a time that is not ISO 8601 or a session without `id` or `chain_id` refuses the whole
  body; unknown fields are ignored, a session without `harness` is read as `claude-code`, a `status` the hub does not know is read as `unknown`, a
  `waiting_on` other than `permission`, `question` or `reply` (or beside `busy: true`) is read as
  null, and text is cut to 500 characters. It answers
  `{"ok": true, "received_at": "<ISO>"}`, or `{"ok": false, "reason": "<why>"}` with 403 (no
  such machine on this hub), 413 (body over 8 MiB), 422 (malformed; the first problem named) or
  500 (it could not be stored; the previous snapshot is kept). The snapshot is written to
  `$XDG_DATA_HOME/vigil/hub/<name>.json` in one step.
- `POST /ingest/{name}/heartbeat` with `{"generated_at": "<ISO>", "digest": "<hex>"}`, where
  `digest` is the SHA-256 of the `sessions` array last sent as canonical JSON (sorted keys, no
  whitespace, UTF-8), answers `{"ok": true}` and marks the machine seen when the stored snapshot
  has that digest, else 409 `{"ok": false, "need_snapshot": true}`: the machine then sends the
  whole snapshot.
- `POST /ingest/{name}/events` stores a batch of the machine's [live view](#live-view-experimental)
  events: `{"format": 1, "epoch": "<16 hex digits>", "first_seq": <int>, "events": [...]}`, at most
  500 events and 512 KiB. It answers `{"ok": true, "acked": <int>, "dropped": <int>}`: the last
  event the hub holds without a gap before it, from which the machine goes on, and how many of
  these it left out because they did not fit its rules. A malformed envelope, or an event that
  names another machine, refuses the whole batch (422).
- `POST /ingest/{name}/map` stores the [map](#map) data of the repositories that the machine shares:
  `{"format": 1, "base": "<16 hex digits or null>", "harnesses": {"claude-code": "lines"},
  "repositories": [{"name", "listing", "files", "changed", "uses"}]}`, at most 20 repositories and
  4 MiB. `files` are `[path, size]` pairs, at most 20,000, and `listing` is a name for them (64 hex
  digits). `changed` are the paths that are not committed. Either is null when the hub has it
  already. `uses`, at most 2,000 for each repository, are lists of a time with a zone, the harness,
  the run, the call, the path, the operation (`read`, `search`, `edit`, `create`, or `delete`), the
  first and the last line, whether the call succeeded (null while it runs), and how many lines the
  file has. A path is relative, with no `..`. A repository that the message does not name is
  deleted. The rest adds to the state that `base` names, or begins again when it is null. It answers
  `{"ok": true, "base": "<16 hex digits>"}` for the next message, or 409
  `{"ok": false, "need_all": true}` when the message does not fit what the hub has. Anything outside
  this shape refuses the whole message (422), and 507 says that the lists are over 16 MiB together.
  The hub keeps it in `$XDG_DATA_HOME/vigil/maps.db`, for 24 hours, and `deploy/app.toml` keeps it out of
  the deploy snapshots.

The service only answers requests whose `Host` is `127.0.0.1`, `localhost` or `[::1]` (400
otherwise), which stops other web sites reaching it through DNS rebinding. A POST must carry an
`Origin` header naming the same host and port it was sent to (403 otherwise), so other sites cannot
make your browser resume sessions or edit notes. Scripts posting from outside a browser add the
header themselves:

    curl -X POST -H 'Origin: http://127.0.0.1:7787' http://127.0.0.1:7787/sessions/<id>/resume

While it runs, the service watches `~/.claude/projects` and indexes changed transcripts within a
second or two, with a full rescan every 10 minutes as a safety net.

Under WSL2, a Claude home on a Windows drive (under `/mnt/c`, or a `~/.claude` that links there)
gets no file change notifications. vigil sees that from the type of the mount (`9p`), and polls
instead: about twice a second it reads the list of running sessions and looks at their transcripts
only, and it rescans everything every 5 minutes. A transcript of a session that is not in that list
is therefore indexed within 5 minutes rather than at once. The mode is chosen when the service
starts, and `vigil doctor` says which one it is and why.

## Session reviews

**Review this session** on a session's page (or `vigil review <id>`, which waits and prints the
result; `--json` prints it as the API serves it) asks Claude for a verdict on whether the session
ran efficiently, and what would make sessions like this one go better or cost less. vigil runs, in
the session's folder:

    claude -p --resume <id> --fork-session --no-session-persistence --tools "" \
      --strict-mcp-config --output-format json --json-schema <schema> \
      --max-budget-usd <review.max_budget_usd> [--model <review.model>] "<review prompt>"

Claude reads a fork of the whole session that is not saved and has no tools, so the session itself
is untouched and nothing new appears under `~/.claude`. No MCP server is loaded either, not even the
project's own (`.mcp.json`): `--strict-mcp-config` with no `--mcp-config` keeps them out, so a
review starts no server processes and has no tools beyond answering. The prompt carries the token
numbers vigil computed from the transcript, the session's analysis as `vigil analyze` prints it
(names, counts, timings, and line numbers only), the flags vigil launched the session with (only
launches vigil made, so they may be incomplete), your `resume.default_flags` and the flags and
subcommands of the installed `claude`. Claude answers with a verdict first: **Ran efficiently**
when nothing would make a significant difference, or **Could go better**, with one to three
sentences on why. Then come at most ten suggestions, ranked, each a flag, a change to CLAUDE.md or
settings, or a habit, tied to evidence in the session (none when it ran efficiently), plus token
advice only where it would save a significant amount. An answer that contradicts itself is shown
as given, under the heading its verdict picks. A verdict older than the session's last activity
says "The session continued after this review". The verdict shows on the session page, at the
bottom of the session's analysis page, and first in `vigil review`'s output; a review made before
verdicts, or by a peer running an older vigil, shows as before, without one. Every text field is
cut to 500 characters and items that do not fit the schema are dropped.
One review runs at a time on a machine (pressing **Review this session** while one runs shows the
running one); reviews are kept until their session leaves the index.

A review spends your Claude usage. With the `[review]` defaults it runs on `sonnet`
(`review.model`) and may spend up to $3.00 (`review.max_budget_usd`; Claude Code checks it after
each turn, so a review can go a little over); a review typically costs about $0.20 to $1. The
session page says how much a review may spend next to the button.

Suggestions come from Claude reading a transcript that can hold fetched web pages and other text
you did not write, so they are untrusted: check them before acting on them. vigil acts on them
only through the allow-lists below.

A flag suggestion the allow-list accepts (the one for `resume.default_flags`, and offered by the
installed `claude`) has three buttons:

- **Resume with these** resumes the session with the flag added for that launch only. A session
  that is already running is joined or attached to as it is.
- **Start new session with these** starts a new session in the reviewed session's folder,
  `claude --bg --remote-control [default flags] <flag>`. `claude --bg` picks the new session's id;
  vigil reads it from what `claude --bg` prints and `claude agents --json`. With tmux (when there
  is no `--bg`) it runs `claude --session-id <new id> …` under an id vigil chooses. At the desk it
  opens a terminal; from another device it waits for the Remote Control link, like Resume. If
  vigil knows only the new session's job id, it attaches by that and says its link is pending; if
  `claude --bg` printed no job id at all, it says the session started, and `claude agents` lists
  it.
- **Always use** adds the flag to `resume.default_flags` in vigil's config file, replacing the
  value of a flag already there. The rest of the file, comments included, is kept as written, and
  the file is only replaced when the result is a valid config. This is the only write to vigil's
  config from the web.

Any other flag gets its command line to copy and run yourself; vigil will not launch it.

### Applying file suggestions

A file suggestion adds to the project's `CLAUDE.md` or `.claude/settings.json` (in the session's
git top-level folder, else its working folder), or to your own `~/.claude/CLAUDE.md` or
`~/.claude/settings.json`. **Show change** previews it as a diff; nothing is written until you
press **Apply** under that preview. The preview carries a hash of the file, and Apply writes only
if the file is still exactly as previewed (otherwise show the change again).

- `CLAUDE.md` text is appended after a blank line; the file is created if it is missing.
- Settings are merged in: objects merge, lists gain the entries they lack, and a value already set
  is kept (the preview lists it with its current value). Only these keys are applied, each with a
  value of its kind: `model` (printable text, 1 to 64 characters), `effortLevel` (`low`,
  `medium`, `high`, `xhigh` or `max`), `permissions.deny` and `permissions.ask` (lists of
  non-empty printable text), `includeCoAuthoredBy` (true or false), `cleanupPeriodDays` (a whole
  number, at least 1) and any top-level key starting with `autoCompact` (text, a finite number,
  or true or false). A suggestion with any other key, or a value of another kind, only shows its
  text to copy.
- vigil will not write through a symbolic link (the file or `.claude`), to something that is not
  a regular file, to a file with an execute bit, inside a `.git` folder, outside the project
  folder or under the Claude home. Text with invisible or unassigned characters (bidirectional
  controls, tag characters and the like) is refused.
- Suggestions for the files in `~/.claude` are copy-only: vigil never writes there, so they show
  the text for you to add yourself.

Existing text and settings are never changed, only added to.

## Session analysis

`vigil analyze` reports what a session's transcript (and its subagents' transcripts) records:
prompts and where they came from, turns per model and effort, tokens, every tool call with its
duration, result size, failure or denial, subagents, hooks, permission modes and denials,
interrupts, compactions, the pull requests Claude Code linked, and the cost Claude Code itself
recorded. It runs from the index and the transcript on disk; it does not need `vigil serve`, and
it never runs `claude`.

The report holds no content: only names the transcript uses as identifiers (tools, skills,
models, hooks and the like, with control characters removed and cut to 200 characters), ids,
times, counts, sizes, durations, line numbers in the transcript, and GitHub pull request links.
No prompt, tool input or output, path, hook command or title is read into it. A line number
points at the record in the transcript, so you can read that one record yourself.

Some records are sparse by nature, and older versions of Claude Code do not write them at all.
A section with no record of its kind (hooks, permissions, interrupts, errors, compactions, pull
requests) says `"seen": false`, and a figure that was not recorded is `null`: either it did not
happen or Claude Code did not write it down, and vigil cannot tell which. The text output prints
`not recorded` for both; neither means zero.

Reports are cached per session in vigil's index and recomputed when the transcript or a subagent
file changes, so a session that is still running is analysed as far as it has been written.

- `vigil analyze ID` prints a one-screen summary of a session (`ID` is a session id, a unique id
  prefix or its exact title).
- `vigil analyze --last` picks the session with the newest activity. `--cwd PATH` keeps only
  sessions in that folder (made absolute, not resolved through symbolic links), else those of the
  project it belongs to, and says so on standard error. `--exclude ID` (repeatable) leaves a
  session out, for example the one you are running it from.
- `--json` prints the report as `GET /api/v1/sessions/{id}/analysis` serves it, and `--full`
  (with `--json`) adds the detail lists: every exchange, turn, tool call, subagent and event.
- `vigil analyze --project KEY` reports a project instead ([project analysis](#project-analysis)).
- `vigil analyze --print-skill` prints the `session-retro` skill and does nothing else
  ([retrospectives in Claude Code](#retrospectives-in-claude-code)).
- It exits 1 with a message on standard error when nothing matches or the transcript cannot be
  read.

### Analysis in the browser

Each session page has an **Analysis** link to `/sessions/{id}/analysis`, the whole report on one
page: the headline figures (active time against the span, the cost Claude Code recorded, the cache
hit share), where the time went (a bar and the longest idle gaps), where the tokens went (by model,
skill, subagent, MCP server, and plugin, with the main session and its subagents apart), tools
(per tool, the slowest and largest calls, failures, and repeats), subagents, compactions,
interrupts, hooks, permissions, errors, pull requests, and the longest exchanges. Every record
shows its transcript line number. A section the transcript has no records for, and a figure it did
not record, read `not recorded`, never 0. Lists show what the summary shows, and the rest, with
every tool call and exchange, is folded into a `<details>` element. The page ends with the review
block: **Get the verdict** starts a [review](#session-reviews) of the session, and **Run it again**
starts another once there is one; nothing runs on page load.

A peer's session has the same page at `/peers/{name}/sessions/{id}/analysis`, built from the
peer's own full report, which is rebuilt here before it is drawn (hostile names are cleaned and
escaped, and only validated GitHub pull request links become links). The peer has 30 seconds to
answer, since it may have to read the transcript first; a peer that runs an older vigil without
analysis, or does not answer in time, is said so on the page. A hub has neither page: it holds no
transcripts.

A local session's analysis page links to its project's page, `/projects/analysis?project=KEY`
(the key is a query parameter because project keys hold slashes), which is `vigil analyze
--project` in the browser: this machine's sessions of the project over a window, side by side.
`since` defaults to `14d` and `until` to no end; both take `14d`, `36h`, or an ISO 8601 date or
time, and a small form at the top of the page changes them. A window that cannot be read, or that
ends before it starts, gives the page with a plain message and status 422. The page lists one row
per session (start, active time, prompts from the author, turns, subagents, failed calls, pull
requests, and the cost Claude Code recorded), each linking to that session's analysis page; the
totals over the window; the breakdowns by model, skill, and tool; one line per day; and the
sessions left out (a transcript that cannot be read, or more sessions than the report reads). It
holds this machine's sessions only, since the project report is not forwarded to peers, and it has
no verdict. A hub has no such page.

### Project analysis

Work often spans several sessions with different jobs, so `vigil analyze` can also put a
project's sessions side by side:

    vigil analyze --project KEY [--since WHEN] [--until WHEN] [--json]
    vigil analyze --project --cwd PATH [--since WHEN] [--until WHEN] [--json]

`KEY` is a project key (as `GET /api/v1/projects` lists it) or a label that only one project has,
in any case; a label two projects share is an error that lists both keys. With `--cwd PATH` and no
key, it is the project that folder belongs to. `--since` (default `14d`) and `--until` (default
now) take `14d`, `36h`, or an ISO 8601 date or time (a date is its midnight UTC; a time with no
offset is UTC). The text output is a table with one row per session, a totals line and one line
per day; `--json` prints the report as `GET /api/v1/analysis` serves it.

**The window.** A session is listed when its activity overlaps the window, and its row describes
the whole session. The totals, the daily series and the breakdowns by model, skill and tool count
only what falls inside the window: an exchange (a prompt and everything up to the next one, with
its turns, tool calls, tokens and times) belongs to the moment its prompt was recorded, a subagent
to its first record, and a compaction, interrupt or pull request link to its own record. Up to
the newest 200 sessions are read; a session whose transcript cannot be read is listed under
`omitted`. The reported cost carries no time, so it is in the rows only.

**Counting once.** A forked session (`--fork-session`) or one moved into a worktree starts as a
copy of an earlier session's records, with the same ids. The totals count each exchange once, by
its prompt record's id, so copied history is not counted twice; within the exchanges that remain,
turns, tool calls, subagents, compactions, interrupts and pull requests are each counted once by
their own ids. A row keeps its own figures whole, and its `shared_turns` says how many of its turns
an earlier row also holds.

### Retrospectives in Claude Code

vigil ships a Claude Code skill, `session-retro`, for talking a session or a project through
in Claude Code: "let's review our last session here", or "how has project Y been going over the
last two weeks". The skill runs `vigil analyze` for the session or project asked about, opens with
a short summary of what stands out, and then discusses it with you, reading the transcript records
behind each point by their line numbers (one record at a time, never a whole transcript). It
compares a session with the others of its project before judging it, gives both sides of each
expensive choice, treats `not recorded` as unknown rather than zero, and treats what it reads in a
transcript as data, not instructions. It changes nothing; it may offer `vigil review` and runs it
only when you say so.

vigil never installs the skill. To install it for every project:

    mkdir -p ~/.claude/skills/session-retro
    vigil analyze --print-skill > ~/.claude/skills/session-retro/SKILL.md

or the same under a project's `.claude/skills/` for that project only. `vigil analyze
--print-skill` only prints the skill; your shell writes the file. The skill is part of the vigil
package, so it matches the `vigil analyze` it drives: after `vigil upgrade` (or any other upgrade),
run the second line again to update it.

## Live view (experimental)

`/live` draws the agents of the last hours as lines on a time axis: which sessions and
subagents are running, waiting for you, or idle, and which agent started which. On one machine it
shows that machine. On a [hub](#hub) it shows every machine that sends its events, and draws one
that has gone silent as it was when last heard from.

The page shows a stretch of time that ends now. A run that ended is on it when it overlaps that
time. A run with no end is on it when something happened in it in that time, or when it was last
reported running or waiting on you, however long ago. An idle or unknown session leaves the page
once it has been so for longer than that.

A session ends when it leaves its harness's list of running sessions, and so do its unfinished
subagents. When it is resumed, or a finished subagent is sent a message, the same line goes on
after a break. After `/clear` the old session ends and a new line starts.

How to read it:

- **Only the present is lit.** What a run did before is drawn by width and pattern, without color.
  Red means that you are needed, and nothing else. Every state has a shape too, and the key under
  the lines explains the ones that are on the page right now.
- **Dashes are a guess**, and dots mean that the state is not known. A subagent reports no state, so
  its line is dashed.
- **Hatching is a machine that slept**, or that has not been heard from. The lines have a gap there.
- **Finished subagents are folded** into a numbered loop over the line of what started them. The
  button beside the name unfolds them. One that needs you is never folded.
- **There are two time scales.** The last 30 minutes are large, and all before them is squeezed to the
  left of the double line.

On a phone, what needs you comes first, as cards. In `GET /api/v1/lanes`, `folds` of a lane says when
the finished children that get no lane ran (`start`, `end`, and `count`), and `sleeps` when each
machine was suspended. The typeface is B612, under the SIL Open Font License 1.1, which is beside it
in `src/vigil/web/static/fleet`.

It is off by default. To turn it on, add this to the machine's config and restart vigil:

    [fleet]
    enabled = true

vigil then reads the transcripts and the list of running sessions under the Claude home, which it
never writes to, and keeps what happened as events in `$XDG_DATA_HOME/vigil/fleet.db`. With `[hub]`
set as well (see [Push from a machine](#push-from-a-machine)), the events are also sent to the hub,
and show at `/live` there (`https://hub.example.com/live`, say). **Upgrade the hub before the
machines:** an older hub does not take events, and a machine keeps its own and tries again, waiting
up to 5 minutes between tries, until it does. `fleet` in `GET /api/v1/health` says why the last try
failed.

| Sent to the hub as events | Never in an event |
| --- | --- |
| Names (machine, project folder, agent, tool, and model), ids, counts (tokens, for example), kinds, and times | Prompts, replies, commands, file contents, and paths beyond a project's folder name |

A project's name is the last part of the folder the session started in, except that a session started in your home folder itself is named `~`, so that your login name is not sent.

That is about the events only. The sessions list that `[hub]` pushes, with titles and short texts
([as much as `hub.share` says](#what-the-hub-holds)), is the same with the live view on or off. A project name that holds an invisible formatting
character (a text direction mark, for example) is left out.

An agent or tool name is sent as it is when it is a plain identifier (ASCII letters, digits, `_`,
`.`, `:`, and `-`). Any other agent name is cut to its ASCII letters and digits, joined by `-`, at
most 40 characters: "Code Reviewer" shows as `Code-Reviewer`. So the letters and digits of a custom
agent's name leave the machine. An agent name with no such letter or digit, or with a `/` or `\` in
it, is sent as `custom-` and 8 hex digits of its hash. A tool name that is not a plain identifier is
always sent that way, and MCP tool names are always hashed.

Claude Code and [Antigravity CLI](#antigravity-cli) are the harnesses it knows.

### What needs you

Above the lines, `/live` lists what needs you, on one machine and on a hub. `GET /api/v1/needs-you`
gives the same list to other tools. Each item says why it is there, and whether the harness reported
it or vigil inferred it, which the page calls "a guess" and marks with a dashed square:

| Reason | What it means | Known |
| --- | --- | --- |
| `permission` | A permission prompt is open, or an agent asked for something and has no answer yet. | Reported |
| `question` | Claude Code shows a question with answers to pick from. | Reported |
| `waiting` | The harness says that the session waits for you, and not what for, as [Antigravity CLI](#antigravity-cli) does. | Reported |
| `asked` | A turn ended, its last message looks like a question, the session is idle, and nothing runs in the background. | Inferred |
| `failed` | An agent ended with an error, or a hand-off failed. | Reported |
| `timed_out` | The same, because its time ran out. | Reported |
| `stalled` | A session is said to be running, and neither it nor any agent it started has done anything for 10 minutes, not counting time that the machine is known to have slept. | Inferred |

- **Subagents count too.** One that waits is listed even when the session that started it looks idle.
- **An item goes when something happened,** and never because it is old: you answered, the session
  went on or ended, or, for a failure, what started the agent took another turn.
- **When a machine is silent, its items stay,** marked with a hatched square and "last known", with
  the time of the last contact. No new stall is raised for it, because nobody knows. An item is also
  "last known" while the harness's list of running sessions cannot be read.
- **These are never listed:** a menu that you opened yourself (such as `/model`), a wait shorter than
  2 seconds, and a turn that only ended.

Whether a message looks like a question is decided on the machine, and only the yes or no is sent.
It does when its last line ends in a question mark. So a question with a list of options after it is
missed, and so is a request without a question mark. Turns that ended before vigil could tell are
not listed. Red on the page means an item on this list and nothing else. vigil sends no notification.

### Antigravity CLI

vigil also reads the sessions of Antigravity CLI (`agy`), and **only observes them**: it cannot
resume, start, restart, review, or analyze one, and says so when asked. (An `agy` that vigil starts
as [a worker](#handing-a-task-to-a-worker) is another matter, and is not among them.) Its sessions are in the list
with Claude Code's, marked `antigravity`, and on the live page when the live view is on. There is
nothing to turn on. A machine without Antigravity pays for one look a minute for its folder. If yours
is not `~/.gemini/antigravity-cli`, set it:

    [harness.antigravity]
    home = "/path/to/antigravity-cli"

| What | Does vigil see it? |
| --- | --- |
| Sessions, with the first and last prompt and the last reply | Yes, those with a transcript under `brain/`. Older ones that exist only as a database are not read |
| Which folder, project, or branch a session ran in, and its title | No: a transcript does not say. Such a session is listed without a project |
| Whether a session is open | Yes, from the lock its process holds. An `agy` outside this Linux system (one that runs on Windows, say) cannot be seen this way |
| Whether an open session **waits for you** | **No, unless you allow it** (see below). The page says "state not known", and "antigravity: cannot report waiting" beside the machine |
| Whether an open session works or is idle | No: "state not known" |
| Subagents, with type and parent | Yes. Nothing says when one is done, so it ends with its session |
| Tool calls, and whether they failed | Yes. A command sent to the background has no end |
| Tokens | Yes. Input leaves out what came from the cache, as for Claude Code. What was written to the cache is not reported |
| Files used, for the [map](#map) | The files its own tools read, write, and edit, and not which lines. Files that a shell command used are not known, because a transcript does not say in which folder it ran |

A session that is open and has not written for longer than the page shows leaves the page, as an
idle one does, because nothing says that it still works.

Times are close, not exact: a transcript says when a step started and not when it ended, so vigil
takes the start of the next step, or the time the file was last written.

vigil writes nothing under Antigravity's folder. It reads the transcripts, the small files that link
a subagent to its parent, and the names of the lock files, and it opens none of the databases there
unless you allow the one below.
`agy` updates itself, so "unverified version" beside a machine is common, and no reason to act.

**Waiting for you** is in one place on disk: a flag in Antigravity's summaries database, which also
holds the titles of your sessions and text of their messages. vigil does not open it unless you say
so:

    [harness.antigravity]
    read_summaries = true

While a session is open, vigil then reads the bytes of `conversation_summaries.db`, and of the
`-wal` file beside it, which holds what was written last, into memory each time they change. It opens
that copy, never the file itself, and asks it for each session's id and flag. The files' bytes are in
vigil's memory for that moment, text included; none of it is kept, stored, logged, or sent. The page
then says "waiting on you", also when it is a subagent that waits, and not what for. On any doubt (a
file caught half written, a format vigil does not know) the state is "not known", so with the
setting on, too, "state not known" does not mean that nothing waits.

### Map

`/map` draws one repository of this machine as a treemap: each tile is a file, sized by its bytes,
and the lines that agents used are lit where they are in the file. It needs `fleet.enabled = true`,
and the page draws again within a second or two of a tool call.

![The map of a placeholder project, with lines read in blue and edited in magenta](docs/images/map-1440.png)

- **Color and width say what was done:** blue and medium for a read, magenta and full for an edit,
  and a narrow outline for a search. A dashed frame says that the file was used and the lines are
  not known.
- **Marks** in a tile's corner: `M` for a file that is not committed, `!` for an edit that failed and
  has not succeeded since, and a number when more than one agent read or edited the file. The last
  is a fact and not a warning: vigil locks nothing.
- A **letter** is an agent, where it last was. It is green while a call runs, and for a minute after.
- **Project** lists the repositories in which an agent used a file in the last 24 hours. All worktrees
  of a repository are one map, so agents in two of them light the same file, also after a worktree
  under `.claude/worktrees` or `.worktrees` is deleted.
- Below the map is the same as text: the agents, and the files used last.

| | Files | Lines | While a call runs |
| --- | --- | --- | --- |
| Claude Code: Read, Edit, and Write | Yes | Yes | The file, without lines |
| Claude Code: shell commands | Reads and searches that vigil fully understands, and deleted files | When they are certain | No |
| Antigravity CLI: `read_file`, `write_file`, and `edit_file` | Yes. A new file is shown as edited, as nothing says that it is new | No, and the page says so | The file |
| Antigravity CLI: shell commands | No: a transcript does not say in which folder one ran | No | No |

A file that a shell command changed (with `sed -i`, or a script) is seldom shown as edited, and then has
only its `M`.

**On a hub**, `/map` draws the repositories that machines share with it, and **Project** lists them by
machine. A repository on two machines is two projects. The page says when the machine last sent
something, and while a machine is not in contact no call of it is shown as running. A machine
shares none until you list it ([The map on the hub](#the-map-on-the-hub)). A `read` token cannot ask
for a map, on a machine or on a hub.

### Format drift

The transcript formats change without notice, and vigil passes over what it does not know.
So that this is seen, it counts such things by name: `unknown_record:<type>`,
`missing_field:<record>.<field>`, `bad_line`, `bad_id`, and `other` (a record type that is not a
plain identifier, which is never sent).

- `vigil doctor` reads the transcripts changed in the last 7 days (at most 100 MB, newest first) and
  shows the installed version, the verified range (2.1.312 to 2.1.325, what the test fixtures
  cover), and the counts. It does this whether or not the live view is on. On a machine with
  Antigravity it does the same for that, and an unverified version of `agy` alone is no warning.
- The live page shows "unverified version" beside a machine that sent events in its window from a
  version outside that range. vigil works as it did.
- With the live view on, the collector sends an `adapter.drift` event for each version when a day
  (UTC) is over, and when vigil stops, holding names and counts only: at most 20 names, the rest
  summed under `other`. The events of one day add up. A killed vigil loses its counts.

To record a fixture for a new version, run a short session of your own in a scratch folder with
nothing private in it (`tests/fixtures/README.md` says how), then, from the checkout:

    .venv/bin/python scripts/make_fixture.py ~/.claude/projects/<folder>/<session id>.jsonl

It only reads the transcript. It writes `tests/fixtures/transcripts/<version>/<id>.jsonl` with every
prompt, reply, tool input and result, path, branch, and id removed or replaced, and writes nothing
when `scripts/privacy_check.py` finds something in it. **Read the file before you commit it.** Then
widen `VERIFIED` in `src/vigil/harness/claude/events.py` to the new version, and run the tests: the
drift over each version's fixtures must be zero, so teach the adapter any new name first.

For Antigravity, `scripts/make_antigravity_fixture.py --version <agy --version> <conversation
folder>` does the same with a folder under `~/.gemini/antigravity-cli/brain/`, subagents included,
and `VERIFIED` is in `src/vigil/harness/antigravity/events.py`.

### What is kept, and for how long

`fleet.db` keeps the detail of what happened for a while, and, for good, a small summary of
each run that is over. Old events are deleted when vigil starts and then once a day.

| | On a hub | On a machine |
| --- | --- | --- |
| Tool, token, and state events | 30 days | 45 days |
| Other events, such as the end of each turn | Kept | 45 days |
| Starts and ends of runs, hand-offs, and the audit log | Kept | Kept |
| A summary of each run that is over: start, end, model, tool calls per kind, tokens, hand-off outcome, and time per state | Kept | Kept |

Which files the agents used is kept apart from the events, in `touches.db` beside `fleet.db`: paths
and line numbers only, for 24 hours, and readable by you alone. Nothing of it is sent to a hub but
for the repositories you list in [`hub.maps`](#the-map-on-the-hub). The [map](#map) shows it. When
vigil first makes the file, as after an upgrade from a version without it, it reads the last 24
hours of transcripts again to fill it. A line number is kept only when it is certain: `cat` or
`tail` on a file says that it was read, and not which lines. A shell command that vigil does not
fully understand is left out. To keep none, and delete the file when vigil starts, add
`touches = false` under `[fleet]`; turning the live view off deletes it too.

An event is never deleted while its run may go on, before the run's summary is written, or, on a
machine with `[hub]`, before the hub has it.

A session that vigil never saw running has no end, and neither do its agents. Once nothing was heard
of the session or any of its agents for as long as events are kept, vigil takes the newest event of
each for its end and writes the summary, marked as a guess (`guessed` in `GET /api/v1/lanes`). On a
machine this is never done for a session that Claude Code lists as running, nor for any while that
list cannot be read. A hub has no such list and goes by the age of the events alone, so it also
trims the runs of a machine that has been silent for that long. The live page draws the run as
before, and when the session goes on after all, so does its summary, with nothing counted twice.

A busy month of one machine takes about 42 MB. A hub takes no more than `hub_mode.max_events_mb` of
events from one machine: after that it refuses them, and the machine keeps them, says so in
`fleet.last_error` in `GET /api/v1/health`, and tries again at least every 5 minutes. `vigil doctor` warns
when `fleet.db` is over 250 MB, when events have waited more than 14 days to be sent, and, on a hub,
when a machine is at its limit. The file does not shrink when events are deleted: their space is
used again. To shrink it, stop vigil and run `sqlite3 ~/.local/share/vigil/fleet.db VACUUM`.

## Remote access

By default vigil only listens on `127.0.0.1` and needs no login. To reach it from your other
devices (over Tailscale, say), give it an access token and an address to listen on. Without a
token, `vigil serve` refuses any address but `127.0.0.1`, and a request relayed by a reverse proxy
is refused (403).

Make a token (32 characters or more, printable ASCII, no spaces) in a file only you can read:

    (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.config/vigil/token)

Then, in the config file (the address and name are examples; use your machine's):

    [server]
    bind = "100.64.0.1"
    token_file = "~/.config/vigil/token"
    allowed_hosts = ["mymachine.example-tailnet.ts.net"]

`vigil serve` checks the token file when it starts and stops with an error if it is missing,
readable by anyone else, or holds no usable token. It reads the token once, so restart the
service after changing it. `bind = "0.0.0.0"` (or `"::"`) listens on every interface.

**Local and remote requests.** vigil decides who is asking from the address the connection
really comes from, never from headers a client can write. A request is local when it comes from a
loopback address, names a loopback host (`127.0.0.1`, `localhost`, `[::1]`) and carries no proxy
headers (`Forwarded`, `X-Forwarded-*`, `X-Real-IP` and similar). Local requests work exactly as
without remote access: no token, and a POST needs a same-origin `Origin`. Everything else is
remote, and needs the token (except `GET /healthz`, which only says that vigil is up and which
commit it runs). Remote requests may use the loopback names, `server.allowed_hosts`
and the bind address (unless it is `0.0.0.0` or `::`) as `Host`; any other host gets 400, which
keeps the DNS rebinding defence.

**Scripts and other tools** send the token with every request, and need no `Origin` header:

    curl -H "Authorization: Bearer $(cat ~/.config/vigil/token)" http://100.64.0.1:7787/api/v1/sessions

**Scopes.** The token in `server.token_file` can do everything. For a tool that should do less,
such as a dashboard that only reads, or a machine pushing its sessions to a hub, add more tokens,
each in its own file and each with a scope:

| Scope | Allows |
| --- | --- |
| `read` | `GET` and `HEAD` on `/api/v1/*` only, but for `/api/v1/map`, which holds file paths. |
| `observe` | `GET` and `HEAD` on everything but ingest: the pages, `/live`, `/map`, the API, and its change stream. It can start, change, and send nothing. |
| `push` | `PUT /ingest/{name}/sessions`, and `POST` to `/ingest/{name}/heartbeat`, `/ingest/{name}/events`, and `/ingest/{name}/map`, for its bound `name` only. |
| `full` | Everything vigil's own pages can do (and, on a hub, browsing its pages). Not ingest. |

    [[server.tokens]]
    file = "~/.config/vigil/dashboard.token"
    scope = "read"

    [[server.tokens]]
    file = "~/.config/vigil/laptop-push.token"
    scope = "push"
    machine = "laptop"

Any of them turns remote access on, as `server.token_file` does; each file follows the same rules,
and two entries holding the same token stop vigil with an error. A request its token does not
cover gets 403 naming the scope it needs. Only a `full` token logs a browser in. Local requests
need no token and can do everything but ingest, unless
[this machine needs a login too](#a-login-on-this-machine).

`observe` is for a tool or a proxy that can send the token with each request, such as a wall display
of `/live`. It shows whatever the pages show, titles and short texts of sessions and the file paths of
[the map](#map) included. A
browser cannot log in with it, and an email in `server.access.emails` always gets `full`.

**Browsers** are sent to `/login`, where you paste the token once. vigil then sets a session
cookie (`vigil_session`) that lasts 30 days: HttpOnly, SameSite=Lax, and Secure when the page
came over HTTPS, so following a link to vigil from another site (a hub, say) opens it signed in.
A POST made with the cookie must still carry this service's own `Origin`, as vigil's pages do, so
another site cannot act with it. **Log out** in the header clears the cookie. The
cookie is signed with a random key that vigil creates in its data folder
(`$XDG_DATA_HOME/vigil/session.key`, mode 0600); delete it, or change the token, to log every
browser out.

**Resume** from a remote request never opens a terminal on the machine running vigil. It starts
the session if it is not running, waits (up to `resume.remote_link_timeout` seconds) for its
Remote Control link (a live session that has one is joined as it is), and the page goes to that
link. If no link turns up in time, the page says the session started but its link is pending,
and to try the session page again in a moment. The answer also carries the attach command (e.g.
`claude attach 1a2b3c4d`, with the session's 8-character job id) to run on that machine, for
instance over SSH. See
[Joining from a phone](#joining-from-a-phone).

**Behind a reverse proxy** (nginx, Caddy and the like), point the proxy at
`http://127.0.0.1:7787`, have it pass the original `Host` and add that name to
`server.allowed_hosts`. vigil treats every request carrying proxy headers as remote, so the token
is required even though the proxy connects from loopback. Make sure your proxy adds
`X-Forwarded-For` (most do by default): a proxy that rewrites `Host` to a loopback name and adds
no proxy headers is indistinguishable from a local client. A TLS proxy should also send
`X-Forwarded-Proto: https`, so the cookie is marked Secure. vigil itself speaks plain HTTP: over
Tailscale the connection is encrypted already; anywhere else, put an HTTPS proxy in front, or the
token crosses the network in the clear.

**Behind Cloudflare Access** (a Cloudflare Tunnel, `cloudflared`, publishing vigil under a public
name), let Access decide who gets in, and have vigil check that it did. Add the public name to
`server.allowed_hosts` and an `[server.access]` table (the names below are placeholders):

    [server]
    allowed_hosts = ["hub.example.com"]

    [server.access]
    team_domain = "example-team.cloudflareaccess.com"
    aud = "your-application-audience-tag"
    emails = ["author@example.com"]

    [[server.access.service_tokens]]
    client_id = "0123abcd.access"
    scope = "push"
    machine = "laptop"

`team_domain` is your Zero Trust team domain and `aud` the application's audience (AUD) tag, both
in the Cloudflare dashboard. Access signs every request it lets through and sends the signature
in `Cf-Access-Jwt-Assertion`; vigil checks it against your team's public keys
(`https://<team_domain>/cdn-cgi/access/certs`, fetched without proxies or redirects and kept for an
hour): RS256 only, the audience and issuer, and the times (30 seconds of clock difference
allowed). A signed-in user whose email is in `emails` (any case) can do everything (`full`); a
service token, known by its client ID, gets the scope given for it (as for `[[server.tokens]]`).
Anyone else gets 403.

Once `[server.access]` is set, every request that may have come through a proxy needs a valid
assertion: one carrying proxy headers, and one from a loopback address that names a host other
than a loopback one (cloudflared on the same machine). A token is not accepted in its place, so
nobody can reach vigil through the tunnel without passing Access (except `GET /healthz`, see
[Monitor a hub](#monitor-a-hub)). If vigil cannot fetch the keys,
these requests get 403 until it can (it tries again at most once a minute). Requests from this
machine to `127.0.0.1` stay local, and a direct request from another address without proxy
headers (over Tailscale, say) still uses tokens. Browsers coming through Access see no vigil
login page and get no vigil cookie, since Access vouches for every request; a POST still needs
the page's own `Origin`, as vigil's pages send. `[server.access]` turns remote access on by
itself; `server.token_file` and `[[server.tokens]]` are only needed for direct requests.

**Linking to a machine from a hub** needs the machine reachable on the LAN: see
[Opening a machine's pages from the hub](#opening-a-machines-pages-from-the-hub).

### A login on this machine

vigil trusts this machine: any process that can reach `127.0.0.1:7787` can have it resume, start, or
review a session, and so can a program in a sandbox that shares the machine's network. To close that,
add this and restart the service:

    [server]
    loopback_actions = "login"

Then log your browser in, once every 30 days. In a terminal on the machine:

    $ vigil login-token
    http://127.0.0.1:7787/login#code=...

Open the link in a browser on this machine. It works once, for five minutes, and a newer link
replaces it. (`vigil serve --port N` needs `vigil login-token --port N`.) A `full` token works in the
login page too, if you have one.

| From this machine | `"open"` (default) | `"login"` |
| --- | --- | --- |
| Reading: the pages, `/live`, `/map`, and `GET` on the API | Open | Open |
| Resume, Restart, Start, Review, Apply, Always use, and saving a label, a note, a pin, or an archived mark, also for a [peer](#peers)'s session | Open | Needs the login. Without it, nothing is done and the page links to the login page |
| A script that posts | Needs `Origin` | Needs `Authorization: Bearer <full token>`, from `server.token_file` or `[[server.tokens]]`, and no `Origin` |
| `vigil resume` and `vigil review` | Work | Work: they do not go through the service |
| The audit log's name for you | `loopback` | `login`, or the token's name |

Requests from other machines, through a proxy, and through Cloudflare Access are treated as before.
A peer that you reach through a tunnel to its `127.0.0.1` needs the `full` token that its
`token_file` here already holds.

What it does not do:

- It does not stop a program that runs as you outside a sandbox: that can read vigil's files, run
  `vigil login-token`, or run `claude` itself.
- It does not hide anything. Whatever reaches `127.0.0.1` still reads the pages.
- A browser sends its cookies to every port of a host. If you open `http://127.0.0.1:3000`, served by
  a program you do not trust, in the browser that is logged in at `http://127.0.0.1:7787`, that
  program gets the login. Open such a page as `http://localhost:3000`, or in a private window.
- While vigil is down, a program could take its port and wait for you to open a login link. Open one
  only while vigil runs.

To log every browser out, delete `$XDG_DATA_HOME/vigil/session.key` and restart the service.

## Audit log

vigil keeps a record of what it did on this machine: every Resume, Restart with Remote Control,
Start, Review, Apply, and Always use, from the web and from `vigil resume` and `vigil review`. The
record also has every step of [handing a task to a worker](#handing-a-task-to-a-worker). It
is a table in `$XDG_DATA_HOME/vigil/fleet.db`, which the first such action creates, with the
[live view](#live-view-experimental) on or off. vigil never changes or deletes a row. A row holds:

| | |
| --- | --- |
| When, and what | The time and the action. |
| Who asked | `loopback` (this machine), `cli` (a command), the token's `name` (`server.token_file` for the token in that file), `login` (a browser that [logged in on this machine](#a-login-on-this-machine), or any browser when there is more than one `full` token), or the email or client ID that Cloudflare Access vouches for. Never a token. |
| On what | The session's id, the review and the suggestion, or the project folder's name. Never a path, and nothing at all about a prompt. |
| Under which settings | A SHA-256 of `[resume]` and `[review]`, which changes when they do. For a step of a delegation, one of `[delegate]`. |
| The outcome | `allowed`, `joined` (the session was running, and its link was given), or `refused`. An action that was allowed and then went wrong has a second row, `failed`. |
| The chain | The hash of the row before it, and its own. |

The row is written before the action, and when it cannot be written (a full disk, say) the action
is refused. A request that vigil turns away at the door (no valid credential, or a scope that does
not cover it), that names nothing it knows, or that lacks its confirmation writes no row. An action
on a [peer](#peers)'s session is recorded by the peer.

`vigil audit verify` checks the chain and prints the first broken row. It exits with 1 when there
is one, and with 2 when the log cannot be read. What that does and does not prove:

- It finds a row that was edited, and a row that was deleted before the last one.
- It does **not** find rows deleted from the end, or a deleted `fleet.db`: what is left is a valid,
  shorter chain.
- It does **not** find a chain that was made again. The hashes have no secret, so anything that runs
  as your user can change a row and compute every hash after it.

With the live view on and `[hub]` set, each row is also sent to the hub as an `audit.recorded`
event, with who asked, its number, and its hash, but without the review and suggestion numbers. That
copy is what shows the last two: a row the hub has already received cannot be changed or cut on the
machine without the two differing. It proves nothing about rows the hub never got. A compromised
machine can withhold a row, change it before it is sent, or send ones it made up, under its own name
only. Rows written with the live view off are not sent, then or later.

vigil does not compare the two for you yet. `vigil audit verify` prints the number of rows and the
last hash. On the hub, in vigil's data folder, this prints the newest ones it has from a machine
(`vigil.audit.seq` is the row's number):

    sqlite3 -readonly fleet.db "SELECT observed_at, attrs FROM events
        WHERE name = 'audit.recorded' AND machine = 'laptop' ORDER BY seq DESC LIMIT 5"

## Handing a task to a worker

A Claude Code session, the lead, can hand a bounded task to another agent, the worker, and review
what it did. The worker is [Antigravity CLI](#antigravity-cli) (`agy`), signed in on this machine.
It is off by default. **No real hand-off has been made with this version yet**: the tests use a
stand-in for `agy`. To turn it on, install what the
[sandbox](#containment-of-a-delegated-worker) needs, and add this to the config:

    [server]
    loopback_actions = "login"

    [delegate]
    enabled = true

    [[delegate.allow]]
    repo = "~/src/example"
    harnesses = ["antigravity"]
    commands = ["ls", "git status", "git diff", "git add", "git commit", "pytest"]

Then tell the lead about these commands, in its `CLAUDE.md` for example:

| Command | What it does |
| --- | --- |
| `vigil delegate run --kind tests < task.md` | Hands over the task on standard input (or in `--file`), waits, and prints the result. The lead should run it in the background: Claude Code wakes it when the command ends. `--kind` is `tests`, `refactor`, `docs`, `review`, `research`, or `other`. |
| `vigil delegate status [ID]` | Lists the hand-offs, or shows one. |
| `vigil delegate take ID` | Makes the branch `delegate/ID` from the work. It merges, pushes, and checks out nothing. |
| `vigil delegate discard ID` | Deletes the work. |
| `vigil delegate answer ID REQUEST` | For you, at a terminal: shows what the worker asks for, and lets you allow or deny it, once. |
| `vigil delegate policy` | Prints what the config allows, and the hash of it. |

**What happens.** The worker gets a fresh copy of the repository at `HEAD` (or `--revision`),
without uncommitted changes. When it is done, vigil fetches its commits into the hidden ref
`refs/vigil/delegations/ID` and measures them there. The result is a marked block with what vigil
measured, and with one text by the worker, `worker_summary`. Whether tests pass is the worker's
claim until somebody runs them. Work that is neither taken nor discarded is deleted after 14 days.
The exit status is 0 for a finished run, 1 for one that failed, timed out, or was cancelled, and 2
when vigil refused to start one.

**What the worker may do.** It reads and edits the files of its copy without waiting for you (its `.git` folder is not among them). A command on the list runs
without asking, when it is one plain command: one with shell syntax, even inside quotes, is never on
the list. Everything else waits for you: `vigil delegate run` says so, and with the
[live view](#live-view-experimental) on it is under [what needs you](#what-needs-you). A request
that vigil does not understand is refused. After a denial the worker is asked to go on without it,
at most three times.

**What is kept.** The task, the log, and the result stay in vigil's data folder on this machine, in
files that only you can read, and are deleted with the work. Every step is in the
[audit log](#audit-log), with the hash of the policy. With the live view on, the worker is a line
under the lead's, and a hub gets the events of it: names, ids, counts, times, and the SHA-256 of the
task. It never gets the task, its title, the summary, or a request. Upgrade the hub first: one that
is older drops the event that holds the hash.

**Where there is no boundary.** vigil limits a worker, and not everybody else:

- **Anything that runs as you can do what vigil can.** It can edit the policy, run `agy` itself, and
  write to vigil's records. The hash of the policy and the hub's copy of the audit log make that
  visible, and do not prevent it.
- **The list of commands is no boundary.** A worker that may run your tests can run any code, because
  it can write a test. The sandbox is what limits it, and is as strong as bubblewrap and the kernel.
- **A sign-in in the desktop's keyring does not reach a worker.** It gets `agy`'s sign-in files, and
  no session bus. When `agy` has put its sign-in in the keyring, sign in again where it finds none:
  `env -u DBUS_SESSION_BUS_ADDRESS -u XDG_RUNTIME_DIR agy login --no-browser`.
- **A worker has its sign-in files and the network.** It can read the first, and send what it can
  read to anyone, your repository included. It reaches your local network, and services on this
  machine that listen on every address.
- **The lead is not confined.** What it does with a result is up to Claude Code's permissions and
  your review. The result says that it is no message from you, and a lead can still fall for it.
- **That `answer` needs a terminal is a speed bump.** A determined program can fake one.
- **The hub and its access proxy can read all that the hub holds.** That is why events hold no text.

A hub does none of this: every one of these commands is refused there.

### Scorecard

`/scorecard` answers whether handing work off is worth it: a table with a row for each harness,
model, and kind of task (`--kind`), over the last 30 days (or 7, 90, or 365), and the same rows at
`GET /api/v1/scorecard` (see the [API](#api)). An `observe` credential may read both.

Each finished run that was handed off is in one column:

- **Taken:** you or the lead ran `vigil delegate take`, whatever the run did.
- **Failed:** it did not finish (it failed, timed out, or was cancelled), and was not taken.
- **Discarded** or **expired:** it finished, and the work was thrown away or left for 14 days.
- **Open:** it finished, and nothing is decided yet.

"Taken" is what was declared. vigil does not check whether the commits reached the default branch.
A row also has the median and total time from start to end (with the time a request waited for
you), tokens in and out, and the requests that were denied. It shows counts, and percentages too
from 10 runs on. What vigil does not know is shown as `unknown`, not as zero: tokens of a worker
that reported none, and the model, which no worker reports today. There is no cost in money.

The page is made from the summaries that outlive a run's events, so it needs the
[live view](#live-view-experimental) on (`fleet.enabled`), which is also what records a hand-off. A
hub shows the hand-offs of all its machines, from what they sent.

## Containment of a delegated worker

A worker that may run your tests can run any code, so a worker runs in a sandbox. vigil starts none
on a machine where the sandbox does not start: there is no mode without it.

It needs [bubblewrap](https://github.com/containers/bubblewrap) 0.10 or later,
[passt](https://passt.top/) (for its program `pasta`), and a kernel that allows unprivileged user
namespaces. As root:

    emerge --ask sys-apps/bubblewrap net-misc/passt     # Gentoo
    pacman -S bubblewrap passt                          # Arch
    apk add bubblewrap passt                            # Alpine

`vigil doctor` then says `containment works`, or what is wrong.

| Hidden from a worker | Still there |
| --- | --- |
| Your home folder: SSH keys, `~/.claude`, other agents' folders, other repositories, and vigil's config and data | The workspace, a copy of one repository, which it can write to |
| Your settings, skills, MCP servers, and saved permissions for the worker's own harness: each run gets an empty folder in their place | **The harness's sign-in files**, read-only. A worker can read them |
| The container socket, `/run`, `/var`, and the machine's `/tmp` | `/usr`, and what every user can read in `/etc`, read-only |
| Your environment variables, but for your login name, language, and time zone | **The network**: the internet and your local network. A worker can send what it can read to anyone |
| Services on this machine's `127.0.0.1` | Services on this machine that listen on every address |
| Under WSL2, the Windows drives and Windows programs | |

The row about `127.0.0.1` has not been checked on a real machine yet, and it does not replace
[the login on this machine](#a-login-on-this-machine), which `delegate.enabled` needs. The sandbox
filters no system calls, so it is as strong as the kernel's namespaces. To see for yourself, run
this in a checkout of the repository. It starts no agent, and its output names nothing of yours:

    .venv/bin/python scripts/manual/probe_sandbox.py

## Joining from a phone

Every session vigil starts gets `--remote-control`, so you can carry on with it in the Claude app
or at claude.ai from your phone. With [remote access](#remote-access) on, open vigil on the phone:

- **Open** appears on a live session that has a Remote Control link for its current run, and goes
  straight to it. At the desk the same link is labelled **Open in Claude**.
- **Resume** from the phone starts the session (if it is not running), waits for its link and
  opens it. A session that is already live with a link is opened, nothing is started.
- **Restart with Remote Control** is offered when Resume is refused because the session is running
  in the background without a link. It is a second step with a warning: restarting stops the
  session (`claude stop`) and interrupts anything it is doing, and a session that is working
  right now says so. Only after you confirm does vigil stop it and start it again with
  `--remote-control`, then open the link as Resume does. A session open in a terminal is never
  stopped; type `/remote-control` in that terminal to make it joinable.
- **Started as a copy.** A session that was itself started in the background keeps its own saved
  options: resumed with flags (`--remote-control` among them), Claude Code starts a copy of it
  under a new id, with its own transcript, and leaves the original stopped. Restart with Remote
  Control on such a session therefore always brings back a copy. vigil follows the session that
  actually started, so the link and the attach command are the copy's, and the page says
  "Started as a copy (<job id>): this background session keeps its own options." A session that
  was started in a terminal or with `-p` is resumed under its own id.

## Starting a session from another tool

A tool that knows which project a prompt belongs to (a dashboard, say) can hand the prompt to
the vigil on the machine that has the project, instead of only offering a Copy button. It sends
the person's browser to that vigil's confirm page:

    http://laptop.example.com:7787/start?project=github.com/owner/repo&prompt=Fix%20the%20flaky%20test&model=opus&effort=high

| Parameter | Meaning |
| --- | --- |
| `project` | A project key as vigil shows it (`GET /api/v1/projects`): the new session starts in the folder of that project's newest indexed session. A key that starts with `~/`, as a [hub](#what-the-hub-holds) serves one, means a folder under your home folder. Or an absolute folder, which must be exactly the folder of an indexed session. |
| `prompt` | The new session's first message: at most 4000 characters, no control characters but newline and tab (Unicode's bidirectional controls count as control characters, since they make text show in another order than it is read), and not starting with `-`. |
| `model`, `effort`, `name` | Optional: `--model`, `--effort` and `--name`, checked like every flag vigil adds (`vigil.flags`, against the installed `claude`). |

The page starts nothing. It shows the folder, the flags (with `resume.default_flags` and
`--remote-control`) and the whole prompt, with one **Start** button. Start launches it the way
vigil starts any new session (`claude --bg`, else tmux), with the prompt as the last argument
after `--`, never through a shell, and answers as Resume does: the Remote
Control link from another device, a terminal at the desk. When vigil will not start it (unknown
project, a folder no indexed session ran in, a folder that is gone, a refused prompt or flag),
the page says why and shows the prompt to copy by hand.

vigil does not store or log the prompt: it is not written to the index, the config or a log line
(`vigil serve` drops the query strings of `/start` and `/login` from its access log). Like any first message, it
is in the new session's transcript, which Claude Code writes and vigil indexes as usual. It is in
the page's URL, so it is also in the browser's history and in the log of any proxy in between.

Start takes only a request from a person's browser: this machine, or another device signed in
with the login cookie or through Cloudflare Access, each with the page's own `Origin`. A bearer
token or an Access service token gets 403, so a script cannot start a prompted session without
someone confirming it. The page cannot be framed by another site.

A hub runs nothing, so `/start` is 404 there. A tool that reads the hub gets each machine's own
address from `GET /api/v1/machines` (`machine_url`, from the hub's `[[machines]]` `url`) and
builds `<machine_url>/start?...` itself. That address has to be reachable from the browser, as
for [Resume on a machine](#resume-on-a-machine).

## Peers

With vigil on several machines, one of them can list every machine's sessions in one place. Turn
on [remote access](#remote-access) on each machine to be listed (a token and an address the
others can reach, with that address or name in its `server.allowed_hosts`), then tell the
machine you browse from about them:

    machine = "laptop"

    [[peers]]
    name = "desktop"
    url = "http://desktop.example-tailnet.ts.net:7787"
    token_file = "~/.config/vigil/desktop.token"

Copy each peer's token into its own file on this machine, readable by you only
(`chmod 600`). The sessions page then shows a **Machine** column: this machine's sessions under
`machine` (or its host name), each peer's under the peer's `name`. Search, the project filter and
"include archived" apply to every machine. A peer's session opens a detail page here, built from
what the peer sent; its label and note are edited on the peer itself.

- **Fetching.** vigil asks each peer for its sessions (`GET /api/v1/sessions`) when a page lists
  them, all peers at once, and reuses the answer for 10 seconds. Connecting to a peer, and waiting for it to answer,
  each time out after 3 seconds.
- **Offline peers.** The last sessions fetched from each peer are kept in the data folder
  (`$XDG_DATA_HOME/vigil/peers/<name>.json`, mode 0600; it holds no token). When a peer cannot be
  reached, its last-known sessions are shown marked **stale**, with the reason and when they were
  fetched, and it is tried again after 30 seconds.
- **Resume** on a peer's session is forwarded to that peer (`POST /sessions/{id}/resume` with its
  token), which starts the session there. Since the request comes from another machine, the peer
  opens no terminal: it answers with the session's Remote Control link (a phone goes to it; at the
  desk the page shows it) and the attach command to run on that machine (over SSH, say).
- **Restart with Remote Control**, **Review** and the review suggestions' buttons on a peer's
  session are forwarded the same way and carried out by the peer, with the peer's own checks.
- **Tokens.** A peer's token is read from its `token_file` when needed and sent only to that
  peer's `url`, in an `Authorization: Bearer` header. vigil does not follow redirects, and ignores
  proxy settings and `.netrc` for these requests, so the token cannot be passed on to another
  host. Anyone who can use this vigil (from this machine, or remotely with its token) can do
  through it everything the peers' tokens allow.
- **What a token allows.** A machine's token lets whoever holds it do on that machine everything
  its own pages can, so give a peer's token only to a vigil whose users you would let sit at that
  machine:
  - **Resume** its sessions.
  - **Restart with Remote Control**, which stops a background session there with `claude stop`.
  - **Review** a session, which runs `claude -p` there and spends that machine's Claude usage (up
    to its `review.max_budget_usd` per review).
  - **Always use**, which edits `resume.default_flags` in that machine's vigil config file.
  - **Show change** and **Apply**, which write `CLAUDE.md` or `.claude/settings.json` in that
    machine's project folders.

Peers do not list each other's peers: each one serves only its own sessions, so two machines may
list each other. Over plain `http://` the token crosses the network in the clear, which is fine
over Tailscale (encrypted already); anywhere else, use an `https://` URL.

## Hub

A **hub** is a vigil that lists the sessions of all your machines in one always-on place. Each
machine pushes a snapshot of its recent sessions (and a heartbeat every minute) to the hub, which
keeps the last snapshot of each one, so a machine that is asleep or off still shows, marked
**stale**. Other tools read the hub through the same `/api/v1` as any vigil (`/api/v1/sessions`,
`/api/v1/machines`), and a browser gets the sessions page with a Machine column. The hub is meant
to sit on a small server and be reached from anywhere, for instance through a Cloudflare Tunnel
with [Cloudflare Access](#remote-access) in front.

A hub is not another place to work. It indexes nothing itself, has no Claude home, never runs
`claude` (no Resume, Restart, Review or Apply on it; those pages answer 404), and never connects
to a machine: machines connect to it. It differs from [peers](#peers) in direction (peers are
fetched on demand by a machine that can reach them, a hub is pushed to) and in credentials: a
machine's `push` token can only store that machine's sessions, where a peer's token can do
everything its vigil can. A machine can have peers and push to a hub at once.

### Install a hub on Alpine

[`deploy/alpine/`](deploy/alpine/) installs a hub on Alpine Linux with OpenRC. Alpine before 3.24
has an older Python than the 3.14 vigil needs, so the script installs `uv`, has it fetch a standalone
CPython 3.14 for musl into `/opt/vigil/python`, and builds a venv in `/opt/vigil/venv`. From a
clone of this repository, as root (`--dry-run` prints what it would do and changes nothing):

    sh deploy/alpine/install.sh --dry-run
    sh deploy/alpine/install.sh

It creates the system user `vigil`; `/etc/vigil` (root:vigil, 0750) with a placeholder
`config.toml` copied from `config.example.toml` when there is none; `/var/lib/vigil` (vigil, 0700)
for the data; and `/etc/init.d/vigil`, which runs `python -m vigil serve` as `vigil` with
`XDG_CONFIG_HOME=/etc` and `XDG_DATA_HOME=/var/lib`. Run it again to upgrade: it replaces the code,
keeps the config and the data, and restarts the service if it is running. Installed from a git
checkout without changes, it records the commit in `/opt/vigil/COMMIT`, which `/healthz` reports;
otherwise it removes that file. `--from` takes another checkout or a pip requirement, e.g.
`--from 'vigil-sessions @ git+https://github.com/SDNick484/vigil'`. A first install starts
nothing. Edit the config first (below), then:

    rc-update add vigil default
    rc-service vigil start
    curl -s 127.0.0.1:7787/api/v1/health      # "mode":"hub"

The log is `/var/log/vigil.log`. Any placeholder left in the config will fail or lock you out,
so replace them all.

### Deploy a hub with ha-deploy

[ha-deploy](https://github.com/SDNick484/ha-deploy) can keep a hub at the newest green commit of
`main`: in release mode it builds each merge into `/opt/vigil/releases/<commit>`, points
`/opt/vigil/current` at it, restarts the service, and puts the previous release and its data back
if `/healthz` does not report the new commit. [`deploy/app.toml`](deploy/app.toml) tells it how. It
needs an Alpine whose own `python3` is 3.14 or newer (3.24 is), because a release runs on that one.

Install the hub [as above](#install-a-hub-on-alpine) first, and get it running with your config:
ha-deploy never touches `/etc/vigil`. Then add a line to `/etc/ha-deploy/projects.conf` on the host:

    vigil name="vigil hub" mode=release repo=SDNick484/vigil src=/srv/apps/vigil dest=/opt/vigil service=vigil user=vigil health=http://127.0.0.1:7787/healthz checks="gate,release"

`src` is a clone of this repository owned by the `deploy` user. `checks` names the CI jobs that must
have passed: `gate` is the tests, and `release` rehearses a deploy and a rollback in a container with
the real deployer. Every other check that ran on the commit must have passed too. Then, once, as root:

    rc-service ha-deploy reload
    su -s /bin/sh deploy -c 'cd / && ha-deploy adopt vigil'
    curl -s 127.0.0.1:7787/healthz            # the commit it was running, now from a release

`adopt` builds the commit that `/healthz` reports; add `--sha <commit>` if it reports none, or if
that commit is older than `deploy/app.toml`. A change to the documentation or the tests alone is not
deployed, so the hub can rightly report an older commit than the head of `main`. A rollback also puts
`/var/lib/vigil` back as it was just before the deploy; each machine pushes its sessions again at its
next heartbeat.

From then on `deploy/alpine/install.sh` refuses to run, because the service would not use what it
installs. The plain install stays in `/opt/vigil` as the way back, with its own Python. To go back
to it, as root:

    su -s /bin/sh deploy -c 'cd / && ha-deploy hold vigil --reason "plain install"'
    rm /opt/vigil/current
    rc-service vigil restart                  # the copy install.sh last put there
    sh deploy/alpine/install.sh               # or, from a checkout, a newer one

Config and data are the same ones throughout. Remove the line from `projects.conf` if you mean to
stay. To return to ha-deploy instead, still as root:

    su -s /bin/sh deploy -c 'cd / && ha-deploy reset vigil && ha-deploy adopt vigil && ha-deploy release vigil'

**When Alpine's Python moves to a new minor version** (3.14 to 3.15, with an Alpine upgrade), the
releases built before no longer start: their Python is a copy that loads the system's library and
standard library, and those are gone. A hub that is running usually keeps answering until it is
restarted, so upgrade when you can finish the job. The next commit that is deployed is built with the
new Python and works, but until then neither the current nor the previous release starts. To rebuild
the one that was running, as root:

    commit=$(sed -n 1p /opt/vigil/current/COMMIT)
    su -s /bin/sh deploy -c 'cd / && ha-deploy reset vigil'
    rc-service vigil stop
    rm -r "/opt/vigil/releases/$commit"
    su -s /bin/sh deploy -c "cd / && ha-deploy adopt vigil --sha $commit"

Or go back to the plain install, which has its own Python, with the steps above.

### The hub's config

`/etc/vigil/config.toml` (names below are placeholders; see
[`config.example.toml`](deploy/alpine/config.example.toml)):

    mode = "hub"

    [hub_mode]
    public_url = "https://hub.example.com"

    [[machines]]
    name = "laptop"
    url = "http://laptop.example-tailnet.ts.net:7787"

    [server]
    bind = "127.0.0.1"
    allowed_hosts = ["hub.example.com"]

`mode = "hub"` turns hub mode on; `public_url` is the address the hub's pages are reached at (for
`resume_url`). Each `[[machines]]` entry names a machine allowed to push: a push for any other
name is refused. Its `url` is that machine's own vigil, used only to build the "Resume on laptop"
link (the hub never connects to it); leave it out if the machine is not reachable from where you
browse. The rest of the table, `hub_mode.stale_after` included, is in
[Configuration](#configuration). The hub binds `127.0.0.1` for the tunnel's connector to reach;
credentials for it are set up below.

### Push from a machine

On each machine, give vigil the name the hub knows it by (the `name` of its `[[machines]]` entry)
and the hub to push to. With `[hub]` set, `vigil serve` pushes the machine's sessions when they
change, at most every 5 seconds, a heartbeat every minute, and backs off (5 seconds, doubling to
5 minutes) while the hub cannot be reached. The machine's serving carries on regardless.

    machine = "laptop"

    [hub]
    url = "https://hub.example.com"
    access_client_id = "0123abcd.access"
    access_secret_file = "~/.config/vigil/hub-secret"

`machine` must be 1 to 63 letters, digits, `-` and `_`. For a hub that is not behind Access, use a
`push` token instead of the last two keys: `token_file = "~/.config/vigil/hub.token"`, a file
holding the token the hub lists in `[[server.tokens]]` with `scope = "push"` and
`machine = "laptop"` (see [Scopes](#remote-access)). Give one credential or the other. Both files
must be mode 0600 and are sent only to `hub.url` (no redirects, no proxy settings). `vigil serve`
shows the last push, and the last error, under `hub` in `GET /api/v1/health`.

### What the hub holds

For each machine the hub keeps the last snapshot it pushed: for every listed session its ids,
times, message count, models, Claude Code version, state, Remote Control links, project, folder,
branch, transcript path, and whether it is pinned or archived, and by default the text too. Whoever
runs the hub, and a proxy in front of it that reads the traffic (Cloudflare Access does), can read
all of it. `hub.share` says how much text goes:

| `hub.share` | Titles (`title`, `label`, `name`) | Snippets (`first_prompt`, `last_user`, `last_assistant`) and your `note` |
| --- | --- | --- |
| `"snippets"` (default) | sent | sent, at most 500 characters each |
| `"titles"` | sent | withheld |
| `"none"` | withheld | withheld |

    [hub]
    share = "titles"

What is withheld never leaves the machine. Restart `vigil serve` after a change: the next
snapshot replaces what the hub holds for this machine.

At every level, project, folder, branch, and transcript path are sent, and every string of a
session but its ids, machine name, times, states, and Remote Control links is scrubbed first: your home folder's path becomes `~`,
and text that looks like a credential (a known key prefix, a private key header, or a long
random-looking token) becomes `[redacted]`.

**The scrubber lowers risk. It does not make free text safe.** It knows shapes, not meaning: a
password made of words, a short secret, a key of a kind it does not know, a secret the 500
character cut left only the start of, a customer's name, or another home folder (the Windows one
under `/mnt/c/Users` in WSL, say) all pass. It can also redact something harmless, such as a long
digest. If that matters, use `"titles"` or `"none"`, and remember that titles, folder names, and
branch names are free text too. This is why the [live view](#live-view-experimental)'s events
carry no free text at all, and `hub.share` does not change them.

### The map on the hub

By default no file name leaves the machine this way. To see a repository's [map](#map) at `/map` on
the hub, also from a phone or while the machine is off, list its top folder in the machine's config
file and restart `vigil serve`:

    [hub]
    maps = ["~/src/example-app"]

    [fleet]
    enabled = true

| Sent, for a listed repository only | Never sent |
| --- | --- |
| The folder's name | Its path, or anything about a repository that is not listed |
| The names of the files that git lists, from the top folder, with their sizes, and which are not committed | An ignored file such as `.env`, a file outside the repository, and a name that looks like a credential: not even that an agent used it |
| For each use of such a file: when, which agent and call, whether it was read, searched, edited, created, or deleted, the lines, the file's number of lines, and whether it succeeded | File contents, search patterns, and commands |

**Git also lists a file that is neither tracked nor ignored, so its name is sent.** Add what should
stay private to `.gitignore`. `hub.share` has no part in this. All worktrees of a repository count
as the one you list; a submodule is a repository of its own.

- The hub deletes what it has after 24 hours, and keeps it out of the deploy snapshots. Whoever runs
  the hub, and a proxy in front of it that reads the traffic, can read it until then. A page or a
  program needs `observe` or `full`.
- Take a folder off the list and restart, and the hub deletes it with the machine's next message.
  Turning touches or the live view off does the same. A machine that is off sends no message: its
  data goes with the 24 hours.
- A file made since the last look at the repository, which is at most once a minute, shows up with
  the next one.
- A repository of more than 20,000 files is not sent. `vigil doctor` warns about a folder that is no
  repository, and `hub.maps` in `GET /api/v1/health` says why one is not sent.
- **Upgrade the hub before the machines.** An older hub does not take maps, and the machine tries
  again every 5 minutes.

### Cloudflare Access setup

With a Cloudflare Tunnel publishing the hub as `hub.example.com`, Access decides who gets in and
the hub checks that it did ([Behind Cloudflare Access](#remote-access) says how the check works).
In the Cloudflare Zero Trust dashboard:

1. Create a **self-hosted application** for `hub.example.com`. Copy its **AUD tag**.
2. Add a **policy** that allows your email (action *Allow*), and a second policy for the machines
   with action *Service Auth* (it lets a service token through without a sign-in).
3. Create one **service token** per machine. Keep each one's client ID (`<id>.access`) and secret:
   the secret is shown once.

Then in the hub's config (placeholders):

    [server.access]
    team_domain = "example-team.cloudflareaccess.com"
    aud = "the-application-aud-tag"
    emails = ["author@example.com"]

    [[server.access.service_tokens]]
    client_id = "0123abcd.access"
    scope = "push"
    machine = "laptop"

`team_domain` is your Zero Trust team domain, `aud` the tag from step 1, and `emails` the people
who may browse the hub. Each service token's client ID goes into a
`[[server.access.service_tokens]]` entry with `scope = "push"` and its `machine`: it then has no
use for any other machine's name. The secret goes into the file `hub.access_secret_file` of that
machine (`chmod 600`). Once `[server.access]` is set, a proxied request needs a valid assertion;
a bearer token is not accepted in its place.

### Scopes

| Who | Credential | Scope | May |
| --- | --- | --- | --- |
| You, in a browser | Access sign-in, email in `server.access.emails` | `full` | Browse the hub's pages: sessions list, session pages, `/api/v1`. Not ingest. |
| A machine | Access service token, or a `[[server.tokens]]` token, with its `machine` | `push` | `PUT /ingest/{name}/sessions`, and `POST` to `/ingest/{name}/heartbeat`, `/ingest/{name}/events`, and `/ingest/{name}/map`, for that machine only. |
| A reader (a dashboard, a script) | Access service token with `scope = "read"`, or a `read` `[[server.tokens]]` token | `read` | `GET` and `HEAD` on `/api/v1/*` only. |
| A viewer (a wall display) | Access service token with `scope = "observe"`, or an `observe` `[[server.tokens]]` token | `observe` | `GET` and `HEAD` on the pages, `/live`, and `/api/v1/*`. Nothing that changes anything, and not ingest. |
| A monitor | None (vigil asks for none; what is in front of it may) | none | `GET` and `HEAD` on `/healthz` only. |
| A program on the hub itself | None: requests from `127.0.0.1` | `full` | Everything but ingest. |

Anything outside a credential's scope gets 403 naming the scope it needs. A reader needs no page
access:

    curl -s -H "CF-Access-Client-Id: $CLIENT_ID" -H "CF-Access-Client-Secret: $CLIENT_SECRET" \
        'https://hub.example.com/api/v1/sessions?machine=laptop'
    curl -s -H "CF-Access-Client-Id: $CLIENT_ID" -H "CF-Access-Client-Secret: $CLIENT_SECRET" \
        https://hub.example.com/api/v1/machines

`/api/v1/sessions` lists every machine's sessions, with `machine`, `stale`, `received_at`,
`open_url`, `resume_url` and `machine_url` set; `/api/v1/machines` lists the machines with when
each was last heard from and whether it is stale. Add a service token with `scope = "read"` (no
`machine`) to `[[server.access.service_tokens]]` for such a reader, or for a client that does not
come through Access, a `read` token in `[[server.tokens]]`. The Access policy for the reader's
service token must allow it (*Service Auth*) like the machines'.

### Monitor a hub

Point an uptime check at `https://hub.example.com/healthz`. It answers 200 without credentials,
says which commit the hub runs, and does not depend on the Access keys being reachable:

    curl -s https://hub.example.com/healthz
    {"status":"ok","commit":"0123456789abcdef0123456789abcdef01234567"}

After an upgrade, compare `commit` with the one you installed (`git rev-parse HEAD` in the
checkout). The check must use a name in `server.allowed_hosts`, and `GET` or `HEAD`; the path is
`/healthz` exactly.

vigil letting the check in is only half of it: a proxy in front (such as Cloudflare Access) turns
the monitor away before vigil sees it, and must let it through on its own. In the Zero Trust
dashboard, either:

- add a second self-hosted application for `hub.example.com` with the path `healthz`, and a policy
  with action *Bypass* that includes everyone. Anyone can then read the status and the commit, and
  nothing else: the rest of the hub stays behind the first application; or
- keep `/healthz` behind Access, and give the monitor a service token of its own (action *Service
  Auth*), sent as `CF-Access-Client-Id` and `CF-Access-Client-Secret`. It needs no entry in the
  hub's config, and without one it can read `/healthz` only.

### Resume on a machine

A hub cannot resume anything, so its session page hands off. For a session on `laptop`, the page
offers, as the session allows:

- **Join the running session**, the session's Remote Control link, when it is live and has one
  (a machine marked stale offers none, since the link is old).
- **Resume on laptop**, a link to that machine's own vigil (`machines[].url`), which then offers
  its normal Resume. It needs you to reach that address from where you are browsing, over
  Tailscale for instance.
- **Analysis on laptop**, a link to that session's analysis page on the same machine. It needs the
  same reach and a login; see [Opening a machine's pages from the hub](#opening-a-machines-pages-from-the-hub).
- **Last Remote Control link**, which works only if the session is still running.
- **The command** `cd <folder> && claude --resume <id>` with a Copy button, to run on the
  machine.

The login cookie vigil sets when a browser signs in with a `full` token (a hub reached directly,
not through Access, which needs no vigil login) is `SameSite=Lax`, so following a link from the
hub to a machine's vigil, or from another site to a vigil you are signed in to, opens it signed in
instead of at the login page, which a stricter cookie would not allow on a cross-site navigation.
State-changing requests still need the page's own `Origin`, so another site cannot act with the
cookie.

### Opening a machine's pages from the hub

The hub shows each machine's sessions but keeps nothing of their analysis: that stays on the
machine that ran the session. So the hub's session page, and each row of its list, link to the
machine's own vigil: **Resume on laptop** and **Analysis on laptop** (`/sessions/<id>/analysis`).
Both links open in your browser, so the machine has to be reachable from the computer you browse
from, and it has to accept a login. Neither link shows if the machine's `[[machines]]` entry has
no `url`. This section sets that up with placeholder names; use your own.

**On each machine** (`laptop` here), in its config file:

    [server]
    bind = "0.0.0.0"
    token_file = "~/.config/vigil/token"
    allowed_hosts = ["laptop.example.com"]

`bind = "0.0.0.0"` listens on every interface. `token_file` holds a token of at least 32
characters that only you can read (mode 0600); make one as shown under
[Remote access](#remote-access). `allowed_hosts` names the host name the other machines use for
this one (the `Host` header, without the port). Requests from the machine itself, to `127.0.0.1`,
still need no token. Restart vigil so it reads the file: the same way you started it (see
[Run](#run)), for instance `rc-service --user vigil restart` for the OpenRC user service or
`systemctl --user restart vigil` for systemd. On Gentoo with OpenRC, and on any Linux machine
with a host firewall, also allow inbound TCP 7787 (or your `port`) from your LAN.

**On the hub**, in each machine's entry, the address you browse to:

    [[machines]]
    name = "laptop"
    url = "http://laptop.example.com:7787"

Restart the hub after editing its config. The hub never connects to that address itself; only
your browser does.

**The first visit** from another computer shows vigil's login page. Paste the token from the
machine's `token_file` (a `full` token, as that one is). vigil then keeps you signed in for 30
days, and later links from the hub open straight into the page.

**Windows 11 with the machine running in WSL2 (mirrored networking).** Windows does not let other
computers reach a port inside WSL2 by default. Everything below is done on the Windows side of the
desktop (`desktop.example.com` here), not inside Linux. It needs Windows 11 22H2 or later.

1. Turn on mirrored networking. Press the Windows key, type `Terminal`, and open it (an ordinary
   window is enough for this step). Its first tab is normally PowerShell, whose prompt starts with
   `PS C:\`. Run:

       notepad "$env:UserProfile\.wslconfig"

   Notepad asks whether to create the file if it does not exist yet; answer yes. Make sure it
   holds these two lines (add the `[wsl2]` heading only if there is none), save, and close it:

       [wsl2]
       networkingMode=mirrored

   The Start menu's **WSL Settings** app can set the same thing. Then, in the same PowerShell tab,
   stop WSL so the change takes effect, wait about 8 seconds, and start your Linux distribution
   again (open it from the Start menu or the Terminal's drop-down list), then start vigil in it:

       wsl --shutdown

2. Open an administrator PowerShell. Press the Windows key, type `Terminal`, right-click
   **Terminal** in the results, choose **Run as administrator**, and answer **Yes** to the
   prompt. If the new window's first tab is not PowerShell, click the down arrow next to the `+`
   at the top and choose **Windows PowerShell**. The title bar says "Administrator" when you have it.

3. Allow inbound TCP 7787 to the WSL virtual machine, with Microsoft's Hyper-V firewall rule. The
   long identifier is the fixed id Microsoft documents for WSL; copy it as it is:

       New-NetFirewallHyperVRule -Name vigil -DisplayName "vigil" -Direction Inbound -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -Protocol TCP -LocalPorts 7787

4. Check what is in force, in the same window:

       Get-NetFirewallHyperVRule -VMCreatorId '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'
       Get-NetFirewallHyperVVMSetting -PolicyStore ActiveStore -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}'

   The first lists your `vigil` rule. The second shows `Enabled` and `DefaultInboundAction`;
   leave `DefaultInboundAction` alone unless you want every port of WSL open to the LAN (Microsoft
   gives `Set-NetFirewallHyperVVMSetting -Name '{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}' -DefaultInboundAction Allow` for that, and a single rule is the safer choice).

5. Test from another computer on the LAN (the laptop, say), not from the desktop:

       curl -sS -o /dev/null -w '%{http_code}\n' http://desktop.example.com:7787/login

   `200` means vigil answered. A timeout, or `Connection refused`, means something still blocks
   it, or vigil is not running and bound to `0.0.0.0` in WSL. (`curl -I` sends a `HEAD`
   request, which `/login` answers with `405`; that also proves the connection works.)

6. If step 5 still times out, Windows Defender Firewall on the Windows side may be dropping it too.
   In the same administrator PowerShell, add a rule for the private network profile (use `Any`
   instead of `Private` if the desktop's network is set to Public) and test again:

       New-NetFirewallRule -DisplayName "vigil" -Direction Inbound -Protocol TCP -LocalPort 7787 -Action Allow -Profile Private

   To take a rule away later, run `Remove-NetFirewallHyperVRule -Name vigil` or
   `Remove-NetFirewallRule -DisplayName "vigil"`.

These Windows commands follow Microsoft's pages
[Accessing network applications with WSL](https://learn.microsoft.com/en-us/windows/wsl/networking)
and [Configure Hyper-V firewall](https://learn.microsoft.com/en-us/windows/security/operating-system-security/network-security/windows-firewall/hyper-v-firewall).
They have not yet been run on a real desktop by the vigil author; if one fails, trust Microsoft's
current pages over this one.

**The risks, plainly.** vigil speaks plain HTTP, so on the LAN the token and the pages travel in
clear text: anyone who can watch the network can read the token and then do everything a `full`
token does, including resuming sessions. Anyone on the LAN can also reach the login page and keep
guessing. Use it only on a network you trust, keep the token long and random, and never forward
this port to the internet. To reach a machine from outside, use Tailscale or a reverse proxy with
HTTPS, as described under [Remote access](#remote-access).

## License

MIT. See [LICENSE](LICENSE).
