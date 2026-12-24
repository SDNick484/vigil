"""The fleet store, `fleet.db` (`vigil.paths.fleet_path`): the same schema on a collector and a hub.

It holds the events, one `runs` row derived from them for each agent run, a hub's cursor into each
machine's events, and a collector's offset into each source. An event is stored once per
`(machine, id)`, and a run comes out the same whatever order its events arrive in, except that of
two states with the same time it keeps the last to arrive. Every function that writes commits
before it returns."""

import json
import secrets
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from vigil.fleet.events import SEMCONV, Event, to_wire
from vigil.index.db import connect, from_db, to_db


@dataclass(frozen=True, slots=True)
class RunRow:
    """One agent run, as its events so far describe it."""

    machine: str
    run: str
    session: str
    parent_run: str | None
    harness: str
    label: str | None
    kind: str
    depth: int
    model: str | None
    started_at: datetime
    ended_at: datetime | None
    last_event_at: datetime
    state: str
    waiting_on: str | None
    state_source: str
    state_at: datetime
    """When `state` was observed; `started_at` while no state event has arrived."""


@dataclass(frozen=True, slots=True)
class StateChange:
    """One `session.state_changed` event."""

    machine: str
    run: str
    at: datetime
    state: str
    waiting_on: str | None
    source: str


_opening = threading.Lock()
"""Held while a store is created (`open_store`)."""


def open_store(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the fleet store at `path`, as `vigil.index.db.connect` does.
    Opening one that exists writes nothing, and waits for nobody who writes.

    A new one is created by one thread of this process at a time: two connections that create the
    same file together can fail with "database is locked", whatever their timeout. That is enough,
    since only one process, the service, opens a given `fleet.db`."""
    if not _has_content(path):
        with _opening:
            if not _has_content(path):
                return _open(path)
    return _open(path)


def _has_content(path: Path) -> bool:
    """Whether anything was written to the file at `path`. The first write is the switch to WAL
    mode, which is the one that two connections cannot make together; what comes after it waits
    its turn. The file is not opened to look: closing it again would drop SQLite's own locks."""
    try:
        return path.stat().st_size > 0
    except FileNotFoundError:
        return False


def _open(path: Path) -> sqlite3.Connection:
    conn = connect(path, package="vigil.fleet")
    try:
        conn.execute("PRAGMA cache_size = -8192")  # 8 MiB
        if conn.execute("SELECT 1 FROM meta WHERE key = 'epoch'").fetchone() is None:
            with conn:
                # Another connection may have made one since: the first stays.
                conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES ('epoch', ?)",
                    (secrets.token_hex(8),),
                )
    except BaseException:
        conn.close()
        raise
    return conn


def epoch(conn: sqlite3.Connection) -> str:
    """The id of this store, made with it: a new file numbers its events afresh under a new one."""
    return str(conn.execute("SELECT value FROM meta WHERE key = 'epoch'").fetchone()[0])


def append(
    conn: sqlite3.Connection, events: Iterable[Event], *, received_at: datetime | None = None
) -> int:
    """Store the events not already stored and bring their runs up to date, in one transaction.
    Returns how many were new. A hub passes `received_at`."""
    added = 0
    with conn:
        for event in events:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO events (machine, id, name, observed_at, received_at, "
                "harness, harness_version, session, run, parent_run, source, semconv, attrs) "
                # Not left to OR IGNORE alone: an ignored row still uses up a `seq`, and a hub's
                # cursor stops at a gap.
                "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ? "
                "WHERE NOT EXISTS (SELECT 1 FROM events WHERE machine = ? AND id = ?)",
                (
                    event.machine,
                    event.id,
                    event.name,
                    to_db(event.observed_at),
                    to_db(received_at),
                    event.harness,
                    event.harness_version,
                    event.session,
                    event.run,
                    event.parent_run,
                    event.source,
                    SEMCONV,
                    json.dumps(dict(event.attrs)),
                    event.machine,
                    event.id,
                ),
            )
            if cursor.rowcount:
                _update_run(conn, event)
                added += 1
    return added


