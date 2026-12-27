"""Whether one of vigil's own databases is damaged, and the one repair vigil makes: its indexes
built again from its tables, after a backup.

`check` and `read_only` write nothing. `repair` is called by `vigil doctor --repair` alone, and
writes only in vigil's data folder. No database of Claude Code or of another harness is ever
passed to this module."""

import contextlib
import os
import shutil
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from vigil import paths

MAX_LINES = 10
"""The most lines `check` returns,"""
MAX_LINE = 200
"""and the most characters of each."""
_DAMAGE = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})


class CannotCheck(Exception):
    """The database could not be opened or read, for a reason that says nothing of what it holds:
    a permission, a lock, or the disk."""


class Refused(Exception):
    """No repair was tried, and nothing was changed."""


@dataclass(frozen=True, slots=True)
class Repaired:
    """What a repair came to."""

    backup: Path
    left: list[str]
    """What `check` still finds; empty when the database is sound."""


def databases() -> list[Path]:
    """Every database vigil keeps, whether or not it is there."""
    return [paths.index_path(), paths.fleet_path(), paths.touches_path(), paths.maps_path()]


def is_damage(error: BaseException) -> bool:
    """Whether SQLite raised `error` because a database file is damaged, or is no database."""
    # The low byte of an extended code is the plain one.
    code = getattr(error, "sqlite_errorcode", None)
    return isinstance(error, sqlite3.DatabaseError) and code is not None and code & 0xFF in _DAMAGE


def read_only(path: Path) -> sqlite3.Connection:
    """A connection that writes nothing. While nobody has the file open there is no log beside it,
    and SQLite would leave one, owned by whoever runs this, unless told that nothing changes.

    A log that a crash left is read as it is (`readonly_shm`). Only when its `-shm` file is gone
    does SQLite make that again: the log cannot be read without it."""
    path = path.resolve()  # SQLite keeps the log beside the file, not beside a link to it
    if not _beside(path, "-wal").exists():
        how = "immutable=1"
    elif _beside(path, "-shm").exists():
        how = "mode=ro&readonly_shm=1"
    else:
        how = "mode=ro"
    return sqlite3.connect(f"{path.as_uri()}?{how}", uri=True, timeout=10)


def check(path: Path) -> list[str]:
    """What `PRAGMA integrity_check` says is wrong with the database at `path`, in at most
    `MAX_LINES` lines of `MAX_LINE` characters; empty when it is sound. A file that is no database
    is damaged too. Raises `CannotCheck`. It reads the whole file."""
    wal = _beside(path.resolve(), "-wal")
    logged = wal.exists()
    found = _check(path)
    if found and not logged and wal.exists():
        # Somebody opened it meanwhile, and it was read as a file that does not change.
        found = _check(path)
    return found


def _check(path: Path) -> list[str]:
    try:
        with closing(read_only(path)) as conn:
            return _integrity(conn)
    except (sqlite3.Error, UnicodeDecodeError) as error:
        if _says_damage(error):
            return [_line(str(error))]
        raise CannotCheck(_name(error)) from error
    except OSError as error:
        raise CannotCheck(error.strerror or type(error).__name__) from error


def _integrity(conn: sqlite3.Connection) -> list[str]:
    # `quick_check` does not compare an index with its table.
    conn.text_factory = lambda raw: raw.decode(errors="replace")
    rows = [str(row[0]) for row in conn.execute(f"PRAGMA integrity_check({MAX_LINES})")]
    if rows == ["ok"]:
        return []
    # One row can hold many lines, under a heading such as "*** in database main ***".
    lines = [line for row in rows for line in row.splitlines() if line.strip()]
    told = [line for line in lines if not line.startswith("***")] or lines or ["no answer"]
    return [_line(line) for line in told[:MAX_LINES]]


def _says_damage(error: Exception) -> bool:
    """`is_damage`, for the statements of this module. They are right and need no table, so when
    SQLite calls one an error ("unsupported file format"), it is the file that is wrong. And Python
    cannot decode SQLite's message when that quotes a damaged name."""
    plain = getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_ERROR
    return is_damage(error) or plain or isinstance(error, UnicodeDecodeError)


def _line(text: str) -> str:
    return "".join(char if char.isprintable() else "?" for char in text)[:MAX_LINE]


