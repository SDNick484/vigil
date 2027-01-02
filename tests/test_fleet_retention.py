"""Retention and rollups (`vigil.fleet.retention`, `vigil.fleet.rollups`): what is deleted, what
must never be, and what is left of a run. Every time comes from a clock that is passed in."""

import asyncio
import contextlib
import dataclasses
import json
import random
import sqlite3
import threading
from collections import deque
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    PUSH_DESK,
    READ,
    T0,
    HubEnv,
    HubRelay,
    batch,
    make_event,
    pusher_answering,
    state_event,
)
from tests.test_fleet_collector import write_registry
from vigil.config import load_config
from vigil.fleet import retention, service, store
from vigil.fleet.events import Event
from vigil.fleet.feed import FleetFeed
from vigil.fleet.lanes import Layout, layout
from vigil.fleet.outbox import BACKOFF_START, HUB, HUB_FULL, EventSender
from vigil.fleet.retention import BATCH, COLLECTOR, sweep
from vigil.fleet.retention import HUB as ON_HUB
from vigil.fleet.rollups import folded_rollups, refresh
from vigil.fleet.store import (
    MAX_CURSORS,
    append,
    epoch,
    event_bytes,
    get_cursor,
    idle_sessions,
    ingest,
    last_seq,
    open_store,
    set_cursor,
)
from vigil.harness.adapters import antigravity, claude_code
from vigil.harness.claude import live
from vigil.index import db
from vigil.web.app import create_app

ClientFor = Callable[..., TestClient]
DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)
NOW = T0
"""In the past, or a hub, which stamps what it gets, would take these events for ones from ahead."""


def ago(days: float) -> datetime:
    return NOW - days * DAY


def tool(at: datetime, run: str = "s1", kind: str = "read", **more: Any) -> Event:
    attrs = {"gen_ai.tool.name": "Read", "vigil.tool.kind": kind}
    return make_event(attrs=attrs, at=at, record=at.isoformat(), run=run, session=run, **more)


def usage(at: datetime, tokens: int, run: str = "s1") -> Event:
    attrs = {"gen_ai.usage.input_tokens": tokens, "gen_ai.usage.output_tokens": 1}
    name = "usage.recorded"
    return make_event(name=name, attrs=attrs, at=at, record=at.isoformat(), run=run, session=run)


def ended(at: datetime, run: str = "s1") -> Event:
    return make_event(name="session.ended", at=at, record=at.isoformat(), run=run, session=run)


def left(conn: sqlite3.Connection, run: str = "s1") -> list[tuple[str, datetime]]:
    rows = conn.execute(
        "SELECT name, observed_at FROM events WHERE run = ? ORDER BY observed_at, seq", (run,)
    )
    return [(row[0], datetime.fromisoformat(row[1])) for row in rows]


def rollup(conn: sqlite3.Connection, run: str = "s1") -> dict[str, Any] | None:
    """The totals of a run's rollup, without what only `fold` keeps for itself."""
    row = conn.execute("SELECT * FROM rollups WHERE run = ?", (run,)).fetchone()
    if row is None:
        return None
    data = dict(row)
    del data["folded_to"], data["folded"]
    return data | {"tools": json.loads(row["tools"]), "states": json.loads(row["states"])}


def rolled(conn: sqlite3.Connection, run: str = "s1") -> dict[str, Any]:
    found = rollup(conn, run)
    assert found is not None
    return found


def sweep_hub(conn: sqlite3.Connection, now: datetime = NOW) -> int:
    return sum(sweep(conn, ON_HUB, now))


def sweep_collector(conn: sqlite3.Connection, now: datetime = NOW, *, sends: bool = True) -> int:
    return sum(sweep(conn, COLLECTOR, now, sends=sends))


# Rollups.


def test_a_run_gets_a_rollup_when_it_ends(fleet_db: sqlite3.Connection) -> None:
    waits = state_event("s1", T0 + 3 * MINUTE, "requires_action", waiting_on="question")
    handoff = make_event(
        name="handoff.changed", attrs={"vigil.handoff.state": "taken"}, at=T0 + 4 * MINUTE
    )
    events = [
        state_event("s1", T0, "running"),
        tool(T0 + MINUTE),
        tool(T0 + 2 * MINUTE, kind="execute"),
        usage(T0 + 2 * MINUTE, 7),
        waits,
        handoff,
        usage(T0 + 4 * MINUTE, 5),
    ]
    append(fleet_db, events)
    assert rollup(fleet_db) is None
    append(fleet_db, [ended(T0 + 5 * MINUTE)])
    assert rolled(fleet_db) == {
        "machine": "desk",
        "run": "s1",
        "harness": "claude-code",
        "model": None,
        "started_at": db.to_db(T0),
        "ended_at": db.to_db(T0 + 5 * MINUTE),
        "tools": {"read": 1, "execute": 1},
        "input_tokens": 12,
        "output_tokens": 2,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "handoff": "taken",
        "states": {"running": 180.0, "requires_action": 120.0},
        "guessed": 0,
        "handoff_kind": None,
        "handoff_result": None,
        "denied": 0,
    }


def test_a_late_event_of_an_ended_run_is_added(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [state_event("s1", T0, "running"), ended(T0 + 5 * MINUTE)])
    append(fleet_db, [tool(T0 + MINUTE)])
    assert rolled(fleet_db)["tools"] == {"read": 1}


def test_a_reopened_run_gets_a_new_rollup_when_it_ends_again(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [state_event("s1", T0, "running"), tool(T0), ended(T0 + 5 * MINUTE)])
    first = rolled(fleet_db)
    append(fleet_db, [tool(T0 + 60 * MINUTE)])
    assert rolled(fleet_db) == first  # it has no newer end to tell of
    append(fleet_db, [ended(T0 + 61 * MINUTE)])
    again = rolled(fleet_db)
    assert again["ended_at"] == db.to_db(T0 + 61 * MINUTE) and again["tools"] == {"read": 2}
    assert again["states"] == {"running": 360.0}  # not the hour between


def test_the_first_pass_writes_the_rollups_of_runs_that_ended_before(
    fleet_db: sqlite3.Connection,
) -> None:
    append(fleet_db, [tool(ago(40)), ended(ago(39)), tool(ago(2), "s2"), ended(ago(1), "s2")])
    append(fleet_db, [tool(ago(40), "open"), tool(ago(2), "open")])
    before = rolled(fleet_db)
    with fleet_db:
        fleet_db.execute("DELETE FROM rollups")
    sweep_hub(fleet_db)
    assert rolled(fleet_db) == before and rolled(fleet_db, "s2")["tools"] == {"read": 1}
    assert rollup(fleet_db, "open") is None


