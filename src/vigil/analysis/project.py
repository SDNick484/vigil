"""The project report (spec §8.3): the sessions of a project in a time window side by side, with
totals, breakdowns and a daily series that count forked and copied history once.

Rows are whole sessions, taken from each session's summary. Everything else is built from the
cached detail lists (`load_report`) and counts only what falls inside the window `[since,
until]` (both ends included; no `until` means open-ended):

- An exchange, with its prompt, times, turns, tool calls and tokens, belongs to the moment its
  prompt was recorded; a turn or call before the first prompt (`exchange == 0`) to the session's
  `span.started_at`; a subagent to its first record (`started_at`); a compaction, interrupt or
  pull request link to its own record's time. An item with no time of its own falls back to the
  session's start.
- Rows are ordered by `(started_at, session_id)`; "earlier" means earlier in that order. An
  exchange whose prompt `uuid` was already seen in an earlier row (or earlier in the same row) is
  skipped whole. Within the exchanges that remain, a turn counts once by `message_id`, a tool call
  by `tool_use_id`, a subagent by `agent_id`, a compaction or interrupt by its `uuid` and a pull
  request by `(repository, number)`. Every item's key is marked seen whether or not it falls in
  the window (a copy carries the original's timestamps, so both fall on the same side). A key
  that is null never makes an item a duplicate.
- `compactions`, `interrupts` and `pull_requests` in `totals` are null when no listed session
  recorded any record of that kind (`seen: false`), as in a session report.
- Each daily entry is a UTC date; `sessions` counts the sessions that contributed anything
  counted that day.

Reported cost (`cost-state`) carries no time, so it is in the rows only, never in the totals.
"""

import re
import sqlite3
import statistics
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from vigil.analysis.cache import load_report
from vigil.analysis.records import FORMAT, iso
from vigil.analysis.report import TOKENS, TRANSCRIPT_UNREADABLE
from vigil.harness import CLAUDE_CODE
from vigil.index.queries import SessionRow, list_sessions

MAX_SESSIONS = 200
"""The most sessions a project report reads: the newest, by last activity."""
DEFAULT_SINCE = "14d"
"""Where the window starts when nothing is asked for."""

_RELATIVE = re.compile(r"([0-9]+)([dh])")
_MOST = 3650
_ALL_ROWS = 1_000_000_000


def parse_when(text: str, now: datetime) -> datetime:
    """A window end as the CLI takes it, in UTC: `<n>d` or `<n>h` (`1 <= n <= 3650`) is that long
    before `now`; an ISO 8601 date is its midnight UTC; an ISO 8601 time with no offset is UTC.
    Raises ValueError for anything else."""
    value = text.strip()
    match = _RELATIVE.fullmatch(value)
    if match is not None:
        count = int(match.group(1))
        if not 1 <= count <= _MOST:
            raise ValueError(f"{text!r}: the count must be from 1 to {_MOST}")
        unit = timedelta(days=1) if match.group(2) == "d" else timedelta(hours=1)
        return now - count * unit
    try:
        at = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(
            f"{text!r} is not a time: use 14d, 36h, or an ISO 8601 date or time"
        ) from None
    return _utc(at)


def _utc(at: datetime) -> datetime:
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)).astimezone(UTC)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return _utc(datetime.fromisoformat(value))
    except ValueError:
        return None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _section(report: dict[str, Any], key: str) -> dict[str, Any]:
    value = report.get(key)
    return value if isinstance(value, dict) else {}


def _sum(values: Iterable[int | None]) -> int | None:
    """The sum of the values that are known; None when none is."""
    known = [value for value in values if isinstance(value, int)]
    return sum(known) if known else None


