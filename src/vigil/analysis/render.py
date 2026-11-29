"""Plain-text output of `vigil analyze`: a session's report on one screen (`render_session`).

The layout is vigil's own and may change; scripts read `vigil analyze --json` instead. A section
whose records were not seen, and a figure that is null, reads `not recorded`, never 0: that is
what the report means by them (spec §6.1, "Not seen"). Every name is passed through
`clean_name` again and cut to a column's width, so a line stays within `WIDTH` characters
whatever the transcript holds, and the text has no control characters to send to a terminal.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from vigil.analysis.records import clean_name

MAX_LINES = 40
"""The most lines `render_session` prints."""
WIDTH = 200
"""The longest line `render_session` prints."""
NOT_RECORDED = "not recorded"
NAME = 40
"""How much of a name is shown."""
LISTED = 5
"""How many names a line lists before `and N more`."""
TOOL_ROWS = 8
AGENT_ROWS = 5
_LABEL = 15


def render_session(report: dict[str, Any]) -> str:
    """A session report (summary or full) as at most `MAX_LINES` lines: span and time, prompts,
    turns and models, tokens, tools, subagents, then one line each for hooks, permissions,
    interrupts, compactions, pull requests and the reported cost."""
    lines = [
        *_head(report),
        *_time(report),
        *_prompts(report),
        *_turns(report),
        *_tokens(report),
        *_tools(report),
        *_subagents(report),
        _hooks(_section(report, "hooks")),
        _permissions(_section(report, "permissions")),
        _interrupts(_section(report, "interrupts")),
        _compactions(_section(report, "compactions")),
        _pull_requests(_section(report, "outcomes")),
        _reported(report.get("reported")),
    ]
    return "\n".join(line[:WIDTH].rstrip() for line in lines[:MAX_LINES])


def _section(report: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = report.get(key)
    return value if isinstance(value, dict) else {}


def _row(label: str, text: str) -> str:
    return f"{label + ':' if label else '':<{_LABEL}}{text}"


def _name(value: Any, width: int = NAME) -> str:
    name = clean_name(value)
    return name if len(name) <= width else name[: width - 1] + "…"


def _int(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return NOT_RECORDED
    return f"{value:,}"


def count(value: Any) -> str:
    """A count with thousands separators, or `not recorded` (the web pages' `count` filter)."""
    return _int(value)


def _plural(count: Any, one: str, many: str | None = None) -> str:
    if isinstance(count, bool) or not isinstance(count, int):
        return f"{NOT_RECORDED} {many or one + 's'}"
    return f"{count:,} {one if count == 1 else (many or one + 's')}"


def _ms(value: Any) -> str:
    """A duration: `850ms`, `1.5s`, `2m 14s`, `1h 5m`."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return NOT_RECORDED
    ms = int(value)
    if ms == 0:
        return "0s"
    if ms < 1000:
        return f"{ms}ms"
    if ms < 60_000:
        return f"{ms / 1000:.1f}".removesuffix(".0") + "s"
    seconds = ms // 1000
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60}m"


def duration(value: Any) -> str:
    """A duration in milliseconds as `850ms`, `1.5s`, `2m 14s` or `1h 5m`, or `not recorded` (the
    web pages' `duration` filter)."""
    return _ms(value)


def _at(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).astimezone()
    except ValueError:
        return None


def _when(value: Any, *, since: Any = None) -> str:
    """A time in the machine's local time; only the clock when it falls on `since`'s day."""
    at = _at(value)
    if at is None:
        return NOT_RECORDED
    start = _at(since)
    if start is not None and start.date() == at.date():
        return at.strftime("%H:%M:%S")
    return at.strftime("%Y-%m-%d %H:%M:%S")


def _counts(counts: Any, limit: int = LISTED, width: int = NAME) -> str:
    """`name count` pairs, largest first (in report order on a tie), then `and N more`."""
    if not isinstance(counts, dict) or not counts:
        return "none"
    items = sorted(counts.items(), key=lambda item: -_number(item[1]))
    shown = ", ".join(f"{_name(name, width)} {_int(count)}" for name, count in items[:limit])
    return shown + _more(len(items) - limit)


def _more(left: int) -> str:
    return f" and {left:,} more" if left > 0 else ""


def _number(value: Any) -> int | float:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _joined(parts: Iterable[str]) -> str:
    return "; ".join(part for part in parts if part)


def _head(report: Mapping[str, Any]) -> list[str]:
    versions = report.get("claude_versions")
    names = [_name(v, 20) for v in versions] if isinstance(versions, list) else []
    version = ", ".join(names[:3]) + _more(len(names) - 3) if names else NOT_RECORDED
    source = _section(report, "source")
    notes = [_plural(source.get("lines"), "line")]
    if _number(source.get("skipped_lines")):
        notes.append(f"{_int(source.get('skipped_lines'))} not read")
    if source.get("partial_last_line") is True:
        notes.append("last line still being written")
    span = _section(report, "span")
    started = span.get("started_at")
    return [
        _row("Session", f"{_name(report.get('session_id'), 80)} (Claude Code {version})"),
        _row(
            "Transcript",
            ", ".join(notes) + f"; {_plural(source.get('subagent_files'), 'subagent file')}",
        ),
        _row(
            "Span",
            f"{_when(started)} to {_when(span.get('ended_at'), since=started)}, "
            f"{_ms(span.get('wall_ms'))}",
        ),
    ]


def _time(report: Mapping[str, Any]) -> list[str]:
    time = _section(report, "time")
    source = time.get("active_source")
    how = f" ({_name(source, 20)})" if isinstance(source, str) else ""
    return [
        _row(
            "Time",
            f"{_ms(time.get('active_ms'))} active{how}: {_ms(time.get('model_ms'))} model, "
            f"{_ms(time.get('tool_ms'))} tools; thinking {_ms(time.get('thinking_ms'))}",
        ),
        _row(
            "Idle",
            f"{_ms(time.get('idle_author_ms'))} waiting on the author, "
            f"{_ms(time.get('idle_background_ms'))} on background work, "
            f"{_ms(time.get('idle_unknown_ms'))} unknown",
        ),
    ]


def _prompts(report: Mapping[str, Any]) -> list[str]:
    prompts = _section(report, "prompts")
    slash = prompts.get("slash_commands")
    parts = [
        f"{_plural(prompts.get('total'), 'prompt')}, {_int(prompts.get('from_author'))} "
        "from the author",
        f"by source {_counts(prompts.get('by_source'))}",
        f"commands {_counts(slash)}" if isinstance(slash, dict) and slash else "",
    ]
    return [_row("Prompts", _joined(parts))]


def _turns(report: Mapping[str, Any]) -> list[str]:
    turns = _section(report, "turns")
    by_model = turns.get("by_model")
    models = (
        {name: entry.get("turns") for name, entry in by_model.items() if isinstance(entry, dict)}
        if isinstance(by_model, dict)
        else {}
    )
    parts = [
        f"{_plural(turns.get('total'), 'turn')}: {_counts(models)}",
        _plural(turns.get("model_changes"), "model change"),
        f"{_int(turns.get('requested_model_mismatch'))} not on the requested model",
    ]
    return [
        _row("Turns", _joined(parts)),
        _row(
            "Effort",
            f"{_counts(turns.get('by_effort'))}; stop reasons {_counts(turns.get('stop_reasons'))}",
        ),
    ]


def _four(counts: Mapping[str, Any]) -> str:
    return (
        f"{_int(counts.get('input'))} in, {_int(counts.get('output'))} out, "
        f"{_int(counts.get('cache_write'))} cache write, "
        f"{_int(counts.get('cache_read'))} cache read"
    )


def _tokens(report: Mapping[str, Any]) -> list[str]:
    tokens = _section(report, "tokens")
    main = _section(tokens, "main")
    share = main.get("cache_hit_share")
    hits = (
        f", {share:.0%} cache hits"
        if isinstance(share, int | float) and not isinstance(share, bool)
        else ""
    )
    attributed = []
    for key, label in (("by_skill", "skills"), ("by_mcp_server", "MCP"), ("by_plugin", "plugins")):
        found = tokens.get(key)
        if isinstance(found, dict) and found:
            outputs = {
                name: entry.get("output")
                for name, entry in found.items()
                if isinstance(entry, dict)
            }
            attributed.append(f"{label} {_counts(outputs, limit=3, width=24)}")
    lines = [
        _row("Tokens", f"main {_four(main)}{hits}"),
        _row("", f"subagents {_four(_section(tokens, 'subagents'))}"),
    ]
    if attributed:
        lines.append(_row("Output by", _joined(attributed)))
    return lines


def _tools(report: Mapping[str, Any]) -> list[str]:
    tools = _section(report, "tools")
    lines = [
        _row(
            "Tools",
            f"{_plural(tools.get('calls'), 'call')}, {_int(tools.get('failed'))} failed, "
            f"{_int(tools.get('denied'))} denied, {_int(tools.get('background'))} in the "
            f"background; {_plural(tools.get('repeats_after_failure'), 'repeat')} after a "
            f"failure, {_plural(tools.get('exact_repeats'), 'exact repeat')}",
        )
    ]
    by_name = tools.get("by_name")
    rows = [(n, e) for n, e in by_name.items() if isinstance(e, dict)] if by_name else []
    rows.sort(key=lambda item: -_number(item[1].get("calls")))
    width = max((len(_name(name, 32)) for name, _ in rows[:TOOL_ROWS]), default=0)
    for name, entry in rows[:TOOL_ROWS]:
        duration = _section(entry, "duration_ms")
        took = (
            f"{_ms(duration.get('total'))} in all, {_ms(duration.get('max'))} longest"
            if duration.get("total") is not None
            else f"time {NOT_RECORDED}"
        )
        chars = _section(entry, "result_chars")
        lines.append(
            f"  {_name(name, 32):<{width}}  {_plural(entry.get('calls'), 'call')}, "
            f"{_int(entry.get('failed'))} failed, {_int(entry.get('denied'))} denied, "
            f"{took}, {_int(chars.get('total'))} result characters"
        )
    if len(rows) > TOOL_ROWS:
        lines.append(f"  and {len(rows) - TOOL_ROWS:,} more tools")
    for key, label, kind in (("slowest", "Slowest", "ms"), ("failures", "Failures", "kind")):
        entries = [e for e in tools.get(key) or [] if isinstance(e, dict)]
        if not entries:
            continue
        shown = [
            f"{_name(e.get('tool'), 32)} "
            f"{_ms(e.get('ms')) if kind == 'ms' else _name(e.get('kind'), 20)} "
            f"(line {_int(e.get('line'))})"
            for e in entries[:LISTED]
        ]
        lines.append(_row(label, ", ".join(shown) + _more(len(entries) - LISTED)))
    return lines


def _subagents(report: Mapping[str, Any]) -> list[str]:
    agents = _section(report, "subagents")
    count = agents.get("count")
    parts = [
        f"{_int(count)}" + (f": {_counts(agents.get('by_type'))}" if _number(count) else ""),
    ]
    if _number(agents.get("unmatched_calls")):
        parts.append(f"{_plural(agents.get('unmatched_calls'), 'agent call')} with no file")
    lines = [_row("Subagents", _joined(parts))]
    listed = [a for a in agents.get("agents") or [] if isinstance(a, dict)]
    for agent in listed[:AGENT_ROWS]:
        models = agent.get("models")
        model = _name(models[0], 32) if isinstance(models, list) and models else "-"
        tokens = sum(_number(agent.get(key)) for key in ("input", "output", "cache_write"))
        lines.append(
            f"  {_name(agent.get('agent_id'), 24)}  {_name(agent.get('type') or 'unknown', 24)}  "
            f"{model}  {_plural(agent.get('turns'), 'turn')}, {_ms(agent.get('duration_ms'))}, "
            f"{_plural(agent.get('tool_calls'), 'tool call')} "
            f"({_int(agent.get('failed'))} failed), {tokens:,} tokens besides cache reads"
        )
    left = len(listed) - AGENT_ROWS + _number(agents.get("agents_omitted"))
    if left > 0:
        lines.append(f"  and {left:,} more")
    return lines


def _hooks(hooks: dict[str, Any]) -> str:
    if hooks.get("seen") is not True:
        return _row("Hooks", NOT_RECORDED)
    entries = [e for e in hooks.get("by_hook") or [] if isinstance(e, dict)]
    runs: dict[str, int] = {}
    for entry in entries:
        name = clean_name(entry.get("name"))
        runs[name] = runs.get(name, 0) + int(_number(entry.get("count")))
    exits = sum(_number(entry.get("nonzero_exits")) for entry in entries)
    parts = [
        f"{_plural(sum(runs.values()), 'run')}: {_counts(runs)}" if runs else "",
        _plural(exits, "nonzero exit") if entries else "",
    ]
    stop = hooks.get("stop")
    if isinstance(stop, dict):
        parts.append(
            f"stop hooks {_plural(stop.get('hooks'), 'run')}, "
            f"{_plural(stop.get('errors'), 'error')}, {_int(stop.get('blocked'))} blocked"
        )
    return _row("Hooks", _joined(parts) or "none")


def _permissions(permissions: dict[str, Any]) -> str:
    if permissions.get("seen") is not True:
        return _row("Permissions", NOT_RECORDED)
    modes = permissions.get("modes")
    parts = [
        f"modes {_counts(modes)} ({_plural(permissions.get('changes'), 'change')})"
        if isinstance(modes, dict) and modes
        else "",
        f"{_int(permissions.get('denied'))} denied",
    ]
    return _row("Permissions", _joined(parts))


def _interrupts(interrupts: dict[str, Any]) -> str:
    if interrupts.get("seen") is not True:
        return _row("Interrupts", NOT_RECORDED)
    return _row(
        "Interrupts",
        f"{_int(interrupts.get('count'))}, "
        f"{_plural(interrupts.get('interrupted_tool_calls'), 'tool call')} interrupted",
    )


def _compactions(compactions: dict[str, Any]) -> str:
    if compactions.get("seen") is not True:
        return _row("Compactions", NOT_RECORDED)
    entries = [e for e in compactions.get("entries") or [] if isinstance(e, dict)]
    shown = [
        f"{_name(e.get('trigger'), 20)} at {_when(e.get('at'))} "
        f"({_int(e.get('pre_tokens'))} to {_int(e.get('post_tokens'))} tokens)"
        for e in entries[:3]
    ]
    count = compactions.get("count")
    left = int(_number(count)) - len(shown)
    return _row("Compactions", f"{_int(count)}: " + ", ".join(shown) + _more(left))


def _pull_requests(outcomes: dict[str, Any]) -> str:
    if outcomes.get("seen") is not True:
        return _row("Pull requests", NOT_RECORDED)
    pulls = [p for p in outcomes.get("pull_requests") or [] if isinstance(p, dict)]
    shown = [f"{_name(p.get('repository'), 60)}#{_int(p.get('number'))}" for p in pulls[:3]]
    return _row("Pull requests", (", ".join(shown) or "none") + _more(len(pulls) - 3))


def _reported(reported: Any) -> str:
    if not isinstance(reported, dict):
        return _row("Reported cost", NOT_RECORDED)
    cost = reported.get("cost_usd")
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        figure = NOT_RECORDED
    else:
        figure = f"${cost:,.2f}" if cost == 0 or abs(cost) >= 0.01 else f"${cost:.4f}"
    return _row(
        "Reported cost",
        f"{figure}, as Claude Code recorded it (line {_int(reported.get('line'))}); "
        "it may cover only part of the session",
    )


def render_project(report: dict[str, Any]) -> str:
    """A project report: what was asked for, one table row per session (start, short id, active
    time, prompts from the author, turns, subagents, failed calls, pull requests, reported cost),
    a totals line over the window, then one line per day. Every line is within `WIDTH`."""
    rows = [row for row in report.get("sessions") or [] if isinstance(row, dict)]
    since = report.get("since")
    until = report.get("until")
    end = _when(until) if until is not None else "now"
    lines = [
        _row(
            "Project",
            f"{_name(report.get('project_label'), 60)} ({_name(report.get('project_key'), 120)})",
        ),
        _row("Window", f"{_when(since)} to {end}; {_plural(len(rows), 'session')}"),
    ]
    omitted = _section(report, "omitted")
    left_out = [e for e in omitted.get("sessions") or [] if isinstance(e, dict)]
    if left_out:
        ids = ", ".join(clean_name(e.get("session_id"))[:8] for e in left_out[:LISTED])
        lines.append(
            _row(
                "Omitted",
                f"{_plural(len(left_out), 'session')} whose transcript cannot be read: "
                f"{ids}{_more(len(left_out) - LISTED)}",
            )
        )
    if omitted.get("truncated") is True:
        lines.append(_row("Truncated", "only the newest sessions in the window were read"))
    lines.extend(["", *_session_table(rows), ""])
    lines.append(_row("Totals", _project_totals(_section(report, "totals"), rows)))
    days = [day for day in report.get("by_day") or [] if isinstance(day, dict)]
    lines.append(_row("By day (UTC)", "" if days else "nothing in the window"))
    for day in days:
        lines.append(
            f"  {_name(day.get('date'), 10)}  {_plural(day.get('sessions'), 'session')}, "
            f"{_ms(day.get('active_ms'))} active, "
            f"{_plural(day.get('prompts_from_author'), 'prompt')} from the author, "
            f"{_plural(day.get('turns'), 'turn')}, {_plural(day.get('tool_calls'), 'tool call')} "
            f"({_int(day.get('tool_failures'))} failed), "
            f"{_plural(day.get('subagents'), 'subagent')}, "
            f"{_plural(day.get('pull_requests'), 'pull request')}"
        )
    return "\n".join(line[:WIDTH].rstrip() for line in lines)


_COLUMNS = (
    "Started",
    "Session",
    "Active",
    "Author prompts",
    "Turns",
    "Subagents",
    "Failed calls",
    "Pull requests",
    "Reported cost",
)


def _session_table(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return ["No session in the window."]
    cells = [list(_COLUMNS)]
    for row in rows:
        cells.append(
            [
                _when(row.get("started_at")),
                clean_name(row.get("session_id"))[:8],
                _ms(_section(row, "time").get("active_ms")),
                _int(_section(row, "prompts").get("from_author")),
                _int(_section(row, "turns").get("total")),
                _int(_section(row, "subagents").get("count")),
                _int(_section(row, "tools").get("failed")),
                _numbers(row.get("pull_requests")),
                _cost(_section(row, "reported").get("cost_usd")),
            ]
        )
    widths = [max(len(line[column]) for line in cells) for column in range(len(_COLUMNS))]
    return ["  ".join(c.ljust(w) for c, w in zip(line, widths, strict=True)) for line in cells]


def _numbers(pulls: Any) -> str:
    """Pull request numbers, `#7, #9`; `not recorded` when the transcript holds no link."""
    if not isinstance(pulls, list):
        return NOT_RECORDED
    numbers = [f"#{_int(number)}" for number in pulls]
    return (", ".join(numbers[:3]) or "none") + (
        f" +{len(numbers) - 3}" if len(numbers) > 3 else ""
    )


def _cost(cost: Any) -> str:
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        return NOT_RECORDED
    return f"${cost:,.2f}" if cost == 0 or abs(cost) >= 0.01 else f"${cost:.4f}"


def _project_totals(totals: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    time = _section(totals, "time")
    prompts = _section(totals, "prompts")
    tools = _section(totals, "tools")
    shared = sum(_number(row.get("shared_turns")) for row in rows)
    parts = [
        f"{_ms(time.get('active_ms'))} active",
        f"{_plural(prompts.get('from_author'), 'prompt')} from the author "
        f"({_int(prompts.get('total'))} in all)",
        _plural(_section(totals, "turns").get("total"), "turn")
        + (f" ({_plural(shared, 'copied turn')} counted once)" if shared else ""),
        f"{_plural(tools.get('calls'), 'tool call')} ({_int(tools.get('failed'))} failed)",
        _plural(_section(totals, "subagents").get("count"), "subagent"),
        f"pull requests {_numbers(totals.get('pull_requests'))}",
    ]
    return ", ".join(parts)
