"""Claude Code's transcript and subagent files as content-free fleet events.

Every attribute goes through `clean_attrs`, and every other string an event carries is made safe
to store and send. Files are only ever opened for reading.

A forked session's file starts with copies of its source's records. A copied `assistant` record
says so (`requestSessionId`) and emits nothing. A copied `user` record is not marked, so the ids
of usage and tool events come from the message id or call id alone: the same call seen in two
files is one event. What remains: a copied tool result whose original file is gone is counted for
the fork."""

import hashlib
import json
import os
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import IO, Any

from vigil.fleet.events import Event, clean_attrs, event_id

HARNESS = "claude-code"
HEAD = 200
"""Lines of a main transcript searched for a `cwd`: it opens with state records that have none."""

# The record types counted by name in transcripts of Claude Code 2.1.304 to 2.1.355.
_KNOWN_TYPES = frozenset(
    {
        "user",
        "assistant",
        "system",
        "attachment",
        "api-request",
        "api-request-blob",
        "api-request-route",
        "api-request-shape",
        "queue-operation",
        "last-prompt",
        "atis-latch",
        "session-owner",
        "mode",
        "permission-mode",
        "ai-title",
        "bridge-session",
        "data-flow-records",
        "pr-link",
        "tools-used",
        "file-history-snapshot",
        "file-history-delta",
        "call-started",
        "relocated",
        "worktree-state",
        "cost-state",
        "custom-title",
        "agent-name",
        "derived-from",
        "declined-call",
        "summary",
    }
)
_TOOL_KINDS = {
    "read": ("Read", "NotebookRead"),
    "edit": ("Edit", "Write", "NotebookEdit"),
    "execute": ("Bash",),
    "search": ("Grep", "Glob", "ToolSearch"),
    "fetch": ("WebFetch", "WebSearch"),
    "agent": ("Agent", "Task", "Workflow"),
}
_KIND_OF_TOOL = {name: kind for kind, names in _TOOL_KINDS.items() for name in names}
_TOKEN_ATTRS = {
    "input_tokens": "gen_ai.usage.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
    "cache_read_input_tokens": "gen_ai.usage.cache_read.input_tokens",
    "cache_creation_input_tokens": "gen_ai.usage.cache_write.input_tokens",
}
_SHARED_NAMES = frozenset({"usage.recorded", "tool.started", "tool.finished"})
"""Events whose id does not depend on the file they were read from (forks copy their records)."""
_AGENT_FILES = (("agent-*.jsonl", "subagent"), ("workflows/wf_*/agent-*.jsonl", "workflow"))
_MAX_FIELD = 200
"""The longest string a hub takes outside the attributes."""

type _Record = dict[str, Any]
type _Fact = tuple[str, str | None, Mapping[str, object]]
"""An event a record holds: its name, its record key (None for the record's own) and its
attributes before cleaning."""


@dataclass(frozen=True, slots=True)
class SourceFile:
    """One transcript file and what is known of its run without reading it."""

    key: str  # path relative to the Claude home, the stable source identity
    path: Path
    session: str
    run: str  # the session id for a main transcript, else the agent id
    parent_run: str | None
    kind: str  # "main", "subagent", or "workflow"
    label: str | None  # meta agentType, for a subagent
    model: str | None
    depth: int
    finished: bool  # meta "finished", for a subagent


@dataclass(frozen=True, slots=True)
class Parsed:
    """What one read of a source found."""

    events: list[Event]
    offset: int
    """Where the next read starts: the end of the last complete line."""
    drift: Counter[str]
    """What this version of the adapter did not understand, by name only."""


def _utf8(text: str) -> str:
    """`text` with what UTF-8 cannot encode (a lone surrogate) replaced."""
    return text.encode(errors="replace").decode()


def _field(text: str) -> str:
    """`text` as a hub takes it in a field: no control character or surrogate, and not too long."""
    return "".join(
        "?" if unicodedata.category(char) in ("Cc", "Cs") else char for char in text[:_MAX_FIELD]
    )


def _relative_key(claude_home: Path, path: Path) -> str:
    return _utf8(path.relative_to(claude_home).as_posix())


