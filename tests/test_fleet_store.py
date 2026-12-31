"""The fleet store (`vigil.fleet.store`): events, derived runs, cursors and source offsets."""

import contextlib
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import T0, make_event, state_event
from vigil.fleet import store
from vigil.fleet.events import to_wire
from vigil.fleet.store import (
    RunRow,
    StateChange,
    append,
    batch_after,
    epoch,
    gaps,
    get_cursor,
    get_source,
    idle_sessions,
    ingest,
    last_seq,
    live_states,
    open_store,
    run_state,
    runs_between,
    runs_named,
    set_cursor,
    set_source,
    state_changes,
    stateless_sessions,
)
from vigil.index.db import to_db
from vigil.paths import fleet_path

HOUR = timedelta(hours=1)


def minutes(count: int) -> timedelta:
    return timedelta(minutes=count)


def only_run(conn: sqlite3.Connection) -> RunRow:
    (row,) = runs_between(conn, T0 - HOUR, T0 + HOUR)
    return row


def opened_epoch(path: Path) -> str:
    with contextlib.closing(open_store(path)) as conn:
        return epoch(conn)


def test_fleet_path_is_beside_the_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert fleet_path() == tmp_path / "vigil" / "fleet.db"


def test_append_ignores_a_repeated_event(fleet_db: sqlite3.Connection) -> None:
    event = make_event()
    assert append(fleet_db, [event]) == 1
    assert append(fleet_db, [event]) == 0
    assert last_seq(fleet_db) == 1
    # A repeat takes no number either: a hub's cursor relies on there being no gap.
    assert append(fleet_db, [event, make_event(record="next")]) == 1
    assert last_seq(fleet_db) == 2


def test_append_records_when_a_hub_received_it(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [make_event(record="own")])
    append(fleet_db, [make_event(record="pushed")], received_at=T0)
    rows = fleet_db.execute("SELECT received_at, semconv FROM events ORDER BY seq").fetchall()
    assert [tuple(row) for row in rows] == [
        (None, "genai-0.1.0"),
        ("2026-11-20T10:00:00.000000+00:00", "genai-0.1.0"),
    ]


def test_epoch_is_stable_for_one_file_and_new_for_another(tmp_path: Path) -> None:
    def epoch_of(name: str) -> str:
        with contextlib.closing(open_store(tmp_path / name)) as conn:
            return epoch(conn)

    first = epoch_of("a.db")
    assert len(first) == 16 and int(first, 16) >= 0
    assert epoch_of("a.db") == first
    assert epoch_of("b.db") != first


# With no lock, about 1 new file in 4 fails with 4 threads, and 1 in 100 with 32.
@pytest.mark.parametrize(("threads", "files"), [(4, 60), (32, 20)])
def test_first_opens_at_the_same_moment_all_work(tmp_path: Path, threads: int, files: int) -> None:
    for attempt in range(files):
        path = tmp_path / str(attempt) / "fleet.db"
        together = threading.Barrier(threads)

        def first_open(path: Path = path, together: threading.Barrier = together) -> str:
            together.wait()
            return opened_epoch(path)

        with ThreadPoolExecutor(threads) as pool:
            opened = [pool.submit(first_open) for _ in range(threads)]
        assert len({one.result() for one in opened}) == 1


