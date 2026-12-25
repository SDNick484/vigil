"""The two ways of watching (`vigil.mounts`, `vigil.web.watcher`). The mount table is faked, and
the polling mode runs on a clock and a sleep of its own, so nothing here depends on the machine."""

import asyncio
import os
import platform
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from watchfiles import Change

from tests.conftest import freeze_tree, thaw_tree
from tests.test_fleet_collector import append_tool_call, install_one_transcript, write_registry
from vigil import mounts
from vigil.harness.adapters import claude_code
from vigil.index.db import connect
from vigil.index.scanner import ScanStats
from vigil.web import watcher

SESSION = "11111111-1111-4111-8111-111111111111"
DRIVE = r"rw,aname=drvfs;path=C:\;uid=1000;gid=1000"


def line(point: Path | str, fstype: str, options: str = "rw", number: int = 30) -> str:
    """A line of `/proc/self/mountinfo` for a mount at `point`."""
    where = str(point).replace(" ", "\\040")
    return f"{number} 1 0:{number} / {where} rw,noatime shared:1 - {fstype} source {options}\n"


@pytest.fixture
def table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Fake the mount table: `/` is ext4, and each (point, type) given is mounted on top."""
    path = tmp_path / "mountinfo"
    monkeypatch.setattr(mounts, "MOUNTINFO", path)

    def write(*mounted: tuple[Path, str]) -> None:
        lines = [line("/", "ext4", number=1)]
        lines += [
            line(point, fstype, DRIVE, number) for number, (point, fstype) in enumerate(mounted, 2)
        ]
        path.write_text("".join(lines))

    write()
    return write


def release(monkeypatch: pytest.MonkeyPatch, kernel: str) -> None:
    real = platform.uname()
    monkeypatch.setattr(platform, "uname", lambda: real._replace(release=kernel))


def test_a_native_filesystem_waits_for_notifications(
    table: Callable[..., None], tmp_path: Path
) -> None:
    mode = mounts.watch_mode(tmp_path / "claude")
    assert not mode.narrow
    assert "ext4" in mode.reason


@pytest.mark.parametrize("fstype", ["9p", "drvfs"])
def test_a_windows_drive_is_polled(table: Callable[..., None], tmp_path: Path, fstype: str) -> None:
    drive = tmp_path / "a drive"
    (drive / "claude" / "projects").mkdir(parents=True)
    table((drive, fstype))
    mode = mounts.watch_mode(drive / "claude")
    assert mode.narrow
    assert fstype in mode.reason
    # The path says nothing: a folder beside the mount point is on the disk below.
    assert not mounts.watch_mode(tmp_path / "a drive not mounted").narrow


def test_virtiofs_is_polled_under_wsl_only(
    table: Callable[..., None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table((tmp_path, "virtiofs"))
    release(monkeypatch, "6.1.0-microsoft-standard-WSL2")
    assert mounts.watch_mode(tmp_path).narrow
    release(monkeypatch, "6.1.0-gentoo")
    assert not mounts.watch_mode(tmp_path).narrow


def test_a_symlink_counts_as_where_it_leads(table: Callable[..., None], tmp_path: Path) -> None:
    drive = tmp_path / "drive"
    (drive / "claude").mkdir(parents=True)
    (tmp_path / "link").symlink_to(drive / "claude")
    table((drive, "9p"))
    assert mounts.watch_mode(tmp_path / "link").narrow


def test_a_home_that_does_not_exist_yet_counts_as_where_it_would_be_made(
    table: Callable[..., None], tmp_path: Path
) -> None:
    table((tmp_path, "9p"))
    assert mounts.watch_mode(tmp_path / "not" / "yet").narrow


def test_the_deepest_and_latest_mount_counts(table: Callable[..., None], tmp_path: Path) -> None:
    table((tmp_path, "9p"), (tmp_path / "disk", "ext4"))
    assert not mounts.watch_mode(tmp_path / "disk" / "claude").narrow
    table((tmp_path, "ext4"), (tmp_path, "9p"))
    assert mounts.watch_mode(tmp_path).narrow


def test_no_mount_table_waits_for_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mounts, "MOUNTINFO", tmp_path / "absent")
    mode = mounts.watch_mode(tmp_path)
    assert not mode.narrow
    assert "could not be read" in mode.reason


def test_what_the_watch_library_does_by_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    release(monkeypatch, "6.1.0-microsoft-standard-WSL2")
    assert mounts.library_polls({})
    assert not mounts.library_polls({"WATCHFILES_FORCE_POLLING": "false"})
    release(monkeypatch, "6.1.0-gentoo")
    assert not mounts.library_polls({})
    assert mounts.library_polls({"WATCHFILES_FORCE_POLLING": "1"})


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Stop(Exception):
    pass


def messages(db: Path) -> int:
    conn = connect(db)
    try:
        row = conn.execute(
            "SELECT message_count FROM sessions WHERE session_id = ?", (SESSION,)
        ).fetchone()
        return 0 if row is None else int(row[0])
    finally:
        conn.close()


def run_polling(
    home: Path,
    db: Path,
    after_pass: Callable[[int], bool],
    **options: Any,
) -> list[ScanStats]:
    """Run the watcher in the polling mode. `after_pass(n)` runs before pass `n`, from 1, and
    returns True to stop."""
    clock = Clock()
    scans: list[ScanStats] = []
    passes = 0

    async def sleep(seconds: float) -> None:
        nonlocal passes
        clock.now += seconds
        passes += 1
        if after_pass(passes):
            raise Stop

    async def main() -> None:
        await watcher.run(
            lambda: connect(db),
            claude_code(home),
            on_scan=scans.append,
            clock=clock,
            sleep=sleep,
            **options,
        )

    with pytest.raises(Stop):
        asyncio.run(main())
    return scans


def test_polling_indexes_a_new_line_within_two_passes(
    table: Callable[..., None],
    claude_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_watch(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the library's watch was started")

    monkeypatch.setattr(watcher, "awatch", no_watch)
    table((tmp_path, "9p"))
    path = install_one_transcript(claude_home, 2, session=SESSION)
    write_registry(claude_home, SESSION)
    db = tmp_path / "index.db"
    seen: list[int] = []

    def after_pass(number: int) -> bool:
        seen.append(messages(db))
        if number == 2:
            append_tool_call(path, "t9", "Read")
        return number == 4

    scans = run_polling(claude_home, db, after_pass)
    # Appended before pass 2 looks, and indexed by the time pass 4 is due.
    assert seen[3] == seen[0] + 1
    # The scan at the start, and one for the line: an unchanged file is not scanned again.
    assert [stats.files_seen for stats in scans] == [1, 1]


def test_polling_leaves_sessions_that_are_not_running_to_the_full_scan(
    table: Callable[..., None], claude_home: Path, tmp_path: Path
) -> None:
    table((tmp_path, "9p"))
    path = install_one_transcript(claude_home, 2, session=SESSION)
    db = tmp_path / "index.db"
    seen: list[int] = []

    def after_pass(number: int) -> bool:
        seen.append(messages(db))
        if number == 1:
            append_tool_call(path, "t9", "Read")
        return number == 6

    run_polling(claude_home, db, after_pass, poll_every=1.0, rescan_every=4.0)
    assert seen == [seen[0]] * 4 + [seen[0] + 1] * 2


def test_a_session_that_ends_is_looked_at_once_more(claude_home: Path) -> None:
    path = install_one_transcript(claude_home, 2, session=SESSION)
    registry = write_registry(claude_home, SESSION)
    live = watcher.LiveFiles(claude_code(claude_home), Clock())
    assert live.changed() == [path]
    assert live.changed() == []
    append_tool_call(path, "t9", "Read")
    registry.unlink()
    freeze_tree(claude_home)
    assert live.changed() == [path]
    thaw_tree(claude_home)
    append_tool_call(path, "t10", "Read")
    assert live.changed() == []


def test_a_transcript_that_is_not_there_yet_is_searched_for_less_and_less(
    claude_home: Path,
) -> None:
    write_registry(claude_home, SESSION)
    (claude_home / "projects").mkdir()
    clock = Clock()
    live = watcher.LiveFiles(claude_code(claude_home), clock, first_wait=1.0)
    assert live.changed() == []  # searched; next in 1 s
    clock.now += 1.0
    assert live.changed() == []  # searched; next in 2 s
    path = install_one_transcript(claude_home, 2, session=SESSION)
    clock.now += 1.0
    assert live.changed() == []
    clock.now += 1.0
    assert live.changed() == [path]


def test_a_new_state_searches_at_once_and_a_moved_file_is_found(claude_home: Path) -> None:
    write_registry(claude_home, SESSION, "idle")
    (claude_home / "projects").mkdir()
    live = watcher.LiveFiles(claude_code(claude_home), Clock(), first_wait=60.0)
    assert live.changed() == []
    path = install_one_transcript(claude_home, 2, session=SESSION)
    write_registry(claude_home, SESSION, "busy", updated_at=datetime.now(UTC))
    assert live.changed() == [path]
    moved = claude_home / "projects" / "-home-user-src-other" / path.name
    moved.parent.mkdir()
    os.rename(path, moved)
    assert live.changed() == []  # gone from where it was
    assert live.changed() == [moved]


def test_a_failed_scan_is_tried_again(
    table: Callable[..., None], claude_home: Path, tmp_path: Path
) -> None:
    table((tmp_path, "9p"))
    path = install_one_transcript(claude_home, 2, session=SESSION)
    write_registry(claude_home, SESSION)
    db = tmp_path / "index.db"
    fail = False
    calls: list[int] = []

    def factory() -> sqlite3.Connection:
        calls.append(1)
        if fail:
            raise sqlite3.OperationalError("database is locked")
        return connect(db)

    number = 0

    async def sleep(seconds: float) -> None:
        nonlocal fail, number
        number += 1
        if number == 1:
            append_tool_call(path, "t9", "Read")
            fail = True
        elif number == 2:
            fail = False
        else:
            raise Stop

    with pytest.raises(Stop):
        asyncio.run(watcher.run(factory, claude_code(claude_home), sleep=sleep))
    assert messages(db) == 3
    assert len(calls) == 3


def test_notifications_index_a_new_line(
    table: Callable[..., None],
    claude_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = install_one_transcript(claude_home, 2, session=SESSION)
    db = tmp_path / "index.db"
    seen: list[int] = []

    async def fake_watch(*args: Any, **kwargs: Any) -> AsyncIterator[set[tuple[Change, str]]]:
        yield set()  # the watch is in place
        seen.append(messages(db))
        append_tool_call(path, "t9", "Read")
        yield {(Change.modified, str(path))}
        seen.append(messages(db))
        raise Stop

    monkeypatch.setattr(watcher, "awatch", fake_watch)
    with pytest.raises(Stop):
        asyncio.run(watcher.run(lambda: connect(db), claude_code(claude_home)))
    assert seen == [2, 3]


def test_notifications_scan_only_the_transcript_that_changed(
    table: Callable[..., None],
    claude_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = install_one_transcript(claude_home, 2, session=SESSION)
    other = install_one_transcript(claude_home, 2, session=SESSION.replace("1", "2"))
    agent = path.with_suffix("") / "subagents" / "agent-a1.jsonl"
    agent.parent.mkdir(parents=True)
    db = tmp_path / "index.db"
    scans: list[ScanStats] = []
    told: list[list[Path]] = []
    marks: list[int] = []

    async def fake_watch(*args: Any, **kwargs: Any) -> AsyncIterator[set[tuple[Change, str]]]:
        yield set()  # the watch is in place
        marks.append(len(scans))
        # A line of an agent: the index holds no such file.
        append_tool_call(agent, "a1", "Read")
        yield {(Change.added, str(agent))}
        marks.append(len(scans))
        append_tool_call(path, "t9", "Read")
        append_tool_call(agent, "a2", "Read")
        yield {(Change.modified, str(path)), (Change.modified, str(agent))}
        marks.append(len(scans))
        other.unlink()
        yield {(Change.deleted, str(other))}
        marks.append(len(scans))
        raise Stop

    monkeypatch.setattr(watcher, "awatch", fake_watch)
    with pytest.raises(Stop):
        asyncio.run(
            watcher.run(
                lambda: connect(db),
                claude_code(claude_home),
                on_scan=scans.append,
                on_change=told.append,
            )
        )
    assert marks == [2, 2, 3, 4]  # at start and once the watch is in place; none for the agent
    assert [stats.everything for stats in scans] == [True, True, False, True]
    assert scans[2].files_seen == 1 and scans[3].files_seen == 1
    assert [sorted(paths) for paths in told] == [[agent], sorted([path, agent])]
    assert messages(db) == 3


def test_a_change_named_by_a_path_outside_projects_scans_everything(
    table: Callable[..., None],
    claude_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = install_one_transcript(claude_home, 2, session=SESSION)
    elsewhere = tmp_path / "other name" / "projects" / path.parent.name / path.name
    scans: list[ScanStats] = []

    async def fake_watch(*args: Any, **kwargs: Any) -> AsyncIterator[set[tuple[Change, str]]]:
        yield set()
        append_tool_call(path, "t9", "Read")
        yield {(Change.modified, str(elsewhere))}
        raise Stop

    monkeypatch.setattr(watcher, "awatch", fake_watch)
    with pytest.raises(Stop):
        asyncio.run(
            watcher.run(
                lambda: connect(tmp_path / "index.db"),
                claude_code(claude_home),
                on_scan=scans.append,
            )
        )
    assert [stats.everything for stats in scans] == [True, True, True]
    assert messages(tmp_path / "index.db") == 3


def test_a_failed_scan_of_one_transcript_is_followed_by_one_of_everything(
    table: Callable[..., None],
    claude_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = install_one_transcript(claude_home, 2, session=SESSION)
    db = tmp_path / "index.db"
    scans: list[ScanStats] = []
    fail = False

    def factory() -> sqlite3.Connection:
        if fail:
            raise sqlite3.OperationalError("database is locked")
        return connect(db)

    async def fake_watch(*args: Any, **kwargs: Any) -> AsyncIterator[set[tuple[Change, str]]]:
        nonlocal fail
        yield set()
        fail = True
        append_tool_call(path, "t9", "Read")
        yield {(Change.modified, str(path))}
        fail = False
        yield set()  # a tick with no change
        raise Stop

    monkeypatch.setattr(watcher, "awatch", fake_watch)
    with pytest.raises(Stop):
        asyncio.run(watcher.run(factory, claude_code(claude_home), on_scan=scans.append))
    assert [stats.everything for stats in scans] == [True, True, True]
    assert messages(db) == 3


def test_polling_tells_which_transcripts_changed(
    table: Callable[..., None], claude_home: Path, tmp_path: Path
) -> None:
    table((tmp_path, "9p"))
    path = install_one_transcript(claude_home, 2, session=SESSION)
    write_registry(claude_home, SESSION)
    told: list[list[Path]] = []

    def after_pass(number: int) -> bool:
        if number == 2:
            append_tool_call(path, "t9", "Read")
        return number == 4

    scans = run_polling(claude_home, tmp_path / "index.db", after_pass, on_change=told.append)
    assert told == [[path]]
    # Only the scan at the start was one of everything.
    assert [stats.everything for stats in scans] == [True, False]
