"""Subagents: the files in a session's `subagents/` folder, their meta files, and the main tool
calls that started them (spec §6.3).

A subagent file is `<transcript without .jsonl>/subagents/agent-<id>.jsonl`; a file whose name does
not fully match `AGENT_FILE` is ignored. Its turns and tool calls follow the main chain's rules
(`vigil.analysis.session`) over all of its records, which are all sidechain. Its optional
`agent-<id>.meta.json` gives `agentType`, `model`, `toolUseId`, `spawnDepth`, `requestShape` and
`finished`; a meta file that is missing, unreadable or not a JSON object gives nulls, as does a
field of the wrong type.

A file is matched to the main tool call that started it by the meta file's `toolUseId`, else by
the `agentId` in an `Agent`/`Task` call's `toolUseResult`, else not at all. `reported` is what
Claude Code recorded about the agent: the matched call's `toolUseResult` (`totalTokens`,
`totalToolUseCount`, `totalDurationMs`) when `totalTokens` is an integer, else the `usage` of the
first `queued_command` attachment whose `prompt` holds a `<task-id>` tag naming the agent (that
tag is the only part of the prompt read). The agent's description and prompt are never read.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vigil.analysis.records import Rec, clean_id, integer, iso, ms_between, read_records
from vigil.analysis.session import AGENT_TOOLS, Call, MainChain, _Reader

AGENT_FILE = re.compile(r"agent-([A-Za-z0-9_-]+)\.jsonl")
TASK_ID = re.compile(r"<task-id>([A-Za-z0-9_-]{1,64})</task-id>")


def read_subagents(path: Path, main: MainChain) -> tuple[list[dict[str, Any]], int]:
    """One entry per subagent file (spec §6.3 fields plus `by_tool`), in start order, and the
    number of Agent/Task calls matched to no file."""
    folder = path.with_suffix("") / "subagents"
    by_tool_use_id = {call.tool_use_id: call for call in main.calls if call.tool_use_id}
    by_agent_id = {call.agent_id: call for call in main.calls if call.agent_id}
    records_by_line = {rec.line: rec for rec in main.records}
    found: list[tuple[datetime | None, str, dict[str, Any]]] = []
    matched: set[int] = set()
    for file, agent_id in _agent_files(folder):
        try:
            records, source = read_records(file)
        except OSError:
            continue
        meta = _meta(folder / f"agent-{agent_id}.meta.json")
        call = by_tool_use_id.get(meta["tool_use_id"]) if meta["tool_use_id"] else None
        call = call or by_agent_id.get(agent_id)
        if call is not None:
            matched.add(call.n)
        reader = _Reader()
        for rec in records:
            reader.feed(rec)
        chain = reader.finish(records, source, agent_id)
        by_tool: dict[str, int] = {}
        for own in chain.calls:
            by_tool[own.tool] = by_tool.get(own.tool, 0) + 1
        models = list(dict.fromkeys(turn.model for turn in chain.turns))
        entry: dict[str, Any] = {
            "agent_id": agent_id,
            "file": f"subagents/{file.name}",
            "type": meta["type"],
            "model_requested": meta["model_requested"],
            "spawn_depth": meta["spawn_depth"],
            "shape": meta["shape"],
            "finished": meta["finished"],
            "models": models,
            "started_at": iso(chain.started_at),
            "ended_at": iso(chain.ended_at),
            "duration_ms": ms_between(chain.started_at, chain.ended_at),
            "turns": len(chain.turns),
            "input": sum(turn.input for turn in chain.turns),
            "output": sum(turn.output for turn in chain.turns),
            "cache_write": sum(turn.cache_write for turn in chain.turns),
            "cache_read": sum(turn.cache_read for turn in chain.turns),
            "tool_calls": len(chain.calls),
            "failed": sum(own.failed is True for own in chain.calls),
            "by_tool": by_tool,
            "spawn_call": call.n if call else None,
            "spawn_line": call.line if call else None,
            "reported": _reported(call, records_by_line, main.records, agent_id),
        }
        found.append((chain.started_at, file.name, entry))
    never = datetime.min.replace(tzinfo=UTC)
    found.sort(key=lambda item: (item[0] is None, item[0] or never, item[1]))
    unmatched = sum(call.tool in AGENT_TOOLS and call.n not in matched for call in main.calls)
    return [entry for _, _, entry in found], unmatched


def _agent_files(folder: Path) -> list[tuple[Path, str]]:
    """The subagent transcripts in `folder` with their agent ids, by name; none when the folder
    is missing or cannot be listed."""
    try:
        names = sorted(entry.name for entry in folder.iterdir())
    except OSError:
        return []
    files: list[tuple[Path, str]] = []
    for name in names:
        match = AGENT_FILE.fullmatch(name)
        if match is None or not (folder / name).is_file():
            continue
        agent_id = clean_id(match.group(1))
        if agent_id is not None:
            files.append((folder / name, agent_id))
    return files


def _meta(path: Path) -> dict[str, Any]:
    """The meta fields the analysis reads, each None when missing or of the wrong type."""
    meta: dict[str, Any] = {}
    try:
        loaded = json.loads(path.read_bytes().decode("utf-8", errors="replace"))
    except OSError, ValueError, RecursionError:
        loaded = None
    data: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    finished = data.get("finished")
    meta["type"] = clean_id(data.get("agentType"))
    meta["model_requested"] = clean_id(data.get("model"))
    meta["tool_use_id"] = clean_id(data.get("toolUseId"))
    meta["spawn_depth"] = integer(data.get("spawnDepth"))
    meta["shape"] = clean_id(data.get("requestShape"))
    meta["finished"] = finished if isinstance(finished, bool) else None
    return meta


def _reported(
    call: Call | None, records_by_line: dict[int, Rec], main_records: list[Rec], agent_id: str
) -> dict[str, int | None] | None:
    if call is not None and call.result_line is not None:
        result = records_by_line.get(call.result_line)
        outcome = result.data.get("toolUseResult") if result else None
        if isinstance(outcome, dict) and integer(outcome.get("totalTokens")) is not None:
            return {
                "total_tokens": integer(outcome.get("totalTokens")),
                "tool_uses": integer(outcome.get("totalToolUseCount")),
                "duration_ms": integer(outcome.get("totalDurationMs")),
            }
    for rec in main_records:
        attachment = rec.data.get("attachment")
        if rec.data.get("type") != "attachment" or not isinstance(attachment, dict):
            continue
        if attachment.get("type") != "queued_command":
            continue
        prompt, usage = attachment.get("prompt"), attachment.get("usage")
        if not isinstance(prompt, str) or not isinstance(usage, dict):
            continue
        tag = TASK_ID.search(prompt)
        if tag is not None and tag.group(1) == agent_id:
            return {
                "total_tokens": integer(usage.get("totalTokens")),
                "tool_uses": integer(usage.get("toolUses")),
                "duration_ms": integer(usage.get("durationMs")),
            }
    return None
