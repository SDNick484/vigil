"""How a run ends and goes on again: events, or Claude Code's files, in, and the layout out."""

import itertools
import json
import os
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.conftest import T0, make_event, state_event
from tests.test_fleet_collector import (
    SESSION,
    Stepped,
    append_tool_call,
    install_agents,
    install_one_transcript,
    write_registry,
)
from vigil.fleet import store
from vigil.fleet.collector import collect_files, collect_live, recorded_runs
from vigil.fleet.events import Event
from vigil.fleet.lanes import Lane, Layout, layout
from vigil.fleet.store import (
    MAX_AHEAD,
    MAX_DEPTH,
    RunRow,
    append,
    gaps,
    get_cursor,
    ingest,
    open_store,
    runs_between,
    state_changes,
)
from vigil.harness import CLAUDE_CODE, LiveRun
from vigil.harness.adapters import claude_code
from vigil.harness.claude.events import discover

HOUR = timedelta(hours=1)


def minutes(count: float) -> timedelta:
    return timedelta(minutes=count)


def draw(conn: sqlite3.Connection, start: datetime = T0, end: datetime = T0 + 2 * HOUR) -> Layout:
    """What `GET /api/v1/lanes` lays out for the window."""
    runs = runs_between(conn, start, end)
    changes = state_changes(conn, runs, start, end)
    return layout(runs, changes, gaps(conn, runs, start, end), start=start, end=end)


def lanes_of(result: Layout) -> dict[str, Lane]:
    return {lane.run: lane for lane in result.lanes}


def told(lane: Lane, since: datetime = T0) -> list[tuple[float, float, str, bool]]:
    """The segments of `lane` as (from, to, state, inferred), in minutes after `since`."""
    return [
        ((s.start - since) / minutes(1), (s.end - since) / minutes(1), s.state, s.inferred)
        for s in lane.segments
    ]


def ended(run: str, at: datetime, session: str | None = None) -> Event:
    name = "session.ended" if session is None else "agent.finished"
    record = f"end@{at.isoformat()}"
    return make_event(
        name=name, run=run, session=session or run, parent_run=session, at=at, record=record
    )


def call(run: str, at: datetime, session: str | None = None) -> Event:
    record = f"call@{at.isoformat()}"
    return make_event(run=run, session=session or run, parent_run=session, at=at, record=record)


# Events in, layout out.


def test_an_event_after_the_end_reopens_a_run(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [state_event("s1", T0, "running"), ended("s1", T0 + minutes(10))])
    lane = lanes_of(draw(fleet_db))["s1"]
    assert lane.end == T0 + minutes(10)
    assert told(lane) == [(0, 10, "running", False)]
    append(fleet_db, [state_event("s1", T0 + minutes(30), "running")])
    lane = lanes_of(draw(fleet_db))["s1"]
    assert lane.end is None
    assert told(lane) == [
        (0, 10, "running", False),
        (10, 30, "ended", True),
        (30, 120, "running", False),
    ]


def test_a_resume_after_two_days_is_one_run_with_two_stretches(
    fleet_db: sqlite3.Connection,
) -> None:
    back = T0 + timedelta(days=2)
    append(
        fleet_db,
        [
            state_event("s1", T0, "running"),
            state_event("s1", T0 + minutes(5), "idle", source="inferred"),
            ended("s1", T0 + minutes(5)),
            state_event("s1", back, "running"),
        ],
    )
    (lane,) = draw(fleet_db, end=back + HOUR).lanes
    days = 2 * 24 * 60
    assert lane.end is None
    assert told(lane) == [
        (0, 5, "running", False),
        (5, days, "ended", True),
        (days, days + 60, "running", False),
    ]
    # In a window of the usual length, the first stretch is not in it.
    (lane,) = draw(fleet_db, start=back - HOUR, end=back + HOUR).lanes
    assert told(lane, back) == [(-60, 0, "ended", True), (0, 60, "running", False)]


