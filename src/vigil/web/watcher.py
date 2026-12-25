"""Keep the index current while the service runs.

`run` scans once at startup and then works in one of two modes, chosen by the type of the mount that
holds `<claude_home>/projects` (`vigil.mounts.watch_mode`):

- Where file change notifications arrive, it watches that folder with `watchfiles` (inotify) and
  scans again when a transcript changes, at most about once per `debounce_ms` while files keep
  changing. A full rescan also runs every `RESCAN_EVERY` seconds as a safety net for missed events.
  A change to a transcript scans that file alone, and a change to another file, such as an
  agent's, scans nothing: the index holds no such file. A deleted file scans everything.
- Where they cannot (a Windows drive under WSL2), it polls instead (`LiveFiles`): every
  `POLL_EVERY` seconds it reads Claude Code's session registry and looks at the transcripts of the
  running sessions only, and every `NARROW_RESCAN_EVERY` seconds it scans everything.

Scans are incremental (see `vigil.index.scanner`), so a rescan that finds nothing new is cheap.

Scans run in a worker thread with their own index connection, so the event loop never blocks on
SQLite or file reads. A failing scan is logged and retried on the next change or rescan; the
watcher itself only stops when its task is cancelled. It only reads under the Claude home.
"""

import asyncio
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from watchfiles import Change, awatch

from vigil.harness.claude.live import LiveRun, read_registry
from vigil.index.scanner import ScanStats, scan
from vigil.mounts import WatchMode, watch_mode

log = logging.getLogger(__name__)

DEBOUNCE_MS = 1000
RESCAN_EVERY = 600.0
POLL_EVERY = 0.5
"""How often (s) the running sessions are looked at, where no notifications arrive."""
NARROW_RESCAN_EVERY = 300.0
"""How often (s) everything is scanned there: a session that is in no registry is found by this."""
LOOKUP_MOST = 60.0
"""The most seconds between two searches for the transcript of a running session that has none."""
TICK_MS = 1000
"""How often (ms) the watch wakes up with no changes, to check whether a rescan is due."""
RETRY_AFTER = 30.0
"""How long (s) to wait before watching again when `projects` is missing or the watch failed."""


def _is_transcript(change: Change, path: str) -> bool:
    return path.endswith(".jsonl")


class LiveFiles:
    """The transcripts of the running sessions, and which of them changed since the last look.

    It only reads under the Claude home: the registry (`sessions/`), one `stat` for each file of a
    running session, and, to find a file, one `stat` for each project folder. A session with no
    transcript yet (no prompt so far) is searched for less and less often, and again at once when
    its registry state changes."""

    def __init__(
        self,
        claude_home: Path,
        clock: Callable[[], float] = time.monotonic,
        first_wait: float = POLL_EVERY,
    ) -> None:
        self._claude_home = claude_home
        self._clock = clock
        self._first_wait = first_wait
        self._runs: dict[str, LiveRun] = {}
        self._paths: dict[str, list[Path]] = {}
        """The transcripts of each running session: two, at times, after it entered a worktree."""
        self._lookups: dict[str, tuple[float, float]] = {}
        """For a session with none: when to search again, and how long that wait was."""
        self._seen: dict[Path, tuple[int, int]] = {}
        """The size and modification time of each file when it was last looked at."""

    def changed(self) -> list[Path]:
        """The transcripts of running sessions that are new or differ from the last call. One that
        has just left the registry is looked at once more, for what it wrote before it ended."""
        before = self._runs
        now = read_registry(self._claude_home, previous=before, skip_gone=True)
        if now is None:  # the registry cannot be listed: nothing is known to have ended
            now = before
        changed: list[Path] = []
        for session in sorted(before.keys() | now.keys()):
            old, run = before.get(session), now.get(session)
            if old is None or run is None or old.at != run.at:
                self._lookups.pop(session, None)
                self._find(session)
            elif not self._paths.get(session):
                due = self._lookups.get(session)
                if due is None or self._clock() >= due[0]:
                    self._find(session)
            changed += self._look(session)
            if run is None:
                for path in self._paths.pop(session, []):
                    self._seen.pop(path, None)
                self._lookups.pop(session, None)
        self._runs = now
        return changed

    def forget(self, paths: Iterable[Path]) -> None:
        """Report `paths` again at the next call: scanning them failed."""
        for path in paths:
            self._seen.pop(path, None)

    def _find(self, session: str) -> None:
        """Search every project folder for the transcripts of `session`. A session id holds no
        path separator (`read_registry` checks its shape)."""
        try:
            folders = sorted((self._claude_home / "projects").iterdir())
        except OSError:
            folders = []
        found = [path for folder in folders if (path := folder / f"{session}.jsonl").is_file()]
        self._paths[session] = found
        if found:
            self._lookups.pop(session, None)
            return
        wait = self._lookups.get(session, (0.0, 0.0))[1]
        wait = min(max(self._first_wait, wait * 2), LOOKUP_MOST)
        self._lookups[session] = (self._clock() + wait, wait)

    def _look(self, session: str) -> list[Path]:
        changed: list[Path] = []
        for path in list(self._paths.get(session, [])):
            try:
                status = path.stat()
            except OSError:
                # Moved: search again at the next call.
                self._paths[session].remove(path)
                self._seen.pop(path, None)
                self._lookups.pop(session, None)
                continue
            state = (status.st_size, status.st_mtime_ns)
            if self._seen.get(path) != state:
                self._seen[path] = state
                changed.append(path)
        return changed


