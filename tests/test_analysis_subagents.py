import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import (
    ANALYSIS_FIXTURES,
    ANALYSIS_PROJECT_DIR,
    COPY,
    FIXTURE_PROJECT_DIR,
    MAIN,
    freeze_tree,
    install_fixture_transcripts,
)
from vigil.analysis.session import read_main
from vigil.analysis.subagents import AGENT_FILE, TASK_ID, read_subagents

SUBAGENT_312 = "7bf4d32d-3526-48a2-9532-46c8ec375e87"


def subagents_of(path: Path) -> tuple[list[dict[str, Any]], int]:
    return read_subagents(path, read_main(path))


def unfrozen_copy(claude_home: Path) -> Path:
    """The analysis fixtures in `claude_home`, not yet frozen: the test changes them, then
    calls `freeze_tree(claude_home)`."""
    folder = claude_home / "projects" / ANALYSIS_PROJECT_DIR
    shutil.copytree(ANALYSIS_FIXTURES, folder, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    return folder


def test_main_subagents(analysis_home: Path) -> None:
    agents, unmatched = subagents_of(analysis_home / f"{MAIN}.jsonl")
    assert [agent["agent_id"] for agent in agents] == ["aaaa1111", "bbbb2222"]
    assert unmatched == 1
    a, b = agents
    assert a["file"] == "subagents/agent-aaaa1111.jsonl"
    assert a["type"] == "general-purpose"
    assert a["model_requested"] == "haiku"
    assert a["spawn_depth"] == 1
    assert a["finished"] is True
    assert a["models"] == ["claude-haiku-5-5"]
    assert a["turns"] == 2
    assert (a["input"], a["output"], a["cache_write"], a["cache_read"]) == (10, 20, 100, 1000)
    assert a["started_at"] == "2026-11-20T10:01:41.500000+00:00"
    assert a["ended_at"] == "2026-11-20T10:01:50.500000+00:00"
    assert a["duration_ms"] == 9000
    assert a["tool_calls"] == 2
    assert a["failed"] == 1
    assert a["by_tool"] == {"Read": 1, "Bash": 1}
    assert a["spawn_call"] == 10
    assert isinstance(a["spawn_line"], int)
    assert a["shape"] is None
    assert a["reported"] == {"total_tokens": 5000, "tool_uses": 2, "duration_ms": 9500}
    assert b["shape"] == "background"
    assert b["model_requested"] == "sonnet"
    assert b["models"] == ["claude-sonnet-5-5"]
    assert b["duration_ms"] == 4000
    assert b["spawn_call"] == 11
    assert b["reported"] == {"total_tokens": 3000, "tool_uses": 1, "duration_ms": 4000}


def test_spawn_line_is_the_call(analysis_home: Path) -> None:
    path = analysis_home / f"{MAIN}.jsonl"
    main = read_main(path)
    agents, _ = read_subagents(path, main)
    lines = {call.n: call.line for call in main.calls}
    assert [agent["spawn_line"] for agent in agents] == [lines[10], lines[11]]


def test_312_subagent(claude_home: Path) -> None:
    projects = install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    agents, unmatched = subagents_of(projects / FIXTURE_PROJECT_DIR / f"{SUBAGENT_312}.jsonl")
    assert unmatched == 0
    assert len(agents) == 1
    (agent,) = agents
    assert agent["type"] == "general-purpose"
    assert agent["shape"] == "background"
    assert agent["spawn_call"] is not None
    assert agent["turns"] >= 1
    assert agent["reported"] is None


def test_subagent_without_meta(claude_home: Path) -> None:
    folder = unfrozen_copy(claude_home)
    (folder / MAIN / "subagents" / "agent-aaaa1111.meta.json").unlink()
    (folder / MAIN / "subagents" / "agent-bbbb2222.meta.json").write_text("[1, 2]")
    freeze_tree(claude_home)
    agents, unmatched = subagents_of(folder / f"{MAIN}.jsonl")
    assert unmatched == 1
    for agent in agents:
        for key in ("type", "model_requested", "spawn_depth", "shape", "finished"):
            assert agent[key] is None
    assert [agent["spawn_call"] for agent in agents] == [10, 11]
    assert agents[0]["reported"] == {"total_tokens": 5000, "tool_uses": 2, "duration_ms": 9500}


def test_meta_wrong_types(claude_home: Path) -> None:
    folder = unfrozen_copy(claude_home)
    (folder / MAIN / "subagents" / "agent-aaaa1111.meta.json").write_text(
        '{"agentType": 5, "model": ["x"], "spawnDepth": "1", "finished": "yes", "toolUseId": 3}'
    )
    freeze_tree(claude_home)
    agents, _ = subagents_of(folder / f"{MAIN}.jsonl")
    a = agents[0]
    assert (a["type"], a["model_requested"], a["spawn_depth"], a["finished"]) == (
        None,
        None,
        None,
        None,
    )
    assert a["spawn_call"] == 10  # matched by the agent id instead


def test_no_subagent_folder(analysis_home: Path) -> None:
    agents, unmatched = subagents_of(analysis_home / f"{COPY}.jsonl")
    assert agents == []
    assert unmatched == 0


@pytest.mark.parametrize(
    "name",
    ["agent-..x.jsonl", "agent-.jsonl", "agent-a b.jsonl", "notes.jsonl", "agent-cc.jsonl.bak"],
)
def test_bad_file_names_ignored(claude_home: Path, name: str) -> None:
    folder = unfrozen_copy(claude_home)
    subagents = folder / MAIN / "subagents"
    shutil.copy(subagents / "agent-aaaa1111.jsonl", subagents / name)
    freeze_tree(claude_home)
    agents, _ = subagents_of(folder / f"{MAIN}.jsonl")
    assert [agent["agent_id"] for agent in agents] == ["aaaa1111", "bbbb2222"]


def test_unmatched_file(claude_home: Path) -> None:
    folder = unfrozen_copy(claude_home)
    subagents = folder / MAIN / "subagents"
    shutil.copy(subagents / "agent-bbbb2222.jsonl", subagents / "agent-cccc3333.jsonl")
    freeze_tree(claude_home)
    agents, unmatched = subagents_of(folder / f"{MAIN}.jsonl")
    assert unmatched == 1
    extra = next(agent for agent in agents if agent["agent_id"] == "cccc3333")
    assert extra["spawn_call"] is None
    assert extra["spawn_line"] is None
    assert extra["reported"] is None
    assert extra["type"] is None


def test_patterns() -> None:
    assert AGENT_FILE.fullmatch("agent-a6baffeca9ef6541c.jsonl")
    assert not AGENT_FILE.fullmatch("agent-a/b.jsonl")
    assert TASK_ID.search("<task-id>bbbb2222</task-id>")
    assert not TASK_ID.search("<task-id>" + "a" * 65 + "</task-id>")
    assert not TASK_ID.search("<task-id>a b</task-id>")
