"""`vigil doctor [--json | --repair [--yes]]`: check that vigil can work here and say how to fix
what cannot.

Read-only: it looks at files, parses the recently changed transcripts for what the adapter does
not understand, runs `claude --version` and `--help`, asks 127.0.0.1 for `/api/v1/health`, has
SQLite check vigil's own databases, and starts the sandbox of a delegated worker to run `true` in
it. It changes nothing. Exit status 0 when no check is a problem,
else 1.

Only `--repair` writes: for each of vigil's databases that is damaged, a backup beside it and its
indexes built again (`vigil.index.health.repair`), after asking, and only while no vigil answers.
It is no control action of the audit log, which is in a file that may be the damaged one.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from vigil import paths, setup
from vigil.config import Config, ConfigError, load_config
from vigil.delegate import sandbox
from vigil.fleet.outbox import HUB
from vigil.harness import CLAUDE_CODE, Harness
from vigil.harness.adapters import claude_code, others
from vigil.harness.claude import cli as claude_cli
from vigil.harness.here import is_here
from vigil.index import health as stores
from vigil.index.db import to_db
from vigil.mounts import library_polls, watch_mode
from vigil.paths import config_home
from vigil.terminal import is_wsl, terminal_argv

Status = Literal["ok", "warning", "problem"]
_MARK: dict[Status, str] = {"ok": "ok     ", "warning": "warning", "problem": "PROBLEM"}
_MIN_PYTHON = (3, 14)
_FALLBACK_NOTE = " (using the defaults: the config did not load)"
DRIFT_DAYS = 7
"""How old a transcript may be, by its last change, to be read for drift."""
DRIFT_BYTES = 100_000_000
"""The most that is read for drift, newest files first; the newest is read whatever its size."""


@dataclass(frozen=True)
class Check:
    id: str
    status: Status
    message: str
    fix: str | None = None
    """How to put it right; every problem has one, a warning may."""


def _python() -> Check:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] >= _MIN_PYTHON:
        return Check("python", "ok", f"Python {version}")
    return Check(
        "python",
        "problem",
        f"Python {version}; vigil needs 3.14 or newer",
        "Install Python 3.14 (on Gentoo: emerge --ask dev-lang/python:3.14) and reinstall vigil "
        "with it (see Install in the README).",
    )


def _location(env: Mapping[str, str]) -> Check:
    vigil_bin = setup.vigil_executable()
    if vigil_bin is None:
        return Check(
            "vigil",
            "warning",
            "cannot tell where vigil is installed",
            "Run `vigil doctor` from the installed `vigil` command.",
        )
    folder = vigil_bin.parent
    if setup.on_path(folder, env):
        return Check("vigil", "ok", f"vigil is {vigil_bin}, in a folder on PATH")
    return Check(
        "vigil",
        "warning",
        f"vigil is {vigil_bin}, but {folder} is not on PATH",
        f'Add this line to ~/.bashrc (or your shell\'s equivalent): export PATH="{folder}:$PATH"',
    )


def _claude(env: Mapping[str, str]) -> list[Check]:
    folder = setup.claude_folder(env)
    if folder is None:
        return [
            Check(
                "claude",
                "problem",
                "claude was not found on PATH, so sessions cannot be resumed",
                "Install Claude Code, or add its folder to PATH (`command -v claude` in a "
                "terminal where it works tells you where it is). Indexing works without it.",
            )
        ]
    found = os.path.join(folder, "claude")
    caps = claude_cli.capabilities(found)
    if caps.version is None:
        return [
            Check(
                "claude",
                "problem",
                f"{found} did not answer `--version`",
                "Run `claude --version` yourself to see what is wrong with it.",
            )
        ]
    bg, attach = ("yes" if flag else "no" for flag in (caps.has_bg, caps.has_attach))
    message = f"claude {caps.version} at {found} (--bg: {bg}, attach: {attach})"
    if caps.has_bg and caps.has_attach:
        return [Check("claude", "ok", message)]
    return [
        Check(
            "claude",
            "warning",
            message,
            "This claude lacks `--bg` or `attach`; Resume falls back to tmux or shows the "
            "command. Upgrade Claude Code for the full Resume.",
        )
    ]


def _not_checked(check_id: str) -> Check:
    return Check(
        check_id,
        "warning",
        "not checked: the config did not load, and it may set this",
        "Fix the config first (see the config line).",
    )


def _claude_home(config: Config) -> Check:
    home = config.claude_home
    if not home.is_dir():
        return Check(
            "claude_home",
            "problem",
            f"{home} does not exist",
            "Run Claude Code once, or set `claude_home` in the vigil config.",
        )
    if not os.access(home, os.R_OK | os.X_OK):
        return Check(
            "claude_home",
            "problem",
            f"{home} is not readable",
            f"Give your user read access: chmod u+rx {shlex.quote(str(home))}",
        )
    return Check("claude_home", "ok", f"Claude home {home} is readable")


def _recent_drift(harness: Harness) -> tuple[Counter[str], int, int]:
    """What the adapter does not understand in the transcripts changed in the last `DRIFT_DAYS`
    days, by name; how many files were read; and how many more there were than `DRIFT_BYTES`
    allows. A file that cannot be read is passed over."""
    since = time.time() - DRIFT_DAYS * 86_400
    recent = []
    for source in harness.sources():
        try:
            status = source.path.stat()
        except OSError:
            continue
        if status.st_mtime >= since:
            recent.append((status.st_mtime, status.st_size, source))
    drift: Counter[str] = Counter()
    read = total = 0
    for _, size, source in sorted(recent, key=lambda item: item[0], reverse=True):
        if read and total + size > DRIFT_BYTES:
            break
        try:
            drift += harness.parse(source, 0, machine="doctor").drift
        except Exception:  # noqa: S112 - one bad file must not hide the ones after it
            continue
        read += 1
        total += size
    return drift, read, len(recent) - read


def _claude_version(env: Mapping[str, str]) -> str | None:
    folder = setup.claude_folder(env)
    if folder is None:
        return None
    return claude_cli.capabilities(os.path.join(folder, "claude")).version


def _other_drift(harness: Harness) -> Check:
    """The same for a harness that vigil only observes."""
    program = harness.detect()
    return _drift(harness, None if program is None else program.version)


def _drift(harness: Harness, version: str | None) -> Check:
    is_claude = harness.id == CLAUDE_CODE
    name = "drift" if is_claude else f"drift_{harness.id}"
    try:
        drift, read, left = _recent_drift(harness)
    except OSError as error:
        return Check(name, "warning", f"transcripts could not be listed: {error.strerror}")
    verified = harness.verified
    unverified = version is not None and not verified.holds(version)
    installed = f"installed {version}" if version else "installed version not known"
    if unverified:
        installed += " (unverified version)"
    counts = ", ".join(f"{name}={count}" for name, count in sorted(drift.items())) or "none"
    skipped = f" ({left} older ones not read)" if left else ""
    message = (
        f"{harness.id}: {installed}, verified {verified.oldest} to {verified.newest}; drift "
        f"in {read} transcripts of the last {DRIFT_DAYS} days{skipped}: {counts}"
    )
    # Another harness may update itself, so that its version alone is nothing to act on.
    if not drift and not (unverified and is_claude):
        return Check(name, "ok", message)
    return Check(
        name,
        "warning",
        message,
        "vigil still works, and may miss what this version writes differently. Report the names "
        "above, or record a fixture for this version (see Format drift in the README).",
    )


def _watcher(config: Config, env: Mapping[str, str]) -> list[Check]:
    """How the service notices changed transcripts, and why. A hub has no watcher."""
    if config.mode == "hub":
        return []
    mode = watch_mode(claude_code(config.claude_home).root())
    if mode.narrow:
        how = "the watcher polls the running sessions, and scans everything every few minutes"
    elif library_polls(env):
        how = (
            "the watcher's library polls the whole projects folder, as it does under WSL2 unless "
            "WATCHFILES_FORCE_POLLING=false is set for the service"
        )
    else:
        how = "the watcher waits for file change notifications"
    return [Check("watcher", "ok", f"{how}: {mode.reason}")]


def _writable_target(path: Path) -> Path:
    """`path`, or the nearest folder above it that exists (where vigil would create it)."""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def _index() -> Check:
    folder = paths.data_dir()
    target = _writable_target(folder)
    index = paths.index_path()
    if index.exists():
        target = index
    if os.access(target, os.W_OK):
        return Check("index", "ok", f"index folder {folder} is writable")
    return Check(
        "index",
        "problem",
        f"{target} is not writable, so vigil cannot keep its index",
        f"Make it yours: chown -R $USER {shlex.quote(str(target))} (as the owner), or set "
        "XDG_DATA_HOME to a folder you own.",
    )


def _config() -> tuple[Config | None, Check]:
    path = paths.config_path()
    try:
        config = load_config()
    except ConfigError as error:
        return None, Check(
            "config",
            "problem",
            f"the config does not load: {error}",
            f"Fix or remove {path}; Configuration in the README lists every key.",
        )
    if path.is_file():
        return config, Check("config", "ok", f"config {path} loads")
    return config, Check("config", "ok", f"no config file ({path}); the defaults apply")


def _display_and_terminal(config: Config, env: Mapping[str, str], note: str) -> list[Check]:
    display = env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
    checks = [
        Check("display", "ok", f"a display is available ({display})")
        if display
        else Check(
            "display",
            "warning",
            "no display is visible to this process",
            "Normal for a service and over SSH. Resume then starts the session in the "
            "background and shows the `claude attach` command to run; use XDG autostart "
            "(`vigil setup --method autostart`) for windows.",
        )
    ]
    try:
        argv = terminal_argv(["claude", "attach", "00000000"], str(Path.home()), config.resume, env)
    except ValueError as error:
        checks.append(
            Check(
                "terminal",
                "problem",
                f"`resume.terminal_command` is not usable: {error}",
                "Fix `resume.terminal_command` in the vigil config (it needs {attach}).",
            )
        )
        return checks
    if argv is not None:
        checks.append(Check("terminal", "ok", f"Resume opens {argv[0]}{note}"))
    elif not display and not is_wsl(env):
        checks.append(
            Check(
                "terminal",
                "warning",
                "Resume opens no terminal: there is no display",
                "Run the command Resume shows, or start vigil from a desktop session.",
            )
        )
    else:
        checks.append(
            Check(
                "terminal",
                "warning",
                "Resume opens no terminal: none of the known ones is on PATH",
                "Install one (xterm, for example) or set `resume.terminal_command` in the "
                "vigil config.",
            )
        )
    return checks


def _port(port: int) -> Check:
    health = setup.probe_health(port)
    if health.state == "vigil":
        return Check("port", "ok", f"port {port} is answered by vigil {health.version}")
    if health.state == "free":
        return Check("port", "ok", f"port {port} is free (vigil is not running)")
    return Check(
        "port",
        "problem",
        f"port {port} is in use by something that is not vigil",
        "Stop that program, or set `port` in the vigil config.",
    )


# What the startup files say vigil is, as a path (first word of the command).
_PREFIXES: dict[setup.Method, str] = {
    "autostart": "Exec=",
    "systemd": "ExecStart=",
    "openrc": ': "${vigil_bin:=',
}
_OPENRC_BIN = re.compile(r'^\s*vigil_bin\s*=\s*"?([^"\n]+)"?\s*$', re.MULTILINE)


def _command_path(method: setup.Method, text: str, conf: str | None) -> str | None:
    """The program a startup file runs, as written there with `~`, `%h` and `${HOME}` expanded."""
    value: str | None = None
    for line in text.splitlines():
        if line.startswith(_PREFIXES[method]):
            value = line[len(_PREFIXES[method]) :]
            break
    if value is None:
        return None
    if method == "openrc":
        value = value.rsplit("}", 1)[0]
        if conf is not None and (override := _OPENRC_BIN.search(conf)):
            value = override[1]
    try:
        words = shlex.split(value)
    except ValueError:
        return None
    if not words:
        return None
    home = str(Path.home())
    return os.path.expanduser(words[0].replace("%h", home).replace("${HOME}", home))


def _startup(config_dir: Path) -> list[Check]:
    checks: list[Check] = []
    for method in setup.METHODS:
        path = setup.entry_path(method, config_dir)
        if not path.is_file():
            continue
        name = f"{method} ({path})"
        try:
            text = path.read_text()
            conf_path = config_dir / "rc" / "conf.d" / "vigil"
            conf = conf_path.read_text() if method == "openrc" and conf_path.is_file() else None
        except OSError as error:
            checks.append(Check(method, "problem", f"cannot read {name}: {error.strerror}"))
            continue
        command = _command_path(method, text, conf)
        if command is None:
            checks.append(
                Check(
                    method,
                    "warning",
                    f"{name} is installed, but its command could not be read",
                    "Run `vigil setup` to write it again.",
                )
            )
        elif not os.path.isabs(command):
            found = shutil.which(command)
            checks.append(
                Check(
                    method,
                    "warning",
                    f"{name} runs `{command}` without a folder, so it depends on the PATH of "
                    "the session that starts it" + ("" if found else " (not on this PATH)"),
                    "Run `vigil setup` to write the full path.",
                )
            )
        elif os.path.isfile(command) and os.access(command, os.X_OK):
            checks.append(Check(method, "ok", f"{name} runs {command}, which exists"))
        else:
            checks.append(
                Check(
                    method,
                    "problem",
                    f"{name} runs {command}, which does not exist",
                    "Run `vigil setup` to write the path of the vigil that is installed now.",
                )
            )
    if not checks:
        checks.append(
            Check(
                "startup",
                "warning",
                "no autostart entry or user service is installed; vigil does not start by itself",
                "Run `vigil setup`.",
            )
        )
    return checks


def _stores() -> list[Check]:
    """Each of vigil's databases that is there: whether it is damaged."""
    return [_store(path) for path in stores.databases() if path.is_file()]


