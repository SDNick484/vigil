"""Assembling a session report (spec §6.2) from the main chain, its subagents and the sparse
sections, and checking that it holds nothing but the five string kinds of spec §7.

The report is one JSON-able dict that shares no object between its parts: the summary keys, always
present and capped so they load into a conversation whole, and the complete detail lists
(`DETAIL_KEYS`), which `summary_of` leaves out.
Caps: `TOP` for "the ten longest/slowest/largest" lists, `LISTED` for "the first twenty" lists,
`AGENTS` for the subagents listed in the summary (the ones with the most tokens, in start order).

`p50` is the median by `statistics.median_low`: the lower of the two middle values for an even
count, so it is always a duration that was actually measured.
"""

import copy
import re
import statistics
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from vigil.analysis.records import FORMAT, PR_URL, clean_id, clean_name, iso, ms_between
from vigil.analysis.session import Call, Exchange, MainChain, Turn
from vigil.analysis.sparse import (
    Event,
    compactions,
    errors,
    hooks,
    interrupts,
    outcomes,
    permissions,
    reported,
)

DETAIL_KEYS = ("exchange_list", "turn_list", "call_list", "agent_list", "event_list")
TOP = 10
LISTED = 20
AGENTS = 50

TOKENS = ("input", "output", "cache_write", "cache_read")


def assemble(main: MainChain, agents: list[dict[str, Any]], unmatched: int) -> dict[str, Any]:
    """The report for a main chain and its subagents (`read_subagents`)."""
    interrupt_section, interrupt_events = interrupts(main)
    compaction_section, compaction_events = compactions(main)
    outcome_section, outcome_events = outcomes(main)
    permission_section = permissions(main)
    if permission_section["seen"]:
        permission_section["denials"] = permission_section["denials"][:LISTED]
    if interrupt_section["seen"]:
        interrupt_section["lines"] = interrupt_section["lines"][:LISTED]
    if compaction_section["seen"]:
        compaction_section["entries"] = compaction_section["entries"][:LISTED]
    exchange_list = [_exchange(exchange) for exchange in main.exchanges]
    events = sorted([*interrupt_events, *compaction_events, *outcome_events], key=lambda e: e.line)
    return {
        "format": FORMAT,
        "session_id": main.session_id,
        "claude_versions": main.versions,
        "source": {
            "lines": main.source.lines,
            "bytes": main.source.bytes,
            "subagent_files": len(agents),
            "skipped_lines": main.source.skipped_lines,
            "partial_last_line": main.source.partial_last_line,
        },
        "span": {
            "started_at": iso(main.started_at),
            "ended_at": iso(main.ended_at),
            "wall_ms": ms_between(main.started_at, main.ended_at),
        },
        "time": _time(main),
        "prompts": _prompts(main.exchanges),
        "turns": _turns(main.turns),
        "tokens": _tokens(main.turns, agents),
        "tools": _tools(main.calls),
        "mcp": _mcp(main.calls),
        "skills": _skills(main),
        "subagents": _subagents(agents, unmatched),
        "hooks": hooks(main),
        "permissions": permission_section,
        "interrupts": interrupt_section,
        "errors": errors(main),
        "compactions": compaction_section,
        "outcomes": outcome_section,
        "reported": reported(main),
        "exchanges": {
            "total": len(exchange_list),
            "longest": _top(
                [dict(e) for e in exchange_list if e["active_ms"] is not None],
                key=lambda e: e["active_ms"],
            ),
        },
        "exchange_list": exchange_list,
        "turn_list": [_turn(turn) for turn in main.turns],
        "call_list": [_call(call) for call in main.calls],
        "agent_list": agents,
        "event_list": [_event(event) for event in events],
    }


def summary_of(report: dict[str, Any]) -> dict[str, Any]:
    """`report` without its detail lists (`DETAIL_KEYS`)."""
    return {key: value for key, value in report.items() if key not in DETAIL_KEYS}


def _top(items: list[dict[str, Any]], key: Callable[[dict[str, Any]], int]) -> list[dict[str, Any]]:
    """The `TOP` items with the largest `key`, largest first (earlier first on a tie)."""
    return sorted(items, key=lambda item: -key(item))[:TOP]


