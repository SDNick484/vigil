"""Antigravity CLI's transcripts as content-free fleet events.

Seen with `agy` 1.6.4: a transcript has one row for each step, numbered from 0 (`step_index`) and
appended when the step **ends**, while the row's `created_at`, in whole seconds, is when it
**started**. So nothing says when a step ended, and `_ended` works it out:

- The step after a response, or after a tool's result, starts when it ends, so that row's start is
  this one's end. Calls of one response may run side by side (not known): the end taken for one of
  them can then be too early, by its length at most.
- What a person typed, or a message of the system, can come hours later and says nothing of it. The
  step's own start is then taken, which is too early by the length of the step, and never too late.
- Of the last row, the end is the file's modification time. The collector reads a session that runs
  twice a second, so this is what most events of a running one get.

The ids are made from the step's number and not from a time, so a second read changes nothing.

A tool's result names neither the tool nor the call. The results of a response's calls are the
steps right after it, in the order of the calls (seen for 40 results, of up to four calls in one
response), so a call's id is made from the conversation and the number of the step that will hold
its result.

Every attribute goes through `clean_attrs`, and no text of a row is read here."""

import os
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime

from vigil.fleet.events import Event, clean_attrs, event_id
from vigil.harness import ANTIGRAVITY as HARNESS
from vigil.harness import Parsed, Source
from vigil.harness.records import (
    Record,
    agent_label,
    drift_name,
    held_record,
    identifier,
    mark_at,
    read_lines,
    tool_label,
    utc_time,
    utf8,
)

VERIFIED = ("1.6.4", "1.6.4")
"""The oldest and newest `agy` versions the fixtures cover (`tests/fixtures/antigravity/`). The
program updates itself, so being outside this range is common, and nothing is refused for it."""

RESPONSE = "PLANNER_RESPONSE"
"""A response of the model: what it used, and the tools it calls."""
RESULT = "GENERIC"
"""The result of a tool call."""
PROMPT = "USER_INPUT"
"""What a person typed."""
MESSAGE = "SYSTEM_MESSAGE"
"""What the program told the model: a subagent's task, or the end of a background command."""

_KNOWN_TYPES = frozenset({RESPONSE, RESULT, PROMPT, MESSAGE})
_TOOL_KINDS = {
    "read": ("read_file",),
    "edit": ("write_file", "edit_file"),
    "execute": ("run_command",),
    "agent": ("invoke_subagent",),
}
_KIND_OF_TOOL = {name: kind for kind, names in _TOOL_KINDS.items() for name in names}
_TOOL_STATUS = {
    "DONE": "completed",
    "ERROR": "failed",  # a call that a person or a rule denied has this one too
    "CANCELED": "cancelled",
}
_BACKGROUND = "RUNNING"
"""The status of a command that was sent to the background. Its row is never written again, so
nothing says when, or how, the command ended."""
_TOKEN_ATTRS = {
    # As with Claude Code, `input_tokens` leaves out what was read from the cache (the rows of a
    # headless run add up to its own total that way), so the attributes of both harnesses can be
    # added up and compared as they are: all input is the sum of the input and cache attributes.
    # Two differences remain. Antigravity does not say what it wrote to the cache, so there is no
    # `cache_write`, and it is not known whether `input_tokens` holds it. And the tokens of its
    # thinking are in `output_tokens`, as Claude Code's are.
    "input_tokens": "gen_ai.usage.input_tokens",
    "cache_read_tokens": "gen_ai.usage.cache_read.input_tokens",
    "output_tokens": "gen_ai.usage.output_tokens",
}
_ALWAYS = ("step_index", "status", "created_at")
_OF_RESPONSE = ("model", *_TOKEN_ATTRS)

type _Fact = tuple[str, str, datetime, str, Mapping[str, object]]
"""An event that a row holds: its name, record key, time, source, and attributes before cleaning."""


def tool_kind(name: str) -> str:
    """What a tool does, from its name."""
    return _KIND_OF_TOOL.get(name, "other")


def _step(row: Record) -> int | None:
    step = row.get("step_index")
    return step if type(step) is int and step >= 0 else None


def tool_calls(row: Record) -> list[Record]:
    """The calls in a response, in order. One that is no object keeps its place, as an empty one:
    the step of each call's result is counted from it."""
    calls = row.get("tool_calls")
    if not isinstance(calls, list):
        return []
    return [call if isinstance(call, dict) else {} for call in calls]


def _drift(row: Record) -> Iterator[str]:
    """What this adapter does not know in `row`, and the fields it reads that every such row of a
    verified version has and this one lacks."""
    kind = row.get("type")
    if not isinstance(kind, str) or kind not in _KNOWN_TYPES:
        yield f"unknown_record:{drift_name(kind)}"
        return
    for name in _ALWAYS + (_OF_RESPONSE if kind == RESPONSE else ()):
        if row.get(name) is None:
            yield f"missing_field:{kind}.{name}"
    if kind == RESPONSE and any(not isinstance(call.get("name"), str) for call in tool_calls(row)):
        yield "missing_field:tool_call.name"
    status = row.get("status")
    if kind == RESULT and status is not None and status not in (*_TOOL_STATUS, _BACKGROUND):
        yield f"unknown_record:{drift_name(f'{kind}.{status}')}"


