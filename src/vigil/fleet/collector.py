"""The collector: a harness's files on this machine into the fleet store.

There are two kinds of pass. A live pass reads the session registry and the files of the sessions
it shows. A sweep reads every source whose size or modification time changed. `run` repeats both
by polling, because file watching is silent when the Claude home is on a Windows drive under WSL2.

Files are only ever opened for reading. Nothing logged here holds more than a source's key and the
type of an exception, or that a store is damaged: an exception's own text can hold a path or a
transcript line."""

import asyncio
import contextlib
import functools
import logging
import secrets
import sqlite3
import stat
import time
from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from vigil.fleet.events import MAX_DRIFT_NAMES, Event, event_id
from vigil.fleet.feed import FleetFeed
from vigil.fleet.states import ENDED, advance, end_event, guessed_idle, state_events
from vigil.fleet.store import (
    RunRow,
    append,
    get_source,
    idle_sessions,
    last_event_at,
    last_seq,
    live_states,
    orphans,
    run_state,
    set_source,
    stateless_sessions,
)
from vigil.fleet.threads import in_thread
from vigil.harness import Harness, LiveRun, Source, Touch
from vigil.index.health import is_damage

log = logging.getLogger(__name__)

OTHER = "other"
"""What drift is counted under when there are too many names for one event."""
LOOKUP_FIRST = 5.0
"""Seconds before a live session's folder is looked for again; doubled after each miss."""
LOOKUP_MOST = 60.0
"""The most seconds between two lookups for one session."""
DISCOVER_EVERY = 30.0
"""The most seconds a live session's files are taken from memory before they are listed again."""
CHANGED_EVERY = 1.0
"""The least time (s) between two such listings made because one of the files changed."""
LAST_LOOK = 5.0
"""Seconds after a live session's last change when its files are listed once more: an agent may
start to write only after its parent's last line."""
FINISHED_EVERY = 5.0
"""The least time (s) between two looks at whether a live session's settled agents run again."""
QUIET_AFTER = 120.0
"""Seconds since an agent's file was last written after which it is settled whatever its meta file
says: few agents of a workflow are ever marked finished, and a session can hold hundreds."""
QUIET_RATIO = 240.0
"""A settled file last written `n` seconds ago is looked at once in `n / QUIET_RATIO` seconds: once
in `FINISHED_EVERY` for the first twenty minutes, as that is the least,"""
SETTLED_MOST = 60.0
"""and once in this many (s) at most, which it comes to after four hours. The looks are made when
a session's files are listed, so a look can come up to `FINISHED_EVERY` seconds after it is due."""
FOLDERS_EVERY = 5.0
"""The least time (s) between two listings of `projects/` made for lookups that missed."""
LOG_EVERY = 60.0
"""The least time (s) between two log lines about the same failure."""
LOG_FORGET = 10 * LOG_EVERY
"""Seconds after which a failure that has not come back is forgotten, with its count."""
DAMAGED = "a store is damaged, run `vigil doctor` to see which one and what to do"
"""What is logged in place of the exception's type when SQLite says that a file is damaged."""
SLICE_SECONDS = 0.1
"""How long one slice of a sweep may hold up a live pass; the read it is in is finished."""
READ_LIMIT = 4 * 2**20
"""The most bytes of one transcript a pass reads; the next one goes on from there."""
_PARTLY = -1
"""The size recorded for a source that is not read to its end. No file has it, so the next pass
reads on; the modification time then holds the `read_mark` of what was read."""


