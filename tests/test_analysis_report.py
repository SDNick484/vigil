import copy
import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import (
    ANALYSIS_FIXTURES,
    ANALYSIS_PROJECT_DIR,
    COPY,
    FIXTURE_TRANSCRIPTS,
    MAIN,
    T0,
    freeze_tree,
    install_fixture_transcripts,
)
from vigil.analysis import DETAIL_KEYS, FORMAT, analyze_session, summary_of
from vigil.analysis.report import AGENTS, LISTED, TOP, check_report

FIXTURES_312 = sorted(p.name for p in (FIXTURE_TRANSCRIPTS / "2.1.312").glob("*.jsonl"))
MARK = "LEAK-MARKER"


@pytest.fixture
def report(analysis_home: Path) -> dict[str, Any]:
    return analyze_session(analysis_home / f"{MAIN}.jsonl")


def line_of(path: Path, uuid: str) -> int:
    for number, line in enumerate(path.read_bytes().split(b"\n"), start=1):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("uuid") == uuid:
            return number
    raise AssertionError(uuid)


def test_summary_values(report: dict[str, Any], analysis_home: Path) -> None:
    assert report["format"] == FORMAT == 1
    assert report["session_id"] == MAIN
    assert report["claude_versions"] == ["2.1.325"]
    assert report["source"]["skipped_lines"] == 1
    assert report["source"]["partial_last_line"] is True
    assert report["source"]["subagent_files"] == 2
    assert report["span"]["wall_ms"] == 134000
    time = report["time"]
    assert time["active_ms"] == 45000
    assert time["model_ms"] == 18000
    assert time["tool_ms"] == 27000
    assert time["idle_author_ms"] == 77000
    assert time["idle_background_ms"] == 12000
    assert time["idle_unknown_ms"] == 0
    assert time["active_source"] == "mixed"
    assert time["thinking_ms"] == 1500
    assert time["longest_idle"][0] == {
        "after_exchange": 1,
        "ms": 60000,
        "kind": "author",
        "line": line_of(analysis_home / f"{MAIN}.jsonl", "p2"),
    }
    prompts = report["prompts"]
    assert prompts["total"] == 5
    assert prompts["from_author"] == 4
    assert prompts["by_source"] == {"typed": 3, "queued": 1, "system": 1}
    assert prompts["by_origin"] == {"human": 4, "task_notification": 1}
    assert prompts["slash_commands"] == {"/retro": 1}
    turns = report["turns"]
    assert turns["total"] == 17
    assert {model: entry["turns"] for model, entry in turns["by_model"].items()} == {
        "claude-sonnet-5-5": 13,
        "claude-opus-5-5": 4,
    }
    assert turns["by_model"]["claude-opus-5-5"]["output"] == 80
    assert turns["by_effort"] == {"medium": 13, "high": 4}
    assert turns["model_changes"] == 2
    assert turns["requested_model_mismatch"] == 4
    assert turns["stop_reasons"] == {"tool_use": 13, "end_turn": 4}
    tokens = report["tokens"]
    assert tokens["main"]["input"] == 170
    assert tokens["main"]["cache_hit_share"] == pytest.approx(17000 / 18870)
    assert tokens["subagents"] == {
        "input": 15,
        "output": 30,
        "cache_write": 150,
        "cache_read": 1500,
    }
    assert tokens["by_skill"] == {
        "retro": {"turns": 1, "output": 20},
        "fixture-skill": {"turns": 1, "output": 20},
    }
    assert tokens["by_mcp_server"] == {"fixture": {"turns": 1, "output": 20}}
    assert tokens["by_plugin"] == {"fixture-plugin": {"turns": 1, "output": 20}}
    tools = report["tools"]
    assert (tools["calls"], tools["failed"], tools["denied"], tools["background"]) == (14, 3, 2, 2)
    assert tools["repeats_after_failure"] == 1
    assert tools["exact_repeats"] == 1
    bash = tools["by_name"]["Bash"]
    assert bash["calls"] == 6
    assert bash["failed"] == 2
    assert bash["denied"] == 1
    # Foreground Bash calls with a duration: 1, 3, 4, 8 and 14 (13 ran in the background).
    assert bash["duration_ms"] == {"total": 7000, "p50": 2000, "max": 2000}
    assert bash["result_chars"] == {"total": 190, "max": 40}
    assert bash["repeats_after_failure"] == 1
    assert tools["slowest"][0]["call"] == 10
    assert tools["slowest"][0]["ms"] == 10000
    assert tools["largest"][0] == {
        "call": 2,
        "tool": "Read",
        "chars": 100,
        "line": tools["largest"][0]["line"],
    }
    assert [(f["call"], f["kind"]) for f in tools["failures"]] == [
        (3, "failed"),
        (8, "denied"),
        (9, "denied"),
        (12, "failed"),
        (14, "timed_out"),
    ]
    assert report["mcp"] == {
        "fixture": {
            "calls": 1,
            "failed": 0,
            "duration_ms": {"total": 1000},
            "tools": {"mcp__fixture__echo": 1},
        }
    }
    assert report["skills"]["fixture-skill"] == {"invocations": 1, "turns": 1, "output": 20}
    assert report["skills"]["retro"] == {"invocations": 0, "turns": 1, "output": 20}
    subagents = report["subagents"]
    assert subagents["count"] == 2
    assert subagents["unmatched_calls"] == 1
    assert subagents["by_model"] == {"claude-haiku-5-5": 1, "claude-sonnet-5-5": 1}
    assert subagents["by_type"] == {"general-purpose": 2}
    assert subagents["agents_omitted"] == 0
    assert [agent["agent_id"] for agent in subagents["agents"]] == ["aaaa1111", "bbbb2222"]
    assert all("by_tool" not in agent for agent in subagents["agents"])
    assert report["hooks"]["seen"] is True
    assert report["permissions"]["denied"] == 2
    assert report["interrupts"]["count"] == 1
    assert report["errors"]["timeouts"] == 1
    assert report["compactions"]["count"] == 1
    assert [p["number"] for p in report["outcomes"]["pull_requests"]] == [7]
    assert report["reported"]["cost_usd"] == 1.5
    assert report["exchanges"]["total"] == 5
    assert report["exchanges"]["longest"][0]["n"] == 3
    assert report["exchanges"]["longest"][0] == report["exchange_list"][2]


