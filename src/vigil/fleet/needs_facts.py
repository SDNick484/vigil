"""What the fleet store says that the list of runs that need the owner is made from
(`vigil.fleet.needs`). It reads, and decides nothing that a rule there could."""

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any

from vigil.fleet.needs import Facts, Failure, Key, Quiet, Request, Said, Turn
from vigil.fleet.rollups import ENDS, IN_TIME
from vigil.fleet.store import MAX_DEPTH, RunRow, runs_named
from vigil.index.db import from_db, to_db

# A run whose harness could not be asked last (`vigil.fleet.states.after_failure`) is among them:
# its state is inferred to be unknown. One that is only guessed to be idle was never seen running.
_LIVE = (
    "SELECT machine, run FROM runs WHERE ended_at IS NULL "
    "AND state IN ('running', 'requires_action', 'idle', 'unknown') "
    "AND (state_source != 'inferred' OR (state = 'unknown' AND state_at != ''))"
)
_SAID = (
    "SELECT observed_at, received_at, source, attrs FROM events INDEXED BY events_state "
    f"WHERE name = 'session.state_changed' AND machine = ? AND run = ? AND {IN_TIME}"
    "ORDER BY observed_at DESC, seq DESC"
)
_TURN = (
    "SELECT observed_at, attrs FROM events INDEXED BY events_turns WHERE name = 'turn.finished' "
    f"AND machine = ? AND run = ? AND {IN_TIME}ORDER BY observed_at DESC, seq DESC LIMIT 1"
)
_RAN = (
    "SELECT 1 FROM events INDEXED BY events_state WHERE name = 'session.state_changed' "
    "AND machine = ? AND run = ? AND observed_at > ? "
    f"AND json_extract(attrs, '$.\"vigil.state\"') = 'running' AND {IN_TIME}LIMIT 1"
)
_WORKED = (
    "SELECT 1 FROM events INDEXED BY events_run WHERE machine = ? AND run = ? AND observed_at > ? "
    f"AND name IN ('usage.recorded', 'tool.started') AND {IN_TIME}LIMIT 1"
)
_BELOW = (
    "WITH RECURSIVE below (run, level) AS (SELECT :run, 0 UNION "
    "SELECT runs.run, level + 1 FROM below CROSS JOIN runs INDEXED BY runs_parent "
    "ON runs.machine = :machine AND runs.parent_run = below.run WHERE level < :depth) "
    "SELECT DISTINCT runs.run, ended_at, last_event_at FROM below CROSS JOIN runs "
    "ON runs.machine = :machine AND runs.run = below.run"
)
_NEWEST = (
    "SELECT received_at FROM events INDEXED BY events_run "
    f"WHERE machine = ? AND run = ? AND {IN_TIME}ORDER BY observed_at DESC, seq DESC LIMIT 1"
)
# As the index `events_needs` is written, or it would not be used.
_NAMED = (
    "FROM events INDEXED BY events_needs WHERE name IN ("
    "'permission.requested', 'permission.resolved', 'handoff.changed', 'machine.resumed') "
    f"AND name = ? AND {IN_TIME}"
)
_BY_NAME = f"SELECT * {_NAMED}ORDER BY observed_at, seq"
_SLEPT = f"SELECT observed_at, attrs {_NAMED}AND machine = ? AND observed_at > ?"
_FAILED = (
    f"SELECT * FROM events INDEXED BY events_failed WHERE name IN {ENDS} "
    f"AND json_extract(attrs, '$.\"error.type\"') IS NOT NULL AND {IN_TIME}"
    "ORDER BY observed_at, seq"
)
_TIMEOUTS = ("timeout", "timed_out")
"""The `error.type` of a run that took too long. The first is OpenTelemetry's."""


def read(conn: sqlite3.Connection) -> Facts:
    """The facts in the store as it is now."""
    said: dict[Key, Said] = {}
    for row in conn.execute(_LIVE).fetchall():
        key = row["machine"], row["run"]
        found = _said(conn, key)
        if found is not None:
            said[key] = found
    asking = _requests(conn)
    failures, above = _failures(conn)
    runs = _runs(conn, [*said, *(one.key for one in asking)]) | above
    # Known only now: a request counts for as long as its run has not ended.
    asking = [one for one in asking if one.key in runs and runs[one.key].ended_at is None]
    idle = [key for key, one in said.items() if one.state == "idle" and _is_first(runs.get(key))]
    turns = {key: turn for key in idle if (turn := _turn(conn, key)) is not None}
    running = [key for key, one in said.items() if one.state == "running"]
    return Facts(
        runs=runs,
        said=said,
        turns=turns,
        quiet={key: _quiet(conn, key) for key in running},
        requests=tuple(asking),
        failures=tuple(failures),
    )


def _is_first(run: RunRow | None) -> bool:
    """Whether a person speaks with `run`: what an agent asks at the end of its turn, it asks the
    one that started it."""
    return run is not None and run.parent_run is None


def _said(conn: sqlite3.Connection, key: Key) -> Said | None:
    """The last state of the run, or the last before it could not be asked any more."""
    lost_at: datetime | None = None
    for row in conn.execute(_SAID, key):
        attrs: dict[str, Any] = json.loads(row["attrs"])
        at, state = _time(row["observed_at"]), attrs.get("vigil.state", "unknown")
        if state == "unknown" and row["source"] == "inferred":
            lost_at = at
            continue
        return Said(
            at=at,
            state=state,
            waiting_on=attrs.get("vigil.waiting_on"),
            background=attrs.get("vigil.pending_background", 0),
            source=row["source"],
            received_at=from_db(row["received_at"]),
            lost_at=lost_at,
        )
    return None