def _meta(path: Path) -> _Record:
    """The `agent-*.meta.json` beside the transcript `path`, or {} when it cannot be read."""
    try:
        data = json.loads(path.with_suffix(".meta.json").read_bytes())
    except OSError, ValueError, RecursionError:
        return {}
    return data if isinstance(data, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _agent_source(claude_home: Path, path: Path, session: str, kind: str) -> SourceFile:
    meta = _meta(path)
    depth = meta.get("spawnDepth")
    parent = _text(meta.get("parentAgentId"))
    return SourceFile(
        key=_relative_key(claude_home, path),
        path=path,
        session=_field(session),
        run=_field(path.stem.removeprefix("agent-")),
        parent_run=_field(parent or session),
        kind=kind,
        label=_text(meta.get("agentType")),
        model=_text(meta.get("model")),
        depth=depth if type(depth) is int and depth >= 0 else 1,
        finished=meta.get("finished") is True,
    )


def discover_session(claude_home: Path, project_dir: Path, session: str) -> list[SourceFile]:
    """The sources of one session in `project_dir`: its main transcript and its agents' files."""
    if session.startswith(".") or "/" in session:
        return []
    sources: list[SourceFile] = []
    main = project_dir / f"{session}.jsonl"
    if main.is_file():
        sources.append(
            SourceFile(
                key=_relative_key(claude_home, main),
                path=main,
                session=_field(session),
                run=_field(session),
                parent_run=None,
                kind="main",
                label=None,
                model=None,
                depth=0,
                finished=False,
            )
        )
    subagents = project_dir / session / "subagents"
    for pattern, kind in _AGENT_FILES:
        sources += [
            _agent_source(claude_home, path, session, kind)
            for path in sorted(subagents.glob(pattern))
            if path.is_file()
        ]
    return sources


def discover(claude_home: Path) -> list[SourceFile]:
    """Every source under `claude_home`, sorted by key."""
    sources: list[SourceFile] = []
    for project in (claude_home / "projects").glob("*"):
        sessions = {path.stem for path in project.glob("*.jsonl")}
        sessions |= {path.parent.name for path in project.glob("*/subagents")}
        for session in sessions:
            sources += discover_session(claude_home, project, session)
    return sorted(sources, key=lambda source: source.key)


def tool_kind(name: str) -> str:
    """What a tool does, from its name."""
    return _KIND_OF_TOOL.get(name, "other")


def _tool_name(name: str) -> str:
    """An MCP tool's name holds its server's name, so it is sent as a hash."""
    if name.startswith("mcp__"):
        return "mcp__" + hashlib.sha256(_utf8(name).encode()).hexdigest()[:8]
    return name


def _lines(handle: IO[bytes], offset: int) -> Iterator[tuple[int, int, _Record | None]]:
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


def _is_copy(source: SourceFile, record: _Record) -> bool:
    """True for an `assistant` record a fork copied from the session it was forked from."""
    requested = record.get("requestSessionId")
    return (
        record.get("type") == "assistant" and requested is not None and requested != source.session
    )


def _project_cwd(source: SourceFile, record: _Record) -> str | None:
    """The `cwd` a main transcript's start can be taken from: a fork's copies do not count."""
    cwd = record.get("cwd")
    return cwd if isinstance(cwd, str) and not _is_copy(source, record) else None


def _opening(source: SourceFile, handle: IO[bytes]) -> tuple[int | None, str | None] | None:
    """Where a main transcript's `session.started` is taken from, as the record's byte offset and
    `cwd`: the first record with one in the first `HEAD` lines, else the first record. None when
    the file is still too short to tell. It depends on the file alone, not on how it is read."""
    first: int | None = None
    lines = 0
    for start, _, record in islice(_lines(handle, 0), HEAD):
        lines += 1
        if record is None:
            continue
        if (cwd := _project_cwd(source, record)) is not None:
            return start, cwd
        if first is None:
            first = start
    return (first, None) if lines == HEAD else None


def _held_record(handle: IO[bytes], offset: int) -> bool:
    """True when an earlier read, up to `offset`, held a record."""
    for start, _, record in _lines(handle, 0):
        if start >= offset:
            break
        if record is not None:
            return True
    return False


def _session_fact(cwd: str | None) -> _Fact:
    """`session.started`. Its record key is fixed, so its id does not depend on which record it
    was taken from."""
    attrs: dict[str, object] = {
        "vigil.project": PurePosixPath(cwd or "").name or None,
        "vigil.session.origin": "new",
        "vigil.run.kind": "main",
    }
    return "session.started", "started", attrs


def _agent_fact(source: SourceFile) -> _Fact:
    attrs: dict[str, object] = {
        "gen_ai.agent.name": source.label,
        "gen_ai.request.model": source.model,
        "vigil.agent.depth": source.depth,
        "vigil.run.kind": source.kind,
    }
    return "agent.started", None, attrs


def _blocks(message: _Record, kind: str) -> Iterator[_Record]:
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == kind:
                yield block


def _assistant_facts(message: _Record, counted: set[str]) -> Iterator[_Fact]:
    message_id = message.get("id")
    usage = message.get("usage")
    if (
        isinstance(message_id, str)
        and message_id not in counted
        and isinstance(usage, dict)
        and message.get("model") != "<synthetic>"
    ):
        counted.add(message_id)
        yield "usage.recorded", message_id, {attr: usage.get(k) for k, attr in _TOKEN_ATTRS.items()}
    for block in _blocks(message, "tool_use"):
        call_id, name = block.get("id"), block.get("name")
        if isinstance(call_id, str) and isinstance(name, str):
            attrs = {
                "gen_ai.tool.name": _tool_name(name),
                "gen_ai.tool.call.id": call_id,
                "vigil.tool.kind": tool_kind(name),
            }
            yield "tool.started", call_id, attrs


def _user_facts(record: _Record, message: _Record) -> Iterator[_Fact]:
    for block in _blocks(message, "tool_result"):
        call_id = block.get("tool_use_id")
        if not isinstance(call_id, str):
            continue
        if record.get("toolDenialKind") is not None:
            status = "cancelled"
        else:
            status = "failed" if block.get("is_error") is True else "completed"
        yield (
            "tool.finished",
            call_id,
            {"gen_ai.tool.call.id": call_id, "vigil.tool.status": status},
        )


def _record_facts(record: _Record, counted: set[str]) -> Iterator[_Fact]:
    kind = record.get("type")
    message = record.get("message")
    if kind == "assistant" and isinstance(message, dict):
        yield from _assistant_facts(message, counted)
    elif kind == "user" and isinstance(message, dict):
        yield from _user_facts(record, message)
    elif kind == "system" and record.get("subtype") == "turn_duration":
        attrs = {
            "vigil.duration_ms": record.get("durationMs"),
            "vigil.pending_background": record.get("pendingBackgroundAgentCount"),
        }
        yield "turn.finished", None, attrs
    elif kind == "system" and record.get("subtype") == "compact_boundary":
        yield "context.compacted", None, {}


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        # A time with no zone is not Claude Code's, and would be read as this machine's.
        return None if parsed.utcoffset() is None else parsed.astimezone(UTC)
    except ValueError, OverflowError:
        return None


def _event(
    source: SourceFile,
    *,
    machine: str,
    name: str,
    record_key: str,
    at: datetime,
    version: str | None,
    origin: str,
    attrs: Mapping[str, object],
) -> Event:
    source_key = "" if name in _SHARED_NAMES else source.key
    return Event(
        id=event_id(machine, HARNESS, source_key, _utf8(record_key), name),
        name=name,
        observed_at=at,
        machine=machine,
        harness=HARNESS,
        harness_version=version,
        session=source.session,
        run=source.run,
        parent_run=source.parent_run,
        source=origin,
        attrs=clean_attrs(attrs),
    )


def _record_event(
    source: SourceFile,
    fact: _Fact,
    record: _Record,
    *,
    machine: str,
    start: int,
    at: datetime,
) -> Event:
    """The event for `fact`, found in the transcript `record` at byte `start`."""
    name, key, attrs = fact
    uuid = record.get("uuid")
    version = record.get("version")
    return _event(
        source,
        machine=machine,
        name=name,
        record_key=key or (uuid if isinstance(uuid, str) else f"@{start}"),
        at=at,
        version=_field(version) if isinstance(version, str) else None,
        origin="transcript",
        attrs=attrs,
    )


def parse_source(source: SourceFile, offset: int, *, machine: str) -> Parsed:
    """The events in the complete lines of `source` from byte `offset`.

    A main transcript read from 0 that is too short to say where it started (`_opening`) is left
    unread: no events and offset 0, so the next pass reads the same bytes again. A read from
    above 0 never emits `session.started`. A subagent's start comes with the read that holds its
    first record."""
    events: list[Event] = []
    drift: Counter[str] = Counter()
    counted: set[str] = set()
    last: datetime | None = None
    end = offset
    with source.path.open("rb") as handle:
        modified = datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, UTC)
        opening: tuple[int | None, str | None] | None = None
        agent_started = True
        if source.kind != "main":
            agent_started = offset > 0 and _held_record(handle, offset)
        elif offset == 0:
            opening = _opening(source, handle)
            if opening is None:
                return Parsed([], 0, drift)
        for start, line_end, record in _lines(handle, offset):
            end = line_end
            if record is None:
                drift["bad_line"] += 1
                continue
            kind = record.get("type")
            if not isinstance(kind, str) or kind not in _KNOWN_TYPES:
                name = _field(kind) if isinstance(kind, str) else "?"
                drift[f"unknown_record:{name}"] += 1
            at = _time(record.get("timestamp"))
            last = at or last
            facts: list[_Fact] = []
            if not agent_started:
                facts.append(_agent_fact(source))
                agent_started = True
            elif opening is not None and start == opening[0]:
                facts.append(_session_fact(opening[1]))
            if not _is_copy(source, record):
                facts += _record_facts(record, counted)
            events += [
                _record_event(
                    source,
                    fact,
                    record,
                    machine=machine,
                    start=start,
                    at=at or last or modified,
                )
                for fact in facts
            ]
    return Parsed(events, end, drift)


def finish_event(source: SourceFile, *, machine: str, at: datetime) -> Event:
    """`agent.finished`, for a source whose meta file says it finished."""
    return _event(
        source,
        machine=machine,
        name="agent.finished",
        record_key="finished",
        at=at,
        version=None,
        origin="meta",
        attrs={},
    )
