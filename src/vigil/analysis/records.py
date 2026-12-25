"""Reading transcript records for the analysis, and cleaning what is kept of them.

Lines are decoded as `vigil.harness.claude.transcript` decodes them: invalid UTF-8 is replaced, a
line that is not a JSON object is skipped (and counted), a blank line is ignored, and a final line
with no newline is never read, even when it is valid JSON (Claude Code may be writing it).

Every name or id the analysis keeps from a transcript goes through `clean_name`: it must be a
string; every character whose Unicode category starts with `C` (controls, format characters such
as bidirectional overrides and zero-width spaces, unassigned code points, private use and
surrogates) and the line and paragraph separators are removed; the rest is stripped and cut to
`NAME_CHARS` characters. A name that is empty afterwards is `"unknown"`.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from vigil.harness.claude.transcript import decode_record, parse_timestamp
from vigil.index.db import to_db

FORMAT = 1
"""The report format. It rises when a field's meaning changes; adding a field does not raise it."""

NAME_CHARS = 200
"""The longest name or id kept."""

PR_URL = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([0-9]+)")
"""A GitHub pull request link; only a `fullmatch` is kept. Group 1 is the repository, 2 the
number."""

_DROPPED_SEPARATORS = frozenset({"Zl", "Zp"})


@dataclass(frozen=True)
class Rec:
    line: int  # 1-based
    data: dict[str, Any]


@dataclass(frozen=True)
class Source:
    lines: int  # complete (newline-terminated) lines
    bytes: int
    skipped_lines: int  # complete, non-blank lines that are not JSON objects
    partial_last_line: bool  # the file ends in a line with no newline (not read)


def read_records(path: Path) -> tuple[list[Rec], Source]:
    """Every JSON object on a complete line of `path`, with its 1-based line number. Reads the
    file once, read-only; raises OSError when it cannot be read."""
    data = path.read_bytes()
    parts = data.split(b"\n")
    complete, tail = parts[:-1], parts[-1]
    records: list[Rec] = []
    skipped = 0
    for number, line in enumerate(complete, start=1):
        record = decode_record(line)
        if record is not None:
            records.append(Rec(line=number, data=record))
        elif line.strip():
            skipped += 1
    source = Source(
        lines=len(complete),
        bytes=len(data),
        skipped_lines=skipped,
        partial_last_line=bool(tail),
    )
    return records, source


def clean_name(value: Any) -> str:
    """`value` as a name safe to show and store (see the module docstring); `"unknown"` for
    anything that is not a string or is empty once cleaned."""
    return clean_id(value) or "unknown"


def clean_id(value: Any) -> str | None:
    """As `clean_name`, but None instead of `"unknown"`."""
    if not isinstance(value, str):
        return None
    kept = "".join(
        char
        for char in value
        if not unicodedata.category(char).startswith("C")
        and unicodedata.category(char) not in _DROPPED_SEPARATORS
    )
    return kept.strip()[:NAME_CHARS] or None


def when(value: Any) -> datetime | None:
    """A record's `timestamp` as an aware datetime, or None when it is missing or not a valid
    ISO 8601 string (a naive one is taken to be UTC)."""
    return parse_timestamp(value)


def iso(at: datetime | None) -> str | None:
    """`at` as the rest of the API writes times: ISO 8601 in UTC with microseconds."""
    return to_db(at)


def integer(value: Any) -> int | None:
    """`value` when it is an int (and not a bool), else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def ms_between(a: datetime | None, b: datetime | None) -> int | None:
    """Whole milliseconds from `a` to `b` (negative when `b` is earlier); None when either is
    unknown."""
    if a is None or b is None:
        return None
    return (b - a) // timedelta(milliseconds=1)
