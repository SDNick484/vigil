"""Which conversations wait for a person, from Antigravity CLI's summaries database. Only with
`harness.antigravity.read_summaries`, which is off by default (design section 17): without it, no
file named here is opened.

`conversation_summaries.db` holds one flag for each conversation, `has_waiting_steps`. It also holds
titles and message text, so:

- **It is never opened in place.** Even a read-only open makes files beside a database in WAL mode.
  Its bytes are read into memory, and SQLite opens only that copy. Nothing is written anywhere, and
  the copy is dropped at once.
- **Two columns are asked for:** the conversation's id and the flag.

While `agy` runs, what it wrote last is in `conversation_summaries.db-wal` and not yet in the
database: without it the flag would be as old as the last checkpoint, which can be hours. So the
bytes of that file are read too, and its committed pages are laid over the copy, each one only when
its checksum is right, as SQLite does it (https://www.sqlite.org/fileformat2.html#walformat).

Whatever is not certain gives None, which means unknown: a file that changed while it was read, a
page that does not add up, a journal of another kind, a schema or a flag this does not know, a file
that is too large, and any error."""

import contextlib
import os
import sqlite3
import struct
import threading
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from sys import byteorder

NAME = "conversation_summaries.db"
MAX_BYTES = 64 * 2**20
"""The most that is read of either file. A real database of 64 conversations took 184 KiB."""
_TRIES = 3
"""How often a copy is tried when a file changes meanwhile."""
_WAL_HEADER = 32
_FRAME_HEADER = 24
_WAL_FORMAT = 3007000
_QUERY = "SELECT conversation_id, has_waiting_steps FROM conversation_summaries"

type _Stamp = tuple[int, int, int] | None
"""The inode, size, and modification time of a file; None when there is none."""
type _Sum = tuple[int, int]


class Unreadable(Exception):
    """The database cannot be read for certain."""


def _stamp(path: Path) -> _Stamp:
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    return status.st_ino, status.st_size, status.st_mtime_ns


def _read(path: Path) -> bytes:
    with path.open("rb") as handle:
        content = handle.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise Unreadable("too large")
    return content


def _checksum(data: bytes, big: bool, start: _Sum) -> _Sum:
    """SQLite's checksum of `data`, whose length is a multiple of 8, going on from `start`."""
    words = array("I", data)
    if big != (byteorder == "big"):
        words.byteswap()
    one, two = start
    pairs = iter(words)
    for first, second in zip(pairs, pairs, strict=True):
        one = (one + first + two) & 0xFFFFFFFF
        two = (two + second + one) & 0xFFFFFFFF
    return one, two


@dataclass(slots=True)
class _Checked:
    """How much of a log was found right, up to the end of a transaction, so that the same pages are
    not added up again: up to there it stays as it is until it starts anew, with another header."""

    header: bytes = b""
    end: int = 0
    total: _Sum = (0, 0)


def _apply_log(image: bytearray, log: bytes, checked: _Checked) -> None:
    """Lay the committed pages of `log`, a write-ahead log, over `image`, a database."""
    if not log:
        return
    if len(log) < _WAL_HEADER:
        raise Unreadable("a cut header")
    header = log[:_WAL_HEADER]
    magic, version, size, _, *salts, one, two = struct.unpack(">8I", header)
    if magic not in (0x377F0682, 0x377F0683) or version != _WAL_FORMAT:
        raise Unreadable("not a log")
    big = magic == 0x377F0683
    if _checksum(header[:24], big, (0, 0)) != (one, two):
        raise Unreadable("a wrong header")
    if size != _page_size(image):
        raise Unreadable("another page size")
    if checked.header != header or checked.end > len(log):
        checked.header, checked.end, checked.total = header, _WAL_HEADER, (one, two)
    waiting: dict[int, int] = {}  # pages of a transaction whose end was not seen yet
    committed: dict[int, int] = {}
    pages = 0
    total = checked.total
    step = _FRAME_HEADER + size
    for start in range(_WAL_HEADER, len(log) - step + 1, step):
        body = start + _FRAME_HEADER
        page, after, salt_one, salt_two, one, two = struct.unpack(">6I", log[start:body])
        if [salt_one, salt_two] != salts:
            break  # left from before the log started anew
        if start >= checked.end:
            total = _checksum(log[start : start + 8], big, total)
            total = _checksum(log[body : body + size], big, total)
            if total != (one, two) or page == 0:
                raise Unreadable("a wrong page")
        waiting[page] = body
        if after:  # the last page of a transaction says how many the database has then
            committed |= waiting
            waiting = {}
            pages = after
            if start >= checked.end:
                checked.end, checked.total = start + step, total
    if not pages:
        return
    if pages * size > MAX_BYTES:
        raise Unreadable("too large")
    length = pages * size
    del image[length:]
    image.extend(bytes(length - len(image)))
    for page, body in committed.items():
        if page <= pages:
            image[(page - 1) * size : page * size] = log[body : body + size]


