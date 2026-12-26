"""`harness.antigravity.read_summaries`: whether an Antigravity CLI session waits for a person, from
a copy in memory of a database that is never opened in place. Every database here is made up."""

import contextlib
import os
import sqlite3
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.antigravity import AgyHome, prompt, response
from tests.conftest import VigilEnv
from tests.test_antigravity_service import client_of, wait_for
from tests.test_harness_antigravity_live import holding
from vigil.config import AntigravityConfig, Config, ConfigError, load_config
from vigil.harness import Harness, LiveRun
from vigil.harness.adapters import antigravity, others
from vigil.harness.antigravity import presence, summaries
from vigil.harness.antigravity.summaries import NAME, Summaries, started
from vigil.paths import config_path
from vigil.web.app import create_app

SECRET = "a made-up message"
SCHEMA = (
    "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, "
    "preview TEXT, has_waiting_steps NUMERIC)"
)
type Edit = Callable[[sqlite3.Connection], object]


def flags(**given: int | None) -> Edit:
    """Sets the flag of these conversations."""
    rows = [(name, SECRET, SECRET * 50, flag) for name, flag in given.items()]
    insert = "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?, ?)"
    return lambda conn: conn.executemany(insert, rows)


class Database:
    """A database that a program has open somewhere else, and copies of its files in `home`."""

    def __init__(self, home: AgyHome, folder: Path, *, schema: str = SCHEMA) -> None:
        self._home = home
        self._path = folder / NAME
        self.conn = sqlite3.connect(self._path)
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA wal_autocheckpoint = 0")
        self.write(lambda conn: conn.execute(schema))

    def write(self, *edits: Edit) -> None:
        for edit in edits:
            with self.conn:
                edit(self.conn)

    def checkpoint(self) -> None:
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def files(self) -> tuple[bytes, bytes]:
        return self._path.read_bytes(), self._path.with_name(NAME + "-wal").read_bytes()

    def copy(self) -> None:
        self.put(*self.files())

    def put(self, database: bytes, log: bytes) -> None:
        self._home.put(self._home.path / NAME, database)
        self._home.put(self._home.path / f"{NAME}-wal", log)


@pytest.fixture
def database(agy: AgyHome, tmp_path: Path) -> Iterator[Database]:
    made = Database(agy, tmp_path)
    yield made
    made.conn.close()


def named(reader: Summaries) -> set[str] | None:
    found = reader.waiting()
    return None if found is None else set(found)


def waiting(agy: AgyHome) -> set[str] | None:
    return named(Summaries(agy.path))


# Reading the copy.


def test_the_flag_is_read_from_the_database(agy: AgyHome, database: Database) -> None:
    database.write(flags(one=1, two=0, three=None))
    database.checkpoint()
    database.copy()
    assert database.files()[1] == b""
    assert waiting(agy) == {"one"}


def test_what_is_only_in_the_log_is_seen(agy: AgyHome, database: Database) -> None:
    database.write(flags(one=0))
    database.checkpoint()
    many = {f"c{number}": number % 2 for number in range(200)}
    database.write(flags(one=1), flags(**many))
    database.copy()
    assert waiting(agy) == {"one", *(name for name, flag in many.items() if flag)}
    database.write(flags(one=0), lambda conn: conn.execute("DELETE FROM conversation_summaries"))
    database.write(flags(two=1), lambda conn: conn.execute("PRAGMA incremental_vacuum"))
    database.copy()
    assert waiting(agy) == {"two"}


def test_a_log_that_started_anew_is_read_from_its_start(agy: AgyHome, database: Database) -> None:
    reader = Summaries(agy.path)
    for number in range(6):
        database.write(flags(one=number % 2), flags(two=(number + 1) % 2))
        if number == 3:
            # What the log held stays behind the new pages, and counts no more.
            database.conn.execute("PRAGMA wal_checkpoint(RESTART)")
            database.write(flags(one=1))
        database.copy()
        assert named(reader) == waiting(agy)
        assert named(reader) == ({"one"} if number % 2 else {"two"})


