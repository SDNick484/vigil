"""The project report (analysis plan, Task 9): a project's sessions side by side, with totals over
a window that count forked and copied history once (spec §8.3)."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import vigil.analysis.project
from tests.conftest import COPY, MAIN, T0, freeze_tree, thaw_tree
from vigil.analysis import check_report, load_report, project_report
from vigil.analysis.project import MAX_SESSIONS, parse_when
from vigil.harness.adapters import claude_code
from vigil.index.db import connect
from vigil.index.queries import SessionRow
from vigil.index.scanner import scan

REPO = "/home/user/src/retro-repo"
"""The analysis fixtures' working folder, which is their project key (it is not a git work
tree)."""
EVERYTHING = T0 - timedelta(days=1)
"""A `since` before anything the fixtures record."""


@pytest.fixture
def conn(
    index_db: sqlite3.Connection, analysis_home: Path, claude_home: Path
) -> sqlite3.Connection:
    """The index over the fixture transcripts and the analysis fixtures (frozen)."""
    scan(index_db, claude_code(claude_home))
    return index_db


def report_of(conn: sqlite3.Connection, since: datetime = EVERYTHING) -> dict[str, Any]:
    report = project_report(conn, REPO, since)
    assert report is not None
    return report


def rows_by_id(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["session_id"]: row for row in report["sessions"]}


def test_rows(conn: sqlite3.Connection) -> None:
    report = report_of(conn)
    assert report["format"] == 1
    assert (report["project_key"], report["project_label"]) == (REPO, "retro-repo")
    assert report["until"] is None
    assert datetime.fromisoformat(report["since"]) == EVERYTHING
    assert [row["session_id"] for row in report["sessions"]] == [MAIN, COPY]
    rows = rows_by_id(report)
    main, copy = rows[MAIN], rows[COPY]
    assert (copy["shared_turns"], copy["turns"]["total"]) == (9, 10)
    assert (main["shared_turns"], main["turns"]["total"]) == (0, 17)
    assert main["pull_requests"] == [7]
    assert main["reported"] == {"cost_usd": 1.5}
    # A row describes the whole session, from its summary.
    assert main["turns"]["by_model"] == {"claude-sonnet-5-5": 13, "claude-opus-5-5": 4}
    assert main["prompts"] == {
        "total": 5,
        "from_author": 4,
        "by_source": {"typed": 3, "system": 1, "queued": 1},
        "slash_commands": {"/retro": 1},
    }
    assert main["tools"] == {"calls": 14, "failed": 3, "denied": 2, "exact_repeats": 1}
    assert main["subagents"]["count"] == 2
    assert main["skills"] == {"fixture-skill": 1, "retro": 0}
    assert (main["compactions"], main["interrupts"]) == (1, 1)
    assert "longest_idle" not in main["time"]
    assert main["time"]["active_ms"] == 45000
    assert (main["exchanges_in_window"], main["turns_in_window"]) == (5, 17)
    assert main["chain_id"]
    # What COPY's transcript does not record is null, not zero.
    assert (copy["compactions"], copy["interrupts"], copy["pull_requests"]) == (None, 1, None)
    assert copy["reported"] is None
    assert report["omitted"] == {"sessions": [], "truncated": False}


def test_totals_count_once(conn: sqlite3.Connection) -> None:
    totals = report_of(conn)["totals"]
    assert totals["exchanges"] == 6
    assert totals["turns"]["total"] == 18
    assert totals["prompts"]["total"] == 6
    assert totals["prompts"]["from_author"] == 5
    assert totals["tools"]["calls"] == 14
    assert totals["time"]["active_ms"] == 46000
    assert totals["subagents"]["count"] == 2
    assert totals["interrupts"] == 1
    assert totals["compactions"] == 1
    assert totals["pull_requests"] == [7]
    assert totals["tokens"]["main"]["output"] == 360
    assert totals["skills"] == {"fixture-skill": 1, "retro": 0}


def test_breakdowns(conn: sqlite3.Connection) -> None:
    report = report_of(conn)
    assert report["by_model"]["claude-opus-5-5"] == {
        "turns": 4,
        "input": 40,
        "output": 80,
        "cache_write": 400,
        "cache_read": 4000,
    }
    assert report["by_model"]["claude-sonnet-5-5"]["turns"] == 14
    assert report["by_skill"] == {
        "retro": {"turns": 1, "output": 20},
        "fixture-skill": {"turns": 1, "output": 20},
    }
    bash = report["by_tool"]["Bash"]
    assert (bash["calls"], bash["failed"], bash["denied"]) == (6, 2, 1)
    assert bash == load_report_of(conn, MAIN)["tools"]["by_name"]["Bash"]


def load_report_of(conn: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    from vigil.index.queries import get_session

    row = get_session(conn, session_id)
    assert row is not None
    return load_report(conn, row)


def test_window_clips_totals(conn: sqlite3.Connection) -> None:
    report = report_of(conn, since=T0 + timedelta(seconds=100))
    rows = rows_by_id(report)
    assert list(rows) == [MAIN, COPY]
    main = rows[MAIN]
    assert main["turns"]["total"] == 17
    assert (main["turns_in_window"], main["exchanges_in_window"]) == (8, 3)
    assert (rows[COPY]["turns_in_window"], rows[COPY]["exchanges_in_window"]) == (1, 1)
    totals = report["totals"]
    assert totals["turns"]["total"] == 9
    assert totals["prompts"]["total"] == 4
    assert totals["subagents"]["count"] == 2
    assert totals["interrupts"] == 0
    assert totals["pull_requests"] == [7]


def test_window_until(conn: sqlite3.Connection) -> None:
    """`until` clips the other end: only the first two exchanges (and the turns, calls and
    interrupt in them) fall before T0 + 99 s."""
    report = project_report(conn, REPO, EVERYTHING, T0 + timedelta(seconds=99))
    assert report is not None
    assert datetime.fromisoformat(report["until"]) == T0 + timedelta(seconds=99)
    totals = report["totals"]
    assert (totals["exchanges"], totals["turns"]["total"], totals["tools"]["calls"]) == (2, 9, 9)
    assert totals["interrupts"] == 1
    assert (totals["subagents"]["count"], totals["pull_requests"]) == (0, [])


def test_window_excludes_session(conn: sqlite3.Connection) -> None:
    report = report_of(conn, since=T0 + timedelta(seconds=1800))
    assert [row["session_id"] for row in report["sessions"]] == [COPY]
    assert report["totals"]["turns"]["total"] == 1


def test_by_day(conn: sqlite3.Connection) -> None:
    by_day = report_of(conn)["by_day"]
    assert len(by_day) == 1
    day = by_day[0]
    assert day["date"] == "2026-11-20"
    assert (day["sessions"], day["turns"], day["pull_requests"]) == (2, 18, 1)
    assert (day["active_ms"], day["prompts_from_author"], day["subagents"]) == (46000, 5, 2)
    assert (day["tool_calls"], day["tool_failures"]) == (14, 3)
    assert day["tokens"]["main"]["output"] == 360
    assert day["tokens"]["subagents"] == {
        "input": 15,
        "output": 30,
        "cache_write": 150,
        "cache_read": 1500,
    }


def test_null_keys_never_duplicates(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exchange whose prompt has no uuid, or a turn with no message id, is never taken for a
    copy of another one."""

    def without(key: str, field: str) -> Any:
        def load(conn: sqlite3.Connection, row: SessionRow) -> dict[str, Any]:
            report = load_report(conn, row)
            for item in report[key]:
                item[field] = None
            return report

        return load

    monkeypatch.setattr(vigil.analysis.project, "load_report", without("exchange_list", "uuid"))
    totals = report_of(conn)["totals"]
    # Every exchange counts now (MAIN's five, COPY's three); turns still count once by id.
    assert (totals["exchanges"], totals["turns"]["total"]) == (8, 18)

    monkeypatch.setattr(vigil.analysis.project, "load_report", without("turn_list", "message_id"))
    report = report_of(conn)
    assert report["totals"]["turns"]["total"] == 18  # COPY's copied exchanges are skipped whole
    assert rows_by_id(report)[COPY]["shared_turns"] == 0


