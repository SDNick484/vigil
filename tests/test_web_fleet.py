"""The live view (`vigil.web.fleet`): the lanes API, the change stream, and the page."""

import asyncio
import contextlib
import json
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import AsyncGenerator, Callable, MutableMapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from tests.conftest import (
    FULL,
    HUB_HOST,
    HUB_REMOTE_PEER,
    HUB_URL,
    PUSH_DESK,
    READ,
    HubEnv,
    batch,
    make_event,
    snapshot_body,
    state_event,
)
from vigil.commands.serve import STOP_WITHIN
from vigil.fleet.events import AttrValue, Event
from vigil.fleet.feed import FleetFeed
from vigil.fleet.store import append, open_store
from vigil.web.fleet import LIVE_CSP, stream_events
from vigil.wire import parse_snapshot

ClientFor = Callable[..., TestClient]

SVG_NAMESPACE = "http://www.w3.org/2000/svg"
"""SVG elements cannot be created without it. It names a namespace and is never fetched."""


def ingest(hub_client_for: ClientFor, count: int, first_seq: int = 1) -> None:
    body = batch(first_seq=first_seq, count=count)
    assert hub_client_for(PUSH_DESK).post("/ingest/desk/events", json=body).status_code == 200


# The lanes and the cursor.


def test_lanes_on_a_hub_after_ingest(hub_client_for: ClientFor) -> None:
    ingest(hub_client_for, 2)
    data = hub_client_for(READ).get("/api/v1/lanes").json()
    assert data["cursor"] == 2 and data["machines"] == ["desk"] and len(data["lanes"]) == 1


def test_lanes_on_a_hub_with_nothing_yet(hub_client_for: ClientFor) -> None:
    data = hub_client_for(READ).get("/api/v1/lanes").json()
    assert data["cursor"] == 0 and data["machines"] == [] and data["lanes"] == []


def test_the_window_ends_now_by_the_servers_clock(hub_client_for: ClientFor) -> None:
    client = hub_client_for(READ)
    for query, length in (("", 180), ("?minutes=1", 1), ("?minutes=1440", 1440)):
        before = datetime.now(UTC)
        data = client.get("/api/v1/lanes" + query).json()
        now = datetime.fromisoformat(data["now"])
        assert before <= now <= datetime.now(UTC)
        assert data["end"] == data["now"]
        assert now - datetime.fromisoformat(data["start"]) == timedelta(minutes=length)


