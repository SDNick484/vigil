"""The session registry (`<claude_home>/sessions/<pid>.json`) read into state events."""

import functools
import json
import os
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.conftest import T0, freeze_tree
from vigil.fleet import states
from vigil.fleet.events import event_id, parse_event, to_wire
from vigil.fleet.states import advance, after_failure
from vigil.fleet.store import append, runs_between
from vigil.harness import CLAUDE_CODE, LiveRun
from vigil.harness.claude import live
from vigil.harness.claude.live import process_alive, read_registry

state_events = functools.partial(states.state_events, harness=CLAUDE_CODE)
MS = 1_800_000_000_000


def write_registry(claude_home: Path, *, pid: int, **fields: object) -> Path:
    folder = claude_home / "sessions"
    folder.mkdir(exist_ok=True)
    path = folder / f"{pid}.json"
    path.write_text(json.dumps({"pid": pid, **fields}))
    return path


def alive(pid: int, proc_start: int | None) -> bool:
    return True


def read(
    claude_home: Path,
    *,
    previous: Mapping[str, LiveRun] | None = None,
    sleep: Callable[[float], None] = lambda seconds: None,
) -> dict[str, LiveRun]:
    runs = read_registry(claude_home, alive=alive, previous=previous, sleep=sleep)
    assert runs is not None
    return runs


def own_start() -> int:
    stat = Path(f"/proc/{os.getpid()}/stat").read_text()
    return int(stat.rpartition(")")[2].split()[19])


def test_waiting_maps_to_requires_action_with_a_reason(claude_home: Path) -> None:
    write_registry(
        claude_home,
        pid=101,
        sessionId="s1",
        status="waiting",
        waitingFor="permission prompt",
        statusUpdatedAt=MS,
        version="2.1.355",
    )
    freeze_tree(claude_home)
    assert read(claude_home) == {
        "s1": LiveRun(
            "s1",
            "requires_action",
            "permission",
            datetime.fromtimestamp(MS / 1000, UTC),
            "2.1.355",
            101,
        )
    }


@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("busy", "running"),
        ("idle", "idle"),
        ("shell", "idle"),
        ("waiting", "requires_action"),
        ("brand-new-status", "unknown"),
        (None, "unknown"),
        (["busy"], "unknown"),
    ],
)
def test_status_to_state(claude_home: Path, status: object, state: str) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", status=status)
    assert read(claude_home)["s1"].state == state


def test_a_background_shell_is_told_apart_from_idle(claude_home: Path) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", status="shell", statusUpdatedAt=MS)
    shell = read(claude_home)
    assert shell["s1"].background == 1
    (started,) = state_events({}, shell, machine="desk", at=T0)
    assert started.attrs == {"vigil.state": "idle", "vigil.pending_background": 1}
    recorded = advance({}, shell, [started], at=T0)
    assert state_events(recorded, shell, machine="desk", at=T0) == []
    # Its end is a change, though the state is the same.
    write_registry(claude_home, pid=101, sessionId="s1", status="idle", statusUpdatedAt=MS + 5)
    idle = read(claude_home)
    (ended,) = state_events(recorded, idle, machine="desk", at=T0)
    assert ended.attrs == {"vigil.state": "idle"} and ended.id != started.id


@pytest.mark.parametrize(
    ("waiting_for", "waiting_on"),
    [
        ("permission prompt", "permission"),
        ("sandbox request", "permission"),
        ("worker request", "permission"),
        ("input needed", "question"),
        ("dialog open", "other"),
        ("something new", "other"),
        ({"a": 1}, "other"),
        (None, None),
    ],
)
def test_waiting_for_to_waiting_on(
    claude_home: Path, waiting_for: object, waiting_on: str | None
) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", status="waiting", waitingFor=waiting_for)
    assert read(claude_home)["s1"].waiting_on == waiting_on


@pytest.mark.parametrize("updated", [None, "soon", True, 10**400, float("nan"), -(10**18)])
def test_a_bad_time_falls_back_to_the_modification_time(claude_home: Path, updated: object) -> None:
    path = write_registry(claude_home, pid=101, sessionId="s1", statusUpdatedAt=updated)
    os.utime(path, (T0.timestamp(), T0.timestamp()))
    assert read(claude_home)["s1"].at == T0