def _sum(values: Iterable[int | None]) -> int | None:
    """The sum of the values that are known; None when none is."""
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _count(names: Iterable[str | None]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in names:
        if name is not None:
            counts[name] = counts.get(name, 0) + 1
    return counts


def _time(main: MainChain) -> dict[str, Any]:
    exchanges = main.exchanges
    sources = {exchange.active_source for exchange in exchanges}
    idle: dict[str, int] = {"author": 0, "background": 0, "unknown": 0}
    longest: list[dict[str, Any]] = []
    for exchange, following in zip(exchanges, exchanges[1:], strict=False):
        if exchange.idle_after_ms is None or exchange.idle_kind is None:
            continue
        idle[exchange.idle_kind] += exchange.idle_after_ms
        longest.append(
            {
                "after_exchange": exchange.n,
                "ms": exchange.idle_after_ms,
                "kind": exchange.idle_kind,
                "line": following.line,
            }
        )
    return {
        "active_ms": _sum(exchange.active_ms for exchange in exchanges),
        "model_ms": _sum(exchange.model_ms for exchange in exchanges),
        "tool_ms": _sum(exchange.tool_ms for exchange in exchanges),
        "idle_author_ms": idle["author"],
        "idle_background_ms": idle["background"],
        "idle_unknown_ms": idle["unknown"],
        "active_source": (None if not sources else sources.pop() if len(sources) == 1 else "mixed"),
        "thinking_ms": _sum(turn.thinking_ms for turn in main.turns),
        "longest_idle": _top(longest, key=lambda entry: entry["ms"]),
    }


def _prompts(exchanges: list[Exchange]) -> dict[str, Any]:
    return {
        "total": len(exchanges),
        "from_author": sum(exchange.from_author for exchange in exchanges),
        "by_source": _count(exchange.source for exchange in exchanges),
        "by_origin": _count(exchange.origin for exchange in exchanges),
        "slash_commands": _count(exchange.slash_command for exchange in exchanges),
    }


def _turns(turns: list[Turn]) -> dict[str, Any]:
    by_model: dict[str, dict[str, int]] = {}
    for turn in turns:
        entry = by_model.setdefault(turn.model, {"turns": 0, **dict.fromkeys(TOKENS, 0)})
        entry["turns"] += 1
        for key in TOKENS:
            entry[key] += getattr(turn, key)
    return {
        "total": len(turns),
        "by_model": by_model,
        "by_effort": _count(turn.effort for turn in turns),
        "model_changes": sum(
            turn.model != before.model for before, turn in zip(turns, turns[1:], strict=False)
        ),
        "requested_model_mismatch": sum(
            turn.requested_model is not None and turn.requested_model != turn.model
            for turn in turns
        ),
        "stop_reasons": _count(turn.stop_reason for turn in turns),
    }


def _attributed(turns: list[Turn], name: Callable[[Turn], str | None]) -> dict[str, Any]:
    attributed: dict[str, dict[str, int]] = {}
    for turn in turns:
        key = name(turn)
        if key is not None:
            entry = attributed.setdefault(key, {"turns": 0, "output": 0})
            entry["turns"] += 1
            entry["output"] += turn.output
    return attributed


def _tokens(turns: list[Turn], agents: list[dict[str, Any]]) -> dict[str, Any]:
    main = {key: sum(getattr(turn, key) for turn in turns) for key in TOKENS}
    denominator = main["input"] + main["cache_write"] + main["cache_read"]
    share = main["cache_read"] / denominator if denominator else 0.0
    return {
        "main": {**main, "cache_hit_share": share},
        "subagents": {key: sum(agent[key] for agent in agents) for key in TOKENS},
        "by_skill": _attributed(turns, lambda turn: turn.skill),
        "by_mcp_server": _attributed(turns, lambda turn: turn.mcp_server),
        "by_plugin": _attributed(turns, lambda turn: turn.plugin),
    }


def _timed(calls: list[Call]) -> list[Call]:
    """The calls whose duration counts: with a result, not in the background."""
    return [call for call in calls if call.duration_ms is not None and not call.background]


def _tools(calls: list[Call]) -> dict[str, Any]:
    by_name: dict[str, dict[str, Any]] = {}
    for tool in dict.fromkeys(call.tool for call in calls):
        mine = [call for call in calls if call.tool == tool]
        durations = [call.duration_ms for call in _timed(mine) if call.duration_ms is not None]
        sizes = [call.result_chars for call in mine if call.result_chars is not None]
        by_name[tool] = {
            "calls": len(mine),
            "failed": sum(call.failed is True for call in mine),
            "denied": sum(call.denied for call in mine),
            "duration_ms": {
                "total": sum(durations) if durations else None,
                "p50": statistics.median_low(durations) if durations else None,
                "max": max(durations) if durations else None,
            },
            "result_chars": {
                "total": sum(sizes) if sizes else None,
                "max": max(sizes) if sizes else None,
            },
            "repeats_after_failure": sum(call.repeat_after_failure for call in mine),
        }
    slowest = [
        {"call": call.n, "tool": call.tool, "ms": call.duration_ms, "line": call.line}
        for call in _timed(calls)
    ]
    largest = [
        {"call": call.n, "tool": call.tool, "chars": call.result_chars, "line": call.line}
        for call in calls
        if call.result_chars is not None
    ]
    failures = [
        {"call": call.n, "tool": call.tool, "kind": _failure_kind(call), "line": call.result_line}
        for call in calls
        if call.denied or call.failed is True
    ]
    return {
        "calls": len(calls),
        "failed": sum(call.failed is True for call in calls),
        "denied": sum(call.denied for call in calls),
        "background": sum(call.background for call in calls),
        "repeats_after_failure": sum(call.repeat_after_failure for call in calls),
        "exact_repeats": sum(call.repeat_of is not None for call in calls),
        "by_name": by_name,
        "slowest": _top(slowest, key=lambda entry: entry["ms"]),
        "largest": _top(largest, key=lambda entry: entry["chars"]),
        "failures": failures[:LISTED],
    }


def _failure_kind(call: Call) -> str:
    if call.denied:
        return "denied"
    return "timed_out" if call.timed_out else "failed"


def _mcp(calls: list[Call]) -> dict[str, Any]:
    servers: dict[str, dict[str, Any]] = {}
    durations: dict[str, list[int]] = {}
    for call in calls:
        if not call.tool.startswith("mcp__"):
            continue
        server = clean_name(call.tool.removeprefix("mcp__").split("__", 1)[0])
        entry = servers.setdefault(server, {"calls": 0, "failed": 0, "tools": {}})
        entry["calls"] += 1
        entry["failed"] += call.failed is True
        entry["tools"][call.tool] = entry["tools"].get(call.tool, 0) + 1
        if call.duration_ms is not None and not call.background:
            durations.setdefault(server, []).append(call.duration_ms)
    return {
        server: {
            "calls": entry["calls"],
            "failed": entry["failed"],
            "duration_ms": {"total": _sum(durations.get(server, []))},
            "tools": entry["tools"],
        }
        for server, entry in servers.items()
    }


def _skills(main: MainChain) -> dict[str, Any]:
    """Per skill: `Skill` tool uses by `input.skill` (the only part of a tool input read), and the
    main turns attributed to it."""
    invoked: list[str] = []
    for rec in main.records:
        message = rec.data.get("message")
        if rec.data.get("type") != "assistant" or not isinstance(message, dict):
            continue
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool_input = block.get("input")
            if block.get("name") == "Skill" and isinstance(tool_input, dict):
                invoked.append(clean_name(tool_input.get("skill")))
    invocations = _count(invoked)
    attributed = _attributed(main.turns, lambda turn: turn.skill)
    return {
        name: {
            "invocations": invocations.get(name, 0),
            "turns": attributed.get(name, {}).get("turns", 0),
            "output": attributed.get(name, {}).get("output", 0),
        }
        for name in dict.fromkeys([*invocations, *attributed])
    }


def _subagents(agents: list[dict[str, Any]], unmatched: int) -> dict[str, Any]:
    largest = sorted(
        range(len(agents)), key=lambda index: -sum(agents[index][key] for key in TOKENS)
    )
    kept = sorted(largest[:AGENTS])
    return {
        "count": len(agents),
        "by_type": _count(agent["type"] or "unknown" for agent in agents),
        "by_model": _count(model for agent in agents for model in agent["models"]),
        "unmatched_calls": unmatched,
        "agents": [
            copy.deepcopy({key: value for key, value in agents[index].items() if key != "by_tool"})
            for index in kept
        ],
        "agents_omitted": len(agents) - len(kept),
    }


def _exchange(exchange: Exchange) -> dict[str, Any]:
    return {
        "n": exchange.n,
        "uuid": exchange.uuid,
        "at": iso(exchange.at),
        "source": exchange.source,
        "origin": exchange.origin,
        "from_author": exchange.from_author,
        "slash_command": exchange.slash_command,
        "turns": exchange.turns,
        "tool_calls": exchange.tool_calls,
        "tool_failures": exchange.tool_failures,
        "input": exchange.input,
        "output": exchange.output,
        "cache_write": exchange.cache_write,
        "cache_read": exchange.cache_read,
        "active_ms": exchange.active_ms,
        "active_source": exchange.active_source,
        "model_ms": exchange.model_ms,
        "tool_ms": exchange.tool_ms,
        "idle_after_ms": exchange.idle_after_ms,
        "idle_kind": exchange.idle_kind,
        "line": exchange.line,
    }


def _turn(turn: Turn) -> dict[str, Any]:
    return {
        "n": turn.n,
        "at": iso(turn.at),
        "message_id": turn.message_id,
        "model": turn.model,
        "requested_model": turn.requested_model,
        "effort": turn.effort,
        "input": turn.input,
        "output": turn.output,
        "cache_write": turn.cache_write,
        "cache_read": turn.cache_read,
        "thinking_ms": turn.thinking_ms,
        "stop_reason": turn.stop_reason,
        "tool_calls": turn.tool_calls,
        "skill": turn.skill,
        "mcp_server": turn.mcp_server,
        "plugin": turn.plugin,
        "exchange": turn.exchange,
        "line": turn.line,
    }


def _call(call: Call) -> dict[str, Any]:
    return {
        "n": call.n,
        "tool_use_id": call.tool_use_id,
        "tool": call.tool,
        "at": iso(call.at),
        "duration_ms": call.duration_ms,
        "result_chars": call.result_chars,
        "failed": call.failed,
        "denied": call.denied,
        "denial_kind": call.denial_kind,
        "background": call.background,
        "interrupted": call.interrupted,
        "timed_out": call.timed_out,
        "repeat_after_failure": call.repeat_after_failure,
        "repeat_of": call.repeat_of,
        "turn": call.turn,
        "exchange": call.exchange,
        "line": call.line,
        "result_line": call.result_line,
    }


def _event(event: Event) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": event.kind,
        "uuid": event.uuid,
        "at": iso(event.at),
        "line": event.line,
    }
    if event.kind == "pull_request":
        entry["repository"] = event.repository
        entry["number"] = event.number
    return entry