def test_a_transaction_that_was_not_finished_does_not_count(
    agy: AgyHome, database: Database
) -> None:
    database.write(flags(one=0))
    before = len(database.files()[1])
    database.write(flags(one=1, **{f"c{number}": 1 for number in range(100)}))
    image, log = database.files()
    page = 24 + 4096
    assert (len(log) - before) // page > 2
    reader = Summaries(agy.path)
    database.put(image, log[: before + page])
    assert named(reader) == set()
    database.put(image, log[: before + page + 100])  # a page half written
    assert named(reader) == set()
    database.put(image, log)
    found = named(reader)
    assert found is not None and "one" in found


def test_pages_that_were_taken_back_and_written_over_count_as_they_are_now(
    agy: AgyHome, database: Database
) -> None:
    """A transaction that ended with no commit leaves its pages, and the next goes over them under
    the same header."""
    database.write(flags(one=0))
    start = len(database.files()[1])
    image, log = database.files()
    database.write(flags(one=1))
    done = database.files()[1]
    # The same place held another page first, whose sum was right too.
    other = Summaries(agy.path)
    size, header = 4096, log[:32]
    big = header[:4] == struct.pack(">I", 0x377F0683)
    last = struct.unpack(">2I", log[-size - 8 : -size])
    head, body = struct.pack(">2I", 2, 0), bytes(size)
    total = summaries._checksum(head + body, big, last)
    stale = head + header[16:24] + struct.pack(">2I", *total) + body
    database.put(image, log + stale)
    assert named(other) == set()
    assert len(done) > start
    database.put(image, done)
    assert named(other) == {"one"}