@pytest.mark.parametrize("version", [None, 3, "", "2.1 beta", "../x", "1" * 41])
def test_a_bad_version_is_none(claude_home: Path, version: object) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", version=version)
    assert read(claude_home)["s1"].version is None


@pytest.mark.parametrize("session", [None, 7, "", "a b", "../x", "s" * 121, "\ud800"])
def test_a_session_id_that_is_not_an_id_is_skipped(claude_home: Path, session: object) -> None:
    write_registry(claude_home, pid=101, sessionId=session, status="busy")
    assert read(claude_home) == {}


@pytest.mark.parametrize(
    ("written", "passed"), [("4242", 4242), (4242, 4242), (None, None), ("x", None), (True, None)]
)
def test_proc_start_is_passed_as_a_number(
    claude_home: Path, written: object, passed: int | None
) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", procStart=written)
    seen: list[tuple[int, int | None]] = []

    def record(pid: int, proc_start: int | None) -> bool:
        seen.append((pid, proc_start))
        return True

    read_registry(claude_home, alive=record)
    assert seen == [(101, passed)]


def test_a_dead_process_is_not_reported(claude_home: Path) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", status="busy")
    assert read_registry(claude_home, alive=lambda pid, start: False) == {}


def test_the_pid_is_the_file_name(claude_home: Path) -> None:
    path = write_registry(claude_home, pid=101, sessionId="s1")
    path.write_text(json.dumps({"pid": 999, "sessionId": "s1"}))
    assert read(claude_home)["s1"].pid == 101


def test_only_digit_json_files_are_opened(claude_home: Path) -> None:
    write_registry(claude_home, pid=101, sessionId="s1")
    folder = claude_home / "sessions"
    for name in ("101.key", "notes.json", "102.json.tmp", "-3.json", "\u0663.json"):
        (folder / name).write_text(json.dumps({"sessionId": "other"}))
        (folder / name).chmod(0)
    waits: list[float] = []
    assert list(read(claude_home, sleep=waits.append)) == ["s1"]
    assert waits == []


@pytest.mark.parametrize("newer", [101, 102])
def test_one_session_in_two_files_keeps_the_newer(claude_home: Path, newer: int) -> None:
    for pid in (101, 102):
        write_registry(
            claude_home, pid=pid, sessionId="s1", statusUpdatedAt=MS + (1000 if pid == newer else 0)
        )
    assert read(claude_home)["s1"].pid == newer


@pytest.mark.parametrize(
    "text",
    [
        "",
        '{"pid": 101, "sessi',
        "[1]",
        '"s1"',
        "null",
        "7",
        "{}",
        '{"status": "busy"}',
        "[" * 100_000,
        '{"sessionId": "s1", "n": ' + "1" * 5000 + "}",
    ],
)
def test_a_file_that_cannot_be_parsed_is_carried_over_or_skipped(
    claude_home: Path, text: str
) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", status="busy")
    good = read(claude_home)
    (claude_home / "sessions" / "101.json").write_text(text)
    waits: list[float] = []
    assert read(claude_home, previous=good, sleep=waits.append) == good
    assert waits == [0.05]
    assert read(claude_home) == {}


def test_a_torn_file_is_read_again(claude_home: Path) -> None:
    path = write_registry(claude_home, pid=101, sessionId="s1", status="busy")
    whole = path.read_text()
    path.write_text(whole[:10])

    def finish_writing(seconds: float) -> None:
        path.write_text(whole)

    runs = read(claude_home, sleep=finish_writing)
    assert runs["s1"].state == "running"


def test_what_is_not_a_regular_file_is_never_opened(claude_home: Path) -> None:
    folder = claude_home / "sessions"
    folder.mkdir()
    os.mkfifo(folder / "101.json")  # opening it would block
    (folder / "102.json").mkdir()
    (folder / "103.json").symlink_to(folder / "gone")
    assert read(claude_home) == {}


def test_a_missing_folder_is_empty(claude_home: Path) -> None:
    assert read_registry(claude_home) == {}


def test_an_unlistable_folder_is_none(tmp_path: Path) -> None:
    blocked = tmp_path / "home"
    (blocked / "sessions").mkdir(parents=True)
    (blocked / "sessions").chmod(0)
    try:
        assert read_registry(blocked) is None
    finally:
        (blocked / "sessions").chmod(0o700)