def _count(names: Iterable[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in names:
        if isinstance(name, str):
            counts[name] = counts.get(name, 0) + 1
    return counts


def project_report(
    conn: sqlite3.Connection, project_key: str, since: datetime, until: datetime | None = None
) -> dict[str, Any] | None:
    """The report of the project `project_key` over `[since, until]` (see the module docstring),
    or None when the index holds no Claude Code session of that project. Reads the
    newest `MAX_SESSIONS` such sessions of the project, archived ones included, whose activity span
    overlaps the window; a session whose transcript cannot be read is listed in `omitted`."""
    found = conn.execute(
        "SELECT count(*), max(project_label) FROM sessions WHERE project_key = ? AND harness = ?",
        (project_key, CLAUDE_CODE),
    ).fetchone()
    if not found[0]:
        return None
    since = _utc(since)
    until = _utc(until) if until is not None else None
    rows = [
        row
        for row in list_sessions(
            conn,
            project_key=project_key,
            since=since,
            include_archived=True,
            collapse_chains=False,
            limit=_ALL_ROWS,
        )
        if row.harness == CLAUDE_CODE and _begins_by(row, until)
    ]
    truncated = len(rows) > MAX_SESSIONS
    rows = sorted(rows[:MAX_SESSIONS], key=_order)
    window = _Window(since, until)
    totals = _Totals(window)
    listed: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    earlier_turns: set[str] = set()
    for row in rows:
        try:
            report = load_report(conn, row)
        except OSError:
            omitted.append({"session_id": row.session_id, "reason": TRANSCRIPT_UNREADABLE})
            continue
        listed.append(_row(row, report, window, earlier_turns))
        earlier_turns.update(_ids(_dicts(report.get("turn_list")), "message_id"))
        totals.add(row.session_id, report)
    return {
        "format": FORMAT,
        "project_key": project_key,
        "project_label": found[1],
        "since": iso(since),
        "until": iso(until),
        "sessions": listed,
        "totals": totals.totals(),
        "by_day": totals.days(),
        "by_model": _by_model(totals.turns),
        "by_skill": _by_skill(totals.turns),
        "by_tool": _by_tool(totals.calls),
        "omitted": {"sessions": omitted, "truncated": truncated},
    }


def _begins_by(row: SessionRow, until: datetime | None) -> bool:
    """Whether the session's activity starts no later than `until` (with no known start, it is
    taken to; `list_sessions` has already checked the other end)."""
    start = _start(row)
    return until is None or start is None or start <= until


def _start(row: SessionRow) -> datetime | None:
    return row.started_at or row.last_activity_at


def _order(row: SessionRow) -> tuple[bool, datetime, str]:
    start = _start(row)
    return (start is None, start or datetime.min.replace(tzinfo=UTC), row.session_id)


def _ids(items: list[dict[str, Any]], key: str) -> set[str]:
    return {item[key] for item in items if isinstance(item.get(key), str)}


@dataclass(frozen=True)
class _Window:
    since: datetime
    until: datetime | None

    def holds(self, at: datetime | None) -> bool:
        return at is not None and self.since <= at and (self.until is None or at <= self.until)


@dataclass(frozen=True)
class _Placed:
    """Where a session's detail items fall: each exchange's time, and the session's start."""

    start: datetime | None
    exchanges: dict[Any, datetime | None]

    @classmethod
    def of(cls, report: dict[str, Any]) -> _Placed:
        start = _parse(_section(report, "span").get("started_at"))
        exchanges: dict[Any, datetime | None] = {0: start}
        for exchange in _dicts(report.get("exchange_list")):
            if isinstance(exchange.get("n"), int):
                exchanges[exchange["n"]] = _parse(exchange.get("at")) or start
        return cls(start, exchanges)

    def of_item(self, item: dict[str, Any]) -> datetime | None:
        """The time of a turn or call: that of its exchange."""
        exchange = item.get("exchange")
        return self.exchanges.get(exchange, self.start) if isinstance(exchange, int) else None

    def at(self, value: Any) -> datetime | None:
        return _parse(value) or self.start


def _row(
    row: SessionRow, report: dict[str, Any], window: _Window, earlier_turns: set[str]
) -> dict[str, Any]:
    """One session as it stands, from its summary, plus what of it falls in the window and how
    many of its turns an earlier row also holds."""
    placed = _Placed.of(report)
    span = _section(report, "span")
    time = {key: value for key, value in _section(report, "time").items() if key != "longest_idle"}
    prompts = _section(report, "prompts")
    turns = _section(report, "turns")
    tokens = _section(report, "tokens")
    tools = _section(report, "tools")
    subagents = _section(report, "subagents")
    by_model = turns.get("by_model")
    pulls = _section(report, "outcomes")
    reported = report.get("reported")
    turn_list = _dicts(report.get("turn_list"))
    return {
        "session_id": row.session_id,
        "chain_id": row.chain_id,
        "started_at": span.get("started_at"),
        "ended_at": span.get("ended_at"),
        "claude_versions": report.get("claude_versions"),
        "time": time,
        "prompts": {
            "total": prompts.get("total"),
            "from_author": prompts.get("from_author"),
            "by_source": prompts.get("by_source"),
            "slash_commands": prompts.get("slash_commands"),
        },
        "turns": {
            "total": turns.get("total"),
            "by_model": {
                model: entry.get("turns")
                for model, entry in (by_model.items() if isinstance(by_model, dict) else [])
                if isinstance(entry, dict)
            },
            "by_effort": turns.get("by_effort"),
        },
        "tokens": {"main": tokens.get("main"), "subagents": tokens.get("subagents")},
        "tools": {key: tools.get(key) for key in ("calls", "failed", "denied", "exact_repeats")},
        "subagents": {"count": subagents.get("count"), "by_model": subagents.get("by_model")},
        "skills": {
            name: entry.get("invocations")
            for name, entry in _section(report, "skills").items()
            if isinstance(entry, dict)
        },
        "compactions": _seen_count(report, "compactions"),
        "interrupts": _seen_count(report, "interrupts"),
        "pull_requests": (
            [pull.get("number") for pull in _dicts(pulls.get("pull_requests"))]
            if pulls.get("seen") is True
            else None
        ),
        "reported": (
            {"cost_usd": reported.get("cost_usd")} if isinstance(reported, dict) else None
        ),
        "exchanges_in_window": sum(
            window.holds(placed.exchanges.get(exchange.get("n")))
            for exchange in _dicts(report.get("exchange_list"))
        ),
        "turns_in_window": sum(window.holds(placed.of_item(turn)) for turn in turn_list),
        "shared_turns": sum(turn.get("message_id") in earlier_turns for turn in turn_list),
    }


def _seen_count(report: dict[str, Any], key: str) -> int | None:
    section = _section(report, key)
    count = section.get("count")
    return count if section.get("seen") is True and isinstance(count, int) else None


def _four(items: Iterable[dict[str, Any]]) -> dict[str, int]:
    listed = list(items)
    return {
        key: sum(item[key] for item in listed if isinstance(item.get(key), int)) for key in TOKENS
    }


def _main_tokens(turns: list[dict[str, Any]]) -> dict[str, Any]:
    main: dict[str, Any] = _four(turns)
    denominator = main["input"] + main["cache_write"] + main["cache_read"]
    main["cache_hit_share"] = main["cache_read"] / denominator if denominator else 0.0
    return main


@dataclass
class _Day:
    sessions: set[str] = field(default_factory=set)
    exchanges: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    agents: list[dict[str, Any]] = field(default_factory=list)
    pull_requests: int = 0


@dataclass
class _Totals:
    """What the window holds across the rows added so far, each item counted once."""

    window: _Window
    exchanges: list[dict[str, Any]] = field(default_factory=list)
    turns: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    agents: list[dict[str, Any]] = field(default_factory=list)
    interrupts: int = 0
    compactions: int = 0
    pull_requests: list[int] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)  # the sparse sections some row recorded
    by_day: dict[str, _Day] = field(default_factory=dict)
    _keys: dict[str, set[Any]] = field(default_factory=dict)

    def _first(self, kind: str, key: Any) -> bool:
        """Whether `key` is new for `kind` (marking it seen); a null key always is."""
        if key is None:
            return True
        keys = self._keys.setdefault(kind, set())
        if key in keys:
            return False
        keys.add(key)
        return True

    def _day(self, session_id: str, at: datetime) -> _Day:
        day = self.by_day.setdefault(at.date().isoformat(), _Day())
        day.sessions.add(session_id)
        return day

    def add(self, session_id: str, report: dict[str, Any]) -> None:
        placed = _Placed.of(report)
        for key in ("compactions", "interrupts", "outcomes"):
            if _section(report, key).get("seen") is True:
                self.seen.add(key)
        skipped: set[Any] = set()
        for exchange in _dicts(report.get("exchange_list")):
            if not self._first("exchange", exchange.get("uuid")):
                skipped.add(exchange.get("n"))
                continue
            at = placed.exchanges.get(exchange.get("n"))
            if self.window.holds(at):
                assert at is not None
                self.exchanges.append(exchange)
                self._day(session_id, at).exchanges.append(exchange)
        for kind, key, items, into in (
            ("turn", "message_id", report.get("turn_list"), "turns"),
            ("call", "tool_use_id", report.get("call_list"), "calls"),
        ):
            for item in _dicts(items):
                if item.get("exchange") in skipped or not self._first(kind, item.get(key)):
                    continue
                at = placed.of_item(item)
                if self.window.holds(at):
                    assert at is not None
                    getattr(self, into).append(item)
                    getattr(self._day(session_id, at), into).append(item)
        for agent in _dicts(report.get("agent_list")):
            at = placed.at(agent.get("started_at"))
            if self._first("agent", agent.get("agent_id")) and self.window.holds(at):
                assert at is not None
                self.agents.append(agent)
                self._day(session_id, at).agents.append(agent)
        for event in _dicts(report.get("event_list")):
            self._event(session_id, event, placed)

    def _event(self, session_id: str, event: dict[str, Any], placed: _Placed) -> None:
        kind = event.get("kind")
        if kind == "pull_request":
            key: Any = (event.get("repository"), event.get("number"))
            if None in key:
                key = None
        else:
            key = event.get("uuid")
        at = placed.at(event.get("at"))
        if not isinstance(kind, str) or not self._first(kind, key) or not self.window.holds(at):
            return
        assert at is not None
        if kind == "interrupt":
            self.interrupts += 1
        elif kind == "compaction":
            self.compactions += 1
        elif kind == "pull_request" and isinstance(event.get("number"), int):
            self.pull_requests.append(event["number"])
            self._day(session_id, at).pull_requests += 1

    def totals(self) -> dict[str, Any]:
        exchanges, turns, calls = self.exchanges, self.turns, self.calls
        idle = {"author": 0, "background": 0, "unknown": 0}
        for exchange in exchanges:
            kind, ms = exchange.get("idle_kind"), exchange.get("idle_after_ms")
            if kind in idle and isinstance(ms, int):
                idle[kind] += ms
        sources = {exchange.get("active_source") for exchange in exchanges}
        invoked = _count(call.get("skill") for call in calls)
        attributed = _count(turn.get("skill") for turn in turns)
        return {
            "exchanges": len(exchanges),
            "time": {
                "active_ms": _sum(exchange.get("active_ms") for exchange in exchanges),
                "model_ms": _sum(exchange.get("model_ms") for exchange in exchanges),
                "tool_ms": _sum(exchange.get("tool_ms") for exchange in exchanges),
                "idle_author_ms": idle["author"],
                "idle_background_ms": idle["background"],
                "idle_unknown_ms": idle["unknown"],
                "active_source": (
                    None if not sources else sources.pop() if len(sources) == 1 else "mixed"
                ),
                "thinking_ms": _sum(turn.get("thinking_ms") for turn in turns),
            },
            "prompts": {
                "total": len(exchanges),
                "from_author": sum(exchange.get("from_author") is True for exchange in exchanges),
                "by_source": _count(exchange.get("source") for exchange in exchanges),
                "slash_commands": _count(exchange.get("slash_command") for exchange in exchanges),
            },
            "turns": {
                "total": len(turns),
                "by_model": _count(turn.get("model") for turn in turns),
                "by_effort": _count(turn.get("effort") for turn in turns),
            },
            "tokens": {"main": _main_tokens(turns), "subagents": _four(self.agents)},
            "tools": {
                "calls": len(calls),
                "failed": sum(call.get("failed") is True for call in calls),
                "denied": sum(call.get("denied") is True for call in calls),
                "exact_repeats": sum(call.get("repeat_of") is not None for call in calls),
            },
            "subagents": {
                "count": len(self.agents),
                "by_model": _count(
                    model for agent in self.agents for model in agent.get("models") or []
                ),
            },
            "skills": {
                name: invoked.get(name, 0) for name in dict.fromkeys([*invoked, *attributed])
            },
            "compactions": self.compactions if "compactions" in self.seen else None,
            "interrupts": self.interrupts if "interrupts" in self.seen else None,
            "pull_requests": self.pull_requests if "outcomes" in self.seen else None,
        }

    def days(self) -> list[dict[str, Any]]:
        return [
            {
                "date": date,
                "sessions": len(day.sessions),
                "active_ms": _sum(exchange.get("active_ms") for exchange in day.exchanges),
                "prompts_from_author": sum(
                    exchange.get("from_author") is True for exchange in day.exchanges
                ),
                "turns": len(day.turns),
                "tokens": {"main": _four(day.turns), "subagents": _four(day.agents)},
                "tool_calls": len(day.calls),
                "tool_failures": sum(call.get("failed") is True for call in day.calls),
                "subagents": len(day.agents),
                "pull_requests": day.pull_requests,
            }
            for date, day in sorted(self.by_day.items())
        ]


def _by_model(turns: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Per model, as `turns.by_model` of a session report: turns and the four token counts."""
    by_model: dict[str, dict[str, int]] = {}
    for turn in turns:
        model = turn.get("model")
        if not isinstance(model, str):
            continue
        entry = by_model.setdefault(model, {"turns": 0, **dict.fromkeys(TOKENS, 0)})
        entry["turns"] += 1
        for key in TOKENS:
            entry[key] += turn[key] if isinstance(turn.get(key), int) else 0
    return by_model


def _by_skill(turns: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Per skill, as `tokens.by_skill` of a session report: the turns attributed to it and their
    output tokens."""
    by_skill: dict[str, dict[str, int]] = {}
    for turn in turns:
        skill = turn.get("skill")
        if isinstance(skill, str):
            entry = by_skill.setdefault(skill, {"turns": 0, "output": 0})
            entry["turns"] += 1
            entry["output"] += turn["output"] if isinstance(turn.get("output"), int) else 0
    return by_skill


def _stats(values: list[int], *names: str) -> dict[str, int | None]:
    functions: dict[str, Callable[[list[int]], int]] = {
        "total": sum,
        "p50": statistics.median_low,
        "max": max,
    }
    return {name: functions[name](values) if values else None for name in names}


def _by_tool(calls: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Per tool, as `tools.by_name` of a session report (`p50` is `median_low` there too)."""
    by_tool: dict[str, dict[str, Any]] = {}
    for tool in dict.fromkeys(call.get("tool") for call in calls):
        if not isinstance(tool, str):
            continue
        mine = [call for call in calls if call.get("tool") == tool]
        durations = [
            call["duration_ms"]
            for call in mine
            if isinstance(call.get("duration_ms"), int) and call.get("background") is not True
        ]
        sizes = [call["result_chars"] for call in mine if isinstance(call.get("result_chars"), int)]
        by_tool[tool] = {
            "calls": len(mine),
            "failed": sum(call.get("failed") is True for call in mine),
            "denied": sum(call.get("denied") is True for call in mine),
            "duration_ms": _stats(durations, "total", "p50", "max"),
            "result_chars": _stats(sizes, "total", "max"),
            "repeats_after_failure": sum(call.get("repeat_after_failure") is True for call in mine),
        }
    return by_tool