class FailureLog:
    """Logs failures by name and exception type only (or `DAMAGED`), and the same one at most once
    in `LOG_EVERY` seconds: a pass that keeps failing does so twice a second."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seen: dict[tuple[str, str], tuple[float, int, float]] = {}
        """When each failure was last logged, how often it was left out since, and when it was last
        reported."""

    def report(self, what: str, error: Exception) -> None:
        """Log that `what` happened because of `error`, unless it was logged a moment ago."""
        key = (what, DAMAGED if is_damage(error) else type(error).__name__)
        now = self._clock()
        last = self._seen.get(key)
        if last is not None and now - last[0] < LOG_EVERY:
            self._seen[key] = (last[0], last[1] + 1, now)
            return
        # Forget those with nothing left to tell, and those long gone, or every file that ever
        # failed would stay.
        self._seen = {
            other: (at, left_out, reported)
            for other, (at, left_out, reported) in self._seen.items()
            if now - reported < (LOG_FORGET if left_out else LOG_EVERY)
        }
        last = self._seen.get(key)
        self._seen[key] = (now, 0, now)
        if last is not None and last[1]:
            more = f" (and {last[1]} more times since the last such line)"
        else:
            more = ""
        log.warning("fleet: %s: %s%s", *key, more)


@dataclass(frozen=True, slots=True)
class CollectStats:
    """What one pass over files did."""

    files_read: int
    events_new: int
    """Events really stored: one that an earlier pass stored is not counted."""
    drift: Counter[str]
    versioned: Counter[tuple[str | None, str]] = field(default_factory=Counter, compare=False)
    """`drift` by harness version and name."""
    partial: int = 0
    """Files that hold more than one read took."""
    unchanged_since: float | None = field(default=None, compare=False)
    """For one source that was not read: when it was last written, in epoch seconds."""


DRIFT = "drift"
"""The session and run of an `adapter.drift` event, which belongs to none."""


class DriftTotals:
    """What the passes of one collector run did not understand, by day (UTC) and harness version.

    A day becomes one `adapter.drift` event for each version once it is over, or when the collector
    stops. The counts are of this run alone, and no line is read by two runs, so the events of a day
    add up. Those of a collector that is killed are lost."""

    def __init__(
        self, harness: str, machine: str, now: Callable[[], datetime] | None = None
    ) -> None:
        self._harness = harness
        self._machine = machine
        self._now = now or (lambda: datetime.now(UTC))
        self._run = secrets.token_hex(8)
        self._days: dict[date, Counter[tuple[str | None, str]]] = {}

    def add(self, versioned: Counter[tuple[str | None, str]]) -> None:
        """Count what a pass found, under today."""
        if versioned:
            self._days.setdefault(self._now().date(), Counter()).update(versioned)

    def due(self) -> bool:
        """Whether a day that is over has counts to send."""
        today = self._now().date()
        return any(day != today for day in self._days)

    def flush(self, conn: sqlite3.Connection, *, everything: bool = False) -> None:
        """Store the events of the days that are over, or of every day, and forget their counts."""
        now = self._now()
        for day in [day for day in self._days if everything or day != now.date()]:
            last = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=UTC)
            append(conn, self._events(day, min(last, now)))
            del self._days[day]

    def _events(self, day: date, at: datetime) -> list[Event]:
        versions: dict[str | None, Counter[str]] = {}
        for (version, name), count in self._days[day].items():
            versions.setdefault(version, Counter())[name] += count
        return [
            Event(
                id=event_id(
                    self._machine,
                    self._harness,
                    f"{DRIFT}/{self._run}",
                    f"{day}/{version or ''}",
                    "adapter.drift",
                ),
                name="adapter.drift",
                observed_at=at,
                machine=self._machine,
                harness=self._harness,
                harness_version=version,
                session=DRIFT,
                run=DRIFT,
                parent_run=None,
                source="transcript",
                attrs={"vigil.drift.counts": _counts(names)},
            )
            for version, names in versions.items()
        ]


def _by_count(item: tuple[str, int]) -> tuple[int, str]:
    return -item[1], item[0]


def _counts(names: Counter[str]) -> str:
    """The `vigil.drift.counts` of `names`. When there are too many for one event, the ones
    counted least are summed under `OTHER`."""
    kept = names
    if len(names) > MAX_DRIFT_NAMES:
        ranked = sorted((item for item in names.items() if item[0] != OTHER), key=_by_count)
        kept = Counter(dict(ranked[: MAX_DRIFT_NAMES - 1]))
        kept[OTHER] = names.total() - kept.total()
    return ",".join(f"{name}={count}" for name, count in sorted(kept.items()))


class TouchKeeper(Protocol):
    """Where the files that tool calls used are kept: `vigil.touches.store.Keeper`. It is given to
    the collector, and not imported here: a hub loads this module, and may not load that one
    (ADR 0018). It is only used in the thread of the passes."""

    def since(self) -> datetime:
        """The time of the oldest call to tell of."""

    def add(self, touches: Iterable[Touch]) -> None: ...

    def is_filled(self, harness: str) -> bool:
        """Whether the touches of `harness` from before the keeper's store was made are in it."""

    def set_filled(self, harness: str) -> None: ...
    def close(self) -> None: ...


def _silent_for(stats: CollectStats) -> float:
    """Seconds since the one source of `stats`, which was not read, was last written. The two
    times can come from two clocks, when the Claude home is on a Windows drive: seconds apart at
    most, against `QUIET_AFTER`."""
    return 0.0 if stats.unchanged_since is None else time.time() - stats.unchanged_since


def _row_key(key: str, *, finished: bool) -> str:
    """What the source `key` is recorded under. The meta file can say "finished" after the
    transcript's last line was read: a finished source is recorded under a key of its own, so that
    change alone causes one more read. So does each later finish, of an agent that ran again."""
    return f"{key}#finished" if finished else key


