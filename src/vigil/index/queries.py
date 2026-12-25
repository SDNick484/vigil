"""Reading the index, and writing vigil's own data (session metadata, launches) to it."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from vigil.harness import CLAUDE_CODE
from vigil.index.db import from_db, to_db, urls_from_db

Status = Literal["running", "background", "idle", "unknown"]

WaitingOn = Literal["permission", "question", "reply"]
"""What a live session that has stopped waits for (`vigil.harness.claude.waiting`): a
permission prompt, an answer to a question, or the next message."""


class Unset(Enum):
    UNSET = "unset"


UNSET = Unset.UNSET
"""Default for `set_meta` fields: leave the field as it is."""


@dataclass(frozen=True)
class SessionRow:
    session_id: str
    cwd: str | None
    git_branch: str | None
    version: str | None
    title: str | None
    first_prompt: str | None
    last_user: str | None
    last_assistant: str | None
    started_at: datetime | None
    last_activity_at: datetime | None
    message_count: int
    previous_session_id: str | None
    machine: str
    project_key: str
    project_label: str
    chain_id: str
    transcript_path: str
    label: str | None = None
    pinned: bool = False
    archived: bool = False
    note: str | None = None
    models: tuple[str, ...] = ()
    status: Status = "unknown"
    remote_url: str | None = None
    remote_url_at: datetime | None = None
    remote_urls: tuple[str, ...] = ()
    """Every Remote Control link the transcript recorded, oldest first (at most 50)."""
    open_url: str | None = None
    """The link to join the session by right now (`vigil.serialize.open_link`), set along with
    `status` by `apply_status`; None when it is not live or has no current link."""
    busy: bool = False
    """The live session is working right now (`LiveSession.busy`), set by `apply_status`; False
    when it is not live or the live sessions are not known."""
    waiting_on: WaitingOn | None = None
    """What the live session waits for from a person (`vigil.harness.claude.waiting.waiting_on`),
    set by `apply_status`; None when it is busy, not live, or that cannot be told."""
    stale: bool = False
    """Where the session is (a peer, a hub's machine) could not be reached or heard from lately:
    this is its last-known state."""
    received_at: datetime | None = None
    """On a hub, when it accepted the snapshot this session came from."""
    resume_url: str | None = None
    """On a hub, the page of the session there (`hub_mode.public_url`)."""
    machine_url: str | None = None
    """On a hub, the owning machine's own vigil (`[[machines]] url`)."""
    harness: str = CLAUDE_CODE
    """The harness the session ran in (`vigil.harness.Harness.id`). `session_id` is unique only
    within it."""


@dataclass(frozen=True)
class ProjectRow:
    project_key: str
    label: str
    session_count: int
    last_activity_at: datetime | None


_SEP = "\x1f"

# Every session with its vigil metadata and models, as one row each.
_VIEW = f"""
    SELECT s.*, m.label AS label, COALESCE(m.pinned, 0) AS pinned,
        COALESCE(m.archived, 0) AS archived, m.note AS note,
        (SELECT group_concat(sm.model, '{_SEP}') FROM session_models sm
            WHERE sm.harness = s.harness AND sm.session_id = s.session_id) AS models
    FROM sessions s LEFT JOIN session_meta m
        ON m.harness = s.harness AND m.session_id = s.session_id
"""

_NEWEST_FIRST = "last_activity_at IS NULL, last_activity_at DESC, session_id, harness"

_SEARCHED = ("title", "label", "note", "first_prompt", "cwd")


def _row(row: sqlite3.Row) -> SessionRow:
    models = row["models"]
    return SessionRow(
        session_id=row["session_id"],
        cwd=row["cwd"],
        git_branch=row["git_branch"],
        version=row["version"],
        title=row["title"],
        first_prompt=row["first_prompt"],
        last_user=row["last_user"],
        last_assistant=row["last_assistant"],
        started_at=from_db(row["started_at"]),
        last_activity_at=from_db(row["last_activity_at"]),
        message_count=row["message_count"],
        previous_session_id=row["previous_session_id"],
        machine=row["machine"],
        project_key=row["project_key"],
        project_label=row["project_label"],
        chain_id=row["chain_id"],
        transcript_path=row["transcript_path"],
        label=row["label"],
        pinned=bool(row["pinned"]),
        archived=bool(row["archived"]),
        note=row["note"],
        models=tuple(sorted(models.split(_SEP))) if models else (),
        remote_url=row["remote_url"],
        remote_url_at=from_db(row["remote_url_at"]),
        remote_urls=tuple(urls_from_db(row["remote_urls"])),
        harness=row["harness"],
    )


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_sessions(
    conn: sqlite3.Connection,
    *,
    query: str | None = None,
    project_key: str | None = None,
    since: datetime | None = None,
    include_archived: bool = False,
    collapse_chains: bool = True,
    limit: int = 200,
) -> list[SessionRow]:
    """Sessions matching every filter given, newest activity first.

    `query` is split on whitespace; each word must appear (case-insensitive for ASCII) in the
    title, label, note, first prompt or working directory. `since` keeps sessions active at or
    after that time. Archived sessions are left out unless `include_archived`.

    With `collapse_chains`, the result has one row per resume chain that has a matching session:
    the chain's newest session (newest non-archived one, unless `include_archived`), which is the
    one to resume.
    """
    where: list[str] = []
    params: list[Any] = []
    for word in (query or "").split():
        pattern = f"%{_like_escape(word)}%"
        where.append("(" + " OR ".join(f"{col} LIKE ? ESCAPE '\\'" for col in _SEARCHED) + ")")
        params.extend([pattern] * len(_SEARCHED))
    if project_key is not None:
        where.append("project_key = ?")
        params.append(project_key)
    if since is not None:
        where.append("last_activity_at >= ?")
        params.append(to_db(since))
    if not include_archived:
        where.append("archived = 0")
    condition = " AND ".join(where) or "1"

    if collapse_chains:
        visible = "1" if include_archived else "archived = 0"
        sql = f"""
            WITH v AS ({_VIEW}),
            hit AS (SELECT DISTINCT harness, chain_id FROM v WHERE {condition}),
            ranked AS (
                SELECT v.*, row_number() OVER (
                    PARTITION BY harness, chain_id ORDER BY {_NEWEST_FIRST}
                ) AS chain_rank
                FROM v WHERE (harness, chain_id) IN (SELECT harness, chain_id FROM hit)
                    AND {visible}
            )
            SELECT * FROM ranked WHERE chain_rank = 1 ORDER BY {_NEWEST_FIRST} LIMIT ?
        """
    else:
        sql = f"""
            WITH v AS ({_VIEW})
            SELECT * FROM v WHERE {condition} ORDER BY {_NEWEST_FIRST} LIMIT ?
        """
    params.append(limit)
    return [_row(row) for row in conn.execute(sql, params)]


def get_session(
    conn: sqlite3.Connection, session_id: str, harness: str | None = None
) -> SessionRow | None:
    """A session (of `harness` only, when given) by exact id, else by a unique id prefix, else by
    exact title (the newest session with that title). None when nothing matches, or the id or
    prefix is ambiguous (two harnesses may use the same id)."""
    ident = session_id.strip()
    if not ident:
        return None
    of_harness = f"WITH v AS ({_VIEW}) SELECT * FROM v WHERE (?1 IS NULL OR harness = ?1) AND "
    for condition in ("session_id = ?2", "substr(session_id, 1, length(?2)) = ?2"):
        matches = conn.execute(f"{of_harness} {condition} LIMIT 2", (harness, ident)).fetchall()
        if matches:
            return _row(matches[0]) if len(matches) == 1 else None
    titled = conn.execute(
        f"{of_harness} title = ?2 ORDER BY {_NEWEST_FIRST} LIMIT 1", (harness, ident)
    ).fetchone()
    return _row(titled) if titled is not None else None


def chain(conn: sqlite3.Connection, chain_id: str, harness: str = CLAUDE_CODE) -> list[SessionRow]:
    """Every session in a resume chain of `harness`, oldest first."""
    rows = conn.execute(
        f"WITH v AS ({_VIEW}) SELECT * FROM v WHERE harness = ? AND chain_id = ? "
        "ORDER BY started_at IS NULL, started_at, last_activity_at, session_id",
        (harness, chain_id),
    )
    return [_row(row) for row in rows]


def harnesses(conn: sqlite3.Connection) -> set[str]:
    """The harnesses that some indexed session ran in."""
    return {row[0] for row in conn.execute("SELECT DISTINCT harness FROM sessions")}


def list_projects(conn: sqlite3.Connection) -> list[ProjectRow]:
    """Every project with its session count and latest activity, newest activity first."""
    rows = conn.execute(
        """
        SELECT project_key, max(project_label) AS label, count(*) AS session_count,
            max(last_activity_at) AS last_activity_at
        FROM sessions GROUP BY project_key
        ORDER BY last_activity_at IS NULL, last_activity_at DESC, project_key
        """
    )
    return [
        ProjectRow(
            project_key=row["project_key"],
            label=row["label"],
            session_count=row["session_count"],
            last_activity_at=from_db(row["last_activity_at"]),
        )
        for row in rows
    ]


def set_meta(
    conn: sqlite3.Connection,
    session_id: str,
    harness: str = CLAUDE_CODE,
    *,
    label: str | None | Literal[Unset.UNSET] = UNSET,
    pinned: bool | Literal[Unset.UNSET] = UNSET,
    archived: bool | Literal[Unset.UNSET] = UNSET,
    note: str | None | Literal[Unset.UNSET] = UNSET,
) -> None:
    """Change vigil's own metadata for a session of `harness`; only the fields given change.
    Stored in the index (never in the harness's home) and kept across rescans. Does not check
    that the session is indexed."""
    changes: dict[str, object] = {}
    if label is not UNSET:
        changes["label"] = label
    if pinned is not UNSET:
        changes["pinned"] = int(pinned)
    if archived is not UNSET:
        changes["archived"] = int(archived)
    if note is not UNSET:
        changes["note"] = note
    now = to_db(datetime.now(UTC))
    with conn:
        conn.execute(
            "INSERT INTO session_meta (harness, session_id, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (harness, session_id) DO NOTHING",
            (harness, session_id, now),
        )
        assignments = ", ".join(f"{column} = ?" for column in [*changes, "updated_at"])
        conn.execute(
            f"UPDATE session_meta SET {assignments} WHERE harness = ? AND session_id = ?",
            [*changes.values(), now, harness, session_id],
        )


def record_launch(
    conn: sqlite3.Connection,
    *,
    source: Literal["vigil", "shell"],
    subcommand: str | None,
    flags: list[str],
    at: datetime,
    session_id: str | None,
) -> None:
    """Record one launch of `claude`: flag names only, never their values."""
    with conn:
        conn.execute(
            "INSERT INTO launches (at, source, subcommand, flags, session_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (to_db(at), source, subcommand, json.dumps(list(flags)), session_id),
        )


def vigil_launch_flags(conn: sqlite3.Connection, session_id: str) -> list[str]:
    """The flag names of the launches vigil itself made of `session_id`, de-duplicated, first seen
    first. Shell-history launches carry no session id, so they never appear here."""
    rows = conn.execute(
        "SELECT flags FROM launches WHERE source = 'vigil' AND session_id = ? ORDER BY id",
        (session_id,),
    )
    names: dict[str, None] = {}
    for (flags,) in rows:
        for name in json.loads(flags):
            names[name] = None
    return list(names)


def latest_project_cwd(conn: sqlite3.Connection, project_key: str) -> str | None:
    """The working folder of the newest indexed session of project `project_key` that has one
    (archived sessions count: they are still indexed), or None when there is none. A key that
    starts with `~`, as a hub serves a folder under the home folder, means this user's."""
    if project_key == "~" or project_key.startswith("~/"):
        project_key = str(Path.home()) + project_key[1:]
    row = conn.execute(
        f"SELECT cwd FROM sessions WHERE project_key = ? AND cwd IS NOT NULL AND cwd != '' "
        f"ORDER BY {_NEWEST_FIRST} LIMIT 1",
        (project_key,),
    ).fetchone()
    return str(row[0]) if row is not None else None


def is_indexed_cwd(conn: sqlite3.Connection, cwd: str) -> bool:
    """Whether some indexed session's working folder is exactly `cwd`."""
    row = conn.execute("SELECT 1 FROM sessions WHERE cwd = ? LIMIT 1", (cwd,)).fetchone()
    return row is not None