def _sort(
    changes: Iterable[tuple[Change, str]], projects: Path
) -> tuple[list[Path], list[Path], bool]:
    """Of `changes` under `projects`: the files written or new, those of them that are transcripts
    the index holds (`projects/*/*.jsonl`), and whether only a scan of everything will do. It is
    so when a file is gone, since one that moved is gone from where it was, and when a file is
    named by a path that is not under `projects`, which the watch is not known to do."""
    written = sorted({Path(path) for change, path in changes if change is not Change.deleted})
    everything = any(change is Change.deleted for change, _ in changes)
    transcripts = []
    for path in written:
        if not path.is_relative_to(projects):
            everything = True
        elif path.parent.parent == projects:
            transcripts.append(path)
    return written, transcripts, everything


def _scan_once(
    conn_factory: Callable[[], sqlite3.Connection],
    claude_home: Path,
    paths: list[Path] | None = None,
) -> ScanStats:
    conn = conn_factory()
    try:
        return scan(conn, claude_home, paths)
    finally:
        conn.close()


async def _scan(
    conn_factory: Callable[[], sqlite3.Connection],
    claude_home: Path,
    on_scan: Callable[[ScanStats], None] | None,
    paths: list[Path] | None = None,
) -> bool:
    """Scan `paths` (default: everything). False when the scan failed as a whole."""
    try:
        stats = await asyncio.to_thread(_scan_once, conn_factory, claude_home, paths)
    except Exception:
        log.exception("scanning %s failed; will retry", claude_home)
        return False
    if stats.sessions_updated or stats.errors:
        log.info(
            "scanned %d transcripts: %d sessions updated, %d errors",
            stats.files_seen,
            stats.sessions_updated,
            stats.errors,
        )
    if on_scan is not None:
        on_scan(stats)
    return True


async def _poll(
    conn_factory: Callable[[], sqlite3.Connection],
    claude_home: Path,
    *,
    poll_every: float,
    rescan_every: float,
    on_scan: Callable[[ScanStats], None] | None,
    on_change: Callable[[list[Path]], None] | None,
    on_ready: Callable[[], None] | None,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[object]],
) -> None:
    """The mode for a Claude home that sends no notifications."""
    live = LiveFiles(claude_home, clock, poll_every)

    async def look() -> list[Path]:
        try:
            return await asyncio.to_thread(live.changed)
        except Exception:
            log.exception("looking at the running sessions failed; will retry")
            return []

    # Looked at before the scan, so that what is written during it is seen afterwards.
    await look()
    await _scan(conn_factory, claude_home, on_scan)
    last_full = clock()
    if on_ready is not None:
        on_ready()
    while True:
        await sleep(poll_every)
        changed = await look()
        if changed and on_change is not None:
            on_change(changed)
        if clock() - last_full >= rescan_every:
            await _scan(conn_factory, claude_home, on_scan)
            last_full = clock()
        elif changed and not await _scan(conn_factory, claude_home, on_scan, changed):
            live.forget(changed)


