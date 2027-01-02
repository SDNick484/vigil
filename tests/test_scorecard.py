"""The scorecard of delegated work (`vigil.fleet.scorecard`, `vigil.web.scorecard`): a store with
known rollups gives known rows. Every event's time comes from a clock of the test's own."""

import contextlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import FULL, READ, T0, HubEnv, make_event
from vigil.fleet import retention, rollups
from vigil.fleet.events import AttrValue, Event
from vigil.fleet.scorecard import Row, scorecard
from vigil.fleet.store import append, open_store
from vigil.index.db import migrations
from vigil.web.fleet import LIVE_CSP

ClientFor = Callable[..., TestClient]
MINUTE = timedelta(minutes=1)
START, END = T0 - timedelta(days=1), T0 + timedelta(days=1)


def handed(
    run: str,
    *,
    at: datetime = T0,
    kind: str = "tests",
    result: str = "finished",
    became: str | None = None,
    seconds: float = 60,
    tokens: int = 0,
    denied: int = 0,
    allowed: int = 0,
    model: str | None = None,
) -> list[Event]:
    """The events of a hand-off, as the runner records them."""
    count = 0

    def event(name: str, after: float, attrs: dict[str, AttrValue]) -> Event:
        nonlocal count
        count += 1
        return make_event(
            name=name,
            attrs=attrs,
            at=at + timedelta(seconds=after),
            record=str(count),
            run=run,
            session=run,
            source="runner",
        )

    def handoff(state: str, after: float) -> Event:
        attrs: dict[str, AttrValue] = {
            "vigil.handoff.id": run,
            "vigil.handoff.state": state,
            "vigil.handoff.kind": kind,
        }
        return event("handoff.changed", after, attrs)

    found = [
        event("session.started", 0, {"vigil.run.kind": "worker"}),
        handoff("offered", 0),
        handoff("running", 1),
    ]
    if tokens:
        usage: dict[str, AttrValue] = {
            "gen_ai.usage.input_tokens": tokens,
            "gen_ai.usage.output_tokens": tokens // 10,
        }
        if model is not None:
            usage["gen_ai.response.model"] = model
        found.append(event("usage.recorded", 2, usage))
    for outcome, many in (("denied", denied), ("allowed", allowed)):
        for number in range(many):
            attrs: dict[str, AttrValue] = {
                "vigil.permission.id": f"{run}:{outcome}{number}",
                "vigil.permission.outcome": outcome,
            }
            found.append(event("permission.resolved", 3, attrs))
    found += [handoff(result, seconds), event("session.ended", seconds, {})]
    if became is not None:
        found.append(handoff(became, seconds + 3600))
    return found


def rows(conn: sqlite3.Connection, start: datetime = START, end: datetime = END) -> list[Row]:
    return scorecard(conn, start, end)


def one(conn: sqlite3.Connection) -> Row:
    (row,) = rows(conn)
    return row


def outcomes(
    *, taken: int = 0, discarded: int = 0, expired: int = 0, failed: int = 0, open_: int = 0
) -> dict[str, int]:
    return {
        "taken": taken,
        "discarded": discarded,
        "expired": expired,
        "failed": failed,
        "open": open_,
    }


def test_known_rollups_give_known_rows(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, handed("a", became="taken", seconds=60, tokens=1000, denied=2, allowed=1))
    append(fleet_db, handed("b", became="discarded", seconds=120, tokens=500))
    append(fleet_db, handed("c", result="failed", seconds=600))
    append(fleet_db, handed("d", kind="docs", became="expired", seconds=30, model="m-1", tokens=10))
    docs, tests = rows(fleet_db)
    assert (tests.harness, tests.kind, tests.model, tests.runs) == ("claude-code", "tests", None, 3)
    assert tests.outcomes == outcomes(taken=1, discarded=1, failed=1)
    assert (tests.median_seconds, tests.total_seconds, tests.timed_runs) == (120, 780, 3)
    assert (tests.input_tokens, tests.output_tokens, tests.token_runs) == (1500, 150, 2)
    assert (tests.denied_requests, tests.denied_runs) == (2, 3)
    assert (docs.kind, docs.model, docs.outcomes) == ("docs", "m-1", outcomes(expired=1))