def test_opening_an_existing_store_writes_nothing_and_waits_for_no_one(tmp_path: Path) -> None:
    path = tmp_path / "fleet.db"
    open_store(path).close()
    with contextlib.closing(sqlite3.connect(path, autocommit=True)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        # Nor does it wait for another store that is being created.
        with ThreadPoolExecutor(3) as pool, store._opening:
            began = time.monotonic()
            epochs = [pool.submit(opened_epoch, path) for _ in range(3)]
            wait(epochs, timeout=5)
            took = time.monotonic() - began
        writer.execute("ROLLBACK")
    assert len({one.result() for one in epochs}) == 1
    assert took < 1


def test_a_store_left_with_no_epoch_gets_one(tmp_path: Path) -> None:
    path = tmp_path / "fleet.db"
    with contextlib.closing(open_store(path)) as conn, conn:
        conn.execute("DELETE FROM meta")
    assert len(opened_epoch(path)) == 16


@pytest.mark.parametrize("failing", ["PRAGMA cache_size", "INSERT OR IGNORE INTO meta"])
def test_a_failed_open_closes_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    class Failing(sqlite3.Connection):
        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            if sql.startswith(failing):
                raise sqlite3.OperationalError("placeholder")
            return super().execute(sql, *args)

    with contextlib.closing(open_store(tmp_path / "fleet.db")) as conn, conn:
        conn.execute("DELETE FROM meta")  # as a stop between making the file and this row leaves it
    made: list[sqlite3.Connection] = []

    def connect(path: Path, package: str) -> sqlite3.Connection:
        made.append(sqlite3.connect(path, factory=Failing))
        return made[-1]

    with monkeypatch.context() as patched:
        patched.setattr(store, "connect", connect)
        with pytest.raises(sqlite3.OperationalError, match="placeholder"):
            open_store(tmp_path / "fleet.db")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        made[0].execute("SELECT 1")
    open_store(tmp_path / "fleet.db").close()  # and the next open does not wait for a lock


def test_runs_do_not_depend_on_arrival_order(fleet_db: sqlite3.Connection) -> None:
    started = make_event(
        name="agent.started",
        run="a1",
        parent_run="s1",
        at=T0,
        attrs={"gen_ai.agent.name": "Explore", "vigil.agent.depth": 1},
    )
    tool = make_event(name="tool.started", run="a1", parent_run="s1", at=T0 + timedelta(seconds=5))
    append(fleet_db, [tool, started])
    (row,) = [r for r in runs_between(fleet_db, T0, T0 + HOUR) if r.run == "a1"]
    assert (row.label, row.kind, row.depth, row.started_at) == ("Explore", "subagent", 1, T0)
    assert row.last_event_at == T0 + timedelta(seconds=5)


def test_a_run_known_only_from_its_events(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [make_event(run="s1"), make_event(run="a1", parent_run="s1")])
    rows = {row.run: row for row in runs_between(fleet_db, T0, T0 + HOUR)}
    assert [(r.kind, r.depth, r.parent_run) for r in (rows["s1"], rows["a1"])] == [
        ("main", 0, None),
        ("subagent", 1, "s1"),
    ]
    assert (rows["s1"].state, rows["s1"].state_source, rows["s1"].state_at) == (
        "unknown",
        "inferred",
        T0,
    )


def test_a_session_from_start_to_end(fleet_db: sqlite3.Connection) -> None:
    append(
        fleet_db,
        [
            make_event(name="session.ended", at=T0 + minutes(9), record="end"),
            make_event(
                name="session.started",
                at=T0,
                record="start",
                attrs={"vigil.project": "demo", "vigil.run.kind": "worker"},
            ),
        ],
    )
    row = only_run(fleet_db)
    assert (row.label, row.kind, row.started_at, row.ended_at) == (
        "demo",
        "worker",
        T0,
        T0 + minutes(9),
    )


def test_a_finished_agent_keeps_its_model(fleet_db: sqlite3.Connection) -> None:
    attrs = {"gen_ai.request.model": "model-x"}
    append(
        fleet_db,
        [
            make_event(name="agent.started", run="a1", parent_run="s1", attrs=attrs),
            make_event(name="agent.finished", run="a1", parent_run="s1", at=T0 + minutes(1)),
        ],
    )
    row = only_run(fleet_db)
    assert (row.model, row.ended_at) == ("model-x", T0 + minutes(1))


def test_the_newest_state_wins_in_any_order(fleet_db: sqlite3.Connection) -> None:
    # A later event of another kind first: it must not make the older state look stale.
    append(fleet_db, [make_event(at=T0 + minutes(30))])
    append(fleet_db, [state_event("s1", T0 + minutes(5), "requires_action", waiting_on="question")])
    append(fleet_db, [state_event("s1", T0, "running", source="hook")])
    row = only_run(fleet_db)
    assert (row.state, row.waiting_on, row.state_source, row.state_at) == (
        "requires_action",
        "question",
        "registry",
        T0 + minutes(5),
    )
    append(fleet_db, [state_event("s1", T0 + minutes(6), "idle")])
    row = only_run(fleet_db)
    assert (row.state, row.waiting_on) == ("idle", None)


def test_of_two_states_at_one_time_the_last_to_arrive_wins(fleet_db: sqlite3.Connection) -> None:
    idle = state_event("s1", T0, "idle")
    waits = state_event("s1", T0, "requires_action", waiting_on="question")
    append(fleet_db, [idle])
    append(fleet_db, [waits])
    append(fleet_db, [idle])  # a repeat changes nothing
    later = (T0 + 9 * HOUR, T0 + 10 * HOUR)
    (row,) = runs_between(fleet_db, *later)
    assert (row.state, row.waiting_on, row.state_at) == ("requires_action", "question", T0)
    (entered,) = state_changes(fleet_db, [row], *later)
    assert entered.state == row.state


def test_runs_between_returns_the_runs_that_overlap(fleet_db: sqlite3.Connection) -> None:
    for run, start, end in [
        ("before", 0, 5),
        ("across", 0, 20),
        ("open", 0, None),
        ("late", 40, 50),
    ]:
        append(fleet_db, [make_event(run=run, session=run, at=T0 + minutes(start))])
        if end is not None:
            ended = make_event(name="session.ended", run=run, session=run, at=T0 + minutes(end))
            append(fleet_db, [ended])
    found = runs_between(fleet_db, T0 + minutes(10), T0 + minutes(30))
    assert sorted(row.run for row in found) == ["across"]
    found = runs_between(fleet_db, T0, T0 + minutes(30))
    assert sorted(row.run for row in found) == ["across", "before", "open"]


def test_a_run_with_no_end_belongs_while_it_is_heard_from_or_in_a_lasting_state(
    fleet_db: sqlite3.Connection,
) -> None:
    old = T0 - 5 * HOUR
    append(
        fleet_db,
        [
            state_event("waits", old, "requires_action", waiting_on="permission"),
            state_event("runs", old, "running"),
            state_event("idle", old, "idle"),
            state_event("unknown", old, "unknown", source="inferred"),
            make_event(run="no state", session="no state", at=old),
            state_event("idle but heard from", old, "idle"),
            make_event(run="idle but heard from", session="idle but heard from", at=T0),
            state_event("was running", old, "running"),
            state_event("was running", T0 - 4 * HOUR, "idle"),
            state_event("idle since", old, "running"),
            state_event("idle since", T0 + minutes(5), "idle"),
        ],
    )
    found = runs_between(fleet_db, T0, T0 + HOUR)
    assert {row.run for row in found} == {"waits", "runs", "idle but heard from", "idle since"}


def test_a_window_costs_what_is_in_it(fleet_db: sqlite3.Connection) -> None:
    now, start = T0, T0 - 3 * HOUR
    events = []
    for n in range(2000):
        at = now - 48 * HOUR - minutes(n)
        run = f"ended{n}"
        events.append(state_event(run, at, "running"))
        events.append(make_event(name="session.ended", run=run, session=run, at=at + minutes(1)))
    events += [state_event(f"idle{n}", now - 24 * HOUR - minutes(n), "idle") for n in range(200)]
    events += [
        state_event("live", now - 5 * HOUR, "idle"),
        state_event("live", now - minutes(9), "running"),
        state_event("waits", now - 30 * HOUR, "requires_action", waiting_on="question"),
    ]
    append(fleet_db, events)
    runs = runs_between(fleet_db, start, now)
    assert [row.run for row in runs] == ["waits", "live"]
    assert [(c.run, c.state) for c in state_changes(fleet_db, runs, start, now)] == [
        ("waits", "requires_action"),
        ("live", "idle"),
        ("live", "running"),
    ]

    def plan(query: str) -> list[str]:
        values = {"start": "", "end": "", "machine": "", "run": ""}
        return [row["detail"] for row in fleet_db.execute("EXPLAIN QUERY PLAN " + query, values)]

    of_events = [step for step in plan(store._STATES_BETWEEN) if "events" in step]
    assert len(of_events) == 2
    for step in of_events:
        assert step.startswith("SEARCH events USING INDEX events_state (machine=? AND run=? AND ")
    of_runs = [step for step in plan(store._RUNS_BETWEEN) if "runs" in step]
    assert len(of_runs) == 3
    assert "SEARCH runs USING INDEX runs_ended (ended_at=? AND last_event_at>?)" in of_runs
    assert "SEARCH runs USING INDEX runs_state (ended_at=? AND state=?)" in of_runs
    assert all(step.startswith("SEARCH ") for step in of_runs)
    found = fleet_db.execute("EXPLAIN QUERY PLAN " + store._RUNS_NAMED, ("[]",))
    (of_named,) = [row["detail"] for row in found if "runs" in row["detail"]]
    assert of_named.startswith("SEARCH runs USING ") and "(machine=? AND run=?)" in of_named


def test_the_ancestors_of_a_run_in_the_window_belong_too(fleet_db: sqlite3.Connection) -> None:
    old = T0 - 5 * HOUR
    events = [state_event("s1", old, "idle"), state_event("s2", old, "idle")]
    events += [
        make_event(run="a1", parent_run="s1", at=old),
        make_event(name="agent.finished", run="a1", parent_run="s1", at=old + minutes(1)),
        make_event(run="b1", parent_run="a1", at=T0),
        make_event(run="b2", parent_run="a1", at=T0),
        make_event(run="quiet", parent_run="s1", at=old),
        make_event(run="orphan", parent_run="never seen", at=T0),
    ]
    append(fleet_db, events)
    # The same names on another machine are other runs.
    append(fleet_db, [replace(make_event(run="s1", at=old), machine="other", id="other1")])
    asked: list[str] = []
    fleet_db.set_trace_callback(asked.append)
    rows = runs_between(fleet_db, T0, T0 + HOUR)
    fleet_db.set_trace_callback(None)
    assert [row.run for row in rows] == ["a1", "s1", "b1", "b2", "orphan"]
    assert {row.machine for row in rows} == {rows[0].machine} != {"other"}
    assert len(asked) == 3  # the window, the parents, and theirs


def test_ancestors_are_followed_to_the_depth_limit(fleet_db: sqlite3.Connection) -> None:
    old = T0 - 5 * HOUR
    chain = [make_event(run=f"a{n}", parent_run=f"a{n + 1}", at=old) for n in range(1, 30)]
    loop = [make_event(run="l1", parent_run="l2", at=T0), make_event(run="l2", parent_run="l1")]
    append(fleet_db, [make_event(run="a0", parent_run="a1", at=T0), *chain, *loop])
    rows = runs_between(fleet_db, T0, T0 + HOUR)
    expected = {f"a{n}" for n in range(store.MAX_DEPTH + 1)} | {"l1", "l2"}
    assert {row.run for row in rows} == expected


def test_the_query_names_the_lasting_states() -> None:
    assert re.findall(r"'(\w+)'", store._RUNS_BETWEEN) == sorted(store.LASTING, reverse=True)


def test_ingest_cursor_rules(fleet_db: sqlite3.Connection) -> None:
    events = [make_event(record=str(i)) for i in range(5)]
    assert ingest(fleet_db, "desk", "e1", 1, events[:3], received_at=T0) == 3
    assert ingest(fleet_db, "desk", "e1", 1, events[:3], received_at=T0) == 3  # a repeat
    assert ingest(fleet_db, "desk", "e1", 7, events[3:], received_at=T0) == 3  # a gap: not moved
    assert ingest(fleet_db, "desk", "e1", 4, events[3:], received_at=T0) == 5
    assert ingest(fleet_db, "desk", "e2", 1, events[:1], received_at=T0) == 1  # a new epoch
    assert last_seq(fleet_db) == 5  # nothing stored twice


def test_ingest_counts_the_events_that_were_left_out(fleet_db: sqlite3.Connection) -> None:
    """`count` is how many numbers the batch covers, when some of its events were dropped."""
    events = [make_event(record=str(i)) for i in range(3)]
    assert ingest(fleet_db, "desk", "e1", 1, events[:2], received_at=T0, count=3) == 3
    assert last_seq(fleet_db) == 2
    assert ingest(fleet_db, "desk", "e1", 4, [], received_at=T0, count=2) == 5  # all dropped
    assert ingest(fleet_db, "desk", "e1", 9, events[2:], received_at=T0, count=4) == 5  # a gap
    assert ingest(fleet_db, "desk", "e1", 6, [], received_at=T0, count=0) == 5
    assert get_cursor(fleet_db, "desk", "e1") == 5


def test_ingest_writes_nothing_when_the_cursor_does_not_move(fleet_db: sqlite3.Connection) -> None:
    before = fleet_db.total_changes
    assert ingest(fleet_db, "desk", "invented", 1, [], received_at=T0) == 0
    assert fleet_db.total_changes == before
    assert fleet_db.execute("SELECT count(*) FROM cursors").fetchone()[0] == 0
    events = [make_event()]
    assert ingest(fleet_db, "desk", "e1", 1, events, received_at=T0) == 1
    before = fleet_db.total_changes
    assert ingest(fleet_db, "desk", "e1", 1, events, received_at=T0) == 1  # a repeat
    assert ingest(fleet_db, "desk", "e1", 2, [], received_at=T0) == 1
    assert fleet_db.total_changes == before


def test_cursors_are_kept_per_machine_and_epoch(fleet_db: sqlite3.Connection) -> None:
    assert get_cursor(fleet_db, "desk", "e1") == 0
    set_cursor(fleet_db, "desk", "e1", 4)
    set_cursor(fleet_db, "desk", "e1", 9)
    assert get_cursor(fleet_db, "desk", "e1") == 9
    assert get_cursor(fleet_db, "desk", "e2") == 0
    assert get_cursor(fleet_db, "laptop", "e1") == 0


def test_source_offsets(fleet_db: sqlite3.Connection) -> None:
    assert get_source(fleet_db, "f1") is None
    set_source(fleet_db, "f1", 10, 20, 5)
    set_source(fleet_db, "f1", 30, 40, 25)
    assert get_source(fleet_db, "f1") == (30, 40, 25)


def test_batch_after_returns_the_events_as_appended(fleet_db: sqlite3.Connection) -> None:
    events = [
        make_event(record="a", attrs={"gen_ai.tool.name": "Read"}),
        make_event(record="b", run="a1", parent_run="s1", machine="laptop"),
    ]
    append(fleet_db, events)
    assert batch_after(fleet_db, 0) == [(1, events[0]), (2, events[1])]


def test_batch_after_respects_limit_and_bytes(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [make_event(record=str(i)) for i in range(10)])
    assert [seq for seq, _ in batch_after(fleet_db, 4, limit=3)] == [5, 6, 7]
    assert len(batch_after(fleet_db, 0, max_bytes=1)) == 1  # always at least one
    size = len(json.dumps(to_wire(make_event(record="0"))).encode())
    assert len(batch_after(fleet_db, 0, max_bytes=3 * size)) == 3


def test_state_changes_include_the_last_one_before_the_window(
    fleet_db: sqlite3.Connection,
) -> None:
    append(
        fleet_db,
        [
            state_event("s1", T0 - minutes(1), "idle"),
            state_event("s1", T0, "running"),
            state_event("s1", T0 + minutes(30), "requires_action", waiting_on="permission"),
            state_event("s1", T0 + minutes(90), "idle"),
        ],
    )
    runs = runs_between(fleet_db, T0 + minutes(10), T0 + HOUR)
    changes = state_changes(fleet_db, runs, T0 + minutes(10), T0 + HOUR)
    assert [(c.state, c.waiting_on) for c in changes] == [
        ("running", None),
        ("requires_action", "permission"),
    ]
    assert changes[0] == StateChange("desk", "s1", T0, "running", None, "registry")


def test_live_states_are_the_main_runs_not_known_to_be_idle(
    fleet_db: sqlite3.Connection,
) -> None:
    append(
        fleet_db,
        [
            state_event("s1", T0, "running"),
            state_event("s2", T0, "requires_action", waiting_on="question"),
            state_event("s3", T0, "unknown", source="inferred"),
            state_event("s4", T0, "running"),
            state_event("s4", T0 + minutes(1), "idle"),
            state_event("s5", T0, "running", machine="laptop"),
            make_event(record="no state yet", run="s6", session="s6"),
            make_event(
                name="session.state_changed",
                attrs={"vigil.state": "running"},
                run="a1",
                session="s1",
                parent_run="s1",
            ),
        ],
    )
    rows = live_states(fleet_db, "desk", "claude-code")
    assert [(row.run, row.state, row.waiting_on, row.state_at) for row in rows] == [
        ("s1", "running", None, T0),
        ("s2", "requires_action", "question", T0),
        ("s3", "unknown", None, T0),
    ]
    assert live_states(fleet_db, "desk", "another-harness") == []


def test_a_worker_is_not_among_the_runs_that_a_registry_would_list(
    fleet_db: sqlite3.Connection,
) -> None:
    """A collector ends what its harness lists no more, and no harness lists a worker."""
    worker = {"vigil.run.kind": "worker"}
    for run, state in (("w1", "running"), ("w2", "idle"), ("w3", None)):
        started = make_event(
            name="session.started", at=T0, run=run, session=run, attrs=worker, source="runner"
        )
        said = [] if state is None else [state_event(run, T0 + minutes(1), state)]
        append(fleet_db, [started, *said])
    assert live_states(fleet_db, "desk", "claude-code") == []
    assert idle_sessions(fleet_db, "desk", "claude-code") == []
    assert stateless_sessions(fleet_db, "desk", "claude-code") == []


def test_what_becomes_of_a_hand_off_does_not_reopen_its_run(fleet_db: sqlite3.Connection) -> None:
    ended = make_event(name="session.ended", at=T0 + minutes(5), run="w1", session="w1")
    append(fleet_db, [state_event("w1", T0, "running"), ended])
    taken = make_event(
        name="handoff.changed",
        at=T0 + HOUR,
        run="w1",
        session="w1",
        attrs={"vigil.handoff.id": "w1", "vigil.handoff.state": "taken"},
    )
    append(fleet_db, [taken])
    [run] = runs_named(fleet_db, "desk", ["w1"]).values()
    assert run.ended_at == run.last_event_at == T0 + minutes(5)
    assert gaps(fleet_db, [run], T0, T0 + 2 * HOUR) == []
    [rollup] = fleet_db.execute("SELECT * FROM rollups WHERE run = 'w1'")
    assert (rollup["handoff"], rollup["ended_at"]) == ("taken", to_db(T0 + minutes(5)))
    # The same event with a state of the run itself does.
    append(fleet_db, [replace(taken, id="0" * 32, attrs={"vigil.handoff.state": "running"})])
    [run] = runs_named(fleet_db, "desk", ["w1"]).values()
    assert run.ended_at is None


def test_run_state_is_the_recorded_state_of_a_main_run(fleet_db: sqlite3.Connection) -> None:
    append(
        fleet_db,
        [
            state_event("s1", T0, "idle", source="inferred"),
            make_event(record="no state yet", run="s2", session="s2"),
            make_event(
                name="session.state_changed",
                attrs={"vigil.state": "running"},
                run="a1",
                session="s1",
                parent_run="s1",
            ),
        ],
    )
    row = run_state(fleet_db, "desk", "claude-code", "s1")
    assert row is not None and (row.state, row.state_at) == ("idle", T0)
    assert run_state(fleet_db, "desk", "claude-code", "s2") is None  # no state has arrived
    assert run_state(fleet_db, "desk", "claude-code", "a1") is None
    assert run_state(fleet_db, "desk", "claude-code", "s9") is None
    assert run_state(fleet_db, "laptop", "claude-code", "s1") is None
    assert run_state(fleet_db, "desk", "another-harness", "s1") is None