def _store(path: Path) -> Check:
    name = f"store_{path.stem}"
    try:
        found = stores.check(path)
    except stores.CannotCheck as error:
        return Check(
            name,
            "problem",
            f"{path} could not be checked for damage ({error})",
            "See that you may read it and write to its folder, and that the disk it is on works.",
        )
    if not found:
        return Check(name, "ok", f"{path} is not damaged")
    return Check(
        name,
        "problem",
        f"{path} is damaged: {found[0]}",
        "Stop vigil, then run `vigil doctor --repair`, which makes a backup and builds the file's "
        "indexes again.",
    )


_FLEET_MAX_MB = 250
"""The size of `fleet.db` from which it is reported."""
_UNSENT_MAX = timedelta(days=14)
"""The age from which events the hub has not taken are reported."""


def _hub_maps(config: Config) -> list[Check]:
    """The repositories whose map goes to the hub; nothing without any."""
    if config.mode == "hub" or config.hub is None or not config.hub.maps:
        return []
    folders = config.hub.maps
    named = ", ".join(map(str, folders))
    if not config.fleet.keeps_touches:
        return [
            Check(
                "hub_maps",
                "warning",
                f"the map of {named} is not sent to the hub: vigil does not keep which files "
                "agents use",
                "Set `enabled = true` under [fleet], and no `touches = false` there.",
            )
        ]
    wrong = [str(folder) for folder in folders if not os.path.lexists(folder / ".git")]
    if wrong:
        return [
            Check(
                "hub_maps",
                "warning",
                f"not the top folder of a git repository, so no map of it is sent: "
                f"{', '.join(wrong)}",
                "Correct `maps` under [hub]: each entry is the top folder of one repository.",
            )
        ]
    return [Check("hub_maps", "ok", f"the hub gets the map, with file names, of: {named}")]


