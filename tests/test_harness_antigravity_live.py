"""`vigil.harness.antigravity.presence`: which Antigravity CLI sessions are open."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.antigravity import AgyHome
from tests.conftest import FakeBin
from vigil.harness.antigravity import program
from vigil.harness.antigravity.adapter import Antigravity
from vigil.harness.antigravity.presence import LOCKS, held


@contextmanager
def holding(path: Path, *, flock: bool = False) -> Iterator[None]:
    """Hold a lock on `path`, as this process."""
    with path.open("r+b") as handle:
        (fcntl.flock if flock else fcntl.lockf)(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def table(*entries: str) -> str:
    return "".join(f"{number}: {entry} 0 EOF\n" for number, entry in enumerate(entries, 1))


def entry(
    path: Path, *, kind: str = "POSIX  ADVISORY  WRITE", pid: int = 77, device: str = ""
) -> str:
    status = path.stat()
    device = device or f"{os.major(status.st_dev):02x}:{os.minor(status.st_dev):02x}"
    return f"{kind} {pid} {device}:{status.st_ino}"


@pytest.mark.parametrize("flock", [False, True])
def test_a_session_is_open_while_its_lock_is_held(agy: AgyHome, flock: bool) -> None:
    paths = [agy.presence(name) for name in ("one", "two")]
    harness = Antigravity(agy.path)
    before = datetime.now(UTC)
    assert harness.live() == {}  # the files alone mean nothing
    with holding(paths[0], flock=flock):
        runs = harness.live()
        assert runs is not None and list(runs) == ["one"]
        assert (runs["one"].state, runs["one"].waiting_on) == ("unknown", None)
        assert runs["one"].pid == os.getpid()
        assert before <= runs["one"].at <= datetime.now(UTC)
        # Looking does not let go of it, as opening and closing the file here would.
        assert harness.live(runs) == runs
        # One that was closed since is opened anew, whatever its file's times say.
        closed = {"one": replace(runs["one"], state="idle", pid=0)}
        again = harness.live(closed)
        assert again is not None and again["one"].at > runs["one"].at
    assert harness.live(runs) == {}


def test_no_lock_file_needs_no_list_of_locks(agy: AgyHome) -> None:
    (agy.path / "presence").mkdir(parents=True)
    agy.put(agy.path / "presence" / "notes.txt", b"x")
    assert held(agy.path, Path("/nonexistent")) == {}


def test_a_list_that_cannot_be_read_is_not_none_open(agy: AgyHome) -> None:
    agy.presence("one")
    assert Antigravity(agy.path, Path("/nonexistent")).live() is None


def test_which_lines_say_that_a_lock_is_held(agy: AgyHome, tmp_path: Path) -> None:
    names = ("held", "waiting", "reading", "elsewhere", "nameless")
    paths = {name: agy.presence(name) for name in names}
    locks = tmp_path / "locks"
    locks.write_text(
        "nonsense\n1: POSIX  ADVISORY  WRITE x y:z:w 0 EOF\n"
        + table(
            entry(paths["held"]),
            entry(paths["waiting"], kind="-> POSIX  ADVISORY  WRITE"),
            entry(paths["reading"], kind="POSIX  ADVISORY  READ"),
            entry(paths["elsewhere"], device="fe:77", pid=2**22 + 1),
            entry(paths["nameless"], kind="OFDLCK ADVISORY  WRITE", pid=-1),
        )
    )
    found = held(agy.path, locks)
    assert found == {"held": 77, "nameless": -1}


def test_a_lock_listed_under_another_device_counts_when_its_process_has_the_file_open(
    agy: AgyHome, tmp_path: Path
) -> None:
    path = agy.presence("one")
    locks = tmp_path / "locks"
    locks.write_text(table(entry(path, device="fe:77", pid=os.getpid())))
    assert held(agy.path, locks) == {}
    with path.open("rb"):
        assert set(held(agy.path, locks) or {}) == {"one"}


def test_the_version_is_that_of_the_installed_program_only_when_it_is_the_one_that_runs(
    agy: AgyHome, fake_bin: FakeBin, monkeypatch: pytest.MonkeyPatch
) -> None:
    program._version.cache_clear()
    path = agy.presence("one")
    fake_bin.install("agy", stdout="1.6.9\n")
    with holding(path):
        (run,) = (Antigravity(agy.path).live() or {}).values()
        assert run.version is None and fake_bin.calls("agy") == []
        same = os.path.samefile
        exe = f"/proc/{os.getpid()}/exe"
        monkeypatch.setattr(os.path, "samefile", lambda a, b: b == exe or same(a, b))
        (run,) = (Antigravity(agy.path).live() or {}).values()
        assert run.version == "1.6.9"


def test_this_system_lists_its_locks() -> None:
    assert LOCKS.is_file()
