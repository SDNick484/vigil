"""What the adapters of harnesses that write JSON lines share: reading the lines, and making of what
they hold only what an event may carry. It knows no harness."""

import hashlib
import json
import posixpath
import re
import zlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

from vigil.fleet.events import Ident

type Record = dict[str, Any]

OTHER = "other"
"""What drift is counted under when the name it has may not be sent."""
TRUNCATE = 500
"""The most characters of a text that the index holds."""

_SLUG_LEN = 40
_NOT_SLUG = re.compile(r"[^A-Za-z0-9]+")
_IDENT = Ident()
_TYPE_NAME = Ident(100)
"""A record type that drift may name: with its prefix it is still an identifier."""
_MARK_BYTES = 4096
"""How many bytes before the offset of a partly read file identify what was read."""


def utf8(text: str) -> str:
    """`text` with what UTF-8 cannot encode (a lone surrogate) replaced."""
    return text.encode(errors="replace").decode()


def clip(text: str) -> str:
    """`text`, cut to what the index may hold of it."""
    text = text.strip()
    return text if len(text) <= TRUNCATE else text[: TRUNCATE - 1] + "…"


def identifier(value: object) -> str | None:
    """`value` when it can be an id in an event, else None."""
    return value if isinstance(value, str) and _IDENT.accepts(value) else None


def asks(text: str) -> bool:
    """Whether a message of an agent looks like a question to the person who reads it: its last line
    ends in a question mark, apart from emphasis and a closing parenthesis. It is a guess, and made
    to miss rather than to be wrong: a question that is followed by anything, such as a list of
    options, is not found, nor is one that is quoted."""
    return text.rstrip().rstrip("*_)").rstrip().endswith(("?", "\uff1f", "\u061f"))


def drift_name(value: object) -> str:
    """A record type as drift names it: as it is when it is a short identifier, else `OTHER`."""
    return value if isinstance(value, str) and _TYPE_NAME.accepts(value) else OTHER


def digest(name: str) -> str:
    return hashlib.sha256(utf8(name).encode()).hexdigest()[:8]


def agent_label(name: str | None) -> str | None:
    """The label of an agent type, which the owner writes in an agent definition: `name` when it
    is an identifier. Anything else is cut to its ASCII letters and digits, joined by `-`, or is
    `custom-<hash>` when it has none or holds a path separator, so that no part of a path is sent.
    None when there is no name."""
    if not name:
        return None
    if _IDENT.accepts(name):
        return name
    if "/" not in name and "\\" not in name:
        slug = _NOT_SLUG.sub("-", name).strip("-")[:_SLUG_LEN].rstrip("-")
        if slug:
            return slug
    return f"custom-{digest(name)}"


def tool_label(name: str) -> str | None:
    """The label of a tool of the harness's own. Those names are identifiers, so one that is not is
    text a model made up, and is never sent: it becomes `custom-<hash>`. None when there is no
    name."""
    if not name:
        return None
    return name if _IDENT.accepts(name) else f"custom-{digest(name)}"


def absolute_path(path: object, cwd: str | None = None) -> str | None:
    """`path` from the folder `cwd`, without `.` and `..`; None when it is relative to nowhere, or
    is no path. It is for a touch (`vigil.harness.Touch`): no event may carry one."""
    if not isinstance(path, str) or not path:
        return None
    if not path.startswith("/"):
        if cwd is None or not cwd.startswith("/"):
            return None
        path = f"{cwd}/{path}"
    return "/" + posixpath.normpath(path).lstrip("/")


def utc_time(value: object) -> datetime | None:
    """The time in `value`, or None. One with no zone is none that a harness wrote, and would be
    read as this machine's."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return None if parsed.utcoffset() is None else parsed.astimezone(UTC)
    except ValueError, OverflowError:
        return None


def read_lines(handle: IO[bytes], offset: int) -> Iterator[tuple[int, int, Record | None]]:
    """Every complete line from `offset` as `(start, end, record)`; the record is None when the
    line is not a JSON object. A last line with no newline yet is left."""
    handle.seek(offset)
    start = offset
    for line in handle:
        if not line.endswith(b"\n"):
            return
        try:
            data = json.loads(line.decode(errors="replace"))
        except ValueError, RecursionError:
            data = None
        end = start + len(line)
        yield start, end, data if isinstance(data, dict) else None
        start = end


def held_record(handle: IO[bytes], offset: int) -> bool:
    """True when an earlier read, up to `offset`, held a record."""
    for start, _, record in read_lines(handle, 0):
        if start >= offset:
            break
        if record is not None:
            return True
    return False


def mark_at(handle: IO[bytes], offset: int) -> int:
    start = max(0, offset - _MARK_BYTES)
    handle.seek(start)
    return zlib.crc32(handle.read(offset - start))


def read_mark(path: Path, offset: int) -> int:
    """A checksum of what ends at byte `offset` of `path`. It tells whether a file read up to there
    still holds what was read, or was replaced."""
    with path.open("rb") as handle:
        return mark_at(handle, offset)
