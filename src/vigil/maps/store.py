"""What a hub keeps of the map data that machines send: `maps.db` (`vigil.paths.maps_path`).

It holds paths, so it is a file of its own that only the owner can read, and nothing in it is older
than `KEEP` by this hub's clock. It is made by the first machine that shares a repository."""

import asyncio
import contextlib
import hashlib
import json
import logging
import secrets
import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from vigil.fleet.store import RunRow
from vigil.fleet.threads import in_thread
from vigil.index.db import connect_private, to_db
from vigil.maps.draw import Drawer, Use, nothing
from vigil.maps.layout import FileSize
from vigil.maps.wire import Message, SentRepository

log = logging.getLogger(__name__)

KEEP = timedelta(hours=24)
"""How long after its call a use is kept, and how long after its last message a machine's data."""
EVERY = 600.0
"""Seconds between two looks for what is too old."""
MAX_STORED_BYTES = 16 * 1024 * 1024
"""Most that the lists of files of one machine may take together."""
MAX_STORED_USES = 20_000
"""Most uses kept for one repository; the oldest go first."""


LISTS_KEPT = 4
"""How many lists of files are kept in memory, to draw from again."""

_REPOSITORIES = """
SELECT r.id, r.machine, r.name, r.listing, r.changed, m.received_at, m.harnesses,
    ifnull((SELECT max(ts) FROM uses WHERE repository = r.id), m.received_at) AS used_at
FROM repositories r JOIN machines m USING (machine)
ORDER BY used_at DESC, r.machine, r.name
"""
"""Every repository, the one used last first."""


class NeedsAll(Exception):
    """The message adds to something that this hub does not have."""


class Full(Exception):
    """The machine's lists of files are too large together."""