def test_lanes_carry_states_and_links(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    at = datetime.now(UTC) - timedelta(minutes=10)
    child = make_event(name="agent.started", at=at, run="a1", parent_run="s1")
    waits = state_event("s1", at + timedelta(minutes=5), "requires_action", waiting_on="question")
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        append(conn, [state_event("s1", at, "running"), child, waits])
    data = hub_client_for(READ).get("/api/v1/lanes").json()
    main, sub = data["lanes"]
    assert [(s["state"], s["waiting_on"]) for s in main["segments"]] == [
        ("running", None),
        ("requires_action", "question"),
    ]
    assert main["segments"][-1]["end"] == data["now"]
    assert (sub["run"], sub["parent"]) == ("a1", "s1")
    assert [(link["parent"], link["child"]) for link in data["links"]] == [("s1", "a1")]


def test_lanes_say_when_each_machine_slept(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    now = datetime.now(UTC)

    def woke(ago: int, slept: int, machine: str = "desk") -> Event:
        attrs: dict[str, AttrValue] = {"vigil.suspended_ms": slept}
        at = now - timedelta(minutes=ago)
        return make_event(name="machine.resumed", at=at, attrs=attrs, machine=machine)

    hour = 3_600_000
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        append(conn, [state_event("s1", now, "running"), woke(30, hour), woke(10, 2**53)])
        append(conn, [state_event("s1", now, "running", machine="laptop"), woke(400, hour)])
    data = hub_client_for(READ).get("/api/v1/lanes").json()
    # One that is longer than time itself says nothing.
    assert data["sleeps"] == [
        {
            "machine": "desk",
            "start": (now - timedelta(minutes=90)).isoformat(),
            "end": (now - timedelta(minutes=30)).isoformat(),
        }
    ]


def heartbeat(hub_app: FastAPI, name: str, ago: timedelta) -> datetime:
    """Machine `name` pushed its sessions `ago`. Returns when."""
    store = hub_app.state.vigil.hub
    at = datetime.now(UTC) - ago
    store._clock = lambda: at
    try:
        store.replace(parse_snapshot(json.dumps(snapshot_body(name, [])).encode(), name))
    finally:
        store._clock = lambda: datetime.now(UTC)
    return at


def test_lanes_say_when_each_machine_was_last_heard_from(
    hub_env: HubEnv, hub_app: FastAPI, hub_client_for: ClientFor
) -> None:
    client = hub_client_for(READ)
    now = datetime.now(UTC)
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        for machine in ("desk", "laptop", "removed"):
            append(conn, [state_event("s1", now, "running", machine=machine)])
    fresh = heartbeat(hub_app, "desk", timedelta(seconds=5))
    silent = heartbeat(hub_app, "laptop", timedelta(minutes=20))
    data = client.get("/api/v1/lanes").json()
    assert data["contact"] == {
        "desk": {"at": fresh.isoformat(), "silent": False},
        "laptop": {"at": silent.isoformat(), "silent": True},
        "removed": {"at": None, "silent": True},  # no longer in the hub's config
    }
    # What a silent machine's run was doing is still told, and never turned into idle.
    assert [lane["segments"][-1]["state"] for lane in data["lanes"]] == ["running"] * 3


def test_a_machine_with_no_runs_in_the_window_has_no_contact(
    hub_app: FastAPI, hub_client_for: ClientFor
) -> None:
    client = hub_client_for(READ)
    heartbeat(hub_app, "desk", timedelta(0))
    assert client.get("/api/v1/lanes").json()["contact"] == {}


def test_a_local_vigil_says_nothing_of_contact(web_client: TestClient, tmp_path: Path) -> None:
    app = cast(FastAPI, web_client.app)
    app.state.vigil.fleet = lambda: open_store(tmp_path / "fleet.db")
    with contextlib.closing(open_store(tmp_path / "fleet.db")) as conn:
        append(conn, [make_event(at=datetime.now(UTC))])
    data = web_client.get("/api/v1/lanes").json()
    assert data["machines"] == ["desk"] and data["contact"] == {}


@pytest.mark.parametrize("minutes", ["0", "1441", "x"])
def test_minutes_is_bounded(hub_client_for: ClientFor, minutes: str) -> None:
    assert hub_client_for(READ).get(f"/api/v1/lanes?minutes={minutes}").status_code == 422


def test_the_cursor(hub_client_for: ClientFor) -> None:
    client = hub_client_for(READ)
    assert client.get("/api/v1/fleet/cursor").json() == {"cursor": 0}
    ingest(hub_client_for, 3)
    assert client.get("/api/v1/fleet/cursor").json() == {"cursor": 3}


def test_every_connection_is_closed(hub_app: FastAPI, hub_client_for: ClientFor) -> None:
    web = hub_app.state.vigil
    opened: list[sqlite3.Connection] = []
    open_fleet = web.fleet

    def tracked() -> sqlite3.Connection:
        opened.append(open_fleet())
        return opened[-1]

    web.fleet = tracked
    client = hub_client_for(READ)
    client.get("/api/v1/lanes")
    client.get("/api/v1/fleet/cursor")
    assert len(opened) == 2
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):  # closed, and made in another thread
            conn.execute("SELECT 1")


API = ("/api/v1/lanes", "/api/v1/needs-you", "/api/v1/fleet/cursor", "/api/v1/stream")


@pytest.mark.parametrize("path", API)
def test_the_api_needs_a_credential_from_outside(hub_app: FastAPI, path: str) -> None:
    client = TestClient(hub_app, base_url=HUB_URL, client=HUB_REMOTE_PEER)
    with client:
        assert client.get(path).status_code == 401


@pytest.mark.parametrize("path", API)
def test_the_api_answers_404_when_fleet_is_off(web_client: TestClient, path: str) -> None:
    answer = web_client.get(path)
    assert answer.status_code == 404
    assert answer.json() == {"detail": "fleet is not enabled"}


# The stream.


def test_stream_yields_the_cursor_then_keepalives() -> None:
    async def collect() -> list[bytes]:
        feed = FleetFeed()
        feed.publish(4)
        out: list[bytes] = []
        async for chunk in stream_events(feed, 0, keepalive=0.01):
            out.append(chunk)
            if len(out) == 2:
                return out
        return out

    first, second = asyncio.run(collect())
    assert first == b'id: 4\ndata: {"cursor": 4}\n\n' and second == b": keepalive\n\n"


def test_a_stream_with_nothing_to_tell_still_sends_bytes_at_once() -> None:
    async def first(cursor: int, after: int) -> bytes:
        feed = FleetFeed()
        feed.publish(cursor)
        async with asyncio.timeout(1):
            return await anext(stream_events(feed, after, keepalive=60))

    # Firefox does not fire `open` before the first byte.
    assert asyncio.run(first(6, 6)) == asyncio.run(first(0, 0)) == b": open\n\n"
    assert asyncio.run(first(6, 5)) == message(6)


def test_a_slow_reader_gets_only_the_newest_cursor() -> None:
    async def collect() -> list[bytes]:
        feed = FleetFeed()
        stream = stream_events(feed, 0, keepalive=0.01)
        feed.publish(1)
        out = [await anext(stream)]
        for cursor in (2, 3, 4):
            feed.publish(cursor)
        return out + [await anext(stream), await anext(stream)]

    assert asyncio.run(collect()) == [
        b'id: 1\ndata: {"cursor": 1}\n\n',
        b'id: 4\ndata: {"cursor": 4}\n\n',
        b": keepalive\n\n",
    ]


def test_a_closed_stream_leaves_nothing_waiting() -> None:
    async def close() -> None:
        feed = FleetFeed()
        stream = cast(AsyncGenerator[bytes], stream_events(feed, 0))
        await anext(stream)
        reading = asyncio.create_task(anext(stream))
        while not feed._waiters:
            await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        await stream.aclose()
        assert not feed._waiters
        assert asyncio.all_tasks() == {asyncio.current_task()}

    asyncio.run(close())


def test_closing_the_feed_ends_a_waiting_stream() -> None:
    async def close() -> list[bytes]:
        feed = FleetFeed()

        async def read() -> list[bytes]:
            return [chunk async for chunk in stream_events(feed, 0)]

        reading = asyncio.create_task(read())
        while not feed._waiters:
            await asyncio.sleep(0)
        threading.Thread(target=feed.close).start()  # from any thread
        async with asyncio.timeout(1):
            chunks = await reading
        assert not feed._waiters
        return chunks + await read()  # and one opened after it ends as well

    assert set(asyncio.run(close())) == {b": open\n\n"}


def test_a_closed_feed_can_be_closed_again_and_published_to() -> None:
    async def main() -> None:
        feed = FleetFeed()
        feed.close()
        feed.close()
        assert feed.closed
        async with asyncio.timeout(1):
            assert await feed.wait(0, 60) is None
            feed.publish(3)
            assert await feed.wait(0, 60) == 3

    asyncio.run(main())


@pytest.mark.parametrize(
    ("path", "told", "status"),
    [
        ("/api/v1/stream", signal.SIGTERM, -signal.SIGTERM),
        ("/api/v1/stream", signal.SIGINT, 0),
        ("/api/v1/map/stream", signal.SIGTERM, -signal.SIGTERM),
    ],
)
def test_serve_stops_at_once_with_a_stream_open(
    hub_env: HubEnv, path: str, told: signal.Signals, status: int
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    command = [sys.executable, "-m", "vigil", "serve", "--port", str(port)]
    with subprocess.Popen(command, stderr=subprocess.PIPE, stdout=subprocess.PIPE) as serving:
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    page = socket.create_connection(("127.0.0.1", port), timeout=5)
                    break
                except ConnectionRefusedError:
                    assert serving.poll() is None and time.monotonic() < deadline
                    time.sleep(0.05)
            with page:
                page.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
                assert page.recv(4096).startswith(b"HTTP/1.1 200")
                asked = time.monotonic()
                serving.send_signal(told)
                _, log = serving.communicate(timeout=10)
                assert time.monotonic() - asked < STOP_WITHIN - 0.5  # not by the backstop
        finally:
            serving.kill()
    assert serving.returncode == status
    assert b"Application shutdown complete" in log
    assert b"Traceback" not in log and b"Cancel" not in log


def read_stream(
    app: FastAPI, *, headers: dict[str, str] | None = None, query: str = "", ingest_after: int = 0
) -> tuple[dict[str, str], bytes]:
    """The headers and first message of `/api/v1/stream` (not its opening comment), after which the
    client goes away. The test client cannot read a response that does not end. With
    `ingest_after`, that cursor is published once the stream waits for one."""
    feed: FleetFeed = app.state.vigil.feed
    sent = {"host": HUB_HOST, "authorization": f"Bearer {READ}", **(headers or {})}
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},  # as uvicorn says
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/stream",
        "raw_path": b"/api/v1/stream",
        "root_path": "",
        "query_string": query.encode(),
        "headers": [(name.encode(), value.encode()) for name, value in sent.items()],
        "client": HUB_REMOTE_PEER,
        "server": (HUB_HOST, 80),
        "state": {},
    }
    answered: dict[str, str] = {}
    body = bytearray()

    async def run() -> None:
        gone = asyncio.Event()

        async def receive() -> dict[str, Any]:
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                answered.update((k.decode(), v.decode()) for k, v in message["headers"])
            elif message.get("body", b"").startswith(b"id: "):
                body.extend(message["body"])
                gone.set()

        async with asyncio.timeout(5):
            serving = asyncio.create_task(app(scope, receive, send))
            if ingest_after:
                while not feed._waiters:
                    await asyncio.sleep(0.001)
                feed.publish(ingest_after)
            await serving
        assert not feed._waiters

    asyncio.run(run())
    return answered, bytes(body)