def test_counts_that_no_integer_holds_do_not_stop_the_store(fleet_db: sqlite3.Connection) -> None:
    events = [usage(T0 + n * MINUTE, 2**53) for n in range(1100)]
    append(fleet_db, [*events, ended(T0 + 2 * DAY)])
    assert rolled(fleet_db)["input_tokens"] == 2**63 - 1


# What a hub deletes.


def test_a_hub_deletes_detail_after_30_days_and_only_with_a_rollup(
    fleet_db: sqlite3.Connection,
) -> None:
    for run in ("s1", "open"):
        old = [state_event(run, ago(31.2), "running"), tool(ago(31.1), run), tool(ago(31), run)]
        append(fleet_db, [*old, usage(ago(29), 3, run)])
    append(fleet_db, [ended(ago(28.9)), tool(ago(1), "open")])
    before = rolled(fleet_db)
    assert sweep_hub(fleet_db) == 1
    # The run went on past the cutoff: its state there, and its last event before it, stay.
    assert left(fleet_db) == [
        ("session.state_changed", ago(31.2)),
        ("tool.started", ago(31)),
        ("usage.recorded", ago(29)),
        ("session.ended", ago(28.9)),
    ]
    assert len(left(fleet_db, "open")) == 5
    assert sweep_hub(fleet_db) == 0
    assert sweep_hub(fleet_db, NOW + 2 * DAY) == 3
    assert left(fleet_db) == [("session.ended", ago(28.9))]
    assert rolled(fleet_db) == before


def test_an_event_goes_only_after_its_rollup_is_committed(tmp_path: Path) -> None:
    """Seen from another connection after every transaction, as a stop there would leave it."""
    path = tmp_path / "fleet.db"
    with contextlib.closing(open_store(path)) as conn, contextlib.closing(open_store(path)) as seen:
        append(conn, [tool(ago(40) + n * MINUTE) for n in range(3 * BATCH)])
        append(conn, [ended(ago(35))])
        before = rolled(conn)
        with conn:
            conn.execute("DELETE FROM rollups")
        counts = []
        for deleted in sweep(conn, ON_HUB, NOW):
            assert not conn.in_transaction  # the write lock is free between two
            counts.append(deleted)
            if len(left(seen)) <= 3 * BATCH:
                assert rolled(seen) == before
                seen.execute("BEGIN")
                refresh(seen, "desk", "s1")  # as a late event would cause
                assert rolled(seen) == before
                seen.rollback()
        assert sum(counts) == 3 * BATCH and max(counts) == BATCH
        assert left(seen) == [("session.ended", ago(35))]


def test_a_run_that_goes_on_after_its_detail_expired_keeps_its_totals(
    fleet_db: sqlite3.Connection,
) -> None:
    append(fleet_db, [state_event("s1", ago(40), "running"), usage(ago(40), 5), ended(ago(39))])
    assert sweep_hub(fleet_db) == 2
    append(fleet_db, [usage(ago(1), 7)])
    assert sweep_hub(fleet_db) == 0
    append(fleet_db, [ended(ago(0.5))])
    again = rolled(fleet_db)
    assert again["input_tokens"] == 12 and again["started_at"] == db.to_db(ago(40))
    assert again["states"] == {"running": 1.5 * 86400}


def test_an_event_that_reopens_a_run_during_a_pass_stays(fleet_db: sqlite3.Connection) -> None:
    """It is old enough to go, and it arrives after the fold, which knew nothing of it."""
    append(fleet_db, [tool(ago(40)), ended(ago(39))])
    late = tool(ago(35))
    deleted = 0
    for count in sweep(fleet_db, ON_HUB, NOW):
        deleted += count
        folded = fleet_db.execute("SELECT folded_to FROM rollups").fetchone()[0]
        if folded is not None and deleted == 0:
            append(fleet_db, [late])
    assert deleted == 1
    assert left(fleet_db) == [("session.ended", ago(39)), ("tool.started", ago(35))]
    append(fleet_db, [ended(ago(34))])
    assert rolled(fleet_db)["tools"] == {"read": 2}


def test_an_event_that_first_arrives_after_the_fold_is_not_counted(
    fleet_db: sqlite3.Connection,
) -> None:
    """A limit: nothing tells it from one that was counted, deleted, and sent again."""
    append(fleet_db, [tool(ago(40)), ended(ago(39))], received_at=NOW)
    sweep_hub(fleet_db)
    before = rolled(fleet_db)
    append(fleet_db, [tool(ago(39.5), kind="edit")], received_at=NOW)
    assert len(left(fleet_db)) == 2 and rolled(fleet_db) == before
    assert sweep_hub(fleet_db) == 1
    assert left(fleet_db) == [("session.ended", ago(39))] and rolled(fleet_db) == before


def test_an_event_that_comes_back_is_not_counted_twice(fleet_db: sqlite3.Connection) -> None:
    events = [state_event("s1", ago(40), "running"), tool(ago(40)), usage(ago(39.5), 5)]
    append(fleet_db, [*events, ended(ago(39))], received_at=NOW)
    before = rolled(fleet_db)
    assert sweep_hub(fleet_db) == 3
    assert append(fleet_db, events, received_at=NOW) == 3  # a machine that read its files again
    assert rolled(fleet_db) == before
    assert sweep_hub(fleet_db) == 3
    assert rolled(fleet_db) == before


def test_an_event_from_far_ahead_neither_ends_nor_holds_up_anything(
    fleet_db: sqlite3.Connection,
) -> None:
    received = ago(40)
    append(fleet_db, [tool(ago(41)), ended(ago(40.5))], received_at=received)
    before = rolled(fleet_db)
    append(fleet_db, [tool(ago(35)), tool(NOW + 300 * DAY)], received_at=received)
    assert rolled(fleet_db) == before
    assert sweep_hub(fleet_db) == 2  # as is the one whose own time has now come and gone
    assert left(fleet_db) == [("session.ended", ago(40.5)), ("tool.started", NOW + 300 * DAY)]
    assert rolled(fleet_db) == before


def random_history(rng: random.Random, days: int) -> list[Event]:
    """Runs with states, tools, and gaps, over `days` days, in order of time."""
    events: list[Event] = []
    for number in range(12):
        run = f"s{number}"
        at = T0 + rng.random() * (days - 30) * DAY
        for _ in range(rng.randrange(1, 4)):
            for _ in range(rng.randrange(1, 30)):
                at += rng.random() ** 4 * 3 * DAY
                state = rng.choice(["running", "idle", "requires_action"])
                source = rng.choice(["registry", "inferred"])
                events.append(
                    rng.choice(
                        [
                            tool(at, run, rng.choice(["read", "edit"])),
                            usage(at, rng.randrange(99), run),
                            state_event(run, at, state, source=source),
                        ]
                    )
                )
            at += rng.random() * DAY
            events.append(ended(at, run))
            at += rng.random() ** 3 * 20 * DAY
    return sorted(events, key=lambda event: event.observed_at)


