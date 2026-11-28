import json
from pathlib import Path

import pytest

from tests.conftest import FIXTURE_TRANSCRIPTS, MAIN, freeze_tree, install_fixture_transcripts
from vigil.analysis.session import MainChain, read_main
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

FIXTURES_312 = sorted(p.name for p in (FIXTURE_TRANSCRIPTS / "2.1.312").glob("*.jsonl"))
PULL = "https://github.com/example-org/example-repo/pull/7"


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


def test_hooks(main: MainChain) -> None:
    section = hooks(main)
    assert section["seen"] is True
    assert section["by_hook"] == [
        {
            "event": "PostToolUse",
            "name": "PostToolUse:Bash",
            "count": 2,
            "duration_ms": {"total": 80, "max": 50},
            "nonzero_exits": 1,
        },
        {
            "event": "SessionStart",
            "name": "SessionStart",
            "count": 1,
            "duration_ms": {"total": None, "max": None},
            "nonzero_exits": 0,
        },
    ]
    assert section["stop"] == {
        "summaries": 1,
        "hooks": 1,
        "duration_ms": {"total": 7},
        "errors": 1,
        "blocked": 1,
    }


def test_permissions(main: MainChain) -> None:
    section = permissions(main)
    assert section["seen"] is True
    assert section["modes"] == {"auto": 2, "plan": 1}
    assert section["changes"] == 2
    assert section["denied"] == 2
    assert [(d["call"], d["tool"], d["kind"], d["category"]) for d in section["denials"]] == [
        (8, "Bash", "automode-blocked", "unauthorized_access"),
        (9, "Write", "user-rejected", None),
    ]
    lines = {call.n: call.result_line for call in main.calls}
    assert [d["line"] for d in section["denials"]] == [lines[8], lines[9]]
    decisions = {
        (d["decision"], d["source"], d["reason_type"]): d["count"] for d in section["decisions"]
    }
    assert decisions == {
        ("accept", "config", "rule"): 11,
        ("accept", "config", "classifier"): 1,
        ("reject", "config", "classifier"): 1,
        ("reject", "user", "unknown"): 1,
    }


def test_interrupts(main: MainChain, analysis_home: Path) -> None:
    section, events = interrupts(main)
    line = line_of(analysis_home / f"{MAIN}.jsonl", "i1")
    assert section == {"seen": True, "count": 1, "interrupted_tool_calls": 0, "lines": [line]}
    assert len(events) == 1
    assert events[0].kind == "interrupt"
    assert events[0].uuid == "i1"
    assert events[0].line == line
    assert events[0].at is not None


def test_errors(main: MainChain) -> None:
    section = errors(main)
    assert section["seen"] is True
    assert section["api_errors"] == {"overloaded_error": 1}
    assert section["refusals"] == {"model_refusal_fallback": 1}
    assert section["timeouts"] == 1


def test_compactions(main: MainChain, analysis_home: Path) -> None:
    section, events = compactions(main)
    line = line_of(analysis_home / f"{MAIN}.jsonl", "s5")
    assert section["seen"] is True
    assert section["count"] == 1
    assert section["entries"] == [
        {
            "at": "2026-11-20T10:02:12.000000+00:00",
            "trigger": "auto",
            "pre_tokens": 200000,
            "post_tokens": 20000,
            "duration_ms": 5000,
            "line": line,
        }
    ]
    assert [(e.kind, e.uuid, e.line) for e in events] == [("compaction", "s5", line)]


def test_outcomes(main: MainChain) -> None:
    section, events = outcomes(main)
    assert section["seen"] is True
    (pull,) = section["pull_requests"]
    assert {key: pull[key] for key in ("number", "repository", "url")} == {
        "number": 7,
        "repository": "example-org/example-repo",
        "url": PULL,
    }
    assert len(events) == 2
    assert all(e.kind == "pull_request" and e.uuid is None for e in events)
    assert all(e.repository == "example-org/example-repo" and e.number == 7 for e in events)
    assert pull["line"] == events[0].line
    assert "example.com" not in json.dumps(section)