def test_a_reopened_agent_runs_and_then_is_unknown_like_any_other(
    fleet_db: sqlite3.Connection,
) -> None:
    append(
        fleet_db,
        [
            state_event("s1", T0, "running"),
            call("a1", T0, "s1"),
            ended("a1", T0 + minutes(10), "s1"),
            call("a1", T0 + minutes(20), "s1"),
        ],
    )
    lane = lanes_of(draw(fleet_db))["a1"]
    assert lane.end is None
    assert told(lane) == [
        (0, 10, "running", True),
        (10, 20, "ended", True),
        (20, 22, "running", True),
        (22, 120, "unknown", True),
    ]
    append(fleet_db, [ended("a1", T0 + minutes(40), "s1")])
    lane = lanes_of(draw(fleet_db))["a1"]
    assert lane.end == T0 + minutes(40)
    assert told(lane)[1:] == [(10, 20, "ended", True), (20, 40, "running", True)]


def test_ends_do_not_depend_on_arrival_order(fleet_db: sqlite3.Connection) -> None:
    events = [
        state_event("s1", T0, "running"),
        ended("s1", T0 + minutes(10)),
        ended("s1", T0 + minutes(12)),
        call("s1", T0 + minutes(20)),
        ended("s1", T0 + minutes(30)),
    ]
    results = []
    for number, order in enumerate(itertools.permutations(events)):
        for event in order:
            append(fleet_db, [event])
        results.append(draw(fleet_db))
        with fleet_db:
            fleet_db.execute("DELETE FROM events")
            fleet_db.execute("DELETE FROM runs")
        assert results[number] == results[0]
    (lane,) = results[0].lanes
    assert lane.end == T0 + minutes(30)
    assert told(lane) == [
        (0, 12, "running", False),
        (12, 20, "ended", True),
        (20, 30, "running", True),
    ]


def test_an_event_at_the_time_of_the_end_does_not_reopen_it(fleet_db: sqlite3.Connection) -> None:
    at = T0 + minutes(5)
    for order in ([ended("s1", at), call("s1", at)], [call("s2", at), ended("s2", at)]):
        append(fleet_db, order)
    assert {lane.run: lane.end for lane in draw(fleet_db).lanes} == {"s1": at, "s2": at}


def test_a_run_that_is_its_own_parent_has_none(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [make_event(run="a1", parent_run="a1", at=T0)])
    result = draw(fleet_db)
    assert (result.lanes[0].parent, result.links) == (None, ())
    # A real parent that is learnt later is taken, and is not lost again.
    append(fleet_db, [make_event(run="a1", parent_run="s1", at=T0, record="r2")])
    append(fleet_db, [make_event(run="a1", parent_run="a1", at=T0, record="r3")])
    assert draw(fleet_db).lanes[0].parent == "s1"


def test_a_finished_child_is_kept_for_what_runs_below_a_run_outside_the_window() -> None:
    """The chain between the two is longer than what a window takes in of a run's ancestors."""

    def row(run: str, parent: str | None, at: datetime, end: datetime | None) -> RunRow:
        kind = "main" if parent is None else "subagent"
        times = {"started_at": at, "ended_at": end, "last_event_at": end or at, "state_at": at}
        return RunRow(
            machine="desk",
            run=run,
            session="s1",
            parent_run=parent,
            harness="claude-code",
            label=None,
            kind=kind,
            depth=1,
            model=None,
            state="unknown",
            waiting_on=None,
            state_source="inferred",
            **times,  # type: ignore[arg-type]
        )

    old = T0 - 9 * HOUR
    count = MAX_DEPTH + 3
    chain = [row(f"b{n}", f"b{n + 1}", old, old) for n in range(1, count)]
    runs = [
        row("s1", None, T0, None),
        row("working", "b1", T0, None),
        *chain,
        row(f"b{count}", "s1", T0, T0),
        *(row(f"c{n}", "s1", T0 + minutes(n), T0 + minutes(n)) for n in range(1, 10)),
    ]
    result = layout(runs, [], start=T0, end=T0 + HOUR)
    drawn = lanes_of(result)
    assert f"b{count - 1}" not in drawn
    assert {f"b{count}", "working"} <= drawn.keys()
    assert drawn["s1"].hidden_children == 1  # c1


