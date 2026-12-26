"""Claude Code's transcript and subagent files as content-free fleet events.

Every attribute goes through `clean_attrs`, and every other string an event carries has the shape
a hub takes: a file whose ids do not is skipped. Files are only ever opened for reading.

A forked session's file starts with copies of its source's records. A copied `assistant` record
says so (`requestSessionId`) and emits nothing. A copied `user` record is not marked, so the ids
of usage and tool events come from the message id or call id alone: the same call seen in two
files is one event. What remains: a copied tool result whose original file is gone is counted for
the fork, and copied `system` records emit `turn.finished` and `context.compacted` again under the
fork's key.

The ids of the other events come from the session and run, never from the project folder: a
transcript moves to another one when its session enters a worktree, and is then read again."""

import contextlib
import hashlib
import json
import os
import re
import zlib
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import IO, Any

from vigil.fleet.events import VERSION, Event, Ident, clean_attrs, event_id
from vigil.harness import CLAUDE_CODE as HARNESS
from vigil.harness import Parsed, Source, Touch, VersionRange
from vigil.harness.claude import touches

HEAD = 200
"""Lines of a main transcript searched for a `cwd`: it opens with state records that have none."""
VERIFIED = ("2.1.312", "2.1.325")
"""The oldest and newest Claude Code versions the fixtures cover (`tests/fixtures/transcripts/`).
The adapter runs on any version; outside this range it says so."""
OTHER = "other"
"""What drift is counted under when the name it has may not be sent."""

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
_SLUG_LEN = 40
_NOT_SLUG = re.compile(r"[^A-Za-z0-9]+")
_AGENT_FILES = (("agent-*.jsonl", "subagent"), ("workflows/wf_*/agent-*.jsonl", "workflow"))
_IDENT = Ident()
_TYPE_NAME = Ident(100)
"""A record type that drift may name: with its prefix it is still an identifier."""
_MARK_BYTES = 4096
"""How many bytes before the offset of a partly read file identify what was read."""
LOOK_BACK = (2**16, 2**19, 2**22)
"""How many bytes before the offset are searched for the call of a result, each when the one before
was not enough. In a sample of 20,000 calls, 9 of 10 were within 88 KB and all within 3.1 MB."""

type _Record = dict[str, Any]
type _Fact = tuple[str, str | None, Mapping[str, object]]
"""An event a record holds: its name, its record key (None for the record's own), and its
attributes before cleaning."""


def _utf8(text: str) -> str:
    """`text` with what UTF-8 cannot encode (a lone surrogate) replaced."""
    return text.encode(errors="replace").decode()


def _drift_name(value: object) -> str:
    """A record type as drift names it: as it is when it is a short identifier, else `OTHER`."""
    return value if isinstance(value, str) and _TYPE_NAME.accepts(value) else OTHER


def is_verified(version: str) -> bool:
    """True when `version` is in the `VERIFIED` range. One that is not `x.y.z` never is."""
    return VersionRange(*VERIFIED).holds(version)


def _missing_fields(record: _Record) -> Iterator[str]:
    """The fields this adapter reads that every such record of a verified version has, and that
    `record` lacks, as `<record>.<field>`."""
    kind = record.get("type")
    if kind == "system" and record.get("subtype") == "turn_duration":
        if record.get("durationMs") is None:
            yield "turn_duration.durationMs"
        return
    if kind not in ("user", "assistant"):
        return
    for name in ("timestamp", "version"):
        if record.get(name) is None:
            yield f"{kind}.{name}"
    message = record.get("message")
    if not isinstance(message, dict):
        yield f"{kind}.message"
        return
    if kind != "assistant":
        return
    # A reply of the API has an id, and what it used.
    replied = message.get("id") is not None and message.get("model") != "<synthetic>"
    if replied and not isinstance(message.get("usage"), dict):
        yield "assistant.usage"
    for block in _blocks(message, "tool_use"):
        if block.get("name") is None:
            yield "tool_use.name"


def _record_version(record: _Record) -> str | None:
    version = record.get("version")
    return version if isinstance(version, str) and VERSION.fullmatch(version) else None


def _id(value: object) -> str | None:
    """`value` when it can be an id in an event, else None."""
    return value if isinstance(value, str) and _IDENT.accepts(value) else None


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