def _fleet(config: Config, now: datetime) -> list[Check]:
    """The fleet store, when there is one: its size, what each machine has stored on a hub, and
    what this one has not sent. It is opened for reading only."""
    path = paths.fleet_path()
    if not path.is_file():
        return []
    checks = [_fleet_size(path)]
    details: list[Callable[[sqlite3.Connection], Check]] = []
    if config.mode == "hub":
        details.append(lambda conn: _fleet_machines(conn, config.hub_mode.max_events_mb))
    elif config.fleet.enabled and config.hub is not None:
        details.append(lambda conn: _fleet_unsent(conn, now))
    if details:
        try:
            with closing(stores.read_only(path)) as conn:
                checks += [detail(conn) for detail in details]
        except sqlite3.Error as error:
            if stores.is_damage(error):
                return checks  # `_store` says so
            checks.append(
                Check(
                    "fleet_events",
                    "warning",
                    f"cannot read {path} ({type(error).__name__})",
                    "Start vigil once: it brings the file up to date when it opens it.",
                )
            )
    return checks


def _fleet_size(path: Path) -> Check:
    size = path.stat().st_size / 1_000_000
    message = f"the fleet store {path} takes {size:.1f} MB"
    if size <= _FLEET_MAX_MB:
        return Check("fleet_size", "ok", message)
    return Check(
        "fleet_size",
        "warning",
        f"{message}, more than {_FLEET_MAX_MB} MB",
        "Old events are deleted once a day while vigil runs, except those of a run that has not "
        "ended and those the hub has not taken. The file keeps its size: to shrink it, stop vigil "
        f"and run: sqlite3 {shlex.quote(str(path))} VACUUM",
    )