def test_a_file_in_place_of_the_folder_is_none(claude_home: Path) -> None:
    (claude_home / "sessions").write_text("")
    assert read_registry(claude_home) is None


def test_process_alive_checks_the_pid_and_its_start() -> None:
    assert process_alive(os.getpid(), None)
    assert process_alive(os.getpid(), own_start())
    assert not process_alive(os.getpid(), own_start() + 1)
    assert not process_alive(0, None)
    assert not process_alive(0, 1)


def test_the_default_probe_reads_this_process(claude_home: Path) -> None:
    write_registry(claude_home, pid=os.getpid(), sessionId="s1", procStart=str(own_start()))
    runs = read_registry(claude_home)
    assert runs is not None and list(runs) == ["s1"]


def test_a_failed_probe_makes_known_sessions_unknown() -> None:
    before = {"s1": LiveRun("s1", "running", None, T0, "2.1.355")}
    later = T0 + timedelta(seconds=5)
    (event,) = state_events(before, None, machine="desk", at=later)
    assert (event.attrs, event.source) == ({"vigil.state": "unknown"}, "inferred")
    assert (event.observed_at, event.harness_version) == (later, "2.1.355")
    assert event.id == event_id(
        "desk",
        "claude-code",
        "registry/s1",
        f"unknown@{later.isoformat()}",
        "session.state_changed",
    )


def test_a_session_that_is_gone_is_inferred_idle() -> None:
    before = {"s1": LiveRun("s1", "requires_action", "question", T0, None)}
    later = T0 + timedelta(seconds=5)
    (event,) = state_events(before, {}, machine="desk", at=later)
    assert (event.attrs, event.source, event.observed_at) == (
        {"vigil.state": "idle"},
        "inferred",
        later,
    )


def test_nothing_known_means_no_events() -> None:
    assert state_events(None, None, machine="desk", at=T0) == []
    assert state_events({}, None, machine="desk", at=T0) == []


def test_a_new_session_is_an_event_a_hub_takes() -> None:
    now = {"s1": LiveRun("s1", "running", None, T0, "2.1.355", 101)}
    (event,) = state_events(None, now, machine="desk", at=T0 + timedelta(hours=1))
    assert (event.name, event.session, event.run, event.parent_run) == (
        "session.state_changed",
        "s1",
        "s1",
        None,
    )
    assert (event.harness, event.source, event.observed_at) == ("claude-code", "registry", T0)
    assert event.id == event_id(
        "desk", "claude-code", "registry/s1", f"running|@{T0.isoformat()}", event.name
    )
    assert parse_event(to_wire(event), "desk") == event


def test_only_changes_emit_events() -> None:
    a = {"s1": LiveRun("s1", "running", None, T0, None)}
    assert state_events(a, a, machine="desk", at=T0) == []
    moved = {"s1": LiveRun("s1", "running", None, T0 + timedelta(seconds=1), None)}
    assert state_events(a, moved, machine="desk", at=T0) == []
    b = {"s1": LiveRun("s1", "requires_action", "question", T0 + timedelta(seconds=1), None)}
    (event,) = state_events(a, b, machine="desk", at=T0 + timedelta(seconds=2))
    assert event.attrs == {"vigil.state": "requires_action", "vigil.waiting_on": "question"}
    assert event.id == state_events(a, b, machine="desk", at=T0 + timedelta(hours=1))[0].id


def test_two_reasons_at_one_time_are_two_events() -> None:
    before = {"s1": LiveRun("s1", "requires_action", "question", T0, None)}
    after = {"s1": LiveRun("s1", "requires_action", "permission", T0, None)}
    (first,) = state_events(None, before, machine="desk", at=T0)
    (second,) = state_events(before, after, machine="desk", at=T0)
    assert first.id != second.id


def test_a_failed_probe_is_reported_once() -> None:
    before = {
        "s1": LiveRun("s1", "unknown", None, T0, None),
        "s2": LiveRun("s2", "idle", None, T0, None),
    }
    (event,) = state_events(before, None, machine="desk", at=T0)
    assert event.session == "s2"


