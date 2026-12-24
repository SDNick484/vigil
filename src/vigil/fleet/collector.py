"""The collector: Claude Code's files on this machine into the fleet store.

There are two kinds of pass. A live pass reads the session registry and the files of the sessions
it shows. A sweep reads every source whose size or modification time changed. `run` repeats both
by polling, because file watching is silent when the Claude home is on a Windows drive under WSL2.

Files are only ever opened for reading. Nothing logged here holds more than a source's key and the
type of an exception: an exception's own text can hold a path or a transcript line."""

import asyncio
import contextlib
import logging
import sqlite3
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from vigil.fleet.feed import FleetFeed
from vigil.fleet.store import (
    RunRow,
    append,
    get_source,
    last_seq,
    live_states,
    run_state,
    set_source,
)
from vigil.harness.claude.events import (
    HARNESS,
    SourceFile,
    discover,
    discover_session,
    finish_event,
    parse_source,
)
from vigil.harness.claude.live import LiveRun, advance, read_registry, state_events

log = logging.getLogger(__name__)

SEARCH_EVERY = 5.0
"""The least time (s) between two sweeps made to look for a live session's folder."""
SLICE_SECONDS = 0.1
"""How long one slice of a sweep may hold up a live pass; the file it is reading is finished."""


@dataclass(frozen=True, slots=True)
class CollectStats:
    """What one pass over files did."""

    files_read: int
    events_new: int
    """Events really stored: one that an earlier pass stored is not counted."""
    drift: Counter[str]


def collect_files(
    conn: sqlite3.Connection,
    claude_home: Path,
    machine: str,
    sources: Sequence[SourceFile] | None = None,
) -> CollectStats:
    """Read what is new in `sources` (default: every source under `claude_home`) into the store.

    A source is read when its size or modification time differs from what is recorded, from the
    recorded offset, or from 0 when the file is now shorter than that. A file that cannot be read
    is logged by its key and skipped."""
    files_read = events_new = 0
    drift: Counter[str] = Counter()
    for source in discover(claude_home) if sources is None else sources:
        # The meta file can say "finished" after the transcript's last line was read. A finished
        # source is recorded under a key of its own, so that change alone causes one more read.
        key = f"{source.key}#finished" if source.finished else source.key
        known = get_source(conn, key)
        try:
            stat = source.path.stat()
            if known is not None and known[:2] == (stat.st_size, stat.st_mtime_ns):
                continue
            if known is None and source.finished:
                known = get_source(conn, source.key)
            offset = 0 if known is None or known[2] > stat.st_size else known[2]
            parsed = parse_source(source, offset, machine=machine)
        except sqlite3.Error:
            raise
        except Exception as error:  # one bad file must not hide the ones after it
            log.warning("fleet: cannot read %s: %s", source.key, type(error).__name__)
            continue
        events = parsed.events
        if source.finished:
            modified = datetime.fromtimestamp(stat.st_mtime, UTC)
            events = [*events, finish_event(source, machine=machine, at=modified)]
        events_new += append(conn, events)
        # After the events: a stop between the two only reads the same lines again.
        set_source(conn, key, stat.st_size, stat.st_mtime_ns, parsed.offset)
        files_read += 1
        drift += parsed.drift
    return CollectStats(files_read, events_new, drift)


def session_folders(sources: Iterable[SourceFile]) -> dict[str, Path]:
    """The project folder of each session whose main transcript is in `sources`."""
    return {source.session: source.path.parent for source in sources if source.kind == "main"}


def live_sources(
    claude_home: Path, folders: Mapping[str, Path], sessions: Iterable[str]
) -> tuple[list[SourceFile], set[str]]:
    """The sources of `sessions`, and those of `sessions` whose folder is not in `folders`."""
    sources: list[SourceFile] = []
    missing: set[str] = set()
    for session in sessions:
        folder = folders.get(session)
        if folder is None:
            missing.add(session)
        else:
            sources += discover_session(claude_home, folder, session)
    return sources, missing


def _recorded(row: RunRow) -> LiveRun:
    """A stored run as the live map holds it. It has no pid: no registry file was read for it."""
    return LiveRun(row.session, row.state, row.waiting_on, at=row.state_at, version=None, pid=0)


def recorded_runs(conn: sqlite3.Connection, machine: str) -> dict[str, LiveRun]:
    """The map a collector starts from: the sessions the store does not say are idle. Those that
    ended while no collector ran are then corrected by the first live pass."""
    return {row.session: _recorded(row) for row in live_states(conn, machine, HARNESS)}


def collect_live(
    conn: sqlite3.Connection,
    claude_home: Path,
    machine: str,
    before: Mapping[str, LiveRun],
    *,
    at: datetime,
) -> tuple[dict[str, LiveRun], int]:
    """Record what changed in the session registry since `before`, the map of what was last
    recorded for each session. Returns the next map and how many events were new.

    The map is a cache of the store. A session new to it is looked up there first, or one that was
    forgotten could come back with a state older than the one stored."""
    now = read_registry(claude_home, previous=before)
    known = dict(before)
    for session in now or {}:
        if session not in known:
            row = run_state(conn, machine, HARNESS, session)
            if row is not None:
                known[session] = _recorded(row)
    events = state_events(known, now, machine=machine, at=at)
    new = append(conn, events)
    return advance(known, now, events, at=at), new