def test_detail_lists(report: dict[str, Any]) -> None:
    assert [len(report[key]) for key in DETAIL_KEYS] == [5, 17, 14, 2, 4]
    assert report["agent_list"][0]["by_tool"] == {"Read": 1, "Bash": 1}
    summary = summary_of(report)
    assert not set(DETAIL_KEYS) & set(summary)
    assert set(summary) | set(DETAIL_KEYS) == set(report)
    assert summary["subagents"] == report["subagents"]
    exchange = report["exchange_list"][1]
    assert exchange["n"] == 2
    assert exchange["uuid"] == "p2"
    assert exchange["slash_command"] == "/retro"
    assert exchange["active_source"] == "derived"
    assert exchange["idle_kind"] == "author"
    assert set(exchange) == {
        "n",
        "uuid",
        "at",
        "source",
        "origin",
        "from_author",
        "slash_command",
        "turns",
        "tool_calls",
        "tool_failures",
        "input",
        "output",
        "cache_write",
        "cache_read",
        "active_ms",
        "active_source",
        "model_ms",
        "tool_ms",
        "idle_after_ms",
        "idle_kind",
        "line",
    }
    turn = report["turn_list"][5]
    assert (turn["n"], turn["message_id"], turn["skill"], turn["exchange"]) == (
        6,
        "msg_T6",
        "retro",
        2,
    )
    call = report["call_list"][7]
    assert (call["n"], call["tool_use_id"], call["denied"], call["denial_kind"]) == (
        8,
        "toolu_C8",
        True,
        "automode-blocked",
    )
    assert call["result_line"] > call["line"]
    events = report["event_list"]
    assert [event["kind"] for event in events] == [
        "interrupt",
        "compaction",
        "pull_request",
        "pull_request",
    ]
    assert [event["line"] for event in events] == sorted(event["line"] for event in events)
    assert events[0]["uuid"] == "i1"
    assert events[2] == {
        "kind": "pull_request",
        "uuid": None,
        "at": "2026-11-20T10:02:14.000000+00:00",
        "line": events[2]["line"],
        "repository": "example-org/example-repo",
        "number": 7,
    }
    assert "repository" not in events[0]


