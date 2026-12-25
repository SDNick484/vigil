"""The analysis cache (analysis plan, Task 6): `session_analysis` rows keyed on a fingerprint of
the transcript and its subagent files."""

import dataclasses
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import vigil.analysis.cache
import vigil.analysis.records
from tests.conftest import MAIN, freeze_tree, thaw_tree
from vigil.analysis import FORMAT, analyze_session, fingerprint, load_report
from vigil.harness.adapters import claude_code
from vigil.index.queries import SessionRow, get_session
from vigil.index.scanner import scan


@pytest.fixture
def home(index_db: sqlite3.Connection, analysis_home: Path) -> Path:
    """The frozen Claude home, with the analysis fixtures scanned into `index_db`."""
    claude_home = analysis_home.parents[1]
    scan(index_db, claude_code(claude_home))
    return claude_home


@pytest.fixture
def row(index_db: sqlite3.Connection, home: Path) -> SessionRow:
    found = get_session(index_db, MAIN)
    assert found is not None
    return found


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every path `load_report` analyses, in order."""
    seen: list[Path] = []

    def counting(path: Path) -> dict[str, Any]:
        seen.append(path)
        return analyze_session(path)

    monkeypatch.setattr(vigil.analysis.cache, "analyze_session", counting)
    return seen


def stored(conn: sqlite3.Connection, session_id: str = MAIN) -> sqlite3.Row | None:
    found: sqlite3.Row | None = conn.execute(
        "SELECT format, fingerprint, computed_at, report FROM session_analysis "
        "WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    return found


def changed(home: Path, change: Callable[[], object]) -> None:
    """Make a change to the frozen Claude home, as a running session would."""
    thaw_tree(home)
    change()
    freeze_tree(home)


def touch(path: Path) -> None:
    """Move `path`'s modification time on by one second, leaving its size and bytes alone."""
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))


def append(path: Path, data: bytes) -> None:
    with path.open("ab") as handle:
        handle.write(data)


def snapshot(root: Path) -> dict[str, tuple[int, int, int, bytes | None]]:
    """Each path under `root` with its mode, size, modification time and (files) bytes."""
    found: dict[str, tuple[int, int, int, bytes | None]] = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        data = path.read_bytes() if path.is_file() else None
        found[str(path.relative_to(root))] = (
            info.st_mode,
            info.st_size,
            info.st_mtime_ns,
            data,
        )
    return found