def test_a_time_far_ahead_of_the_hub_changes_no_run(fleet_db: sqlite3.Connection) -> None:
    far = T0 + MAX_AHEAD + timedelta(seconds=1)
    batch = [
        state_event("s1", T0, "running"),
        state_event("s1", far, "requires_action", waiting_on="permission"),
        ended("s1", far + minutes(1)),
        call("s1", far + minutes(2)),
        call("s2", far),
    ]
    assert ingest(fleet_db, "desk", "e1", 1, batch, received_at=T0) == 5
    assert get_cursor(fleet_db, "desk", "e1") == store.last_seq(fleet_db) == 5
    # The clock was corrected: what the machine says next counts.
    after = [state_event("s1", T0 + minutes(1), "idle")]
    assert ingest(fleet_db, "desk", "e1", 6, after, received_at=T0 + minutes(1)) == 6
    expected = [(0, 1, "running", False), (1, 120, "idle", False)]
    (lane,) = draw(fleet_db).lanes
    assert (lane.run, lane.end, told(lane)) == ("s1", None, expected)
    # Nor is it drawn when its time has come.
    append(fleet_db, [call("s1", far + HOUR)], received_at=far + HOUR)
    (lane,) = draw(fleet_db, start=far - HOUR, end=far + HOUR).lanes
    assert told(lane, far) == [(-60, 60, "idle", False)]


def test_a_day_ahead_is_taken_and_a_machine_takes_its_own_events(
    fleet_db: sqlite3.Connection,
) -> None:
    append(fleet_db, [state_event("s1", T0 + MAX_AHEAD, "running")], received_at=T0)
    append(fleet_db, [state_event("s2", T0 + 9 * MAX_AHEAD, "running")])
    result = draw(fleet_db, end=T0 + 10 * MAX_AHEAD)
    assert {lane.run: lane.segments[-1].state for lane in result.lanes} == {
        "s1": "running",
        "s2": "running",
    }


def test_finding_the_gaps_of_a_run_reads_an_index(fleet_db: sqlite3.Connection) -> None:
    values = {"start": "", "end": "", "machine": "", "run": ""}
    plan = [r["detail"] for r in fleet_db.execute("EXPLAIN QUERY PLAN " + store._GAPS, values)]
    steps = [step for step in plan if step.startswith(("SEARCH", "SCAN")) and "USING" in step]
    assert {step.split(" (")[0] for step in steps} == {
        "SEARCH last USING INDEX events_ended",
        "SEARCH later USING INDEX events_run",
    }
    assert all("(machine=? AND run=? AND observed_at" in step for step in steps)


# Claude Code's files in, layout out.


