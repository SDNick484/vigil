"""A transcript read a bounded number of bytes at a time: no event twice, no line skipped."""

import contextlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from tests.test_fleet_collector import (
    SESSION,
    _line,
    append_tool_call,
    count,
    install_agents,
    install_one_transcript,
    write_registry,
)
from vigil.fleet import collector
from vigil.fleet.collector import collect_files
from vigil.fleet.events import Event
from vigil.fleet.store import get_source, live_states, open_store, run_state
from vigil.harness import Source
from vigil.harness.adapters import claude_code
from vigil.harness.claude.events import discover, parse_source


def ids(events: list[Event]) -> list[str]:
    return [event.id for event in events]


def stored(conn: sqlite3.Connection) -> list[str]:
    return sorted(row[0] for row in conn.execute("SELECT id FROM events"))


def whole(source: Source) -> list[str]:
    return ids(parse_source(source, 0, machine="desk").events)


def in_parts(source: Source, limit: int) -> list[str]:
    offset = 0
    found: list[str] = []
    for _ in range(1000):
        parsed = parse_source(source, offset, machine="desk", limit=limit)
        found += ids(parsed.events)
        assert parsed.offset > offset or not parsed.more
        offset = parsed.offset
        if not parsed.more:
            return found
    raise AssertionError("the read never ended")


def wide_transcript(claude_home: Path) -> Path:
    """A transcript with characters of several bytes, a line that is not JSON, and a last line
    that is cut in the middle of a character."""
    path = install_one_transcript(claude_home, lines=1)
    with path.open("ab") as handle:
        for number in range(4):
            block = {"type": "tool_use", "id": f"w{number}", "name": "Read", "input": {"é漢": "😀"}}
            text = _line("assistant", f"u-w{number}", message={"content": [block]})
            handle.write(json.dumps(json.loads(text), ensure_ascii=False).encode() + b"\n")
        handle.write(b"not json\n")
        handle.write('{"type":"user","é'.encode()[:-1])
    return path


def test_every_limit_reads_the_same_events_once(claude_home: Path) -> None:
    path = wide_transcript(claude_home)
    (source,) = discover(claude_home)
    expected = whole(source)
    assert len(expected) == 5
    for limit in range(1, path.stat().st_size + 1):
        assert in_parts(source, limit) == expected, limit


def test_the_start_is_read_even_past_the_limit(claude_home: Path) -> None:
    path = install_one_transcript(claude_home, lines=3)
    path.write_bytes(b'{"type":"mode"}\n' * 20 + path.read_bytes())
    (source,) = discover(claude_home)
    first = parse_source(source, 0, machine="desk", limit=1)
    assert [event.name for event in first.events] == ["session.started"]
    assert first.more
    assert in_parts(source, 1) == whole(source)


def test_the_stored_offset_moves_on_until_the_end(
    fleet_db: sqlite3.Connection, claude_home: Path, tmp_path: Path
) -> None:
    path = install_one_transcript(claude_home, lines=8)
    offsets: list[int] = []
    for _ in range(20):
        stats = collect_files(fleet_db, claude_code(claude_home), "desk", limit=300)
        known = get_source(fleet_db, discover(claude_home)[0].key)
        assert known is not None
        offsets.append(known[2])
        if not stats.partial:
            break
    assert offsets == sorted(set(offsets))
    assert len(offsets) > 3 and offsets[-1] == path.stat().st_size
    assert collect_files(fleet_db, claude_code(claude_home), "desk", limit=300).files_read == 0
    with contextlib.closing(open_store(tmp_path / "whole.db")) as other:
        collect_files(other, claude_code(claude_home), "desk")
        assert stored(fleet_db) == stored(other)


def read_all(conn: sqlite3.Connection, claude_home: Path, limit: int = 300) -> None:
    for _ in range(100):
        if not collect_files(conn, claude_code(claude_home), "desk", limit=limit).partial:
            return
    raise AssertionError("the read never ended")