# The §7 walk.

_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_AGENT_PATH = re.compile(r"subagents/agent-[A-Za-z0-9_-]+\.jsonl")


def _is_name(value: str) -> bool:
    """A name or id as `clean_name` leaves it."""
    return clean_id(value) == value


def _is_time(value: str) -> bool:
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


_KINDS: dict[str, Callable[[str], bool]] = {
    "name": _is_name,
    "id": _is_name,
    "time": _is_time,
    "url": lambda value: PR_URL.fullmatch(value) is not None,
    "repository": lambda value: _REPOSITORY.fullmatch(value) is not None,
    "file": lambda value: _AGENT_PATH.fullmatch(value) is not None,
}

STRING_KEYS: dict[str, str] = {
    **dict.fromkeys(
        (
            "active_source",
            "category",
            "claude_versions",
            "decision",
            "denial_kind",
            "effort",
            "event",
            "idle_kind",
            "kind",
            "mcp_server",
            "model",
            "model_requested",
            "models",
            "name",
            "origin",
            "plugin",
            "reason_type",
            "requested_model",
            "shape",
            "skill",
            "slash_command",
            "source",
            "stop_reason",
            "tool",
            "trigger",
            "type",
        ),
        "name",
    ),
    **dict.fromkeys(("agent_id", "message_id", "session_id", "tool_use_id", "uuid"), "id"),
    **dict.fromkeys(("at", "ended_at", "started_at"), "time"),
    "url": "url",
    "repository": "repository",
    "file": "file",
}
"""The keys whose string values are allowed, and the §7 kind each must be (a list under one of
these keys holds strings of that kind)."""