def message(cursor: int) -> bytes:
    return b'id: %d\ndata: {"cursor": %d}\n\n' % (cursor, cursor)


def test_the_stream_route(hub_app: FastAPI, hub_client_for: ClientFor) -> None:
    ingest(hub_client_for, 2)
    headers, body = read_stream(hub_app, query="after=1")
    assert body == message(2)
    assert headers["content-type"] == "text/event-stream; charset=utf-8"
    assert headers["cache-control"] == "no-cache"
    assert headers["x-accel-buffering"] == "no"


def test_last_event_id_wins_over_after(hub_app: FastAPI, hub_client_for: ClientFor) -> None:
    ingest(hub_client_for, 2)
    # At 2 there is nothing to tell, whatever `after` says, until there is a third.
    _, body = read_stream(hub_app, headers={"last-event-id": "2"}, query="after=0", ingest_after=3)
    assert body == message(3)


@pytest.mark.parametrize("after", ["", "x", "-1", "1.5", "+1", "%D9%A1", "9" * 5000])
def test_a_bad_after_means_from_now(
    hub_app: FastAPI, hub_client_for: ClientFor, after: str
) -> None:
    ingest(hub_client_for, 2)
    bad = {"last-event-id": after}
    _, body = read_stream(hub_app, headers=bad, query=f"after={after}", ingest_after=3)
    assert body == message(3)


