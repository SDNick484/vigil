"""The touch store, `touches.db` (`vigil.paths.touches_path`). It holds paths, so it is a file
of its own that only the owner can read, and keeps a touch for `KEEP`. Every function that writes
commits before it returns."""

import asyncio
import contextlib
import functools
import logging
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from vigil.fleet.threads import in_thread
from vigil.harness import Touch
from vigil.index.db import connect_private, to_db

log = logging.getLogger(__name__)

KEEP = timedelta(hours=24)
"""How long after its call a touch is kept."""
EVERY = 600.0
"""Seconds between two looks for touches that are too old."""


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


def open_store(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the touch store at `path`, readable by its owner only."""
    return connect_private(path, package="vigil.touches")


def record(conn: sqlite3.Connection, touches: Iterable[Touch], *, now: datetime) -> int:
    """Store the touches that are not already stored, in one transaction, but for those older than
    `KEEP`. Returns how many were new.

    What a call was known to touch while it ran (`ok` None) goes when the same call ends, and does
    not come back."""
    oldest = to_db(now - KEEP)
    added = 0
    with conn:
        for touch in touches:
            at = to_db(touch.ts)
            if at is None or oldest is None or at < oldest:
                continue
            call = (touch.harness, touch.call_id)
            if touch.ok is None:
                ended = conn.execute(
                    "SELECT 1 FROM touches WHERE harness = ? AND call_id = ? AND ok IS NOT NULL",
                    call,
                ).fetchone()
                if ended is not None:
                    continue
            else:
                conn.execute(
                    "DELETE FROM touches WHERE harness = ? AND call_id = ? AND ok IS NULL", call
                )
            added += conn.execute(
                "INSERT OR IGNORE INTO touches (ts, harness, session, run, call_id, path, op, "
                "first_line, last_line, ok) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    at,
                    touch.harness,
                    touch.session,
                    touch.run,
                    touch.call_id,
                    touch.path,
                    touch.op,
                    touch.first_line,
                    touch.last_line,
                    touch.ok,
                ),
            ).rowcount
    return added


def recent(conn: sqlite3.Connection, since: datetime) -> list[Touch]:
    """The touches of calls made at `since` or later, oldest first."""
    rows = conn.execute("SELECT * FROM touches WHERE ts >= ? ORDER BY ts, seq", (to_db(since),))
    return [
        Touch(
            ts=datetime.fromisoformat(row["ts"]),
            harness=row["harness"],
            session=row["session"],
            run=row["run"],
            call_id=row["call_id"],
            path=row["path"],
            op=row["op"],
            first_line=row["first_line"],
            last_line=row["last_line"],
            ok=None if row["ok"] is None else bool(row["ok"]),
        )
        for row in rows
    ]


def expire(conn: sqlite3.Connection, now: datetime) -> int:
    """Delete the touches older than `KEEP`. Returns how many."""
    with conn:
        return conn.execute("DELETE FROM touches WHERE ts < ?", (to_db(now - KEEP),)).rowcount


def remove(path: Path) -> None:
    """Delete the store at `path`, with SQLite's files beside it, if it is there."""
    for name in (path.name, f"{path.name}-wal", f"{path.name}-shm"):
        path.with_name(name).unlink(missing_ok=True)


def _expire_in(path: Path, now: datetime) -> None:
    with contextlib.closing(open_store(path)) as conn:
        expire(conn, now)


async def run(path: Path, *, clock: Callable[[], datetime] = utc_now, every: float = EVERY) -> None:
    """Delete what is too old from the store at `path`, at once and then every `every` seconds,
    until cancelled. A store that is not there is not made. A failure is logged by its type only,
    and tried again."""
    while True:
        now = clock()
        try:
            if path.is_file():
                await in_thread(functools.partial(_expire_in, path, now))
        except Exception as error:
            log.warning("touches: expiry failed: %s", type(error).__name__)
        await asyncio.sleep(every)


async def discard(path: Path) -> None:
    """`remove` the store at `path`, for a service that keeps no touches. A failure is logged by its
    type only."""
    try:
        await in_thread(functools.partial(remove, path))
    except OSError as error:
        log.warning("touches: the store could not be deleted: %s", type(error).__name__)


class Keeper:
    """The touches the collector finds, put into the store at `path`: what `vigil.fleet.collector`
    asks for as `TouchKeeper`. The store is opened by the first touch and kept open, all in the
    collector's one thread. A failure closes it, and the next touch opens it again, as when the
    file was deleted or replaced."""

    def __init__(self, path: Path, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._path = path
        self._clock = clock
        self._conn: sqlite3.Connection | None = None
        self._file: tuple[int, int] | None = None

    def since(self) -> datetime:
        """The time of the oldest call worth telling."""
        return self._clock() - KEEP

    def add(self, touches: Iterable[Touch]) -> None:
        """Store `touches` (`record`). Raises what the store raises."""
        try:
            if self._conn is not None and self._file != self._on_disk():
                self.close()
            if self._conn is None:
                self._conn = open_store(self._path)
                self._file = self._on_disk()
            record(self._conn, touches, now=self._clock())
        except BaseException:
            self.close()
            raise

    def is_filled(self, harness: str) -> bool:
        """Whether `set_filled` was called for `harness` since the store was made. Asking makes no
        store. Raises what the store raises."""
        if not self._path.is_file():
            return False
        with contextlib.closing(open_store(self._path)) as conn:
            asked = conn.execute("SELECT 1 FROM filled WHERE harness = ?", (harness,))
            return asked.fetchone() is not None

    def set_filled(self, harness: str) -> None:
        """Remember that the store has the touches of `harness` from before it was made. Raises
        what the store raises."""
        with contextlib.closing(open_store(self._path)) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO filled (harness) VALUES (?)", (harness,))

    def _on_disk(self) -> tuple[int, int] | None:
        try:
            status = self._path.stat()
        except OSError:
            return None
        return status.st_dev, status.st_ino

    def close(self) -> None:
        """Close the store, if it is open."""
        conn, self._conn, self._file = self._conn, None, None
        if conn is not None:
            conn.close()