NAME_MAPS = frozenset(
    {
        "api_errors",
        "by_effort",
        "by_mcp_server",
        "by_model",
        "by_name",
        "by_origin",
        "by_plugin",
        "by_skill",
        "by_source",
        "by_tool",
        "by_type",
        "mcp",
        "modes",
        "refusals",
        "skills",
        "slash_commands",
        "stop_reasons",
    }
)
"""Keys whose object maps names to entries: each of its keys must be a name. `tools` is one too,
inside an entry of such a map (an MCP server's tools)."""

_OTHER_KEYS = frozenset(
    {
        "active_ms",
        "after_exchange",
        "agent_list",
        "agents",
        "agents_omitted",
        "api_ms",
        "api_ms_without_retries",
        "background",
        "blocked",
        "by_hook",
        "bytes",
        "cache_hit_share",
        "cache_read",
        "cache_write",
        "call",
        "call_list",
        "calls",
        "changes",
        "chars",
        "compactions",
        "cost_usd",
        "count",
        "decisions",
        "denials",
        "denied",
        "duration_ms",
        "entries",
        "errors",
        "event_list",
        "exact_repeats",
        "exchange",
        "exchange_list",
        "exchanges",
        "failed",
        "failures",
        "finished",
        "format",
        "from_author",
        "hooks",
        "idle_after_ms",
        "idle_author_ms",
        "idle_background_ms",
        "idle_unknown_ms",
        "input",
        "interrupted",
        "interrupted_tool_calls",
        "interrupts",
        "invocations",
        "largest",
        "line",
        "lines",
        "lines_added",
        "lines_removed",
        "longest",
        "longest_idle",
        "main",
        "max",
        "model_changes",
        "model_ms",
        "ms",
        "n",
        "nonzero_exits",
        "number",
        "outcomes",
        "output",
        "p50",
        "partial_last_line",
        "permissions",
        "post_tokens",
        "pre_tokens",
        "prompts",
        "pull_requests",
        "repeat_after_failure",
        "repeat_of",
        "repeats_after_failure",
        "reported",
        "requested_model_mismatch",
        "result_chars",
        "result_line",
        "seen",
        "skipped_lines",
        "slowest",
        "spawn_call",
        "spawn_depth",
        "spawn_line",
        "span",
        "stop",
        "subagent_files",
        "subagents",
        "thinking_ms",
        "summaries",
        "time",
        "timed_out",
        "timeouts",
        "tokens",
        "tool_calls",
        "tool_failures",
        "tool_ms",
        "tool_uses",
        "tools",
        "total",
        "total_tokens",
        "turn",
        "turn_list",
        "turns",
        "unmatched_calls",
        "wall_ms",
    }
)

