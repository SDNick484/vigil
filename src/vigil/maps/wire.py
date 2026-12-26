"""What a machine sends its hub for the map: `POST /ingest/{name}/map`.

A message names every repository that the machine shares, and a repository it does not name is
deleted. The rest adds to what the hub has: `base` says to what, and is null when the message is the
beginning. `files` and `changed` are null when they have not changed since.

It is untrusted input, also from a machine with a valid token: `parse` takes a message of exactly
this shape or none of it. What it raises names a field, and never what was in it."""

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, NamedTuple, cast, get_args

from vigil.fleet.events import Ident, Name
from vigil.harness import TouchOp
from vigil.maps.layout import FileSize

FORMAT = 1
MAX_BYTES = 4 * 1024 * 1024
"""Most a message may take."""
MAX_REPOSITORIES = 20
MAX_FILES = 20_000
"""Most files that one repository may have."""
MAX_USES = 2_000
"""Most uses in one message, for each repository."""
MAX_PATH = 1024
"""Most characters in a path."""
MAX_HARNESSES = 20
TELLS = ("lines", "paths", "none")
"""What a harness may tell of a file (`vigil.harness.Capabilities.touches`)."""
_MAX_NUMBER = 2**31 - 1
_MAX_SIZE = 2**53
_BASE = re.compile(r"[0-9a-f]{16}")
_LISTING = re.compile(r"[0-9a-f]{64}")
_REFUSED = frozenset({"Cc", "Cs", "Zl", "Zp"})
"""Unicode categories no path may have a character of: controls, lone surrogates, and the line and
paragraph separators."""
_IDENT = Ident()
_NAME = Name()


def _is_refused(char: str) -> bool:
    return unicodedata.category(char) in _REFUSED


class MapError(ValueError):
    """A message, or a part of one, is malformed."""


class SentUse(NamedTuple):
    """One use of a file, in the order in which a message has it."""

    at: datetime
    harness: str
    run: str
    call_id: str
    path: str
    op: TouchOp
    first_line: int | None
    last_line: int | None
    ok: bool | None
    total: int | None
    """How many lines the file has; None when that is not known."""


@dataclass(frozen=True, slots=True)
class SentRepository:
    name: str
    listing: str
    """Names the list of files, which `files` leaves out when the hub has it."""
    files: tuple[FileSize, ...] | None
    changed: tuple[str, ...] | None
    uses: tuple[SentUse, ...]


@dataclass(frozen=True, slots=True)
class Message:
    base: str | None
    harnesses: dict[str, str]
    repositories: tuple[SentRepository, ...]


def is_path(value: object) -> bool:
    """Whether `value` is a path from a repository's top folder, and one that may be sent."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= MAX_PATH
        and not any(part in ("", ".", "..") for part in value.split("/"))
        and (value.isprintable() or not any(map(_is_refused, value)))
    )


def is_name(value: object) -> bool:
    """Whether `value` may be a repository's name: never a path."""
    return _NAME.accepts(value) and value != ""


def is_ident(value: object) -> bool:
    """Whether `value` may be the id of a run or a call, or a harness's name."""
    return _IDENT.accepts(value)


def is_use(value: object) -> bool:
    """Whether a hub takes `value` as a use. It refuses a message for one that is wrong."""
    try:
        _use(value)
    except MapError:
        return False
    return True


def _is_count(value: object, lowest: int, highest: int = _MAX_NUMBER) -> bool:
    return type(value) is int and lowest <= value <= highest


def _object(value: object, keys: set[str], what: str) -> dict[str, Any]:
    """`value` as an object that has these keys and no other."""
    if not isinstance(value, dict) or set(value) != keys:
        raise MapError(f"{what}: must be an object with {', '.join(sorted(keys))} and nothing else")
    return cast(dict[str, Any], value)


