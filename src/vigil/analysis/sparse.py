"""The sparse sections of a session report: hooks, permissions, interrupts, errors, compactions,
outcomes (pull request links) and the figures Claude Code reported (spec §6.2).

These records are sparse by nature, and older Claude Code versions do not write some of them, so a
section with nothing seen is exactly `{"seen": False}`: either it did not happen or it was not
recorded, and vigil cannot tell which. Only main records are read, and only the fields spec §14
lists; every name goes through `clean_name`. Lists here are complete; the report caps them.

- **Hooks** are `attachment` records whose `attachment.type` starts with `hook_`, counted by
  `hookEvent` and `hookName` (`durationMs` and `exitCode` when present), and `system` /
  `stop_hook_summary` records, which name no event and are reported apart (`stop`, null when
  there are none): the same hook run may appear in both, so the two are never added together.
- **Permissions** come from `permission-mode` records (no timestamps, so changes are counted in
  file order) and the main tool calls' `permissionDecision` and `toolDenialKind`. A denial's `line`
  is that of the result record, which holds the decision.
- An **interrupt** is a `user` record (not `isMeta`, not a compaction summary, not tool results)
  whose text starts with `[Request interrupted by user`.
- **Errors**: `assistant` records with `isApiErrorMessage` (by `error`), `system` records whose
  subtype starts with `model_refusal_` (by subtype), and tool calls that timed out.
- A **compaction** is a `system` / `compact_boundary` record; its figures are read from
  `compactMetadata`.
- A **pull request** is a `pr-link` record whose `prUrl` fully matches `PR_URL` (and is at most
  `URL_CHARS` long); the repository and number come from the URL, never from `prRepository` or
  `prNumber`. Anything else is dropped.
- **Reported** is the last `cost-state` record, as Claude Code wrote it (possibly partial).
"""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from vigil.analysis.records import PR_URL, Rec, clean_id, clean_name, integer, iso, when
from vigil.analysis.session import INTERRUPT_MARKER, MainChain
from vigil.harness.claude.transcript import prompt_text

URL_CHARS = 400
"""The longest pull request link kept; a longer one is dropped."""

_NUMBER_DIGITS = 18


@dataclass(frozen=True)
class Event:
    kind: Literal["compaction", "interrupt", "pull_request"]
    uuid: str | None
    at: datetime | None
    line: int
    repository: str | None = None
    number: int | None = None


NOT_SEEN: dict[str, Any] = {"seen": False}


def hooks(main: MainChain) -> dict[str, Any]:
    by_hook: dict[tuple[str, str], dict[str, Any]] = {}
    durations: dict[tuple[str, str], list[int]] = {}
    stop: dict[str, Any] | None = None
    stop_durations: list[int] = []
    for rec in main.records:
        data = rec.data
        attachment = data.get("attachment")
        if data.get("type") == "attachment" and isinstance(attachment, dict):
            kind = attachment.get("type")
            if not isinstance(kind, str) or not kind.startswith("hook_"):
                continue
            key = (clean_name(attachment.get("hookEvent")), clean_name(attachment.get("hookName")))
            entry = by_hook.setdefault(key, {"count": 0, "nonzero_exits": 0})
            entry["count"] += 1
            duration = integer(attachment.get("durationMs"))
            if duration is not None:
                durations.setdefault(key, []).append(duration)
            code = integer(attachment.get("exitCode"))
            entry["nonzero_exits"] += code is not None and code != 0
        elif data.get("type") == "system" and data.get("subtype") == "stop_hook_summary":
            stop = stop or {"summaries": 0, "hooks": 0, "errors": 0, "blocked": 0}
            stop["summaries"] += 1
            stop["hooks"] += integer(data.get("hookCount")) or 0
            infos = data.get("hookInfos")
            for info in infos if isinstance(infos, list) else []:
                duration = integer(info.get("durationMs")) if isinstance(info, dict) else None
                if duration is not None:
                    stop_durations.append(duration)
            errors = data.get("hookErrors")
            stop["errors"] += len(errors) if isinstance(errors, list) else 0
            stop["blocked"] += data.get("preventedContinuation") is True
    if not by_hook and stop is None:
        return dict(NOT_SEEN)
    listed = []
    for (event, name), entry in sorted(by_hook.items()):
        seen = durations.get((event, name))
        listed.append(
            {
                "event": event,
                "name": name,
                "count": entry["count"],
                "duration_ms": {
                    "total": sum(seen) if seen else None,
                    "max": max(seen) if seen else None,
                },
                "nonzero_exits": entry["nonzero_exits"],
            }
        )
    if stop is not None:
        stop = {
            "summaries": stop["summaries"],
            "hooks": stop["hooks"],
            "duration_ms": {"total": sum(stop_durations) if stop_durations else None},
            "errors": stop["errors"],
            "blocked": stop["blocked"],
        }
    return {"seen": True, "by_hook": listed, "stop": stop}


