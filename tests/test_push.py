"""The push client (`vigil.push`): this machine's snapshot, sent to a hub."""

import json
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import vigil
from tests.conftest import FakeBin
from vigil.config import Config
from vigil.index.queries import set_meta
from vigil.index.scanner import link_chains
from vigil.push import SNAPSHOT_DAYS, build_snapshot
from vigil.web import LiveStatus

NAMED = "e47d2def-0bb3-4d50-9f9c-8e38e4cdcfba"
NEWEST = "f26f1b2c-d3b2-4389-b0ed-aba7e19e8594"
PLAIN = "7fb815ab-28b5-4123-85d0-64e6fd3b4141"
FORKED = "68e04fa1-b95c-4610-8221-261395d0ca5d"
HANDMADE = "11111111-1111-4111-8111-111111111111"
NEWEST_ACTIVITY = datetime(2026, 11, 17, 15, 8, 21, 286000, tzinfo=UTC)
"""When the newest fixture session was last active."""
JUST_AFTER = NEWEST_ACTIVITY + timedelta(minutes=1)
LAPTOP = Config(machine="laptop")

_HELP = "2.1.312 (Claude Code)\n  --bg  Start in the background\n  attach\n  agents\n"
_AGENTS_CLAUDE = """#!{python}
import json, os, sys
with open({log!r}, "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
if "agents" in sys.argv[1:]:
    with open({agents!r}) as handle:
        sys.stdout.write(handle.read())
else:
    sys.stdout.write({help!r})
"""


def install_agents_claude(fake_bin: FakeBin, live: list[dict[str, Any]]) -> Path:
    """A fake `claude` whose `agents --json` prints what the returned file holds (`live` at
    first; rewrite the file to change it). It records its argv like every FakeBin program."""
    fake_bin.install("claude")
    agents = fake_bin.directory / ".agents.json"
    agents.write_text(json.dumps(live))
    (fake_bin.directory / "claude").write_text(
        _AGENTS_CLAUDE.format(
            python=sys.executable,
            log=str(fake_bin.directory / ".calls" / "claude.jsonl"),
            agents=str(agents),
            help=_HELP,
        )
    )
    return agents


def ids(snapshot: dict[str, Any]) -> list[str]:
    return [session["id"] for session in snapshot["sessions"]]


def test_snapshot_contents(index_db: sqlite3.Connection, fake_bin: FakeBin) -> None:
    with index_db:
        index_db.execute(
            "UPDATE sessions SET previous_session_id = ? WHERE session_id = ?", (PLAIN, FORKED)
        )
        link_chains(index_db)
    set_meta(index_db, NAMED, archived=True)
    live = LiveStatus()

    snapshot = build_snapshot(index_db, LAPTOP, live, JUST_AFTER)
    assert snapshot["format"] == 1
    assert snapshot["machine"] == "laptop"
    assert snapshot["generated_at"].startswith("2026-11-17T15:09:21")
    assert snapshot["vigil_version"] == vigil.__version__
    assert snapshot["live_checked_at"] is None
    sent = ids(snapshot)
    assert sent[0] == NEWEST  # newest activity first
    assert FORKED in sent and PLAIN not in sent  # one per chain, by its newest session
    assert NAMED not in sent  # archived
    assert HANDMADE in sent and len(sent) == 5
    assert all(session["machine"] == "laptop" for session in snapshot["sessions"])
    assert all(isinstance(session["remote_urls"], list) for session in snapshot["sessions"])
    assert {session["status"] for session in snapshot["sessions"]} == {"unknown"}  # no probe
    assert fake_bin.calls("claude") == []

    # Only the last 30 days: HANDMADE (10:00 that day) falls out when `now` is 30 days after noon.
    noon = datetime(2026, 11, 17, 12, 0, tzinfo=UTC) + timedelta(days=SNAPSHOT_DAYS)
    assert HANDMADE not in ids(build_snapshot(index_db, LAPTOP, live, noon))
    assert len(ids(build_snapshot(index_db, LAPTOP, live, noon))) == 4
    assert build_snapshot(index_db, LAPTOP, live, JUST_AFTER + timedelta(days=31))["sessions"] == []