def _list(value: object, most: int, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise MapError(f"{what}: must be a list")
    if len(value) > most:
        raise MapError(f"{what}: at most {most}")
    return value


def _files(value: object) -> tuple[FileSize, ...]:
    found: dict[str, FileSize] = {}
    for item in _list(value, MAX_FILES, "files"):
        if not isinstance(item, list) or len(item) != 2:
            raise MapError("files: each must be a path and a size")
        path, size = item
        if not is_path(path):
            raise MapError("files: not a path inside the repository")
        if not _is_count(size, 0, _MAX_SIZE):
            raise MapError("files: not a size")
        if path in found:
            raise MapError("files: a path twice")
        found[path] = FileSize(path, size)
    return tuple(found.values())


def _changed(value: object) -> tuple[str, ...]:
    paths = _list(value, MAX_FILES, "changed")
    if not all(map(is_path, paths)):
        raise MapError("changed: not a path inside the repository")
    return tuple(paths)


def _use(value: object) -> SentUse:
    if not isinstance(value, list) or len(value) != len(SentUse._fields):
        raise MapError(f"uses: each must be a list of {len(SentUse._fields)}")
    at, harness, run, call, path, op, first, last, ok, total = value
    try:
        ts = datetime.fromisoformat(at if isinstance(at, str) else "")
    except ValueError:
        ts = None
    if ts is None or ts.utcoffset() is None:
        raise MapError("uses: not a time with a zone")
    if not all(map(is_ident, (harness, run, call))):
        raise MapError("uses: not an id")
    if not is_path(path):
        raise MapError("uses: not a path inside the repository")
    if op not in get_args(TouchOp):
        raise MapError("uses: no such operation")
    if (first is None) != (last is None) or (
        first is not None and not (_is_count(first, 1) and _is_count(last, first))
    ):
        raise MapError("uses: not a stretch of lines")
    if ok is not None and type(ok) is not bool:
        raise MapError("uses: ok must be true, false, or null")
    if total is not None and not _is_count(total, 0):
        raise MapError("uses: not a number of lines")
    return SentUse(ts, harness, run, call, path, op, first, last, ok, total)


def _repository(value: object) -> SentRepository:
    data = _object(value, {"name", "listing", "files", "changed", "uses"}, "repositories")
    if not is_name(data["name"]):
        raise MapError("name: must be a folder's name")
    listing = data["listing"]
    if not isinstance(listing, str) or not _LISTING.fullmatch(listing):
        raise MapError("listing: must be 64 lowercase hex digits")
    return SentRepository(
        name=data["name"],
        listing=listing,
        files=None if data["files"] is None else _files(data["files"]),
        changed=None if data["changed"] is None else _changed(data["changed"]),
        uses=tuple(_use(item) for item in _list(data["uses"], MAX_USES, "uses")),
    )


def parse(body: bytes) -> Message:
    """The message in `body`. Raises MapError."""
    try:
        sent = json.loads(body)
    except RecursionError, ValueError:
        raise MapError("not JSON") from None
    data = _object(sent, {"format", "base", "harnesses", "repositories"}, "the body")
    if type(data["format"]) is not int or data["format"] != FORMAT:
        raise MapError(f"format: must be {FORMAT}")
    base, harnesses = data["base"], data["harnesses"]
    if base is not None and not (isinstance(base, str) and _BASE.fullmatch(base)):
        raise MapError("base: must be 16 lowercase hex digits, or null")
    if (
        not isinstance(harnesses, dict)
        or len(harnesses) > MAX_HARNESSES
        or not all(is_ident(name) and tells in TELLS for name, tells in harnesses.items())
    ):
        raise MapError(f"harnesses: must say {', '.join(TELLS)} for each name")
    repositories = tuple(
        _repository(item) for item in _list(data["repositories"], MAX_REPOSITORIES, "repositories")
    )
    if len({one.name for one in repositories}) != len(repositories):
        raise MapError("repositories: a name twice")
    return Message(base, cast(dict[str, str], harnesses), repositories)
