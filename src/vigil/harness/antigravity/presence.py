"""Which Antigravity CLI sessions are open, from the locks that their processes hold.

`agy` 1.6.4 keeps `presence/<conversation>.lock` for each session, and the process that has the
session open holds a lock on it. The file stays when the process is gone, however it ended, so **the
file alone means nothing**. Who holds what is read from `/proc/locks`, which opens nothing under the
harness home. The file's own times say nothing of it either: they stay as they were when a session
is opened again. A subagent has no such file: it is open while its session is.

Not seen here: a session of an `agy` that runs on Windows, or in a container of its own, whose locks
this system's `/proc/locks` does not show (UNVERIFIED)."""

import os
from pathlib import Path

from vigil.harness.records import identifier

LOCKS = Path("/proc/locks")
_SUFFIX = ".lock"


type _Locks = dict[int, list[tuple[int, int, int]]]
"""The write locks held now, by inode: the device's two numbers, and the process."""


def _write_locks(table: str) -> _Locks:
    """The locks in `table`, the text of `/proc/locks`. A line for a process that only waits for a
    lock has `->` after its number. Every kind of lock counts, as which one `agy` takes is its own
    affair."""
    found: _Locks = {}
    for line in table.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[1] == "->" or fields[3] != "WRITE":
            continue
        try:
            major, minor, inode = fields[5].split(":")
            where = int(major, 16), int(minor, 16), int(fields[4])
            found.setdefault(int(inode), []).append(where)
        except ValueError:
            continue
    return found


def _has_open(pid: int, status: os.stat_result) -> bool:
    """Whether process `pid` has the file of `status` open."""
    try:
        with os.scandir(f"/proc/{pid}/fd") as descriptors:
            return any(os.path.samestat(os.stat(entry.path), status) for entry in descriptors)
    except OSError:
        return False


def _holder(locks: list[tuple[int, int, int]], status: os.stat_result) -> int | None:
    """The process that holds one of `locks`, which are on files with the inode of `status`, on
    that very file."""
    device = os.major(status.st_dev), os.minor(status.st_dev)
    for major, minor, pid in locks:
        # On btrfs a file has the device of its subvolume, and the lock that of the filesystem.
        if (major, minor) == device or _has_open(pid, status):
            return pid
    return None


def held(home: Path, locks: Path = LOCKS) -> dict[str, int] | None:
    """The open sessions, each with the process that has it open (-1 for a kind of lock that names
    none): {} when there is no lock file, None when it cannot be told."""
    try:
        with os.scandir(home / "presence") as entries:
            files = [
                (session, entry.inode(), entry.path)
                for entry in entries
                if entry.name.endswith(_SUFFIX)
                and (session := identifier(entry.name.removesuffix(_SUFFIX))) is not None
            ]
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    if not files:
        return {}
    try:
        taken = _write_locks(locks.read_text(errors="replace"))
    except OSError:
        return None
    found: dict[str, int] = {}
    for session, inode, path in files:
        # Most files are of sessions long closed, and this tells it without a look at them.
        if inode not in taken:
            continue
        try:
            status = os.stat(path)
        except OSError:
            continue
        pid = _holder(taken[inode], status)
        if pid is not None:
            found[session] = pid
    return found
