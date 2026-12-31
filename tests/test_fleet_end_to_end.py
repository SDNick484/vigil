"""The fleet switched on: what `create_app` starts and stops with `[fleet] enabled`, and Claude
Code's files on a machine drawn by the hub. Tests that wait poll for a condition, with a limit."""

import asyncio
import contextlib
import dataclasses
import gc
import json
import logging
import re
import sqlite3
import threading
import time
import warnings
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    FIXTURE_PROJECT_DIR,
    FULL,
    HUB_URL,
    PUSH_DESK,
    READ,
    FakeHub,
    HubEnv,
    HubRelay,
    VigilEnv,
    freeze_tree,
    make_event,
)
from tests.test_fleet_collector import append_tool_call, count, open_files, write_registry
from tests.test_hub_mode import local
from tests.test_watcher import wait_for
from vigil.config import Config, FleetConfig, HubClientConfig, load_config
from vigil.fleet import collector, service
from vigil.fleet.collector import collect_files
from vigil.fleet.outbox import HUB, EventSender
from vigil.fleet.store import append, epoch, get_cursor, last_seq, open_store
from vigil.harness.adapters import claude_code
from vigil.paths import config_path, fleet_path
from vigil.web.app import create_app

ClientFor = Callable[..., TestClient]

NAMED = "e47d2def-0bb3-4d50-9f9c-8e38e4cdcfba"
"""A main session of the fixture transcripts."""
API = ("/api/v1/lanes", "/api/v1/needs-you", "/api/v1/fleet/cursor", "/api/v1/stream")
WITHIN = 30.0
"""The most seconds a test waits for the tasks to do something."""


def with_hub(config: Config, tmp_path: Path) -> Config:
    """`config` for the machine `desk`, which pushes to the hub at `HUB_URL`."""
    token = tmp_path / "desk-push-token"
    token.write_text(PUSH_DESK + "\n")
    token.chmod(0o600)
    return dataclasses.replace(
        config, machine="desk", hub=HubClientConfig(url=HUB_URL, token_file=token)
    )


def bring_up_to_date(claude_home: Path) -> None:
    """Move the times in the fixture project's transcripts, all by as much, so that the last of them
    is a minute ago. A run with no end is not drawn long after its last event."""
    project = claude_home / "projects" / FIXTURE_PROJECT_DIR
    stamp = re.compile(rb'(?<="timestamp":")[^"]+(?=")')
    texts = {path: path.read_bytes() for path in project.rglob("*.jsonl")}
    times = [
        datetime.fromisoformat(found.decode())
        for text in texts.values()
        for found in stamp.findall(text)
    ]
    ahead = datetime.now(UTC) - timedelta(minutes=1) - max(times)

    def moved(found: re.Match[bytes]) -> bytes:
        time = datetime.fromisoformat(found[0].decode()) + ahead
        return time.isoformat(timespec="milliseconds").replace("+00:00", "Z").encode()

    for path, text in texts.items():
        path.write_bytes(stamp.sub(moved, text))


def fleet_tasks(client: TestClient) -> set[str]:
    """The names of the fleet's tasks in the running app's event loop."""

    async def names() -> set[str]:
        return {task.get_name() for task in asyncio.all_tasks()}

    assert client.portal is not None
    return {name for name in client.portal.call(names) if name.startswith("vigil-fleet")}


# What starts, and when.


@pytest.mark.parametrize("setting", ["", "\n[fleet]\nenabled = false\n"])
@pytest.mark.parametrize("hub", [False, True])
def test_with_fleet_off_nothing_starts(
    vigil_env: VigilEnv, tmp_path: Path, setting: str, hub: bool
) -> None:
    with config_path().open("a") as handle:
        handle.write(setting)
    config = with_hub(load_config(), tmp_path) if hub else load_config()
    app = create_app(config, hub_transport=FakeHub())
    with local(app) as client:
        assert app.state.vigil.watcher_ready.wait(WITHIN)  # it has scanned twice
        assert fleet_tasks(client) == set()
        assert app.state.vigil.fleet is None
        assert client.get("/").status_code == 200
        assert client.get("/api/v1/health").json()["fleet"] is None
        for path in API:
            answer = client.get(path)
            assert (answer.status_code, answer.json()["detail"]) == (404, "fleet is not enabled")
        assert not app.state.vigil.feed.closed
    assert not app.state.vigil.feed.closed
    assert not fleet_path().exists()