KNOWN_KEYS = frozenset({*STRING_KEYS, *NAME_MAPS, *_OTHER_KEYS})
"""Every key a report's fixed-shape objects may hold."""


def check_report(report: Any) -> list[str]:
    """The JSON paths of every string in `report` that is not one of the five kinds of spec §7
    (a name, an id, a time, a pull request link or a subagent file name), judged by the key it
    sits under; of every key that `KNOWN_KEYS` does not hold (or, in a name map, that is not a
    name); and of every value that is not JSON. An unknown key is reported once, not walked into.
    An empty list means the report is clean."""
    problems: list[str] = []
    _walk(report, "$", None, as_map=False, in_entry=False, problems=problems)
    return problems


def _walk(
    value: Any, path: str, key: str | None, *, as_map: bool, in_entry: bool, problems: list[str]
) -> None:
    if isinstance(value, str):
        kind = STRING_KEYS.get(key) if key is not None else None
        if kind is None or not _KINDS[kind](value):
            problems.append(path)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk(item, f"{path}[{index}]", key, as_map=False, in_entry=False, problems=problems)
    elif isinstance(value, dict):
        for name, item in value.items():
            here = f"{path}.{name}"
            if as_map:
                if not isinstance(name, str) or not _is_name(name):
                    problems.append(here)
                    continue
                _walk(item, here, None, as_map=False, in_entry=True, problems=problems)
            elif name not in KNOWN_KEYS:
                problems.append(here)
            else:
                child_map = name in NAME_MAPS or (name == "tools" and in_entry)
                _walk(item, here, name, as_map=child_map, in_entry=False, problems=problems)
    elif value is not None and not isinstance(value, bool | int | float):
        problems.append(path)