def _update_run(conn: sqlite3.Connection, event: Event) -> None:
    at = to_db(event.observed_at)
    key = (event.machine, event.run)
    main = event.run == event.session
    conn.execute(
        "INSERT OR IGNORE INTO runs (machine, run, session, parent_run, harness, kind, depth, "
        "started_at, last_event_at, state, state_source, state_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unknown', 'inferred', '')",
        (
            *key,
            event.session,
            event.parent_run,
            event.harness,
            "main" if main else "subagent",
            0 if main else 1,
            at,
            at,
        ),
    )
    conn.execute(
        "UPDATE runs SET started_at = min(started_at, ?), last_event_at = max(last_event_at, ?), "
        "parent_run = coalesce(parent_run, ?) WHERE machine = ? AND run = ?",
        (at, at, event.parent_run, *key),
    )
    attrs = event.attrs
    match event.name:
        case "session.started":
            conn.execute(
                "UPDATE runs SET kind = ?, label = coalesce(?, label) "
                "WHERE machine = ? AND run = ?",
                (attrs.get("vigil.run.kind", "main"), attrs.get("vigil.project"), *key),
            )
        case "agent.started":
            conn.execute(
                "UPDATE runs SET kind = ?, label = coalesce(?, label), "
                "model = coalesce(?, model), depth = coalesce(?, depth) "
                "WHERE machine = ? AND run = ?",
                (
                    attrs.get("vigil.run.kind", "subagent"),
                    attrs.get("gen_ai.agent.name"),
                    attrs.get("gen_ai.request.model"),
                    attrs.get("vigil.agent.depth"),
                    *key,
                ),
            )
        case "agent.finished" | "session.ended":
            conn.execute(
                "UPDATE runs SET ended_at = max(coalesce(ended_at, ''), ?) "
                "WHERE machine = ? AND run = ?",
                (at, *key),
            )
        case "session.state_changed":
            # `<=`: of two states at one time the last to arrive counts, as in `state_changes`.
            conn.execute(
                "UPDATE runs SET state = ?, waiting_on = ?, state_source = ?, state_at = ? "
                "WHERE machine = ? AND run = ? AND state_at <= ?",
                (
                    attrs.get("vigil.state", "unknown"),
                    attrs.get("vigil.waiting_on"),
                    event.source,
                    at,
                    *key,
                    at,
                ),
            )


def batch_after(
    conn: sqlite3.Connection, seq: int, *, limit: int = 500, max_bytes: int = 262_144
) -> list[tuple[int, Event]]:
    """The events stored after `seq`, in order, each with its own `seq`: at most `limit`, and no
    more than `max_bytes` of wire JSON, except that the first is returned whatever its size."""
    batch: list[tuple[int, Event]] = []
    size = 0
    rows = conn.execute("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?", (seq, limit))
    for row in rows:
        event = Event(
            id=row["id"],
            name=row["name"],
            observed_at=_time(row["observed_at"]),
            machine=row["machine"],
            harness=row["harness"],
            harness_version=row["harness_version"],
            session=row["session"],
            run=row["run"],
            parent_run=row["parent_run"],
            source=row["source"],
            attrs=json.loads(row["attrs"]),
        )
        size += len(json.dumps(to_wire(event)).encode())
        if batch and size > max_bytes:
            break
        batch.append((row["seq"], event))
    return batch


def last_seq(conn: sqlite3.Connection) -> int:
    """The `seq` of the newest event, or 0 when there is none."""
    return int(conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0])


def get_cursor(conn: sqlite3.Connection, machine: str, epoch: str) -> int:
    """The last `seq` taken from `machine`'s store `epoch`, or 0."""
    row = conn.execute(
        "SELECT seq FROM cursors WHERE machine = ? AND epoch = ?", (machine, epoch)
    ).fetchone()
    return 0 if row is None else int(row["seq"])


def set_cursor(conn: sqlite3.Connection, machine: str, epoch: str, seq: int) -> None:
    """Record `seq` as the last one taken from `machine`'s store `epoch`."""
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO cursors (machine, epoch, seq, updated_at) VALUES (?, ?, ?, ?)",
            (machine, epoch, seq, to_db(datetime.now(UTC))),
        )


def ingest(
    conn: sqlite3.Connection,
    machine: str,
    epoch: str,
    first_seq: int,
    events: Sequence[Event],
    *,
    received_at: datetime,
    count: int | None = None,
) -> int:
    """A hub's side of a batch: store `events`, which `machine` numbers from `first_seq` in its
    store `epoch`, and return the cursor. It moves only when the batch leaves no gap after it, so
    the machine sends again from there; events past a gap are kept all the same. `count` is how
    many numbers the batch covers, when that is more than `events` holds: the caller dropped some,
    and the machine is not to send them again."""
    append(conn, events, received_at=received_at)
    acked = get_cursor(conn, machine, epoch)
    if first_seq > acked + 1:
        return acked
    cursor = max(acked, first_seq + (len(events) if count is None else count) - 1)
    if cursor != acked:  # or an empty batch with an invented epoch would leave a row
        set_cursor(conn, machine, epoch, cursor)
    return cursor


def get_source(conn: sqlite3.Connection, key: str) -> tuple[int, int, int] | None:
    """The `(size, mtime_ns, offset)` recorded for the source `key`, or None."""
    row = conn.execute(
        'SELECT size, mtime_ns, "offset" FROM sources WHERE key = ?', (key,)
    ).fetchone()
    return None if row is None else (row["size"], row["mtime_ns"], row["offset"])


def set_source(conn: sqlite3.Connection, key: str, size: int, mtime_ns: int, offset: int) -> None:
    """Record how far the source `key` has been read."""
    with conn:
        conn.execute(
            'INSERT OR REPLACE INTO sources (key, size, mtime_ns, "offset") VALUES (?, ?, ?, ?)',
            (key, size, mtime_ns, offset),
        )


MAX_DEPTH = 16
"""How many levels of ancestors `runs_between` follows, and the most a lane's `depth` says: that is
a count that a machine sends, so it can be anything."""