@pytest.fixture
def every_session(claude_home: Path) -> list[Path]:
    """MAIN, COPY and every 2.1.312 fixture, in one frozen Claude home."""
    projects = install_fixture_transcripts(claude_home)
    folder = projects / ANALYSIS_PROJECT_DIR
    shutil.copytree(ANALYSIS_FIXTURES, folder, ignore=shutil.ignore_patterns("*.py"))
    freeze_tree(claude_home)
    return [
        folder / f"{MAIN}.jsonl",
        folder / f"{COPY}.jsonl",
        *(next(projects.glob(f"*/{name}")) for name in FIXTURES_312),
    ]


def test_no_content_anywhere(every_session: list[Path]) -> None:
    for path in every_session:
        report = analyze_session(path)
        assert MARK not in json.dumps(report), path.name
        assert check_report(report) == [], path.name
        assert check_report(summary_of(report)) == [], path.name


def test_check_report_catches(report: dict[str, Any]) -> None:
    assert check_report(report) == []

    renamed = copy.deepcopy(report)
    renamed["tools"]["by_names"] = {"Bash": "The LEAK-MARKER sentence someone typed."}
    del renamed["tools"]["by_name"]
    assert check_report(renamed) == ["$.tools.by_names"]

    sentence = copy.deepcopy(report)
    sentence["tools"]["by_name"]["Bash"] = "The LEAK-MARKER sentence someone typed."
    assert check_report(sentence) == ["$.tools.by_name.Bash"]

    url = copy.deepcopy(report)
    url["outcomes"]["pull_requests"][0]["url"] = "https://example.com/x"
    assert check_report(url) == ["$.outcomes.pull_requests[0].url"]

    file = copy.deepcopy(report)
    file["agent_list"][0]["file"] = "../x.jsonl"
    assert check_report(file) == ["$.agent_list[0].file"]


@pytest.mark.parametrize(
    ("change", "path"),
    [
        (lambda r: r.update(prompt_text="hello"), "$.prompt_text"),
        (lambda r: r["time"].update(active_source="a\nb"), "$.time.active_source"),
        (lambda r: r["turn_list"][0].update(model="m" * 201), "$.turn_list[0].model"),
        (lambda r: r["span"].update(started_at="yesterday"), "$.span.started_at"),
        (lambda r: r["mcp"].update({"bad\x1bname": {}}), "$.mcp.bad\x1bname"),
        (lambda r: r["mcp"]["fixture"]["tools"].update({" x": 1}), "$.mcp.fixture.tools. x"),
        (lambda r: r["exchange_list"][0].update(n=b"1"), "$.exchange_list[0].n"),
        (
            lambda r: r["outcomes"]["pull_requests"][0].update(repository="a b"),
            "$.outcomes.pull_requests[0].repository",
        ),
        (lambda r: r["agent_list"][0]["models"].append("x\u202ey"), "$.agent_list[0].models[1]"),
    ],
)
def test_check_report_kinds(report: dict[str, Any], change: Any, path: str) -> None:
    changed = copy.deepcopy(report)
    change(changed)
    assert check_report(changed) == [path]


def test_check_report_only_strings_carry_content(report: dict[str, Any]) -> None:
    changed = copy.deepcopy(report)
    changed["call_list"][0]["tool_use_id"] = 7  # a wrong type, but not content
    assert check_report(changed) == []


def test_check_report_not_an_object() -> None:
    assert check_report("text") == ["$"]
    assert check_report({"format": 1}) == []