def test_the_stream_knows_what_was_stored_before_a_restart(
    hub_env: HubEnv, hub_app: FastAPI
) -> None:
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        append(conn, [make_event(record=str(n)) for n in range(5)])
    assert hub_app.state.vigil.feed.cursor == 0
    assert read_stream(hub_app, headers={"last-event-id": "3"})[1] == message(5)


def test_a_cursor_from_a_store_that_is_gone_starts_over(
    hub_app: FastAPI, hub_client_for: ClientFor
) -> None:
    ingest(hub_client_for, 2)
    assert read_stream(hub_app, headers={"last-event-id": "900"})[1] == message(2)


# The page.


def assert_strict(page: Any) -> None:
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == LIVE_CSP
    assert "<script>" not in page.text and "style=" not in page.text and "<style" not in page.text
    assert not re.search(r"\son\w+=", page.text)
    assert "http://" not in page.text and "https://" not in page.text


def test_the_live_page_is_strict_and_self_contained(hub_client_for: ClientFor) -> None:
    client = hub_client_for(FULL)
    page = client.get("/live")
    assert_strict(page)
    linked = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
    assert linked == ["/static/vigil.css", "/static/fleet/live.css", "/static/fleet/live.js"]
    # With the map's: it shares two scripts with this page.
    names = ("live.js", "lanes.js", "feed.js", "panel.js", "map.js", "live.css", "map.css")
    for asset in [f"/static/fleet/{name}" for name in names]:
        answer = client.get(asset)
        assert answer.status_code == 200
        body = answer.text.replace(SVG_NAMESPACE, "")
        for refused in (
            "http://",
            "https://",
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
        ):
            assert refused not in body, (asset, refused)