def test_snapshot_uses_page_probe(index_db: sqlite3.Connection, fake_bin: FakeBin) -> None:
    install_agents_claude(fake_bin, [{"sessionId": NEWEST, "kind": "background", "status": "busy"}])
    wall = datetime(2026, 11, 17, 15, 9, tzinfo=UTC)
    live = LiveStatus(wall=lambda: wall)
    live.get()  # as a page would
    calls = len(fake_bin.calls("claude"))

    snapshot = build_snapshot(index_db, LAPTOP, live, JUST_AFTER)
    assert snapshot["live_checked_at"] == "2026-11-17T15:09:00.000000+00:00"
    by_id = {session["id"]: session for session in snapshot["sessions"]}
    assert by_id[NEWEST]["status"] == "background" and by_id[NEWEST]["busy"] is True
    assert by_id[NAMED]["status"] == "idle"
    assert len(fake_bin.calls("claude")) == calls  # no new probe


# HubPusher (vigil hub, Task 18).
import shutil  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from tests.conftest import PUSH_LAPTOP, FakeHub, HubEnv, HubRelay, snapshot_body  # noqa: E402
from vigil.config import HubClientConfig, load_config  # noqa: E402
from vigil.hub import HubStore  # noqa: E402
from vigil.index.db import to_db  # noqa: E402
from vigil.push import (  # noqa: E402
    BACKOFF_MAX,
    BACKOFF_START,
    HEARTBEAT_EVERY,
    PUSH_MIN_INTERVAL,
    HubPusher,
)
from vigil.web.app import create_app  # noqa: E402
from vigil.wire import canonical_digest  # noqa: E402

HUB = "https://hub.example.com"
WALL = datetime(2026, 11, 25, 18, 5, tzinfo=UTC)
ACCESS_ID = "client-id-placeholder.access"
ACCESS_SECRET = "access-secret-placeholder-" + "5" * 16
PUT = ("PUT", "/ingest/laptop/sessions")
HEARTBEAT = ("POST", "/ingest/laptop/heartbeat")