@pytest.fixture
def stepped(claude_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stepped:
    return Stepped(claude_home, tmp_path / "fleet.db", monkeypatch)


def passes(stepped: Stepped, count: int = 3) -> None:
    for _ in range(count):
        stepped.now += 2
        stepped.passes.live()


def add_call(path: Path, call_id: str, at: datetime) -> None:
    """Add a tool call made at `at`, when the file is then last modified too."""
    append_tool_call(path, call_id, "Read")
    *lines, last = path.read_text().splitlines(keepends=True)
    path.write_text("".join(lines) + last.replace("2026-11-20T10:00:00.000Z", at.isoformat()))
    os.utime(path, (at.timestamp(), at.timestamp()))


def now_drawn(db: Path) -> dict[str, Lane]:
    with closing(open_store(db)) as conn:
        now = datetime.now(UTC)
        return lanes_of(draw(conn, start=T0 - HOUR, end=now + minutes(1)))


def sources(db: Path, names: Iterable[str]) -> list[tuple[str, str]]:
    """The `(run, source)` of each event with one of `names`."""
    with closing(open_store(db)) as conn:
        rows = conn.execute("SELECT run, name, source FROM events ORDER BY seq").fetchall()
    return [(row["run"], row["source"]) for row in rows if row["name"] in set(names)]


@pytest.mark.parametrize("how", ["file gone", "process gone"])
def test_a_killed_session_ends_with_its_two_agents(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    install_agents(main, 2, finished=False)
    install_agents(main, 1)
    registry = write_registry(claude_home, SESSION, updated_at=datetime.now(UTC))
    stepped.sweep()
    passes(stepped)
    before = now_drawn(stepped.db)
    assert {run: lane.end is None for run, lane in before.items()} == {
        SESSION: True,
        "open0": True,
        "open1": True,
        "done0": False,
    }
    if how == "file gone":
        registry.unlink()
    else:
        data = json.loads(registry.read_text())
        registry.write_text(json.dumps({**data, "procStart": "1"}))
    passes(stepped)
    after = now_drawn(stepped.db)
    end = after[SESSION].end
    assert end is not None and after["open0"].end == after["open1"].end == end
    assert after["done0"].end == before["done0"].end
    assert after[SESSION].segments[-1].state == "running"
    assert sources(stepped.db, store.ENDS) == [
        ("done0", "meta"),
        (SESSION, "inferred"),
        ("open0", "inferred"),
        ("open1", "inferred"),
    ]
    passes(stepped)  # and it is said once
    assert len(sources(stepped.db, store.ENDS)) == 4


@pytest.mark.parametrize("status", ["idle", "busy"])
def test_a_session_that_comes_back_is_running_again(
    stepped: Stepped, claude_home: Path, status: str
) -> None:
    """Also when it comes back in the state it left in."""
    install_one_transcript(claude_home, lines=2)
    registry = write_registry(claude_home, SESSION, status)
    stepped.sweep()
    passes(stepped)
    registry.unlink()
    passes(stepped)
    assert now_drawn(stepped.db)[SESSION].end is not None
    write_registry(claude_home, SESSION, status)
    passes(stepped)
    lane = now_drawn(stepped.db)[SESSION]
    state = {"idle": "idle", "busy": "running"}[status]
    assert lane.end is None
    assert [s.state for s in lane.segments][-3:] == [state, "ended", state]


@pytest.mark.parametrize("status", ["idle", "busy"])
def test_a_session_missing_from_one_listing_does_not_end(
    stepped: Stepped, claude_home: Path, status: str
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    install_agents(main, 1, finished=False)
    registry = write_registry(claude_home, SESSION, status)
    stepped.sweep()
    passes(stepped)
    registry.unlink()
    passes(stepped, 1)
    write_registry(claude_home, SESSION, status)
    passes(stepped)
    assert sources(stepped.db, store.ENDS) == []


def test_a_failed_listing_ends_nothing(stepped: Stepped, claude_home: Path) -> None:
    install_one_transcript(claude_home, lines=2)
    install_one_transcript(claude_home, lines=2, session="s2")
    write_registry(claude_home, SESSION)
    stepped.sweep()
    folder = claude_home / "sessions"
    folder.rename(claude_home / "aside")
    folder.write_text("")  # which cannot be listed
    passes(stepped)
    folder.unlink()
    (claude_home / "aside").rename(folder)
    assert sources(stepped.db, store.ENDS) == []
    # A failed probe says "unknown", never "idle".
    assert now_drawn(stepped.db)["s2"].segments[-1].state == "unknown"
    passes(stepped)
    drawn = now_drawn(stepped.db)
    assert drawn["s2"].segments[-1].state == "idle"
    assert drawn[SESSION].segments[-1].state == "running"


def test_a_failed_listing_does_not_reopen_an_ended_session(
    stepped: Stepped, claude_home: Path
) -> None:
    registry = write_registry(claude_home, SESSION)
    stepped.sweep()
    passes(stepped)
    registry.unlink()
    passes(stepped)
    registry.parent.rmdir()
    registry.parent.write_text("")
    passes(stepped)
    assert now_drawn(stepped.db)[SESSION].end is not None


def test_a_session_that_left_while_vigil_was_down_ends_at_its_last_event(
    stepped: Stepped, claude_home: Path
) -> None:
    """Not at the time vigil looks again, and not before all it wrote meanwhile is read."""
    with closing(open_store(stepped.db)) as conn:
        append(conn, [state_event(SESSION, T0 - minutes(30), "idle")])
    install_one_transcript(claude_home, lines=2)  # its records are of T0
    passes(stepped)
    assert sources(stepped.db, store.ENDS) == []
    stepped.sweep()
    passes(stepped)
    lane = now_drawn(stepped.db)[SESSION]
    assert lane.end == T0
    assert "ended" not in [segment.state for segment in lane.segments]


def test_a_line_read_after_the_end_moves_the_end(stepped: Stepped, claude_home: Path) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1, finished=False)
    registry = write_registry(claude_home, SESSION)
    stepped.sweep()
    passes(stepped)
    registry.unlink()
    passes(stepped)
    late = datetime.now(UTC) + timedelta(seconds=5)
    for path in (main, agent):
        add_call(path, f"late-{path.stem}", late)
    stepped.sweep()
    passes(stepped)
    drawn = now_drawn(stepped.db)
    assert drawn[SESSION].end == drawn["open0"].end == late


def test_clear_ends_the_old_session_and_starts_a_new_one(
    stepped: Stepped, claude_home: Path
) -> None:
    """The process and its registry file stay, and the file names another session."""
    install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION, "idle")
    stepped.sweep()
    passes(stepped)
    write_registry(claude_home, "s2", "busy", updated_at=datetime.now(UTC))
    passes(stepped)
    drawn = now_drawn(stepped.db)
    assert drawn[SESSION].end is not None
    assert drawn["s2"].end is None and drawn["s2"].segments[-1].state == "running"


@pytest.mark.parametrize(
    ("via", "session", "origin"),
    [("clear", "s2", "resumed"), ("compact", "s2", "new"), ("clear", "s1", "new")],
)
def test_the_origin_of_a_session_started_by_clear(
    fleet_db: sqlite3.Connection, claude_home: Path, via: str, session: str, origin: str
) -> None:
    """The record counts when it is about this session, and not one copied from another."""
    path = install_one_transcript(claude_home, lines=2, session="s2")
    record = {
        "type": "derived-from",
        "v": 1,
        "sessionId": session,
        "sessions": [{"type": "claude_code_session", "id": SESSION, "via": via}],
    }
    path.write_text(json.dumps(record) + "\n" + path.read_text())
    collect_files(fleet_db, claude_code(claude_home), "desk")
    query = "SELECT attrs FROM events WHERE name = 'session.started'"
    (row,) = fleet_db.execute(query).fetchall()
    assert json.loads(row["attrs"])["vigil.session.origin"] == origin


def test_a_finished_agent_that_is_resumed_finishes_twice(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1)
    first = T0 + minutes(1)
    os.utime(agent, (first.timestamp(), first.timestamp()))
    write_registry(claude_home, SESSION)
    stepped.sweep()
    passes(stepped)
    assert now_drawn(stepped.db)["done0"].end == first

    # As Claude Code does it: the meta file is written again, and says nothing of "finished".
    agent.with_suffix(".meta.json").write_text("{}")
    again = T0 + minutes(20)
    add_call(agent, "again", again)
    passes(stepped, 20)
    lane = now_drawn(stepped.db)["done0"]
    assert lane.end is None
    assert [(s.start, s.state) for s in lane.segments][1:3] == [
        (first, "ended"),
        (again, "running"),
    ]

    second = T0 + minutes(30)
    add_call(agent, "last", second)
    agent.with_suffix(".meta.json").write_text('{"finished": true}')
    # The file looked last written weeks ago, so by now it is looked at once a minute.
    passes(stepped, 50)
    lane = now_drawn(stepped.db)["done0"]
    assert lane.end == second
    assert [s.state for s in lane.segments] == ["running", "ended", "running"]
    # Read again from the start, as after a move, it says nothing new.
    with closing(open_store(stepped.db)) as conn, conn:
        conn.execute("DELETE FROM sources")
        assert collect_files(conn, claude_code(claude_home), "desk").events_new == 0


def test_a_finish_listed_before_the_agent_was_resumed_is_none(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1)
    listed = discover(claude_home)
    agent.with_suffix(".meta.json").write_text("{}")
    append_tool_call(agent, "again", "Read")
    collect_files(fleet_db, claude_code(claude_home), "desk", listed)
    assert fleet_db.execute("SELECT ended_at FROM runs WHERE run = 'done0'").fetchone()[0] is None
    # Its real finish is then read, although the transcript does not change any more.
    agent.with_suffix(".meta.json").write_text('{"finished": true}')
    collect_files(fleet_db, claude_code(claude_home), "desk")
    assert fleet_db.execute("SELECT ended_at FROM runs WHERE run = 'done0'").fetchone()[0]


def test_a_finish_is_never_before_the_last_line(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    """The file's time can come from a clock that is behind the one in its lines."""
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1)
    behind = (T0 - minutes(1)).timestamp()
    os.utime(agent, (behind, behind))
    collect_files(fleet_db, claude_code(claude_home), "desk")
    assert lanes_of(draw(fleet_db))["done0"].end == T0


def test_a_session_never_seen_running_is_probably_idle(stepped: Stepped, claude_home: Path) -> None:
    install_one_transcript(claude_home, lines=2)
    install_one_transcript(claude_home, lines=2, session="s2")
    with (claude_home / "projects" / "-home-user-src-app" / "s2.jsonl").open("ab") as handle:
        later = (T0 + minutes(9)).isoformat()
        record = {"type": "system", "subtype": "turn_duration", "uuid": "u9", "timestamp": later}
        handle.write(json.dumps(record).encode() + b"\n")
    write_registry(claude_home, SESSION)
    stepped.sweep()
    passes(stepped)
    drawn = now_drawn(stepped.db)
    assert told(drawn["s2"])[0] == (0, 9, "running", True)
    assert [(s.state, s.inferred) for s in drawn["s2"].segments] == [
        ("running", True),
        ("idle", True),
    ]
    assert drawn["s2"].end is None  # nothing says that it ended
    assert drawn[SESSION].segments[-1].state == "running"
    before = sources(stepped.db, ["session.state_changed"])
    passes(stepped)
    assert sources(stepped.db, ["session.state_changed"]) == before
    # When it turns up in the registry, that counts.
    write_registry(claude_home, "s2", pid=os.getppid())
    passes(stepped)
    segment = now_drawn(stepped.db)["s2"].segments[-1]
    assert (segment.state, segment.inferred) == ("running", False)


def test_a_session_stored_as_running_is_ended_by_the_second_pass(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    append(fleet_db, [state_event("s1", T0, "running")])
    runs: dict[str, LiveRun] = recorded_runs(fleet_db, CLAUDE_CODE, "desk")
    for seconds in range(3):
        at = T0 + HOUR + timedelta(seconds=seconds)
        runs, _ = collect_live(fleet_db, claude_code(claude_home), "desk", runs, at=at)
    (lane,) = draw(fleet_db).lanes
    assert (lane.end, told(lane)) == (T0 + HOUR, [(0, 60, "running", False)])
    assert runs == {}
