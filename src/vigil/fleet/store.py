"""The fleet store, `fleet.db` (`vigil.paths.fleet_path`): the same schema on a collector and a hub.

It holds the events, one `runs` row derived from them for each agent run, a hub's cursor into each
machine's events, and a collector's offset into each source. An event is stored once per
`(machine, id)`, and a run comes out the same whatever order its events arrive in, except that of
two states with the same time it keeps the last to arrive. Every function that writes commits
before it returns.

A run has ended when nothing of it is later than its last end event (`ENDS`). Any other event after
that reopens it, but for what became of a hand-off (`vigil.fleet.events.SETTLED_HANDOFFS`):
`ended_at` is cleared, and the time between the two is a `Gap`. A run that has
ended has a rollup (`vigil.fleet.rollups`), which outlives its events (`vigil.fleet.retention`), and
so has one that never got an end and was quiet for longer than events are kept. That rollup's end is
a guess, and `ended_at` stays empty."""

import json
import secrets
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from vigil.fleet import rollups
from vigil.fleet.events import SEMCONV, SETTLED_HANDOFFS, Event, to_wire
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
    background: int = 0
    """How much runs in the background of an idle run, by the same event: at least 1 when something
    does."""


@dataclass(frozen=True, slots=True)
class StateChange:
    """One `session.state_changed` event."""

    machine: str
    run: str
    at: datetime
    state: str
    waiting_on: str | None
    source: str


@dataclass(frozen=True, slots=True)
class Gap:
    """The time between an end of a run and the event that reopened it."""

    machine: str
    run: str
    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True)
class Sleep:
    """The time a machine was suspended, as it told when it woke."""

    machine: str
    start: datetime
    end: datetime


ENDS = rollups.ENDS
"""The events that end a run."""

MAX_AHEAD = timedelta(days=1)
"""How far ahead of a hub's clock an event's time may be. A later one is stored and counted as
taken, and changes nothing else: the store takes only a later state, so it would freeze its run
until then. A collector has no other clock to hold its own events against."""

NOT_OF_A_RUN = frozenset(
    {
        "adapter.drift",
        "audit.recorded",
    }
)
"""The events that are not about a run: `adapter.drift` is about an adapter, and `audit.recorded`
about what vigil did. Both are stored and draw no run. Such an event must carry a run of its own,
never a real run's id, because the queries by run read every event of it."""

_opening = threading.Lock()
"""Held while a store is created (`open_store`)."""