def test_tokens_that_no_run_reported_are_unknown(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, handed("a"))
    row = one(fleet_db)
    assert (row.input_tokens, row.output_tokens, row.token_runs) == (None, None, 0)
    assert (row.denied_requests, row.outcomes) == (0, outcomes(open_=1))


def test_each_run_is_in_one_outcome(fleet_db: sqlite3.Connection) -> None:
    # The owner's `taken` counts whatever the run did. A failed run stays failed when discarded.
    append(fleet_db, handed("a", result="failed", became="taken"))
    append(fleet_db, handed("b", result="timed_out", became="discarded"))
    append(fleet_db, handed("c", result="cancelled", became="expired"))
    assert one(fleet_db).outcomes == outcomes(taken=1, failed=2)


def test_only_finished_hand_offs_of_the_window_are_counted(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, handed("going")[:3])
    append(fleet_db, handed("old", at=START - MINUTE))
    append(fleet_db, handed("first", at=START))
    append(fleet_db, handed("after", at=END))
    # A run that was not handed off has a rollup and no row.
    append(fleet_db, [make_event(name="session.ended", run="own", session="own")])
    assert one(fleet_db).runs == 1


def test_a_guessed_end_gives_no_wall_time(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, handed("a", seconds=60))
    fleet_db.execute("UPDATE rollups SET guessed = 1")
    row = one(fleet_db)
    assert (row.runs, row.median_seconds, row.total_seconds, row.timed_runs) == (1, None, None, 0)


def test_denials_and_the_kind_outlive_the_detail(fleet_db: sqlite3.Connection) -> None:
    append(fleet_db, handed("a", denied=2, tokens=100))
    later = T0 + timedelta(days=100)
    list(retention.sweep(fleet_db, retention.COLLECTOR, later, listed={}))
    names = [row[0] for row in fleet_db.execute("SELECT name FROM events")]
    assert "permission.resolved" not in names
    append(fleet_db, handed("a", became="taken")[-1:])  # the rollup is written again
    row = one(fleet_db)
    assert (row.denied_requests, row.kind, row.input_tokens) == (2, "tests", 100)
    assert row.outcomes == outcomes(taken=1)