def _name(error: Exception) -> str:
    return getattr(error, "sqlite_errorname", None) or type(error).__name__


def _beside(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def repair(path: Path) -> Repaired:
    """Back up the damaged database at `path`, then build its indexes again (`REINDEX`).

    Nobody else can use the database meanwhile. The new indexes are kept only when the check then
    finds nothing: else the file stays as it was. Nothing else is tried. Raises `Refused` when
    another program has the database open, when it is not in vigil's data folder, or when no backup
    can be made."""
    path = path.resolve()
    if path.parent != paths.data_dir().resolve():
        raise Refused(f"{path} is not in vigil's data folder")
    try:
        # Kept open until the connection is closed: closing any descriptor of the file would drop
        # the locks that SQLite holds on it for this process.
        with path.open("rb") as source, closing(_only_user(path)) as conn:
            damage = _lock(conn)
            backup = _back_up(source, path)
            if damage is None:
                damage = _reindex(conn)
    except OSError as error:
        raise Refused(f"no backup could be made: {error.strerror}") from error
    except sqlite3.Error as error:
        raise Refused(f"it could not be opened ({_name(error)})") from error
    if damage:
        return Repaired(backup, damage)
    try:
        return Repaired(backup, check(path))
    except CannotCheck as error:
        return Repaired(backup, [f"it could not be checked again ({error})"])


def _only_user(path: Path) -> sqlite3.Connection:
    """A connection for `_lock`, which does not create the file."""
    conn = sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=1, autocommit=True)
    if _has_log(path):
        # Until the repair has worked, what a crash left in the log stays there.
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
    return conn


def _has_log(path: Path) -> bool:
    wal = _beside(path, "-wal")
    return wal.exists() and wal.stat().st_size > 0


def _lock(conn: sqlite3.Connection) -> list[str] | None:
    """Shut everybody else out, those who only have the database open included, and begin the
    transaction of the repair. Returns the damage that makes it impossible, if any."""
    try:
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        # Nothing is written before the commit, not even to the log or to a temporary folder.
        conn.execute("PRAGMA cache_spill = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA secure_delete = ON")  # the old indexes hold what the tables hold
        conn.execute("BEGIN EXCLUSIVE")
    except (sqlite3.Error, UnicodeDecodeError) as error:
        if _says_damage(error):
            return [_line(str(error))]
        if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY:
            raise Refused("another program has it open") from error
        raise
    return None


def _reindex(conn: sqlite3.Connection) -> list[str]:
    """Build the indexes again and keep them if the database is then sound. Returns what is still
    wrong with it."""
    try:
        conn.execute("REINDEX")
        left = _integrity(conn)
        if left:
            conn.execute("ROLLBACK")
            return left
        conn.execute("COMMIT")
    except (sqlite3.Error, UnicodeDecodeError) as error:
        return [_line(str(error))]  # closing the connection rolls back
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, False)
    return []


def _back_up(source: BinaryIO, path: Path) -> Path:
    """Copy the database, open as `source`, and its log if it has one, to new files beside it with
    the same mode. The log's copy is named so that SQLite finds it. Raises `OSError`, and then
    leaves no copy."""
    backup = _beside(path, f".{datetime.now(UTC):%Y%m%dT%H%M%SZ}.bak")
    with _new_file(source, backup):
        if _has_log(path):
            with _beside(path, "-wal").open("rb") as log, _new_file(log, _beside(backup, "-wal")):
                pass
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    return backup


@contextlib.contextmanager
def _new_file(source: BinaryIO, target: Path) -> Iterator[None]:
    """Copy `source` to `target`, which must not exist, and take it away again if that, or what is
    done with it, fails."""
    status = os.fstat(source.fileno())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(target, flags, 0o600)
    try:
        with open(descriptor, "wb") as copy:
            if os.geteuid() == 0:
                os.fchown(descriptor, status.st_uid, status.st_gid)
            shutil.copyfileobj(source, copy, 2**20)
            copy.flush()
            os.fchmod(descriptor, stat.S_IMODE(status.st_mode))
            os.fsync(descriptor)
        yield
    except BaseException:
        target.unlink(missing_ok=True)
        raise