def permissions(main: MainChain) -> dict[str, Any]:
    modes: dict[str, int] = {}
    changes = 0
    previous: str | None = None
    for rec in main.records:
        if rec.data.get("type") != "permission-mode":
            continue
        mode = clean_name(rec.data.get("permissionMode"))
        modes[mode] = modes.get(mode, 0) + 1
        changes += previous is not None and mode != previous
        previous = mode
    decided: dict[tuple[str, str, str], int] = {}
    for call in main.calls:
        if call.decision is not None:
            decided[call.decision] = decided.get(call.decision, 0) + 1
    denied = [call for call in main.calls if call.denied]
    if not modes and not decided and not denied:
        return dict(NOT_SEEN)
    return {
        "seen": True,
        "modes": modes,
        "changes": changes,
        "decisions": [
            {"decision": decision, "source": source, "reason_type": reason, "count": count}
            for (decision, source, reason), count in sorted(
                decided.items(), key=lambda item: (-item[1], item[0])
            )
        ],
        "denials": [
            {
                "call": call.n,
                "tool": call.tool,
                "kind": call.denial_kind,
                "category": call.denial_category,
                "line": call.result_line,
            }
            for call in denied
        ],
        "denied": len(denied),
    }


def interrupts(main: MainChain) -> tuple[dict[str, Any], list[Event]]:
    events = [
        Event(
            kind="interrupt",
            uuid=clean_id(rec.data.get("uuid")),
            at=when(rec.data.get("timestamp")),
            line=rec.line,
        )
        for rec in main.records
        if _is_interrupt(rec)
    ]
    interrupted = sum(call.interrupted for call in main.calls)
    if not events and not interrupted:
        return dict(NOT_SEEN), []
    section = {
        "seen": True,
        "count": len(events),
        "interrupted_tool_calls": interrupted,
        "lines": [event.line for event in events],
    }
    return section, events


def _is_interrupt(rec: Rec) -> bool:
    data = rec.data
    message = data.get("message")
    if data.get("type") != "user" or not isinstance(message, dict):
        return False
    if data.get("isMeta") is True or data.get("isCompactSummary") is True:
        return False
    text = prompt_text(message.get("content"))
    return text is not None and text.lstrip().startswith(INTERRUPT_MARKER)


def errors(main: MainChain) -> dict[str, Any]:
    api_errors: dict[str, int] = {}
    refusals: dict[str, int] = {}
    for rec in main.records:
        data = rec.data
        if data.get("type") == "assistant" and data.get("isApiErrorMessage") is True:
            name = clean_name(data.get("error"))
            api_errors[name] = api_errors.get(name, 0) + 1
        subtype = data.get("subtype")
        if (
            data.get("type") == "system"
            and isinstance(subtype, str)
            and subtype.startswith("model_refusal_")
        ):
            name = clean_name(subtype)
            refusals[name] = refusals.get(name, 0) + 1
    timeouts = sum(call.timed_out for call in main.calls)
    if not api_errors and not refusals and not timeouts:
        return dict(NOT_SEEN)
    return {"seen": True, "api_errors": api_errors, "refusals": refusals, "timeouts": timeouts}