@pytest.fixture
def many(tmp_path: Path, claude_home: Path) -> Iterator[sqlite3.Connection]:
    """An index over a project of `MAX_SESSIONS + 1` tiny sessions, a minute apart (generated
    into `claude_home` before it is frozen)."""
    folder = claude_home / "projects" / "-home-user-src-many-repo"
    folder.mkdir(parents=True)
    for n in range(MAX_SESSIONS + 1):
        session = f"77777777-7777-4777-8777-{n:012d}"
        start = T0 + timedelta(minutes=n)
        common = {"cwd": "/home/user/src/many-repo", "sessionId": session, "version": "2.1.325"}
        records = [
            {
                **common,
                "type": "user",
                "uuid": f"u{n}",
                "timestamp": start.isoformat(),
                "message": {"role": "user", "content": "LEAK-MARKER prompt"},
                "promptSource": "typed",
            },
            {
                **common,
                "type": "assistant",
                "uuid": f"a{n}",
                "timestamp": (start + timedelta(seconds=1)).isoformat(),
                "message": {
                    "id": f"msg_{n}",
                    "model": "claude-haiku-5-5",
                    "role": "assistant",
                    "content": [{"type": "text", "text": "LEAK-MARKER"}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            },
        ]
        (folder / f"{session}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    freeze_tree(claude_home)
    db = connect(tmp_path / "many.db")
    scan(db, claude_code(claude_home))
    yield db
    db.close()


def test_project_truncated(many: sqlite3.Connection) -> None:
    """Review Focus 4: more sessions in the window than are read. The newest 200 are, oldest
    first, and `omitted.truncated` says some were left out."""
    report = project_report(many, "/home/user/src/many-repo", EVERYTHING)
    assert report is not None
    rows = report["sessions"]
    assert len(rows) == MAX_SESSIONS == 200
    assert report["omitted"] == {"sessions": [], "truncated": True}
    ids = [row["session_id"] for row in rows]
    assert ids == sorted(ids)
    assert ids[0].endswith("000000000001")  # the oldest of the 201 was left out
    assert report["totals"]["turns"]["total"] == 200
    assert check_report(report) == []


def test_project_missing_transcript(conn: sqlite3.Connection, claude_home: Path) -> None:
    """Review Focus 4: a session whose transcript is gone (even one analysed and cached before) is
    listed in `omitted`, and the others still report."""
    report_of(conn)
    thaw_tree(claude_home)
    next(claude_home.rglob(f"{COPY}.jsonl")).unlink()
    freeze_tree(claude_home)
    report = report_of(conn)
    assert [row["session_id"] for row in report["sessions"]] == [MAIN]
    assert report["omitted"] == {
        "sessions": [{"session_id": COPY, "reason": "transcript cannot be read"}],
        "truncated": False,
    }
    assert report["totals"]["turns"]["total"] == 17
    assert check_report(report) == []


def test_unknown_project(conn: sqlite3.Connection) -> None:
    assert project_report(conn, "/nowhere", EVERYTHING) is None
    assert project_report(conn, "retro-repo", EVERYTHING) is None  # a label is not a key


def test_project_with_nothing_in_window(conn: sqlite3.Connection) -> None:
    report = report_of(conn, since=T0 + timedelta(days=30))
    assert report["sessions"] == []
    assert report["by_day"] == []
    totals = report["totals"]
    assert (totals["turns"]["total"], totals["time"]["active_ms"]) == (0, None)
    assert (totals["interrupts"], totals["compactions"], totals["pull_requests"]) == (
        None,
        None,
        None,
    )


def test_parse_when() -> None:
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
    assert parse_when("14d", now) == now - timedelta(days=14)
    assert parse_when("36h", now) == now - timedelta(hours=36)
    assert parse_when("3650d", now) == now - timedelta(days=3650)
    assert parse_when("2026-11-20", now) == datetime(2026, 11, 20, tzinfo=UTC)
    assert parse_when("2026-11-20T10:00:00+01:00", now) == datetime(2026, 11, 20, 9, tzinfo=UTC)
    assert parse_when("2026-11-20T10:00:00", now) == datetime(2026, 11, 20, 10, tzinfo=UTC)
    assert parse_when("2026-11-20T10:00:00+01:00", now).tzinfo == UTC
    for bad in ("0d", "0h", "3651d", "-1d", "1w", "soon", "", "14"):
        with pytest.raises(ValueError):
            parse_when(bad, now)


def test_project_report_clean(conn: sqlite3.Connection) -> None:
    report = report_of(conn)
    assert check_report(report) == []
    assert "LEAK-MARKER" not in json.dumps(report)
    # The walk still has teeth: a reason that is not vigil's own, a project label holding a
    # control character, and a key it does not know are each reported.
    report["omitted"]["sessions"] = [{"session_id": COPY, "reason": "LEAK-MARKER"}]
    report["project_label"] = "retro\x1b[2Jrepo"
    report["totals"]["prompt_text"] = 1
    assert check_report(report) == [
        "$.project_label",
        "$.totals.prompt_text",
        "$.omitted.sessions[0].reason",
    ]
