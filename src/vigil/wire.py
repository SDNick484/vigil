"""The session record that crosses the wire, and the snapshot that carries it: one definition.

`SessionRecord` is the record. Its fields are the names and types; the `Kind` of each says how a
value from another machine is checked. Everything that writes or reads a session uses it:

- `session_to_dict` writes it: for `vigil ... --json`, the JSON API (`vigil.web.api.SessionOut`),
  the snapshot a machine pushes, and what is kept of a peer.
- `parse_session` reads it from a snapshot, strictly (a hub, and the files it keeps): a known field
  with the wrong type, a time that is not ISO 8601, a link to another host, or a session without
  `id` or `chain_id` refuses the whole snapshot, naming the first problem.
- `read_session` reads it from a peer's API, leniently: a malformed field reads as if absent, and
  only a session without a usable `id` is dropped.

Both ignore a field they do not know, and the fields only the reader may set (`Kind.READER`). To
both, a `status` they do not know (a newer machine's) is `unknown`, and such a `waiting_on` null.

To add a field: a line in `SessionRecord`, one in `session_to_dict`, and one in `session_row`. A
reader on an older release ignores it, so fields are only ever added, never renamed or removed, and
`SNAPSHOT_FORMAT` changes only when an older reader could no longer make sense of a snapshot.

`Snapshot`, `snapshot_to_dict`, and `parse_snapshot` are the envelope a machine pushes to a hub.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum, auto
from hashlib import sha256
from typing import Annotated, Any, TypedDict, cast, get_args, get_type_hints

from vigil.harness import CLAUDE_CODE
from vigil.harness.claude.transcript import MAX_REMOTE_URLS, REMOTE_URL
from vigil.index.db import to_db
from vigil.index.queries import SessionRow, Status, WaitingOn
from vigil.resume import short_id

SNAPSHOT_FORMAT = 1
"""The version of the wire format, sent as `format` and refused when it is another."""
MAX_SNAPSHOT_SESSIONS = 500
TEXT_LIMIT = 500
"""Most characters kept of a string: of every one in a snapshot, and of a peer's transcript
snippets (the index's own limit)."""

SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
HARNESS_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")

_STATUSES: frozenset[str] = frozenset(get_args(Status))
_WAITING_ON: frozenset[str] = frozenset(get_args(WaitingOn))


class SnapshotError(ValueError):
    """A pushed snapshot cannot be used; the message names the first problem, e.g.
    `"sessions[3].busy: must be true or false"`."""


class Kind(Enum):
    """How a field of a session is checked when it is read."""

    ID = auto()
    """A session id (`SESSION_ID`)."""
    HARNESS = auto()
    """A harness's id (`HARNESS_ID`), known to this vigil or not."""
    CHAIN = auto()
    """A string that is not empty."""
    TEXT = auto()
    """A string or null."""
    SNIPPET = auto()
    """As `TEXT`: a piece of the transcript, cut to `TEXT_LIMIT` whoever sends it."""
    FLAG = auto()
    COUNT = auto()
    """A whole number, 0 or more."""
    TEXTS = auto()
    """A list of strings."""
    TIME = auto()
    """An ISO 8601 time or null."""
    LINK = auto()
    """A Claude Remote Control link (`REMOTE_URL`) or null."""
    LINKS = auto()
    """A list of such links; the last `MAX_REMOTE_URLS` are kept."""
    STATUS = auto()
    """A string; one that is not a `Status` reads as `unknown`."""
    WAITING = auto()
    """A string or null; one that is not a `WaitingOn` reads as null."""
    READER = auto()
    """Set by whoever serves the record, never taken from the machine that sent it."""


class SessionRecord(TypedDict):
    """One session, as JSON-ready values, in the order they are written.

    - `id` is the session id (the index's `session_id`); `short_id` is its first 8 characters.
    - `harness` is the harness the session ran in, `claude-code` when it is absent (a machine on an
      older release); the session id is unique only within it.
    - `previous_id` is the session this one continued, if known; `chain_id` groups a resume chain.
    - `name` is `label` if set, else `title`, else null (`first_prompt` is a separate field).
    - `started_at` and `last_activity_at` are ISO 8601 strings in UTC (or null).
    - `remote_url` is the session's Claude Remote Control link (or null) and `remote_url_at` when
      it was written, an ISO 8601 string in UTC.
    - `remote_urls` is every Remote Control link the session had, oldest first (at most 50).
    - `open_url` is the link to join the session by right now (`vigil.serialize.open_link`: it is
      live and the link is from its current run), else null; null too where the live sessions are
      not known.
    - `busy` is true when the session is live and working on something now, else false.
    - `waiting_on` is what a live session that is not busy waits for from a person, read from
      the end of its transcript (`vigil.harness.claude.waiting`): `permission` (stopped at a
      permission prompt),
      `question` (asked a question), or `reply` (its turn ended); null when it is busy, not live,
      or that cannot be told.
    - `stale` is true when the machine the session is on could not be reached (a peer) or heard
      from lately (a hub): everything else is then its last-known state. `received_at` (ISO 8601,
      or null) is when a hub accepted the snapshot the session came from; `resume_url` the
      session's page on the hub and `machine_url` the owning machine's vigil, null where there
      is none (always, on a vigil that is not a hub).
    - `models` is a sorted list; `status` is `running`, `background`, `idle`, or `unknown`.
    """

    id: Annotated[str, Kind.ID]
    short_id: Annotated[str, Kind.TEXT]
    harness: Annotated[str, Kind.HARNESS]
    name: Annotated[str | None, Kind.TEXT]
    title: Annotated[str | None, Kind.TEXT]
    label: Annotated[str | None, Kind.TEXT]
    note: Annotated[str | None, Kind.TEXT]
    pinned: Annotated[bool, Kind.FLAG]
    archived: Annotated[bool, Kind.FLAG]
    cwd: Annotated[str | None, Kind.TEXT]
    git_branch: Annotated[str | None, Kind.TEXT]
    version: Annotated[str | None, Kind.TEXT]
    first_prompt: Annotated[str | None, Kind.SNIPPET]
    last_user: Annotated[str | None, Kind.SNIPPET]
    last_assistant: Annotated[str | None, Kind.SNIPPET]
    started_at: Annotated[str | None, Kind.TIME]
    last_activity_at: Annotated[str | None, Kind.TIME]
    message_count: Annotated[int, Kind.COUNT]
    models: Annotated[list[str], Kind.TEXTS]
    previous_id: Annotated[str | None, Kind.TEXT]
    chain_id: Annotated[str, Kind.CHAIN]
    machine: Annotated[str, Kind.TEXT]
    project_key: Annotated[str, Kind.TEXT]
    project_label: Annotated[str, Kind.TEXT]
    transcript_path: Annotated[str, Kind.TEXT]
    status: Annotated[Status, Kind.STATUS]
    remote_url: Annotated[str | None, Kind.LINK]
    remote_url_at: Annotated[str | None, Kind.TIME]
    remote_urls: Annotated[list[str], Kind.LINKS]
    open_url: Annotated[str | None, Kind.LINK]
    busy: Annotated[bool, Kind.FLAG]
    waiting_on: Annotated[WaitingOn | None, Kind.WAITING]
    stale: Annotated[bool, Kind.READER]
    received_at: Annotated[str | None, Kind.READER]
    resume_url: Annotated[str | None, Kind.READER]
    machine_url: Annotated[str | None, Kind.READER]


FIELDS: Mapping[str, Kind] = {
    name: hint.__metadata__[0]
    for name, hint in get_type_hints(SessionRecord, include_extras=True).items()
}
"""Every field of `SessionRecord` with its kind."""

_REQUIRED = ("id", "chain_id")
"""The fields a snapshot's session must have; any other that is absent reads as null, false, 0, or
empty."""


def display_name(row: SessionRow) -> str | None:
    """What to call a session: the label vigil holds, else Claude Code's title, else None."""
    return row.label or row.title or None


def session_to_dict(row: SessionRow) -> dict[str, object]:
    """`row` as a `SessionRecord`."""
    record: SessionRecord = {
        "id": row.session_id,
        "short_id": short_id(row.session_id),
        "harness": row.harness,
        "name": display_name(row),
        "title": row.title,
        "label": row.label,
        "note": row.note,
        "pinned": row.pinned,
        "archived": row.archived,
        "cwd": row.cwd,
        "git_branch": row.git_branch,
        "version": row.version,
        "first_prompt": row.first_prompt,
        "last_user": row.last_user,
        "last_assistant": row.last_assistant,
        "started_at": to_db(row.started_at),
        "last_activity_at": to_db(row.last_activity_at),
        "message_count": row.message_count,
        "models": list(row.models),
        "previous_id": row.previous_session_id,
        "chain_id": row.chain_id,
        "machine": row.machine,
        "project_key": row.project_key,
        "project_label": row.project_label,
        "transcript_path": row.transcript_path,
        "status": row.status,
        "remote_url": row.remote_url,
        "remote_url_at": to_db(row.remote_url_at),
        "remote_urls": list(row.remote_urls),
        "open_url": row.open_url,
        "busy": row.busy,
        "waiting_on": row.waiting_on,
        "stale": row.stale,
        "received_at": to_db(row.received_at),
        "resume_url": row.resume_url,
        "machine_url": row.machine_url,
    }
    return dict(record)


def parse_time(value: Any, where: str) -> datetime:
    """An ISO 8601 time (naive taken as UTC), else SnapshotError naming `where`."""
    if isinstance(value, str):
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            return at.replace(tzinfo=UTC) if at.tzinfo is None else at
    raise SnapshotError(f"{where}: must be an ISO 8601 time")


def _is_link(value: Any) -> bool:
    return isinstance(value, str) and REMOTE_URL.fullmatch(value) is not None


def _check(kind: Kind, value: Any, where: str) -> Any:
    """`value`, checked as a field of `kind`: as it is, but for a status or a label this vigil
    does not know, and for links beyond the most that are kept. Raises SnapshotError, `where`
    first."""
    problem: str | None = None
    match kind:
        case Kind.ID:
            if not isinstance(value, str) or not SESSION_ID.fullmatch(value):
                problem = "must be a session id (letters, digits, - and _)"
        case Kind.HARNESS:
            if not isinstance(value, str) or not HARNESS_ID.fullmatch(value):
                problem = "must be a harness id (lowercase letters, digits, and -)"
        case Kind.CHAIN:
            if not isinstance(value, str) or not value:
                problem = "must be a non-empty string"
        case Kind.TEXT | Kind.SNIPPET:
            if value is not None and not isinstance(value, str):
                problem = "must be a string or null"
        case Kind.FLAG:
            if not isinstance(value, bool):
                problem = "must be true or false"
        case Kind.COUNT:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                problem = "must be a whole number, 0 or more"
        case Kind.TEXTS | Kind.LINKS:
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                problem = "must be a list of strings"
            elif kind is Kind.LINKS:
                for number, url in enumerate(value):
                    _check(Kind.LINK, url, f"{where}[{number}]")
                value = value[-MAX_REMOTE_URLS:]
        case Kind.TIME:
            if value is not None:
                parse_time(value, where)
        case Kind.LINK:
            if value is not None and not _is_link(value):
                problem = "must be null or a Claude Remote Control link"
        case Kind.STATUS:
            if not isinstance(value, str):
                problem = "must be a string"
            elif value not in _STATUSES:
                value = "unknown"
        case Kind.WAITING:
            if value is not None and not isinstance(value, str):
                problem = "must be a string or null"
            elif value not in _WAITING_ON:
                value = None
        case Kind.READER:
            raise AssertionError("a field the reader sets is never read")
    if problem is not None:
        raise SnapshotError(f"{where}: {problem}")
    return value


def _cut(value: Any) -> Any:
    """`value` (a string, a list of strings, or None) with every string cut to `TEXT_LIMIT`."""
    if isinstance(value, list):
        return [_cut(item) for item in value]
    return value[:TEXT_LIMIT] if isinstance(value, str) else value


def parse_session(data: Any, where: str, machine: str) -> dict[str, Any]:
    """One session of a snapshot, checked strictly: only its known fields, `machine` set to
    `machine`, every string cut to `TEXT_LIMIT`. A known field that is absent is left out.
    Raises SnapshotError naming the first problem, `where` first."""
    if not isinstance(data, dict):
        raise SnapshotError(f"{where}: must be an object")
    record: dict[str, Any] = {}
    for key, kind in FIELDS.items():
        if key not in data:
            if key in _REQUIRED:
                raise SnapshotError(f"{where}.{key}: is missing")
        elif kind is not Kind.READER:
            record[key] = _cut(_check(kind, data[key], f"{where}.{key}"))
    if record.get("busy") and "waiting_on" in record:
        record["waiting_on"] = None  # a busy session waits for nobody
    record["machine"] = machine
    return record


def read_session(data: Mapping[str, Any], machine: str) -> dict[str, Any] | None:
    """One session as a peer's API serves it, checked leniently: only its known fields, `machine`
    set to `machine`, and snippets cut to `TEXT_LIMIT`. A malformed field is left out, as is a
    malformed item of a list. None when the session has no usable `id`."""
    record: dict[str, Any] = {}
    for key, kind in FIELDS.items():
        if key not in data or kind is Kind.READER:
            continue
        value = data[key]
        if isinstance(value, list):
            if kind is Kind.TEXTS:
                value = [item for item in value if isinstance(item, str)]
            elif kind is Kind.LINKS:
                value = [item for item in value if _is_link(item)]
        try:
            value = _check(kind, value, key)
        except SnapshotError:
            continue
        record[key] = _cut(value) if kind is Kind.SNIPPET else value
    if "id" not in record:
        return None
    record.setdefault("chain_id", record["id"])
    if record.get("busy"):
        record["waiting_on"] = None
    if record.get("remote_url") is None:
        record["remote_url_at"] = None
    record["machine"] = machine
    return record


def session_row[R: SessionRow](kind: type[R], record: Mapping[str, Any], **extra: Any) -> R:
    """A session as `parse_session` or `read_session` left it, as a row of type `kind`; `extra` sets
    the fields only the reader may set, and those `kind` adds."""

    def time(key: str) -> datetime | None:
        value = record.get(key)
        return None if value is None else parse_time(value, key)

    project_key = record.get("project_key") or ""
    return kind(
        session_id=record["id"],
        cwd=record.get("cwd"),
        git_branch=record.get("git_branch"),
        version=record.get("version"),
        title=record.get("title"),
        first_prompt=record.get("first_prompt"),
        last_user=record.get("last_user"),
        last_assistant=record.get("last_assistant"),
        started_at=time("started_at"),
        last_activity_at=time("last_activity_at"),
        message_count=record.get("message_count", 0),
        previous_session_id=record.get("previous_id"),
        machine=record["machine"],
        project_key=project_key,
        project_label=record.get("project_label") or project_key,
        chain_id=record["chain_id"],
        transcript_path=record.get("transcript_path") or "",
        label=record.get("label"),
        pinned=record.get("pinned", False),
        archived=record.get("archived", False),
        note=record.get("note"),
        models=tuple(sorted(record.get("models", ()))),
        status=record.get("status", "unknown"),
        remote_url=record.get("remote_url"),
        remote_url_at=time("remote_url_at"),
        remote_urls=tuple(record.get("remote_urls", ())),
        open_url=record.get("open_url"),
        busy=record.get("busy", False),
        waiting_on=record.get("waiting_on"),
        harness=record.get("harness", CLAUDE_CODE),
        **extra,
    )


@dataclass(frozen=True)
class Snapshot:
    """A checked snapshot: `sessions` as `parse_session` leaves them; `digest` is
    `canonical_digest` of the `sessions` array as it was received."""

    machine: str
    generated_at: datetime
    vigil_version: str
    live_checked_at: datetime | None
    sessions: list[dict[str, Any]]
    digest: str


def canonical_digest(sessions: list[Any]) -> str:
    """SHA-256 (hex) of `sessions` as canonical JSON: sorted keys, no whitespace, UTF-8."""
    text = json.dumps(sessions, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(text.encode()).hexdigest()


def snapshot_to_dict(
    machine: str,
    generated_at: datetime,
    vigil_version: str,
    live_checked_at: datetime | None,
    sessions: list[dict[str, Any]],
) -> dict[str, Any]:
    """A snapshot as `PUT /ingest/{name}/sessions` takes it; `sessions` are `SessionRecord`s."""
    return {
        "format": SNAPSHOT_FORMAT,
        "machine": machine,
        "generated_at": to_db(generated_at),
        "vigil_version": vigil_version,
        "live_checked_at": to_db(live_checked_at),
        "sessions": sessions,
    }


def parse_snapshot(body: bytes, name: str) -> Snapshot:
    """The snapshot `name` pushed as `body` (JSON), checked as this module's docstring says.
    Raises SnapshotError naming the first problem."""
    try:
        data = json.loads(body)
    except (RecursionError, ValueError) as error:
        raise SnapshotError(f"not JSON: {error}"[:TEXT_LIMIT]) from None
    return read_snapshot(data, name)


def read_snapshot(data: Any, name: str, digest: str | None = None) -> Snapshot:
    """The snapshot of the machine `name` in `data` (parsed JSON), checked as `parse_snapshot`
    does. `digest` is that of the sessions as they were pushed, when `data` no longer holds them
    so (a hub's file, where they were cut). Raises SnapshotError naming the first problem."""
    if not isinstance(data, dict):
        raise SnapshotError("the body must be a JSON object")
    snapshot = cast(dict[str, Any], data)
    snapshot_format = snapshot.get("format")
    if type(snapshot_format) is not int or snapshot_format != SNAPSHOT_FORMAT:
        raise SnapshotError(f"format: must be {SNAPSHOT_FORMAT}")
    if snapshot.get("machine") != name:
        raise SnapshotError(f"machine: must be {name!r}, the machine pushed for")
    generated_at = parse_time(snapshot.get("generated_at"), "generated_at")
    vigil_version = snapshot.get("vigil_version")
    if not isinstance(vigil_version, str):
        raise SnapshotError("vigil_version: must be a string")
    checked = snapshot.get("live_checked_at")
    live_checked_at = None if checked is None else parse_time(checked, "live_checked_at")
    sessions = snapshot.get("sessions")
    if not isinstance(sessions, list):
        raise SnapshotError("sessions: must be a list")
    items: list[Any] = sessions
    if len(items) > MAX_SNAPSHOT_SESSIONS:
        raise SnapshotError(f"sessions: at most {MAX_SNAPSHOT_SESSIONS} sessions")
    return Snapshot(
        machine=name,
        generated_at=generated_at,
        vigil_version=vigil_version[:TEXT_LIMIT],
        live_checked_at=live_checked_at,
        sessions=[
            parse_session(item, f"sessions[{number}]", name) for number, item in enumerate(items)
        ],
        digest=canonical_digest(items) if digest is None else digest,
    )