class Taken(NamedTuple):
    base: str
    """What the machine's next message adds to."""
    revision: int
    """A number that grows with every message."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _id_of(machine: str, name: str) -> str:
    """What a page calls a repository: the same for as long as both names are."""
    return hashlib.sha256(f"{machine}\0{name}".encode()).hexdigest()[:12]


def _revision(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT number FROM revision").fetchone()[0])


def _use(row: sqlite3.Row) -> Use:
    return Use(
        ts=datetime.fromisoformat(row["ts"]),
        harness=row["harness"],
        run=row["run"],
        path=row["path"],
        op=row["op"],
        first_line=row["first_line"],
        last_line=row["last_line"],
        ok=None if row["ok"] is None else bool(row["ok"]),
    )


class HubMaps:
    """The map data of `machines`, the names in the hub's config. Safe to use from any thread: one
    thing is done at a time, on a connection that is closed after it."""

    def __init__(
        self, path: Path, machines: Iterable[str], *, clock: Callable[[], datetime] = _utc_now
    ) -> None:
        self._path = path
        self._machines = tuple(machines)
        self._clock = clock
        self._lock = threading.Lock()
        self._drawer = Drawer()
        self._lists: dict[tuple[str, str, str], Sequence[FileSize]] = {}

    def _open(self) -> sqlite3.Connection:
        return connect_private(self._path, "vigil.maps")

    def take(self, machine: str, message: Message) -> Taken:
        """Store what `machine` sent, all of it or nothing. Raises NeedsAll when the machine should
        begin again with a message without a base, Full, and what the store raises."""
        with self._lock:
            if not self._path.is_file():
                if message.base is not None:
                    raise NeedsAll
                if not message.repositories:
                    return Taken(secrets.token_hex(8), 0)  # which the next message will not fit
            with contextlib.closing(self._open()) as conn, conn:
                return self._take(conn, machine, message, self._clock())

    def _take(
        self, conn: sqlite3.Connection, machine: str, message: Message, now: datetime
    ) -> Taken:
        base = message.base
        if base is None:
            base = secrets.token_hex(8)
            conn.execute("DELETE FROM machines WHERE machine = ?", (machine,))
        else:
            known = conn.execute(
                "SELECT base FROM machines WHERE machine = ?", (machine,)
            ).fetchone()
            if known is None or known["base"] != base:
                raise NeedsAll
        conn.execute(
            "INSERT INTO machines (machine, base, received_at, harnesses) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (machine) DO UPDATE "
            "SET received_at = excluded.received_at, harnesses = excluded.harnesses",
            (machine, base, to_db(now), json.dumps(message.harnesses)),
        )
        conn.execute(
            "DELETE FROM repositories "
            "WHERE machine = ? AND name NOT IN (SELECT value FROM json_each(?))",
            (machine, json.dumps([one.name for one in message.repositories])),
        )
        for one in message.repositories:
            self._put(conn, machine, one, now)
        size = conn.execute(
            "SELECT sum(length(CAST(files AS BLOB)) + length(CAST(changed AS BLOB))) "
            "FROM repositories WHERE machine = ?",
            (machine,),
        ).fetchone()[0]
        if (size or 0) > MAX_STORED_BYTES:
            raise Full
        # By the clock, so that a store made anew goes on from the one before.
        revision = conn.execute(
            "UPDATE revision SET number = max(number + 1, ?) RETURNING number",
            (int(now.timestamp() * 1000),),
        ).fetchone()[0]
        return Taken(base, revision)

    def _put(
        self, conn: sqlite3.Connection, machine: str, sent: SentRepository, now: datetime
    ) -> None:
        row = conn.execute(
            "SELECT id, listing, files FROM repositories WHERE machine = ? AND name = ?",
            (machine, sent.name),
        ).fetchone()
        if sent.files is not None:
            listed = {file.path for file in sent.files}
            files = json.dumps(sent.files, ensure_ascii=False)
            number = conn.execute(
                "INSERT INTO repositories (machine, name, listing, files, changed) "
                "VALUES (?, ?, ?, ?, '[]') ON CONFLICT (machine, name) DO UPDATE "
                "SET listing = excluded.listing, files = excluded.files RETURNING id",
                (machine, sent.name, sent.listing, files),
            ).fetchone()[0]
            self._forget_unlisted(conn, number, listed)
            self._lists.pop((machine, sent.name, sent.listing), None)
        elif row is None or row["listing"] != sent.listing:
            raise NeedsAll
        else:
            number = row["id"]
            listed = {path for path, _ in json.loads(row["files"])} if sent.uses else set()
        if sent.changed is not None:
            conn.execute(
                "UPDATE repositories SET changed = ? WHERE id = ?",
                (json.dumps(sent.changed, ensure_ascii=False), number),
            )
        self._add_uses(conn, number, sent, listed, now)

    def _forget_unlisted(self, conn: sqlite3.Connection, number: int, listed: set[str]) -> None:
        rows = conn.execute("SELECT DISTINCT path FROM uses WHERE repository = ?", (number,))
        gone = [(number, path) for (path,) in rows.fetchall() if path not in listed]
        conn.executemany("DELETE FROM uses WHERE repository = ? AND path = ?", gone)

    def _add_uses(
        self,
        conn: sqlite3.Connection,
        number: int,
        sent: SentRepository,
        listed: set[str],
        now: datetime,
    ) -> None:
        received_at, oldest = to_db(now), now - KEEP
        for use in sent.uses:
            if use.path not in listed or use.at < oldest:
                continue
            call = (number, use.harness, use.call_id)
            if use.ok is None:
                ended = conn.execute(
                    "SELECT 1 FROM uses WHERE repository = ? AND harness = ? AND call_id = ? "
                    "AND ok IS NOT NULL",
                    call,
                ).fetchone()
                if ended is not None:
                    continue
            else:
                conn.execute(
                    "DELETE FROM uses WHERE repository = ? AND harness = ? AND call_id = ? "
                    "AND ok IS NULL",
                    call,
                )
            conn.execute(
                "INSERT OR IGNORE INTO uses (repository, ts, received_at, harness, run, call_id, "
                "path, op, first_line, last_line, ok, total) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    number,
                    to_db(min(use.at, now)),  # a machine's clock can be ahead
                    received_at,
                    *use[1:],
                ),
            )
        conn.execute(
            "DELETE FROM uses WHERE repository = ? AND seq NOT IN "
            "(SELECT seq FROM uses WHERE repository = ? ORDER BY ts DESC, seq DESC LIMIT ?)",
            (number, number, MAX_STORED_USES),
        )

    def revision(self) -> int:
        """The number of the last message stored; 0 when there is none."""
        with self._lock:
            if not self._path.is_file():
                return 0
            with contextlib.closing(self._open()) as conn:
                return _revision(conn)

    def read(
        self,
        *,
        cols: int,
        rows: int,
        minutes: int,
        silent: Collection[str],
        runs: Callable[[str, list[str]], Mapping[str, RunRow]],
        repo: str | None = None,
        have: str | None = None,
    ) -> dict[str, Any]:
        """The map of the repository `repo`, as `vigil.touches.view.Maps.read` gives a machine its
        own. `repositories` say which `machine` each is on, and `sent` when that of the one drawn
        last sent something. A call never runs on a machine that is `silent`. `runs` gives what is
        known of a machine's runs by their ids. `cursor` is the `revision`."""
        with self._lock:
            now = self._clock()
            if not self._path.is_file():
                return nothing(now, minutes, {}) | {"cursor": 0}
            with contextlib.closing(self._open()) as conn:
                answer = nothing(now, minutes, {}) | {"cursor": _revision(conn)}
                found = conn.execute(_REPOSITORIES).fetchall()
                if not found:
                    return answer
                ids = [_id_of(row["machine"], row["name"]) for row in found]
                chosen = found[ids.index(repo) if repo in ids else 0]
                uses = conn.execute(
                    "SELECT * FROM uses WHERE repository = ? ORDER BY ts, seq", (chosen["id"],)
                ).fetchall()
                files = self._files(conn, chosen)
            machine = chosen["machine"]
            totals = {row["path"]: row["total"] for row in uses if row["total"] is not None}
            is_silent = machine in silent
            return (
                answer
                | {
                    "harnesses": json.loads(chosen["harnesses"]),
                    "repositories": [
                        {
                            "id": number,
                            "name": row["name"],
                            "machine": row["machine"],
                            "at": row["used_at"],
                        }
                        for number, row in zip(ids, found, strict=True)
                    ],
                    "sent": {
                        "machine": machine,
                        "at": datetime.fromisoformat(chosen["received_at"]).isoformat(),
                        "silent": is_silent,
                    },
                }
                | self._drawer.draw(
                    _id_of(machine, chosen["name"]),
                    files,
                    json.loads(chosen["changed"]),
                    [_use(row) for row in uses if not (is_silent and row["ok"] is None)],
                    cols=cols,
                    rows=rows,
                    since=now - timedelta(minutes=minutes),
                    now=now,
                    runs=runs(machine, sorted({row["run"] for row in uses})),
                    total=lambda use: totals.get(use.path),
                    have=have,
                )
            )

    def _files(self, conn: sqlite3.Connection, repository: sqlite3.Row) -> Sequence[FileSize]:
        """Its files, read again only when the list is another than the last time."""
        key = (repository["machine"], repository["name"], repository["listing"])
        if key not in self._lists:
            files = conn.execute(
                "SELECT files FROM repositories WHERE id = ?", (repository["id"],)
            ).fetchone()["files"]
            self._lists[key] = [FileSize(path, size) for path, size in json.loads(files)]
            while len(self._lists) > LISTS_KEPT:
                del self._lists[next(iter(self._lists))]
        return self._lists[key]

    def expire(self) -> None:
        """Delete what is older than `KEEP`, and all of a machine that is not in the config."""
        with self._lock:
            if not self._path.is_file():
                return
            oldest = to_db(self._clock() - KEEP)
            with contextlib.closing(self._open()) as conn, conn:
                conn.execute(
                    "DELETE FROM machines WHERE received_at < ? "
                    "OR machine NOT IN (SELECT value FROM json_each(?))",
                    (oldest, json.dumps(self._machines)),
                )
                conn.execute("DELETE FROM uses WHERE ts < ?", (oldest,))


async def run(maps: HubMaps, *, every: float = EVERY) -> None:
    """`maps.expire()` at once and then every `every` seconds, until cancelled. A failure is logged
    by its type only, and tried again."""
    while True:
        try:
            await in_thread(maps.expire)
        except Exception as error:
            log.warning("maps: expiry failed: %s", type(error).__name__)
        await asyncio.sleep(every)