def test_after_a_failure_every_session_is_unknown() -> None:
    later = T0 + timedelta(seconds=5)
    before = {"s1": LiveRun("s1", "requires_action", "question", T0, "2.1.355", 101)}
    assert after_failure(before, later) == {
        "s1": LiveRun("s1", "unknown", None, later, "2.1.355", 101)
    }
    assert after_failure(None, later) == {}


def test_a_session_recovers_from_an_inferred_unknown(fleet_db: sqlite3.Connection) -> None:
    running = {"s1": LiveRun("s1", "running", None, T0, None)}
    failed, recovery = T0 + timedelta(seconds=5), T0 + timedelta(seconds=7)
    (first,) = state_events({}, running, machine="desk", at=T0)
    (unknown,) = state_events(running, None, machine="desk", at=failed)
    recorded = after_failure(running, failed)
    assert state_events(recorded, None, machine="desk", at=T0 + timedelta(seconds=6)) == []
    (recovered,) = state_events(recorded, running, machine="desk", at=recovery)
    assert (recovered.attrs, recovered.source, recovered.observed_at) == (
        {"vigil.state": "running"},
        "registry",
        recovery,
    )
    assert recovered.id != first.id

    for event in (first, unknown, recovered):
        assert append(fleet_db, [event]) == 1
    (row,) = runs_between(fleet_db, T0, recovery)
    assert (row.state, row.state_source, row.state_at) == ("running", "registry", recovery)


def test_a_change_with_an_unmoved_time_is_stamped_at_the_probe() -> None:
    before = {"s1": LiveRun("s1", "running", None, T0, None)}
    now = {"s1": LiveRun("s1", "idle", None, T0, None)}
    probed = T0 + timedelta(seconds=3)
    (event,) = state_events(before, now, machine="desk", at=probed)
    assert (event.source, event.observed_at) == ("registry", probed)
    assert event.id == event_id(
        "desk",
        "claude-code",
        "registry/s1",
        f"idle|@{probed.isoformat()}",
        "session.state_changed",
    )


@pytest.mark.parametrize("living", [True, False])
def test_a_carried_run_needs_a_living_process(claude_home: Path, living: bool) -> None:
    write_registry(claude_home, pid=101, sessionId="s1", status="busy")
    good = read(claude_home)
    (claude_home / "sessions" / "101.json").write_text('{"pid": 101, "sessi')
    seen: list[tuple[int, int | None]] = []

    def probe(pid: int, proc_start: int | None) -> bool:
        seen.append((pid, proc_start))
        return living

    runs = read_registry(claude_home, alive=probe, previous=good, sleep=lambda seconds: None)
    assert runs == (good if living else {})
    assert seen == [(101, None)]


def blip(
    conn: sqlite3.Connection | None = None,
) -> tuple[dict[str, LiveRun], dict[str, LiveRun]]:
    """A running session missing from one reading and back, unchanged, in the next. Returns the
    map recorded while it was gone and the one after."""
    now = {"s1": LiveRun("s1", "running", None, T0, None, 101)}
    one, two = T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)
    first = state_events({}, now, machine="desk", at=T0)
    m0 = advance({}, now, first, at=T0)
    gone = state_events(m0, {}, machine="desk", at=one)
    m1 = advance(m0, {}, gone, at=one)
    back = state_events(m1, now, machine="desk", at=two)
    m2 = advance(m1, now, back, at=two)

    assert [(e.attrs["vigil.state"], e.source) for e in gone] == [("idle", "inferred")]
    assert [(e.attrs["vigil.state"], e.observed_at) for e in back] == [("running", two)]
    assert back[0].id != first[0].id
    if conn is not None:
        for event in (*first, *gone, *back):
            assert append(conn, [event]) == 1
    return m1, m2


def test_a_session_missing_from_one_reading_recovers(fleet_db: sqlite3.Connection) -> None:
    m1, m2 = blip(fleet_db)
    one, two = T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)
    assert m1 == {"s1": LiveRun("s1", "idle", None, one, None)}
    assert m2 == {"s1": LiveRun("s1", "running", None, two, None, 101)}
    (row,) = runs_between(fleet_db, T0, two)
    assert (row.state, row.state_at) == ("running", two)