def test_the_files_are_read_again_only_when_they_change(
    agy: AgyHome, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    database.write(flags(one=1))
    database.copy()
    reads: list[str] = []
    read = summaries._read
    monkeypatch.setattr(summaries, "_read", lambda path: reads.append(path.name) or read(path))  # type: ignore[func-returns-value]
    reader = Summaries(agy.path)
    assert [named(reader) for _ in range(3)] == [{"one"}] * 3
    assert reads == [NAME, f"{NAME}-wal"]
    time.sleep(0.01)
    database.write(flags(one=0))
    database.copy()
    assert named(reader) == set() and len(reads) == 4


# What is not certain is unknown.


def _changed(at: int) -> Callable[[bytes], bytes]:
    return lambda data: data[:at] + bytes([data[at] ^ 0xFF]) + data[at + 1 :]


@pytest.mark.parametrize(
    ("which", "change"),
    [
        (0, lambda data: b""),
        (0, lambda data: b"not a database" * 1000),
        (0, lambda data: data[:-100]),
        (0, _changed(17)),
        (1, lambda data: data[:20]),
        (1, _changed(0)),  # the magic number
        (1, _changed(20)),  # the header's salt
        (1, _changed(32 + 24 + 50)),  # the first page
        (1, _changed(-60)),  # the last one
    ],
)
def test_a_copy_that_does_not_add_up(
    agy: AgyHome, database: Database, which: int, change: Callable[[bytes], bytes]
) -> None:
    database.write(flags(one=0))
    database.checkpoint()
    database.write(flags(one=1))
    parts = list(database.files())
    parts[which] = change(parts[which])
    database.put(parts[0], parts[1])
    assert waiting(agy) is None


def test_no_database(agy: AgyHome) -> None:
    assert waiting(agy) is None


def test_a_journal_of_the_other_kind(agy: AgyHome, database: Database) -> None:
    database.write(flags(one=1))
    database.copy()
    agy.put(agy.path / f"{NAME}-journal", b"x")
    assert waiting(agy) is None


def test_a_file_that_is_too_large(
    agy: AgyHome, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    database.write(flags(one=1))
    database.copy()
    monkeypatch.setattr(summaries, "MAX_BYTES", 8192)
    assert waiting(agy) is None


@pytest.mark.parametrize(
    "schema",
    [
        SCHEMA.replace("has_waiting_steps", "waiting_steps"),
        SCHEMA.replace("conversation_summaries", "summaries"),
    ],
)
def test_a_schema_it_does_not_know(agy: AgyHome, tmp_path: Path, schema: str) -> None:
    made = Database(agy, tmp_path, schema=schema)
    made.copy()
    made.conn.close()
    assert waiting(agy) is None


@pytest.mark.parametrize("value", [2, "yes"])
def test_a_flag_it_does_not_know(agy: AgyHome, database: Database, value: object) -> None:
    database.write(flags(one=1))
    database.write(
        lambda conn: conn.execute("UPDATE conversation_summaries SET has_waiting_steps=?", (value,))
    )
    database.copy()
    assert waiting(agy) is None


def test_a_file_that_keeps_changing(
    agy: AgyHome, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    database.write(flags(one=1))
    database.copy()
    read = summaries._read
    changes = 0

    def slow(path: Path) -> bytes:
        nonlocal changes
        content = read(path)
        if changes:
            changes -= 1
            status = path.stat()
            os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns + 1_000_000))
        return content

    monkeypatch.setattr(summaries, "_read", slow)
    changes = 2
    assert waiting(agy) == {"one"}  # the second or third try finds it at rest
    changes = 99
    assert waiting(agy) is None


# What is opened.

_opened: list[str] = []
_watching = False


def _audit(event: str, args: tuple[object, ...]) -> None:
    if _watching and event in ("open", "sqlite3.connect"):
        _opened.append(f"{event}:{args[0]}")


@contextlib.contextmanager
def what_is_opened() -> Iterator[list[str]]:
    """Every file and database that Python opens meanwhile."""
    global _watching
    if _audit not in _hooks:
        sys.addaudithook(_audit)  # which cannot be taken away again
        _hooks.append(_audit)
    _opened.clear()
    _watching = True
    try:
        yield _opened
    finally:
        _watching = False


_hooks: list[object] = []


@pytest.fixture
def asking(agy: AgyHome, database: Database) -> Iterator[AgyHome]:
    """An open session, by this process, that waits for a person."""
    agy.transcript("one", prompt(0, 0), response(1, 1, "run_command"))
    lock = agy.presence("one")
    database.write(flags(one=1))
    database.copy()
    with holding(lock):
        yield agy


def test_with_the_setting_off_the_file_is_not_opened(asking: AgyHome) -> None:
    (harness,) = others(Config(antigravity=AntigravityConfig(home=asking.path)))
    assert harness.capabilities.waiting == "unknown"
    with what_is_opened() as opened:
        runs = harness.live()
        for source in harness.sources():
            harness.parse(source, 0, machine="desk")
    assert runs is not None and runs["one"].state == "unknown"
    assert opened and not [one for one in opened if NAME in one or one.startswith("sqlite3")]


def test_with_it_on_only_a_copy_in_memory_is_opened(asking: AgyHome) -> None:
    config = Config(antigravity=AntigravityConfig(home=asking.path, read_summaries=True))
    (harness,) = others(config)
    assert harness.capabilities.waiting == "yes"
    with what_is_opened() as opened:
        runs = harness.live()
    assert runs is not None and runs["one"].state == "requires_action"
    assert [one for one in opened if one.startswith("sqlite3")] == ["sqlite3.connect::memory:"]
    assert len([one for one in opened if NAME in one]) == 2  # it and its log, to read their bytes
    assert {path.name for path in asking.path.glob("*.db*")} == {NAME, f"{NAME}-wal"}
    assert SECRET not in repr(harness)


# With the lock.


def live(harness: Harness, before: dict[str, LiveRun] | None = None) -> dict[str, LiveRun]:
    runs = harness.live(before)
    assert runs is not None
    return runs


def test_a_session_waits_until_it_is_answered(asking: AgyHome, database: Database) -> None:
    harness = antigravity(asking.path, read_summaries=True)
    first = live(harness)
    assert (first["one"].state, first["one"].waiting_on) == ("requires_action", None)
    assert live(harness, first) == first
    time.sleep(0.01)
    database.write(flags(one=0))
    database.copy()
    after = live(harness, first)
    assert after["one"].state == "unknown" and after["one"].at > first["one"].at


def test_a_flag_without_the_lock_means_nothing(agy: AgyHome, database: Database) -> None:
    agy.transcript("one", prompt(0, 0))
    agy.presence("one")
    database.write(flags(one=1))
    database.copy()
    harness = antigravity(agy.path, read_summaries=True)
    with what_is_opened() as opened:
        assert live(harness) == {}
    assert not [one for one in opened if NAME in one]


def test_a_flag_that_a_killed_process_left_means_nothing(asking: AgyHome) -> None:
    path = asking.path / "brain" / "one" / ".system_generated" / "logs" / "transcript.jsonl"
    begun = started(os.getpid())
    assert begun is not None
    os.utime(path, (begun - 60, begun - 60))
    harness = antigravity(asking.path, read_summaries=True)
    assert live(harness)["one"].state == "unknown"
    os.utime(path)
    assert live(harness)["one"].state == "requires_action"


def test_a_subagent_that_waits_makes_its_session_wait(asking: AgyHome, database: Database) -> None:
    asking.transcript("child", response(0, 0, "run_command"))
    asking.started("one", "child")
    database.write(flags(one=0, child=1, unrelated=1))
    database.copy()
    runs = live(antigravity(asking.path, read_summaries=True))
    assert {name: run.state for name, run in runs.items()} == {"one": "requires_action"}


def test_a_copy_that_cannot_be_read_leaves_the_session_open(asking: AgyHome) -> None:
    asking.put(asking.path / NAME, b"torn")
    assert live(antigravity(asking.path, read_summaries=True))["one"].state == "unknown"


def test_a_lock_that_names_no_process_says_nothing_of_the_flag(
    asking: AgyHome, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(presence, "held", lambda *_: {"one": -1})
    assert live(antigravity(asking.path, read_summaries=True))["one"].state == "unknown"


def test_when_a_process_started() -> None:
    before = time.time()
    with subprocess.Popen(["sleep", "30"]) as process:
        begun = started(process.pid)
        process.kill()
    assert begun is not None and abs(begun - before) < 2
    assert started(-1) is None


# The setting.


def test_the_setting_is_off_unless_it_is_true(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    for text, expected in (("", False), ("read_summaries = true\n", True)):
        path.write_text(f"[harness.antigravity]\n{text}")
        assert load_config(path).antigravity.read_summaries is expected
    path.write_text("[harness.antigravity]\nread_summaries = 1\n")
    with pytest.raises(ConfigError, match="read_summaries"):
        load_config(path)


def test_the_page_says_what_cannot_be_told_in_each_setting(tmp_path: Path) -> None:
    for reads, expected in ((False, ("antigravity",)), (True, ())):
        own = AntigravityConfig(home=tmp_path / "agy", read_summaries=reads)
        app = create_app(Config(claude_home=tmp_path, antigravity=own), start_watcher=False)
        assert app.state.vigil.no_waiting == expected


def test_the_live_page_hears_that_a_session_waits(
    asking: AgyHome, vigil_env_with_fleet: VigilEnv
) -> None:
    with config_path().open("a") as handle:
        handle.write(f'\n[harness.antigravity]\nhome = "{asking.path}"\nread_summaries = true\n')
    with client_of(create_app(load_config())) as client:

        def last() -> object:
            data = client.get("/api/v1/lanes").json()
            assert data["no_waiting"] == []
            lanes = [lane for lane in data["lanes"] if lane["run"] == "one"]
            return lanes[0]["segments"][-1] if lanes and lanes[0]["segments"] else None

        assert wait_for(lambda: isinstance(one := last(), dict) and not one["inferred"])
        found = last()
        assert isinstance(found, dict) and found["state"] == "requires_action"