@dataclass
class _Passes:
    """The work `run` hands to a worker thread, one call at a time, and what it keeps between
    calls. Each call opens a connection, and closes it in the same thread."""

    store: Callable[[], sqlite3.Connection]
    claude_home: Path
    machine: str
    folders: dict[str, Path] = field(default_factory=dict)
    pending: deque[SourceFile] = field(default_factory=deque)
    """The sources the sweep under way has not looked at yet."""
    runs: dict[str, LiveRun] | None = None
    """What was last recorded for each session; None until it was read from the store."""
    lost: bool = False
    """Whether the last live pass saw a running session whose folder is not known."""

    def live(self) -> int:
        """One live pass. Returns the store's last `seq`."""
        with contextlib.closing(self.store()) as conn:
            if self.runs is None:
                self.runs = recorded_runs(conn, self.machine)
            before = self.runs
            self.runs, _ = collect_live(
                conn, self.claude_home, self.machine, before, at=datetime.now(UTC)
            )
            # Only a session the registry shows has a pid. One that has just gone is read once
            # more, for what it wrote before it ended.
            running = {session for session, run in self.runs.items() if run.pid}
            ended = {session for session, run in before.items() if run.pid} - running
            sources, missing = live_sources(self.claude_home, self.folders, running | ended)
            self.lost = not missing.isdisjoint(running)
            collect_files(conn, self.claude_home, self.machine, sources)
            return last_seq(conn)

    def sweep_slice(self) -> int:
        """Collect pending sources for `SLICE_SECONDS`. Returns the store's last `seq`."""
        deadline = time.monotonic() + SLICE_SECONDS
        with contextlib.closing(self.store()) as conn:
            while self.pending and time.monotonic() < deadline:
                # Taken off first, so one that cannot be stored is not tried again and again.
                source = self.pending.popleft()
                collect_files(conn, self.claude_home, self.machine, [source])
            return last_seq(conn)


async def _in_thread(work: Callable[[], int]) -> int:
    """Run `work` in a thread. When cancelled, even more than once, wait for it to end, so that no
    connection it opened outlives the caller."""
    task = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # retrieved, or asyncio would log it with its text
        raise


def _log_failure(kind: str, error: BaseException) -> None:
    log.error("fleet: a %s pass failed: %s", kind, type(error).__name__)


async def run(
    store: Callable[[], sqlite3.Connection],
    claude_home: Path,
    machine: str,
    feed: FleetFeed,
    scanned: asyncio.Event,
    *,
    live_every: float = 0.5,
    sweep_every: float = 300.0,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Collect until cancelled: a live pass every `live_every` seconds, and a sweep at start, when
    `scanned` is set (it is cleared), `sweep_every` seconds after the last one, and to look for a
    live session's folder, at most once in `SEARCH_EVERY` seconds.

    `store` opens the fleet store, and is called in worker threads. `feed` gets the store's last
    `seq` when it moves. `clock` tells the seconds that pace the loop.

    Listing the files of a sweep touches no database, so live passes go on beside it. Reading them
    is done in slices between live passes, so the store has one writer. A pass that fails is
    logged, and the loop goes on at its normal pace."""
    passes = _Passes(store, claude_home, machine)
    listing: asyncio.Task[list[SourceFile]] | None = None
    searching = False  # the sweep under way was made to look for a session's folder
    next_live = next_sweep = next_search = next_slice = clock()
    try:
        while True:
            if listing is not None and listing.done():
                try:
                    sources = listing.result()
                except Exception as error:
                    _log_failure("sweep", error)
                else:
                    passes.folders = session_folders(sources)
                    passes.pending.extend(sources)
                    passes.lost = False  # until a live pass has looked in the new folders
                listing = None
                next_sweep = clock() + sweep_every
                if searching:
                    next_search = clock() + SEARCH_EVERY
            elif listing is None and not passes.pending:
                searching = passes.lost and clock() >= next_search
                if scanned.is_set() or searching or clock() >= next_sweep:
                    scanned.clear()
                    listing = asyncio.create_task(asyncio.to_thread(discover, claude_home))

            if clock() >= next_live:
                try:
                    feed.publish(await _in_thread(passes.live))
                except Exception as error:
                    _log_failure("live", error)
                next_live = clock() + live_every
            elif passes.pending and clock() >= next_slice:
                try:
                    feed.publish(await _in_thread(passes.sweep_slice))
                except Exception as error:
                    _log_failure("sweep", error)
                    next_slice = next_live
            elif listing is not None:
                await asyncio.wait({listing}, timeout=max(0.0, next_live - clock()))
            else:
                await asyncio.sleep(max(0.0, next_live - clock()))
    finally:
        if listing is not None:
            # It holds no connection, so its thread is left to end by itself.
            listing.cancel()
            await asyncio.gather(listing, return_exceptions=True)
