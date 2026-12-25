"""The main-chain pass: turns, prompts, exchanges, tool calls, their times and tokens.

The definitions are spec §6.1 (`docs/superpowers/specs/2026-11-28-vigil-analysis-design.md`); the
fields read are those §14 lists. Only *main* records are read here: those whose `isSidechain` is
not true, in the session's own file. Every field is type-checked before use, so a record with a
field of the wrong type costs that field (or that record), never the pass.

- A **turn** is one API response, exactly as `vigil.review.numbers` counts them: `assistant`
  records with a `message.usage` object, grouped by `message.id` (a record without an id is a turn
  of its own), ordered by first appearance, the latest usage winning. A turn's other fields
  (`model`, `requestedModel`, `effort`, `thinkingDurationMs`, `stop_reason`, `attribution*`) take
  the latest value any of its records carries; `line` and `at` are those of its first record with
  a usage.
- A **prompt** is a `user` record that is not `isMeta`, whose content is text (not tool results,
  not the output of a local command), that is not an interrupt marker (text starting
  `[Request interrupted by user`) and not a compaction summary (`isCompactSummary`). Each prompt
  starts an **exchange**, which runs to the next prompt. Turns and tool calls before the first
  prompt belong to exchange 0, which is not listed.
- A **tool call** is a `tool_use` block; its result is the first `tool_result` block with the same
  id in a later `user` record. The result record's `toolUseResult`, `permissionDecision` and
  `toolDenialKind` describe it. A denied call (decision other than `accept`, or a
  `toolDenialKind`) is never also failed; `failed` is None when the result has no boolean
  `is_error` and the call was not denied.
- **Exact repeats** compare the SHA-256 of the canonical JSON of the tool's `input`, per tool
  name; the digests exist only during the pass.
- An exchange's `active_ms` is the sum of its `turn_duration` records' `durationMs` (`recorded`),
  else the time from its prompt to its last `assistant` or tool-result record (`derived`). Its
  activity ends at its last `turn_duration` record when it has one, else at that last record.
  `tool_ms` is the length of the union of its foreground calls' `[at, at + duration_ms]`;
  `model_ms` is `active_ms - tool_ms`, never below zero. `idle_after_ms` runs from the end of the
  activity to the next prompt, never below zero.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from vigil.analysis.records import (
    Rec,
    Source,
    clean_id,
    clean_name,
    integer,
    ms_between,
    read_records,
    when,
)
from vigil.harness.claude.transcript import COMMAND_NAME, COMMAND_OUTPUT, prompt_text
from vigil.review.numbers import result_size, token_count

INTERRUPT_MARKER = "[Request interrupted by user"
AGENT_TOOLS = frozenset({"Agent", "Task"})


@dataclass
class Turn:
    n: int
    line: int
    at: datetime | None
    message_id: str | None
    model: str
    requested_model: str | None
    effort: str | None
    input: int
    output: int
    cache_write: int
    cache_read: int
    thinking_ms: int | None
    stop_reason: str | None
    tool_calls: int
    skill: str | None
    mcp_server: str | None
    plugin: str | None
    exchange: int


@dataclass
class Call:
    n: int
    line: int
    result_line: int | None
    tool_use_id: str | None
    tool: str
    at: datetime | None
    duration_ms: int | None
    result_chars: int | None
    failed: bool | None
    denied: bool
    denial_kind: str | None
    denial_category: str | None
    decision: tuple[str, str, str] | None  # decision, source, reasonType
    background: bool
    interrupted: bool
    timed_out: bool
    repeat_after_failure: bool
    repeat_of: int | None
    turn: int
    exchange: int
    agent_id: str | None  # toolUseResult.agentId of an Agent/Task call
    skill: str | None = None  # input.skill of a Skill call, the only part of an input kept


@dataclass
class Exchange:
    n: int
    line: int
    uuid: str | None
    at: datetime | None
    source: str
    origin: str
    from_author: bool
    slash_command: str | None
    turns: int
    tool_calls: int
    tool_failures: int
    input: int
    output: int
    cache_write: int
    cache_read: int
    active_ms: int | None
    active_source: Literal["recorded", "derived"]
    model_ms: int | None
    tool_ms: int | None
    idle_after_ms: int | None
    idle_kind: Literal["author", "background", "unknown"] | None


@dataclass
class MainChain:
    records: list[Rec]
    source: Source
    session_id: str
    versions: list[str]
    started_at: datetime | None
    ended_at: datetime | None
    turns: list[Turn]
    calls: list[Call]
    exchanges: list[Exchange]


def analyze_session(path: Path) -> dict[str, Any]:
    """The report of the session whose transcript is `path` (spec §6.2): its summary and detail
    keys (`vigil.analysis.report`). Reads the transcript and its `subagents` folder, read-only.
    Raises OSError when the transcript cannot be read."""
    # Imported here: both modules build on this one.
    from vigil.analysis.report import assemble
    from vigil.analysis.subagents import read_subagents

    main = read_main(path)
    agents, unmatched = read_subagents(path, main)
    return assemble(main, agents, unmatched)


def read_main(path: Path) -> MainChain:
    """Read the transcript at `path` (read-only) and return its main chain. Raises OSError when
    the file cannot be read."""
    records, source = read_records(path)
    main = [rec for rec in records if rec.data.get("isSidechain") is not True]
    reader = Reader()
    for rec in main:
        reader.feed(rec)
    return reader.finish(main, source, path.stem)


@dataclass
class _Activity:
    """What the pass tracks for each exchange while reading."""

    durations: list[int] = field(default_factory=list)
    duration_at: datetime | None = None  # the last turn_duration record's time
    pending: bool = False  # the last turn_duration record had background agents pending
    last_at: datetime | None = None  # the last assistant or tool-result record's time


class Reader:
    def __init__(self) -> None:
        self.session_id: str | None = None
        self.versions: dict[str, None] = {}
        self.first: datetime | None = None
        self.last: datetime | None = None
        self.turns: dict[str, Turn] = {}  # turn key (message id or "#<line>") -> turn
        self.calls: list[Call] = []
        self.call_turn: dict[int, str] = {}  # call n -> turn key of its record
        self.by_tool_use_id: dict[str, Call] = {}
        self.inputs: dict[tuple[str, str], int] = {}  # (tool, input digest) -> first call n
        self.exchanges: list[Exchange] = []
        self.activity: dict[int, _Activity] = {0: _Activity()}

    @property
    def current(self) -> int:
        return len(self.exchanges)

    def feed(self, rec: Rec) -> None:
        data = rec.data
        at = when(data.get("timestamp"))
        if at is not None:
            self.first = at if self.first is None or at < self.first else self.first
            self.last = at if self.last is None or at > self.last else self.last
        if self.session_id is None:
            self.session_id = clean_id(data.get("sessionId"))
        version = clean_id(data.get("version"))
        if version is not None:
            self.versions[version] = None
        kind = data.get("type")
        if kind == "assistant":
            self._assistant(rec, at)
        elif kind == "user":
            self._user(rec, at)
        elif kind == "system" and data.get("subtype") == "turn_duration":
            self._turn_duration(data, at)

    def _touch(self, at: datetime | None) -> None:
        if at is not None:
            self.activity[self.current].last_at = at

    def _assistant(self, rec: Rec, at: datetime | None) -> None:
        data = rec.data
        message = data.get("message")
        if not isinstance(message, dict):
            return
        self._touch(at)
        message_id = message.get("id")
        key = message_id if isinstance(message_id, str) else f"#{rec.line}"
        usage = message.get("usage")
        if isinstance(usage, dict):
            self._turn(rec, at, key, message, usage)
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    self._call(rec, at, key, block)

    def _turn(
        self,
        rec: Rec,
        at: datetime | None,
        key: str,
        message: dict[str, Any],
        usage: dict[str, Any],
    ) -> None:
        turn = self.turns.get(key)
        if turn is None:
            turn = Turn(
                n=len(self.turns) + 1,
                line=rec.line,
                at=at,
                message_id=clean_id(message.get("id")),
                model="unknown",
                requested_model=None,
                effort=None,
                input=0,
                output=0,
                cache_write=0,
                cache_read=0,
                thinking_ms=None,
                stop_reason=None,
                tool_calls=0,
                skill=None,
                mcp_server=None,
                plugin=None,
                exchange=self.current,
            )
            self.turns[key] = turn
        turn.input = token_count(usage, "input_tokens")
        turn.output = token_count(usage, "output_tokens")
        turn.cache_write = token_count(usage, "cache_creation_input_tokens")
        turn.cache_read = token_count(usage, "cache_read_input_tokens")
        data = rec.data
        if isinstance(message.get("model"), str):
            turn.model = clean_name(message["model"])
        turn.requested_model = clean_id(data.get("requestedModel")) or turn.requested_model
        turn.effort = clean_id(data.get("effort")) or turn.effort
        thinking = integer(data.get("thinkingDurationMs"))
        turn.thinking_ms = thinking if thinking is not None else turn.thinking_ms
        turn.stop_reason = clean_id(message.get("stop_reason")) or turn.stop_reason
        turn.skill = clean_id(data.get("attributionSkill")) or turn.skill
        turn.mcp_server = clean_id(data.get("attributionMcpServer")) or turn.mcp_server
        turn.plugin = clean_id(data.get("attributionPlugin")) or turn.plugin

    def _call(self, rec: Rec, at: datetime | None, key: str, block: dict[str, Any]) -> None:
        tool = clean_name(block.get("name"))
        call = Call(
            n=len(self.calls) + 1,
            line=rec.line,
            result_line=None,
            tool_use_id=clean_id(block.get("id")),
            tool=tool,
            at=at,
            duration_ms=None,
            result_chars=None,
            failed=None,
            denied=False,
            denial_kind=None,
            denial_category=None,
            decision=None,
            background=False,
            interrupted=False,
            timed_out=False,
            repeat_after_failure=False,
            repeat_of=None,
            turn=0,
            exchange=self.current,
            agent_id=None,
        )
        self.calls.append(call)
        self.call_turn[call.n] = key
        raw_id = block.get("id")
        if isinstance(raw_id, str) and raw_id not in self.by_tool_use_id:
            self.by_tool_use_id[raw_id] = call
        tool_input = block.get("input")
        if block.get("name") == "Skill" and isinstance(tool_input, dict):
            call.skill = clean_name(tool_input.get("skill"))
        if "input" in block:
            canonical = json.dumps(block["input"], sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(canonical.encode("utf-8", errors="replace")).hexdigest()
            call.repeat_of = self.inputs.get((tool, digest))
            if call.repeat_of is None:
                self.inputs[tool, digest] = call.n

    def _user(self, rec: Rec, at: datetime | None) -> None:
        data = rec.data
        message = data.get("message")
        if not isinstance(message, dict):
            return
        content = message.get("content")
        if isinstance(content, list):
            results = [
                block
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool_result"
            ]
            if results:
                self._touch(at)
                for block in results:
                    self._result(rec, at, block)
                return
        if data.get("isMeta") is True or data.get("isCompactSummary") is True:
            return
        text = prompt_text(content)
        if text is None or COMMAND_OUTPUT.match(text):
            return
        if text.lstrip().startswith(INTERRUPT_MARKER):
            return
        self._prompt(rec, at, text)

    def _result(self, rec: Rec, at: datetime | None, block: dict[str, Any]) -> None:
        raw_id = block.get("tool_use_id")
        call = self.by_tool_use_id.get(raw_id) if isinstance(raw_id, str) else None
        if call is None or call.result_line is not None:
            return
        data = rec.data
        call.result_line = rec.line
        call.duration_ms = ms_between(call.at, at)
        call.result_chars = result_size(block.get("content"))
        rejected = False
        decision = data.get("permissionDecision")
        if isinstance(decision, dict) and isinstance(decision.get("decision"), str):
            call.decision = (
                clean_name(decision["decision"]),
                clean_name(decision.get("source")),
                clean_name(decision.get("reasonType")),
            )
            call.denial_category = clean_id(decision.get("classifierCategory"))
            rejected = decision["decision"] != "accept"
        call.denial_kind = clean_id(data.get("toolDenialKind"))
        call.denied = rejected or call.denial_kind is not None
        is_error = block.get("is_error")
        if call.denied:
            call.failed = False
        elif isinstance(is_error, bool):
            call.failed = is_error
        outcome = data.get("toolUseResult")
        if isinstance(outcome, dict):
            call.background = (
                isinstance(outcome.get("backgroundTaskId"), str) or outcome.get("isAsync") is True
            )
            call.interrupted = outcome.get("interrupted") is True
            timeout = outcome.get("timedOutAfterMs")
            call.timed_out = isinstance(timeout, int | float) and not isinstance(timeout, bool)
            if call.tool in AGENT_TOOLS:
                call.agent_id = clean_id(outcome.get("agentId"))

    def _prompt(self, rec: Rec, at: datetime | None, text: str) -> None:
        data = rec.data
        source = clean_name(data.get("promptSource"))
        origin = data.get("turnOrigin")
        if not isinstance(origin, str):
            kind = data.get("origin")
            origin = kind.get("kind") if isinstance(kind, dict) else None
        command = COMMAND_NAME.search(text)
        self.exchanges.append(
            Exchange(
                n=len(self.exchanges) + 1,
                line=rec.line,
                uuid=clean_id(data.get("uuid")),
                at=at,
                source=source,
                origin=clean_name(origin),
                from_author=source != "system",
                slash_command=clean_id(command.group(1)) if command else None,
                turns=0,
                tool_calls=0,
                tool_failures=0,
                input=0,
                output=0,
                cache_write=0,
                cache_read=0,
                active_ms=None,
                active_source="derived",
                model_ms=None,
                tool_ms=None,
                idle_after_ms=None,
                idle_kind=None,
            )
        )
        self.activity[self.current] = _Activity()

    def _turn_duration(self, data: dict[str, Any], at: datetime | None) -> None:
        duration = integer(data.get("durationMs"))
        if self.current == 0 or duration is None:
            return
        activity = self.activity[self.current]
        activity.durations.append(duration)
        activity.duration_at = at or activity.duration_at
        pending = integer(data.get("pendingBackgroundAgentCount"))
        activity.pending = pending is not None and pending > 0

    def finish(self, records: list[Rec], source: Source, stem: str) -> MainChain:
        turns = list(self.turns.values())
        for call in self.calls:
            turn = self.turns.get(self.call_turn[call.n])
            if turn is not None:
                call.turn = turn.n
                turn.tool_calls += 1
        previous: dict[tuple[int, str], Call] = {}
        for call in self.calls:
            before = previous.get((call.exchange, call.tool))
            call.repeat_after_failure = before is not None and before.failed is True
            previous[call.exchange, call.tool] = call
        ends = [self._settle(exchange, turns) for exchange in self.exchanges]
        for exchange, end, following in zip(self.exchanges, ends, self.exchanges[1:], strict=False):
            gap = ms_between(end, following.at)
            exchange.idle_after_ms = max(gap, 0) if gap is not None else None
            if exchange.idle_after_ms is None:
                exchange.idle_kind = "unknown"
            elif not following.from_author or self.activity[exchange.n].pending:
                exchange.idle_kind = "background"
            else:
                exchange.idle_kind = "author"
        return MainChain(
            records=records,
            source=source,
            session_id=self.session_id or clean_name(stem),
            versions=list(self.versions),
            started_at=self.first,
            ended_at=self.last,
            turns=turns,
            calls=self.calls,
            exchanges=self.exchanges,
        )

    def _settle(self, exchange: Exchange, turns: list[Turn]) -> datetime | None:
        """Fill in `exchange`'s counts and times; return when its activity ended."""
        mine = [turn for turn in turns if turn.exchange == exchange.n]
        exchange.turns = len(mine)
        exchange.input = sum(turn.input for turn in mine)
        exchange.output = sum(turn.output for turn in mine)
        exchange.cache_write = sum(turn.cache_write for turn in mine)
        exchange.cache_read = sum(turn.cache_read for turn in mine)
        calls = [call for call in self.calls if call.exchange == exchange.n]
        exchange.tool_calls = len(calls)
        exchange.tool_failures = sum(call.failed is True for call in calls)
        tool_ms = exchange.tool_ms = _union_ms(calls)
        activity = self.activity[exchange.n]
        if activity.durations:
            exchange.active_ms = sum(activity.durations)
            exchange.active_source = "recorded"
            end = activity.duration_at or activity.last_at or exchange.at
        else:
            span = ms_between(exchange.at, activity.last_at)
            exchange.active_ms = max(span, 0) if span is not None else None
            exchange.active_source = "derived"
            end = activity.last_at or exchange.at
        if exchange.active_ms is not None:
            exchange.model_ms = max(exchange.active_ms - tool_ms, 0)
        return end


def _union_ms(calls: list[Call]) -> int:
    """The length, in ms, of the union of the foreground calls' `[at, at + duration_ms]`."""
    spans = sorted(
        (call.at, call.at + timedelta(milliseconds=call.duration_ms))
        for call in calls
        if call.at is not None
        and call.duration_ms is not None
        and call.duration_ms >= 0
        and not call.background
    )
    total = timedelta()
    start: datetime | None = None
    end: datetime | None = None
    for a, b in spans:
        if start is None or end is None or a > end:
            if start is not None and end is not None:
                total += end - start
            start, end = a, b
        else:
            end = max(end, b)
    if start is not None and end is not None:
        total += end - start
    return total // timedelta(milliseconds=1)
