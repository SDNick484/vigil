"""Detect what the installed ``claude`` offers and which sessions are live.

Everything here degrades to "unknown": a missing binary, an old version, a timeout or garbage
output never raises. Callers treat an empty result as "status unknown".
"""

import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

_CAPS_TIMEOUT = 10.0
_LIVE_TIMEOUT = 5.0

# A flag line in `--help`: leading indent, an optional short alias ("-c, "), then the long flag.
_BG_FLAG = re.compile(r"^\s+(?:-\w+,\s+)?--bg\b", re.MULTILINE)
# A subcommand line in `--help`: two-space indent, then the name ("stop|kill <id>" lists aliases).
_COMMAND = r"^  {name}(?:\|\w+)*(?:\s|$)"
_VERSION = re.compile(r"^\s*(\d+\.\d+\.\d+[\w.+-]*)")
# What `claude --bg` prints once it has started a session: "backgrounded · 1a2b3c4d (idle …)".
_BACKGROUNDED = re.compile(r"\bbackgrounded\W+([0-9a-f]{8})\b")
# A terminal control sequence (colors, bold): stripped before reading what `claude` printed.
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")

# Session IDs are UUIDs; anything else (a leading "-" in particular) is refused rather than passed
# to `claude` or `tmux`, where it could read as an option or a tmux target pattern.
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class Capabilities:
    version: str | None
    has_bg: bool
    has_attach: bool
    has_agents_json: bool


@dataclass(frozen=True)
class LiveSession:
    session_id: str
    kind: Literal["background", "interactive"]
    name: str | None
    cwd: str | None
    busy: bool = False
    """The session is working on something now (`status` is `busy`; the others are `idle` and,
    in versions that report it, `waiting`)."""
    started_at: datetime | None = None
    """When this run of the session started (`startedAt`, epoch milliseconds)."""
    waiting: bool = False
    """A dialog is open in the session and holds it until a person answers (`status` is
    `waiting`): a permission prompt or a question, for example. Found in the `claude` 2.1.325
    binary; older versions may never report it."""
    waiting_for: str | None = None
    """While Claude Code's registry file says the session is waiting, what for: `permission`,
    `question`, or `other` (not a wait on a person, such as a menu the owner opened). None
    otherwise, and when the file does not say (`vigil.harness.claude.waiting.with_registry`)."""


_NONE = Capabilities(version=None, has_bg=False, has_attach=False, has_agents_json=False)
_cache: dict[tuple[str, str], Capabilities] = {}