def _page_size(image: bytearray) -> int:
    if len(image) < 100 or image[:16] != b"SQLite format 3\0":
        raise Unreadable("not a database")
    size = int.from_bytes(image[16:18])
    size = 65536 if size == 1 else size
    if size < 512 or size & (size - 1) or len(image) % size:
        raise Unreadable("a wrong size")
    return size


def _flagged(image: bytearray) -> frozenset[str]:
    """The conversations whose flag is set in the database `image`."""
    _page_size(image)
    image[18:20] = b"\x01\x01"  # says "no log": a database in memory cannot have one
    with contextlib.closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.deserialize(bytes(image))
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA query_only = ON")
        if conn.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
            raise Unreadable("damaged")
        found = set()
        for conversation, flag in conn.execute(_QUERY):
            if not isinstance(conversation, str) or flag not in (0, 1, None):
                raise Unreadable("an unknown flag")
            if flag:
                found.add(conversation)
    return frozenset(found)


@dataclass(slots=True)
class Summaries:
    """The database under `home`. Only what the last read found is kept: ids, and no text."""

    home: Path
    _known: tuple[tuple[_Stamp, ...], frozenset[str] | None] | None = None
    _checked: _Checked = field(default_factory=_Checked)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    """The watcher and the collector ask from threads of their own."""

    def _stamps(self) -> tuple[_Stamp, ...]:
        path = self.home / NAME
        return tuple(_stamp(path.with_name(NAME + end)) for end in ("", "-wal", "-journal"))

    def waiting(self) -> frozenset[str] | None:
        """The conversations that say they wait for a person; None when that is not known. The files
        are read again only when one of them changed. A conversation can be named that is not open,
        since a process that was killed leaves its flag set."""
        with self._lock:
            try:
                return self._waiting()
            except OSError, sqlite3.Error, ValueError, Unreadable, struct.error:
                return None

    def _waiting(self) -> frozenset[str] | None:
        for _ in range(_TRIES):
            stamps = self._stamps()
            if self._known is not None and self._known[0] == stamps:
                return self._known[1]
            database, log, journal = stamps
            if database is None or (journal is not None and journal[1]):
                return None
            path = self.home / NAME
            image = bytearray(_read(path))
            pages = b"" if log is None or not log[1] else _read(path.with_name(NAME + "-wal"))
            if self._stamps() != stamps:
                continue
            self._known = stamps, None  # what cannot be read is not tried again until it changes
            _apply_log(image, pages, self._checked)
            self._known = stamps, _flagged(image)
            return self._known[1]
        return None


def started(pid: int) -> float | None:
    """When process `pid` started, in seconds since 1970; None when it cannot be told. After a sleep
    of the whole virtual machine under WSL2 this is too late, which makes a flag count for less and
    never for more."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()
        boot = next(
            line
            for line in Path("/proc/stat").read_text().splitlines()
            if line.startswith("btime ")
        )
        return int(boot.split()[1]) + int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except OSError, ValueError, IndexError, StopIteration:
        return None