LASTING = frozenset({"running", "requires_action"})
"""The states that a run stays in however long ago it entered them. One that has been idle, or
unknown, for longer than the window is not in it."""

_RUNS_BETWEEN = """
SELECT * FROM runs WHERE started_at <= :end AND (
    ended_at >= :start
    OR (ended_at IS NULL AND last_event_at >= :start)
    OR (ended_at IS NULL AND state IN ('running', 'requires_action'))
)
"""
_RUNS_NAMED = """
SELECT runs.* FROM json_each(?) AS named CROSS JOIN runs
ON runs.machine = named.value ->> 0 AND runs.run = named.value ->> 1
"""


def runs_between(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[RunRow]:
    """The runs that belong to the window from `start` to `end`, oldest first: those that overlap
    it and ended, and of those with no end, the ones with an event in or after it, and the ones
    last reported in one of the `LASTING` states, at any age. The ancestors of a run that belongs
    do too, up to `MAX_DEPTH` levels above it, or a child at work under a parent that has long been
    idle would have nothing to hang from."""
    # A state change is an event, so `state_at` is never after `last_event_at`. A run with no
    # state event has the state `unknown`.
    window = {"start": to_db(start), "end": to_db(end)}
    level = [_run_row(row) for row in conn.execute(_RUNS_BETWEEN, window)]
    found = {(run.machine, run.run): run for run in level}
    for _ in range(MAX_DEPTH):
        named = {(run.machine, run.parent_run) for run in level if run.parent_run is not None}
        wanted = sorted(named - found.keys())
        if not wanted:
            break
        level = [_run_row(row) for row in conn.execute(_RUNS_NAMED, (json.dumps(wanted),))]
        found.update({(run.machine, run.run): run for run in level})
    return sorted(found.values(), key=lambda run: (run.started_at, run.machine, run.run))


def live_states(conn: sqlite3.Connection, machine: str, harness: str) -> list[RunRow]:
    """The main runs of `harness` on `machine` whose last recorded state is not `idle`. A run with
    no state event is left out."""
    rows = conn.execute(
        "SELECT * FROM runs WHERE machine = ? AND harness = ? AND run = session "
        "AND state != 'idle' AND state_at != '' ORDER BY run",
        (machine, harness),
    )
    return [_run_row(row) for row in rows]


def run_state(conn: sqlite3.Connection, machine: str, harness: str, session: str) -> RunRow | None:
    """The main run of `session`, or None when no state event of it is stored."""
    row = conn.execute(
        "SELECT * FROM runs WHERE machine = ? AND run = ? AND harness = ? AND run = session "
        "AND state_at != ''",
        (machine, session, harness),
    ).fetchone()
    return None if row is None else _run_row(row)


_STATE_COLUMNS = "SELECT seq, observed_at, source, attrs FROM events "
_STATE_OF_RUN = "WHERE name = 'session.state_changed' AND machine = :machine AND run = :run "
_STATES_BETWEEN = (
    f"SELECT * FROM ({_STATE_COLUMNS}{_STATE_OF_RUN}"
    "AND observed_at < :start ORDER BY observed_at DESC, seq DESC LIMIT 1) "
    f"UNION ALL {_STATE_COLUMNS}{_STATE_OF_RUN}AND observed_at BETWEEN :start AND :end"
)


def state_changes(
    conn: sqlite3.Connection, runs: Iterable[RunRow], start: datetime, end: datetime
) -> list[StateChange]:
    """The state changes of `runs` in the window from `start` to `end`, after the last one before
    `start` of each (the state it entered the window in), ordered by time and then by arrival."""
    window = {"start": to_db(start), "end": to_db(end)}
    found = [
        (row["observed_at"], row["seq"], run, row)
        for run in runs
        for row in conn.execute(_STATES_BETWEEN, {"machine": run.machine, "run": run.run, **window})
    ]
    found.sort(key=lambda item: item[:2])
    changes = []
    for _, _, run, row in found:
        attrs = json.loads(row["attrs"])
        changes.append(
            StateChange(
                machine=run.machine,
                run=run.run,
                at=_time(row["observed_at"]),
                state=attrs.get("vigil.state", "unknown"),
                waiting_on=attrs.get("vigil.waiting_on"),
                source=row["source"],
            )
        )
    return changes


def _time(value: str) -> datetime:
    """Decode a timestamp column that is never NULL."""
    return datetime.fromisoformat(value)


def _run_row(row: sqlite3.Row) -> RunRow:
    return RunRow(
        machine=row["machine"],
        run=row["run"],
        session=row["session"],
        parent_run=row["parent_run"],
        harness=row["harness"],
        label=row["label"],
        kind=row["kind"],
        depth=row["depth"],
        model=row["model"],
        started_at=_time(row["started_at"]),
        ended_at=from_db(row["ended_at"]),
        last_event_at=_time(row["last_event_at"]),
        state=row["state"],
        waiting_on=row["waiting_on"],
        state_source=row["state_source"],
        state_at=_time(row["state_at"] or row["started_at"]),
    )
