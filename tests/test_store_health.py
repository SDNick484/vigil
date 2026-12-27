"""Damaged databases: the check and the repair (`vigil.index.health`), and `vigil doctor --repair`.
The damage is real (`tests.conftest.break_index`)."""

import contextlib
import os
import socket
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import VigilEnv, break_index
from vigil import cli, paths, setup
from vigil.commands import doctor
from vigil.fleet.store import get_source, open_store, set_source
from vigil.index import health
from vigil.setup import Health
from vigil.touches.store import open_store as open_touches

KEY = "projects/-home-user-src-app/placeholder-7.jsonl"


def fleet_store(rows: int = 200) -> Path:
    path = paths.fleet_path()
    with contextlib.closing(open_store(path)) as conn:
        for number in range(rows):
            set_source(conn, KEY.replace("7", str(number)), number, number, number)
    return path


def sources(path: Path) -> list[tuple[object, ...]]:
    with contextlib.closing(open_store(path)) as conn:
        query = 'SELECT key, size, mtime_ns, "offset" FROM sources NOT INDEXED ORDER BY size'
        return [tuple(row) for row in conn.execute(query)]


def snapshot() -> dict[str, tuple[bytes, int]]:
    """Every file of vigil's data folder: what is in it, and when it was last written."""
    return {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(paths.data_dir().iterdir())
    }


def backups() -> list[Path]:
    return sorted(paths.data_dir().glob("*.bak*"))


@pytest.fixture
def damaged(vigil_env: VigilEnv) -> Path:
    """A fleet store with the damage that was seen."""
    path = fleet_store()
    break_index(path, "sources", KEY)
    return path