def _agent_source(claude_home: Path, path: Path, session: str, run: str, kind: str) -> Source:
    meta = _meta(path)
    depth = meta.get("spawnDepth")
    return Source(
        key=_relative_key(claude_home, path),
        path=path,
        session=session,
        run=run,
        parent_run=_id(meta.get("parentAgentId")) or session,
        kind=kind,
        label=_text(meta.get("agentType")),
        model=_text(meta.get("model")),
        depth=depth if type(depth) is int and depth >= 0 else 1,
        finished=meta.get("finished") is True,
    )


def _main_source(claude_home: Path, path: Path, session: str) -> Source:
    return Source(
        key=_relative_key(claude_home, path),
        path=path,
        session=session,
        run=session,
        parent_run=None,
        kind="main",
        label=None,
        model=None,
        depth=0,
        finished=False,
    )


def source_of(claude_home: Path, path: Path, *, skip: Collection[str] = ()) -> Source | None:
    """The source that the file `path` is, as `discover` lists it, or None when it is none. Also
    None, with no look at the file, when it belongs to one of the sessions in `skip`. For a file
    that is known to have changed: it lists no folder."""
    try:
        project, *rest = path.relative_to(claude_home / "projects").parts
    except ValueError:
        return None
    if not rest or path.suffix != ".jsonl":
        return None
    session = path.stem if len(rest) == 1 else rest[0]
    if _id(session) is None or session in skip:
        return None
    if len(rest) == 1:
        return _main_source(claude_home, path, session) if path.is_file() else None
    if rest[1] != "subagents":
        return None
    inside = PurePosixPath(*rest[2:])
    kind = next((kind for pattern, kind in _AGENT_FILES if inside.full_match(pattern)), None)
    run = _id(path.stem.removeprefix("agent-"))
    if kind is None or run is None or not path.is_file():
        return None
    return _agent_source(claude_home, path, session, run, kind)


def discover_session(
    claude_home: Path, project_dir: Path, session: str, *, skip: Collection[str] = ()
) -> list[Source]:
    """The sources of one session in `project_dir`: its main transcript and its agents' files.
    The ids come from file names, and a file whose name is not one is skipped. An agent's file
    whose key (`Source.key`) is in `skip` is left out, untouched but for the listing."""
    if _id(session) is None:
        return []
    sources: list[Source] = []
    main = project_dir / f"{session}.jsonl"
    if main.is_file():
        sources.append(_main_source(claude_home, main, session))
    subagents = project_dir / session / "subagents"
    for pattern, kind in _AGENT_FILES:
        for path in sorted(subagents.glob(pattern)):
            if skip and _relative_key(claude_home, path) in skip:
                continue
            run = _id(path.stem.removeprefix("agent-"))
            if run is not None and path.is_file():
                sources.append(_agent_source(claude_home, path, session, run, kind))
    return sources


def discover(claude_home: Path) -> list[Source]:
    """Every source under `claude_home`, sorted by key."""
    sources: list[Source] = []
    for project in (claude_home / "projects").glob("*"):
        sessions = {path.stem for path in project.glob("*.jsonl")}
        sessions |= {path.parent.name for path in project.glob("*/subagents")}
        for session in sessions:
            sources += discover_session(claude_home, project, session)
    return sorted(sources, key=lambda source: source.key)


def tool_kind(name: str) -> str:
    """What a tool does, from its name."""
    return _KIND_OF_TOOL.get(name, "other")


def _digest(name: str) -> str:
    return hashlib.sha256(_utf8(name).encode()).hexdigest()[:8]


def _label(name: str | None) -> str | None:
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
    return f"custom-{_digest(name)}"


def _tool_name(name: str) -> str | None:
    """The label of a tool. An MCP tool's name holds its server's name, so it is sent as a hash.
    Claude Code's own names are identifiers, so any other name that is not one is text a model
    made up, and is never sent: it becomes `custom-<hash>`. None when there is no name."""
    stripped = name.strip()
    lowered = stripped.lower()
    if lowered.startswith("mcp__") or ("mcp__" in lowered and not _IDENT.accepts(name)):
        return "mcp__" + _digest(stripped)
    if not name:
        return None
    return name if _IDENT.accepts(name) else f"custom-{_digest(name)}"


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


def _is_copy(source: Source, record: _Record) -> bool:
    """True for an `assistant` record a fork copied from the session it was forked from."""
    requested = record.get("requestSessionId")
    return (
        record.get("type") == "assistant" and requested is not None and requested != source.session
    )


