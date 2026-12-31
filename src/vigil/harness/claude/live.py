"""Claude Code's session registry as live state.

Claude Code keeps `<claude_home>/sessions/<pid>.json` for each running process. Another program
writes these files, so any content is expected, and they are only ever opened for reading. Their
format has no promise of stability (`docs/research/03a-inventory-claude-code.md`, section 7)."""

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vigil.fleet.events import VERSION, Ident
from vigil.harness import LiveRun

_FILE = re.compile(r"([0-9]+)\.json")
"""A registry file. Others beside it (such as `.key` files) are never opened."""
_PROC_START = re.compile(r"[0-9]{1,20}")
_MAX_BYTES = 2**20
"""The most a registry file may hold; a real one is well under this."""
_RETRY_AFTER = 0.05
"""Seconds before an unreadable file is read once more: it is read while being written."""
_STATES = {
    "busy": "running",
    "idle": "idle",
    "shell": "idle",  # the turn is over and a background shell is still running
    "waiting": "requires_action",
}
_WAITING_ON = {
    "permission prompt": "permission",
    "sandbox request": "permission",  # UNVERIFIED
    "worker request": "permission",  # UNVERIFIED
    "input needed": "question",
}


def process_alive(pid: int, proc_start: int | None) -> bool:
    """True when process `pid` exists and, if `proc_start` is given, started then. The start time
    tells it apart from a later process with the same pid."""
    try:
        stat = (Path("/proc") / str(pid) / "stat").read_bytes()
    except FileNotFoundError, ProcessLookupError:
        return False
    except OSError:
        return True  # A failure to look is not "gone".
    if proc_start is None:
        return True
    # Field 2 is the command in parentheses and may hold spaces, so count from after it:
    # field 22 is the 20th of what follows.
    fields = stat.rpartition(b")")[2].split()
    return len(fields) > 19 and fields[19] == str(proc_start).encode()


def _load(path: Path) -> tuple[dict[str, Any], float] | None:
    """The object in the registry file `path` and the file's modification time, or None when it
    cannot be parsed."""
    try:
        # Opening a pipe would block.
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            modified = os.fstat(handle.fileno()).st_mtime
            content = handle.read(_MAX_BYTES + 1)
        if len(content) > _MAX_BYTES:
            return None
        data = json.loads(content)
    except OSError, ValueError, RecursionError:
        return None
    if not isinstance(data, dict) or "sessionId" not in data:
        return None
    return data, modified


def _proc_start(value: object) -> int | None:
    """`procStart`, which Claude Code writes as a string of digits."""
    if type(value) is int:
        return value
    if isinstance(value, str) and _PROC_START.fullmatch(value):
        return int(value)
    return None


def _updated_at(value: object, modified: float) -> datetime:
    """`statusUpdatedAt` (milliseconds since the epoch), else the file's modification time."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000, UTC)
        except ValueError, OverflowError, OSError:
            pass
    try:
        return datetime.fromtimestamp(modified, UTC)
    except ValueError, OverflowError, OSError:
        return datetime.now(UTC)


def _run(pid: int, data: Mapping[str, object], modified: float) -> LiveRun | None:
    """The run a registry object describes, or None when its session id cannot be one."""
    session = data.get("sessionId")
    if not isinstance(session, str) or not Ident().accepts(session):
        return None
    status = data.get("status")
    waiting = data.get("waitingFor")
    version = data.get("version")
    state = _STATES.get(status, "unknown") if isinstance(status, str) else "unknown"
    waiting_on = None
    if state == "requires_action" and waiting is not None:
        waiting_on = _WAITING_ON.get(waiting, "other") if isinstance(waiting, str) else "other"
    return LiveRun(
        session=session,
        state=state,
        waiting_on=waiting_on,
        at=_updated_at(data.get("statusUpdatedAt"), modified),
        version=version if isinstance(version, str) and VERSION.fullmatch(version) else None,
        pid=pid,
        # The registry does not say how many shells.
        background=1 if status == "shell" else 0,
    )


def read_registry(
    claude_home: Path,
    *,
    alive: Callable[[int, int | None], bool] = process_alive,
    previous: Mapping[str, LiveRun] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    skip_gone: bool = False,
) -> dict[str, LiveRun] | None:
    """The running sessions by session id: {} when there is no registry, None when it cannot be
    listed.

    A file that cannot be parsed, even on a second read, keeps its pid's run from `previous` while
    that process is alive, so a torn read does not make a session look gone.

    With `skip_gone`, the file of a pid that no process has is not opened at all. The result is the
    same. Most files are left by processes long gone, and on a Windows drive under WSL2 opening
    them costs more than all the rest of a pass."""
    folder = claude_home / "sessions"
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    last = {run.pid: run for run in (previous or {}).values()}
    runs: dict[str, LiveRun] = {}
    for name in names:
        match = _FILE.fullmatch(name)
        if match is None:
            continue
        pid = int(match[1])
        if skip_gone and not alive(pid, None):
            continue
        loaded = _load(folder / name)
        if loaded is None:
            sleep(_RETRY_AFTER)
            loaded = _load(folder / name)
        if loaded is None:
            # A process killed while writing leaves a file that never parses again.
            run = last.get(pid)
            if run is not None and not alive(pid, None):
                continue
        else:
            data, modified = loaded
            if not alive(pid, _proc_start(data.get("procStart"))):
                continue
            run = _run(pid, data, modified)
        # After `/clear` or a resume, two files can name one session.
        if run is not None and (run.session not in runs or run.at > runs[run.session].at):
            runs[run.session] = run
    return runs


def session_entries(
    claude_home: Path,
    session_id: str,
    *,
    alive: Callable[[int, int | None], bool] = process_alive,
    sleep: Callable[[float], None] = time.sleep,
) -> list[dict[str, Any]] | None:
    """The registry objects of the running processes that name `session_id`, for deciding whether
    to launch it: [] when the registry was read and no running process names it, None when it
    cannot say.

    Unlike `read_registry`, nothing is passed over quietly. None when there is no registry folder
    or it cannot be listed, and when no file read names the session but the file of a running
    process cannot be read (unreadable, torn twice, or not a registry object)."""
    folder = claude_home / "sessions"
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return None
    found: list[dict[str, Any]] = []
    whole = True
    for name in names:
        match = _FILE.fullmatch(name)
        if match is None:
            continue
        pid = int(match[1])
        if not alive(pid, None):
            continue
        loaded = _load(folder / name)
        if loaded is None:
            sleep(_RETRY_AFTER)
            loaded = _load(folder / name)
        if loaded is None:
            # The process may have ended, and taken its file with it, while we looked.
            if os.path.lexists(folder / name) and alive(pid, None):
                whole = False
            continue
        data = loaded[0]
        if not alive(pid, _proc_start(data.get("procStart"))):
            continue
        if not isinstance(data["sessionId"], str):
            whole = False
        elif data["sessionId"] == session_id:
            found.append(data)
    return found if found or whole else None
