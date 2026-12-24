"""Claude Code's session registry as live state, and its changes as fleet events.

Claude Code keeps `<claude_home>/sessions/<pid>.json` for each running process. Another program
writes these files, so any content is expected, and they are only ever opened for reading. Their
format has no promise of stability (`docs/research/03a-inventory-claude-code.md`, section 7)."""

import json
import os
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from vigil.fleet.events import VERSION, Event, Ident, clean_attrs, event_id
from vigil.harness.claude.events import HARNESS

_FILE = re.compile(r"([0-9]+)\.json")
"""A registry file. Others beside it (such as `.key` files) are never opened."""
_PROC_START = re.compile(r"[0-9]{1,20}")
_MAX_BYTES = 2**20
"""The most a registry file may hold; a real one is well under this."""
_RETRY_AFTER = 0.05
"""Seconds before an unreadable file is read once more: it is read while being written."""
_STEP = timedelta(milliseconds=1)
"""The least time between two states recorded for one session."""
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


@dataclass(frozen=True, slots=True)
class LiveRun:
    """One running session, as its registry file last said."""

    session: str
    state: str  # one of STATES
    waiting_on: str | None
    at: datetime  # statusUpdatedAt, or the file's modification time
    version: str | None
    pid: int = 0
    gone_at: datetime | None = field(default=None, compare=False)
    """When it was first missing from the registry; None while it is there, and when no pass saw it
    leave."""


ENDED = "ended"
"""The `state` of a `LiveRun` read from the store whose run has ended. No registry file has it, so
the session's return is always a change."""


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


def _state_event(
    run: LiveRun,
    *,
    machine: str,
    state: str,
    waiting_on: str | None,
    record_key: str,
    at: datetime,
    source: str,
) -> Event:
    name = "session.state_changed"
    return Event(
        id=event_id(machine, HARNESS, f"registry/{run.session}", record_key, name),
        name=name,
        observed_at=at,
        machine=machine,
        harness=HARNESS,
        harness_version=run.version,
        session=run.session,
        run=run.session,
        parent_run=None,
        source=source,
        attrs=clean_attrs({"vigil.state": state, "vigil.waiting_on": waiting_on}),
    )


def _after(old: LiveRun | None, time: datetime) -> datetime:
    """`time`, or just after the state recorded in `old` when it is not later than that."""
    return time if old is None else max(time, old.at + _STEP)


def state_events(
    before: Mapping[str, LiveRun] | None,
    now: Mapping[str, LiveRun] | None,
    *,
    machine: str,
    at: datetime,
) -> list[Event]:
    """The `session.state_changed` events that turn `before` into `now`. `advance` gives the map
    to pass as `before` the next time.

    `before` is what was last recorded for each session, each `at` the time of that event. The `at`
    argument is the time of this probe. It stamps what is inferred (a session that is gone is idle,
    and after a failed probe, where `now` is None, a session is unknown), and a change whose own
    time is not later than the recorded one, so that a session can recover from an inferred state:
    an event keyed on the old time could have an id the store already holds. No registry time
    later than `at` is used: the store takes only a later state, so a time ahead of this clock
    would block every change until then. For the same reason the states of one session only move
    forward in time: when this clock was set back, an event is stamped just after the recorded
    state, and so later than `at`."""
    before = before or {}

    def inferred(run: LiveRun, state: str) -> Event:
        stamp = _after(run, at)
        return _state_event(
            run,
            machine=machine,
            state=state,
            waiting_on=None,
            record_key=f"{state}@{stamp.isoformat()}",
            at=stamp,
            source="inferred",
        )

    if now is None:
        return [inferred(run, "unknown") for run in before.values() if run.state != "unknown"]
    events: list[Event] = []
    for session, run in now.items():
        old = before.get(session)
        if old is not None and (old.state, old.waiting_on) == (run.state, run.waiting_on):
            continue
        own = at if run.at > at or (old is not None and run.at <= old.at) else run.at
        stamp = _after(old, own)
        events.append(
            _state_event(
                run,
                machine=machine,
                state=run.state,
                waiting_on=run.waiting_on,
                record_key=f"{run.state}|{run.waiting_on or ''}@{stamp.isoformat()}",
                at=stamp,
                source="registry",
            )
        )
    events += [
        inferred(run, "idle")
        for session, run in before.items()
        if session not in now and run.state != "idle"
    ]
    return events


def after_failure(before: Mapping[str, LiveRun] | None, at: datetime) -> dict[str, LiveRun]:
    """What is recorded for each session of `before` once a probe at `at` has failed: unknown, at
    the time of the event that says so."""
    return {
        session: run
        if run.state == "unknown"
        else replace(run, state="unknown", waiting_on=None, at=_after(run, at))
        for session, run in (before or {}).items()
    }


def advance(
    before: Mapping[str, LiveRun] | None,
    now: Mapping[str, LiveRun] | None,
    events: Iterable[Event],
    *,
    at: datetime,
    keep: timedelta = timedelta(minutes=10),
) -> dict[str, LiveRun]:
    """The map to record after one pass, where `events` is what `state_events` returned for
    `before`, `now`, and `at`.

    A session that is gone stays as idle for `keep`: a file being replaced can be missing from one
    listing (the Claude home may be on a Windows drive), and a session forgotten then would come
    back with the id of an event already stored."""
    if now is None:
        return after_failure(before, at)
    before = before or {}
    stamps = {event.session: event.observed_at for event in events}
    recorded: dict[str, LiveRun] = {}
    for session, run in now.items():
        old = before.get(session)
        kept = run.at if old is None else old.at
        recorded[session] = replace(run, at=stamps.get(session, kept))
    for session, run in before.items():
        if session in now:
            continue
        # No pid: its process may now serve another session (`/clear`), and `read_registry` must
        # not carry this one over that session's file.
        if run.state != "idle":
            recorded[session] = replace(
                run,
                state="idle",
                waiting_on=None,
                at=stamps[session],
                pid=0,
                gone_at=run.gone_at or stamps[session],
            )
        elif run.pid:
            recorded[session] = replace(run, pid=0, gone_at=max(at, run.at))
        elif at - (run.gone_at or run.at) < keep:
            recorded[session] = run
    return recorded


def end_event(
    session: str, run: str, *, machine: str, parent_run: str | None, at: datetime
) -> Event:
    """The end at `at` of a run that said nothing of it: `session.ended` for a session that is no
    longer running, and `agent.finished` for an agent of one."""
    name = "session.ended" if run == session else "agent.finished"
    return Event(
        id=event_id(machine, HARNESS, f"registry/{session}", f"{run}@{at.isoformat()}", name),
        name=name,
        observed_at=at,
        machine=machine,
        harness=HARNESS,
        harness_version=None,
        session=session,
        run=run,
        parent_run=parent_run,
        source="inferred",
        attrs={},
    )


def guessed_idle(session: str, *, machine: str, at: datetime) -> Event:
    """The guess that a session which was never seen running is idle since its last event, `at`."""
    return _state_event(
        LiveRun(session, "idle", None, at, version=None),
        machine=machine,
        state="idle",
        waiting_on=None,
        record_key=f"idle@{at.isoformat()}",
        at=at,
        source="inferred",
    )