def _fleet_machines(conn: sqlite3.Connection, limit: int) -> Check:
    rows = conn.execute(
        "SELECT machine, sum(bytes), sum(cursors) FROM ("
        "SELECT machine, bytes, 0 AS cursors FROM event_sizes "
        "UNION ALL SELECT machine, 0, 1 FROM cursors) GROUP BY machine ORDER BY machine"
    ).fetchall()
    each = ", ".join(
        f"{machine} {size / 1_000_000:.1f} MB (cursors: {cursors})"
        for machine, size, cursors in rows
    )
    message = f"events stored, of {limit} MB for each machine: {each or 'none'}"
    full = [machine for machine, size, _ in rows if size >= limit * 1_000_000]
    if not full:
        return Check("fleet_machines", "ok", message)
    return Check(
        "fleet_machines",
        "warning",
        f"{message}; no more are taken from {', '.join(full)}",
        "The machine keeps them and sends them later. Look for why it sends so many, or raise "
        "`hub_mode.max_events_mb` in the vigil config.",
    )


def _fleet_unsent(conn: sqlite3.Connection, now: datetime) -> Check:
    count, oldest = conn.execute(
        "SELECT count(*), min(observed_at) FROM events WHERE seq > coalesce((SELECT seq FROM "
        "cursors WHERE machine = ? AND epoch = (SELECT value FROM meta WHERE key = 'epoch')), 0)",
        (HUB,),
    ).fetchone()
    if oldest is None or oldest >= (to_db(now - _UNSENT_MAX) or ""):
        return Check("fleet_unsent", "ok", f"events not yet sent to the hub: {count}")
    days = (now - datetime.fromisoformat(oldest)).days
    return Check(
        "fleet_unsent",
        "warning",
        f"events not yet sent to the hub: {count}, the oldest from {days} days ago",
        "They are kept until the hub takes them. `fleet.last_error` in /api/v1/health says why it "
        "does not; just after the live view was turned on, they may still be on their way.",
    )


