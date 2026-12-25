"""Format drift: the verified range and its fixtures, the `adapter.drift` events, `vigil doctor`,
and the live page's mark."""

import asyncio
import contextlib
import re
import shutil
import sqlite3
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.conftest import FIXTURE_TRANSCRIPTS, READ, HubEnv, freeze_tree, make_event
from tests.test_doctor import Doctor, healthy  # noqa: F401
from tests.test_web_fleet import ClientFor
from vigil.fleet import collector
from vigil.fleet.collector import DriftTotals, collect_files
from vigil.fleet.events import MAX_DRIFT_NAMES, Counts, parse_event, to_wire
from vigil.fleet.feed import FleetFeed
from vigil.fleet.store import append, batch_after, open_store, runs_between
from vigil.harness import CLAUDE_CODE, Source
from vigil.harness.adapters import claude_code
from vigil.harness.claude.events import VERIFIED, is_verified, parse_source

HANDMADE_DRIFT = FIXTURE_TRANSCRIPTS / "handmade" / "drift"
VERSION_FOLDERS = sorted(
    p for p in FIXTURE_TRANSCRIPTS.iterdir() if re.fullmatch(r"\d+\.\d+\.\d+", p.name)
)
ANALYSIS = FIXTURE_TRANSCRIPTS / "handmade" / "analysis"


def drift_of(folder: Path) -> Counter[str]:
    drift: Counter[str] = Counter()
    for path in folder.rglob("*.jsonl"):
        kind = "subagent" if path.name.startswith("agent-") else "main"
        source = Source(path.name, path, path.stem, path.stem, None, kind, None, None, 0, False)
        drift += parse_source(source, 0, machine="desk").drift
    return drift


@pytest.mark.parametrize("folder", VERSION_FOLDERS, ids=lambda p: p.name)
def test_a_verified_versions_fixtures_have_no_drift(folder: Path) -> None:
    assert is_verified(folder.name)
    assert drift_of(folder) == Counter()


def test_the_generated_fixtures_drift_only_where_they_mean_to() -> None:
    # Claude Code 2.1.325, written by hand with one unknown record and one broken line.
    assert drift_of(ANALYSIS) == {"unknown_record:future-thing": 1, "bad_line": 1}


def test_the_range_is_what_the_fixtures_cover() -> None:
    covered = [folder.name for folder in VERSION_FOLDERS] + ["2.1.325"]
    ordered = sorted(covered, key=lambda v: tuple(map(int, v.split("."))))
    assert VERIFIED == (ordered[0], ordered[-1])


@pytest.mark.parametrize(
    ("version", "verified"),
    [
        ("2.1.312", True),
        ("2.1.320", True),
        ("2.1.325", True),
        ("2.1.311", False),
        ("2.1.326", False),
        ("2.1.355", False),
        ("2.2.0", False),
        ("2.1.312-beta", False),
        ("", False),
    ],
)
def test_is_verified(version: str, verified: bool) -> None:
    assert is_verified(version) is verified


def test_an_unknown_record_and_a_missing_field_are_named() -> None:
    assert drift_of(HANDMADE_DRIFT) == {
        "unknown_record:future-record": 1,
        "missing_field:turn_duration.durationMs": 1,
    }


@pytest.fixture
def drift_home(claude_home: Path) -> Path:
    project = claude_home / "projects" / "-home-user-src-app"
    project.mkdir(parents=True)
    for path in HANDMADE_DRIFT.glob("*.jsonl"):
        (project / path.name).write_bytes(path.read_bytes())
    return claude_home


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with contextlib.closing(open_store(tmp_path / "fleet.db")) as conn:
        yield conn


def drift_events(conn: sqlite3.Connection) -> list[dict[str, object]]:
    return [
        {"version": e.harness_version, "counts": e.attrs["vigil.drift.counts"], "at": e.observed_at}
        for _, e in batch_after(conn, 0)
        if e.name == "adapter.drift"
    ]