def _collect_source(
    conn: sqlite3.Connection,
    harness: Harness,
    source: Source,
    machine: str,
    limit: int | None = None,
    *,
    touches: TouchKeeper | None = None,
    failures: FailureLog,
) -> CollectStats:
    """Read what is new in `source` into the store, at most about `limit` bytes of it, and the files
    its tool calls used into `touches`. Raises what `stat`, the parser, or the store raises. Touches
    that cannot be kept are logged and lost: the events do not wait for them."""
    key = _row_key(source.key, finished=source.finished)
    known = get_source(conn, key)
    status = source.path.stat()
    if known is not None and known[:2] == (status.st_size, status.st_mtime_ns):
        return CollectStats(0, 0, Counter(), unchanged_since=status.st_mtime)
    if source.finished:
        # A read under way is recorded under the plain key, and goes before what an earlier finish
        # left under the other one.
        plain = get_source(conn, source.key)
        if known is None or (plain is not None and plain[0] == _PARTLY):
            known = plain
    offset = 0 if known is None or known[2] > status.st_size else known[2]
    if offset and known is not None and known[0] == _PARTLY:
        # Replaced while partly read: what was read of the old file says nothing of the new one.
        if harness.read_mark(source, offset) != known[1]:
            offset = 0
    parsed = harness.parse(
        source,
        offset,
        machine=machine,
        home=str(Path.home()),
        limit=limit,
        touches_since=None if touches is None else touches.since(),
    )
    new = append(conn, parsed.events)
    if touches is not None and parsed.touches:
        try:
            touches.add(parsed.touches)
        except Exception as error:
            failures.report("cannot keep touches", error)
    if parsed.more:
        set_source(conn, source.key, _PARTLY, parsed.mark, parsed.offset)
        return CollectStats(1, new, parsed.drift, parsed.versioned, partial=1)
    # Asked again: what was listed may be from before the agent was sent a message, and what was
    # read is then no finish.
    if source.finished and harness.is_finished(source):
        # Never before its last line, or that would reopen it: the two times can come from two
        # clocks, when the Claude home is on a Windows drive.
        modified = datetime.fromtimestamp(status.st_mtime, UTC)
        at = max(modified, last_event_at(conn, machine, source.run) or modified)
        finish = harness.finish_event(source, machine=machine, at=at, offset=parsed.offset)
        new += append(conn, [finish])
    else:
        key = source.key
    # After the events: a stop between the two only reads the same lines again.
    set_source(conn, key, status.st_size, status.st_mtime_ns, parsed.offset)
    if key != source.key and (plain := get_source(conn, source.key)) and plain[0] == _PARTLY:
        set_source(conn, source.key, status.st_size, status.st_mtime_ns, parsed.offset)
    return CollectStats(1, new, parsed.drift, parsed.versioned)


def collect_files(
    conn: sqlite3.Connection,
    harness: Harness,
    machine: str,
    sources: Sequence[Source] | None = None,
    *,
    failures: FailureLog | None = None,
    limit: int | None = None,
    touches: TouchKeeper | None = None,
) -> CollectStats:
    """Read what is new in `sources` (default: every source of `harness`) into the store.

    A source is read when its size or modification time differs from what is recorded, from the
    recorded offset, or from 0 when the file is now shorter than that. With `limit`, at most about
    that many bytes of each are read, and `partial` counts those that hold more. A file that
    cannot be read is logged by its key (in `failures`) and skipped."""
    failures = failures or FailureLog()
    files_read = events_new = partial = 0
    drift: Counter[str] = Counter()
    versioned: Counter[tuple[str | None, str]] = Counter()
    for source in harness.sources() if sources is None else sources:
        try:
            stats = _collect_source(
                conn, harness, source, machine, limit, touches=touches, failures=failures
            )
        except sqlite3.Error:
            raise
        except Exception as error:  # one bad file must not hide the ones after it
            failures.report(f"cannot read {source.key}", error)
            continue
        files_read += stats.files_read
        events_new += stats.events_new
        drift += stats.drift
        versioned += stats.versioned
        partial += stats.partial
    return CollectStats(files_read, events_new, drift, versioned, partial)


def _newest(places: Iterable[tuple[Path, Path]]) -> Path | None:
    """Of `places`, each a folder and a transcript in it, the folder whose file was modified last,
    or None when none of them is a file. Entering a worktree can leave a session's transcript in two
    project folders: this one is in use."""
    found: list[tuple[int, Path]] = []
    for folder, path in places:
        try:
            status = path.stat()
        except OSError:
            continue
        if stat.S_ISREG(status.st_mode):
            found.append((status.st_mtime_ns, folder))
    return max(found)[1] if found else None


def session_folders(harness: Harness, sources: Iterable[Source]) -> dict[str, Path]:
    """The folder (`Harness.folders`) of each session whose main transcript is in `sources`."""
    places: dict[str, list[tuple[Path, Path]]] = {}
    for source in sources:
        if source.kind == "main":
            place = (harness.folder_of(source), source.path)
            places.setdefault(source.session, []).append(place)
    # Nearly every session has one, which needs no `stat`.
    return {
        session: found[0][0] if len(found) == 1 else _newest(found) or found[0][0]
        for session, found in places.items()
    }