def test_a_time_earlier_than_the_recorded_one_is_stamped_at_the_probe() -> None:
    _, recorded = blip()
    now = {"s1": LiveRun("s1", "idle", None, T0 + timedelta(milliseconds=1500), None, 101)}
    probed = T0 + timedelta(seconds=3)
    (event,) = state_events(recorded, now, machine="desk", at=probed)
    assert (event.observed_at, event.source) == (probed, "registry")


def test_a_session_that_stays_gone_is_reported_once_then_dropped() -> None:
    before = {"s1": LiveRun("s1", "requires_action", "question", T0, None, 101)}
    gone_at = T0 + timedelta(seconds=1)
    events = state_events(before, {}, machine="desk", at=gone_at)
    recorded = advance(before, {}, events, at=gone_at)
    assert recorded == {"s1": LiveRun("s1", "idle", None, gone_at, None)}

    almost = gone_at + timedelta(minutes=10) - timedelta(seconds=1)
    assert state_events(recorded, {}, machine="desk", at=almost) == []
    assert advance(recorded, {}, [], at=almost) == recorded
    assert advance(recorded, {}, [], at=gone_at + timedelta(minutes=10)) == {}
    assert advance(recorded, {}, [], at=almost, keep=timedelta(minutes=1)) == {}


def test_an_unchanged_session_keeps_the_time_of_its_last_event() -> None:
    recorded = {"s1": LiveRun("s1", "running", None, T0, "2.1.355", 101)}
    now = {"s1": LiveRun("s1", "running", None, T0 + timedelta(seconds=9), "2.1.356", 102)}
    for seconds in (1, 2):
        at = T0 + timedelta(seconds=seconds)
        events = state_events(recorded, now, machine="desk", at=at)
        assert events == []
        recorded = advance(recorded, now, events, at=at)
        assert recorded == {"s1": LiveRun("s1", "running", None, T0, "2.1.356", 102)}


def test_advancing_past_a_failed_probe_is_after_failure() -> None:
    later = T0 + timedelta(seconds=5)
    recorded = {"s1": LiveRun("s1", "running", None, T0, None, 101)}
    events = state_events(recorded, None, machine="desk", at=later)
    assert advance(recorded, None, events, at=later) == after_failure(recorded, later)
    assert advance(None, None, [], at=later) == {}


def test_a_gone_session_is_not_carried_over_a_torn_file(claude_home: Path) -> None:
    """After `/clear`, the old session stays in the map beside the new one of the same process."""
    write_registry(claude_home, pid=101, sessionId="s2", status="busy")
    old = {"s1": LiveRun("s1", "running", None, T0, None, 101)}
    now = read(claude_home)
    at = T0 + timedelta(seconds=1)
    recorded = advance(old, now, state_events(old, now, machine="desk", at=at), at=at)
    # Whichever order the map is in, the torn file is the new session's.
    (claude_home / "sessions" / "101.json").write_text("{")
    for order in (recorded, dict(reversed(recorded.items()))):
        assert list(read(claude_home, previous=order)) == ["s2"]


@pytest.mark.parametrize(
    "ahead", [datetime(2600, 1, 1, tzinfo=UTC) - T0, timedelta(seconds=5)], ids=["far", "seconds"]
)
def test_a_time_in_the_future_does_not_freeze_the_state(
    fleet_db: sqlite3.Connection, claude_home: Path, ahead: timedelta
) -> None:
    updated = int((T0 + ahead).timestamp() * 1000)
    recorded: dict[str, LiveRun] = {}
    states = []

    def probe(seconds: int, now: dict[str, LiveRun] | None) -> None:
        nonlocal recorded
        at = T0 + timedelta(seconds=seconds)
        events = state_events(recorded, now, machine="desk", at=at)
        assert [event.observed_at for event in events] == [at]
        assert append(fleet_db, events) == 1
        recorded = advance(recorded, now, events, at=at)
        (row,) = runs_between(fleet_db, T0, at)
        states.append(row.state)

    for seconds, status in enumerate(("busy", "idle")):
        write_registry(claude_home, pid=101, sessionId="s1", status=status, statusUpdatedAt=updated)
        probe(seconds, read(claude_home))
    probe(2, None)
    probe(3, {})
    assert states == ["running", "idle", "unknown", "idle"]