def _ended(
    row: Record, start: datetime, after: Record | None, modified: datetime | None
) -> datetime:
    """About when the step of `row`, which began at `start`, ended. `after` is the row that follows,
    and `modified` is set when there is none: the time the file was last written."""
    if modified is not None:
        return max(start, modified)
    if after is not None and after.get("type") in (RESPONSE, RESULT):
        return max(start, utc_time(after.get("created_at")) or start)
    return start


def _start_fact(source: Source, at: datetime) -> _Fact:
    """The start of the run. Its record key is fixed: there is one."""
    if source.kind == "main":
        # No row names the folder the session runs in, so there is no `vigil.project`.
        attrs: dict[str, object] = {"vigil.session.origin": "new", "vigil.run.kind": "main"}
        return "session.started", "started", at, "transcript", attrs
    attrs = {
        "gen_ai.agent.name": agent_label(source.label),
        "vigil.agent.depth": source.depth,
        "vigil.run.kind": source.kind,
    }
    return "agent.started", "started", at, "meta", attrs


def _response_facts(
    source: Source, row: Record, key: str, end: datetime, drift: Counter[str]
) -> Iterator[_Fact]:
    tokens = clean_attrs({attr: row.get(field) for field, attr in _TOKEN_ATTRS.items()})
    if tokens:
        yield "usage.recorded", key, end, "transcript", tokens
    calls = tool_calls(row)
    if not calls:
        # The model has no more to do, so the turn is over. No row says so, and a subagent or a
        # background command that ends can still start another.
        model = {"gen_ai.response.model": row.get("model")}
        yield "turn.finished", key, end, "inferred", model
    step = _step(row)
    for number, call in enumerate(calls, 1):
        call_id = None if step is None else identifier(f"{source.run}:{step + number}")
        if call_id is None:
            drift["bad_id"] += 1
            continue
        name = call.get("name")
        name = name if isinstance(name, str) else ""
        attrs = {
            "gen_ai.tool.name": tool_label(name),
            "gen_ai.tool.call.id": call_id,
            "vigil.tool.kind": tool_kind(name),
        }
        yield "tool.started", call_id, end, "transcript", attrs


def _result_facts(
    source: Source, row: Record, end: datetime, drift: Counter[str]
) -> Iterator[_Fact]:
    status = _TOOL_STATUS.get(str(row.get("status")))
    if status is None:
        return
    step = _step(row)
    call_id = None if step is None else identifier(f"{source.run}:{step}")
    if call_id is None:
        drift["bad_id"] += 1
        return
    attrs = {"gen_ai.tool.call.id": call_id, "vigil.tool.status": status}
    yield "tool.finished", call_id, end, "transcript", attrs


def _event(source: Source, fact: _Fact, machine: str) -> Event:
    name, key, at, origin, attrs = fact
    return Event(
        id=event_id(machine, HARNESS, source.id_key, utf8(key), name),
        name=name,
        observed_at=at,
        machine=machine,
        harness=HARNESS,
        # No row says which version wrote it, and the installed one may be newer.
        harness_version=None,
        session=source.session,
        run=source.run,
        parent_run=source.parent_run,
        source=origin,
        attrs=clean_attrs(attrs),
    )


type _Line = tuple[int, int, Record | None]


def _with_next(found: Iterator[_Line]) -> Iterator[tuple[_Line, _Line | None]]:
    """Each line with the one after it, None for the last."""
    current = next(found, None)
    while current is not None:
        after = next(found, None)
        yield current, after
        current = after


def parse_source(source: Source, offset: int, *, machine: str, limit: int | None = None) -> Parsed:
    """The events in the complete lines of `source` from byte `offset`.

    With `limit`, the read stops before the line that would take it past that many bytes, and says
    so (`Parsed.more`): reading from the offset returned gives the rest. At least one line is read.
    The start of the run comes with the read that holds its first row."""
    events: list[Event] = []
    drift: Counter[str] = Counter()
    last: datetime | None = None
    end = offset
    more = False
    mark = 0
    with source.path.open("rb") as handle:
        modified = datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, UTC)
        started = offset > 0 and held_record(handle, offset)
        for (start, line_end, row), after in _with_next(read_lines(handle, offset)):
            if limit is not None and start > offset and line_end - offset > limit:
                more = True
                break
            end = line_end
            if row is None:
                drift["bad_line"] += 1
                continue
            drift.update(_drift(row))
            began = utc_time(row.get("created_at")) or last or modified
            last = began
            facts: list[_Fact] = []
            if not started:
                facts.append(_start_fact(source, began))
                started = True
            ended = _ended(
                row, began, None if after is None else after[2], modified if after is None else None
            )
            step = _step(row)
            if row.get("type") == RESPONSE:
                key = f"@{start}" if step is None else str(step)
                facts += _response_facts(source, row, key, ended, drift)
            elif row.get("type") == RESULT:
                facts += _result_facts(source, row, ended, drift)
            events += [_event(source, fact, machine) for fact in facts]
        if more:
            mark = mark_at(handle, end)
    versioned: Counter[tuple[str | None, str]] = Counter(
        {(None, name): count for name, count in drift.items()}
    )
    return Parsed(events, end, drift, versioned, more, mark)