def live_sources(
    harness: Harness,
    folders: Mapping[str, Path],
    sessions: Iterable[str],
    *,
    skip: Collection[str] = (),
) -> tuple[list[Source], set[str]]:
    """The sources of `sessions`, less the agents whose key is in `skip`, and those of `sessions`
    whose main transcript is not where `folders` says, or whose folder is not in it."""
    sources: list[Source] = []
    missing: set[str] = set()
    for session in sessions:
        folder = folders.get(session)
        found = [] if folder is None else harness.session_sources(folder, session, skip=skip)
        if any(source.kind == "main" for source in found):
            sources += found
        else:
            missing.add(session)
    return sources, missing


def _find_folder(harness: Harness, folders: Sequence[Path], session: str) -> Path | None:
    """The one of `folders` that holds the main transcript of `session`: one `stat` for each."""
    return _newest((folder, harness.transcript(folder, session)) for folder in folders)


def _recorded(row: RunRow) -> LiveRun:
    """A stored run as the live map holds it. It has no pid: no registry file was read for it."""
    if row.ended_at is not None:
        return LiveRun(row.session, ENDED, None, at=row.ended_at, version=None)
    return LiveRun(
        row.session,
        row.state,
        row.waiting_on,
        at=row.state_at,
        version=None,
        background=row.background,
    )


def _ends(
    conn: sqlite3.Connection,
    harness: str,
    machine: str,
    before: Mapping[str, LiveRun],
    now: Mapping[str, LiveRun],
) -> list[Event]:
    """The events for the sessions that are not in `now`, the registry just read: the end of those
    once seen in it, and a guess that the others are idle. Each is stamped with the last thing
    known of the session.

    One that `before` does not already hold as gone is left for the next pass: a file being replaced
    can be missing from one listing, and what the session wrote last is read in between."""
    events: list[Event] = []
    for row in idle_sessions(conn, machine, harness):
        old = before.get(row.run)
        if row.run in now or (old is not None and (old.pid or old.state != "idle")):
            continue
        gone_at = None if old is None else old.gone_at
        at = max(row.last_event_at, gone_at or row.last_event_at)
        events.append(
            end_event(row.run, row.run, harness=harness, machine=machine, parent_run=None, at=at)
        )
    events += [
        guessed_idle(row.run, harness=harness, machine=machine, at=row.last_event_at)
        for row in stateless_sessions(conn, machine, harness)
        if row.run not in now
    ]
    return events


def _end_orphans(conn: sqlite3.Connection, harness: str, machine: str) -> int:
    """End the agents whose session has ended, when it did, or at their own last event when that is
    later. An agent of a session that was killed never says that it finished."""
    ends = [
        end_event(
            row.session,
            row.run,
            harness=harness,
            machine=machine,
            parent_run=row.parent_run,
            at=max(row.last_event_at, ended_at),
        )
        for row, ended_at in orphans(conn, machine, harness)
    ]
    return append(conn, ends) if ends else 0


def recorded_runs(conn: sqlite3.Connection, harness: str, machine: str) -> dict[str, LiveRun]:
    """The map a collector starts from: the sessions the store does not say are idle. Those that
    ended while no collector ran are then corrected by the first live pass."""
    return {row.session: _recorded(row) for row in live_states(conn, machine, harness)}


def collect_live(
    conn: sqlite3.Connection,
    harness: Harness,
    machine: str,
    before: Mapping[str, LiveRun],
    *,
    at: datetime,
    caught_up: bool = True,
) -> tuple[dict[str, LiveRun], int]:
    """Record what changed in the session registry since `before`, the map of what was last
    recorded for each session. Returns the next map and how many events were new.

    The map is a cache of the store. A session new to it is looked up there first, or one that was
    forgotten could come back with a state older than the one stored.

    Sessions that are not in the registry are ended, or guessed to be idle (`_ends`), only when
    `caught_up`: every transcript was read, so the last event stored of each is its last."""
    now = harness.live(before, skip_gone=True)
    known = dict(before)
    for session in now or {}:
        if session not in known:
            row = run_state(conn, machine, harness.id, session)
            if row is not None:
                known[session] = _recorded(row)
    events = state_events(known, now, harness=harness.id, machine=machine, at=at)
    new = append(conn, events)
    recorded = advance(known, now, events, at=at)
    if now is not None and caught_up:
        ends = _ends(conn, harness.id, machine, known, now)
        if ends:
            new += append(conn, ends)
        for event in ends:
            # Forgotten, so that it is looked up in the store when it comes back, and a failed
            # probe says nothing of it.
            recorded.pop(event.session, None)
        new += _end_orphans(conn, harness.id, machine)
    return recorded, new


@dataclass(frozen=True, slots=True)
class _Listing:
    """What a sweep starts from."""

    sources: list[Source]
    folders: dict[str, Path]
    projects: list[Path]