def test_summary_is_small(report: dict[str, Any]) -> None:
    assert len(json.dumps(summary_of(report), separators=(",", ":"))) < 16_000


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def capped_session(claude_home: Path) -> Path:
    """A transcript with 30 denied calls and 30 compactions, and 60 subagent files whose tokens
    rise as their start times fall."""
    folder = claude_home / "projects" / "-home-user-src-retro-repo"
    session = "77777777-7777-4777-8777-777777777777"
    records: list[dict[str, Any]] = [
        {
            "type": "user",
            "uuid": "p1",
            "timestamp": at(0),
            "sessionId": session,
            "promptSource": "typed",
            "message": {"role": "user", "content": f"{MARK} go"},
        }
    ]
    usage = {"input_tokens": 1, "output_tokens": 1}
    for n in range(1, 31):
        block = {"type": "tool_use", "id": f"toolu_{n}", "name": "Bash", "input": {"n": n}}
        records.append(
            {
                "type": "assistant",
                "uuid": f"a{n}",
                "timestamp": at(n),
                "message": {"id": f"msg_{n}", "model": "m", "content": [block], "usage": usage},
            }
        )
        result = {"type": "tool_result", "tool_use_id": f"toolu_{n}", "content": MARK}
        records.append(
            {
                "type": "user",
                "uuid": f"r{n}",
                "timestamp": at(n + 0.5),
                "message": {"role": "user", "content": [result]},
                "toolDenialKind": "permission-rule",
                "permissionDecision": {"decision": "reject", "source": "config"},
            }
        )
    for n in range(1, 31):
        records.append(
            {
                "type": "system",
                "subtype": "compact_boundary",
                "uuid": f"c{n}",
                "timestamp": at(100 + n),
                "compactMetadata": {"trigger": "manual", "preTokens": n},
            }
        )
    folder.mkdir(parents=True)
    path = folder / f"{session}.jsonl"
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    subagents = folder / session / "subagents"
    subagents.mkdir(parents=True)
    for n in range(1, 61):
        turn = {
            "type": "assistant",
            "isSidechain": True,
            "uuid": f"s{n}",
            "timestamp": at(200 - n),
            "message": {
                "id": f"msg_s{n}",
                "model": "m",
                "content": [],
                "usage": {"output_tokens": n},
            },
        }
        (subagents / f"agent-x{n:03d}.jsonl").write_text(json.dumps(turn) + "\n")
    freeze_tree(claude_home)
    return path


def test_caps(claude_home: Path) -> None:
    report = analyze_session(capped_session(claude_home))
    subagents = report["subagents"]
    assert subagents["count"] == 60
    assert len(subagents["agents"]) == AGENTS == 50
    assert subagents["agents_omitted"] == 10
    kept = [agent["agent_id"] for agent in subagents["agents"]]
    assert kept == [f"x{n:03d}" for n in range(60, 10, -1)]  # the 50 largest, in start order
    assert len(report["agent_list"]) == 60
    assert report["permissions"]["denied"] == 30
    assert len(report["permissions"]["denials"]) == LISTED == 20
    assert report["compactions"]["count"] == 30
    assert len(report["compactions"]["entries"]) == LISTED
    assert len(report["tools"]["failures"]) == LISTED
    assert len(report["tools"]["slowest"]) == TOP
    assert len(report["event_list"]) == 30
    assert check_report(report) == []


def test_seen_false_and_nulls(claude_home: Path) -> None:
    projects = install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    report = analyze_session(next(projects.glob("*/7fb815ab-*.jsonl")))
    for section in ("hooks", "interrupts", "compactions", "outcomes", "errors"):
        assert report[section] == {"seen": False}, section
    assert report["time"]["thinking_ms"] is None
    assert report["tools"]["calls"] == 0
    assert report["tools"]["slowest"] == []
    assert report["time"]["active_source"] == "derived"
    assert report["subagents"]["count"] == 0
    assert report["tokens"]["subagents"] == {
        "input": 0,
        "output": 0,
        "cache_write": 0,
        "cache_read": 0,
    }


def test_unreadable(analysis_home: Path) -> None:
    with pytest.raises(OSError):
        analyze_session(analysis_home / "nosuch.jsonl")


