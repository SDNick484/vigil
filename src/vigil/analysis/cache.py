"""The analysis cache (spec §9, "Caching"): each session's report, stored in the index's
`session_analysis` table and keyed on a fingerprint of the files it was computed from.

Nothing is computed ahead of time: `load_report` fills the cache on demand. The Claude home is
only ever read; the only writes are to the index, and a write that fails (a read-only index) is
not an error.
"""

import hashlib
import json
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vigil.analysis import records
from vigil.analysis.session import analyze_session
from vigil.harness import CLAUDE_CODE
from vigil.index.db import to_db
from vigil.index.queries import SessionRow

log = logging.getLogger(__name__)

_COUNTED = ("agent-*.jsonl", "agent-*.meta.json")
"""The files of a transcript's `subagents` folder that its report reads."""


def fingerprint(path: Path) -> str:
    """The SHA-256 hex of `FORMAT` and, sorted by name, each file's name (relative to the
    transcript's folder), size and modification time in nanoseconds, for the transcript at `path`
    and every `agent-*.jsonl` and `agent-*.meta.json` in its `subagents` folder. Only reads
    metadata. Raises OSError when the transcript cannot be stat'ed; a subagent file that goes
    away while being listed is left out."""
    base = path.parent
    info = path.stat()
    files = [(path.name, info.st_size, info.st_mtime_ns)]
    folder = path.with_suffix("") / "subagents"
    for pattern in _COUNTED:
        for file in folder.glob(pattern):
            try:
                found = file.stat()
            except OSError:
                continue
            files.append((str(file.relative_to(base)), found.st_size, found.st_mtime_ns))
    files.sort()
    data = json.dumps([records.FORMAT, files], separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class NotAnalysed(Exception):
    """The session is of a harness whose transcripts the analysis cannot read."""

    def __init__(self, row: SessionRow) -> None:
        super().__init__(
            f"cannot analyze: {row.session_id[:8]} is a session of {row.harness}, and vigil can "
            "analyze only Claude Code sessions"
        )


def load_report(conn: sqlite3.Connection, row: SessionRow) -> dict[str, Any]:
    """The report of the session `row` (`analyze_session`): the stored one when its format and
    fingerprint match, else computed afresh and stored in its place. The fingerprint is taken
    before the transcript is read, so a file that grows during the analysis is recomputed next
    time. A stored report that is not a JSON object is a miss; a failed write is logged and the
    report still returned. Raises OSError when the transcript cannot be read, and
    NotAnalysed for a session of another harness than Claude Code."""
    if row.harness != CLAUDE_CODE:
        raise NotAnalysed(row)
    path = Path(row.transcript_path)
    current = fingerprint(path)
    found = conn.execute(
        "SELECT format, fingerprint, report FROM session_analysis "
        "WHERE harness = ? AND session_id = ?",
        (row.harness, row.session_id),
    ).fetchone()
    if found is not None and found[0] == records.FORMAT and found[1] == current:
        cached = _decode(found[2])
        if cached is not None:
            return cached
    report = analyze_session(path)
    try:
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO session_analysis "
                "(harness, session_id, format, fingerprint, computed_at, report) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    row.harness,
                    row.session_id,
                    records.FORMAT,
                    current,
                    to_db(datetime.now(UTC)),
                    json.dumps(report, separators=(",", ":")),
                ),
            )
    except sqlite3.Error as error:
        log.info("analysis of %s not cached: %s", row.session_id, error)
    return report


def _decode(text: object) -> dict[str, Any] | None:
    """A stored report, or None when it is not a JSON object."""
    if not isinstance(text, str):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None
