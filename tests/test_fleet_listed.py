"""Which runs were once listed as running (`runs.listed`), and what asking that costs."""

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from tests.conftest import T0, make_event, state_event
from vigil.fleet import collector, store
from vigil.fleet.events import Event
from vigil.fleet.store import append, idle_sessions, ingest, open_store, stateless_sessions
from vigil.harness import CLAUDE_CODE
from vigil.harness.adapters import claude_code
from vigil.index.db import migrations


def never_listed(first: int, count: int) -> list[Event]:
    """Main runs with no end, each only guessed to be idle."""
    events = []
    for number in range(first, first + count):
        run = f"s{number}"
        events.append(make_event(run=run, session=run))
        events.append(state_event(run, T0, "idle", source="inferred"))
    return events


def steps(conn: sqlite3.Connection, work: Callable[[], object]) -> int:
    """The SQLite instructions `work` runs: a time that is the same on every machine."""
    count = 0

    def tick() -> int:
        nonlocal count
        count += 1
        return 0

    conn.set_progress_handler(tick, 1)
    try:
        work()
    finally:
        conn.set_progress_handler(None, 1)
    return count


def test_finding_the_ends_costs_the_same_however_many_runs_were_never_listed(
    fleet_db: sqlite3.Connection,
) -> None:
    def ends() -> None:
        assert collector._ends(fleet_db, CLAUDE_CODE, "desk", {}, {}) == []

    append(fleet_db, never_listed(0, 5))
    ends()  # some versions of SQLite also count what it takes to prepare a statement, once
    few = steps(fleet_db, ends)
    append(fleet_db, never_listed(5, 495))
    assert steps(fleet_db, ends) == few


def test_a_live_pass_over_500_runs_with_no_end_stores_nothing(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    append(fleet_db, never_listed(0, 500))
    _, new = collector.collect_live(fleet_db, claude_code(claude_home), "desk", {}, at=T0)
    assert new == 0


@pytest.mark.parametrize("by", ["append", "ingest"])
def test_a_run_stays_listed(fleet_db: sqlite3.Connection, by: str) -> None:
    """Also when the event that says so arrives after a later state, or has expired."""
    later = state_event("s1", T0 + timedelta(minutes=1), "idle", source="inferred")
    events = [later, state_event("s1", T0, "running")]
    if by == "append":
        append(fleet_db, events)
    else:
        ingest(fleet_db, "desk", "e1", 1, events, received_at=T0 + timedelta(minutes=2))
    with fleet_db:
        fleet_db.execute("DELETE FROM events")
    assert [row.run for row in idle_sessions(fleet_db, "desk", CLAUDE_CODE)] == ["s1"]


def test_the_migration_marks_the_runs_that_were_listed(tmp_path: Path) -> None:
    path = tmp_path / "fleet.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
            "applied_at TEXT NOT NULL)"
        )
        for version, name, sql in migrations("vigil.fleet"):
            if version < 5:
                conn.executescript(sql)
                conn.execute("INSERT INTO schema_migrations VALUES (?, ?, '')", (version, name))
        # `seen`: an event says it was listed. `expired`: only its row does. `guessed`: neither.
        for run, source in (("seen", "inferred"), ("expired", "registry"), ("guessed", "inferred")):
            conn.execute(
                "INSERT INTO runs (machine, run, session, harness, kind, depth, started_at, "
                "last_event_at, state, state_source, state_at) "
                "VALUES ('desk', ?, ?, ?, 'main', 0, ?, ?, 'idle', ?, ?)",
                (run, run, CLAUDE_CODE, T0.isoformat(), T0.isoformat(), source, T0.isoformat()),
            )
        conn.execute(
            "INSERT INTO events (machine, id, name, observed_at, harness, session, run, source, "
            "semconv, attrs) VALUES ('desk', 'e1', 'session.state_changed', ?, ?, 'seen', 'seen', "
            "'registry', '', '{}')",
            (T0.isoformat(), CLAUDE_CODE),
        )
        conn.commit()
    with closing(open_store(path)) as conn:
        listed = [row.run for row in idle_sessions(conn, "desk", CLAUDE_CODE)]
        assert listed == ["expired", "seen"]
        assert stateless_sessions(conn, "desk", CLAUDE_CODE) == []


@pytest.mark.parametrize(
    ("query", "index"), [(store._IDLE, "runs_listed"), (store._STATELESS, "runs_stateless")]
)
def test_the_queries_for_ends_read_no_events(
    fleet_db: sqlite3.Connection, query: str, index: str
) -> None:
    rows = fleet_db.execute("EXPLAIN QUERY PLAN " + query, ("desk", CLAUDE_CODE))
    (step,) = [row["detail"] for row in rows]
    assert f"USING INDEX {index} (machine=? AND harness=?)" in step