class FakeClock:
    """A monotonic clock that moves only when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def private_file(path: Path, text: str) -> Path:
    path.write_text(text + "\n")
    path.chmod(0o600)
    return path


def bearer(tmp_path: Path) -> HubClientConfig:
    return HubClientConfig(url=HUB, token_file=private_file(tmp_path / "hub-token", PUSH_LAPTOP))


def access(tmp_path: Path) -> HubClientConfig:
    secret = private_file(tmp_path / "hub-secret", ACCESS_SECRET)
    return HubClientConfig(url=HUB, access_client_id=ACCESS_ID, access_secret_file=secret)


def make_pusher(
    config: HubClientConfig, transport: httpx.BaseTransport, clock: FakeClock
) -> HubPusher:
    return HubPusher(config, "laptop", transport=transport, clock=clock, wall=lambda: WALL)


def snapshot(title: str = "placeholder 0") -> dict[str, Any]:
    """`snapshot_body()` with its first session titled `title`."""
    body = snapshot_body()
    body["sessions"][0]["title"] = title
    body["sessions"][0]["name"] = title
    return body


def test_push_on_change(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    a = snapshot()
    pusher.offer(a)
    pusher.step()
    assert hub.sent() == [PUT]
    assert json.loads(hub.requests[0].content) == a
    assert hub.requests[0].headers["content-type"] == "application/json"
    pusher.offer(json.loads(json.dumps(a)))  # the same sessions again
    clock.advance(10)
    pusher.step()
    assert hub.sent() == [PUT]
    status = pusher.status()
    assert status.url == HUB and status.last_push_at == WALL and status.last_error is None


def test_push_debounced(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    pusher.offer(snapshot())
    pusher.step()
    clock.advance(2)
    b = snapshot("changed")
    pusher.offer(b)
    assert pusher.step() == pytest.approx(PUSH_MIN_INTERVAL - 2)
    assert hub.sent() == [PUT]
    clock.advance(2.9)
    pusher.step()
    assert hub.sent() == [PUT]
    clock.advance(0.1)
    pusher.step()
    assert hub.sent() == [PUT, PUT]
    assert json.loads(hub.requests[1].content) == b


def test_heartbeat_when_idle(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    a = snapshot()
    pusher.offer(a)
    assert pusher.step() == pytest.approx(HEARTBEAT_EVERY)
    clock.advance(59)
    assert pusher.step() == pytest.approx(1)
    assert hub.sent() == [PUT]
    clock.advance(1)
    assert pusher.step() == pytest.approx(HEARTBEAT_EVERY)
    assert hub.sent() == [PUT, HEARTBEAT]
    assert json.loads(hub.requests[1].content) == {
        "generated_at": to_db(WALL),
        "digest": canonical_digest(a["sessions"]),
    }
    clock.advance(HEARTBEAT_EVERY)
    pusher.step()
    assert hub.sent() == [PUT, HEARTBEAT, HEARTBEAT]


def test_heartbeat_409_sends_snapshot(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    a = snapshot()
    pusher.offer(a)
    pusher.step()
    clock.advance(HEARTBEAT_EVERY)
    hub.script = [409]
    pusher.step()
    assert hub.sent() == [PUT, HEARTBEAT, PUT]
    assert json.loads(hub.requests[2].content) == a
    assert pusher.status().last_error is None
    clock.advance(HEARTBEAT_EVERY)
    pusher.step()
    assert hub.sent()[-1] == HEARTBEAT


@pytest.mark.parametrize("failure", [503, httpx.ConnectError, httpx.ConnectTimeout])
def test_backoff(tmp_path: Path, failure: int | type[httpx.TransportError]) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    hub.fail = failure
    pusher.offer(snapshot())
    assert pusher.step() == pytest.approx(BACKOFF_START)
    assert hub.sent() == [PUT]
    first_error = pusher.status().last_error
    assert first_error is not None and first_error.startswith("push: ")
    assert pusher.status().last_push_at is None
    tries = 1
    for wait in (5, 10, 20, 40, 80, 160, 300, 300, 300):
        clock.advance(wait - 0.5)
        assert pusher.step() == pytest.approx(0.5)  # nothing during back-off
        assert len(hub.requests) == tries
        clock.advance(0.5)
        delay = pusher.step()
        tries += 1
        assert len(hub.requests) == tries
        assert delay == pytest.approx(min(wait * 2, BACKOFF_MAX))
    # The hub is back: the next try works and clears the error.
    hub.fail = None
    clock.advance(BACKOFF_MAX)
    pusher.step()
    assert len(hub.requests) == tries + 1
    status = pusher.status()
    assert status.last_error is None and status.last_push_at == WALL
    # A new failure backs off from the start again.
    hub.fail = failure
    pusher.offer(snapshot("changed"))
    clock.advance(PUSH_MIN_INTERVAL)
    assert pusher.step() == pytest.approx(BACKOFF_START)
    assert pusher.status().last_error is not None


def test_heartbeat_failure_backs_off(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    pusher.offer(snapshot())
    pusher.step()
    clock.advance(HEARTBEAT_EVERY)
    hub.fail = 500
    assert pusher.step() == pytest.approx(BACKOFF_START)
    error = pusher.status().last_error
    assert error is not None and error.startswith("heartbeat: ") and "500" in error
    assert pusher.status().last_push_at == WALL  # the last accepted push is still shown
    clock.advance(BACKOFF_START)
    pusher.step()
    assert hub.sent() == [PUT, HEARTBEAT, HEARTBEAT]


def test_redirect_not_followed(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    pusher = make_pusher(bearer(tmp_path), hub, clock)
    hub.script = [httpx.Response(307, headers={"Location": "https://other.example/"})]
    pusher.offer(snapshot())
    pusher.step()
    error = pusher.status().last_error
    assert error is not None and "redirect" in error
    assert [request.url.host for request in hub.requests] == ["hub.example.com"]
    clock.advance(BACKOFF_START)
    pusher.step()
    assert [request.url.host for request in hub.requests] == ["hub.example.com"] * 2


def test_credentials_only_to_hub(tmp_path: Path) -> None:
    for config in (bearer(tmp_path), access(tmp_path)):
        hub, clock = FakeHub(), FakeClock()
        pusher = make_pusher(config, hub, clock)
        pusher.offer(snapshot())
        pusher.step()
        clock.advance(HEARTBEAT_EVERY)
        pusher.step()
        assert hub.sent() == [PUT, HEARTBEAT]
        for request in hub.requests:
            assert (request.url.scheme, request.url.host, request.url.port) == (
                "https",
                "hub.example.com",
                None,
            )
            headers = request.headers
            if config.token_file is not None:
                assert headers["authorization"] == f"Bearer {PUSH_LAPTOP}"
                assert not [name for name in headers if name.lower().startswith("cf-access")]
            else:
                assert headers["cf-access-client-id"] == ACCESS_ID
                assert headers["cf-access-client-secret"] == ACCESS_SECRET
                assert "authorization" not in headers


def test_last_error_never_holds_the_credential(tmp_path: Path) -> None:
    def echo_credentials(request: httpx.Request) -> httpx.Response:
        sent = request.headers.get("authorization") or request.headers["cf-access-client-secret"]
        raise httpx.ConnectError(f"refused while sending {sent}", request=request)

    for config, secret in ((bearer(tmp_path), PUSH_LAPTOP), (access(tmp_path), ACCESS_SECRET)):
        pusher = make_pusher(config, httpx.MockTransport(echo_credentials), FakeClock())
        pusher.offer(snapshot())
        pusher.step()
        error = pusher.status().last_error
        assert error is not None and "***" in error and secret not in error


def test_unusable_token_file_sends_nothing(tmp_path: Path) -> None:
    hub, clock = FakeHub(), FakeClock()
    config = bearer(tmp_path)
    assert config.token_file is not None
    config.token_file.chmod(0o644)
    pusher = make_pusher(config, hub, clock)
    pusher.offer(snapshot())
    assert pusher.step() == pytest.approx(BACKOFF_START)
    assert hub.requests == []
    error = pusher.status().last_error
    assert error is not None and "token file" in error and PUSH_LAPTOP not in error


def hub_store(app: FastAPI) -> HubStore:
    store = app.state.vigil.hub
    assert isinstance(store, HubStore)
    return store


def laptop_sessions(app: FastAPI) -> int:
    (laptop,) = [state for state in hub_store(app).machines() if state.name == "laptop"]
    assert laptop.last_snapshot_at is not None
    return laptop.session_count


def test_hub_restart_recovers(
    hub_env: HubEnv,
    hub_app: FastAPI,
    hub_transport: HubRelay,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub_transport, clock=clock)
    a = snapshot()
    pusher.offer(a)
    pusher.step()
    assert pusher.status().last_error is None
    assert laptop_sessions(hub_app) == len(a["sessions"])

    # The hub goes down and comes back on an empty data dir.
    hub_transport.down = True
    clock.advance(HEARTBEAT_EVERY)
    assert pusher.step() == pytest.approx(BACKOFF_START)
    error = pusher.status().last_error
    assert error is not None and "cannot reach the hub" in error
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "empty-data"))
    fresh = create_app(load_config(hub_env.config_path))
    hub_transport.restart(fresh)
    hub_transport.down = False
    assert hub_store(fresh).sessions() == []

    clock.advance(BACKOFF_START)
    pusher.step()  # heartbeat, 409, then the snapshot in the same step
    assert pusher.status().last_error is None
    assert laptop_sessions(fresh) == len(a["sessions"])
    assert {row.title for row in hub_store(fresh).sessions()} == {"placeholder 0", "placeholder 1"}


def test_hub_restart_with_older_snapshot_recovers(
    hub_env: HubEnv,
    hub_app: FastAPI,
    hub_transport: HubRelay,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub_transport, clock=clock)
    pusher.offer(snapshot())
    pusher.step()
    older = tmp_path / "older-data"
    shutil.copytree(hub_env.data_dir / "hub", older / "vigil" / "hub")
    pusher.offer(snapshot("newer"))
    clock.advance(PUSH_MIN_INTERVAL)
    pusher.step()
    assert "newer" in {row.title for row in hub_store(hub_app).sessions()}

    monkeypatch.setenv("XDG_DATA_HOME", str(older))
    fresh = create_app(load_config(hub_env.config_path))
    hub_transport.restart(fresh)
    assert "newer" not in {row.title for row in hub_store(fresh).sessions()}
    clock.advance(HEARTBEAT_EVERY)
    pusher.step()
    assert pusher.status().last_error is None
    assert "newer" in {row.title for row in hub_store(fresh).sessions()}


# The push loop (vigil hub, Task 19).
import asyncio  # noqa: E402
import logging  # noqa: E402
from collections.abc import Awaitable, Callable  # noqa: E402

import vigil.push  # noqa: E402
from vigil.index.db import connect  # noqa: E402
from vigil.push import run_push_loop  # noqa: E402

LIVE_INTERVAL = 900


class FakeWall:
    """A wall clock that moves only when told to."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 17, 15, 9, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Push and heartbeat intervals of milliseconds, so the loop's waits (real time) are short."""
    monkeypatch.setattr(vigil.push, "PUSH_MIN_INTERVAL", 0.001)
    monkeypatch.setattr(vigil.push, "HEARTBEAT_EVERY", 0.02)
    monkeypatch.setattr(vigil.push, "BACKOFF_START", 0.005)
    monkeypatch.setattr(vigil.push, "BACKOFF_MAX", 0.02)