SPARSE_MUTATIONS: list[tuple[str, tuple[str, ...], Any]] = [
    ("h1", ("attachment",), "x"),
    ("h2", ("attachment", "durationMs"), "30"),
    ("h3", ("attachment", "exitCode"), [2]),
    ("s2", ("pendingBackgroundAgentCount",), "1"),
    ("s3", ("hookInfos",), "x"),
    ("s3", ("hookErrors",), 3),
    ("s3", ("hookCount",), None),
    ("h4", ("attachment", "usage"), [1]),
    ("h4", ("attachment", "prompt"), 5),
    ("s5", ("compactMetadata",), 5),
    ("e1", ("error",), ["x"]),
    ("s6", ("subtype",), 7),
    ("type:permission-mode", ("permissionMode",), {"mode": "auto"}),
    ("type:pr-link", ("prUrl",), ["https://github.com/a/b/pull/1"]),
    ("type:pr-link", ("timestamp",), 5),
    ("type:cost-state", ("modelUsage",), [1]),
    ("type:cost-state", ("totalCostUSD",), True),
]


def find_record(lines: list[bytes], which: str) -> tuple[int, dict[str, Any]]:
    """The index and record of the line whose `uuid` is `which`, or the first line of type
    `X` for `which` "type:X"."""
    for index, line in enumerate(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        key = f"type:{record.get('type')}" if which.startswith("type:") else record.get("uuid")
        if key == which:
            return index, record
    raise AssertionError(which)


@pytest.mark.parametrize(
    ("which", "where", "value"),
    SPARSE_MUTATIONS,
    ids=[f"{m[0]}.{'.'.join(m[1])}" for m in SPARSE_MUTATIONS],
)
def test_wrong_types_in_sparse_records(
    claude_home: Path, which: str, where: tuple[str, ...], value: Any
) -> None:
    lines = (ANALYSIS_FIXTURES / f"{MAIN}.jsonl").read_bytes().split(b"\n")
    index, record = find_record(lines, which)
    target = record
    for step in where[:-1]:
        target = target[step]
    target[where[-1]] = value
    lines[index] = json.dumps(record).encode()
    folder = claude_home / "projects" / ANALYSIS_PROJECT_DIR
    shutil.copytree(ANALYSIS_FIXTURES, folder, ignore=shutil.ignore_patterns("*.py"))
    (folder / f"{MAIN}.jsonl").write_bytes(b"\n".join(lines))
    freeze_tree(claude_home)
    report = analyze_session(folder / f"{MAIN}.jsonl")
    assert report["turns"]["total"] == 17
    assert report["tools"]["calls"] == 14
    assert check_report(report) == []


def test_hostile_names(claude_home: Path) -> None:
    hostile = "\x1b[31m" + "x" * 10_000 + "‮\n"
    tool = {"type": "tool_use", "id": f"toolu_{hostile}", "name": f"mcp__{hostile}__{hostile}"}
    records: list[dict[str, Any]] = [
        {"type": "user", "uuid": hostile, "promptSource": hostile, "message": {"content": "go"}},
        {
            "type": "assistant",
            "uuid": "a1",
            "effort": hostile,
            "attributionSkill": hostile,
            "message": {"id": hostile, "model": hostile, "content": [tool], "usage": {}},
        },
        {"type": "attachment", "attachment": {"type": "hook_x", "hookEvent": hostile}},
        {"type": "permission-mode", "permissionMode": hostile},
        {"type": "assistant", "isApiErrorMessage": True, "error": hostile, "message": {}},
        {"type": "system", "subtype": f"model_refusal_{hostile}"},
        {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": hostile}},
        {"type": "cost-state", "modelUsage": {hostile: {"costUSD": 1}}},
    ]
    folder = claude_home / "projects" / ANALYSIS_PROJECT_DIR
    folder.mkdir(parents=True)
    path = folder / "88888888-8888-4888-8888-888888888888.jsonl"
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    freeze_tree(claude_home)
    report = analyze_session(path)
    assert check_report(report) == []
    text = json.dumps(report, ensure_ascii=False)
    assert "\x1b" not in text
    assert "‮" not in text
    assert "x" * 201 not in text
    assert report["call_list"][0]["tool"] == "mcp__[31m" + "x" * 191
    assert list(report["mcp"]) == ["[31m" + "x" * 191]  # from the cleaned tool name


def test_call_skill(report: dict[str, Any]) -> None:
    """A `Skill` call carries the skill it invoked (the project report counts invocations in a
    window from it); every other call has none."""
    skills = {call["n"]: call["skill"] for call in report["call_list"] if call["skill"]}
    assert skills == {6: "fixture-skill"}
    assert report["call_list"][5]["tool"] == "Skill"