def test_cache_miss_then_hit(
    index_db: sqlite3.Connection, row: SessionRow, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(row.transcript_path)
    first = load_report(index_db, row)
    assert first == analyze_session(path)
    saved = stored(index_db)
    assert saved is not None
    assert saved["format"] == FORMAT
    assert saved["fingerprint"] == fingerprint(path)
    assert json.loads(saved["report"]) == first

    def boom(path: Path) -> dict[str, Any]:
        raise AssertionError("analysed on a cache hit")

    monkeypatch.setattr(vigil.analysis.cache, "analyze_session", boom)
    assert load_report(index_db, row) == first


def test_cache_stale_after_append(
    index_db: sqlite3.Connection, row: SessionRow, home: Path, calls: list[Path]
) -> None:
    """Review Focus 1: a running session finishes its half-written last line; the next call
    recomputes because the fingerprint changed."""
    path = Path(row.transcript_path)
    before = load_report(index_db, row)
    assert before["source"]["partial_last_line"] is True
    old = fingerprint(path)

    changed(home, lambda: append(path, b'tten"}}\n'))

    assert fingerprint(path) != old
    after = load_report(index_db, row)
    assert calls == [path, path]
    assert after["source"]["partial_last_line"] is False
    assert after == analyze_session(path)
    saved = stored(index_db)
    assert saved is not None
    assert saved["fingerprint"] == fingerprint(path)
    assert json.loads(saved["report"]) == after


def test_cache_stale_after_subagent_change(
    index_db: sqlite3.Connection, row: SessionRow, home: Path, calls: list[Path]
) -> None:
    path = Path(row.transcript_path)
    agent = path.with_suffix("") / "subagents" / "agent-aaaa1111.jsonl"
    load_report(index_db, row)
    old = fingerprint(path)

    changed(home, lambda: touch(agent))

    assert fingerprint(path) != old
    load_report(index_db, row)
    assert len(calls) == 2


def test_cache_stale_after_subagent_added(
    index_db: sqlite3.Connection, row: SessionRow, home: Path, calls: list[Path]
) -> None:
    path = Path(row.transcript_path)
    folder = path.with_suffix("") / "subagents"
    before = load_report(index_db, row)
    assert before["source"]["subagent_files"] == 2

    changed(
        home, lambda: shutil.copy(folder / "agent-aaaa1111.jsonl", folder / "agent-cccc3333.jsonl")
    )

    after = load_report(index_db, row)
    assert len(calls) == 2
    assert after["source"]["subagent_files"] == 3


def test_cache_stale_after_format_change(
    index_db: sqlite3.Connection,
    row: SessionRow,
    calls: list[Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = Path(row.transcript_path)
    load_report(index_db, row)
    old = fingerprint(path)

    monkeypatch.setattr(vigil.analysis.records, "FORMAT", FORMAT + 1)

    assert fingerprint(path) != old
    load_report(index_db, row)
    assert len(calls) == 2
    saved = stored(index_db)
    assert saved is not None
    assert saved["format"] == FORMAT + 1
    assert saved["fingerprint"] == fingerprint(path)


def test_cache_stale_after_format_change_alone(
    index_db: sqlite3.Connection,
    row: SessionRow,
    calls: list[Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row whose `format` is old is a miss even when its fingerprint matches."""
    load_report(index_db, row)
    with index_db:
        index_db.execute("UPDATE session_analysis SET format = ?", (FORMAT - 1,))
    load_report(index_db, row)
    assert len(calls) == 2
    saved = stored(index_db)
    assert saved is not None
    assert saved["format"] == FORMAT


@pytest.mark.parametrize(
    "change",
    [
        "append transcript",
        "touch transcript",
        "touch subagent",
        "touch meta",
        "add subagent",
        "add meta",
        "remove meta",
    ],
)
def test_fingerprint_changes(home: Path, row: SessionRow, change: str) -> None:
    path = Path(row.transcript_path)
    folder = path.with_suffix("") / "subagents"
    old = fingerprint(path)
    assert fingerprint(path) == old
    actions: dict[str, Callable[[], object]] = {
        "append transcript": lambda: append(path, b"\n"),
        "touch transcript": lambda: touch(path),
        "touch subagent": lambda: touch(folder / "agent-bbbb2222.jsonl"),
        "touch meta": lambda: touch(folder / "agent-bbbb2222.meta.json"),
        "add subagent": lambda: (folder / "agent-new.jsonl").write_text(""),
        "add meta": lambda: (folder / "agent-new.meta.json").write_text("{}"),
        "remove meta": lambda: (folder / "agent-aaaa1111.meta.json").unlink(),
    }
    changed(home, actions[change])
    assert fingerprint(path) != old


def test_fingerprint_ignores_other_files(home: Path, row: SessionRow) -> None:
    """Only the transcript, `agent-*.jsonl` and `agent-*.meta.json` count."""
    path = Path(row.transcript_path)
    folder = path.with_suffix("") / "subagents"
    old = fingerprint(path)

    def others() -> None:
        (folder / "notes.txt").write_text("x")
        (path.with_suffix("") / "other.jsonl").write_text("x")
        touch(path.parent / "55555555-5555-4555-8555-555555555555.jsonl")

    changed(home, others)
    assert fingerprint(path) == old


def test_cache_survives_unwritable_index(
    index_db: sqlite3.Connection, row: SessionRow, tmp_path: Path
) -> None:
    index = tmp_path / "data" / "index.db"
    readonly = sqlite3.connect(f"file:{index}?mode=ro", uri=True)
    try:
        report = load_report(readonly, row)
    finally:
        readonly.close()
    assert report == analyze_session(Path(row.transcript_path))
    assert stored(index_db) is None


@pytest.mark.parametrize("bad", ["[]", "not json", '"text"', "null"])
def test_cache_bad_row_is_a_miss(
    index_db: sqlite3.Connection, row: SessionRow, calls: list[Path], bad: str
) -> None:
    with index_db:
        index_db.execute(
            "INSERT INTO session_analysis (session_id, format, fingerprint, computed_at, report) "
            "VALUES (?, ?, ?, ?, ?)",
            (MAIN, FORMAT, fingerprint(Path(row.transcript_path)), "2026-11-20T10:00:00", bad),
        )
    report = load_report(index_db, row)
    assert len(calls) == 1
    assert report == analyze_session(Path(row.transcript_path))
    saved = stored(index_db)
    assert saved is not None
    assert json.loads(saved["report"]) == report


def test_cascade_delete(index_db: sqlite3.Connection, row: SessionRow) -> None:
    load_report(index_db, row)
    assert stored(index_db) is not None
    with index_db:
        index_db.execute("DELETE FROM sessions WHERE session_id = ?", (MAIN,))
    assert stored(index_db) is None


def test_claude_home_untouched(index_db: sqlite3.Connection, row: SessionRow, home: Path) -> None:
    before = snapshot(home)
    load_report(index_db, row)
    load_report(index_db, row)
    assert snapshot(home) == before


def test_missing_transcript(index_db: sqlite3.Connection, row: SessionRow, home: Path) -> None:
    gone = dataclasses.replace(row, transcript_path=str(home / "projects" / "nowhere.jsonl"))
    with pytest.raises(OSError):
        fingerprint(Path(gone.transcript_path))
    with pytest.raises(OSError):
        load_report(index_db, gone)
    assert stored(index_db) is None