type _Opening = tuple[int | None, str | None, str]


def _continues(record: _Record, session: str) -> bool:
    """Whether `record` says that `session` was started by `/clear` in another one. Claude Code
    2.1.355 writes that near the top of the new session's transcript."""
    origins = record.get("sessions")
    return (
        record.get("type") == "derived-from"
        and record.get("sessionId") == session
        and isinstance(origins, list)
        and any(isinstance(origin, dict) and origin.get("via") == "clear" for origin in origins)
    )


def _opening(handle: IO[bytes], session: str) -> _Opening | None:
    """Where a main transcript's `session.started` is taken from, as the record's byte offset and
    `cwd`: the first record with one in the first `HEAD` lines, else the first record. Then the
    session's origin, from the records up to there. None when the file is still too short to tell.
    It depends on the file alone, not on how it is read."""
    first: int | None = None
    origin = "new"
    lines = 0
    for start, _, record in islice(_lines(handle, 0), HEAD):
        lines += 1
        if record is None:
            continue
        if _continues(record, session):
            origin = "resumed"
        if (cwd := _text(record.get("cwd"))) is not None:
            return start, cwd, origin
        if first is None:
            first = start
    # `first` is None when all `HEAD` lines are unreadable: that session never gets a start.
    return (first, None, origin) if lines == HEAD else None


def _held_record(handle: IO[bytes], offset: int) -> bool:
    """True when an earlier read, up to `offset`, held a record."""
    for start, _, record in _lines(handle, 0):
        if start >= offset:
            break
        if record is not None:
            return True
    return False


def _project(cwd: str | None, home: str | None) -> str | None:
    """The name of the folder a session runs in, or `~` for the home folder `home`, whose own
    name is the user's login. The two are compared as whole Windows paths: either separator, any
    case, and a trailing separator or none."""
    if cwd and home and PureWindowsPath(cwd) == PureWindowsPath(home):
        return "~"
    # Splits on both separators, so no Windows or UNC path is sent whole.
    return PureWindowsPath(cwd or "").name or None


def _session_fact(cwd: str | None, origin: str, home: str | None) -> _Fact:
    """`session.started`. Its record key is fixed, so its id does not depend on which record it
    was taken from."""
    attrs: dict[str, object] = {
        "vigil.project": _project(cwd, home),
        "vigil.session.origin": origin,
        "vigil.run.kind": "main",
    }
    return "session.started", "started", attrs


def _agent_fact(source: Source) -> _Fact:
    attrs: dict[str, object] = {
        "gen_ai.agent.name": _label(source.label),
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


def _assistant_facts(message: _Record, counted: set[str], drift: Counter[str]) -> Iterator[_Fact]:
    usage = message.get("usage")
    if isinstance(usage, dict) and message.get("model") != "<synthetic>":
        tokens = clean_attrs({attr: usage.get(key) for key, attr in _TOKEN_ATTRS.items()})
        message_id = _id(message.get("id"))
        if tokens and message_id is None:
            drift["bad_id"] += 1
        elif tokens and message_id is not None and message_id not in counted:
            counted.add(message_id)
            yield "usage.recorded", message_id, tokens
    for block in _blocks(message, "tool_use"):
        call_id = _id(block.get("id"))
        if call_id is None:
            drift["bad_id"] += 1
            continue
        name = _text(block.get("name")) or ""
        attrs = {
            "gen_ai.tool.name": _tool_name(name),
            "gen_ai.tool.call.id": call_id,
            "vigil.tool.kind": tool_kind(name),
        }
        yield "tool.started", call_id, attrs


def _user_facts(record: _Record, message: _Record, drift: Counter[str]) -> Iterator[_Fact]:
    for block in _blocks(message, "tool_result"):
        call_id = _id(block.get("tool_use_id"))
        if call_id is None:
            drift["bad_id"] += 1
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


def _record_facts(record: _Record, counted: set[str], drift: Counter[str]) -> Iterator[_Fact]:
    kind = record.get("type")
    message = record.get("message")
    if kind == "assistant" and isinstance(message, dict):
        yield from _assistant_facts(message, counted, drift)
    elif kind == "user" and isinstance(message, dict):
        yield from _user_facts(record, message, drift)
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
    source: Source,
    *,
    machine: str,
    name: str,
    record_key: str,
    at: datetime,
    version: str | None,
    origin: str,
    attrs: Mapping[str, object],
) -> Event:
    source_key = "" if name in _SHARED_NAMES else source.id_key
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
    source: Source,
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
    return _event(
        source,
        machine=machine,
        name=name,
        record_key=key or (uuid if isinstance(uuid, str) else f"@{start}"),
        at=at,
        version=_record_version(record),
        origin="transcript",
        attrs=attrs,
    )