def test_reported(main: MainChain) -> None:
    section = reported(main)
    assert section is not None
    assert section["cost_usd"] == 1.5
    assert section["api_ms"] == 20000
    assert section["api_ms_without_retries"] == 19000
    assert section["tool_ms"] == 27000
    assert section["wall_ms"] == 134000
    assert section["lines_added"] == 12
    assert section["lines_removed"] == 3
    assert section["by_model"]["claude-opus-5-5"] == {
        "input": 40,
        "output": 80,
        "cache_write": 400,
        "cache_read": 4000,
        "cost_usd": 0.5,
    }
    assert isinstance(section["line"], int)


@pytest.mark.parametrize("name", FIXTURES_312)
def test_312_fixtures(claude_home: Path, name: str) -> None:
    projects = install_fixture_transcripts(claude_home)
    freeze_tree(claude_home)
    chain = read_main(next(projects.glob(f"*/{name}")))
    assert hooks(chain) == {"seen": False}
    assert interrupts(chain) == ({"seen": False}, [])
    assert compactions(chain) == ({"seen": False}, [])
    assert outcomes(chain) == ({"seen": False}, [])
    assert errors(chain) == {"seen": False}
    assert reported(chain) is not None
    if name.startswith("c8232e85"):
        section = permissions(chain)
        assert section["seen"] is True
        assert section["denied"] == 0
        assert section["denials"] == []


def write(claude_home: Path, records: list[object]) -> Path:
    folder = claude_home / "projects" / "-home-user-src-retro-repo"
    folder.mkdir(parents=True)
    path = folder / "66666666-6666-4666-8666-666666666666.jsonl"
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    freeze_tree(claude_home)
    return path


def test_hostile_and_wrong_types(claude_home: Path) -> None:
    long_url = "https://github.com/a/b/pull/" + "9" * 5000
    path = write(
        claude_home,
        [
            {"type": "attachment", "attachment": {"type": "hook_success", "hookEvent": 5}},
            {
                "type": "attachment",
                "attachment": {
                    "type": "hook_success",
                    "hookEvent": "Stop\x1b[31m",
                    "hookName": "x" * 10_000,
                    "durationMs": "7",
                    "exitCode": True,
                },
            },
            {"type": "attachment", "attachment": "hook_success"},
            {"type": "system", "subtype": "stop_hook_summary", "hookCount": "2", "hookInfos": 3},
            {"type": "system", "subtype": "compact_boundary", "compactMetadata": [1]},
            {"type": "pr-link", "prUrl": long_url},
            {"type": "pr-link", "prUrl": 7},
            {"type": "pr-link", "prUrl": PULL + "/files"},
            {"type": "permission-mode", "permissionMode": ["auto"]},
            {"type": "cost-state", "totalCostUSD": "1", "totalDuration": float("inf")},
        ],
    )
    chain = read_main(path)
    section = hooks(chain)
    assert [(h["event"], len(h["name"]), h["count"]) for h in section["by_hook"]] == [
        ("Stop[31m", 200, 1),
        ("unknown", 7, 1),
    ]
    assert section["by_hook"][0]["duration_ms"] == {"total": None, "max": None}
    assert section["by_hook"][0]["nonzero_exits"] == 0
    assert section["stop"] == {
        "summaries": 1,
        "hooks": 0,
        "duration_ms": {"total": None},
        "errors": 0,
        "blocked": 0,
    }
    compacted, _ = compactions(chain)
    assert compacted["entries"][0]["trigger"] is None
    assert compacted["entries"][0]["pre_tokens"] is None
    assert outcomes(chain) == ({"seen": False}, [])
    assert permissions(chain)["modes"] == {"unknown": 1}
    figures = reported(chain)
    assert figures is not None
    assert figures["cost_usd"] is None
    assert figures["wall_ms"] is None
    assert figures["by_model"] == {}


def test_event_is_frozen() -> None:
    event = Event(kind="interrupt", uuid=None, at=None, line=1)
    with pytest.raises(AttributeError):
        event.line = 2  # type: ignore[misc]