@pytest.mark.parametrize("seed", range(8))
def test_daily_retention_changes_no_total_and_no_recent_lane(tmp_path: Path, seed: int) -> None:
    history = random_history(random.Random(seed), 120)
    with (
        contextlib.closing(open_store(tmp_path / "swept.db")) as swept,
        contextlib.closing(open_store(tmp_path / "whole.db")) as whole,
    ):
        deleted = 0
        for day in range(200):
            now = T0 + (day + 1) * DAY
            new = [event for event in history if now - DAY < event.observed_at <= now]
            append(swept, new)
            append(whole, new)
            deleted += sweep_hub(swept, now)
            for age in (0, 14, 29):
                window = (now - (age + 1) * DAY, now - age * DAY)
                assert drawn(swept, *window) == drawn(whole, *window)
        assert deleted > 50
        for number in range(12):
            ours, theirs = rolled(swept, f"s{number}"), rolled(whole, f"s{number}")
            assert ours.pop("states") == pytest.approx(theirs.pop("states"), abs=0.1)
            assert ours == theirs


# What a collector deletes.


def expired_run(conn: sqlite3.Connection) -> list[Event]:
    """Four events of an ended run, all older than 45 days, numbered from 1."""
    events = [tool(ago(60)), usage(ago(59), 5), tool(ago(58)), ended(ago(57))]
    append(conn, events)
    return events


def test_an_event_the_hub_has_not_acknowledged_survives(fleet_db: sqlite3.Connection) -> None:
    expired_run(fleet_db)
    assert sweep_collector(fleet_db) == 0
    set_cursor(fleet_db, HUB, epoch(fleet_db), 2)
    assert sweep_collector(fleet_db) == 2
    assert [name for name, _ in left(fleet_db)] == ["tool.started", "session.ended"]
    before = rolled(fleet_db)
    set_cursor(fleet_db, HUB, epoch(fleet_db), 0)  # the hub was put back
    assert sweep_collector(fleet_db) == 0
    set_cursor(fleet_db, HUB, epoch(fleet_db), 4)
    assert sweep_collector(fleet_db) == 1
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 4
    assert rolled(fleet_db) == before


def test_the_cursor_of_another_store_acknowledges_nothing(fleet_db: sqlite3.Connection) -> None:
    expired_run(fleet_db)
    set_cursor(fleet_db, HUB, "f" * 16, 99)
    assert sweep_collector(fleet_db) == 0


def test_a_machine_with_no_hub_deletes_by_age(fleet_db: sqlite3.Connection) -> None:
    expired_run(fleet_db)
    append(fleet_db, [tool(ago(44), "s2"), ended(ago(43), "s2")])
    assert sweep_collector(fleet_db, sends=False) == 3
    assert len(left(fleet_db, "s2")) == 2


def test_a_hub_taken_out_of_the_config_still_counts(fleet_db: sqlite3.Connection) -> None:
    expired_run(fleet_db)
    set_cursor(fleet_db, HUB, epoch(fleet_db), 1)
    assert sweep_collector(fleet_db, sends=False) == 1


def test_a_collector_keeps_ends_hand_offs_and_the_audit_log(fleet_db: sqlite3.Connection) -> None:
    names = ["agent.started", "session.started", "handoff.changed", "audit.recorded"]
    goes = ["turn.finished", "context.compacted", "permission.requested", "adapter.drift"]
    append(fleet_db, [make_event(name=name, at=ago(60)) for name in names + goes])
    append(fleet_db, [ended(ago(59))])
    assert sweep_collector(fleet_db, sends=False) == len(goes)
    assert [name for name, _ in left(fleet_db)] == [*names, "session.ended"]


def test_a_seq_is_never_used_again(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [ended(ago(50)), tool(ago(60)), tool(ago(59))])  # the newest numbers go
    assert sweep_collector(fleet_db, sends=False) == 2
    assert fleet_db.execute("SELECT max(seq) FROM events").fetchone()[0] == 1
    assert last_seq(fleet_db) == 3
    append(fleet_db, [tool(ago(1))])
    assert fleet_db.execute("SELECT max(seq) FROM events").fetchone()[0] == 4


def test_a_session_whose_states_expired_can_still_end(fleet_db: sqlite3.Connection) -> None:
    """The collector ends an idle session only when it was once seen running."""
    append(fleet_db, [state_event("s1", ago(60), "idle"), ended(ago(59))])
    assert sweep_collector(fleet_db, sends=False) == 1
    append(fleet_db, [tool(ago(1))])
    assert [run.run for run in idle_sessions(fleet_db, "desk", "claude-code")] == ["s1"]


# Runs that never got an end.


def guessed_idle(at: datetime, run: str = "s1") -> Event:
    """What the collector says of a session it never saw running, once all its files are read."""
    return state_event(run, at, "idle", source="inferred")


def agent(at: datetime, run: str = "a1", session: str = "s1") -> Event:
    attrs = {"gen_ai.tool.name": "Read", "vigil.tool.kind": "edit"}
    record = at.isoformat()
    return make_event(
        attrs=attrs, at=at, record=record, run=run, session=session, parent_run=session
    )


def quiet_session(conn: sqlite3.Connection, **more: Any) -> None:
    """A session that vigil never saw running, and one agent of it, both last heard from 60 days
    ago, as a collector stores them."""
    events = [
        tool(ago(61)),
        usage(ago(60.5), 5),
        agent(ago(60.4)),
        agent(ago(60.3)),
        usage(ago(60), 7),
    ]
    append(conn, [*events, guessed_idle(ago(60))], **more)


NONE_RUNNING: retention.Listed = {"claude-code": set()}


def sweep_listed(
    conn: sqlite3.Connection, listed: retention.Listed | None = NONE_RUNNING, now: datetime = NOW
) -> int:
    return sum(sweep(conn, COLLECTOR, now, listed=listed))


def stored(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in conn.execute("SELECT * FROM events ORDER BY seq")]


def drawn(conn: sqlite3.Connection, start: datetime, end: datetime) -> Layout:
    runs = store.runs_between(conn, start, end)
    return layout(
        runs,
        store.state_changes(conn, runs, start, end),
        store.gaps(conn, runs, start, end),
        folded_rollups(conn, [(run.machine, run.run) for run in runs]),
        start=start,
        end=end,
    )