@dataclass(slots=True)
class _Tracked:
    """A live session's files, as last listed. Listing them opens the meta file of every agent
    that is not settled, so it is not done on every pass."""

    folder: Path
    sources: list[Source]
    listed_at: float
    settled_at: float
    """When `settled` was last checked."""
    settled: dict[str, Path] = field(default_factory=dict)
    """The agents, by key, that were found unchanged since they were read, and are finished or
    `quiet`. Live passes leave them alone until one changes: a finished agent runs again when it
    is sent a message."""
    quiet: set[str] = field(default_factory=set)
    """The keys in `settled` of agents that are not marked finished, and were last written more
    than `QUIET_AFTER` seconds ago."""
    due: dict[str, float] = field(default_factory=dict)
    """When to look at a settled agent again, for those looked at since they settled."""
    changed: bool = False
    """Whether something new was read: a new agent is announced by a line of its parent."""
    last_look: float | None = None
    """When to list the files once more after the last change; None when that was done."""

    def note_change(self, now: float) -> None:
        """Something new was read at `now`."""
        self.changed = True
        self.last_look = now + LAST_LOOK


def _file_of(conn: sqlite3.Connection) -> tuple[Path, tuple[int, int]] | None:
    """The file `conn` has open as its main database, with its device and inode; None when it
    has none (a database in memory) or the file cannot be looked at."""
    for _, name, file in conn.execute("PRAGMA database_list").fetchall():
        if name == "main" and file:
            path = Path(file)
            try:
                status = path.stat()
            except OSError:
                return None
            return path, (status.st_dev, status.st_ino)
    return None