async def until(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    """Wait, a few milliseconds at a time, until `condition()` holds; fail after `timeout`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        assert loop.time() < deadline, "timed out waiting"
        await asyncio.sleep(0.002)


def puts(hub: FakeHub) -> list[dict[str, Any]]:
    return [json.loads(request.content) for request in hub.requests if request.method == "PUT"]


def builder(index: Path, live: LiveStatus) -> Callable[[], dict[str, Any]]:
    def build() -> dict[str, Any]:
        conn = connect(index)  # in the loop's thread: a connection belongs to its thread
        try:
            return build_snapshot(conn, LAPTOP, live, JUST_AFTER)
        finally:
            conn.close()

    return build


def run_loop(
    body: Callable[[asyncio.Event, asyncio.Task[None]], Awaitable[None]],
    pusher: HubPusher,
    build: Callable[[], dict[str, Any]],
    live: LiveStatus,
    wall: FakeWall,
) -> None:
    async def main() -> None:
        changed = asyncio.Event()
        task = asyncio.create_task(
            run_push_loop(pusher, build, live, LIVE_INTERVAL, changed, wall=wall)
        )
        try:
            await body(changed, task)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(main())


def by_id(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {session["id"]: session for session in snapshot["sessions"]}


def test_loop_pushes_after_scan_and_probe(
    index_db: sqlite3.Connection, fake_bin: FakeBin, tmp_path: Path, quick: None
) -> None:
    agents = install_agents_claude(fake_bin, [])
    wall = FakeWall()
    live = LiveStatus(wall=wall)
    hub = FakeHub()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub)
    index = tmp_path / "data" / "index.db"

    async def body(changed: asyncio.Event, task: asyncio.Task[None]) -> None:
        # At start: one probe, then the snapshot.
        await until(lambda: len(puts(hub)) == 1)
        assert by_id(puts(hub)[0])[NEWEST]["status"] == "idle"
        probes = len([call for call in fake_bin.calls("claude") if "agents" in call.argv])
        assert probes == 1

        # The index changes (a scan): the next snapshot has it.
        set_meta(index_db, NEWEST, label="labelled")
        changed.set()
        await until(lambda: len(puts(hub)) == 2)
        assert by_id(puts(hub)[1])[NEWEST]["label"] == "labelled"

        # A session goes live; the loop probes `live_interval` after its last probe.
        agents.write_text(json.dumps([{"sessionId": NEWEST, "kind": "background"}]))
        sent = len(hub.requests)
        await until(lambda: len(hub.requests) >= sent + 2)  # two heartbeats later,
        assert len(puts(hub)) == 2  # not probed yet
        wall.now += timedelta(seconds=LIVE_INTERVAL)
        await until(lambda: len(puts(hub)) == 3)
        assert by_id(puts(hub)[2])[NEWEST]["status"] == "background"
        assert puts(hub)[2]["live_checked_at"] == to_db(wall.now)

        # Nothing new: heartbeats only.
        sent = len(hub.requests)
        await until(lambda: len(hub.requests) >= sent + 3)
        assert {request.method for request in hub.requests[sent:]} == {"POST"}
        assert len(puts(hub)) == 3
        assert not task.done()

    run_loop(body, pusher, builder(index, live), live, wall)


def test_loop_uses_a_page_probe(
    index_db: sqlite3.Connection, fake_bin: FakeBin, tmp_path: Path, quick: None
) -> None:
    agents = install_agents_claude(fake_bin, [])
    wall = FakeWall()
    live = LiveStatus(wall=wall)
    hub = FakeHub()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub)

    async def body(changed: asyncio.Event, task: asyncio.Task[None]) -> None:
        await until(lambda: len(puts(hub)) == 1)
        agents.write_text(json.dumps([{"sessionId": NEWEST, "kind": "interactive"}]))
        wall.now += timedelta(seconds=10)
        await asyncio.to_thread(live.get, fresh=True)  # as a page would
        await until(lambda: len(puts(hub)) == 2)
        assert by_id(puts(hub)[1])[NEWEST]["status"] == "running"

    run_loop(body, pusher, builder(tmp_path / "data" / "index.db", live), live, wall)


def test_loop_survives_build_error(
    index_db: sqlite3.Connection,
    fake_bin: FakeBin,
    tmp_path: Path,
    quick: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    wall = FakeWall()
    live = LiveStatus(wall=wall)
    hub = FakeHub()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub)
    build = builder(tmp_path / "data" / "index.db", live)
    calls = [0]

    def flaky() -> dict[str, Any]:
        calls[0] += 1
        if calls[0] == 1:
            raise RuntimeError("index unreadable")
        return build()

    async def body(changed: asyncio.Event, task: asyncio.Task[None]) -> None:
        await until(lambda: calls[0] >= 1)
        changed.set()
        await until(lambda: len(puts(hub)) == 1)
        assert not task.done()

    with caplog.at_level(logging.ERROR, logger="vigil.push"):
        run_loop(body, pusher, flaky, live, wall)
    assert "building the snapshot failed" in caplog.text
    assert "index unreadable" in caplog.text


# What a live session waits for from a person (`waiting_on`).
import vigil.wire  # noqa: E402

PENDING_TOOL = (
    '{"type": "user", "message": {"role": "user", "content": "placeholder prompt"}}\n'
    '{"type": "assistant", "message": {"id": "msg_1", "role": "assistant", "content": '
    '[{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]}}\n'
)


def test_snapshot_carries_waiting_on(
    index_db: sqlite3.Connection, fake_bin: FakeBin, tmp_path: Path
) -> None:
    pending = tmp_path / "pending.jsonl"
    pending.write_text(PENDING_TOOL)
    with index_db:
        index_db.execute(
            "UPDATE sessions SET transcript_path = ? WHERE session_id = ?", (str(pending), FORKED)
        )
    install_agents_claude(
        fake_bin,
        [
            {"sessionId": NEWEST, "kind": "background", "status": "busy"},
            {"sessionId": FORKED, "kind": "interactive", "status": "waiting"},
            {"sessionId": HANDMADE, "kind": "interactive", "status": "idle"},
        ],
    )
    live = LiveStatus(wall=lambda: JUST_AFTER)
    live.get()
    by_id = {s["id"]: s for s in build_snapshot(index_db, LAPTOP, live, JUST_AFTER)["sessions"]}
    assert by_id[FORKED]["waiting_on"] == "permission"
    assert by_id[NEWEST]["waiting_on"] is None  # busy
    assert by_id[HANDMADE]["waiting_on"] is None  # its transcript ends with the user's record
    assert all(s["waiting_on"] is None for i, s in by_id.items() if i not in (FORKED,))


def test_push_to_a_hub_that_predates_waiting_on(
    hub_app: FastAPI,
    hub_transport: HubRelay,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = snapshot()
    body["sessions"][0].update(status="running", waiting_on="permission")
    assert body["format"] == 1  # the field needs no new snapshot format

    # An older hub knows nothing of the field: like any key it does not know, it never reads it.
    current = vigil.wire.parse_session

    def older(data: Any, where: str, machine: str) -> dict[str, Any]:
        known = {k: v for k, v in data.items() if k != "waiting_on"}
        return current(known, where, machine)

    monkeypatch.setattr(vigil.wire, "parse_session", older)
    clock = FakeClock()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub_transport, clock=clock)
    pusher.offer(body)
    pusher.step()
    assert pusher.status().last_error is None
    assert {row.waiting_on for row in hub_store(hub_app).sessions()} == {None}

    # This hub keeps it.
    monkeypatch.setattr(vigil.wire, "parse_session", current)
    body["sessions"][0]["title"] = "placeholder changed"
    pusher.offer(body)
    clock.advance(PUSH_MIN_INTERVAL)
    pusher.step()
    assert pusher.status().last_error is None
    rows = {row.session_id: row for row in hub_store(hub_app).sessions()}
    assert rows[body["sessions"][0]["id"]].waiting_on == "permission"


# A probe that failed (vigil#107).


def test_snapshot_after_a_failed_probe_is_unknown(
    index_db: sqlite3.Connection, fake_bin: FakeBin
) -> None:
    agents = install_agents_claude(fake_bin, [])
    wall = datetime(2026, 11, 17, 15, 9, tzinfo=UTC)
    live = LiveStatus(wall=lambda: wall)
    live.get()
    before = build_snapshot(index_db, LAPTOP, live, JUST_AFTER)
    assert {s["status"] for s in before["sessions"]} == {"idle"}

    agents.write_text("[{")
    live.get(fresh=True)
    after = build_snapshot(index_db, LAPTOP, live, JUST_AFTER)
    assert {s["status"] for s in after["sessions"]} == {"unknown"}
    assert after["live_checked_at"] == "2026-11-17T15:09:00.000000+00:00"


# What may leave the machine (`hub.share`, `vigil.scrub`).
from vigil.push import FIXED_FIELDS, SNIPPET_FIELDS, TITLE_FIELDS  # noqa: E402
from vigil.wire import FIELDS, TEXT_LIMIT, Kind  # noqa: E402

TITLE_TEXT, LABEL_TEXT, NOTE_TEXT = "words-of-title", "words-of-label", "words-of-note"
PROMPT_TEXT, USER_TEXT, REPLY_TEXT = "words-of-prompt", "words-of-user", "words-of-reply"
FAKE_KEY = "gh" + "p_" + "a1B2c3D4" * 4


def sharing(share: str) -> Config:
    return Config(machine="laptop", hub=HubClientConfig(url=HUB, share=share))  # type: ignore[arg-type]


def encoded(path: Path) -> str:
    """`path` as Claude Code writes it in a transcript folder's name."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def fill_text(index_db: sqlite3.Connection, home: Path) -> None:
    """Give NEWEST a marked word, the home path, and a made-up key in every free text."""
    tail = f" in {home}/src/app with {FAKE_KEY}"
    with index_db:
        index_db.execute(
            "UPDATE sessions SET title = ?, first_prompt = ?, last_user = ?, last_assistant = ?, "
            "cwd = ?, project_key = ?, git_branch = ?, transcript_path = ? WHERE session_id = ?",
            (
                TITLE_TEXT + tail,
                PROMPT_TEXT + tail,
                USER_TEXT + tail,
                REPLY_TEXT + tail,
                f"{home}/src/app",
                f"{home}/src/app",
                f"fix/{FAKE_KEY}",
                f"{home}/.claude/projects/{encoded(home)}-src-app/x.jsonl",
                NEWEST,
            ),
        )
    set_meta(index_db, NEWEST, label=LABEL_TEXT + tail, note=NOTE_TEXT + tail)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "alex"
    path.mkdir()
    monkeypatch.setenv("HOME", str(path))
    return path


@pytest.mark.parametrize(
    ("share", "sent", "withheld"),
    [
        (
            "snippets",
            [TITLE_TEXT, LABEL_TEXT, NOTE_TEXT, PROMPT_TEXT, USER_TEXT, REPLY_TEXT],
            [],
        ),
        ("titles", [TITLE_TEXT, LABEL_TEXT], [NOTE_TEXT, PROMPT_TEXT, USER_TEXT, REPLY_TEXT]),
        ("none", [], [TITLE_TEXT, LABEL_TEXT, NOTE_TEXT, PROMPT_TEXT, USER_TEXT, REPLY_TEXT]),
    ],
)
def test_share_levels_on_the_bytes_sent(
    index_db: sqlite3.Connection,
    fake_bin: FakeBin,
    tmp_path: Path,
    home: Path,
    share: str,
    sent: list[str],
    withheld: list[str],
) -> None:
    fill_text(index_db, home)
    hub = FakeHub()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub)
    pusher.offer(build_snapshot(index_db, sharing(share), LiveStatus(), JUST_AFTER))
    pusher.step()

    body = hub.requests[0].content.decode()
    assert [text for text in sent if text not in body] == []
    assert [text for text in withheld if text in body] == []
    assert FAKE_KEY not in body
    assert str(home) not in body and encoded(home) not in body
    session = by_id(json.loads(body))[NEWEST]
    assert session["cwd"] == session["project_key"] == "~/src/app"
    assert session["git_branch"] == "fix/[redacted]"
    assert session["transcript_path"] == "~/.claude/projects/~-src-app/x.jsonl"
    vigil.wire.parse_snapshot(hub.requests[0].content, "laptop")  # a hub takes it