@pytest.mark.parametrize("policy", [ON_HUB, COLLECTOR])
def test_a_run_with_no_end_expires_with_a_guessed_rollup(
    fleet_db: sqlite3.Connection, policy: retention.Policy
) -> None:
    quiet_session(fleet_db, received_at=ago(50) if policy is ON_HUB else None)
    rows = [tuple(row) for row in fleet_db.execute("SELECT * FROM runs")]
    seq = last_seq(fleet_db)
    assert sum(sweep(fleet_db, policy, NOW, listed=NONE_RUNNING)) == 3
    # What is as new as the guess stays: something else of that very time could still come.
    assert left(fleet_db) == [("usage.recorded", ago(60)), ("session.state_changed", ago(60))]
    assert left(fleet_db, "a1") == [("tool.started", ago(60.3))]
    main, child = rolled(fleet_db), rolled(fleet_db, "a1")
    assert (main["guessed"], main["ended_at"]) == (1, db.to_db(ago(60)))
    assert (main["tools"], main["input_tokens"]) == ({"read": 1}, 12)
    assert main["states"] == {"running": 86400.0}
    assert (child["guessed"], child["ended_at"]) == (1, db.to_db(ago(60.3)))
    assert child["tools"] == {"edit": 2}
    # No end is recorded, and the runs are as they were.
    assert [tuple(row) for row in fleet_db.execute("SELECT * FROM runs")] == rows
    assert last_seq(fleet_db) == seq
    # The next pass has nothing to do, and writes nothing.
    assert list(sweep(fleet_db, policy, NOW + DAY, listed=NONE_RUNNING)) == [0]


REFUSED: list[tuple[str, retention.Listed | None, list[Event]]] = [
    ("listed now", {"claude-code": {"s1"}}, []),
    ("the registry could not be read", None, []),
    ("another harness's registry was read", {"other": set()}, []),
    ("once listed: the collector ends it", NONE_RUNNING, [state_event("s1", ago(60.2), "idle")]),
    ("last seen running", NONE_RUNNING, [state_event("s1", ago(59), "running")]),
    ("the session has a recent event", NONE_RUNNING, [tool(ago(44))]),
    ("its agent has a recent event", NONE_RUNNING, [agent(ago(44))]),
    ("another agent has a recent event", NONE_RUNNING, [agent(ago(44), "a2")]),
]


@pytest.mark.parametrize(
    ("listed", "more"), [case[1:] for case in REFUSED], ids=[c[0] for c in REFUSED]
)
def test_a_session_that_may_go_on_keeps_everything(
    fleet_db: sqlite3.Connection, listed: retention.Listed | None, more: list[Event]
) -> None:
    """So do its agents, however long they have been quiet."""
    quiet_session(fleet_db)
    append(fleet_db, more)
    before = stored(fleet_db)
    assert sweep_listed(fleet_db, listed) == 0
    assert stored(fleet_db) == before
    assert rollup(fleet_db) is None and rollup(fleet_db, "a1") is None


def test_a_collector_that_has_not_read_every_file_deletes_nothing(
    fleet_db: sqlite3.Connection,
) -> None:
    """It says that a session is idle only then. The first pass comes while it still reads."""
    append(fleet_db, [tool(ago(61)), tool(ago(60)), agent(ago(60))])
    assert sweep_listed(fleet_db) == 0 and rollup(fleet_db) is None
    append(fleet_db, [tool(ago(59)), guessed_idle(ago(59))])
    assert sweep_listed(fleet_db) == 2
    assert rolled(fleet_db)["tools"] == {"read": 3}


def test_an_agent_whose_session_is_not_stored_expires(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [agent(ago(60)), agent(ago(59))])
    assert sweep_listed(fleet_db, {"claude-code": {"s1"}}) == 0
    assert sweep_listed(fleet_db) == 1


def test_a_guess_deletes_no_event_the_hub_has_not_acknowledged(
    fleet_db: sqlite3.Connection,
) -> None:
    quiet_session(fleet_db)

    def pass_of_a_sender() -> int:
        return sum(sweep(fleet_db, COLLECTOR, NOW, sends=True, listed=NONE_RUNNING))

    assert pass_of_a_sender() == 0
    set_cursor(fleet_db, HUB, epoch(fleet_db), 1)
    assert pass_of_a_sender() == 1
    before = rolled(fleet_db)
    set_cursor(fleet_db, HUB, epoch(fleet_db), 0)  # the hub was put back
    assert pass_of_a_sender() == 0
    set_cursor(fleet_db, HUB, epoch(fleet_db), 6)
    assert pass_of_a_sender() == 2
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 6
    assert rolled(fleet_db) == before


def test_a_hub_waits_until_a_run_is_no_longer_being_sent(fleet_db: sqlite3.Connection) -> None:
    """A machine sends its old events again in many batches, and a pass can come between two."""
    append(fleet_db, [tool(ago(61)), tool(ago(60))], received_at=NOW - MINUTE)
    assert sweep_hub(fleet_db) == 0 and rollup(fleet_db) is None
    append(fleet_db, [usage(ago(60), 5), tool(ago(59))], received_at=NOW)
    assert sweep_hub(fleet_db, NOW + DAY) == 0
    assert sweep_hub(fleet_db, NOW + DAY + MINUTE) == 3
    assert rolled(fleet_db)["tools"] == {"read": 3} and rolled(fleet_db)["input_tokens"] == 5


def test_the_runs_of_a_silent_machine_are_drawn_as_before(fleet_db: sqlite3.Connection) -> None:
    """Its silence does not end them: one that waits for a person still does."""
    waits = state_event("s1", ago(40), "requires_action", waiting_on="question")
    events = [state_event("s1", ago(42), "running"), tool(ago(41)), waits, tool(ago(39))]
    append(fleet_db, [*events, agent(ago(39.5)), agent(ago(39.4))], received_at=ago(39))
    window = (NOW - DAY, NOW)
    before = drawn(fleet_db, *window)
    assert before.lanes[0].segments[0].state == "requires_action"
    assert sweep_hub(fleet_db) == 3
    assert drawn(fleet_db, *window) == before
    assert [name for name, _ in left(fleet_db)] == ["session.state_changed", "tool.started"]