def compactions(main: MainChain) -> tuple[dict[str, Any], list[Event]]:
    entries: list[dict[str, Any]] = []
    events: list[Event] = []
    for rec in main.records:
        data = rec.data
        if data.get("type") != "system" or data.get("subtype") != "compact_boundary":
            continue
        meta = data.get("compactMetadata")
        figures: dict[str, Any] = meta if isinstance(meta, dict) else {}
        at = when(data.get("timestamp"))
        entries.append(
            {
                "at": iso(at),
                "trigger": clean_id(figures.get("trigger")),
                "pre_tokens": integer(figures.get("preTokens")),
                "post_tokens": integer(figures.get("postTokens")),
                "duration_ms": integer(figures.get("durationMs")),
                "line": rec.line,
            }
        )
        events.append(
            Event(kind="compaction", uuid=clean_id(data.get("uuid")), at=at, line=rec.line)
        )
    if not entries:
        return dict(NOT_SEEN), []
    return {"seen": True, "count": len(entries), "entries": entries}, events


def outcomes(main: MainChain) -> tuple[dict[str, Any], list[Event]]:
    pulls: dict[tuple[str, int], dict[str, Any]] = {}
    events: list[Event] = []
    for rec in main.records:
        data = rec.data
        url = data.get("prUrl")
        if data.get("type") != "pr-link" or not isinstance(url, str) or len(url) > URL_CHARS:
            continue
        match = PR_URL.fullmatch(url)
        if match is None or len(match.group(2)) > _NUMBER_DIGITS:
            continue
        repository, number = match.group(1), int(match.group(2))
        pulls.setdefault(
            (repository, number),
            {"number": number, "repository": repository, "url": url, "line": rec.line},
        )
        events.append(
            Event(
                kind="pull_request",
                uuid=None,
                at=when(data.get("timestamp")),
                line=rec.line,
                repository=repository,
                number=number,
            )
        )
    if not events:
        return dict(NOT_SEEN), []
    return {"seen": True, "pull_requests": list(pulls.values())}, events


def reported(main: MainChain) -> dict[str, Any] | None:
    last = None
    for rec in main.records:
        if rec.data.get("type") == "cost-state":
            last = rec
    if last is None:
        return None
    data = last.data
    by_model: dict[str, dict[str, Any]] = {}
    usage = data.get("modelUsage")
    for model, figures in usage.items() if isinstance(usage, dict) else []:
        if isinstance(figures, dict):
            by_model[clean_name(model)] = {
                "input": _whole(figures.get("inputTokens")),
                "output": _whole(figures.get("outputTokens")),
                "cache_write": _whole(figures.get("cacheCreationInputTokens")),
                "cache_read": _whole(figures.get("cacheReadInputTokens")),
                "cost_usd": _number(figures.get("costUSD")),
            }
    return {
        "cost_usd": _number(data.get("totalCostUSD")),
        "api_ms": _whole(data.get("totalAPIDuration")),
        "api_ms_without_retries": _whole(data.get("totalAPIDurationWithoutRetries")),
        "tool_ms": _whole(data.get("totalToolDuration")),
        "wall_ms": _whole(data.get("totalDuration")),
        "lines_added": _whole(data.get("totalLinesAdded")),
        "lines_removed": _whole(data.get("totalLinesRemoved")),
        "by_model": by_model,
        "line": last.line,
    }


def _number(value: Any) -> int | float | None:
    """A finite int or float (not a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _whole(value: Any) -> int | None:
    """As `_number`, rounded to an int."""
    number = _number(value)
    return round(number) if number is not None else None