def _mark(handle: IO[bytes], offset: int) -> int:
    start = max(0, offset - _MARK_BYTES)
    handle.seek(start)
    return zlib.crc32(handle.read(offset - start))


def read_mark(path: Path, offset: int) -> int:
    """A checksum of what ends at byte `offset` of `path`. It tells whether a file read up to there
    still holds what was read, or was replaced."""
    with path.open("rb") as handle:
        return _mark(handle, offset)


class _Touching:
    """Finds the touches in the records of one read. A call and its result are two records, often
    in two reads, as the collector reads twice a second. The call is then looked for in the file
    again, so that nothing has to hold a command from one read to the next."""

    def __init__(self, source: Source, since: datetime) -> None:
        self._source = source
        self._since = since
        self._calls: dict[str, touches.Call | None] = {}
        """The calls seen, by id: None for one that a fork copied."""
        self._results: dict[str, tuple[bool, object, object]] = {}
        """Of each call that ended, whether it failed, and its result in both forms."""

    def see(self, record: _Record, at: datetime) -> None:
        """Take what `record`, written at `at`, holds of a call or a result."""
        message = record.get("message")
        if at < self._since or not isinstance(message, dict):
            return  # a call is older than its result
        if record.get("type") == "assistant":
            self._calls.update(self._calls_in(record, message, at))
        elif record.get("type") == "user":
            blocks = list(_blocks(message, "tool_result"))
            denied = record.get("toolDenialKind") is not None
            # With more than one, nothing says which of them it is of.
            result = record.get("toolUseResult") if len(blocks) == 1 else None
            for block in blocks:
                if (call_id := _id(block.get("tool_use_id"))) is not None:
                    failed = denied or block.get("is_error") is True
                    self._results[call_id] = failed, block.get("content"), result

    def _calls_in(
        self, record: _Record, message: _Record, at: datetime
    ) -> Iterator[tuple[str, touches.Call | None]]:
        is_copy = _is_copy(self._source, record)
        for block in _blocks(message, "tool_use"):
            call_id, tool, given = _id(block.get("id")), block.get("name"), block.get("input")
            if call_id is None:
                continue
            if is_copy or not isinstance(tool, str) or not isinstance(given, dict):
                yield call_id, None
            else:
                yield call_id, touches.Call(call_id, tool, given, _text(record.get("cwd")), at)

    def _look_back(self, handle: IO[bytes], offset: int) -> None:
        """Find the calls that the results are of and that are before byte `offset`."""
        for size in LOOK_BACK if self._results.keys() - self._calls.keys() else ():
            wanted = [call_id.encode() for call_id in self._results.keys() - self._calls.keys()]
            position = max(0, offset - size)
            handle.seek(max(0, position - 1))
            if position:
                position += len(handle.readline()) - 1  # to the next line, if not at one
            while position < offset and (line := handle.readline()):
                position += len(line)
                if b"tool_use" not in line or not any(call_id in line for call_id in wanted):
                    continue
                try:
                    record = json.loads(line.decode(errors="replace"))
                except ValueError, RecursionError:
                    continue
                if not isinstance(record, dict) or record.get("type") != "assistant":
                    continue
                message, at = record.get("message"), _time(record.get("timestamp"))
                if isinstance(message, dict) and at is not None:
                    for call_id, call in self._calls_in(record, message, at):
                        if call_id in self._results:
                            self._calls[call_id] = call
            if offset <= size or not self._results.keys() - self._calls.keys():
                break

    def found(self, handle: IO[bytes], offset: int) -> list[Touch]:
        """The touches, once every record of a read that began at byte `offset` was seen."""
        self._look_back(handle, offset)
        found: list[Touch] = []
        for call_id, (failed, content, result) in self._results.items():
            call = self._calls.pop(call_id, None)
            if call is not None:
                uses = touches.when_done(call, failed=failed, content=content, result=result)
                found += self._made(call, uses)
        for call in self._calls.values():
            if call is not None:
                found += self._made(call, touches.while_running(call))
        return found

    def _made(self, call: touches.Call, uses: list[touches.Use]) -> Iterator[Touch]:
        if call.at < self._since:
            return
        for path, op, lines, ok in uses:
            first, last = lines or (None, None)
            # A path that cannot be one is text a model made up.
            with contextlib.suppress(ValueError):
                yield Touch(
                    ts=call.at,
                    harness=HARNESS,
                    session=self._source.session,
                    run=self._source.run,
                    call_id=call.id,
                    path=path,
                    op=op,
                    first_line=first,
                    last_line=last,
                    ok=ok,
                )