@pytest.fixture
def run(
    vigil_env: VigilEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[..., tuple[int, str]]:
    """Run `vigil doctor --repair` with no vigil on the port; `answer` is typed at its question."""
    monkeypatch.setattr(setup, "probe_health", lambda port, timeout=1.0: Health("free"))

    def run(*argv: str, answer: str | None = None) -> tuple[int, str]:
        def ask(question: str) -> str:
            assert answer is not None, "it asked"
            print(question)
            return answer

        monkeypatch.setattr("builtins.input", ask)
        code = cli.main(["doctor", "--repair", *argv])
        out, err = capsys.readouterr()
        return code, out + err

    return run


# The check --------------------------------------------------------------------------------


def test_the_damage_is_the_one_that_was_seen(damaged: Path) -> None:
    with contextlib.closing(open_store(damaged)) as conn:
        with pytest.raises(sqlite3.DatabaseError) as raised:
            get_source(conn, KEY)
        assert type(raised.value) is sqlite3.DatabaseError and health.is_damage(raised.value)
        assert get_source(conn, KEY.replace("7", "8")) == (8, 8, 8)


def test_the_check_finds_it_and_writes_nothing(damaged: Path) -> None:
    before = snapshot()
    found = health.check(damaged)
    assert 1 <= len(found) <= health.MAX_LINES
    assert "sqlite_autoindex_sources_1" in found[0]
    assert snapshot() == before


def test_a_sound_store_has_nothing_wrong(vigil_env: VigilEnv) -> None:
    path = fleet_store()
    before = snapshot()
    assert health.check(path) == []
    assert snapshot() == before
    with contextlib.closing(open_store(path)) as conn:  # while it is in use
        set_source(conn, "more", 1, 1, 1)
        assert health.check(path) == []


@pytest.mark.parametrize("content", [os.urandom(9000), b"not a database", b"SQLite format 3\0" * 9])
def test_a_file_that_is_no_database_is_damaged(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "fleet.db"
    path.write_bytes(content)
    assert len(health.check(path)) == 1


def test_what_it_says_is_cut_and_printable(vigil_env: VigilEnv) -> None:
    path = fleet_store(3000)
    content = bytearray(path.read_bytes())
    for page in range(8, len(content) // 4096):
        content[page * 4096 : page * 4096 + 200] = b"\xff\x1b" * 100
    path.write_bytes(content)
    found = health.check(path)
    assert 1 <= len(found) <= health.MAX_LINES
    assert all(line.isprintable() and 0 < len(line) <= health.MAX_LINE for line in found)


def test_whatever_byte_is_wrong_the_check_does_not_raise(vigil_env: VigilEnv) -> None:
    path = fleet_store(20)
    content = path.read_bytes()
    # The format of the schema, and then the header, the schema, and what follows it.
    for offset in (47, *range(0, 4096 * 2, 37)):
        broken = bytearray(content)
        broken[offset] ^= 0xFF
        path.write_bytes(broken)
        assert isinstance(health.check(path), list)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_a_file_that_may_not_be_read_cannot_be_checked(vigil_env: VigilEnv) -> None:
    path = fleet_store()
    path.chmod(0)
    with pytest.raises(health.CannotCheck):
        health.check(path)


def test_every_database_of_vigil_is_listed(vigil_env: VigilEnv) -> None:
    named = {
        value()
        for name, value in vars(paths).items()
        if name.endswith("_path") and value().suffix == ".db"
    }
    assert named == set(health.databases()) and len(named) >= 4


# vigil doctor -----------------------------------------------------------------------------


def test_doctor_names_the_damaged_file_and_changes_nothing(damaged: Path) -> None:
    before = snapshot()
    (check,) = doctor._stores()
    assert check.id == "store_fleet" and check.status == "problem"
    assert str(damaged) in check.message and "sqlite_autoindex_sources_1" in check.message
    assert check.fix is not None and "vigil doctor --repair" in check.fix
    assert snapshot() == before


CRASH = """
import os, sys
from pathlib import Path
from vigil.fleet.store import open_store, set_source
conn = open_store(Path(sys.argv[1]))
set_source(conn, "in the log", 1, 2, 3)
os._exit(1)
"""


def crash(path: Path) -> None:
    """Leave the log of a process that was killed beside the store."""
    subprocess.run([sys.executable, "-c", CRASH, str(path)], check=False)
    assert path.with_name("fleet.db-wal").stat().st_size > 0


def test_doctor_leaves_the_log_of_a_crash_as_it_is(damaged: Path) -> None:
    crash(damaged)
    before = snapshot()
    assert [check.status for check in doctor._stores()] == ["problem"]
    assert snapshot() == before


# vigil doctor --repair --------------------------------------------------------------------


@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_repair_backs_up_and_builds_the_indexes_again(
    damaged: Path, run: Callable[..., tuple[int, str]], mode: int
) -> None:
    damaged.chmod(mode)
    rows, content = sources(damaged), damaged.read_bytes()
    code, out = run(answer="y")
    assert code == 0, out
    (backup,) = backups()
    assert backup.name.startswith("fleet.db.") and str(backup) in out
    assert backup.read_bytes() == content
    assert stat.S_IMODE(backup.stat().st_mode) == mode
    assert stat.S_IMODE(damaged.stat().st_mode) == mode
    assert health.check(damaged) == []
    assert sorted(p.name for p in paths.data_dir().iterdir()) == ["fleet.db", backup.name]
    with contextlib.closing(open_store(damaged)) as conn:
        assert get_source(conn, KEY) == (7, 7, 7)
    assert sources(damaged) == rows and len(rows) == 200


def test_repair_takes_the_log_of_a_crash_along(
    damaged: Path, run: Callable[..., tuple[int, str]]
) -> None:
    crash(damaged)
    code, out = run("--yes")
    assert code == 0, out
    assert health.check(damaged) == []
    assert len(sources(damaged)) == 201
    backup, log = backups()
    assert log.name == backup.name + "-wal"
    assert health.check(backup)  # it is damaged as the store was,
    with contextlib.closing(sqlite3.connect(backup)) as conn:  # and has what was in the log
        assert conn.execute("SELECT count(*) FROM sources NOT INDEXED").fetchone() == (201,)


def test_only_what_is_damaged_is_repaired(
    damaged: Path, run: Callable[..., tuple[int, str]]
) -> None:
    open_touches(paths.touches_path()).close()
    before = paths.touches_path().read_bytes(), paths.touches_path().stat().st_mtime_ns
    assert run("--yes")[0] == 0
    assert before == (paths.touches_path().read_bytes(), paths.touches_path().stat().st_mtime_ns)
    assert [backup.name.split(".")[0] for backup in backups()] == ["fleet"]


def test_nothing_damaged_nothing_done(
    vigil_env: VigilEnv, run: Callable[..., tuple[int, str]]
) -> None:
    fleet_store()
    before = snapshot()
    assert run() == (0, "Nothing to repair.\n")
    assert snapshot() == before


@pytest.mark.parametrize("answer", ["", "n", "what"])
def test_no_answer_but_yes_goes_ahead(
    damaged: Path, run: Callable[..., tuple[int, str]], answer: str
) -> None:
    before = snapshot()
    code, out = run(answer=answer)
    assert code == 1 and out.endswith("Nothing was changed.\n")
    assert snapshot() == before


@pytest.mark.parametrize("state", ["vigil", "other"])
def test_refused_while_a_vigil_answers_or_may(
    damaged: Path,
    run: Callable[..., tuple[int, str]],
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    health_now = Health("vigil", "0.1.0") if state == "vigil" else Health("other")
    monkeypatch.setattr(setup, "probe_health", lambda port, timeout=1.0: health_now)
    before = snapshot()
    code, out = run("--yes")
    assert code == 1 and "nothing was changed" in out and "stop it first" in out
    assert snapshot() == before


def test_refused_when_a_vigil_started_during_the_question(
    damaged: Path, run: Callable[..., tuple[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    states = [Health("free"), Health("vigil", "0.1.0")]
    monkeypatch.setattr(setup, "probe_health", lambda port, timeout=1.0: states.pop(0))
    before = snapshot()
    code, out = run(answer="y")
    assert code == 1 and "was not changed: vigil is running" in out
    assert snapshot() == before


def test_refused_when_the_config_does_not_say_the_port(
    damaged: Path, run: Callable[..., tuple[int, str]]
) -> None:
    paths.config_path().write_text("nonsense = 1\n")
    before = snapshot()
    code, out = run("--yes")
    assert code == 1 and "the config does not load" in out
    assert snapshot() == before


def test_refused_when_another_address_is_answered(
    damaged: Path, run: Callable[..., tuple[int, str]]
) -> None:
    token = paths.config_path().with_name("token")
    token.write_text("x" * 40)
    token.chmod(0o600)
    with socket.create_server(("127.0.0.2", 0)) as server:
        paths.config_path().write_text(
            f'port = {server.getsockname()[1]}\n[server]\nbind = "127.0.0.2"\n'
            f'token_file = "{token}"\n'
        )
        before = snapshot()
        code, out = run("--yes")
        assert code == 1 and "may be a vigil" in out
        assert snapshot() == before
    assert run("--yes")[0] == 0


def test_refused_while_another_program_has_the_store_open(
    damaged: Path, run: Callable[..., tuple[int, str]]
) -> None:
    hold = (
        "import sqlite3, sys; conn = sqlite3.connect(sys.argv[1]); "
        "conn.execute('SELECT count(*) FROM meta').fetchone(); print('open', flush=True); "
        "sys.stdin.read()"
    )
    command = [sys.executable, "-c", hold, str(damaged)]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as other:
        assert other.stdout is not None and other.stdout.readline() == "open\n"
        content = damaged.read_bytes()
        code, out = run("--yes")
        assert code == 1 and "another program has it open" in out
        assert damaged.read_bytes() == content and not backups()
    assert run("--yes")[0] == 0


def test_no_backup_no_repair(
    damaged: Path, run: Callable[..., tuple[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("vigil.index.health.shutil.copyfileobj", full)
    before = snapshot()
    code, out = run("--yes")
    assert code == 1 and "no backup could be made: No space left on device" in out
    assert snapshot() == before


def test_a_backup_is_never_written_over(damaged: Path) -> None:
    taken = damaged.with_name("fleet.db.taken.bak")
    taken.write_text("placeholder")
    with damaged.open("rb") as source, pytest.raises(FileExistsError):
        with health._new_file(source, taken):
            pass
    assert taken.read_text() == "placeholder"


def test_a_link_out_of_the_data_folder_is_not_followed(
    damaged: Path, tmp_path: Path, run: Callable[..., tuple[int, str]]
) -> None:
    elsewhere = damaged.rename(tmp_path / "elsewhere.db")
    damaged.symlink_to(elsewhere)
    content = elsewhere.read_bytes()
    code, out = run("--yes")
    assert code == 1 and "is not in vigil's data folder" in out
    assert elsewhere.read_bytes() == content and not backups()
    assert not list(tmp_path.glob("elsewhere.db?*"))


def test_random_bytes_stay_as_they_are(
    vigil_env: VigilEnv, run: Callable[..., tuple[int, str]]
) -> None:
    path = paths.fleet_path()
    path.parent.mkdir(parents=True)
    content = os.urandom(9000)
    path.write_bytes(content)
    path.chmod(0o600)
    code, out = run("--yes")
    (backup,) = backups()
    assert code == 1 and "is still damaged" in out and str(backup) in out
    assert path.read_bytes() == backup.read_bytes() == content
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert len(list(path.parent.iterdir())) == 2


def test_new_indexes_that_do_not_make_it_sound_are_not_kept(
    damaged: Path, run: Callable[..., tuple[int, str]]
) -> None:
    with contextlib.closing(sqlite3.connect(damaged)) as conn, conn:
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("CREATE TABLE checked (value CHECK (value > 0))")
        conn.execute("INSERT INTO checked VALUES (-1)")
    content = damaged.read_bytes()
    code, out = run("--yes")
    (backup,) = backups()
    assert code == 1 and "is still damaged" in out
    assert damaged.read_bytes() == backup.read_bytes() == content
    assert len(list(damaged.parent.iterdir())) == 2


def test_repair_and_json_do_not_go_together(vigil_env: VigilEnv) -> None:
    with pytest.raises(SystemExit):
        cli.main(["doctor", "--repair", "--json"])
