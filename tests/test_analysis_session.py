import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import (
    COPY,
    FIXTURE_PROJECT_DIR,
    FIXTURE_TRANSCRIPTS,
    MAIN,
    T0,
    install_fixture_transcripts,
)
from vigil.analysis.session import MainChain, read_main
from vigil.review.numbers import compute_numbers

USAGE_PROJECT_DIR = "-home-user-src-usage-repo"
SESSION_FIXTURES = [
    *(f"2.1.312/{p.name}" for p in sorted((FIXTURE_TRANSCRIPTS / "2.1.312").glob("*.jsonl"))),
    "handmade/usage.jsonl",
    MAIN,
    COPY,
]


@pytest.fixture
def projects(claude_home: Path) -> Path:
    """The real fixtures and `usage.jsonl` in `claude_home` (frozen by `tree`)."""
    projects = install_fixture_transcripts(claude_home)
    (projects / USAGE_PROJECT_DIR).mkdir()
    shutil.copy(FIXTURE_TRANSCRIPTS / "handmade" / "usage.jsonl", projects / USAGE_PROJECT_DIR)
    return projects


@pytest.fixture
def tree(projects: Path, analysis_home: Path) -> Path:
    """Every session fixture, in a read-only Claude home. Returns its `projects` folder."""
    return projects


def locate(projects: Path, key: str) -> Path:
    if key.startswith("2.1.312/"):
        return projects / FIXTURE_PROJECT_DIR / key.removeprefix("2.1.312/")
    if key == "handmade/usage.jsonl":
        return projects / USAGE_PROJECT_DIR / "usage.jsonl"
    return projects / "-home-user-src-retro-repo" / f"{key}.jsonl"


@pytest.fixture
def main(analysis_home: Path) -> MainChain:
    return read_main(analysis_home / f"{MAIN}.jsonl")


def line_of(path: Path, uuid: str) -> int:
    for number, line in enumerate(path.read_bytes().split(b"\n"), start=1):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("uuid") == uuid:
            return number
    raise AssertionError(uuid)


@pytest.mark.parametrize("key", SESSION_FIXTURES)
def test_turns_agree_with_numbers(tree: Path, key: str) -> None:
    path = locate(tree, key)
    chain = read_main(path)
    numbers = compute_numbers(path, [])
    assert len(chain.turns) == len(numbers.turns)
    assert [(t.input, t.output, t.cache_write, t.cache_read) for t in chain.turns] == [
        (t.input, t.output, t.cache_write, t.cache_read) for t in numbers.turns
    ]
    totals = numbers.totals
    assert sum(t.input for t in chain.turns) == totals.input
    assert sum(t.output for t in chain.turns) == totals.output
    assert sum(t.cache_write for t in chain.turns) == totals.cache_write
    assert sum(t.cache_read for t in chain.turns) == totals.cache_read
    if key == MAIN:
        assert len(chain.turns) == 17
        assert (totals.input, totals.output, totals.cache_write, totals.cache_read) == (
            170,
            340,
            1700,
            17000,
        )


def test_main_chain(main: MainChain, analysis_home: Path) -> None:
    assert main.session_id == MAIN
    assert main.versions == ["2.1.325"]
    assert main.started_at == T0
    assert main.ended_at == T0 + timedelta(seconds=134)
    assert main.source.skipped_lines == 1
    assert main.source.partial_last_line is True
    assert all(r.data.get("isSidechain") is not True for r in main.records)


def test_prompts(main: MainChain, analysis_home: Path) -> None:
    exchanges = main.exchanges
    assert len(exchanges) == 5
    assert [e.n for e in exchanges] == [1, 2, 3, 4, 5]
    # The interrupt marker (i1), the isMeta record (m1) and the compaction summary (cs1) are
    # not prompts.
    assert [e.uuid for e in exchanges] == ["p1", "p2", "p3", "p4", "p5"]
    assert [e.source for e in exchanges] == ["typed", "typed", "typed", "system", "queued"]
    assert [e.origin for e in exchanges] == [
        "human",
        "human",
        "human",
        "task_notification",
        "human",
    ]
    assert [e.from_author for e in exchanges] == [True, True, True, False, True]
    assert [e.slash_command for e in exchanges] == [None, "/retro", None, None, None]
    path = analysis_home / f"{MAIN}.jsonl"
    assert [e.line for e in exchanges] == [line_of(path, f"p{n}") for n in range(1, 6)]
    assert exchanges[0].at == T0
    assert exchanges[3].at == T0 + timedelta(seconds=130)
    assert [e.turns for e in exchanges] == [5, 4, 6, 1, 1]
    assert [e.tool_calls for e in exchanges] == [5, 4, 5, 0, 0]
    assert [e.tool_failures for e in exchanges] == [1, 0, 2, 0, 0]
    assert [e.output for e in exchanges] == [100, 80, 120, 20, 20]
    assert [e.cache_read for e in exchanges] == [5000, 4000, 6000, 1000, 1000]