def test_the_typeface_is_served_from_here(hub_client_for: ClientFor) -> None:
    client = hub_client_for(FULL)
    font = client.get("/static/fleet/B612-Regular.ttf")
    assert font.status_code == 200 and font.headers["content-type"] == "font/ttf"
    assert 'url("B612-Regular.ttf")' in client.get("/static/fleet/live.css").text
    assert "SIL Open Font License" in client.get("/static/fleet/B612-OFL.txt").text


def test_the_live_page_needs_more_than_read(hub_client_for: ClientFor) -> None:
    assert hub_client_for(READ).get("/live").status_code == 403


def test_the_live_page_answers_when_fleet_is_off(web_client: TestClient) -> None:
    assert_strict(web_client.get("/live"))


def test_every_page_links_to_the_live_page(
    web_client: TestClient, hub_client_for: ClientFor
) -> None:
    for client in (web_client, hub_client_for(FULL)):
        assert client.get("/").text.count('<a href="/live">Live</a>') == 1


# What a hub can never do.


def test_the_hub_has_no_route_that_starts_or_answers_anything(hub_app: FastAPI) -> None:
    allowed_posts = {"/login", "/logout"} | {
        f"/ingest/{{name}}/{what}" for what in ("heartbeat", "events", "map")
    }
    # `hub_app.routes` holds the included routers and not their routes.
    posts = {
        route.path
        for route in iter_route_contexts(hub_app.routes)
        if route.path is not None and "POST" in (route.methods or ())
    }
    assert allowed_posts < posts  # the list below is not empty by mistake
    paths = [route.path or "" for route in iter_route_contexts(hub_app.routes)]
    assert not [path for path in paths if "delegat" in path or "answer" in path]
    for path in posts - allowed_posts:
        with TestClient(
            hub_app,
            base_url=HUB_URL,
            client=HUB_REMOTE_PEER,
            headers={"Authorization": f"Bearer {FULL}"},
        ) as client:
            assert client.post(path.replace("{", "").replace("}", "")).status_code == 404, path