def _containment(config: Config) -> list[Check]:
    """Whether the sandbox of a delegated worker starts here. A hub runs no agent."""
    if config.mode == "hub":
        return []
    try:
        sandbox.check()
    except sandbox.SandboxError as error:
        reason = error.reason if isinstance(error, sandbox.NotContained) else str(error)
        fix = error.fix if isinstance(error, sandbox.NotContained) else None
        unused = "" if config.delegate.enabled else " Only delegation needs it, and yours is off."
        return [
            Check(
                "containment",
                "problem" if config.delegate.enabled else "warning",
                f"containment does not work here, so vigil starts no worker: {reason}",
                (fix or "Move them, or leave `delegate.enabled` off.") + unused,
            )
        ]
    return [Check("containment", "ok", "containment works: the sandbox of a worker starts")]


def run_checks(env: Mapping[str, str]) -> list[Check]:
    """Every check, in the order they are shown."""
    config, config_check = _config()
    note = "" if config is not None else _FALLBACK_NOTE
    settings = config if config is not None else Config()
    checks = [_python(), _location(env), *_claude(env)]
    checks.append(_claude_home(settings) if config is not None else _not_checked("claude_home"))
    harness = claude_code(settings.claude_home)
    if config is None:
        checks.append(_not_checked("drift"))
    else:
        checks.append(_drift(harness, _claude_version(env)))
        if config.mode != "hub":  # which runs no agent's program
            checks += [_other_drift(other) for other in others(config) if is_here(other)]
    checks += _watcher(settings, env) if config is not None else []
    checks.append(_index())
    checks += _stores()
    checks.append(config_check)
    checks += _display_and_terminal(settings, env, note)
    checks.append(_port(settings.port) if config is not None else _not_checked("port"))
    checks += _startup(config_home())
    checks += _fleet(settings, datetime.now(UTC)) if config is not None else []
    checks += _hub_maps(settings) if config is not None else []
    checks += _containment(config) if config is not None else [_not_checked("containment")]
    return checks