def _old_store(path: Path) -> sqlite3.Connection:
    """A store as the vigil before the scorecard left it."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    for version, _, sql in migrations("vigil.fleet"):
        if version < 9:
            conn.executescript(sql)
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT)"
    )
    conn.executemany(
        "INSERT INTO schema_migrations VALUES (?, ?, '')",
        [(version, name) for version, name, _ in migrations("vigil.fleet") if version < 9],
    )
    return conn


def _old_rollup(conn: sqlite3.Connection, run: str, events: Sequence[Event], folded: bool) -> None:
    for seq, event in enumerate(events):
        conn.execute(
            "INSERT INTO events (machine, id, name, observed_at, harness, session, run, source, "
            "semconv, attrs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', ?)",
            (
                *(event.machine, f"{run}{seq}", event.name),
                event.observed_at.isoformat(timespec="microseconds"),
                *(event.harness, run, run, event.source, json.dumps(dict(event.attrs))),
            ),
        )
    at = T0.isoformat(timespec="microseconds")
    conn.execute(
        "INSERT INTO rollups (machine, run, harness, started_at, ended_at, tools, input_tokens, "
        "output_tokens, cache_read_tokens, cache_write_tokens, handoff, states, folded_to) "
        "VALUES ('desk', ?, 'claude-code', ?, ?, '{}', 0, 0, 0, 0, 'taken', '{}', ?)",
        (run, at, at, at if folded else None),
    )


def test_old_rollups_are_filled_in_and_what_is_gone_is_unknown(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with contextlib.closing(_old_store(path)) as conn, conn:
        _old_rollup(conn, "whole", handed("whole", denied=1, became="taken"), folded=False)
        _old_rollup(conn, "trimmed", handed("trimmed", kind="docs", became="taken"), folded=True)
    with contextlib.closing(open_store(path)) as conn:
        docs, tests = rows(conn)
        assert (tests.kind, tests.denied_requests, tests.denied_runs) == ("tests", 1, 1)
        assert (docs.kind, docs.denied_requests, docs.denied_runs) == ("docs", None, 0)
        # Still unknown when the rollup is written again.
        rollups.refresh(conn, "desk", "trimmed", guess=True)
        assert rows(conn)[0].denied_requests is None


# The API and the page.


def _hub(
    env: HubEnv, client_for: ClientFor, events: Sequence[Event], token: str = FULL
) -> TestClient:
    with contextlib.closing(open_store(env.data_dir / "fleet.db")) as conn:
        append(conn, events)
    return client_for(token)


def _recent() -> datetime:
    return datetime.now(UTC) - timedelta(days=2)


def test_the_api_on_a_hub(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    client = _hub(
        hub_env, hub_client_for, handed("a", at=_recent(), became="taken", tokens=50), READ
    )
    data = client.get("/api/v1/scorecard").json()
    (row,) = data["rows"]
    assert row["harness"] == "claude-code" and row["kind"] == "tests" and row["model"] is None
    assert row["outcomes"] == outcomes(taken=1)
    assert row["wall_seconds"] == {"median": 60.0, "total": 60.0, "runs": 1}
    assert row["tokens"]["input"] == 50 and row["denied_requests"] == {"count": 0, "runs": 1}
    assert datetime.fromisoformat(data["to"]) - datetime.fromisoformat(data["from"]) == timedelta(
        days=30
    )


def test_an_empty_window_is_an_empty_table_and_a_sentence(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    client = _hub(hub_env, hub_client_for, handed("a", at=_recent()))
    query = {"from": "2001-01-01T00:00:00Z", "to": "2001-02-01T00:00:00Z"}
    assert client.get("/api/v1/scorecard", params=query).json()["rows"] == []
    page = client.get("/scorecard?days=1")
    assert page.status_code == 200 and 'scope="row"' not in page.text
    assert "No handed-off work finished that started in the last 1 day." in page.text


def test_the_api_refuses_a_window_that_makes_no_sense(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    client = hub_client_for(FULL)
    for query in (
        {"from": "2001-02-01T00:00:00Z", "to": "2001-01-01T00:00:00Z"},
        {"from": "2001-02-01T00:00:00"},
        {"to": "0001-01-01T00:00:00Z"},
    ):
        assert client.get("/api/v1/scorecard", params=query).status_code == 422
    assert client.get("/scorecard?days=0").status_code == 422


def test_the_page(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    events = [event for n in range(9) for event in handed(f"r{n}", at=_recent(), became="taken")]
    client = _hub(hub_env, hub_client_for, events)
    page = client.get("/scorecard")
    assert page.headers["content-security-policy"] == LIVE_CSP
    assert "<style" not in page.text and " style=" not in page.text and "<script" not in page.text
    assert "unknown" in page.text and "%" not in page.text  # nine runs: counts alone
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        append(conn, handed("r9", at=_recent(), result="failed"))
    text = client.get("/scorecard").text
    assert "<small>90%</small>" in text and "<small>10%</small>" in text


def test_the_page_escapes_what_a_machine_sent(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    client = _hub(hub_env, hub_client_for, handed("a", at=_recent(), kind="<b>x"))
    assert "<b>x" not in client.get("/scorecard").text


def test_without_a_fleet_store(web_client: TestClient) -> None:
    assert web_client.get("/api/v1/scorecard").status_code == 404
    assert "[fleet] enabled = true" in web_client.get("/scorecard").text
