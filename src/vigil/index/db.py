"""The SQLite index: connecting, migrations and timestamp encoding.

Migrations are the files `migrations/NNNN_<name>.sql` in this package (or in another one, such as
`vigil.fleet`, which keeps its own database the same way), applied in number order, each in its own
transaction, and recorded in `schema_migrations`. A migration is never edited once released; a
change is a new file.
"""

import contextlib
import functools
import json
import os
import re
import sqlite3
import threading
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

_MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def connect(path: Path, package: str = "vigil.index") -> sqlite3.Connection:
    """Open (creating if needed) the database at `path` (the index, unless `package` names another
    package's migrations), bring its schema up to date, and return a connection in WAL mode with
    `sqlite3.Row` rows and foreign keys enforced.

    The connection uses the standard library's default transaction handling: use `with conn:` to
    commit a group of writes.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    _migrate(path, package)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


_opening = threading.Lock()
"""Held while a private database is opened: two connections that create one file together can
fail."""


def connect_private(path: Path, package: str) -> sqlite3.Connection:
    """`connect`, for a database that only its owner may read, and in which a row that is deleted
    leaves nothing behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _opening:
        # SQLite gives its log files the mode of the database. The file is not opened when it is
        # there: closing it again would drop SQLite's own locks.
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        conn = connect(path, package=package)
    conn.execute("PRAGMA secure_delete = ON")  # or what is deleted would stay in the file
    return conn


def migrations(package: str = "vigil.index") -> list[tuple[int, str, str]]:
    """Every migration bundled in `package` as `(version, file name, sql)`, in version order."""
    return list(_bundled(package))


@functools.cache
def _bundled(package: str) -> tuple[tuple[int, str, str], ...]:
    """The migrations of `package`, read once in a process: a database is opened many times a
    second, and the files of an installed package do not change under a running one."""
    found: list[tuple[int, str, str]] = []
    for entry in resources.files(package).joinpath("migrations").iterdir():
        match = _MIGRATION_NAME.match(entry.name)
        if match:
            found.append((int(match.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    found.sort()
    versions = [version for version, _, _ in found]
    if len(versions) != len(set(versions)):
        raise RuntimeError(f"duplicate migration numbers in {[name for _, name, _ in found]}")
    return tuple(found)


def _migrate(path: Path, package: str) -> None:
    # A separate autocommit connection, so each migration's BEGIN/COMMIT is ours alone and
    # `executescript` does no implicit transaction handling. BEGIN IMMEDIATE takes the write lock
    # before reading what is applied, so two processes starting together cannot both apply one.
    conn = sqlite3.connect(path, timeout=10, autocommit=True)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        # Read without a lock first, so that opening an up-to-date database writes nothing and does
        # not wait for one that does.
        applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for version, name, sql in migrations(package):
            if version in applied:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                done = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = ?", (version,)
                ).fetchone()
                if done is None:
                    conn.executescript(sql)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, name, applied_at) "
                        "VALUES (?, ?, ?)",
                        (version, name, to_db(datetime.now(UTC))),
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.close()


def to_db(at: datetime | None) -> str | None:
    """Encode a timestamp for the index: UTC, ISO 8601, microseconds, so text order is time order.
    A naive datetime is taken to be UTC."""
    if at is None:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def from_db(value: str | None) -> datetime | None:
    """Decode a timestamp written by `to_db`."""
    return datetime.fromisoformat(value) if value is not None else None


def urls_from_db(value: str | None) -> list[str]:
    """Decode the `remote_urls` column (a JSON array of strings); anything else is empty."""
    try:
        data = json.loads(value) if value else []
    except ValueError:
        return []
    return [item for item in data if isinstance(item, str)] if isinstance(data, list) else []