async def run(
    conn_factory: Callable[[], sqlite3.Connection],
    claude_home: Path,
    *,
    debounce_ms: int = DEBOUNCE_MS,
    rescan_every: float | None = None,
    tick_ms: int = TICK_MS,
    retry_after: float = RETRY_AFTER,
    on_scan: Callable[[ScanStats], None] | None = None,
    on_change: Callable[[list[Path]], None] | None = None,
    on_ready: Callable[[], None] | None = None,
    mode: WatchMode | None = None,
    poll_every: float = POLL_EVERY,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> None:
    """Scan, then watch `claude_home/projects` and rescan on change, until cancelled.

    `mode` is found from the mount table when not given. `rescan_every` defaults to the mode's own
    interval. `debounce_ms`, `tick_ms`, and `retry_after` apply to watching for notifications;
    `poll_every`, `clock`, and `sleep` to polling.

    `on_scan` is called after every successful scan. `on_change` is called with the files that
    were seen to change (written or new, not deleted), agents' files included where notifications
    arrive, before they are scanned. `on_ready` is called once, when the watch is
    in place: a transcript written after that is indexed within about `debounce_ms` plus the time
    the scan takes.
    """
    if mode is None:
        mode = await asyncio.to_thread(watch_mode, claude_home)
    log.info(
        "watcher: %s: %s",
        "polling the running sessions" if mode.narrow else "waiting for change notifications",
        mode.reason,
    )
    if mode.narrow:
        await _poll(
            conn_factory,
            claude_home,
            poll_every=poll_every,
            rescan_every=NARROW_RESCAN_EVERY if rescan_every is None else rescan_every,
            on_scan=on_scan,
            on_change=on_change,
            on_ready=on_ready,
            clock=clock,
            sleep=sleep,
        )
        return
    rescan_every = RESCAN_EVERY if rescan_every is None else rescan_every
    projects = claude_home / "projects"
    await _scan(conn_factory, claude_home, on_scan)
    ready = False
    while True:
        if not projects.is_dir():
            # Nothing to watch yet (Claude Code has not run); look again later.
            await asyncio.sleep(retry_after)
            await _scan(conn_factory, claude_home, on_scan)
            continue
        last_scan = time.monotonic()
        first = True
        failed = False  # a scan of some files failed: the next one is of everything
        try:
            async for changes in awatch(
                projects,
                watch_filter=_is_transcript,
                debounce=debounce_ms,
                rust_timeout=tick_ms,
                yield_on_timeout=True,
            ):
                # The first yield (a change or a tick) proves the watch exists; scan once more to
                # catch anything written between the startup scan and the watch starting.
                due = time.monotonic() - last_scan >= rescan_every
                written, transcripts, everything = _sort(changes, projects)
                if written and on_change is not None:
                    on_change(written)
                if first or due or everything or failed:
                    failed = False
                    await _scan(conn_factory, claude_home, on_scan)
                    last_scan = time.monotonic()
                elif transcripts:
                    failed = not await _scan(conn_factory, claude_home, on_scan, transcripts)
                first = False
                if not ready:
                    ready = True
                    if on_ready is not None:
                        on_ready()
        except OSError as error:
            log.warning("cannot watch %s: %s; retrying in %s s", projects, error, retry_after)
        # The watch ended (the folder went away, or an error); scan, wait, and watch again.
        await asyncio.sleep(retry_after)
        await _scan(conn_factory, claude_home, on_scan)