def _turn(conn: sqlite3.Connection, key: Key) -> Turn | None:
    row = conn.execute(_TURN, key).fetchone()
    if row is None:
        return None
    attrs = json.loads(row["attrs"])
    after = (*key, row["observed_at"])
    return Turn(
        at=_time(row["observed_at"]),
        asks=attrs.get("vigil.turn.asks", False),
        background=attrs.get("vigil.pending_background", 0),
        went_on=any(conn.execute(query, after).fetchone() for query in (_RAN, _WORKED)),
    )


def _quiet(conn: sqlite3.Connection, key: Key) -> Quiet:
    machine, run = key
    values = {"machine": machine, "run": run, "depth": MAX_DEPTH}
    below = conn.execute(_BELOW, values).fetchall()
    newest = max(below, key=lambda row: row["last_event_at"])
    since = _time(newest["last_event_at"])
    # A machine that was offline sends what happened long after it did.
    received = conn.execute(_NEWEST, (machine, newest["run"])).fetchone()
    if received is not None and received[0] is not None:
        since = max(since, _time(received[0]))
    return Quiet(
        since=since,
        runs=frozenset(row["run"] for row in below if row["ended_at"] is None),
        suspended=tuple(
            _sleep(_time(row["observed_at"]), json.loads(row["attrs"]))
            for row in conn.execute(_SLEPT, ("machine.resumed", machine, to_db(since)))
        ),
    )


def _sleep(woke: datetime, attrs: dict[str, Any]) -> tuple[datetime, datetime]:
    try:
        return woke - timedelta(milliseconds=attrs.get("vigil.suspended_ms", 0)), woke
    except OverflowError:  # a count that a machine sends can be anything
        return woke, woke


def _requests(conn: sqlite3.Connection) -> list[Request]:
    """The requests with no answer. One that has no id could never get one, and is left out."""
    ids: dict[str, set[tuple[str, str]]] = {}
    found: dict[tuple[str, str], Request] = {}
    for name in ("permission.requested", "permission.resolved"):
        for row in conn.execute(_BY_NAME, (name,)):
            given = json.loads(row["attrs"]).get("vigil.permission.id")
            if given is None:
                continue
            ids.setdefault(name, set()).add((row["machine"], given))
            if name == "permission.requested":
                found[row["machine"], given] = Request(
                    key=(row["machine"], row["run"]),
                    id=given,
                    at=_time(row["observed_at"]),
                    source=row["source"],
                    received_at=from_db(row["received_at"]),
                )
    answered = ids.get("permission.resolved", set())
    return [request for key, request in found.items() if key not in answered]


def _failures(conn: sqlite3.Connection) -> tuple[list[Failure], dict[Key, RunRow]]:
    """The runs that ended with an error and have not gone on, and the hand-offs whose last state is
    a failure. Of a run that was handed work, the hand-off says how it came out: the owner may have
    taken or discarded what it left. Also the rows of those runs, and of what is above them."""
    handoffs: dict[tuple[str, str], sqlite3.Row] = {}
    for row in conn.execute(_BY_NAME, ("handoff.changed",)):
        handoffs[row["machine"], json.loads(row["attrs"]).get("vigil.handoff.id", "")] = row
    handed = {(row["machine"], row["run"]) for row in handoffs.values()}
    bad = [
        (row, state == "timed_out")
        for row in handoffs.values()
        if (state := json.loads(row["attrs"]).get("vigil.handoff.state")) in ("failed", "timed_out")
    ]
    ends = [
        (row, json.loads(row["attrs"])["error.type"] in _TIMEOUTS)
        for row in conn.execute(_FAILED)
        if (row["machine"], row["run"]) not in handed
    ]
    runs = _runs(conn, [(row["machine"], row["run"]) for row, _ in (*bad, *ends)])
    ends = [
        (row, timed_out)
        for row, timed_out in ends
        if (run := runs.get((row["machine"], row["run"]))) is not None
        and run.ended_at == _time(row["observed_at"])
    ]
    return [
        Failure(
            key=(row["machine"], row["run"]),
            at=_time(row["observed_at"]),
            timed_out=timed_out,
            source=row["source"],
            dealt_with=_is_dealt_with(conn, runs, row),
        )
        for row, timed_out in (*bad, *ends)
        if (row["machine"], row["run"]) in runs
    ], runs


def _is_dealt_with(conn: sqlite3.Connection, runs: dict[Key, RunRow], failure: sqlite3.Row) -> bool:
    machine, run = failure["machine"], failure["run"]
    top = runs[machine, run]
    for _ in range(MAX_DEPTH):
        above = None if top.parent_run is None else runs.get((machine, top.parent_run))
        if above is None:
            break
        top = above
    if top.run == run:
        return False
    if top.ended_at is not None:
        return True
    return conn.execute(_RAN, (machine, top.run, failure["observed_at"])).fetchone() is not None


def _runs(conn: sqlite3.Connection, keys: Iterable[Key]) -> dict[Key, RunRow]:
    """The rows of `keys`, and of what started each, up to `MAX_DEPTH` levels above it."""
    found: dict[Key, RunRow] = {}
    wanted = set(keys)
    for _ in range(MAX_DEPTH + 1):
        if not wanted:
            break
        level: list[RunRow] = []
        for machine in sorted({machine for machine, _ in wanted}):
            named: Sequence[str] = sorted(run for other, run in wanted if other == machine)
            level += runs_named(conn, machine, named).values()
        found |= {(run.machine, run.run): run for run in level}
        wanted = {(run.machine, run.parent_run) for run in level if run.parent_run is not None}
        wanted -= found.keys()
    return found


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)