def calls(conn: sqlite3.Connection) -> Counter[str]:
    query = "SELECT attrs FROM events WHERE name = 'tool.started'"
    return Counter(json.loads(row[0])["gen_ai.tool.call.id"] for row in conn.execute(query))


@pytest.mark.parametrize("lines", [3, 12], ids=["shorter", "longer"])
def test_a_file_replaced_while_partly_read_is_read_from_the_start(
    fleet_db: sqlite3.Connection, claude_home: Path, lines: int
) -> None:
    path = install_one_transcript(claude_home, lines=8)
    assert collect_files(fleet_db, claude_code(claude_home), "desk", limit=600).partial
    new = [_line("user", "n-first", message={"content": "placeholder"})]
    for number in range(1, lines):
        block = {"type": "tool_use", "id": f"new{number}", "name": "Grep", "input": {}}
        new.append(_line("assistant", f"n{number}", message={"content": [block]}))
    path.write_bytes(b"".join(new))
    read_all(fleet_db, claude_home, 600)
    found = calls(fleet_db)
    assert {f"new{number}" for number in range(1, lines)} <= set(found)
    assert set(found.values()) == {1}


def test_a_file_cut_short_of_what_was_read_is_read_again(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    path = install_one_transcript(claude_home, lines=8)
    assert collect_files(fleet_db, claude_code(claude_home), "desk", limit=900).partial
    path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])
    read_all(fleet_db, claude_home)
    append_tool_call(path, "t9", "Grep")
    read_all(fleet_db, claude_home)
    assert calls(fleet_db)["t9"] == 1
    assert set(calls(fleet_db).values()) == {1}


def test_a_finished_agent_is_finished_only_once_read_whole(
    fleet_db: sqlite3.Connection, claude_home: Path
) -> None:
    transcript = install_one_transcript(claude_home, lines=2)
    (agent,) = install_agents(transcript, 1)
    for number in range(8):
        append_tool_call(agent, f"a{number}", "Read")

    def finishes() -> list[int]:
        found: list[int] = []
        for _ in range(100):
            stats = collect_files(fleet_db, claude_code(claude_home), "desk", limit=300)
            found.append(count(fleet_db, "agent.finished"))
            if not stats.partial:
                return found
        raise AssertionError("the read never ended")

    first = finishes()
    assert len(first) > 3 and set(first[:-1]) == {0} and first[-1] == 1
    # It runs on, and finishes again: that read is in parts too, and ends.
    for number in range(8):
        append_tool_call(agent, f"b{number}", "Read")
    second = finishes()
    assert len(second) > 3 and set(second[:-1]) == {1} and second[-1] == 2
    assert collect_files(fleet_db, claude_code(claude_home), "desk", limit=300).files_read == 0


def test_a_session_still_being_read_is_neither_ended_nor_idle(
    claude_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(collector, "READ_LIMIT", 300)
    install_one_transcript(claude_home, lines=12)
    registry = write_registry(claude_home, SESSION)
    db = tmp_path / "fleet.db"
    passes = collector._Passes(lambda: open_store(db), claude_code(claude_home), "desk")
    passes.start_sweep(passes.list_sources())
    passes.pending.clear()  # the sweep has not come to it: the live pass reads it first

    def state(conn: sqlite3.Connection) -> Any:
        row = run_state(conn, "desk", "claude-code", SESSION)
        assert row is not None
        return row.state, row.ended_at

    passes.live()
    assert [source.session for source in passes.pending] == [SESSION]
    with contextlib.closing(open_store(db)) as conn:
        assert state(conn) == ("running", None)
        assert [row.run for row in live_states(conn, "desk", "claude-code")] == [SESSION]
    # It leaves the registry with much still unread: no end until that is read.
    registry.unlink()
    passes.live()
    passes.live()
    with contextlib.closing(open_store(db)) as conn:
        assert state(conn)[1] is None
    for _ in range(100):
        if not passes.pending:
            break
        passes.sweep_slice()
    assert not passes.pending
    passes.live()
    passes.live()
    with contextlib.closing(open_store(db)) as conn:
        assert state(conn)[1] is not None
        assert count(conn, "tool.started") == 11
