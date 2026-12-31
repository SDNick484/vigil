"""The collector (`vigil.fleet.collector`) and the feed it wakes (`vigil.fleet.feed`)."""

import asyncio
import io
import json
import logging
import os
import sqlite3
import threading
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import (
    FIXTURE_PROJECT_DIR,
    T0,
    break_index,
    freeze_tree,
    install_fixture_transcripts,
    state_event,
)
from vigil.fleet import collector
from vigil.fleet.collector import (
    CollectStats,
    collect_files,
    collect_live,
    live_sources,
    recorded_runs,
    session_folders,
)
from vigil.fleet.feed import FleetFeed
from vigil.fleet.store import (
    append,
    get_source,
    last_seq,
    live_states,
    open_store,
    run_state,
    set_source,
)
from vigil.harness import CLAUDE_CODE, Harness, LiveRun, Parsed, Source, Touch
from vigil.harness.adapters import claude_code as claude
from vigil.harness.claude import events as claude_events
from vigil.harness.claude.adapter import ClaudeCode
from vigil.harness.claude.events import discover, parse_source

SUBAGENT_SESSION = "7bf4d32d-3526-48a2-9532-46c8ec375e87"
SESSION = "11111111-1111-4111-8111-111111111111"
AT = "2026-11-20T10:00:00.000Z"


def _line(kind: str, uuid: str, **fields: Any) -> bytes:
    record = {
        "type": kind,
        "uuid": uuid,
        "timestamp": AT,
        "cwd": "/home/user/src/app",
        "sessionId": SESSION,
        "version": "2.1.312",
        **fields,
    }
    return json.dumps(record).encode() + b"\n"


def append_tool_call(path: Path, call_id: str, name: str) -> None:
    """Add one `assistant` record that holds one tool call: one event."""
    block = {"type": "tool_use", "id": call_id, "name": name, "input": {}}
    with path.open("ab") as handle:
        handle.write(_line("assistant", f"u-{call_id}", message={"content": [block]}))


def install_one_transcript(claude_home: Path, lines: int, session: str = SESSION) -> Path:
    """A main transcript: a user record, then a tool call on each of the other `lines`."""
    project = claude_home / "projects" / "-home-user-src-app"
    project.mkdir(parents=True, exist_ok=True)
    path = project / f"{session}.jsonl"
    path.write_bytes(_line("user", "u-first", message={"content": "placeholder"}))
    for number in range(1, lines):
        append_tool_call(path, f"{session[:2]}-t{number}", "Read")
    return path


def install_agents(transcript: Path, count: int, *, finished: bool = True) -> list[Path]:
    """`count` subagents of the session of `transcript`, each with one tool call."""
    folder = transcript.with_suffix("") / "subagents"
    folder.mkdir(parents=True, exist_ok=True)
    name = "done" if finished else "open"
    paths = [folder / f"agent-{name}{number}.jsonl" for number in range(count)]
    for path in paths:
        path.with_suffix(".meta.json").write_text(json.dumps({"finished": finished}))
        append_tool_call(path, f"{path.stem}-t", "Read")
    return paths


def write_registry(
    claude_home: Path,
    session: str,
    status: str = "busy",
    updated_at: datetime = T0,
    pid: int | None = None,
) -> Path:
    """A registry file for `session`, in the name of the living process `pid` (this test's own)."""
    folder = claude_home / "sessions"
    folder.mkdir(exist_ok=True)
    path = folder / f"{pid or os.getpid()}.json"
    updated = int(updated_at.timestamp() * 1000)
    path.write_text(
        json.dumps({"sessionId": session, "status": status, "statusUpdatedAt": updated})
    )
    return path


def count(conn: sqlite3.Connection, name: str) -> int:
    query = "SELECT COUNT(*) FROM events WHERE name = ?"
    return int(conn.execute(query, (name,)).fetchone()[0])


# One pass over files.


def test_a_second_pass_stores_nothing_new(fleet_db: sqlite3.Connection, claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    first = collect_files(fleet_db, claude(claude_home), "desk")
    assert first.events_new == last_seq(fleet_db) > 0
    assert collect_files(fleet_db, claude(claude_home), "desk") == CollectStats(0, 0, Counter())


def test_an_unchanged_file_is_not_opened(
    fleet_db: sqlite3.Connection, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_one_transcript(claude_home, lines=2)
    collect_files(fleet_db, claude(claude_home), "desk")
    opened: list[str] = []

    def record(
        source: Source,
        offset: int,
        **kwargs: Any,
    ) -> Parsed:
        opened.append(source.key)
        return parse_source(source, offset, **kwargs)

    monkeypatch.setattr(claude_events, "parse_source", record)
    assert collect_files(fleet_db, claude(claude_home), "desk").files_read == 0
    assert opened == []


def test_appended_lines_are_read_from_the_stored_offset(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=2)
    collect_files(fleet_db, claude(claude_home), "desk")
    before = last_seq(fleet_db)
    append_tool_call(path, call_id="t9", name="Grep")
    stats = collect_files(fleet_db, claude(claude_home), "desk")
    assert stats.files_read == 1 and last_seq(fleet_db) == before + 1
    assert stats.events_new == 1


def test_a_file_that_shrank_is_read_again_without_duplicates(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=6)
    collect_files(fleet_db, claude(claude_home), "desk")
    before = last_seq(fleet_db)
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:3]))
    stats = collect_files(fleet_db, claude(claude_home), "desk")
    assert (stats.files_read, stats.events_new) == (1, 0)
    assert last_seq(fleet_db) == before
    # The new offset is the end of the shorter file, so what is added next is read.
    append_tool_call(path, call_id="t9", name="Grep")
    assert collect_files(fleet_db, claude(claude_home), "desk").events_new == 1


def test_a_transcript_too_short_to_tell_is_read_again_only_when_it_grows(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=1)
    path.write_text('{"type":"mode"}\n')
    assert collect_files(fleet_db, claude(claude_home), "desk") == CollectStats(1, 0, Counter())
    assert collect_files(fleet_db, claude(claude_home), "desk") == CollectStats(0, 0, Counter())
    append_tool_call(path, call_id="t1", name="Read")
    assert collect_files(fleet_db, claude(claude_home), "desk").events_new == 2