def test_a_modification_time_that_cannot_be_represented_is_now(
    claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_registry(claude_home, pid=101, sessionId="s1")
    fake = SimpleNamespace(listdir=os.listdir, fstat=lambda fd: SimpleNamespace(st_mtime=1e20))
    monkeypatch.setattr(live, "os", fake)
    started = datetime.now(UTC)
    assert started <= read(claude_home)["s1"].at <= datetime.now(UTC)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (PermissionError, True),
        (OSError, True),
        (FileNotFoundError, False),
        (ProcessLookupError, False),
    ],
)
@pytest.mark.parametrize("proc_start", [None, 1])
def test_only_a_missing_process_is_dead(
    monkeypatch: pytest.MonkeyPatch,
    error: type[OSError],
    expected: bool,
    proc_start: int | None,
) -> None:
    def refuse(path: Path) -> bytes:
        raise error

    monkeypatch.setattr(Path, "read_bytes", refuse)
    assert process_alive(101, proc_start) is expected


def test_a_file_over_a_mebibyte_cannot_be_parsed(claude_home: Path) -> None:
    path = write_registry(claude_home, pid=101, sessionId="s1")
    text = path.read_text()
    path.write_text(text + " " * (2**20 - len(text)))
    good = read(claude_home)
    assert list(good) == ["s1"]
    path.write_text(text + " " * (2**20 - len(text) + 1))
    assert read(claude_home) == {}
    assert read(claude_home, previous=good) == good


def test_a_leftover_reason_is_dropped_unless_waiting(claude_home: Path) -> None:
    write_registry(
        claude_home, pid=101, sessionId="s1", status="busy", waitingFor="permission prompt"
    )
    assert read(claude_home)["s1"].waiting_on is None


@pytest.mark.parametrize("behind", [timedelta(0), timedelta(seconds=2)])
def test_states_of_one_session_only_move_forward_in_time(behind: timedelta) -> None:
    """Even when the clock was set back: the store takes only a later state."""
    late = T0 + timedelta(seconds=10)
    at = late - behind
    recorded = {
        "s1": LiveRun("s1", "running", None, late, None, 101),
        "s2": LiveRun("s2", "running", None, T0, None, 102),
    }
    after = late + timedelta(milliseconds=1)
    idle = {"s1": LiveRun("s1", "idle", None, at, None, 101), "s2": recorded["s2"]}
    for now, state in ((idle, "idle"), ({}, "idle"), (None, "unknown")):
        events = state_events(recorded, now, machine="desk", at=at)
        (event,) = [event for event in events if event.session == "s1"]
        assert (event.attrs["vigil.state"], event.observed_at) == (state, after)
        kind = f"{state}|" if now else state
        key = f"{kind}@{after.isoformat()}"
        assert event.id == event_id("desk", "claude-code", "registry/s1", key, event.name)
        # One session's time does not move another's.
        assert all(event.observed_at == at for event in events if event.session == "s2")
        following = advance(recorded, now, events, at=at)
        assert following["s1"].at == after
        for event in events:
            assert following[event.session].at == event.observed_at


def test_a_second_failed_probe_leaves_the_recorded_time() -> None:
    recorded = {"s1": LiveRun("s1", "unknown", None, T0, None, 101)}
    assert advance(recorded, None, [], at=T0 + timedelta(seconds=5)) == recorded


def test_the_file_of_a_process_that_is_gone_need_not_be_opened(
    claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = claude_home / "sessions"
    folder.mkdir()
    for pid in (101, 102):
        (folder / f"{pid}.json").write_text(json.dumps({"sessionId": f"s{pid}", "status": "busy"}))
    opened: list[str] = []
    load = live._load

    def record(path: Path) -> tuple[dict[str, Any], float] | None:
        opened.append(path.name)
        return load(path)

    monkeypatch.setattr(live, "_load", record)

    def alive(pid: int, proc_start: int | None) -> bool:
        return pid == 102

    found = read_registry(claude_home, alive=alive, skip_gone=True)
    assert found == read_registry(claude_home, alive=alive)
    assert found is not None and list(found) == ["s102"]
    assert opened == ["102.json", "101.json", "102.json"]