@dataclass
class _Passes:
    """The work `run` hands to a worker thread, one call at a time, and what it keeps between
    calls. The first call that needs the store opens it, and those after it use that connection
    (`_store`): they all run in the thread that made it, and `close` is called there too."""

    store: Callable[[], sqlite3.Connection]
    harness: Harness
    machine: str
    clock: Callable[[], float] = time.monotonic
    failures: FailureLog = field(default_factory=FailureLog)
    touches: TouchKeeper | None = None
    """Where touches go; None when none are kept."""
    folders: dict[str, Path] = field(default_factory=dict)
    """The project folder of each session known to have one."""
    projects: list[Path] = field(default_factory=list)
    """Every project folder, as last listed."""
    projects_due: float = float("-inf")
    """When a lookup that misses may list the project folders again."""
    lookups: dict[str, tuple[float, float]] = field(default_factory=dict)
    """For each running session with no known folder: when to look again, and how long that
    wait was."""
    tracked: dict[str, _Tracked] = field(default_factory=dict)
    """The files of each live session."""
    pending: deque[Source] = field(default_factory=deque)
    """The sources the sweep under way has not looked at yet."""
    unfilled: deque[tuple[Source, int]] | None = None
    """What is still to be read again for its touches alone, and from which byte (`_fill`); None
    before the first sweep."""
    listed: bool = False
    """Whether a sweep was started: before that, transcripts may hold more than the store."""
    runs: dict[str, LiveRun] | None = None
    """What was last recorded for each session; None until it was read from the store."""
    drift: DriftTotals = field(init=False)
    """What was not understood, not yet sent as events."""
    _conn: sqlite3.Connection | None = field(default=None, init=False, repr=False)
    """The store, from the first pass that needed it until `close`."""
    _file: tuple[Path, tuple[int, int]] | None = field(default=None, init=False, repr=False)
    """The file `_conn` was opened on, and its device and inode then; None for a store that is
    not a file."""

    def __post_init__(self) -> None:
        self.drift = DriftTotals(self.harness.id, self.machine)

    @contextlib.contextmanager
    def _store(self) -> Iterator[sqlite3.Connection]:
        """The store, for one pass. It is opened once and kept: where the data folder is on a
        Windows drive under WSL2, an open costs a hundred times a read on a connection that is
        already there, and a new connection has every page to read again.

        What stays as when each pass opened and closed its own: a pass that fails closes the
        connection, and the next opens the store again; so does one that finds another file, or
        none, where the store was; and what a pass did not commit is dropped when it ends, so
        nobody who writes waits for it."""
        if self._conn is not None and not self._same_file():
            self.close()
        if self._conn is None:
            self._conn = self.store()
            self._file = _file_of(self._conn)
        conn = self._conn
        try:
            yield conn
            if conn.in_transaction:
                conn.rollback()
        except BaseException:
            self.close()
            raise

    def _same_file(self) -> bool:
        if self._file is None:
            return True
        path, known = self._file
        try:
            status = path.stat()
        except OSError:
            return False
        return (status.st_dev, status.st_ino) == known

    def close(self) -> None:
        """Close the store, if it is open: the next pass opens it again. Call it in the thread
        of the passes."""
        conn, self._conn, self._file = self._conn, None, None
        if conn is not None:
            conn.close()

    def finish(self) -> None:
        """Store what is left of the drift, and close both stores."""
        try:
            self.flush_drift(everything=True)
        finally:
            self.close()
            if self.touches is not None:
                self.touches.close()

    def live(self) -> int:
        """One live pass. Returns the store's last `seq`."""
        with self._store() as conn:
            if self.runs is None:
                self.runs = recorded_runs(conn, self.harness.id, self.machine)
            before = self.runs
            self.runs, _ = collect_live(
                conn,
                self.harness,
                self.machine,
                before,
                at=datetime.now(UTC),
                caught_up=self.listed and not self.pending,
            )
            # Only a session the registry shows has a pid. One that has just gone is read once
            # more, for what it wrote before it ended.
            running = {session for session, run in self.runs.items() if run.pid}
            ended = {session for session, run in before.items() if run.pid} - running
            shown = running | ended
            self.tracked = {name: kept for name, kept in self.tracked.items() if name in shown}
            missing = {
                session
                for session in sorted(shown)
                if not self._read(conn, session, ended=session in ended)
            }
            for session, run in self.runs.items():
                # A state was recorded, so a transcript may be about to appear: look at once.
                if session not in before or before[session].at != run.at:
                    self.lookups.pop(session, None)
            for session in self._look_up(missing & running):
                self._read(conn, session)
            return last_seq(conn)

    def _read(self, conn: sqlite3.Connection, session: str, *, ended: bool = False) -> bool:
        """Read what is new in the files of `session`. False when its folder is not known, or no
        longer holds its transcript; the folder is then forgotten. A session that has just `ended`
        is read for the last time, so its files are listed again first."""
        now = self.clock()
        folder = self.folders.get(session)
        tracked = self.tracked.get(session)
        if tracked is not None and tracked.folder != folder:
            tracked = None
        last_look = None if tracked is None else tracked.last_look
        is_last = last_look is not None and now >= last_look
        if (
            tracked is None
            or is_last
            or ended
            or now >= tracked.listed_at + (CHANGED_EVERY if tracked.changed else DISCOVER_EVERY)
        ):
            settled, settled_at = (
                ({}, now)
                if tracked is None
                else self._settled(conn, tracked, at_once=is_last or ended)
            )
            quiet = set() if tracked is None else tracked.quiet & settled.keys()
            if ended:
                # Listed once more, for a meta file that said "finished" after they settled.
                settled = {key: path for key, path in settled.items() if key not in quiet}
                quiet = set()
            due = {} if tracked is None else tracked.due
            due = {key: at for key, at in due.items() if key in settled}
            sources, missing = live_sources(self.harness, self.folders, [session], skip=settled)
            if folder is None or missing:
                self._forget(session)
                return False
            tracked = _Tracked(folder, sources, now, settled_at, settled, quiet, due)
            tracked.last_look = None if is_last else last_look
            self.tracked[session] = tracked
        for source in tracked.sources:
            if source.key in tracked.settled:
                continue
            try:
                stats = _collect_source(
                    conn,
                    self.harness,
                    source,
                    self.machine,
                    READ_LIMIT,
                    touches=self.touches,
                    failures=self.failures,
                )
            except FileNotFoundError:
                if source.kind == "main":  # it moved, as when a session enters a worktree
                    self._forget(session)
                    return False
                tracked.note_change(now)
            except sqlite3.Error as error:
                self.failures.report("a live pass failed", error)
            except Exception as error:
                self.failures.report(f"cannot read {source.key}", error)
            else:
                self.drift.add(stats.versioned)
                if stats.partial:
                    # The sweep's slices read the rest, between live passes. Until then nothing is
                    # caught up, so no session is ended or guessed to be idle.
                    self._queue(source)
                if stats.files_read:
                    tracked.note_change(now)
                elif source.finished:
                    tracked.settled[source.key] = source.path
                elif source.kind != "main" and _silent_for(stats) >= QUIET_AFTER:
                    tracked.settled[source.key] = source.path
                    tracked.quiet.add(source.key)
        return True

    def _queue(self, source: Source) -> None:
        if all(queued.key != source.key for queued in self.pending):
            self.pending.append(source)

    def _settled(
        self, conn: sqlite3.Connection, tracked: _Tracked, *, at_once: bool
    ) -> tuple[dict[str, Path], float]:
        """The agents of `tracked` that are still settled, and when that was checked: one `stat`
        each, at most once in `FINISHED_EVERY` seconds unless `at_once`, and less often the longer
        ago the file was written (`QUIET_RATIO`). `tracked.due` is brought up to date."""
        now = self.clock()
        if not at_once and now < tracked.settled_at + FINISHED_EVERY:
            return tracked.settled, tracked.settled_at
        settled: dict[str, Path] = {}
        for key, path in tracked.settled.items():
            if not at_once and now < tracked.due.get(key, now):
                settled[key] = path
                continue
            try:
                status = path.stat()
                known = get_source(conn, _row_key(key, finished=key not in tracked.quiet))
            except OSError, sqlite3.Error:
                continue  # if it is still there, reading it reports what is wrong
            if known is not None and known[:2] == (status.st_size, status.st_mtime_ns):
                settled[key] = path
                wait = (time.time() - status.st_mtime) / QUIET_RATIO
                tracked.due[key] = now + min(max(wait, FINISHED_EVERY), SETTLED_MOST)
        return settled, now

    def _forget(self, session: str) -> None:
        self.folders.pop(session, None)
        self.tracked.pop(session, None)

    def _look_up(self, missing: set[str]) -> list[str]:
        """Those of `missing`, all the running sessions with no known folder, whose transcript a
        lookup finds now; their folders are then known. A session with no prompt yet has none,
        maybe for hours, so each miss doubles the wait before the next lookup."""
        self.lookups = {session: self.lookups[session] for session in missing & set(self.lookups)}
        found: list[str] = []
        for session in sorted(missing):
            now = self.clock()
            due, wait = self.lookups.get(session, (now, 0.0))
            if now < due:
                continue
            folder = _find_folder(self.harness, self.projects, session)
            if folder is None and now >= self.projects_due:
                self.projects_due = now + FOLDERS_EVERY
                # When they cannot be listed, the next sweep reports it.
                with contextlib.suppress(OSError):
                    listed = self.harness.folders()
                    new = sorted(set(listed).difference(self.projects))
                    self.projects = listed
                    folder = _find_folder(self.harness, new, session)
            if folder is None:
                wait = min(max(LOOKUP_FIRST, wait * 2), LOOKUP_MOST)
                self.lookups[session] = (now + wait, wait)
            else:
                self.lookups.pop(session, None)
                self.folders[session] = folder
                found.append(session)
        return found

    def queue_changed(self, paths: Iterable[Path]) -> None:
        """Queue, for the slices of a sweep, the sources among `paths`, files that were seen to
        change, that no live pass reads. It looks at each such file and lists no folder."""
        for path in paths:
            source = self.harness.source_of(path, skip=self.tracked)
            if source is not None:
                self._queue(source)

    def list_sources(self) -> _Listing:
        """Every source, session folder, and project folder. It opens no connection and changes
        nothing here, so it may run beside the other calls. Raises `OSError` when the
        project folders cannot be listed: `Harness.sources` finds nothing then, which is not the
        same as no files."""
        sources = self.harness.sources()
        return _Listing(sources, session_folders(self.harness, sources), self.harness.folders())

    def start_sweep(self, listing: _Listing) -> None:
        """Take what `list_sources` returned as the sweep to do."""
        self.folders = listing.folders
        self.projects = listing.projects
        self.pending.extend(listing.sources)
        self.listed = True
        if self.unfilled is None:
            self.unfilled = deque((source, 0) for source in listing.sources)

    def sweep_slice(self) -> int:
        """Collect pending sources for `SLICE_SECONDS`, and once there are none, fill the touch
        store (`_fill`). Returns the store's last `seq`."""
        deadline = time.monotonic() + SLICE_SECONDS
        if not self.pending and self.unfilled:
            self._fill(self.unfilled, deadline)
        with self._store() as conn:
            while self.pending and time.monotonic() < deadline:
                # Taken off first, so one that cannot be stored is not tried again and again.
                source = self.pending.popleft()
                stats = collect_files(
                    conn,
                    self.harness,
                    self.machine,
                    [source],
                    failures=self.failures,
                    limit=READ_LIMIT,
                    touches=self.touches,
                )
                self.drift.add(stats.versioned)
                if stats.partial:
                    self._queue(source)  # behind the others
                tracked = self.tracked.get(source.session)
                if stats.files_read and tracked is not None:
                    # The next live pass will not see that change.
                    tracked.note_change(self.clock())
                    tracked.settled.pop(source.key, None)  # a settled agent that ran again
                    tracked.quiet.discard(source.key)
            return last_seq(conn)

    def _fill(self, unfilled: deque[tuple[Source, int]], deadline: float) -> None:
        """Read the sources of `unfilled` again, until `deadline`, for the touches from before there
        was a store for them. The events in them are stored already, so a pass that looks for what
        is new never comes to these lines: after an upgrade the map would be empty although agents
        worked all day. It is done once for a store. A touch that is there already is not added
        again. When touches cannot be kept it is given up, and done at the next start."""
        if self.touches is None:
            unfilled.clear()
            return
        try:
            if self.touches.is_filled(self.harness.id):
                unfilled.clear()
                return
            since = self.touches.since()
            while unfilled and time.monotonic() < deadline:
                source, offset = unfilled.popleft()
                try:
                    if source.path.stat().st_mtime < since.timestamp():
                        continue
                    parsed = self.harness.parse(
                        source,
                        offset,
                        machine=self.machine,
                        home=str(Path.home()),
                        limit=READ_LIMIT,
                        touches_since=since,
                    )
                except Exception as error:  # one bad file must not hide the ones after it
                    self.failures.report(f"cannot read {source.key}", error)
                    continue
                if parsed.touches:
                    self.touches.add(parsed.touches)
                if parsed.more:
                    unfilled.appendleft((source, parsed.offset))
            if not unfilled:
                self.touches.set_filled(self.harness.id)
        except Exception as error:
            unfilled.clear()
            self.failures.report("cannot keep touches", error)

    def flush_drift(self, *, everything: bool = False) -> int:
        """Store the drift events that are due (`DriftTotals.flush`). Returns the last `seq`."""
        with self._store() as conn:
            self.drift.flush(conn, everything=everything)
            return last_seq(conn)


