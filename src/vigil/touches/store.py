"""The touch store, `touches.db` (`vigil.paths.touches_path`). It holds paths, so it is a file
of its own that only the owner can read, and keeps a touch for `KEEP`. Every function that writes
commits before it returns."""

import asyncio
import contextlib
import functools
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, get_args

from vigil.fleet.threads import in_thread
from vigil.index.db import connect, to_db

log = logging.getLogger(__name__)

Op = Literal["read", "search", "edit", "create", "delete"]

KEEP = timedelta(hours=24)
"""How long after its call a touch is kept."""
EVERY = 600.0
"""Seconds between two looks for touches that are too old."""


@dataclass(frozen=True, slots=True)
class Touch:
    """One use of a file by one tool call. It never holds a line's text, a search pattern, or a
    command. Making one that makes no sense raises `ValueError`, whose text holds no path."""

    ts: datetime
    """When the call was made."""
    harness: str
    session: str
    run: str
    call_id: str
    """As in the call's `tool.started` event."""
    path: str
    """Absolute."""
    op: Op
    first_line: int | None
    last_line: int | None
    """Counted from 1, and both None when the lines are not known."""
    ok: bool | None
    """Whether the call succeeded; None while it runs."""

    def __post_init__(self) -> None:
        if not self.path.startswith("/") or "\0" in self.path:
            raise ValueError("a touch needs an absolute path")
        try:
            self.path.encode()
        except UnicodeEncodeError:
            raise ValueError("a touch needs a path that can be written as UTF-8") from None
        if self.op not in get_args(Op):
            raise ValueError("a touch has no such operation")
        if self.first_line is None or self.last_line is None:
            if self.first_line is not self.last_line:
                raise ValueError("a touch has a first and a last line, or neither")
        elif not 1 <= self.first_line <= self.last_line:
            raise ValueError("a touch's lines are counted from 1, the first before the last")


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


_opening = threading.Lock()
"""Held while a store is opened: two connections that create one file together can fail."""


def open_store(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the touch store at `path`, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _opening:
        # SQLite gives its log files the mode of the database. The file is not opened when it is
        # there: closing it again would drop SQLite's own locks.
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        conn = connect(path, package="vigil.touches")
    conn.execute("PRAGMA secure_delete = ON")  # or a deleted path would stay in the file
    return conn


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