class Now:
    def __init__(self) -> None:
        self.at = datetime(2026, 11, 20, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at


def test_a_day_is_one_event_per_version_once_it_is_over(db: sqlite3.Connection) -> None:
    now = Now()
    totals = DriftTotals(CLAUDE_CODE, "desk", now)
    totals.add(Counter({("2.1.355", "bad_line"): 1, (None, "bad_id"): 2}))
    totals.add(Counter({("2.1.355", "bad_line"): 4, ("2.1.312", "unknown_record:a"): 1}))
    assert not totals.due()
    totals.flush(db)
    assert drift_events(db) == []
    now.at += timedelta(days=1)
    assert totals.due()
    totals.flush(db)
    last = datetime(2026, 11, 20, 23, 59, 59, tzinfo=UTC)
    assert sorted(drift_events(db), key=lambda e: str(e["version"])) == [
        {"version": "2.1.312", "counts": "unknown_record:a=1", "at": last},
        {"version": "2.1.355", "counts": "bad_line=5", "at": last},
        {"version": None, "counts": "bad_id=2", "at": last},
    ]
    assert not totals.due()
    for _, event in batch_after(db, 0):
        assert parse_event(to_wire(event), "desk") == event
    # It is about no run, so it draws no lane.
    assert runs_between(db, last - timedelta(days=1), last + timedelta(days=1)) == []


def test_two_runs_of_the_collector_keep_both_counts(db: sqlite3.Connection) -> None:
    for _ in range(2):
        totals = DriftTotals(CLAUDE_CODE, "desk", Now())
        totals.add(Counter({("2.1.355", "bad_line"): 1}))
        totals.flush(db, everything=True)
    assert [e["counts"] for e in drift_events(db)] == ["bad_line=1", "bad_line=1"]


def test_what_does_not_fit_one_event_is_counted_as_other(db: sqlite3.Connection) -> None:
    totals = DriftTotals(CLAUDE_CODE, "desk", Now())
    names = {("2.1.355", f"unknown_record:t{n:02d}"): 100 - n for n in range(30)}
    totals.add(Counter(names) + Counter({("2.1.355", "other"): 7}))
    totals.flush(db, everything=True)
    (event,) = drift_events(db)
    counts = dict(part.split("=") for part in str(event["counts"]).split(","))
    assert len(counts) == MAX_DRIFT_NAMES == 20
    assert sum(map(int, counts.values())) == sum(names.values()) + 7
    assert "unknown_record:t18" in counts and "unknown_record:t19" not in counts
    assert int(counts["other"]) == 7 + sum(100 - n for n in range(19, 30))


@pytest.mark.parametrize(
    "value",
    [
        "",
        "a b=1",
        "a/b=1",
        "a=1,a=1",
        "a=x",
        "a=-1",
        "a",
        f"a={2**53 + 1}",
        ",".join(f"n{i}=1" for i in range(MAX_DRIFT_NAMES + 1)),
        3,
    ],
)
def test_counts_that_are_refused(value: object) -> None:
    assert not Counts().accepts(value)


def test_counts_that_are_taken() -> None:
    assert Counts().accepts("bad_line=1,missing_field:assistant.usage=0")


def test_a_pass_counts_drift_by_version(db: sqlite3.Connection, drift_home: Path) -> None:
    assert collect_files(db, claude_code(drift_home), "desk").versioned == {
        ("2.1.312", "unknown_record:future-record"): 1,
        ("2.1.312", "missing_field:turn_duration.durationMs"): 1,
    }


def test_run_stores_the_drift_when_it_stops(tmp_path: Path, drift_home: Path) -> None:
    freeze_tree(drift_home)
    path = tmp_path / "fleet.db"

    async def main() -> None:
        feed = FleetFeed()
        task = asyncio.create_task(
            collector.run(
                lambda: open_store(path),
                claude_code(drift_home),
                "desk",
                feed,
                asyncio.Event(),
                live_every=0.005,
            )
        )
        async with asyncio.timeout(10):
            await feed.wait(0, 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    with contextlib.closing(open_store(path)) as conn:
        assert [e["counts"] for e in drift_events(conn)] == [
            "missing_field:turn_duration.durationMs=1,unknown_record:future-record=1"
        ]


def test_doctor_lists_drift_and_an_unverified_version(healthy: Doctor) -> None:  # noqa: F811
    healthy.env.bin.install("claude", stdout="2.1.355 (Claude Code)\n  --bg  x\n  attach\n")
    shutil.rmtree(healthy.env.claude_home / "projects")
    project = healthy.env.claude_home / "projects" / "p"
    project.mkdir(parents=True)
    for path in HANDMADE_DRIFT.glob("*.jsonl"):
        (project / path.name).write_bytes(path.read_bytes())
    check = healthy.checks()["drift"]
    assert check.status == "warning" and check.fix
    assert check.message == (
        "claude-code: installed 2.1.355 (unverified version), verified 2.1.312 to 2.1.325; drift "
        "in 1 transcripts of the last 7 days: missing_field:turn_duration.durationMs=1, "
        "unknown_record:future-record=1"
    )
    code, out = healthy.run()
    assert code == 0 and "unverified version" in out


def test_doctor_is_quiet_about_a_verified_version_with_no_drift(healthy: Doctor) -> None:  # noqa: F811
    check = healthy.checks()["drift"]
    assert check.status == "ok" and check.message.endswith(": none")
    assert "installed 2.1.312, verified" in check.message


def test_the_lanes_name_machines_with_an_unverified_version(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    now = datetime.now(UTC) - timedelta(minutes=5)
    events = [
        replace(make_event(name="turn.finished", at=now, machine=machine), harness_version=version)
        for machine, version in (("desk", "2.1.355"), ("laptop", "2.1.312"))
    ]
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        append(conn, events)
    data = hub_client_for(READ).get("/api/v1/lanes").json()
    assert data["unverified"] == {"desk": ["claude-code"]}