def test_a_later_event_goes_on_with_a_run_whose_end_was_guessed(
    fleet_db: sqlite3.Connection,
) -> None:
    quiet_session(fleet_db)
    assert sweep_listed(fleet_db) == 3
    guess = rolled(fleet_db)
    append(fleet_db, [tool(ago(60), kind="edit"), usage(ago(50), 1)])
    assert rolled(fleet_db) == guess  # it has no newer end to tell of
    # Quiet again: a new guess. Nothing is counted twice, nor left out: not the event that arrived
    # late with the very time of the first guess.
    assert sweep_listed(fleet_db) == 2
    again = rolled(fleet_db)
    assert (again["guessed"], again["ended_at"]) == (1, db.to_db(ago(50)))
    assert again["input_tokens"] == 13 and again["tools"] == {"read": 1, "edit": 1}
    assert again["states"] == {"running": 86400.0, "idle": 10 * 86400.0}
    # It is seen running, and then ends.
    append(fleet_db, [state_event("s1", ago(2), "running"), tool(ago(1.5)), ended(ago(1))])
    final = rolled(fleet_db)
    assert (final["guessed"], final["ended_at"]) == (0, db.to_db(ago(1)))
    assert final["input_tokens"] == 13 and final["tools"] == {"read": 2, "edit": 1}
    assert final["states"] == {"running": 2 * 86400.0, "idle": 58 * 86400.0}
    assert sweep_listed(fleet_db) == 0  # what the last guess left is drawn at the cutoff
    assert sweep_listed(fleet_db, now=NOW + 60 * DAY) == 4
    assert left(fleet_db) == [("session.ended", ago(1))] and rolled(fleet_db) == final


def test_a_run_that_goes_on_during_a_pass_keeps_the_rest(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [tool(ago(60) + n * MINUTE) for n in range(2 * BATCH)])
    append(fleet_db, [guessed_idle(ago(60) + 2 * BATCH * MINUTE)])
    deleted = 0
    for count in sweep(fleet_db, COLLECTOR, NOW, listed=NONE_RUNNING):
        if count:
            append(fleet_db, [tool(ago(1))])
        deleted += count
    assert deleted == BATCH and len(left(fleet_db)) == BATCH + 2
    append(fleet_db, [ended(ago(0.5))])
    assert rolled(fleet_db)["tools"] == {"read": 2 * BATCH + 1}


@pytest.mark.parametrize("seed", range(8))
def test_a_wrong_guess_changes_no_total_and_no_recent_lane(tmp_path: Path, seed: int) -> None:
    """Runs of which most ends are never told, and that go on after weeks or months."""
    rng = random.Random(seed)
    events: list[Event] = []
    for run in (f"s{number}" for number in range(8)):
        at = T0 + rng.random() * 60 * DAY
        # The time before a first state is "unknown", which no guess from before it can know.
        events.append(state_event(run, at, "running"))
        for _ in range(4):
            for _ in range(rng.randrange(1, 12)):
                at += rng.random() ** 4 * 3 * DAY
                state = state_event(run, at, rng.choice(["running", "idle", "requires_action"]))
                same = usage(at, rng.randrange(99), run)
                events += rng.choice([[tool(at, run)], [same, tool(at, run)], [state]])
            is_told = rng.random() < 0.3
            if is_told:
                events.append(ended(at + MINUTE, run))
            at += rng.random() * 80 * DAY + 2 * MINUTE
            if is_told:  # a session that comes back is seen in the registry
                events.append(state_event(run, at, "running"))
        events += [tool(at, run), ended(at + DAY, run)]
    guesses = 0
    with (
        contextlib.closing(open_store(tmp_path / "swept.db")) as swept,
        contextlib.closing(open_store(tmp_path / "whole.db")) as whole,
    ):
        for day in range(0, 450, 3):
            now = T0 + (day + 3) * DAY
            new = [event for event in events if now - 3 * DAY < event.observed_at <= now]
            append(swept, new)
            append(whole, new)
            sweep_hub(swept, now)
            guesses += swept.execute("SELECT total(guessed) FROM rollups").fetchone()[0] > 0
            for age in (0, 14, 29):
                window = (now - (age + 1) * DAY, now - age * DAY)
                assert drawn(swept, *window) == drawn(whole, *window)
        assert guesses > 20
        assert swept.execute("SELECT count(*) FROM events").fetchone()[0] < len(events) / 2
        for number in range(8):
            ours, theirs = rolled(swept, f"s{number}"), rolled(whole, f"s{number}")
            assert ours.pop("states") == pytest.approx(theirs.pop("states"), abs=0.1)
            assert ours == theirs and ours["guessed"] == 0


def test_a_guess_that_an_older_vigil_left_on_an_ended_run_goes(
    fleet_db: sqlite3.Connection,
) -> None:
    """It writes the rollup of the end, and does not know the column."""
    append(fleet_db, [tool(ago(2)), ended(ago(1))])
    with fleet_db:
        fleet_db.execute("UPDATE rollups SET guessed = 1")
    sweep_hub(fleet_db)
    assert rolled(fleet_db)["guessed"] == 0