async def run(
    store: Callable[[], sqlite3.Connection],
    harness: Harness,
    machine: str,
    feed: FleetFeed,
    scanned: asyncio.Event,
    *,
    changes: deque[Path] | None = None,
    touches: TouchKeeper | None = None,
    live_every: float = 0.5,
    sweep_every: float = 300.0,
    sweep_gap: float = 30.0,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Collect until cancelled: a live pass every `live_every` seconds, and a sweep at start,
    `sweep_every` seconds after the last one, and when `scanned` is set. A sweep clears `scanned`.
    The files in `changes`, which the caller adds to as it sees them change, are taken out and read
    without a sweep (`_Passes.queue_changed`).
    When it is set again within `sweep_gap` seconds of a sweep that did, it stays set until then.
    A sweep whose files cannot be listed is tried again after `sweep_gap` seconds, and what was
    known before it stays, `scanned` included.

    What the passes did not understand is stored as `adapter.drift` events (`DriftTotals`) when its
    day is over, and when this is cancelled.

    `store` opens the fleet store. It is called in the one worker thread that every pass runs in,
    at the first pass and again after one that failed, and the connection is closed in that thread
    when this ends (`_Passes._store`). `touches`, when given, gets the files that tool calls used,
    in that thread too, and is closed with it. `feed` gets the store's last `seq` when it moves.
    `clock` tells the seconds that pace the loop.

    Listing the files of a sweep touches no database, so live passes go on beside it, in another
    thread. Reading them is done in slices between live passes, so the store has one writer. A
    pass that fails is logged, and the loop goes on at its normal pace."""
    failures = FailureLog(clock)
    passes = _Passes(store, harness, machine, clock, failures, touches)
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vigil-collector")
    listing: asyncio.Task[_Listing] | None = None
    after_scan = False  # the sweep under way cleared `scanned`
    next_live = next_sweep = next_scanned = next_slice = clock()
    try:
        while True:
            if listing is not None and listing.done():
                next_sweep = clock() + sweep_every
                try:
                    passes.start_sweep(listing.result())
                except Exception as error:
                    failures.report("a sweep pass failed", error)
                    next_sweep = clock() + sweep_gap
                    if after_scan:
                        scanned.set()
                listing = None
                if after_scan:
                    next_scanned = clock() + sweep_gap
            elif listing is None and not passes.pending:
                if clock() >= next_sweep or (scanned.is_set() and clock() >= next_scanned):
                    after_scan = scanned.is_set()
                    scanned.clear()
                    listing = asyncio.create_task(asyncio.to_thread(passes.list_sources))

            if changes:
                seen = [changes.popleft() for _ in range(len(changes))]
                try:
                    await in_thread(functools.partial(passes.queue_changed, seen), worker)
                except Exception as error:
                    failures.report("cannot look at a changed file", error)

            if clock() >= next_live:
                try:
                    feed.publish(await in_thread(passes.live, worker))
                except Exception as error:
                    failures.report("a live pass failed", error)
                next_live = clock() + live_every
                if passes.drift.due():
                    try:
                        feed.publish(await in_thread(passes.flush_drift, worker))
                    except Exception as error:
                        failures.report("cannot store drift", error)
            elif (passes.pending or passes.unfilled) and clock() >= next_slice:
                try:
                    feed.publish(await in_thread(passes.sweep_slice, worker))
                except Exception as error:
                    failures.report("a sweep pass failed", error)
                    next_slice = next_live
            elif listing is not None:
                await asyncio.wait({listing}, timeout=max(0.0, next_live - clock()))
            else:
                await asyncio.sleep(max(0.0, next_live - clock()))
    finally:
        # No pass is under way: `in_thread` waits for its thread. The connection is that
        # thread's, so it stores what is left and closes it, and this waits for it as it waited
        # for the store when it did so itself.
        try:
            worker.submit(passes.finish).result()
        except Exception as error:
            failures.report("cannot store drift", error)
        worker.shutdown()
        if listing is not None:
            # It holds no connection, so its thread is left to end by itself.
            listing.cancel()
            await asyncio.gather(listing, return_exceptions=True)