def test_a_finished_subagent_gets_one_finish_event(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    install_fixture_transcripts(claude_home)
    collect_files(fleet_db, claude(claude_home), "desk")
    collect_files(fleet_db, claude(claude_home), "desk")
    assert count(fleet_db, "agent.finished") == 1


def test_a_subagent_marked_finished_after_its_last_line_is_finished(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    projects = install_fixture_transcripts(claude_home)
    (meta,) = (projects / FIXTURE_PROJECT_DIR / SUBAGENT_SESSION / "subagents").glob("*.meta.json")
    finished = meta.read_text()
    meta.write_text(json.dumps({**json.loads(finished), "finished": False}))
    collect_files(fleet_db, claude(claude_home), "desk")
    assert count(fleet_db, "agent.finished") == 0
    meta.write_text(finished)  # the transcript itself does not change
    collect_files(fleet_db, claude(claude_home), "desk")
    row = fleet_db.execute(
        "SELECT observed_at FROM events WHERE name = 'agent.finished'"
    ).fetchone()
    transcript = meta.with_name(meta.name.replace(".meta.json", ".jsonl"))
    modified = datetime.fromtimestamp(transcript.stat().st_mtime, UTC)
    assert datetime.fromisoformat(row["observed_at"]) == modified
    assert collect_files(fleet_db, claude(claude_home), "desk") == CollectStats(0, 0, Counter())


def test_a_file_that_is_gone_or_fails_is_named_and_skipped(
    fleet_db: sqlite3.Connection,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    for number in range(3):
        install_one_transcript(claude_home, 2, session=f"s{number}")
    sources = discover(claude_home)
    sources[0].path.unlink()

    def parse(
        source: Source,
        offset: int,
        **kwargs: Any,
    ) -> Parsed:
        if source.session == "s1":
            raise ValueError("placeholder content")
        return parse_source(source, offset, **kwargs)

    monkeypatch.setattr(claude_events, "parse_source", parse)
    assert collect_files(fleet_db, claude(claude_home), "desk", sources).files_read == 1
    assert [record.getMessage() for record in caplog.records] == [
        f"fleet: cannot read {sources[0].key}: FileNotFoundError",
        f"fleet: cannot read {sources[1].key}: ValueError",
    ]
    assert get_source(fleet_db, sources[2].key) is not None


def test_drift_is_counted(fleet_db: sqlite3.Connection, claude_home: Path) -> None:
    path = install_one_transcript(claude_home, lines=1)
    with path.open("ab") as handle:
        handle.write(_line("brand-new-record", "u2") + b"not json\n")
    drift = collect_files(fleet_db, claude(claude_home), "desk").drift
    assert drift == {"unknown_record:brand-new-record": 1, "bad_line": 1}


def test_live_sources_cover_known_sessions_and_name_unknown_ones(claude_home: Path) -> None:
    install_fixture_transcripts(claude_home)
    folders = session_folders(claude(claude_home), discover(claude_home))
    sources, missing = live_sources(
        claude(claude_home), folders, [SUBAGENT_SESSION, "not-seen-yet"]
    )
    assert sorted(s.kind for s in sources) == ["main", "subagent"] and missing == {"not-seen-yet"}


def test_reading_only_given_sources_leaves_the_rest(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    install_fixture_transcripts(claude_home)
    one = [s for s in discover(claude_home) if s.kind == "main"][:1]
    assert collect_files(fleet_db, claude(claude_home), "desk", one).files_read == 1
    assert collect_files(fleet_db, claude(claude_home), "desk").files_read > 1


def test_a_transcript_that_moved_adds_no_event(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=3)
    with path.open("ab") as handle:
        handle.write(_line("system", "u-turn", subtype="turn_duration", durationMs=5))
        handle.write(_line("system", "u-compact", subtype="compact_boundary"))
    install_agents(path, 2)
    assert collect_files(fleet_db, claude(claude_home), "desk").files_read == 3
    before = last_seq(fleet_db)
    assert count(fleet_db, "turn.finished") == count(fleet_db, "context.compacted") == 1
    path.parent.rename(path.parent.with_name("-home-user-src-app-worktree"))
    assert collect_files(fleet_db, claude(claude_home), "desk") == CollectStats(3, 0, Counter())
    assert last_seq(fleet_db) == before


def test_a_fork_gets_events_of_its_own(fleet_db: sqlite3.Connection, claude_home: Path) -> None:
    path = install_one_transcript(claude_home, lines=2)
    with path.open("ab") as handle:
        handle.write(_line("system", "u-turn", subtype="turn_duration", durationMs=5))
    collect_files(fleet_db, claude(claude_home), "desk")
    path.with_name("s-fork.jsonl").write_bytes(path.read_bytes())
    collect_files(fleet_db, claude(claude_home), "desk")
    rows = fleet_db.execute(
        "SELECT session, name FROM events WHERE name != 'tool.started' ORDER BY session, name"
    )
    assert [tuple(row) for row in rows] == [
        (session, name)
        for session in (SESSION, "s-fork")
        for name in ("session.started", "turn.finished")
    ]


# One pass over the registry.


def test_collect_live_records_changes_only(fleet_db: sqlite3.Connection, claude_home: Path) -> None:
    write_registry(claude_home, "s1")
    freeze_tree(claude_home)
    at = datetime.now(UTC)
    first, new = collect_live(fleet_db, claude(claude_home), "desk", {}, at=at)
    assert new == 1 and first["s1"].state == "running"
    second, new = collect_live(fleet_db, claude(claude_home), "desk", first, at=at)
    assert new == 0 and second == first


def test_a_session_that_ended_while_no_collector_ran_becomes_idle(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    append(fleet_db, [state_event("s1", T0, "running")])
    before = recorded_runs(fleet_db, CLAUDE_CODE, "desk")
    assert before == {"s1": LiveRun("s1", "running", None, T0, None, 0)}
    at = T0 + timedelta(hours=1)
    after, new = collect_live(fleet_db, claude(claude_home), "desk", before, at=at)
    assert new == 1 and after["s1"].state == "idle"
    assert live_states(fleet_db, "desk", "claude-code") == []
    row = fleet_db.execute("SELECT state, state_source FROM runs").fetchone()
    assert tuple(row) == ("idle", "inferred")


def test_a_forgotten_session_that_comes_back_is_stamped_after_its_stored_state(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    append(fleet_db, [state_event("s1", T0 + timedelta(seconds=60), "idle", source="inferred")])
    write_registry(claude_home, "s1", "busy")
    at = T0 + timedelta(seconds=120)
    after, new = collect_live(fleet_db, claude(claude_home), "desk", {}, at=at)
    assert new == 1 and after["s1"].at == at
    row = run_state(fleet_db, "desk", "claude-code", "s1")
    assert row is not None and (row.state, row.state_at) == ("running", at)


def test_a_background_shell_is_recorded_once_and_so_is_its_end(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    def pass_over(status: str, at: datetime) -> tuple[int, int]:
        """What a collector that has just started records, and what is then stored."""
        write_registry(claude_home, "s1", status, updated_at=at)
        _, new = collect_live(fleet_db, claude(claude_home), "desk", {}, at=at)
        row = run_state(fleet_db, "desk", "claude-code", "s1")
        assert row is not None and row.state == "idle"
        return new, row.background

    assert pass_over("shell", T0) == (1, 1)
    assert pass_over("shell", T0) == (0, 1)
    assert pass_over("idle", T0 + timedelta(minutes=1)) == (1, 0)
    assert pass_over("idle", T0 + timedelta(minutes=1)) == (0, 0)


def store_state(conn: sqlite3.Connection) -> str:
    row = run_state(conn, "desk", "claude-code", "s1")
    assert row is not None
    return row.state


def test_a_session_that_ends_after_the_clock_was_set_back_is_idle(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    at = T0 + timedelta(seconds=10)
    registry = write_registry(claude_home, "s1", updated_at=at)
    runs, _ = collect_live(fleet_db, claude(claude_home), "desk", {}, at=at)
    registry.unlink()
    at -= timedelta(seconds=2)
    for minute in range(13):
        now = at + timedelta(minutes=minute)
        runs, _ = collect_live(fleet_db, claude(claude_home), "desk", runs, at=now)
    assert runs == {} and store_state(fleet_db) == "idle"


def test_a_session_that_goes_busy_while_the_clock_is_behind_is_running(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    at = T0 + timedelta(seconds=10)
    write_registry(claude_home, "s1", "idle", updated_at=at)
    runs, _ = collect_live(fleet_db, claude(claude_home), "desk", {}, at=at)
    at -= timedelta(seconds=3)
    write_registry(claude_home, "s1", "busy", updated_at=at)
    for second in range(5):
        now = at + timedelta(seconds=second)
        runs, _ = collect_live(fleet_db, claude(claude_home), "desk", runs, at=now)
    assert store_state(fleet_db) == "running"


# The feed.


def test_feed_wakes_a_waiter_and_times_out() -> None:
    async def main() -> None:
        feed = FleetFeed()
        assert await feed.wait(0, timeout=0.01) is None
        waiter = asyncio.create_task(feed.wait(0, timeout=1))
        await asyncio.sleep(0)
        feed.publish(3)
        assert await waiter == 3
        assert await feed.wait(2, timeout=0.01) == 3  # already past: answers at once
        feed.publish(2)
        assert feed.cursor == 3  # it never goes back

    asyncio.run(main())


def test_feed_wakes_every_waiter_from_another_thread() -> None:
    async def main() -> None:
        feed = FleetFeed()
        near = [asyncio.create_task(feed.wait(0, timeout=5)) for _ in range(2)]
        far = asyncio.create_task(feed.wait(1, timeout=5))
        await asyncio.sleep(0)
        await asyncio.to_thread(feed.publish, 1)
        assert await asyncio.gather(*near) == [1, 1]
        assert not far.done()  # 1 is not after 1
        await asyncio.to_thread(feed.publish, 2)
        assert await far == 2

    asyncio.run(main())


# The loop.


class SkipClock:
    """The real monotonic clock, which a test can move ahead."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.ahead


class Loop:
    """`collector.run` over a Claude home and a store, with what a test needs to watch it."""

    def __init__(self, claude_home: Path, db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.claude_home = claude_home
        self.db = db
        self.feed = FleetFeed()
        self.clock = SkipClock()
        self.sweeps = 0
        self.live_passes = 0
        self.store: Callable[[], sqlite3.Connection] = lambda: open_store(db)
        self.scanned: asyncio.Event
        self.changes: deque[Path] | None = None
        self.touches: Kept | None = None
        self.task: asyncio.Task[None]

        def counted_discover(home: Path) -> list[Source]:
            self.sweeps += 1
            return discover(home)

        def counted_live(*args: Any, **kwargs: Any) -> tuple[dict[str, LiveRun], int]:
            result = collect_live(*args, **kwargs)
            self.live_passes += 1
            return result

        monkeypatch.setattr(claude_events, "discover", counted_discover)
        monkeypatch.setattr(collector, "collect_live", counted_live)

    def run(self, body: Callable[[], Awaitable[None]]) -> None:
        """Run `body` beside the loop, then cancel the loop and check that it ended cleanly."""

        async def main() -> None:
            self.scanned = asyncio.Event()
            self.task = asyncio.create_task(
                collector.run(
                    lambda: self.store(),
                    claude(self.claude_home),
                    "desk",
                    self.feed,
                    self.scanned,
                    changes=self.changes,
                    touches=self.touches,
                    live_every=0.005,
                    clock=self.clock,
                )
            )
            try:
                await body()
                assert self.task.cancelling() or not self.task.done()
            finally:
                self.task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await self.task
            assert open_files(self.db) == []

        asyncio.run(main())

    async def passes(self, more: int = 3) -> None:
        """Wait for `more` further live passes."""
        goal = self.live_passes + more
        await until(lambda: self.live_passes >= goal)

    def count(self, name: str) -> int:
        with closing(open_store(self.db)) as conn:
            return count(conn, name)


def open_files(db: Path) -> list[str]:
    """This process's open files that belong to the store `db`."""
    found = []
    for fd in Path("/proc/self/fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue  # the listing's own descriptor
        if target.startswith(str(db)):
            found.append(target)
    return found


async def until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    """Wait, a few milliseconds at a time, until `condition()` holds; fail after `timeout`."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting"
        await asyncio.sleep(0.002)


@pytest.fixture
def loop(claude_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Loop:
    return Loop(claude_home, tmp_path / "fleet.db", monkeypatch)


def test_run_sweeps_at_start_and_wakes_the_feed(loop: Loop) -> None:
    install_fixture_transcripts(loop.claude_home)
    freeze_tree(loop.claude_home)

    async def body() -> None:
        await until(lambda: loop.count("agent.finished") == 1)
        with closing(open_store(loop.db)) as conn:
            await until(lambda: loop.feed.cursor == last_seq(conn))
        await loop.passes()
        assert loop.sweeps == 1

    loop.run(body)


def test_run_sweeps_when_the_index_was_scanned_and_when_due(loop: Loop) -> None:
    path = install_one_transcript(loop.claude_home, lines=2)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        append_tool_call(path, "t8", "Read")
        await loop.passes()
        assert loop.sweeps == 1 and loop.count("tool.started") == 1  # not live, so not read
        loop.scanned.set()
        await until(lambda: loop.count("tool.started") == 2)
        assert loop.sweeps == 2 and not loop.scanned.is_set()
        await loop.passes()
        loop.clock.ahead += 301
        await until(lambda: loop.sweeps == 3)
        await loop.passes()
        assert loop.sweeps == 3

    loop.run(body)


def test_run_reads_a_live_session_without_a_sweep(loop: Loop) -> None:
    path = install_one_transcript(loop.claude_home, lines=2)
    write_registry(loop.claude_home, SESSION)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        await loop.passes()
        sweeps = loop.sweeps
        append_tool_call(path, "t9", "Grep")
        await until(lambda: loop.count("tool.started") == 2)
        assert loop.sweeps == sweeps == 1

    loop.run(body)


def test_run_reads_the_last_lines_of_a_session_that_just_ended(
    loop: Loop, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = install_one_transcript(loop.claude_home, lines=2)
    registry = write_registry(loop.claude_home, SESSION)
    end = threading.Event()
    live = collector.collect_live

    def at_the_start(*args: Any, **kwargs: Any) -> tuple[dict[str, LiveRun], int]:
        # Called at the start of a live pass, so both changes fall between two readings.
        if end.is_set() and registry.exists():
            append_tool_call(path, "t9", "Grep")
            registry.unlink()
        return live(*args, **kwargs)

    monkeypatch.setattr(collector, "collect_live", at_the_start)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        await loop.passes()
        end.set()
        await until(lambda: loop.count("tool.started") == 2)
        assert loop.sweeps == 1

    loop.run(body)


def test_a_live_session_with_no_transcript_causes_no_sweep(loop: Loop) -> None:
    install_one_transcript(loop.claude_home, 2, session="s1")
    write_registry(loop.claude_home, SESSION)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        for _ in range(20):
            loop.clock.ahead += 1
            await loop.passes(2)
        assert loop.sweeps == 1

    loop.run(body)


@pytest.mark.parametrize("project", ["-home-user-src-app", "-home-user-src-new"])
def test_a_new_transcript_is_found_without_a_sweep(loop: Loop, project: str) -> None:
    other = install_one_transcript(loop.claude_home, 2, session="s1")
    write_registry(loop.claude_home, SESSION)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        await loop.passes()
        folder = other.parent.with_name(project)
        folder.mkdir(exist_ok=True)
        text = other.read_text().replace("s1-t", "new-t").replace("u-", "v-")
        (folder / f"{SESSION}.jsonl").write_text(text)
        await loop.passes()
        assert loop.count("tool.started") == 1  # the next lookup is not due yet
        loop.clock.ahead += 5
        await until(lambda: loop.count("tool.started") == 2)
        assert loop.sweeps == 1

    loop.run(body)


def test_scans_close_together_cause_one_sweep_and_one_after_the_gap(loop: Loop) -> None:
    install_one_transcript(loop.claude_home, lines=2)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        for _ in range(5):
            loop.scanned.set()
            await loop.passes()
            loop.clock.ahead += 2
        assert loop.sweeps == 2  # the one at start, and one for the five
        assert loop.scanned.is_set()  # remembered
        loop.clock.ahead += 21
        await until(lambda: loop.sweeps == 3)
        loop.clock.ahead += 31
        await loop.passes()
        assert loop.sweeps == 3

    loop.run(body)


# Looking for a session's folder, with a clock that only the test moves.


class Stepped:
    """The worker side of `run` on a clock that only the test moves."""

    def __init__(self, claude_home: Path, db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.lookups: list[float] = []
        self.listings: list[float] = []
        self.passes = collector._Passes(
            lambda: open_store(db), claude(claude_home), "desk", clock=lambda: self.now
        )
        find, list_folders = collector._find_folder, ClaudeCode.folders

        def counted_find(harness: Harness, folders: Sequence[Path], session: str) -> Path | None:
            if not self.lookups or self.lookups[-1] != self.now:
                self.lookups.append(self.now)
            return find(harness, folders, session)

        def counted_list(harness: ClaudeCode) -> list[Path]:
            self.listings.append(self.now)
            return list_folders(harness)

        monkeypatch.setattr(collector, "_find_folder", counted_find)
        monkeypatch.setattr(ClaudeCode, "folders", counted_list)

        self.db = db

    def count(self, name: str) -> int:
        with closing(open_store(self.db)) as conn:
            return count(conn, name)

    def until(self, end: float, step: float = 1, each: Callable[[], None] | None = None) -> None:
        """One live pass every `step` seconds, up to `end`, and `each` before every pass."""
        while self.now < end:
            self.now += step
            if each is not None:
                each()
            self.passes.live()

    def sweep(self) -> None:
        """One whole sweep."""
        self.passes.start_sweep(self.passes.list_sources())
        while self.passes.pending:
            self.passes.sweep_slice()


@pytest.fixture
def stepped(
    claude_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Stepped]:
    stepped = Stepped(claude_home, tmp_path / "fleet.db", monkeypatch)
    yield stepped
    stepped.passes.close()


def test_lookups_back_off_and_start_again_when_the_session_leaves(
    stepped: Stepped, claude_home: Path
) -> None:
    install_one_transcript(claude_home, 2, session="s1")
    registry = write_registry(claude_home, SESSION)
    stepped.passes.live()
    stepped.until(200)
    gaps = [b - a for a, b in zip(stepped.lookups, stepped.lookups[1:], strict=False)]
    assert stepped.lookups[0] == 0 and gaps == [5, 10, 20, 40, 60, 60]
    registry.unlink()
    stepped.until(201)
    write_registry(claude_home, SESSION)
    stepped.until(207)
    assert stepped.lookups[-2:] == [202, 207]


def test_the_project_folders_are_listed_at_most_once_in_five_seconds(
    stepped: Stepped, claude_home: Path
) -> None:
    write_registry(claude_home, SESSION)
    stepped.passes.live()
    stepped.until(2)
    write_registry(claude_home, "s2")  # new at 3: looked up, but too soon to list again
    stepped.until(7)
    assert stepped.lookups == [0, 3] and stepped.listings == [0]
    stepped.until(8)
    assert stepped.lookups == [0, 3, 8] and stepped.listings == [0, 8]


def test_a_state_change_makes_the_next_lookup_due(stepped: Stepped, claude_home: Path) -> None:
    write_registry(claude_home, SESSION, "idle")
    stepped.passes.live()
    stepped.until(100)  # the next lookup would be at 135
    install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION, "busy")
    stepped.until(101)
    assert stepped.count("tool.started") == 1


# What a live session's files cost, and where they are.


class FileCalls:
    """Counts `stat` and `open` calls on paths under `root`, and listings of folders there."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.stats: list[str] = []
        self.opens: list[str] = []
        self.listings: list[str] = []

        def wrap(module: Any, name: str, seen: list[str]) -> None:
            real = getattr(module, name)

            def counted(path: Any, *args: Any, **kwargs: Any) -> Any:
                if not isinstance(path, int) and str(path).startswith(str(root)):
                    seen.append(str(path))
                return real(path, *args, **kwargs)

            monkeypatch.setattr(module, name, counted)

        wrap(os, "stat", self.stats)
        wrap(io, "open", self.opens)
        wrap(os, "scandir", self.listings)
        wrap(os, "listdir", self.listings)


@pytest.mark.parametrize("finished", [0, 50, 300])
def test_an_idle_live_pass_costs_nothing_for_a_finished_agent(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch, finished: int
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    install_agents(main, finished)
    running = install_agents(main, 2, finished=False)
    registry = write_registry(claude_home, SESSION)
    stepped.until(3)
    assert stepped.count("agent.finished") == finished
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(4)
    assert sorted(calls.stats) == sorted(map(str, [registry, main, *running]))
    assert calls.opens == [str(registry)]
    assert calls.listings == [str(registry.parent)]


def test_a_new_agent_is_read_once_its_parent_wrote_a_line(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    stepped.until(3)
    (agent,) = install_agents(main, 1, finished=False)
    stepped.until(4)
    assert stepped.count("agent.started") == 0  # nothing said so yet
    append_tool_call(main, "t9", "Agent")
    stepped.until(6)
    assert stepped.count("agent.started") == 1
    # What a sweep read of the parent counts too.
    install_agents(main, 2, finished=False)
    append_tool_call(main, "t10", "Agent")
    stepped.passes.pending.extend(s for s in discover(claude_home) if s.kind == "main")
    stepped.passes.sweep_slice()
    stepped.until(7)
    assert stepped.count("agent.started") == 2


def test_an_agent_nothing_announced_is_found_within_thirty_seconds(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    stepped.until(6)  # the last look after the first read, at 1
    install_agents(main, 1)
    stepped.until(35)
    assert stepped.count("agent.started") == 0
    stepped.until(36)
    assert stepped.count("agent.started") == 1


def test_a_finished_agent_that_runs_again_while_its_parent_waits_is_read(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    agent = install_agents(main, 300)[7]
    write_registry(claude_home, SESSION)
    stepped.until(20, step=0.5)
    append_tool_call(main, "parent", "Agent")  # and nothing more
    stepped.until(22, step=0.5)
    append_tool_call(agent, "again", "Read")
    before = stepped.count("tool.started")
    stepped.until(26, step=0.5)
    assert stepped.count("tool.started") == before + 1
    # That was a change too, so there is one more look. Then nothing, until 30 seconds are up.
    stepped.until(32, step=0.5)
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(60, step=0.5)
    assert not [path for path in calls.stats if "agent-done" in path]
    assert not [path for path in calls.listings if "projects" in path]


def test_a_finished_agent_that_runs_again_is_read(stepped: Stepped, claude_home: Path) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1)
    write_registry(claude_home, SESSION)
    stepped.until(4)
    agent.with_suffix(".meta.json").write_text('{"finished": false}')
    append_tool_call(agent, "again", "Read")
    append_tool_call(main, "t9", "Agent")
    stepped.until(6)
    assert stepped.count("tool.started") == 4
    append_tool_call(agent, "and-again", "Read")
    stepped.until(7)  # now read by every pass
    assert stepped.count("tool.started") == 5
    agent.with_suffix(".meta.json").write_text('{"finished": true}')
    append_tool_call(main, "t10", "Agent")
    stepped.until(10)
    (tracked,) = stepped.passes.tracked.values()
    assert list(tracked.settled) == [next(s.key for s in tracked.sources if s.run == "done0")]


def test_a_sweep_that_reads_a_finished_agent_makes_it_live_again(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1)
    write_registry(claude_home, SESSION)
    stepped.until(4)
    agent.with_suffix(".meta.json").write_text('{"finished": false}')
    append_tool_call(agent, "again", "Read")
    stepped.sweep()
    stepped.until(5)
    append_tool_call(agent, "and-again", "Read")
    stepped.until(6)
    assert stepped.count("tool.started") == 4


def test_a_writing_session_opens_no_meta_file_of_a_finished_agent(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    install_agents(main, 300)
    install_agents(main, 2, finished=False)
    write_registry(claude_home, SESSION)
    stepped.until(3)
    lines = 0

    def write() -> None:
        nonlocal lines
        lines += 1
        append_tool_call(main, f"more{lines}", "Read")

    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(8, step=0.5, each=write)
        install_agents(main, 3, finished=False)  # the third is new
        stepped.until(9, step=0.5, each=write)
        assert stepped.count("agent.started") == 303
        stepped.until(13, step=0.5, each=write)
    assert stepped.count("tool.started") == 1 + 303 + 20
    opened = Counter(Path(path).name for path in calls.opens if path.endswith(".meta.json"))
    assert set(opened) == {f"agent-open{number}.meta.json" for number in range(3)}
    assert max(opened.values()) <= 11
    finished = Counter(path for path in calls.stats if "agent-done" in path)
    assert len(finished) == 300 and max(finished.values()) <= 3


@pytest.mark.parametrize("finished", [True, False])
def test_a_finished_agent_that_writes_again_is_read_within_five_seconds(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch, finished: bool
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    agent = install_agents(main, 300)[7]
    write_registry(claude_home, SESSION)
    stepped.until(3)
    lines = 0

    def write() -> None:
        nonlocal lines
        lines += 1
        append_tool_call(main, f"more{lines}", "Read")

    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(7, step=0.5, each=write)
        # Its meta file may go on saying "finished" while it runs again.
        agent.with_suffix(".meta.json").write_text(json.dumps({"finished": finished}))
        append_tool_call(agent, "again", "Grep")
        stepped.until(12, step=0.5, each=write)
        assert stepped.count("tool.started") == 1 + 300 + lines + 1
        stepped.until(13, step=0.5, each=write)
    opened = {Path(path).name for path in calls.opens if path.endswith(".meta.json")}
    assert opened == {f"{agent.stem}.meta.json"}
    others = Counter(path for path in calls.stats if "agent-done" in path and path != str(agent))
    assert len(others) == 299 and max(others.values()) <= 3


def test_the_final_read_of_a_session_lists_its_agents_again(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (working,) = install_agents(main, 1, finished=False)
    (done,) = install_agents(main, 1)
    registry = write_registry(claude_home, SESSION)
    stepped.until(20)
    listed_at = stepped.passes.tracked[SESSION].listed_at
    stepped.until(listed_at + 30)  # so that the last listing is half a second old
    assert stepped.count("agent.finished") == 1 and stepped.count("agent.started") == 2
    working.with_suffix(".meta.json").write_text('{"finished": true}')
    install_agents(main, 2, finished=False)
    working.with_suffix(".meta.json").write_text('{"finished": true}')
    append_tool_call(done, "again", "Read")
    before = stepped.count("tool.started")
    registry.unlink()
    stepped.until(stepped.now + 0.5, step=0.5)
    # Both agents, and the one that wrote again a second time.
    assert stepped.count("agent.finished") == 3 and stepped.count("agent.started") == 3
    assert stepped.count("tool.started") == before + 2


def aged(paths: Sequence[Path], seconds: float) -> None:
    """Make `paths` look last written `seconds` ago."""
    at = time.time() - seconds
    for path in paths:
        os.utime(path, (at, at))


def writer(main: Path) -> Callable[[], None]:
    """Adds one tool call to `main` at each call."""
    lines = 0

    def write() -> None:
        nonlocal lines
        lines += 1
        append_tool_call(main, f"more{lines}", "Read")

    return write


def test_an_idle_live_pass_costs_nothing_for_an_agent_that_stopped_writing(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Few agents of a workflow are ever marked finished.
    main = install_one_transcript(claude_home, lines=2)
    *quiet, working = install_agents(main, 301, finished=False)
    aged(quiet, 600)
    registry = write_registry(claude_home, SESSION)
    stepped.until(3)
    assert stepped.count("agent.started") == 301 and stepped.count("agent.finished") == 0
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(4)
    assert sorted(calls.stats) == sorted(map(str, [registry, main, working]))
    assert calls.opens == [str(registry)]
    assert calls.listings == [str(registry.parent)]


def test_an_agent_that_wrote_two_minutes_ago_is_still_read_by_every_pass(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (thinking,) = install_agents(main, 1, finished=False)
    aged([thinking], collector.QUIET_AFTER - 30)
    write_registry(claude_home, SESSION)
    stepped.until(3)
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(6)
    assert calls.stats.count(str(thinking)) >= 3  # and once more when the files are listed


def test_a_writing_session_looks_at_a_quiet_agent_once_in_five_seconds(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    quiet = install_agents(main, 300, finished=False)
    aged(quiet, 600)
    write_registry(claude_home, SESSION)
    stepped.until(3)
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(13, step=0.5, each=writer(main))
    assert stepped.count("tool.started") == 1 + 300 + 20
    assert not [path for path in calls.opens if path.endswith(".meta.json")]
    looks = Counter(path for path in calls.stats if "agent-open" in path)
    assert len(looks) == 300 and max(looks.values()) <= 3


def test_an_agent_quiet_for_hours_is_looked_at_once_a_minute(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    quiet = install_agents(main, 50, finished=False)
    aged(quiet, 4 * 3600)
    write_registry(claude_home, SESSION)
    stepped.until(10)
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(130, step=0.5, each=writer(main))
    looks = Counter(path for path in calls.stats if "agent-open" in path)
    assert len(looks) == 50 and max(looks.values()) <= 2


def test_a_quiet_agent_that_writes_again_is_read_by_every_pass(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    quiet = install_agents(main, 300, finished=False)
    aged(quiet, 600)
    write_registry(claude_home, SESSION)
    stepped.until(3)
    write = writer(main)
    stepped.until(7, step=0.5, each=write)
    before = stepped.count("tool.started")
    append_tool_call(quiet[7], "again", "Grep")
    stepped.until(12, step=0.5, each=write)
    assert stepped.count("tool.started") == before + 10 + 1
    append_tool_call(quiet[7], "and-again", "Grep")
    stepped.until(12.5, step=0.5)
    assert stepped.count("tool.started") == before + 10 + 2


def test_a_quiet_agent_that_writes_again_while_its_parent_waits_is_read(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    quiet = install_agents(main, 3, finished=False)
    aged(quiet, 4 * 3600)
    write_registry(claude_home, SESSION)
    stepped.until(40)
    before = stepped.count("tool.started")
    append_tool_call(quiet[1], "again", "Grep")
    stepped.until(40 + collector.SETTLED_MOST + collector.DISCOVER_EVERY)
    assert stepped.count("tool.started") == before + 1


def test_a_quiet_agent_marked_finished_is_finished_when_its_session_ends(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1, finished=False)
    aged([agent], 600)
    registry = write_registry(claude_home, SESSION)
    stepped.until(8)
    assert stepped.count("agent.finished") == 0
    agent.with_suffix(".meta.json").write_text('{"finished": true}')
    registry.unlink()
    stepped.until(stepped.now + 0.5, step=0.5)
    assert stepped.count("agent.finished") == 1


def test_a_quiet_agent_marked_finished_is_finished_by_the_next_sweep(
    stepped: Stepped, claude_home: Path
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(main, 1, finished=False)
    aged([agent], 600)
    write_registry(claude_home, SESSION)
    stepped.until(8)
    agent.with_suffix(".meta.json").write_text('{"finished": true}')
    stepped.sweep()
    assert stepped.count("agent.finished") == 1
    # Then it writes again, and is read as any finished agent that does.
    append_tool_call(agent, "again", "Grep")
    before = stepped.count("tool.started")
    stepped.until(8 + 2 * collector.DISCOVER_EVERY)
    assert stepped.count("tool.started") == before + 1


def test_the_main_transcript_is_never_left_alone(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    aged([main], 4 * 3600)
    write_registry(claude_home, SESSION)
    stepped.until(40)
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.until(45)
    assert calls.stats.count(str(main)) == 5


def test_live_passes_over_quiet_agents_store_what_one_sweep_stores(
    stepped: Stepped, claude_home: Path, tmp_path: Path
) -> None:
    main = install_one_transcript(claude_home, lines=3)
    install_agents(main, 4)
    quiet = install_agents(main, 6, finished=False)
    aged(quiet, 900)
    write_registry(claude_home, SESSION)
    write = writer(main)
    stepped.until(20, step=0.5, each=write)
    append_tool_call(quiet[2], "again", "Grep")
    quiet[4].with_suffix(".meta.json").write_text('{"finished": true}')
    stepped.until(100, step=0.5, each=write)
    stepped.sweep()

    def ids(db: Path, names: str) -> set[str]:
        with closing(open_store(db)) as conn:
            return {row[0] for row in conn.execute(f"SELECT id FROM events WHERE {names}")}

    with closing(open_store(tmp_path / "once.db")) as conn:
        collect_files(conn, claude(claude_home), "desk")
    from_files = "name NOT LIKE 'session.%' AND name != 'adapter.drift'"
    assert ids(stepped.db, from_files) == ids(tmp_path / "once.db", from_files)
    assert ids(tmp_path / "once.db", "name = 'tool.started'")


OTHER_SESSION = "22222222-2222-4222-8222-222222222222"


def test_a_changed_transcript_of_a_session_that_is_not_running_is_read_without_a_sweep(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    other = install_one_transcript(claude_home, lines=3, session=OTHER_SESSION)
    (agent,) = install_agents(other, 1)
    stepped.sweep()
    stepped.until(3)
    before = stepped.count("tool.started")
    append_tool_call(other, "later", "Read")
    append_tool_call(agent, "later-too", "Read")
    append_tool_call(main, "mine", "Read")
    listed = len(stepped.listings)
    with monkeypatch.context() as patch:
        calls = FileCalls(claude_home, patch)
        stepped.passes.queue_changed([other, agent, main, other])
        assert [source.path for source in stepped.passes.pending] == [other, agent]
        while stepped.passes.pending:
            stepped.passes.sweep_slice()
    assert stepped.count("tool.started") == before + 2
    assert not calls.listings and len(stepped.listings) == listed
    assert not [path for path in calls.stats if SESSION in path]  # the live pass reads that one
    stepped.until(4)
    assert stepped.count("tool.started") == before + 3


def test_run_reads_the_changes_it_is_told_of_without_a_sweep(loop: Loop) -> None:
    other = install_one_transcript(loop.claude_home, lines=3, session=OTHER_SESSION)
    changes: deque[Path] = deque()
    loop.changes = changes

    async def body() -> None:
        await until(lambda: loop.sweeps == 1 and loop.count("tool.started") == 2)
        append_tool_call(other, "later", "Read")
        changes.append(other)
        await until(lambda: loop.count("tool.started") == 3)
        assert loop.sweeps == 1 and not changes

    loop.run(body)


def test_a_live_session_that_moves_is_followed(
    stepped: Stepped, claude_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    stepped.until(10)
    folder = path.parent.with_name("-home-user-src-app-worktree")
    folder.mkdir()
    moved = path.rename(folder / path.name)
    append_tool_call(moved, "t9", "Grep")
    stepped.until(11)
    assert stepped.count("tool.started") == 2
    append_tool_call(moved, "t10", "Grep")
    stepped.until(12)
    assert stepped.count("tool.started") == 3
    assert caplog.records == []


@pytest.mark.parametrize("active", ["-a", "-z"])
def test_of_two_transcripts_of_a_session_the_newer_is_live(
    stepped: Stepped, claude_home: Path, active: str
) -> None:
    path = install_one_transcript(claude_home, lines=2)
    for name in ("-a", "-z"):
        folder = path.parent.with_name(name)
        folder.mkdir()
        copy = folder / path.name
        copy.write_bytes(path.read_bytes())
        seconds = T0.timestamp() + (60 if name == active else 0)
        os.utime(copy, (seconds, seconds))
    path.unlink()
    write_registry(claude_home, SESSION)
    expected = path.parent.with_name(active)
    assert session_folders(claude(claude_home), discover(claude_home)) == {SESSION: expected}
    stepped.until(2)
    assert stepped.passes.folders == {SESSION: expected}  # by a lookup
    stepped.passes.start_sweep(stepped.passes.list_sources())
    assert stepped.passes.folders == {SESSION: expected}  # by a sweep
    append_tool_call(expected / path.name, "t9", "Grep")
    stepped.until(3)
    assert stepped.count("tool.started") == 2


# Repeated failures.


def test_a_repeated_failure_is_logged_once_a_minute(
    loop: Loop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    failed = 0

    def fail(*args: Any, **kwargs: Any) -> tuple[dict[str, LiveRun], int]:
        nonlocal failed
        failed += 1
        loop.clock.ahead += 0.5
        raise RuntimeError("placeholder")

    monkeypatch.setattr(collector, "collect_live", fail)

    async def body() -> None:
        await until(lambda: failed >= 100)

    loop.run(body)
    assert caplog.text.count("a live pass failed: RuntimeError") <= 2


def test_failure_log_counts_what_it_left_out(caplog: pytest.LogCaptureFixture) -> None:
    now = 0.0
    failures = collector.FailureLog(clock=lambda: now)
    for second in range(61):
        now = float(second)
        failures.report("a live pass failed", RuntimeError())
    failures.report("a live pass failed", ValueError())
    failures.report("cannot read placeholder", OSError())
    assert [record.getMessage() for record in caplog.records] == [
        "fleet: a live pass failed: RuntimeError",
        "fleet: a live pass failed: RuntimeError (and 59 more times since the last such line)",
        "fleet: a live pass failed: ValueError",
        "fleet: cannot read placeholder: OSError",
    ]


def test_an_unreadable_live_file_is_not_logged_by_every_pass(
    stepped: Stepped,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)

    def refuse(
        source: Source,
        offset: int,
        **kwargs: Any,
    ) -> Parsed:
        raise PermissionError("placeholder")

    monkeypatch.setattr(claude_events, "parse_source", refuse)
    stepped.until(60)
    assert caplog.text.count("cannot read") == 1


def test_failure_log_forgets_what_has_nothing_to_tell() -> None:
    now = 0.0
    failures = collector.FailureLog(clock=lambda: now)
    failures.report("once", OSError())
    failures.report("twice", OSError())
    failures.report("twice", OSError())
    now = 60.0
    failures.report("later", OSError())
    assert [what for what, _ in failures._seen] == ["twice", "later"]


def test_failure_log_forgets_what_has_not_failed_for_long() -> None:
    now = 0.0
    failures = collector.FailureLog(clock=lambda: now)
    for _ in range(3):
        for number in range(1000):
            failures.report(f"cannot read {number}", OSError())
    assert len(failures._seen) == 1000
    now = 9 * collector.LOG_EVERY
    failures.report("cannot read 0", OSError())
    assert len(failures._seen) == 1000  # their counts are still to be told
    now += 86_400
    failures.report("later", OSError())
    assert [what for what, _ in failures._seen] == ["later"]


def test_a_store_that_fails_for_one_agent_does_not_stop_the_pass(
    stepped: Stepped,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sessions = {"s1": os.getpid(), "s2": os.getppid(), "s3": 1}
    paths = {session: install_one_transcript(claude_home, 2, session) for session in sessions}
    registry = {name: write_registry(claude_home, name, pid=pid) for name, pid in sessions.items()}
    install_agents(paths["s1"], 1)
    stepped.until(5)
    assert stepped.passes.tracked["s1"].settled

    def fail(conn: sqlite3.Connection, key: str) -> tuple[int, int, int] | None:
        if key.endswith("agent-done0.jsonl#finished"):
            raise sqlite3.OperationalError("placeholder")
        return get_source(conn, key)

    monkeypatch.setattr(collector, "get_source", fail)
    before = stepped.count("tool.started")
    for session, path in paths.items():
        append_tool_call(path, f"{session}-more", "Read")
    registry["s3"].unlink()
    stepped.until(6)  # the pass that looks at the finished agents
    assert "a live pass failed: OperationalError" in caplog.text
    assert stepped.count("tool.started") == before + 3


def test_a_live_source_that_cannot_be_stored_does_not_stop_the_others(
    stepped: Stepped,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    install_agents(main, 2, finished=False)
    write_registry(claude_home, SESSION)

    def store(conn: sqlite3.Connection, key: str, *args: int) -> None:
        if key.endswith("open0.jsonl"):
            raise sqlite3.OperationalError("placeholder")
        set_source(conn, key, *args)

    monkeypatch.setattr(collector, "set_source", store)
    stepped.until(1)
    with closing(open_store(stepped.db)) as conn:
        keys = [row["key"] for row in conn.execute("SELECT key FROM sources ORDER BY key")]
    assert [key.rpartition("/")[2] for key in keys] == [main.name, "agent-open1.jsonl"]
    assert "a live pass failed: OperationalError" in caplog.text


def test_a_damaged_store_is_named_once_and_the_others_are_collected(
    stepped: Stepped, claude_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    main = install_one_transcript(claude_home, lines=2)
    broken, other = install_agents(main, 2, finished=False)
    write_registry(claude_home, SESSION)
    stepped.until(1)
    assert stepped.count("tool.started") == 3 and caplog.records == []
    stepped.passes.close()
    with closing(open_store(stepped.db)) as conn:
        query = "SELECT key FROM sources WHERE key LIKE '%' || ?"
        key = conn.execute(query, (broken.name,)).fetchone()["key"]
    break_index(stepped.db, "sources", key)
    for path in (main, broken, other):
        append_tool_call(path, f"{path.stem}-more", "Read")
    stepped.until(50)
    assert [record.getMessage() for record in caplog.records] == [
        "fleet: a live pass failed: a store is damaged, run `vigil doctor` to see which one and "
        "what to do"
    ]
    assert stepped.count("tool.started") == 5


def test_failure_log_names_damage_whatever_the_code_and_nothing_else(
    caplog: pytest.LogCaptureFixture,
) -> None:
    now = 0.0
    failures = collector.FailureLog(clock=lambda: now)
    for code in (
        sqlite3.SQLITE_CORRUPT,
        sqlite3.SQLITE_CORRUPT_INDEX,
        sqlite3.SQLITE_NOTADB,
        sqlite3.SQLITE_BUSY,
    ):
        error = sqlite3.DatabaseError("placeholder")
        error.sqlite_errorcode = code
        failures.report("a live pass failed", error)
    now = collector.LOG_EVERY
    error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
    failures.report("a live pass failed", error)
    line = f"fleet: a live pass failed: {collector.DAMAGED}"
    assert [record.getMessage() for record in caplog.records] == [
        line,
        "fleet: a live pass failed: DatabaseError",
        f"{line} (and 2 more times since the last such line)",
    ]


# What `run` does when a pass fails or is cancelled.


needs_modes = pytest.mark.skipif(os.geteuid() == 0, reason="root can list any folder")


@needs_modes
def test_a_failed_listing_is_tried_again_after_the_gap(
    loop: Loop, caplog: pytest.LogCaptureFixture
) -> None:
    path = install_one_transcript(loop.claude_home, lines=2)
    projects = loop.claude_home / "projects"

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        await loop.passes()
        append_tool_call(path, "t9", "Read")
        projects.chmod(0)
        try:
            loop.scanned.set()
            await until(lambda: "a sweep pass failed: PermissionError" in caplog.text)
            await loop.passes()
            assert loop.scanned.is_set()  # still asked for
        finally:
            projects.chmod(0o755)
        await loop.passes()
        assert loop.count("tool.started") == 1
        loop.clock.ahead += 30
        await until(lambda: loop.count("tool.started") == 2)
        assert not loop.scanned.is_set()

    loop.run(body)


@needs_modes
def test_an_unlistable_projects_folder_is_not_an_empty_one(
    stepped: Stepped, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    stepped.sweep()
    path.parent.parent.chmod(0)
    try:
        with pytest.raises(PermissionError):
            stepped.passes.list_sources()
        stepped.passes._look_up({"s9"})  # nor does a lookup fail, or forget the folders
    finally:
        path.parent.parent.chmod(0o755)
    assert stepped.passes.folders == {SESSION: path.parent}
    assert stepped.passes.projects == [path.parent]


def test_a_home_with_no_projects_yet_is_an_empty_one(stepped: Stepped) -> None:
    listing = stepped.passes.list_sources()
    assert (listing.sources, listing.folders, listing.projects) == ([], {}, [])


def test_run_corrects_a_state_left_by_an_earlier_run(loop: Loop) -> None:
    with closing(open_store(loop.db)) as conn:
        append(conn, [state_event("s1", T0, "running")])

    async def body() -> None:
        await until(lambda: loop.count("session.state_changed") == 2)
        await loop.passes()
        assert loop.count("session.state_changed") == 2

    loop.run(body)


def test_run_survives_failing_passes_and_logs_no_content(
    loop: Loop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install_one_transcript(loop.claude_home, lines=2)
    failed: Counter[str] = Counter()
    broken = True
    real_live = collector.collect_live

    def discover_or_fail(home: Path) -> list[Source]:
        if broken:
            failed["sweep"] += 1
            raise RuntimeError("secret /home/user/src/app")
        return discover(home)

    def live_or_fail(*args: Any, **kwargs: Any) -> tuple[dict[str, LiveRun], int]:
        if broken:
            failed["live"] += 1
            raise RuntimeError("secret /home/user/src/app")
        return real_live(*args, **kwargs)

    monkeypatch.setattr(claude_events, "discover", discover_or_fail)
    monkeypatch.setattr(collector, "collect_live", live_or_fail)

    async def body() -> None:
        nonlocal broken
        await until(lambda: failed["sweep"] >= 1 and failed["live"] >= 2)
        broken = False
        loop.scanned.set()
        await until(lambda: loop.count("tool.started") == 1)
        await loop.passes()

    with caplog.at_level(logging.DEBUG, logger="vigil.fleet.collector"):
        loop.run(body)
    assert "fleet: a sweep pass failed: RuntimeError" in caplog.text
    assert "fleet: a live pass failed: RuntimeError" in caplog.text
    assert "secret" not in caplog.text


def test_a_source_that_cannot_be_stored_does_not_stop_the_sweep(
    loop: Loop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for number in range(3):
        install_one_transcript(loop.claude_home, 2, session=f"s{number}")

    def collect(
        conn: sqlite3.Connection,
        harness: Harness,
        machine: str,
        sources: Sequence[Source] | None = None,
        **kwargs: Any,
    ) -> CollectStats:
        if sources and sources[0].session == "s0":
            raise sqlite3.OperationalError("placeholder")
        return collect_files(conn, harness, machine, sources, **kwargs)

    monkeypatch.setattr(collector, "collect_files", collect)

    async def body() -> None:
        await until(lambda: loop.count("session.started") == 2)

    loop.run(body)
    assert caplog.text.count("a sweep pass failed: OperationalError") == 1


def test_live_passes_run_during_a_sweep(loop: Loop, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(8):
        install_one_transcript(loop.claude_home, 2, session=f"s{number}")
    order: list[str] = []
    real_live = collector.collect_live
    listing = threading.Event()

    def slow_discover(home: Path) -> list[Source]:
        listing.wait(10)
        return discover(home)

    def slow_parse(
        source: Source,
        offset: int,
        **kwargs: Any,
    ) -> Parsed:
        order.append("file")
        time.sleep(0.01)
        return parse_source(source, offset, **kwargs)

    def live(*args: Any, **kwargs: Any) -> tuple[dict[str, LiveRun], int]:
        order.append("live")
        return real_live(*args, **kwargs)

    monkeypatch.setattr(claude_events, "discover", slow_discover)
    monkeypatch.setattr(claude_events, "parse_source", slow_parse)
    monkeypatch.setattr(collector, "collect_live", live)
    monkeypatch.setattr(collector, "SLICE_SECONDS", 0.015)

    async def body() -> None:
        await loop.passes(2)  # while the files are still being listed
        listing.set()
        await until(lambda: order.count("file") == 8)

    loop.run(body)
    first = order.index("file")
    last = len(order) - 1 - order[::-1].index("file")
    assert "live" in order[first:last]


def test_a_cancel_waits_for_the_pass_to_close_its_connection(loop: Loop) -> None:
    opened, release = threading.Event(), threading.Event()

    def store() -> sqlite3.Connection:
        conn = open_store(loop.db)
        opened.set()
        release.wait(10)
        return conn

    loop.store = store

    async def body() -> None:
        await until(opened.is_set)
        loop.task.cancel()
        await asyncio.sleep(0.02)
        assert not loop.task.done() and open_files(loop.db)
        release.set()

    loop.run(body)


def test_a_session_in_the_home_folder_is_collected_as_tilde(
    fleet_db: sqlite3.Connection, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/home/user")
    project = claude_home / "projects" / "-home-user"
    project.mkdir(parents=True)
    line = {
        "type": "user",
        "uuid": "u1",
        "timestamp": "2026-11-20T09:00:00Z",
        "cwd": "/home/user",
        "message": {"content": "placeholder"},
    }
    (project / "s1.jsonl").write_text(json.dumps(line) + "\n")
    collect_files(fleet_db, claude(claude_home), "desk")
    (attrs,) = fleet_db.execute(
        "SELECT attrs FROM events WHERE name = 'session.started'"
    ).fetchone()
    assert json.loads(attrs)["vigil.project"] == "~"


# The store stays open between passes.


class Opens:
    """Opens the store at `db`, and keeps every connection it made."""

    def __init__(self, db: Path) -> None:
        self.db = db
        self.made: list[sqlite3.Connection] = []
        self.threads: set[int] = set()

    def __call__(self) -> sqlite3.Connection:
        conn = open_store(self.db)
        self.made.append(conn)
        self.threads.add(threading.get_ident())
        return conn


def is_closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_the_passes_open_the_store_once(stepped: Stepped, claude_home: Path) -> None:
    path = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    opens = stepped.passes.store = Opens(stepped.db)
    stepped.sweep()
    stepped.until(5)
    append_tool_call(path, "t9", "Grep")
    stepped.until(10)
    stepped.passes.flush_drift(everything=True)
    assert stepped.count("tool.started") == 2
    assert len(opens.made) == 1
    stepped.passes.close()
    assert is_closed(opens.made[0])


def test_a_pass_that_fails_closes_the_store_and_the_next_opens_it_again(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    opens = stepped.passes.store = Opens(stepped.db)
    stepped.until(2)
    real = collector.collect_live

    def broken(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(collector, "collect_live", real)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(collector, "collect_live", broken)
    with pytest.raises(sqlite3.OperationalError):
        stepped.passes.live()
    assert len(opens.made) == 1 and is_closed(opens.made[0])
    append_tool_call(path, "t9", "Grep")
    stepped.until(4)
    assert len(opens.made) == 2 and stepped.count("tool.started") == 2


def test_a_pass_leaves_no_transaction_open(
    stepped: Stepped, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_registry(claude_home, SESSION)
    stepped.until(1)
    real = collector.collect_live

    def unfinished(conn: sqlite3.Connection, *args: Any, **kwargs: Any) -> Any:
        result = real(conn, *args, **kwargs)
        conn.execute("INSERT INTO meta (key, value) VALUES ('left-open', '1')")
        return result

    monkeypatch.setattr(collector, "collect_live", unfinished)
    before = stepped.count("session.started")
    stepped.passes.live()
    # As when the pass closed its connection: what it did not commit is gone, and nobody waits.
    with closing(sqlite3.connect(stepped.db, timeout=0)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert other.execute("SELECT 1 FROM meta WHERE key = 'left-open'").fetchone() is None
        other.execute("ROLLBACK")
    assert stepped.count("session.started") == before


def test_a_store_that_was_deleted_is_made_again_by_the_next_pass(
    stepped: Stepped, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=2)
    write_registry(claude_home, SESSION)
    opens = stepped.passes.store = Opens(stepped.db)
    stepped.until(2)
    assert stepped.count("tool.started") == 1
    for file in stepped.db.parent.glob("fleet.db*"):
        file.unlink()
    append_tool_call(path, "t9", "Grep")
    stepped.until(4)
    assert len(opens.made) == 2 and is_closed(opens.made[0])
    # The new store knows nothing of the transcript, which is read from its start.
    assert stepped.db.is_file() and stepped.count("tool.started") == 2


def test_run_opens_the_store_once_in_one_thread_and_closes_it_when_cancelled(loop: Loop) -> None:
    path = install_one_transcript(loop.claude_home, lines=2)
    write_registry(loop.claude_home, SESSION)
    opens = loop.store = Opens(loop.db)

    async def body() -> None:
        await until(lambda: loop.count("tool.started") == 1)
        await loop.passes(5)
        append_tool_call(path, "t9", "Grep")
        await until(lambda: loop.count("tool.started") == 2)
        assert len(opens.made) == 1 and open_files(loop.db)

    loop.run(body)  # which checks that no file of the store is left open
    assert len(opens.made) == 1 and len(opens.threads) == 1
    assert opens.threads != {threading.get_ident()}


# The files that tool calls used.


class Kept:
    """A `TouchKeeper` that remembers what it was given, and in which thread."""

    def __init__(self) -> None:
        self.touches: list[Touch] = []
        self.threads: set[str] = set()
        self.fails = False
        self.closed = 0
        self.filled = {"claude-code"}

    def since(self) -> datetime:
        return T0 - timedelta(days=30)

    def is_filled(self, harness: str) -> bool:
        self.threads.add(threading.current_thread().name)
        return harness in self.filled

    def set_filled(self, harness: str) -> None:
        self.threads.add(threading.current_thread().name)
        self.filled.add(harness)

    def add(self, touches: Iterable[Touch]) -> None:
        self.threads.add(threading.current_thread().name)
        if self.fails:
            raise sqlite3.OperationalError("placeholder: /home/user/marked-path")
        self.touches += touches

    def close(self) -> None:
        self.threads.add(threading.current_thread().name)
        self.closed += 1


def append_read(path: Path, call_id: str) -> None:
    call = {"type": "tool_use", "id": call_id, "name": "Read", "input": {"file_path": "a.py"}}
    with path.open("ab") as handle:
        handle.write(_line("assistant", f"u-{call_id}", message={"content": [call]}))


def append_result(path: Path, call_id: str) -> None:
    done = {"type": "tool_result", "tool_use_id": call_id, "content": "1\tplaceholder"}
    with path.open("ab") as handle:
        handle.write(_line("user", f"r-{call_id}", message={"content": [done]}))


def test_the_loop_keeps_the_files_a_live_session_uses(loop: Loop) -> None:
    path = install_one_transcript(loop.claude_home, 1)
    write_registry(loop.claude_home, SESSION)
    kept = Kept()
    loop.touches = kept

    async def body() -> None:
        append_read(path, "a1")
        await until(lambda: [touch.ok for touch in kept.touches] == [None])
        append_result(path, "a1")
        await until(lambda: [touch.ok for touch in kept.touches] == [None, True])
        assert kept.closed == 0

    loop.run(body)
    assert {(touch.path, touch.call_id) for touch in kept.touches} == {
        ("/home/user/src/app/a.py", "a1")
    }
    assert kept.touches[1].last_line == 1
    assert kept.closed == 1
    assert len(kept.threads) == 1 and kept.threads.pop().startswith("vigil-collector")


def test_events_go_on_when_touches_cannot_be_kept(
    loop: Loop, caplog: pytest.LogCaptureFixture
) -> None:
    path = install_one_transcript(loop.claude_home, 1)
    write_registry(loop.claude_home, SESSION)
    kept = Kept()
    kept.fails = True
    loop.touches = kept

    async def body() -> None:
        append_read(path, "a1")
        await until(lambda: loop.count("tool.started") == 1)
        kept.fails = False
        append_read(path, "a2")
        await until(lambda: [touch.call_id for touch in kept.touches] == ["a2"])

    loop.run(body)
    assert "cannot keep touches: OperationalError" in caplog.text
    assert "marked-path" not in caplog.text


def test_a_sweep_keeps_them_too(fleet_db: sqlite3.Connection, claude_home: Path) -> None:
    path = install_one_transcript(claude_home, 1)
    append_read(path, "a1")
    kept = Kept()
    collect_files(fleet_db, claude(claude_home), "desk", touches=kept)
    collect_files(fleet_db, claude(claude_home), "desk", touches=kept)
    assert [touch.call_id for touch in kept.touches] == ["a1"]


# What was read before touches were kept.


@pytest.fixture
def unfilled(loop: Loop) -> Kept:
    """A new keeper, beside a store that already has the events of a session that read files."""
    path = install_one_transcript(loop.claude_home, 1)
    for number in range(6):
        append_read(path, f"a{number}")
        append_result(path, f"a{number}")
    with closing(open_store(loop.db)) as conn:
        collect_files(conn, claude(loop.claude_home), "desk")
    kept = loop.touches = Kept()
    kept.filled = set()
    return kept


@pytest.mark.parametrize("limit", [collector.READ_LIMIT, 1])
def test_what_was_read_before_is_read_again_once_for_its_files(
    loop: Loop, unfilled: Kept, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    monkeypatch.setattr(collector, "READ_LIMIT", limit)
    before = loop.count("tool.started")

    async def body() -> None:
        await until(lambda: unfilled.filled == {"claude-code"})
        done = {touch.call_id for touch in unfilled.touches if touch.ok}
        assert done == {f"a{number}" for number in range(6)}
        told = len(unfilled.touches)
        loop.scanned.set()
        await until(lambda: loop.sweeps == 2)
        await loop.passes(5)
        assert len(unfilled.touches) == told

    loop.run(body)
    assert loop.count("tool.started") == before == 6
    assert len(unfilled.threads) == 1  # that of the passes


def test_a_keeper_that_is_filled_gets_nothing_twice(loop: Loop, unfilled: Kept) -> None:
    unfilled.filled = {"claude-code"}

    async def body() -> None:
        await until(lambda: loop.sweeps == 1)
        await loop.passes(5)

    loop.run(body)
    assert unfilled.touches == []


def test_a_file_older_than_what_is_kept_is_not_read_again(
    loop: Loop, unfilled: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    (path,) = (loop.claude_home / "projects").glob("*/*.jsonl")
    old = (unfilled.since() - timedelta(days=1)).timestamp()
    os.utime(path, (old, old))
    with closing(open_store(loop.db)) as conn:
        collect_files(conn, claude(loop.claude_home), "desk")  # it was seen at that time

    async def body() -> None:
        await until(lambda: unfilled.filled == {"claude-code"})

    loop.run(body)
    assert unfilled.touches == []


def test_a_keeper_that_fails_is_filled_at_the_next_start(
    loop: Loop, unfilled: Kept, caplog: pytest.LogCaptureFixture
) -> None:
    unfilled.fails = True

    async def body() -> None:
        await until(lambda: "cannot keep touches: OperationalError" in caplog.text)
        await loop.passes(5)

    loop.run(body)
    assert unfilled.filled == set()
    assert "marked-path" not in caplog.text


def test_one_unreadable_file_does_not_stop_the_filling(
    loop: Loop, unfilled: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    (path,) = (loop.claude_home / "projects").glob("*/*.jsonl")
    other = path.with_name("00000000-0000-4000-8000-000000000000.jsonl")
    other.write_bytes(path.read_bytes())
    with closing(open_store(loop.db)) as conn:
        collect_files(conn, claude(loop.claude_home), "desk")
    parse = ClaudeCode.parse

    def failing(self: ClaudeCode, source: Source, *args: Any, **kwargs: Any) -> Any:
        if source.path == other:
            raise PermissionError("placeholder")
        return parse(self, source, *args, **kwargs)

    monkeypatch.setattr(ClaudeCode, "parse", failing)

    async def body() -> None:
        await until(lambda: unfilled.filled == {"claude-code"})

    loop.run(body)
    assert {touch.session for touch in unfilled.touches} == {SESSION}