def render(checks: list[Check]) -> str:
    lines: list[str] = []
    for check in checks:
        lines.append(f"{_MARK[check.status]}  {check.message}")
        if check.fix and check.status != "ok":
            lines.append(f"         fix: {check.fix}")
    return "\n".join(lines)


def _say(text: str) -> None:
    print(text, flush=True)


def _error(text: str) -> None:
    print(f"vigil: {text}", file=sys.stderr)


def _ask(question: str) -> bool:
    """Ask a yes/no question (default no). No input to read an answer from counts as no."""
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


def _may_be_running(config: Config | None) -> str | None:
    """Why a repair must wait: a vigil runs, or nothing here can tell that none does."""
    if config is None:
        return (
            "the config does not load, so the port to look for a running vigil on is not known; "
            "fix it first (`vigil doctor` says what is wrong with it)"
        )
    state = setup.probe_health(config.port).state
    if state == "vigil":
        return f"vigil is running (port {config.port}); stop it first, then run this again"
    if state != "free" or not _is_free(config.server.bind, config.port):
        return (
            f"something answers on port {config.port} that may be a vigil; stop it first, then "
            "run this again"
        )
    return None


def _is_free(address: str, port: int) -> bool:
    """Whether nothing listens on `port` of `address`, which `setup.probe_health` asks only at
    127.0.0.1. An address that is not this machine's now cannot be told."""
    if address == "127.0.0.1":
        return True
    with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((address, port))
        except OSError:
            return False
    return True


def repair(*, yes: bool) -> int:
    """`vigil doctor --repair`: 0 when every database is sound at the end, else 1."""
    damaged: list[Path] = []
    unknown = False
    for path in stores.databases():
        if not path.is_file():
            continue
        try:
            found = stores.check(path)
        except stores.CannotCheck as error:
            _error(f"{path} could not be checked, and is left as it is ({error})")
            unknown = True
            continue
        if found:
            damaged.append(path)
            _say(f"{path} is damaged:")
            for line in found:
                _say(f"  {line}")
    if not damaged:
        _say("No database that could be checked is damaged." if unknown else "Nothing to repair.")
        return 1 if unknown else 0
    config, _ = _config()
    if reason := _may_be_running(config):
        _error(f"nothing was changed: {reason}")
        return 1
    _say("For each damaged file, vigil will copy it to a new file beside it, have SQLite build its")
    _say("indexes again (REINDEX), and check it. No row is deleted, and nothing else is tried.")
    if not yes and not _ask("Go ahead?"):
        _say("Nothing was changed.")
        return 1
    results = [_repair_one(path, config) for path in damaged]
    return 0 if all(results) and not unknown else 1


def _repair_one(path: Path, config: Config | None) -> bool:
    if reason := _may_be_running(config):  # one may have started since
        _error(f"{path} was not changed: {reason}")
        return False
    try:
        done = stores.repair(path)
    except stores.Refused as error:
        _error(f"{path} was not changed: {error}")
        return False
    if done.left:
        _error(f"{path} is still damaged: {done.left[0]}")
        _say(f"  backup: {done.backup}")
        _say("  Building its indexes again did not help, and vigil tries nothing else.")
        return False
    _say(f"{path} is repaired.")
    _say(f"  backup: {done.backup}")
    _say("  vigil never deletes the backup: delete it yourself once all is well.")
    return True


class DoctorCommand:
    name = "doctor"
    help = "Check that vigil can work on this machine and say how to fix what cannot."
    loads_own_config = True
    """`vigil.cli.main` does not load the config for this command: a config that does not load is
    one of the things it reports."""

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        how = parser.add_mutually_exclusive_group()
        how.add_argument("--json", action="store_true", help="print the results as JSON")
        how.add_argument(
            "--repair",
            action="store_true",
            help="back up each damaged database of vigil's and build its indexes again; "
            "vigil must be stopped",
        )
        parser.add_argument(
            "--yes", action="store_true", help="with --repair, do not ask before going ahead"
        )

    def run(self, args: argparse.Namespace, config: Config) -> int:
        if args.repair:
            return repair(yes=args.yes)
        checks = run_checks(os.environ)
        ok = all(check.status != "problem" for check in checks)
        if args.json:
            print(json.dumps({"ok": ok, "checks": [asdict(check) for check in checks]}, indent=2))
        else:
            print(render(checks))
        return 0 if ok else 1


COMMAND = DoctorCommand()