def test_without_a_hub_no_outbox_starts(vigil_env_with_fleet: VigilEnv) -> None:
    bring_up_to_date(vigil_env_with_fleet.claude_home)
    app = create_app(load_config())
    assert not fleet_path().exists()  # nothing is created before the service starts
    with local(app) as client:
        assert fleet_tasks(client) == {service.COLLECTOR, service.RETENTION}
        assert client.get("/live").status_code == 200
        assert client.get("/api/v1/health").json()["fleet"] == {
            "collector_running": True,
            "sender_running": None,
            "last_error": None,
            "dropped_total": 0,
        }
        assert wait_for(lambda: bool(client.get("/api/v1/lanes").json()["lanes"]), WITHIN)


def test_with_a_hub_the_outbox_starts_too(vigil_env_with_fleet: VigilEnv, tmp_path: Path) -> None:
    app = create_app(with_hub(load_config(), tmp_path), hub_transport=FakeHub())
    with local(app) as client:
        assert fleet_tasks(client) == {service.COLLECTOR, service.OUTBOX, service.RETENTION}


@pytest.mark.parametrize("enabled", [False, True])
def test_a_hub_starts_no_collector_and_no_outbox(hub_env: HubEnv, enabled: bool) -> None:
    config = load_config(hub_env.config_path)
    app = create_app(dataclasses.replace(config, fleet=FleetConfig(enabled=enabled)))
    with local(app) as client:
        assert fleet_tasks(client) == {service.RETENTION}
        assert client.get("/api/v1/lanes").json()["lanes"] == []
        assert client.get("/api/v1/health").json()["fleet"] is None
    assert hub_env.bin.calls("claude") == []
    assert not config.claude_home.exists()


def test_a_hub_serves_the_live_page_with_no_claude(
    hub_client_for: ClientFor, hub_env: HubEnv
) -> None:
    assert hub_client_for(FULL).get("/live").status_code == 200
    assert hub_env.bin.calls("claude") == []
    assert not load_config(hub_env.config_path).claude_home.exists()