def test_a_collector_asks_the_registry(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`service.start` hands it the harness, and a registry that cannot be read is not an empty
    one."""
    path = tmp_path / "expiry.db"
    harness = claude_code(claude_home)
    (claude_home / "projects").mkdir(exist_ok=True)

    def one_pass() -> int:
        """How many events are left of six."""
        with contextlib.closing(open_store(path)) as conn:
            retention._pass(
                lambda: open_store(path),
                COLLECTOR,
                NOW,
                threading.Event(),
                sends=False,
                harnesses=[harness],
            )
            return len(stored(conn))

    with contextlib.closing(open_store(path)) as conn:
        quiet_session(conn)
    registry = write_registry(claude_home, "s1", "idle", ago(60))
    assert one_pass() == 6
    registry.unlink()

    def fails(*_: object, **__: object) -> None:
        raise PermissionError("placeholder")

    for answer in (lambda *_, **__: None, fails):
        with monkeypatch.context() as patched:
            patched.setattr(live, "read_registry", answer)
            assert one_pass() == 6
    (claude_home / "projects").rename(claude_home / "elsewhere")  # as a drive that is not there
    assert one_pass() == 6
    (claude_home / "elsewhere").rename(claude_home / "projects")
    assert one_pass() == 3


@pytest.mark.parametrize("tells", ["no", "unknown"])
def test_a_harness_that_does_not_tell_what_runs_has_no_registry(
    claude_home: Path, monkeypatch: pytest.MonkeyPatch, tells: Any
) -> None:
    """Its empty answer would say that nothing runs."""
    harness = claude_code(claude_home)
    (claude_home / "projects").mkdir(exist_ok=True)
    assert retention._listed([harness]).keys() == {"claude-code"}
    capabilities = dataclasses.replace(harness.capabilities, live=tells)
    monkeypatch.setattr(type(harness), "capabilities", capabilities)
    assert retention._listed([harness]) == {}


def test_the_service_gives_retention_every_harness(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runs of one that is left out, and that never got an end, would keep their events."""
    given: list[object] = []

    async def record(*_: object, harnesses: Sequence[object] = (), **__: object) -> None:
        given.extend(harnesses)

    async def main() -> None:
        feed = FleetFeed()
        tasks = service.start(
            lambda: open_store(tmp_path / "f"),
            harness,
            "desk",
            feed,
            asyncio.Event(),
            None,
            others=[service.Observed(other, asyncio.Event(), deque())],
        )
        await tasks.retaining
        await service.stop(feed, tasks)

    harness = claude_code(claude_home)
    other = antigravity(tmp_path / "not-there")
    monkeypatch.setattr(retention, "run", record)
    asyncio.run(main())
    assert given == [harness, other]


# The outbox after retention.


def hub_db(hub_env: HubEnv) -> Path:
    return hub_env.data_dir / "fleet.db"


def send_all(sender: EventSender, conn: sqlite3.Connection) -> None:
    for _ in range(50):
        if get_cursor(conn, HUB, epoch(conn)) == last_seq(conn):
            return
        sender.step(conn)
        assert sender.last_error is None
    raise AssertionError("the events do not all arrive")


def test_a_hub_put_back_after_retention_is_sent_the_rest_once(
    fleet_db: sqlite3.Connection,
    sender_to_hub: EventSender,
    hub_env: HubEnv,
    hub_transport: HubRelay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The app starts a pass of its own when it is put back. It would delete the event of "s1", as it
    # should, before or after the count below. Here the passes are made by hand, at `NOW`.
    monkeypatch.setattr(retention, "_pass", lambda *_, **__: None)
    append(fleet_db, [tool(ago(70)), ended(ago(69))])
    send_all(sender_to_hub, fleet_db)
    copy = hub_env.data_dir / "copy.db"
    with contextlib.closing(sqlite3.connect(hub_db(hub_env))) as hub:
        hub.execute("VACUUM INTO ?", (str(copy),))
    old = [tool(ago(60), "s2"), usage(ago(59), 5, "s2"), ended(ago(58), "s2")]
    recent = [tool(ago(2), "s3"), ended(ago(1), "s3")]
    append(fleet_db, old + recent)
    send_all(sender_to_hub, fleet_db)
    with contextlib.closing(open_store(hub_db(hub_env))) as hub:
        assert sweep_hub(hub) == 3
        kept = rolled(hub, "s3")
    assert sweep_collector(fleet_db) == 3  # numbers 1, 3, and 4 are gone

    hub_transport.close_hub()
    for path in hub_env.data_dir.glob("fleet.db*"):
        path.unlink()
    copy.rename(hub_db(hub_env))
    hub_transport.restart(create_app(load_config(hub_env.config_path)))
    append(fleet_db, [tool(ago(0.5), "s4")])
    sender_to_hub.step(fleet_db)
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 2
    send_all(sender_to_hub, fleet_db)
    with contextlib.closing(open_store(hub_db(hub_env))) as hub:
        assert hub.execute("SELECT count(*), count(DISTINCT id) FROM events").fetchone()[:] == (
            6,
            6,
        )
        assert get_cursor(hub, "desk", epoch(fleet_db)) == 8
        assert rolled(hub, "s3") == kept
        assert rolled(hub)["tools"] == {"read": 1}
        assert sweep_hub(hub) == 1  # that event, and nothing that was just sent
        assert rolled(hub, "s3") == kept and rolled(hub)["tools"] == {"read": 1}


def test_a_new_hub_is_sent_what_is_left(
    fleet_db: sqlite3.Connection, sender_to_hub: EventSender, hub_env: HubEnv
) -> None:
    """The numbers begin after a hole, and have others."""
    expired_run(fleet_db)
    append(fleet_db, [tool(ago(2), "s2")])
    set_cursor(fleet_db, HUB, epoch(fleet_db), 5)
    sweep_collector(fleet_db)
    set_cursor(fleet_db, HUB, epoch(fleet_db), 0)
    send_all(sender_to_hub, fleet_db)
    with contextlib.closing(open_store(hub_db(hub_env))) as hub:
        assert [name for name, _ in left(hub)] == ["session.ended"]
        assert len(left(hub, "s2")) == 1


def test_ingest_tells_a_hole_from_a_gap(fleet_db: sqlite3.Connection) -> None:
    def take(first: int, after: int, last: int) -> int:
        events = [tool(T0 + first * MINUTE)]
        return ingest(
            fleet_db, "desk", "e1", first, events, received_at=NOW, after=after, last=last
        )

    assert take(9, 0, 12) == 12
    assert take(20, 15, 20) == 12  # 13 to 15 were sent, and are not here
    assert take(2, 1, 3) == 12  # a repeat moves nothing back
    assert take(20, 12, 20) == 20


@pytest.mark.parametrize(
    "extra",
    [{"after": -1}, {"after": 1}, {"after": True}, {"last_seq": 0}, {"last_seq": 2**63}],
)
def test_a_batch_whose_numbers_make_no_sense(
    hub_client_for: ClientFor, extra: dict[str, int]
) -> None:
    answer = hub_client_for(PUSH_DESK).post("/ingest/desk/events", json=batch() | extra)
    assert answer.status_code == 422 and next(iter(extra)) in answer.json()["reason"]


# The budget of a machine.


def test_the_size_of_each_machine_follows_its_events(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [tool(ago(40)), ended(ago(39)), tool(ago(1), machine="laptop")])
    one = event_bytes(fleet_db, "laptop")
    assert 300 < one < 800 and event_bytes(fleet_db, "nobody") == 0
    before = event_bytes(fleet_db, "desk")
    append(fleet_db, [tool(ago(40))])  # a repeat
    assert event_bytes(fleet_db, "desk") == before
    sweep_hub(fleet_db)
    assert 0 < event_bytes(fleet_db, "desk") < before
    assert event_bytes(fleet_db, "laptop") == one


def test_a_machine_over_its_budget_is_refused_and_loses_nothing(
    fleet_db: sqlite3.Connection,
    hub_env: HubEnv,
    hub_transport: HubRelay,
    sender_to_hub: EventSender,
    hub_client_for: ClientFor,
) -> None:
    append(fleet_db, [tool(ago(2))])
    send_all(sender_to_hub, fleet_db)
    with contextlib.closing(open_store(hub_db(hub_env))) as hub, hub:
        hub.execute("UPDATE event_sizes SET bytes = 100000000 WHERE machine = 'desk'")
    append(fleet_db, [tool(ago(1))])
    assert sender_to_hub.step(fleet_db) == BACKOFF_START
    assert sender_to_hub.last_error == HUB_FULL
    assert get_cursor(fleet_db, HUB, epoch(fleet_db)) == 1 and len(left(fleet_db)) == 2
    client = hub_client_for(PUSH_DESK)
    answer = client.post("/ingest/desk/events", json=batch())
    assert answer.status_code == 507
    assert answer.json() == {
        "ok": False,
        "reason": "the events stored for 'desk' are at the limit of 100 MB",
    }
    # It may still ask how far the hub is, and the other machines are not held up.
    assert client.post("/ingest/desk/events", json=batch(count=0)).status_code == 200
    with contextlib.closing(open_store(hub_db(hub_env))) as hub:
        assert len(left(hub)) == 1
        with hub:
            hub.execute("UPDATE event_sizes SET bytes = 99999999 WHERE machine = 'desk'")
    send_all(sender_to_hub, fleet_db)


def test_the_sender_names_a_full_hub(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, [tool(T0)])
    sender = EventSender(pusher_answering(507))
    assert [sender.step(fleet_db), sender.step(fleet_db)] == [BACKOFF_START, 2 * BACKOFF_START]
    assert sender.last_error == HUB_FULL


def test_only_the_newest_cursors_of_a_machine_are_kept(fleet_db: sqlite3.Connection) -> None:
    set_cursor(fleet_db, "laptop", "old", 5, at=ago(99))
    for number in range(MAX_CURSORS + 3):
        events = [tool(T0 + number * MINUTE)]
        ingest(fleet_db, "desk", f"e{number}", 1, events, received_at=T0 + number * MINUTE)
    kept = {row[0] for row in fleet_db.execute("SELECT epoch FROM cursors WHERE machine = 'desk'")}
    assert kept == {f"e{number}" for number in range(3, MAX_CURSORS + 3)}
    assert get_cursor(fleet_db, "laptop", "old") == 5


def test_a_pass_removes_cursors_left_from_before_the_limit(fleet_db: sqlite3.Connection) -> None:
    with fleet_db:
        for number in range(20):
            row = ("desk", f"e{number}", 1, db.to_db(T0 + number * MINUTE))
            fleet_db.execute("INSERT INTO cursors VALUES (?, ?, ?, ?)", row)
    sweep_hub(fleet_db)
    kept = {row[0] for row in fleet_db.execute("SELECT epoch FROM cursors")}
    assert kept == {f"e{number}" for number in range(12, 20)}


# The migration.


def test_a_store_at_0001_and_0004_gains_0002(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "fleet.db"
    every = db.migrations("vigil.fleet")
    assert {1, 2, 4} <= {version for version, _, _ in every}
    monkeypatch.setattr(db, "migrations", lambda _: [one for one in every if one[0] in (1, 4)])
    with contextlib.closing(open_store(path)) as conn, conn:
        assert not conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'rollups'").fetchall()
        for event in (tool(ago(40)), ended(ago(39))):
            conn.execute(
                "INSERT INTO events (machine, id, name, observed_at, harness, session, run, "
                "source, semconv, attrs) VALUES (?, ?, ?, ?, 'claude-code', 's1', 's1', "
                "'transcript', '', ?)",
                (
                    event.machine,
                    event.id,
                    event.name,
                    db.to_db(event.observed_at),
                    json.dumps(dict(event.attrs)),
                ),
            )
            store._update_run(conn, event)
    monkeypatch.undo()
    with contextlib.closing(open_store(path)) as conn:
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        assert applied == {version for version, _, _ in every}
        size = event_bytes(conn, "desk")
        assert size > 0
        assert sweep_hub(conn) == 1
        assert rolled(conn)["tools"] == {"read": 1}
        assert event_bytes(conn, "desk") < size


# When it runs.


def test_a_pass_at_start_and_then_one_a_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = [0.0, 0.5, 0.99, 1.0, 1.5, 2.1, 1.0, 1.2]  # the clock is set back once
    passes: list[datetime] = []

    def one_pass(_store: object, _policy: object, now: datetime, *_: object, **__: object) -> None:
        passes.append(now)
        if len(passes) == 2:
            raise sqlite3.OperationalError("placeholder")

    async def main() -> None:
        times = iter(looks)
        done = asyncio.Event()

        def clock() -> datetime:
            days = next(times, None)
            if days is None:
                done.set()
                return NOW + looks[-1] * DAY
            return NOW + days * DAY

        task = asyncio.create_task(
            retention.run(lambda: open_store(tmp_path / "f"), ON_HUB, clock=clock, look_every=0)
        )
        await done.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    monkeypatch.setattr(retention, "_pass", one_pass)
    asyncio.run(main())
    # The second failed, and was tried again at the next look.
    assert [(at - NOW) / DAY for at in passes] == [0.0, 1.0, 1.5, 1.0]


def test_a_stop_ends_a_pass_between_two_transactions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "fleet.db"
    with contextlib.closing(open_store(path)) as conn:
        append(conn, [tool(ago(40) + n * MINUTE) for n in range(3 * BATCH)])
        append(conn, [ended(ago(35))])
    deleting = threading.Event()
    waited = threading.Event.wait

    def wait(self: threading.Event, timeout: float | None = None) -> bool:
        if timeout != retention.PAUSE:
            return waited(self, timeout)
        with contextlib.closing(open_store(path)) as seen:
            if len(left(seen)) == 3 * BATCH + 1:
                return self.is_set()
        deleting.set()
        return waited(self, 30)  # until the stop

    monkeypatch.setattr(threading.Event, "wait", wait)

    async def main() -> None:
        task = asyncio.create_task(
            retention.run(lambda: open_store(path), ON_HUB, clock=lambda: NOW)
        )
        while not deleting.is_set():
            await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(main())
    with contextlib.closing(open_store(path)) as conn:
        assert len(left(conn)) == 2 * BATCH + 1
        assert sweep_hub(conn) == 2 * BATCH


# Lanes.


def lanes(client: TestClient, end: datetime, minutes: int = 1440) -> list[dict[str, Any]]:
    query: dict[str, str | int] = {"minutes": minutes, "end": end.isoformat()}
    answer = client.get("/api/v1/lanes", params=query)
    assert answer.status_code == 200, answer.text
    data = answer.json()
    assert data["end"] == end.isoformat() and data["now"] > data["end"]
    found: list[dict[str, Any]] = data["lanes"]
    return found


def test_a_window_older_than_the_detail_is_told_from_rollups(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    start, end = ago(35), ago(35) + 180 * MINUTE
    waits = state_event("s1", start + 60 * MINUTE, "requires_action", waiting_on="reply")
    client = hub_client_for(READ)
    with contextlib.closing(open_store(hub_db(hub_env))) as conn:
        append(conn, [state_event("s1", start, "running"), waits, ended(end)])
        (before,) = lanes(client, end + MINUTE)
        assert before["summary"] is None and len(before["segments"]) == 2
        sweep_hub(conn)
    (lane,) = lanes(client, end + MINUTE)
    assert lane == before | {
        "segments": [],
        "summary": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "states": {"running": 3600.0, "requires_action": 7200.0},
            "guessed": False,
        },
    }
    # Its start and end are its own, also when the window holds only a part of it.
    (part,) = lanes(client, start + 90 * MINUTE, 30)
    assert part["summary"] == lane["summary"] and part["end"] != lane["end"]
    assert lanes(client, start - MINUTE) == []


def test_the_api_says_that_an_end_is_a_guess(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    client = hub_client_for(READ)
    with contextlib.closing(open_store(hub_db(hub_env))) as conn:
        quiet_session(conn, received_at=ago(50))
        sweep_hub(conn)
    lane = lanes(client, ago(60) + MINUTE)[0]
    assert lane["end"] is None  # the run still has none
    assert lane["summary"] == {
        "start": ago(61).isoformat(),
        "end": ago(60).isoformat(),
        "states": {"running": 86400.0},
        "guessed": True,
    }


def test_a_run_across_the_cutoff_keeps_the_segments_after_it(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    client = hub_client_for(READ)
    with contextlib.closing(open_store(hub_db(hub_env))) as conn:
        states = [state_event("s1", ago(day), "running") for day in (32, 31)]
        append(conn, [*states, state_event("s1", ago(29.5), "idle"), ended(ago(29.2))])
        sweep_hub(conn)
    (lane,) = lanes(client, ago(29.4))
    assert lane["summary"]["states"] == {"running": 2.5 * 86400, "idle": pytest.approx(0.3 * 86400)}
    assert [(one["start"], one["state"]) for one in lane["segments"]] == [
        (ago(30).isoformat(), "running"),
        (ago(29.5).isoformat(), "idle"),
    ]
    (later,) = lanes(client, ago(29.1), 1200)
    assert later["summary"] is None and [one["state"] for one in later["segments"]] == [
        "running",
        "idle",
    ]


def test_an_end_later_than_now_is_now(hub_client_for: ClientFor) -> None:
    ahead = (datetime.now(UTC) + DAY).isoformat()
    data = hub_client_for(READ).get("/api/v1/lanes", params={"end": ahead}).json()
    assert data["end"] == data["now"] < ahead


@pytest.mark.parametrize("end", ["2026-01-01T00:00:00", "0001-01-01T00:00:00Z", "soon"])
def test_an_end_that_is_no_time_with_a_zone(hub_client_for: ClientFor, end: str) -> None:
    answer = hub_client_for(READ).get("/api/v1/lanes", params={"end": end})
    assert answer.status_code == 422


# The size of it all.


BUSY_PER_DAY = 14_781 // 7
"""The most events the collector made of seven days in a row of one machine's real history, per day,
as if that went on for a month. (The design counts one row for each transcript record, 86,220 a
month at that rate. Fewer than half of the records become an event.)"""
BUSY_MONTH_MB = 52
"""What `docs/design.md`, section 9, allows for that."""


def busy_day(rng: random.Random, day: int) -> list[Event]:
    """A day of sessions with three agents each, with ids and values as long as real ones."""
    events: list[Event] = []
    midnight = T0 + day * DAY

    def add(at: datetime, name: str, run: str, session: str, **attrs: str | int) -> None:
        event = make_event(
            name=name,
            attrs={key.replace("__", "."): value for key, value in attrs.items()},
            at=at,
            record=f"{day}/{len(events)}",
            run=run,
            session=session,
            parent_run=None if run == session else session,
            machine="workstation",
        )
        events.append(dataclasses.replace(event, harness_version="2.1.355"))

    while len(events) < BUSY_PER_DAY:
        text = f"{rng.getrandbits(128):032x}"
        session = "-".join((text[:8], text[8:12], text[12:16], text[16:20], text[20:]))
        at = midnight + rng.random() * 0.9 * DAY
        project = {"vigil.project": "example-app", "vigil.session.origin": "new"}
        add(at, "session.started", session, session, **project, **{"vigil.run.kind": "main"})
        for run in (session, *(f"a{rng.getrandbits(64):016x}" for _ in range(3))):
            if run != session:
                agent = {"gen_ai.agent.name": "general-purpose"}
                model = {"gen_ai.request.model": "claude-sonnet-4-5", "vigil.run.kind": "subagent"}
                add(at, "agent.started", run, session, **agent, **model, **{"vigil.agent.depth": 1})
            for turn in range(60):
                at += rng.random() * timedelta(seconds=5)
                call = {"gen_ai.tool.call.id": f"toolu_{rng.getrandbits(96):024x}"}
                kind = rng.choice(["read", "edit", "execute"])
                tokens = {
                    "gen_ai.usage.input_tokens": rng.randrange(10**4),
                    "gen_ai.usage.output_tokens": rng.randrange(10**4),
                    "gen_ai.usage.cache_read.input_tokens": rng.randrange(10**6),
                    "gen_ai.usage.cache_write.input_tokens": rng.randrange(10**5),
                }
                add(at, "usage.recorded", run, session, **tokens)
                named = {"gen_ai.tool.name": "MultiEdit", "vigil.tool.kind": kind}
                add(at, "tool.started", run, session, **named, **call)
                add(at, "tool.finished", run, session, **call, **{"vigil.tool.status": "completed"})
                if run == session and turn % 10 == 0:
                    state = {"vigil.state": rng.choice(["running", "idle"])}
                    add(at, "session.state_changed", run, session, **state)
            if run != session:
                add(at, "agent.finished", run, session)
        add(at, "session.ended", session, session, **{"vigil.end.reason": "gone"})
    return events


@pytest.mark.parametrize("ends", [True, False])
def test_a_busy_month_stays_under_the_design_figure(
    tmp_path: Path, record_property: Callable[[str, object], None], ends: bool
) -> None:
    """Forty days at the busiest rate, with a pass a day, so that the first ten have expired: also
    when no run ever `ends`."""
    path = tmp_path / "fleet.db"
    rng = random.Random(1)
    sent = 0
    with contextlib.closing(open_store(path)) as conn:
        for day in range(40):
            events = [event for event in busy_day(rng, day) if ends or event.name not in store.ENDS]
            sent += len(events)
            now = T0 + (day + 1) * DAY
            for first in range(0, len(events), 500):
                append(conn, events[first : first + 500], received_at=now)
            sweep_hub(conn, now)
        stored, estimate = conn.execute("SELECT events, bytes FROM event_sizes").fetchone()
        pages, free, size = (
            conn.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("page_count", "freelist_count", "page_size")
        )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    megabytes = path.stat().st_size / 1_000_000
    record_property("megabytes", megabytes)
    print(
        f"{sent} events sent, {stored} stored, {megabytes:.1f} MB, "
        f"{(pages - free) * size / 1e6:.1f} MB used, estimate {estimate / 1e6:.1f} MB"
    )
    assert 30 * BUSY_PER_DAY * 0.98 <= stored < sent * 0.8
    assert estimate / 1_000_000 == pytest.approx(megabytes, rel=0.1)
    assert megabytes < BUSY_MONTH_MB