def parse_source(
    source: Source,
    offset: int,
    *,
    machine: str,
    home: str | None = None,
    limit: int | None = None,
    touches_since: datetime | None = None,
) -> Parsed:
    """The events in the complete lines of `source` from byte `offset`.

    With `limit`, the read stops before the line that would take it past that many bytes, and says
    so (`Parsed.more`): reading from the offset returned gives the rest. At least one line is read,
    and a read from 0 goes on to the line `session.started` is taken from.

    A main transcript read from 0 that is too short to say where it started (`_opening`) is left
    unread: no events and offset 0, so the next pass reads the same bytes again. A read from
    above 0 never emits `session.started`. A subagent's start comes with the read that holds its
    first record. `home` is the home folder, when known (`_project`). With `touches_since`, also the
    touches of the calls made since then."""
    events: list[Event] = []
    drift: Counter[str] = Counter()
    versioned: Counter[tuple[str | None, str]] = Counter()
    version: str | None = None  # of the last record that says one: state records say none
    counted: set[str] = set()
    touching = None if touches_since is None else _Touching(source, touches_since)
    last: datetime | None = None
    end = offset
    more = False
    mark = 0
    with source.path.open("rb") as handle:
        modified = datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, UTC)
        opening: _Opening | None = None
        agent_started = True
        if source.kind != "main":
            agent_started = offset > 0 and _held_record(handle, offset)
        elif offset == 0:
            opening = _opening(handle, source.session)
            if opening is None:
                return Parsed([], 0, drift)
        for start, line_end, record in _lines(handle, offset):
            if (
                limit is not None
                and end > offset
                and line_end - offset > limit
                and (opening is None or opening[0] is None or end > opening[0])
            ):
                more = True
                break
            end = line_end
            if record is None:
                drift["bad_line"] += 1
                versioned[version, "bad_line"] += 1
                continue
            version = _record_version(record) or version
            found: Counter[str] = Counter()
            kind = record.get("type")
            if not isinstance(kind, str) or kind not in _KNOWN_TYPES:
                found[f"unknown_record:{_drift_name(kind)}"] += 1
            at = _time(record.get("timestamp"))
            last = at or last
            facts: list[_Fact] = []
            if not agent_started:
                facts.append(_agent_fact(source))
                agent_started = True
            elif opening is not None and start == opening[0]:
                facts.append(_session_fact(*opening[1:], home))
            if not _is_copy(source, record):
                facts += _record_facts(record, counted, found)
                found.update(f"missing_field:{name}" for name in _missing_fields(record))
            drift.update(found)
            for name, count in found.items():
                versioned[version, name] += count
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
            if touching is not None:
                touching.see(record, at or last or modified)
        if more:
            mark = _mark(handle, end)
        found_touches = [] if touching is None else touching.found(handle, offset)
    # What came before the first record that says a version is taken to be of that one.
    first = next((key for key, _ in versioned if key is not None), None)
    for unnamed in [key for key in versioned if key[0] is None]:
        versioned[first, unnamed[1]] += versioned.pop(unnamed)
    return Parsed(events, end, drift, versioned, more, mark, found_touches)


def is_finished(source: Source) -> bool:
    """Whether the meta file of `source` says now that it finished. Claude Code 2.1.355 writes that
    file again, without "finished", when a finished agent is sent a message and runs on."""
    return _meta(source.path).get("finished") is True


def finish_event(source: Source, *, machine: str, at: datetime, offset: int) -> Event:
    """`agent.finished`, for a source whose meta file says it finished, read up to `offset`. An
    agent that runs again after it finished has a longer transcript when it finishes again, so
    each finish has an id of its own, and one that is read twice does not."""
    return _event(
        source,
        machine=machine,
        name="agent.finished",
        record_key=f"finished@{offset}",
        at=at,
        version=None,
        origin="meta",
        attrs={},
    )