def test_every_scan_of_everything_is_signalled(
    vigil_env_with_fleet: VigilEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals: list[bool] = []

    async def collect(
        store: Any,
        claude_home: Path,
        machine: str,
        feed: Any,
        scanned: asyncio.Event,
        **options: Any,
    ) -> None:
        while True:
            await scanned.wait()
            scanned.clear()
            signals.append(web.last_scan_at is not None)

    monkeypatch.setattr(collector, "run", collect)
    app = create_app(load_config())
    web = app.state.vigil
    with local(app):
        # One scan at startup, and one more once the watch is in place.
        assert wait_for(lambda: len(signals) >= 2, WITHIN)
    assert all(signals)


def test_a_changed_transcript_is_handed_over_and_asks_for_no_sweep(
    vigil_env_with_fleet: VigilEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    signals = 0
    handed: list[deque[Path]] = []

    async def collect(
        store: Any,
        claude_home: Path,
        machine: str,
        feed: Any,
        scanned: asyncio.Event,
        *,
        changes: deque[Path],
        touches: Any,
    ) -> None:
        nonlocal signals
        handed.append(changes)
        while True:
            await scanned.wait()
            scanned.clear()
            signals += 1

    monkeypatch.setattr(collector, "run", collect)
    app = create_app(load_config())
    web = app.state.vigil
    transcript = sorted(vigil_env_with_fleet.claude_home.glob("projects/*/*.jsonl"))[0]
    with local(app):
        assert wait_for(lambda: signals >= 2, WITHIN)  # at startup, and with the watch in place
        scan = web.last_scan_at
        append_tool_call(transcript, "t9", "Read")
        assert wait_for(lambda: bool(handed[0]) and web.last_scan_at != scan, WITHIN)
        assert list(handed[0]) == [transcript]
    assert signals == 2
    assert handed[0].maxlen is not None


def test_health_says_why_the_sender_fails(
    vigil_env_with_fleet: VigilEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    hub = FakeHub()
    hub.fail = 403
    refused = (
        "the hub refused the request (403): check [hub]'s credential and that the hub lists this "
        "machine ('desk')"
    )
    app = create_app(with_hub(load_config(), tmp_path), hub_transport=hub)
    with local(app) as client:

        def fleet() -> dict[str, Any]:
            return dict(client.get("/api/v1/health").json()["fleet"])

        assert wait_for(lambda: fleet()["last_error"] is not None, WITHIN)
        assert fleet() == {
            "collector_running": True,
            "sender_running": True,
            "last_error": refused,
            "dropped_total": 0,
        }
        assert client.get("/healthz").json().keys() <= {"status", "commit"}
    assert caplog.text.count(refused) == 1


def test_health_counts_the_events_the_hub_dropped(
    vigil_env_with_fleet: VigilEnv, tmp_path: Path
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        if not request.url.path.endswith("/events"):
            return httpx.Response(200, json={"ok": True})
        acked = body["first_seq"] + len(body["events"]) - 1
        return httpx.Response(200, json={"ok": True, "acked": acked, "dropped": 1})

    config = with_hub(load_config(), tmp_path)
    with local(create_app(config, hub_transport=httpx.MockTransport(answer))) as client:
        assert wait_for(
            lambda: client.get("/api/v1/health").json()["fleet"]["dropped_total"] > 0, WITHIN
        )


def test_startup_does_not_wait_for_a_locked_store(vigil_env_with_fleet: VigilEnv) -> None:
    with contextlib.closing(open_store(fleet_path())) as other:
        other.execute("BEGIN IMMEDIATE")
        asked = time.monotonic()
        with local(create_app(load_config())) as client:
            took = time.monotonic() - asked
            assert client.get("/healthz").status_code == 200
            other.rollback()  # or stopping would wait for the pass in flight
    assert took < 3


# Stopping.


class SlowHub(FakeHub):
    """Takes `DELAY` seconds over each batch of events. `asked` is set when one arrives."""

    DELAY = 0.5

    def __init__(self) -> None:
        self.asked = threading.Event()
        super().__init__()

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            self.asked.set()
            time.sleep(self.DELAY)
        return super()._answer(request)


def test_stopping_waits_for_the_step_in_flight_and_leaves_nothing(
    vigil_env_with_fleet: VigilEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    hub = SlowHub()
    config = with_hub(load_config(), tmp_path)

    async def main() -> float:
        app = create_app(config, hub_transport=hub)
        async with app.router.lifespan_context(app):
            assert await asyncio.to_thread(hub.asked.wait, WITHIN)
            asked = time.monotonic()
        took = time.monotonic() - asked
        assert app.state.vigil.feed.closed
        names = {task.get_name() for task in asyncio.all_tasks()}
        assert not {name for name in names if name.startswith("vigil-")}
        assert open_files(fleet_path()) == []
        return took

    gc.collect()  # what other tests left is not this one's
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert asyncio.run(main()) < SlowHub.DELAY + 5
        gc.collect()
    assert [str(one.message) for one in caught if one.category is ResourceWarning] == []
    assert not [record for record in caplog.records if record.exc_info]


def test_the_test_client_stops_the_fleet_cleanly(
    vigil_env_with_fleet: VigilEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    hub = SlowHub()
    before = set(threading.enumerate())
    gc.collect()  # what other tests left is not this one's
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        app = create_app(with_hub(load_config(), tmp_path), hub_transport=hub)
        with local(app) as client:
            assert hub.asked.wait(WITHIN)
            app.state.vigil.feed.close()  # as `vigil serve` does first
            assert fleet_tasks(client) == {service.COLLECTOR, service.OUTBOX, service.RETENTION}
        gc.collect()
    assert [str(one.message) for one in caught if one.category is ResourceWarning] == []
    # The fleet works in asyncio's threads; the watcher's own is another kind, and ends a bit later.
    left = set(threading.enumerate()) - before
    assert [thread.name for thread in left if thread.name.startswith("asyncio")] == []
    assert not [record for record in caplog.records if record.exc_info]


# A failure stays in the fleet.


@pytest.mark.parametrize(
    ("module", "function", "name"),
    [("collector", "run", service.COLLECTOR), ("outbox", "run_outbox", service.OUTBOX)],
)
def test_a_task_that_dies_leaves_the_service_running(
    vigil_env_with_fleet: VigilEnv,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    module: str,
    function: str,
    name: str,
) -> None:
    async def die(*args: Any, **options: Any) -> None:
        raise RuntimeError("placeholder content")

    monkeypatch.setattr(f"vigil.fleet.{module}.{function}", die)
    hub = FakeHub()
    app = create_app(with_hub(load_config(), tmp_path), hub_transport=hub)
    with local(app) as client:
        assert fleet_tasks(client) == {service.COLLECTOR, service.OUTBOX, service.RETENTION} - {
            name
        }
        health = client.get("/api/v1/health").json()["fleet"]
        assert health["collector_running"] == (name != service.COLLECTOR)
        assert health["sender_running"] == (name != service.OUTBOX)
        assert app.state.vigil.watcher_ready.wait(WITHIN)
        assert client.get("/api/v1/health").json()["indexed_sessions"] > 0
        assert wait_for(lambda: ("PUT", "/ingest/desk/sessions") in hub.sent(), WITHIN)
        assert client.get("/live").status_code == 200
        assert client.get("/api/v1/lanes").status_code == 200
    (told,) = [record for record in caplog.records if name in record.getMessage()]
    assert told.levelno == logging.ERROR and "RuntimeError" in told.getMessage()
    assert "placeholder content" not in caplog.text


def test_a_store_that_cannot_be_opened_leaves_the_service_running(
    vigil_env_with_fleet: VigilEnv, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fleet_path().mkdir(parents=True)
    hub = FakeHub()
    app = create_app(with_hub(load_config(), tmp_path), hub_transport=hub)
    with local(app) as client:
        assert app.state.vigil.watcher_ready.wait(WITHIN)
        assert client.get("/").status_code == 200
        assert wait_for(lambda: ("PUT", "/ingest/desk/sessions") in hub.sent(), WITHIN)
        assert fleet_tasks(client) == {service.COLLECTOR, service.OUTBOX, service.RETENTION}
    assert "a live pass failed: OperationalError" in caplog.text
    assert str(tmp_path) not in "".join(
        record.getMessage() for record in caplog.records if record.name.startswith("vigil.fleet")
    )


# The Claude home.


def test_the_claude_home_is_never_written(vigil_env_with_fleet: VigilEnv) -> None:
    home = vigil_env_with_fleet.claude_home
    write_registry(home, NAMED)
    freeze_tree(home)

    def files() -> dict[Path, tuple[int, int]]:
        found = [home, *home.rglob("*")]
        return {path: (path.stat().st_mtime_ns, path.stat().st_size) for path in found}

    before = files()

    def both_passes_ran() -> bool:
        with contextlib.closing(open_store(fleet_path())) as conn:
            others = "SELECT count(*) FROM events WHERE session != ?"
            swept = conn.execute(others, (NAMED,)).fetchone()[0]
            return bool(swept) and count(conn, "session.state_changed") > 0

    with local(create_app(load_config())) as client:
        assert wait_for(both_passes_ran, WITHIN)
        assert client.get("/api/v1/lanes").status_code == 200
    assert files() == before


# From a transcript to the hub.


def test_claude_activity_reaches_the_hubs_lanes(
    vigil_env_with_fleet: VigilEnv,
    fleet_db: sqlite3.Connection,
    sender_to_hub: EventSender,
    hub_client_for: ClientFor,
) -> None:
    """One collector pass, then as many outbox steps as it takes, one by one."""
    bring_up_to_date(vigil_env_with_fleet.claude_home)
    stats = collect_files(fleet_db, claude_code(vigil_env_with_fleet.claude_home), "desk")
    for _ in range(100):
        if get_cursor(fleet_db, HUB, epoch(fleet_db)) == last_seq(fleet_db):
            break
        sender_to_hub.step(fleet_db)
        assert sender_to_hub.last_error is None
    data = hub_client_for(READ).get("/api/v1/lanes?minutes=1440").json()
    assert stats.events_new > 0 and data["cursor"] == last_seq(fleet_db)
    assert data["machines"] == ["desk"]
    assert NAMED in {lane["run"] for lane in data["lanes"]}


def test_the_running_service_keeps_the_hub_up_to_date(
    hub_env: HubEnv,
    hub_transport: HubRelay,
    hub_client_for: ClientFor,
    vigil_env_with_fleet: VigilEnv,
    tmp_path: Path,
) -> None:
    """The walking skeleton: the service's own tasks, from a transcript to the hub's lanes."""
    hub_db = hub_env.data_dir / "fleet.db"
    assert fleet_path() != hub_db
    bring_up_to_date(vigil_env_with_fleet.claude_home)
    project = vigil_env_with_fleet.claude_home / "projects" / FIXTURE_PROJECT_DIR
    write_registry(vigil_env_with_fleet.claude_home, NAMED)  # NAMED is open
    runs = {path.stem for path in project.glob("*.jsonl")}
    assert len(runs) == 6
    hub = hub_client_for(READ)

    def lanes() -> set[str]:
        data = hub.get("/api/v1/lanes?minutes=1440").json()
        return {lane["run"] for lane in data["lanes"] if lane["machine"] == "desk"}

    def cursor() -> int:
        return int(hub.get("/api/v1/fleet/cursor").json()["cursor"])

    def new_call_arrived() -> bool:
        with contextlib.closing(open_store(hub_db)) as conn:
            query = "SELECT count(*) FROM events WHERE attrs LIKE '%call-appended%'"
            return bool(conn.execute(query).fetchone()[0])

    config = with_hub(load_config(), tmp_path)
    with local(create_app(config, hub_transport=hub_transport)):
        assert wait_for(lambda: runs <= lanes(), WITHIN)
        before = cursor()
        assert not new_call_arrived()
        append_tool_call(project / f"{NAMED}.jsonl", "call-appended", "Read")
        assert wait_for(new_call_arrived, WITHIN)
        assert cursor() > before


def test_a_hub_deletes_what_has_expired(hub_env: HubEnv) -> None:
    old = datetime.now(UTC) - timedelta(days=40)
    path = hub_env.data_dir / "fleet.db"
    with contextlib.closing(open_store(path)) as conn:
        ends = make_event(name="session.ended", at=old + timedelta(hours=1))
        append(conn, [make_event(at=old), ends], received_at=old)

        def names() -> list[str]:
            return [row[0] for row in conn.execute("SELECT name FROM events")]

        with local(create_app(load_config(hub_env.config_path))):
            assert wait_for(lambda: names() == ["session.ended"], WITHIN)
    assert hub_env.bin.calls("claude") == []


def test_a_hub_with_no_store_yet_gets_none_from_retention(hub_env: HubEnv) -> None:
    with local(create_app(load_config(hub_env.config_path))) as client:
        assert fleet_tasks(client) == {service.RETENTION}
    assert not (hub_env.data_dir / "fleet.db").exists()