def _run(argv: list[str], timeout: float) -> str | None:
    """Stdout of a successful run, or None when it is missing, slow, or exits non-zero."""
    try:
        result = subprocess.run(  # noqa: S603 - argv is a fixed, vigil-built list
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    return result.stdout if result.returncode == 0 else None


def _has_command(help_text: str, name: str) -> bool:
    return re.search(_COMMAND.format(name=re.escape(name)), help_text, re.MULTILINE) is not None


def parse_help(help_text: str, version: str | None) -> Capabilities:
    """Capabilities advertised by a `claude --help` text.

    ``agents --json`` is inferred from the ``agents`` subcommand being listed (the top-level help
    does not mention ``--json``; it is documented in ``claude agents --help``).
    """
    return Capabilities(
        version=version,
        has_bg=_BG_FLAG.search(help_text) is not None,
        has_attach=_has_command(help_text, "attach"),
        has_agents_json=_has_command(help_text, "agents"),
    )


def clear_cache() -> None:
    """Forget cached capabilities (for tests, or after the binary was upgraded in place)."""
    _cache.clear()


def capabilities(claude: str = "claude") -> Capabilities:
    """Probe ``claude --version`` and ``claude --help``. Cached per (binary, version)."""
    version_out = _run([claude, "--version"], _CAPS_TIMEOUT)
    if version_out is None:
        return _NONE
    match = _VERSION.match(version_out)
    version = match.group(1) if match else None
    key = (claude, version or "")
    if version is not None and key in _cache:
        return _cache[key]
    help_out = _run([claude, "--help"], _CAPS_TIMEOUT)
    if help_out is None:
        return Capabilities(version=version, has_bg=False, has_attach=False, has_agents_json=False)
    caps = parse_help(help_out, version)
    if version is not None:
        _cache[key] = caps
    return caps


def _started_at(value: Any) -> datetime | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    except OverflowError, OSError, ValueError:
        return None


def _parse_entry(entry: Any) -> LiveSession | None:
    if not isinstance(entry, dict):
        return None
    session_id = entry.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return None
    name = entry.get("name")
    cwd = entry.get("cwd")
    # Only "interactive" was observed; anything else is treated as a background session.
    kind: Literal["background", "interactive"] = (
        "interactive" if entry.get("kind") == "interactive" else "background"
    )
    return LiveSession(
        session_id=session_id,
        kind=kind,
        name=name if isinstance(name, str) and name else None,
        cwd=cwd if isinstance(cwd, str) and cwd else None,
        busy=entry.get("status") == "busy",
        waiting=entry.get("status") == "waiting",
        started_at=_started_at(entry.get("startedAt")),
    )


def registry_session(entries: Sequence[Mapping[str, Any]]) -> LiveSession | None:
    """The live session that the registry objects `entries` (`vigil.harness.claude.live
    .session_entries`), all of one session, describe; None for none. They hold the keys that
    `claude agents --json` prints. An interactive one wins, and so does one that does not say its
    kind: vigil then refuses to start a second process rather than attach or stop."""
    parsed = []
    for entry in entries:
        kind = entry.get("kind")
        said = kind if isinstance(kind, str) and kind else "interactive"
        parsed.append(_parse_entry({**entry, "kind": said}))
    sessions = [session for session in parsed if session is not None]
    sessions.sort(key=lambda session: session.kind != "interactive")
    return sessions[0] if sessions else None


def _parse_live(text: str) -> dict[str, LiveSession] | None:
    """The sessions in `claude agents --json` output (skipping bad entries), or None when the
    output is not a list at all."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    sessions = (_parse_entry(entry) for entry in data)
    return {s.session_id: s for s in sessions if s is not None}


def parse_live_sessions(text: str) -> dict[str, LiveSession]:
    """Parse `claude agents --json` output. Anything unexpected yields an empty dict or skips
    the bad entry."""
    return _parse_live(text) or {}


def live_sessions(caps: Capabilities, claude: str = "claude") -> dict[str, LiveSession]:
    """Sessions running right now, keyed by session ID. Empty when `claude agents --json` is
    unavailable, fails, times out (5 s) or prints something unparseable."""
    if not caps.has_agents_json:
        return {}
    out = _run([claude, "agents", "--json"], _LIVE_TIMEOUT)
    return parse_live_sessions(out) if out is not None else {}


def live_sessions_or_none(
    caps: Capabilities, claude: str = "claude"
) -> dict[str, LiveSession] | None:
    """As `live_sessions`, but None, not an empty dict, when the sessions could not be listed
    (`claude agents --json` unavailable, failing, slow or printing something unparseable), so a
    caller that must know a session has gone is not told so by a failed look."""
    if not caps.has_agents_json:
        return None
    out = _run([claude, "agents", "--json"], _LIVE_TIMEOUT)
    return _parse_live(out) if out is not None else None


def background_job(output: str) -> str | None:
    """The job id (the first 8 characters of the session id) of the session `claude --bg` said
    it started in `output`, or None when it said none."""
    match = _BACKGROUNDED.search(_CSI.sub("", output))
    return match.group(1) if match else None


def started_session(output: str, cwd: str, claude: str = "claude") -> str | None:
    """The full id of the session a `claude --bg` run in `cwd` started, given what it printed:
    the one running session (`claude agents --json`, asked now) whose id starts with the job id
    in `output` and whose folder is `cwd`. None when `output` has no job id, the running
    sessions cannot be listed, not exactly one matches, or what matches is not a session id
    (`SESSION_ID`).

    `claude --bg --resume <id>` may start a copy under a new id (a background session keeps its
    own options), and without `--resume` it picks the new session's id itself."""
    job = background_job(output)
    if job is None:
        return None
    out = _run([claude, "agents", "--json"], _LIVE_TIMEOUT)
    live = _parse_live(out) if out is not None else None
    if not live:
        return None
    folder = os.path.realpath(cwd)
    found = [
        s.session_id
        for s in live.values()
        if s.session_id.startswith(job) and s.cwd is not None and os.path.realpath(s.cwd) == folder
    ]
    if len(found) != 1 or not SESSION_ID.fullmatch(found[0]):
        return None
    return found[0]