def test_every_field_is_decided() -> None:
    """A new field of the record is scrubbed unless it is listed; list a new piece of text in
    `TITLE_FIELDS` or `SNIPPET_FIELDS`."""
    listed = TITLE_FIELDS | SNIPPET_FIELDS | FIXED_FIELDS
    assert listed <= FIELDS.keys()
    assert not TITLE_FIELDS & SNIPPET_FIELDS and not FIXED_FIELDS & (TITLE_FIELDS | SNIPPET_FIELDS)
    assert {name for name, kind in FIELDS.items() if kind is Kind.SNIPPET} <= SNIPPET_FIELDS
    assert FIELDS.keys() - listed == {
        "cwd", "git_branch", "version", "models", "project_key", "project_label",
        "transcript_path", "pinned", "archived", "message_count", "busy", "stale",
        "received_at", "resume_url", "machine_url",
    }  # fmt: skip


def test_home_folder_name_is_not_a_project_label(
    index_db: sqlite3.Connection, fake_bin: FakeBin, home: Path
) -> None:
    with index_db:
        index_db.execute(
            "UPDATE sessions SET cwd = ?, project_key = ?, project_label = ? WHERE session_id = ?",
            (str(home), str(home), home.name, NEWEST),
        )
    session = by_id(build_snapshot(index_db, LAPTOP, LiveStatus(), JUST_AFTER))[NEWEST]
    assert (session["cwd"], session["project_key"], session["project_label"]) == ("~", "~", "~")


def test_the_wire_cut_cannot_split_a_marker(
    index_db: sqlite3.Connection, fake_bin: FakeBin
) -> None:
    set_meta(index_db, NEWEST, note="x" * (TEXT_LIMIT - 4) + " " + FAKE_KEY)
    session = by_id(build_snapshot(index_db, LAPTOP, LiveStatus(), JUST_AFTER))[NEWEST]
    assert session["note"] == "x" * (TEXT_LIMIT - 4) + " "


def test_a_changed_setting_is_sent_once(
    index_db: sqlite3.Connection, fake_bin: FakeBin, tmp_path: Path, home: Path
) -> None:
    fill_text(index_db, home)
    hub = FakeHub()
    clock = FakeClock()
    pusher = HubPusher(bearer(tmp_path), "laptop", transport=hub, clock=clock)

    def offer(share: str) -> None:
        pusher.offer(build_snapshot(index_db, sharing(share), LiveStatus(), JUST_AFTER))
        clock.advance(PUSH_MIN_INTERVAL)
        pusher.step()

    offer("snippets")
    offer("none")
    assert len(puts(hub)) == 2
    assert by_id(puts(hub)[1])[NEWEST]["last_user"] is None
    offer("none")
    assert len(puts(hub)) == 2