def test_exchange_times(main: MainChain) -> None:
    exchanges = main.exchanges
    assert [e.active_ms for e in exchanges] == [15000, 10000, 18000, 1000, 1000]
    assert [e.active_source for e in exchanges] == [
        "recorded",
        "derived",
        "recorded",
        "recorded",
        "recorded",
    ]
    assert [e.tool_ms for e in exchanges] == [8000, 6500, 12500, 0, 0]
    assert [e.model_ms for e in exchanges] == [7000, 3500, 5500, 1000, 1000]
    assert [e.idle_after_ms for e in exchanges] == [60000, 15000, 12000, 2000, None]
    assert [e.idle_kind for e in exchanges] == ["author", "author", "background", "author", None]


def test_calls(main: MainChain, analysis_home: Path) -> None:
    calls = main.calls
    assert len(calls) == 14
    assert [c.n for c in calls] == list(range(1, 15))
    by_n = {c.n: c for c in calls}
    assert [c.n for c in calls if c.failed is True] == [3, 12, 14]
    assert [c.n for c in calls if c.denied] == [8, 9]
    assert (by_n[8].denial_kind, by_n[9].denial_kind) == ("automode-blocked", "user-rejected")
    assert by_n[8].failed is False and by_n[9].failed is False
    assert (by_n[8].denial_category, by_n[9].denial_category) == ("unauthorized_access", None)
    assert by_n[1].decision == ("accept", "config", "classifier")
    assert by_n[8].decision == ("reject", "config", "classifier")
    assert by_n[9].decision == ("reject", "user", "unknown")
    assert [c.n for c in calls if c.background] == [11, 13]
    assert [c.n for c in calls if c.timed_out] == [14]
    assert [c.n for c in calls if c.interrupted] == []
    assert [c.n for c in calls if c.repeat_after_failure] == [4]
    assert [(c.n, c.repeat_of) for c in calls if c.repeat_of is not None] == [(5, 2)]
    assert by_n[1].duration_ms == 2000
    assert by_n[1].result_chars == 40
    assert by_n[2].duration_ms == 4000
    assert by_n[2].result_chars == 100
    assert by_n[2].failed is None
    assert by_n[1].failed is False
    assert by_n[1].tool == "Bash" and by_n[2].tool == "Read"
    assert by_n[7].tool == "mcp__fixture__echo"
    assert by_n[1].tool_use_id == "toolu_C1"
    assert by_n[1].at == T0 + timedelta(seconds=3)
    path = analysis_home / f"{MAIN}.jsonl"
    assert by_n[1].line == line_of(path, "a1-2")
    assert by_n[1].result_line == line_of(path, "r1")
    assert [c.turn for c in calls] == [1, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    assert [c.exchange for c in calls] == [1] * 5 + [2] * 4 + [3] * 5
    assert [by_n[n].agent_id for n in (10, 11, 12)] == ["aaaa1111", "bbbb2222", None]
    assert by_n[1].agent_id is None


def test_turn_fields(main: MainChain, analysis_home: Path) -> None:
    turns = {t.n: t for t in main.turns}
    assert [t.n for t in main.turns] == list(range(1, 18))
    for n in range(6, 10):
        assert turns[n].model == "claude-opus-5-5"
        assert turns[n].requested_model == "claude-sonnet-5-5"
        assert turns[n].effort == "high"
    for n in (*range(1, 6), *range(10, 18)):
        assert turns[n].model == turns[n].requested_model == "claude-sonnet-5-5"
        assert turns[n].effort == "medium"
    assert turns[1].thinking_ms == 1500
    assert turns[2].thinking_ms is None
    assert turns[1].tool_calls == 2
    assert turns[1].message_id == "msg_T1"
    assert turns[1].at == T0 + timedelta(seconds=2)
    assert turns[1].line == line_of(analysis_home / f"{MAIN}.jsonl", "a1-1")
    assert turns[1].stop_reason == "tool_use"
    assert turns[5].stop_reason == "end_turn"
    assert turns[6].skill == "retro"
    assert turns[7].skill == "fixture-skill"
    assert turns[8].mcp_server == "fixture"
    assert turns[9].plugin == "fixture-plugin"
    assert [t.n for t in main.turns if t.skill or t.mcp_server or t.plugin] == [6, 7, 8, 9]
    assert (turns[1].input, turns[1].output, turns[1].cache_write, turns[1].cache_read) == (
        10,
        20,
        100,
        1000,
    )
    assert [t.exchange for t in main.turns] == [1] * 5 + [2] * 4 + [3] * 6 + [4, 5]
    # The API-error record (no usage) is not a turn.
    assert "<synthetic>" not in {t.model for t in main.turns}


def test_copy(analysis_home: Path) -> None:
    chain = read_main(analysis_home / f"{COPY}.jsonl")
    assert chain.session_id == COPY
    assert len(chain.turns) == 10
    assert [e.uuid for e in chain.exchanges] == ["p1", "p2", "p6"]
    assert chain.exchanges[1].idle_after_ms == 3600_000 - 85_000
    assert chain.source.partial_last_line is False


def test_partial_last_line_ignored(analysis_home: Path, tmp_path: Path) -> None:
    data = (analysis_home / f"{MAIN}.jsonl").read_bytes()
    record = {
        "type": "assistant",
        "uuid": "a99-1",
        "timestamp": "2026-11-20T10:02:20.000Z",
        "message": {
            "id": "msg_T99",
            "model": "claude-sonnet-5-5",
            "content": [{"type": "text", "text": "x"}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    }
    copy = tmp_path / "running.jsonl"
    # MAIN's complete lines, then a whole, valid record still waiting for its newline.
    copy.write_bytes(data[: data.rfind(b"\n") + 1] + json.dumps(record).encode())
    chain = read_main(copy)
    assert len(chain.turns) == 17
    assert chain.source.partial_last_line is True
    assert len(compute_numbers(copy, []).turns) == 18  # the record itself is valid


MUTATIONS: list[tuple[str, tuple[str | int, ...], Any]] = [
    ("a1-2", ("message",), []),
    ("a2-1", ("message", "usage"), [1]),
    ("a3-1", ("message", "content"), 7),
    ("r4", ("message", "content"), 7),
    ("p1", ("timestamp",), 12),
    ("a1-3", ("message", "content", 0), "x"),
    ("a4-1", ("message", "content", 0, "input"), "x"),
    ("r10", ("toolUseResult",), "x"),
    ("r1", ("permissionDecision",), "x"),
    ("s1", ("durationMs",), "x"),
    ("p2", ("promptSource",), 5),
]


@pytest.mark.parametrize(
    ("uuid", "where", "value"), MUTATIONS, ids=[".".join(map(str, m[1])) for m in MUTATIONS]
)
def test_wrong_types_cost_one_record(
    analysis_home: Path, tmp_path: Path, uuid: str, where: tuple[str | int, ...], value: Any
) -> None:
    lines = (analysis_home / f"{MAIN}.jsonl").read_bytes().split(b"\n")
    index = line_of(analysis_home / f"{MAIN}.jsonl", uuid) - 1
    record = json.loads(lines[index])
    target = record
    for step in where[:-1]:
        target = target[step]
    target[where[-1]] = value
    lines[index] = json.dumps(record).encode()
    path = tmp_path / f"{MAIN}.jsonl"
    path.write_bytes(b"\n".join(lines))
    chain = read_main(path)
    assert len(chain.turns) >= 16
    assert len(chain.exchanges) == 5
    assert len(chain.calls) >= 13


def test_312_fixture_derived(tree: Path) -> None:
    chain = read_main(locate(tree, "2.1.312/c8232e85-1b73-42a7-b6af-192de6b33a26.jsonl"))
    [exchange] = chain.exchanges
    assert exchange.source == "unknown"
    assert exchange.origin == "sdk"
    assert exchange.from_author is True
    assert exchange.slash_command == "/greet"
    assert exchange.active_source == "derived"
    assert exchange.active_ms == 7736  # 15:07:52.710 to the last assistant record at 15:08:00.446
    assert exchange.idle_after_ms is None and exchange.idle_kind is None
    assert [c.tool for c in chain.calls] == ["Bash", "Read", "Skill"]
    assert chain.versions == ["2.1.312"]