def open_store(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the fleet store at `path`, as `vigil.index.db.connect` does.
    Opening one that exists writes nothing, and waits for nobody who writes.

    A new one is created by one thread of this process at a time: two connections that create the
    same file together can fail with "database is locked", whatever their timeout. The service is
    the process that opens a given `fleet.db`, but for a command that records what it does
    (`vigil.fleet.audit`): one that creates the file at the same moment can fail, and does nothing
    then."""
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
    """Store the events not already stored and bring their runs, and the rollups of those that have
    ended, up to date, in one transaction.
    Returns how many were new. A hub passes `received_at`."""
    added = 0
    changed: dict[tuple[str, str], None] = {}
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
                in_time = received_at is None or event.observed_at <= received_at + MAX_AHEAD
                if event.name not in NOT_OF_A_RUN and in_time:
                    _update_run(conn, event)
                    changed[event.machine, event.run] = None
                added += 1
        for machine, run in changed:
            rollups.refresh(conn, machine, run)
    return added


def _update_run(conn: sqlite3.Connection, event: Event) -> None:
    if event.attrs.get("vigil.handoff.state") in SETTLED_HANDOFFS:
        return
    at = to_db(event.observed_at)
    key = (event.machine, event.run)
    main = event.run == event.session
    parent = None if event.parent_run == event.run else event.parent_run
    conn.execute(
        "INSERT OR IGNORE INTO runs (machine, run, session, parent_run, harness, kind, depth, "
        "started_at, last_event_at, state, state_source, state_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'unknown', 'inferred', '')",
        (
            *key,
            event.session,
            parent,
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
        (at, at, parent, *key),
    )
    # So an end is always at `last_event_at`, and one that arrives late, after a later event of
    # another kind, ends nothing. Of an end and another event at one time, the end counts.
    if event.name in ENDS:
        conn.execute(
            "UPDATE runs SET ended_at = ? WHERE machine = ? AND run = ? AND last_event_at = ?",
            (at, *key, at),
        )
    else:
        conn.execute(
            "UPDATE runs SET ended_at = NULL WHERE machine = ? AND run = ? AND ended_at < ?",
            (*key, at),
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
        case "session.state_changed":
            # Whatever its time: a later state does not undo that the run was listed.
            if event.source == "registry":
                conn.execute("UPDATE runs SET listed = 1 WHERE machine = ? AND run = ?", key)
            # `<=`: of two states at one time the last to arrive counts, as in `state_changes`.
            conn.execute(
                "UPDATE runs SET state = ?, waiting_on = ?, background = ?, state_source = ?, "
                "state_at = ? WHERE machine = ? AND run = ? AND state_at <= ?",
                (
                    attrs.get("vigil.state", "unknown"),
                    attrs.get("vigil.waiting_on"),
                    attrs.get("vigil.pending_background", 0),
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
    """The `seq` of the newest event ever stored, or 0 when there was none. It never goes back, also
    when that event has since been deleted."""
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'events'").fetchone()
    return 0 if row is None else int(row[0])


def get_cursor(conn: sqlite3.Connection, machine: str, epoch: str) -> int:
    """The last `seq` taken from `machine`'s store `epoch`, or 0."""
    row = conn.execute(
        "SELECT seq FROM cursors WHERE machine = ? AND epoch = ?", (machine, epoch)
    ).fetchone()
    return 0 if row is None else int(row["seq"])


MAX_CURSORS = 8
"""How many cursors are kept for one machine, the newest: it makes a new epoch when its store is
made anew, and could make up any number of them."""


def set_cursor(
    conn: sqlite3.Connection, machine: str, epoch: str, seq: int, *, at: datetime | None = None
) -> None:
    """Record `seq` as the last one taken from `machine`'s store `epoch`, `at` a time (default:
    now), and forget the machine's oldest cursors beyond `MAX_CURSORS`."""
    with conn:
        # A row that is replaced gets a new rowid, which decides between two of the same time.
        conn.execute(
            "INSERT OR REPLACE INTO cursors (machine, epoch, seq, updated_at) VALUES (?, ?, ?, ?)",
            (machine, epoch, seq, to_db(at or datetime.now(UTC))),
        )
        prune_cursors(conn)


def prune_cursors(conn: sqlite3.Connection) -> None:
    """Delete all but the newest `MAX_CURSORS` cursors of each machine. The caller commits."""
    conn.execute(
        "DELETE FROM cursors WHERE rowid IN (SELECT id FROM (SELECT rowid AS id, row_number() "
        "OVER (PARTITION BY machine ORDER BY updated_at DESC, rowid DESC) AS place FROM cursors) "
        "WHERE place > ?)",
        (MAX_CURSORS,),
    )


def event_bytes(conn: sqlite3.Connection, machine: str) -> int:
    """About how many bytes of the store the events of `machine` take."""
    row = conn.execute("SELECT bytes FROM event_sizes WHERE machine = ?", (machine,)).fetchone()
    return 0 if row is None else int(row[0])


def ingest(
    conn: sqlite3.Connection,
    machine: str,
    epoch: str,
    first_seq: int,
    events: Sequence[Event],
    *,
    received_at: datetime,
    count: int | None = None,
    after: int | None = None,
    last: int | None = None,
) -> int:
    """A hub's side of a batch: store `events`, which `machine` numbers from `first_seq` in its
    store `epoch`, and return the cursor. It moves only when the batch leaves no gap after it, so
    the machine sends again from there; events past a gap are kept all the same. `count` is how
    many numbers the batch covers, when that is more than `events` holds: the caller dropped some,
    and the machine is not to send them again.

    A machine deletes old events, which leaves holes in its numbers. `after` is the number it goes
    on from: it holds nothing between that and `first_seq`. `last` is the number of the last event
    sent. Without them the numbers are taken to have no holes."""
    append(conn, events, received_at=received_at)
    acked = get_cursor(conn, machine, epoch)
    if (first_seq - 1 if after is None else after) > acked:
        return acked
    if last is None:
        last = first_seq + (len(events) if count is None else count) - 1
    cursor = max(acked, last)
    if cursor != acked:  # or an empty batch with an invented epoch would leave a row
        set_cursor(conn, machine, epoch, cursor, at=received_at)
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


def runs_named(conn: sqlite3.Connection, machine: str, runs: Sequence[str]) -> dict[str, RunRow]:
    """Those of `runs` on `machine` that are stored, by their ids."""
    wanted = json.dumps([(machine, run) for run in runs])
    return {row["run"]: _run_row(row) for row in conn.execute(_RUNS_NAMED, (wanted,))}


def live_states(conn: sqlite3.Connection, machine: str, harness: str) -> list[RunRow]:
    """The main runs of `harness` on `machine` whose last recorded state is not `idle`. A run with
    no state event is left out, and so is a worker: `vigil delegate` records all of it, and no
    registry lists it."""
    rows = conn.execute(
        "SELECT * FROM runs WHERE machine = ? AND harness = ? AND run = session "
        "AND kind != 'worker' AND state != 'idle' AND state_at != '' ORDER BY run",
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


def last_event_at(conn: sqlite3.Connection, machine: str, run: str) -> datetime | None:
    """The time of the newest event of `run`, or None when it has none."""
    row = conn.execute(
        "SELECT last_event_at FROM runs WHERE machine = ? AND run = ?", (machine, run)
    ).fetchone()
    return None if row is None else _time(row["last_event_at"])


# Each query is written as its index is (migration 0005), with no bound state, and names it: the
# planner would otherwise take another and read every run of the machine, and each one's events.
_IDLE = (
    "SELECT * FROM runs INDEXED BY runs_listed WHERE ended_at IS NULL AND state = 'idle' "
    "AND machine = ? AND harness = ? AND run = session "
    "AND (listed OR state_source = 'registry') AND kind != 'worker'"
)
_STATELESS = (
    "SELECT * FROM runs INDEXED BY runs_stateless WHERE ended_at IS NULL AND state = 'unknown' "
    "AND machine = ? AND harness = ? AND run = session AND state_at = '' AND kind != 'worker'"
)


def idle_sessions(conn: sqlite3.Connection, machine: str, harness: str) -> list[RunRow]:
    """The main runs that are idle, have no end, and were once listed as a running session. One
    that is only guessed to be idle, since it was never seen running, is left out. The run's own
    row says so (`listed`): the events that did may have expired."""
    return [_run_row(row) for row in conn.execute(_IDLE, (machine, harness))]


def stateless_sessions(conn: sqlite3.Connection, machine: str, harness: str) -> list[RunRow]:
    """The main runs with no end of which no state was ever recorded."""
    return [_run_row(row) for row in conn.execute(_STATELESS, (machine, harness))]


def orphans(conn: sqlite3.Connection, machine: str, harness: str) -> list[tuple[RunRow, datetime]]:
    """The subagent runs with no end whose session has ended, each with the time it did."""
    rows = conn.execute(
        "SELECT child.*, main.ended_at AS session_ended_at FROM runs AS child "
        "JOIN runs AS main ON main.machine = child.machine AND main.run = child.session "
        "WHERE child.ended_at IS NULL AND main.ended_at IS NOT NULL "
        "AND child.machine = ? AND child.harness = ? AND child.run != child.session",
        (machine, harness),
    )
    return [(_run_row(row), _time(row["session_ended_at"])) for row in rows]


# What `MAX_AHEAD` lets set nothing is not drawn either once its time has come.
_IN_TIME = rollups.IN_TIME
# Both indexes are named, or the planner takes `events_run` and reads every event of the run.
_STATE_COLUMNS = "SELECT seq, observed_at, source, attrs FROM events INDEXED BY events_state "
_STATE_OF_RUN = (
    f"WHERE name = 'session.state_changed' AND machine = :machine AND run = :run AND {_IN_TIME}"
)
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


_IS_END = f"name IN {ENDS} "
_GAPS = (
    "SELECT max(ended) AS ended, reopened FROM (SELECT observed_at AS ended, ("
    "SELECT observed_at FROM events AS later WHERE later.machine = last.machine "
    f"AND later.run = last.run AND later.observed_at > last.observed_at AND NOT {_IS_END}"
    f"AND NOT {rollups.IS_SETTLED}"
    f"AND {_IN_TIME}ORDER BY later.observed_at LIMIT 1) AS reopened "
    f"FROM events AS last INDEXED BY events_ended WHERE {_IS_END}AND machine = :machine "
    f"AND run = :run AND observed_at <= :end AND {_IN_TIME}) "
    "WHERE reopened >= :start GROUP BY reopened ORDER BY reopened"
)


def gaps(
    conn: sqlite3.Connection, runs: Iterable[RunRow], start: datetime, end: datetime
) -> list[Gap]:
    """The times in the window from `start` to `end` between an end of each of `runs` and the
    event that reopened it, oldest first for each."""
    window = {"start": to_db(start), "end": to_db(end)}
    return [
        Gap(run.machine, run.run, _time(row["ended"]), _time(row["reopened"]))
        for run in runs
        for row in conn.execute(_GAPS, {"machine": run.machine, "run": run.run, **window})
    ]


# As the index `events_needs` is written, or it would not be used.
_SLEEPS = (
    "SELECT observed_at, attrs FROM events INDEXED BY events_needs WHERE name IN ("
    "'permission.requested', 'permission.resolved', 'handoff.changed', 'machine.resumed') "
    f"AND name = 'machine.resumed' AND machine = ? AND observed_at > ? AND {_IN_TIME}"
    "ORDER BY observed_at, seq"
)


def sleeps(conn: sqlite3.Connection, machine: str, after: datetime) -> list[Sleep]:
    """The times that `machine` was suspended and woke `after` a time, in the order it woke. Two
    reports of one sleep are two of them."""
    found = []
    for row in conn.execute(_SLEEPS, (machine, to_db(after))):
        woke = _time(row["observed_at"])
        try:
            slept = timedelta(milliseconds=json.loads(row["attrs"]).get("vigil.suspended_ms", 0))
            found.append(Sleep(machine, woke - slept, woke))
        except OverflowError:  # a count that a machine sends can be anything
            continue
    return found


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
        background=row["background"],
    )
