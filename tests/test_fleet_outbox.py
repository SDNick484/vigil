"""The outbox sender (`vigil.fleet.outbox`): a machine's events to the hub, driven by the hub's
cursor, and `HubPusher.exchange_json`, which carries them."""

import asyncio
import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.conftest import (
    HUB_URL,
    PUSH_DESK,
    HubEnv,
    HubRelay,
    make_event,
    pusher_answering,
    pusher_over,
)
from vigil import push
from vigil.config import HubClientConfig, load_config
from vigil.fleet import outbox
from vigil.fleet.feed import FleetFeed
from vigil.fleet.outbox import (
    BACKOFF_MAX,
    BACKOFF_START,
    HUB,
    MORE_AFTER,
    SEND_EVERY,
    EventSender,
    run_outbox,
)
from vigil.fleet.store import append, epoch, get_cursor, last_seq, open_store, set_cursor
from vigil.push import HubPusher, PushError
from vigil.web.app import create_app

REFUSED = (
    "the hub refused the request ({}): check [hub]'s credential and that the hub lists this "
    "machine ('desk')"
)


def add(conn: sqlite3.Connection, *records: int) -> None:
    append(conn, [make_event(record=str(record)) for record in records])


def cursor(conn: sqlite3.Connection) -> int:
    return get_cursor(conn, HUB, epoch(conn))


class Recorder(httpx.MockTransport):
    """A hub that acknowledges every batch whole and keeps the bodies it was sent."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []
        self.sizes: list[int] = []
        super().__init__(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        content = request.read()
        body = json.loads(content)
        self.requests.append(request)
        self.bodies.append(body)
        self.sizes.append(len(content))
        acked = body["first_seq"] + len(body["events"]) - 1
        return httpx.Response(200, json={"ok": True, "acked": acked, "dropped": 0})


# One step.


def test_events_reach_the_hub_and_the_cursor_moves(
    fleet_db: sqlite3.Connection, sender_to_hub: EventSender, hub_env: HubEnv
) -> None:
    add(fleet_db, 0, 1, 2)
    assert sender_to_hub.step(fleet_db) == SEND_EVERY
    assert cursor(fleet_db) == 3
    assert sender_to_hub.last_error is None
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as hub:
        assert last_seq(hub) == 3
        assert get_cursor(hub, "desk", epoch(fleet_db)) == 3


def test_a_hub_that_lost_its_data_is_sent_everything_again(
    fleet_db: sqlite3.Connection,
    sender_to_hub: EventSender,
    hub_env: HubEnv,
    hub_transport: HubRelay,
) -> None:
    add(fleet_db, 0, 1, 2)
    sender_to_hub.step(fleet_db)
    hub_transport.close_hub()
    (hub_env.data_dir / "fleet.db").unlink()
    hub_transport.restart(create_app(load_config(hub_env.config_path)))
    add(fleet_db, 3)
    # The hub answers acked 0: the cursor goes back.
    assert sender_to_hub.step(fleet_db) < SEND_EVERY
    assert cursor(fleet_db) == 0
    assert sender_to_hub.last_error is None
    sender_to_hub.step(fleet_db)
    assert cursor(fleet_db) == 4


def test_each_different_error_is_logged_once(
    fleet_db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    answers = [403, 403, 500, 403, 404]
    transport = httpx.MockTransport(lambda _: httpx.Response(answers.pop(0), content=b"{}"))
    sender = EventSender(pusher_over(transport))
    add(fleet_db, 0)
    while answers:
        sender.step(fleet_db)
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", f"fleet: sending events: {REFUSED.format(403)}"),
        ("WARNING", "fleet: sending events: the hub answered HTTP 500"),
        ("WARNING", "fleet: sending events: the hub does not accept events yet"),
    ]


def test_nothing_new_sends_nothing(fleet_db: sqlite3.Connection) -> None:
    hub = Recorder()
    assert EventSender(pusher_over(hub)).step(fleet_db) == SEND_EVERY
    assert hub.bodies == []


def test_the_request(fleet_db: sqlite3.Connection) -> None:
    hub = Recorder()
    add(fleet_db, *range(3))
    set_cursor(fleet_db, HUB, epoch(fleet_db), 1)
    EventSender(pusher_over(hub)).step(fleet_db)
    (request,) = hub.requests
    assert (request.method, str(request.url)) == ("POST", f"{HUB_URL}/ingest/desk/events")
    assert request.headers["authorization"] == f"Bearer {PUSH_DESK}"
    (body,) = hub.bodies
    assert (body["format"], body["epoch"], body["first_seq"]) == (1, epoch(fleet_db), 2)
    assert [event["id"] for event in body["events"]] == [
        make_event(record=str(record)).id for record in (1, 2)
    ]


def test_a_backlog_goes_out_in_batches_the_hub_takes(fleet_db: sqlite3.Connection) -> None:
    hub = Recorder()
    sender = EventSender(pusher_over(hub))
    add(fleet_db, *range(1100))
    waits = []
    while cursor(fleet_db) < 1100:
        waits.append(sender.step(fleet_db))
    assert waits == [0.2] * (len(waits) - 1) + [SEND_EVERY]
    assert max(len(body["events"]) for body in hub.bodies) <= 500
    assert max(hub.sizes) < 524_288
    assert sum(len(body["events"]) for body in hub.bodies) == 1100


# A hub that refuses, or cannot be reached.


@pytest.mark.parametrize(
    ("status", "wait"),
    [
        (404, BACKOFF_MAX),
        (500, BACKOFF_START),
        (403, BACKOFF_START),
        (422, BACKOFF_START),
        (204, BACKOFF_START),
        (302, BACKOFF_START),
    ],
)
def test_a_refusing_hub_keeps_the_cursor_and_backs_off(
    fleet_db: sqlite3.Connection, status: int, wait: float
) -> None:
    sender = EventSender(pusher_answering(status))
    add(fleet_db, 0)
    assert sender.step(fleet_db) == wait
    assert cursor(fleet_db) == 0
    assert sender.last_error
    assert sender.dropped_total == 0


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (401, REFUSED.format(401)),
        (403, REFUSED.format(403)),
        (302, "the hub answered 302, a redirect, which is not followed"),
        (307, "the hub answered 307, a redirect, which is not followed"),
        (204, "the hub answered HTTP 204"),
        (422, "the hub answered HTTP 422"),
        (500, "the hub answered HTTP 500"),
    ],
)
def test_a_refusal_reads_as_the_session_push_says_it(
    fleet_db: sqlite3.Connection, status: int, said: str
) -> None:
    login = {"Location": f"https://login.example.com/?token={PUSH_DESK}"}
    pusher = pusher_answering(status, b"", login)
    sender = EventSender(pusher)
    add(fleet_db, 0)
    sender.step(fleet_db)
    assert sender.last_error == said
    if status != 204:  # a push takes any 2xx
        pusher.offer({"sessions": []})
        pusher.step()
        assert pusher.status().last_error == f"push: {said}"


def test_an_older_hub_is_named_as_one(fleet_db: sqlite3.Connection) -> None:
    sender = EventSender(pusher_answering(404))
    add(fleet_db, 0)
    sender.step(fleet_db)
    assert sender.last_error == "the hub does not accept events yet"


def test_an_unreachable_hub_raises_nothing(
    fleet_db: sqlite3.Connection, hub_transport: HubRelay, sender_to_hub: EventSender
) -> None:
    hub_transport.down = True
    add(fleet_db, 0)
    assert sender_to_hub.step(fleet_db) == BACKOFF_START
    assert sender_to_hub.step(fleet_db) == BACKOFF_START * 2
    waits = [sender_to_hub.step(fleet_db) for _ in range(8)]
    assert waits[-1] == BACKOFF_MAX and max(waits) == BACKOFF_MAX
    hub_transport.down = False
    assert sender_to_hub.step(fleet_db) == SEND_EVERY
    assert sender_to_hub.last_error is None
    hub_transport.down = True
    add(fleet_db, 1)
    assert sender_to_hub.step(fleet_db) == BACKOFF_START  # from the start again


def test_retry_in_counts_down(fleet_db: sqlite3.Connection) -> None:
    now = 100.0
    sender = EventSender(pusher_answering(500), clock=lambda: now)
    add(fleet_db, 0)
    assert sender.retry_in == 0
    sender.step(fleet_db)
    assert sender.retry_in == BACKOFF_START
    now += 2
    assert sender.retry_in == BACKOFF_START - 2
    now += 60
    assert sender.retry_in == 0


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"<html>sign in</html>",
        b"[]",
        b"{}",
        b"[" * 4000,
        b'{"ok": true, "acked": null}',
        b'{"ok": true, "acked": "3"}',
        b'{"ok": true, "acked": 3.0}',
        b'{"ok": true, "acked": true}',
        b'{"ok": true, "acked": -1}',
        b'{"ok": true, "acked": 3, "pad": "' + b"x" * 5000 + b'"}',
    ],
)
def test_an_answer_that_makes_no_sense_is_a_failure(
    fleet_db: sqlite3.Connection, content: bytes
) -> None:
    sender = EventSender(pusher_answering(200, content))
    add(fleet_db, 0, 1, 2)
    assert sender.step(fleet_db) == BACKOFF_START
    assert cursor(fleet_db) == 0
    assert sender.last_error == "the hub's answer has no valid cursor"


@pytest.mark.parametrize("acked", [4, 1000, 10**30])
def test_a_hub_cannot_acknowledge_more_than_it_was_sent(
    fleet_db: sqlite3.Connection, acked: int
) -> None:
    """A cursor past the end would lose every event stored until its number came up."""
    answer = json.dumps({"ok": True, "acked": acked, "dropped": 0}).encode()
    sender = EventSender(pusher_answering(200, answer))
    add(fleet_db, 0, 1, 2)
    assert sender.step(fleet_db) == SEND_EVERY
    assert cursor(fleet_db) == 3


def test_a_hub_that_never_moves_is_not_sent_the_same_batch_without_pause(
    fleet_db: sqlite3.Connection,
) -> None:
    sender = EventSender(pusher_answering(200, b'{"ok": true, "acked": 0, "dropped": 0}'))
    add(fleet_db, 0, 1)
    assert sender.step(fleet_db) == BACKOFF_START
    assert sender.step(fleet_db) == BACKOFF_START * 2
    assert sender.last_error == "the hub took a batch and did not move its cursor"


# Dropped events.


def test_dropped_events_are_a_warning(
    fleet_db: sqlite3.Connection, sender_to_hub: EventSender
) -> None:
    append(fleet_db, [make_event(record="0"), make_event(record="1", session="not an id")])
    assert sender_to_hub.step(fleet_db) == SEND_EVERY
    assert cursor(fleet_db) == 2
    assert sender_to_hub.dropped_total == 1
    assert sender_to_hub.last_error == "the hub dropped 1 of the 2 events in the last batch"
    assert sender_to_hub.retry_in == 0
    append(fleet_db, [make_event(record="2", session="not an id")])
    sender_to_hub.step(fleet_db)
    assert sender_to_hub.dropped_total == 2
    add(fleet_db, 3)
    sender_to_hub.step(fleet_db)
    assert sender_to_hub.dropped_total == 2
    assert sender_to_hub.last_error is None


@pytest.mark.parametrize(
    ("dropped", "counted"), [("null", 0), ('"2"', 0), ("-4", 0), ("true", 0), ("9" * 30, 2)]
)
def test_a_dropped_count_that_makes_no_sense(
    fleet_db: sqlite3.Connection, dropped: str, counted: int
) -> None:
    answer = f'{{"ok": true, "acked": 2, "dropped": {dropped}}}'.encode()
    sender = EventSender(pusher_answering(200, answer))
    add(fleet_db, 0, 1)
    assert sender.step(fleet_db) == SEND_EVERY
    assert cursor(fleet_db) == 2
    assert sender.dropped_total == counted


def test_dropped_events_that_will_be_sent_again_are_not_counted_yet(
    fleet_db: sqlite3.Connection,
) -> None:
    add(fleet_db, 0, 1, 2)
    set_cursor(fleet_db, HUB, epoch(fleet_db), 2)
    # The hub holds only the first, so the third left a gap: it is sent again with the second.
    answers = [{"acked": 1, "dropped": 1}, {"acked": 3, "dropped": 1}]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=answers.pop(0)))
    sender = EventSender(pusher_over(transport))
    assert sender.step(fleet_db) == MORE_AFTER
    assert (sender.dropped_total, sender.last_error) == (0, None)
    assert sender.step(fleet_db) == SEND_EVERY
    assert sender.dropped_total == 1
    assert sender.last_error == "the hub dropped 1 of the 2 events in the last batch"


def test_a_hub_that_keeps_dropping_is_one_warning(
    fleet_db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.read())
        acked = body["first_seq"] + len(body["events"]) - 1
        return httpx.Response(200, json={"acked": acked, "dropped": 1})

    sender = EventSender(pusher_over(httpx.MockTransport(answer)))
    for size in range(1, 61):
        add(fleet_db, *range(size * 100, size * 100 + size))
        sender.step(fleet_db)
        assert sender.last_error == f"the hub dropped 1 of the {size} events in the last batch"
    assert sender.dropped_total == 60
    assert [record.getMessage() for record in caplog.records] == [
        "fleet: the hub drops events that this version sends: see dropped_total in /api/v1/health"
    ]


def test_a_hub_from_before_the_dropped_count(fleet_db: sqlite3.Connection) -> None:
    sender = EventSender(pusher_answering(200, b'{"ok": true, "acked": 1}'))
    add(fleet_db, 0)
    assert sender.step(fleet_db) == SEND_EVERY
    assert (sender.dropped_total, sender.last_error) == (0, None)


# The store.


def test_a_store_that_fails_raises_nothing(
    fleet_db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_: object) -> None:
        raise sqlite3.OperationalError("secret words")

    sender = EventSender(pusher_answering(200, b'{"ok": true, "acked": 1, "dropped": 0}'))
    add(fleet_db, 0)
    monkeypatch.setattr(outbox, "set_cursor", fails)
    assert sender.step(fleet_db) == BACKOFF_START
    assert sender.last_error == "the fleet store failed (OperationalError)"
    monkeypatch.undo()
    fleet_db.close()
    assert sender.step(fleet_db) == BACKOFF_START * 2
    assert sender.last_error == "the fleet store failed (ProgrammingError)"


def test_a_store_error_that_is_over_is_cleared_with_nothing_to_send(
    fleet_db: sqlite3.Connection,
) -> None:
    sender = EventSender(pusher_answering(500))
    sender.store_failed(sqlite3.OperationalError("placeholder"))
    assert sender.last_error == "the fleet store failed (OperationalError)"
    assert sender.step(fleet_db) == SEND_EVERY
    assert sender.last_error is None and sender.retry_in == 0
    # And the next failure backs off from the start again.
    assert sender.store_failed(sqlite3.OperationalError("placeholder")) == BACKOFF_START


@pytest.mark.parametrize("then_the_store", [False, True])
def test_a_refusal_is_not_cleared_with_nothing_to_send(
    fleet_db: sqlite3.Connection, then_the_store: bool
) -> None:
    answers = [403, 200]
    transport = httpx.MockTransport(
        lambda _: httpx.Response(answers.pop(0), json={"acked": 2, "dropped": 0})
    )
    sender = EventSender(pusher_over(transport))
    add(fleet_db, 0)
    sender.step(fleet_db)
    if then_the_store:
        sender.store_failed(sqlite3.OperationalError("placeholder"))
    set_cursor(fleet_db, HUB, epoch(fleet_db), 1)  # nothing is left to send
    assert sender.step(fleet_db) == SEND_EVERY
    assert sender.last_error == REFUSED.format(403)
    assert sender.retry_in > 0
    add(fleet_db, 1)
    sender.step(fleet_db)
    assert sender.last_error is None and sender.retry_in == 0


# `HubPusher.exchange_json`.


@pytest.mark.parametrize("status", [200, 302, 404, 500])
def test_exchange_json_returns_any_status(status: int) -> None:
    pusher = pusher_answering(status, b'{"a": 1}', {"Location": "http://elsewhere.example.com/"})
    assert pusher.exchange_json("POST", "events", b"{}") == (status, {"a": 1})


def test_exchange_json_follows_no_redirect() -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(307, headers={"Location": "http://elsewhere.example.com/"})

    pusher = pusher_over(httpx.MockTransport(answer))
    assert pusher.exchange_json("POST", "events", b"{}") == (307, {})
    assert asked == [f"{HUB_URL}/ingest/desk/events"]


class Drip(httpx.SyncByteStream):
    """A body that never ends, one chunk every `pause` seconds."""

    def __init__(self, chunk: bytes, pause: float = 0.0) -> None:
        self.chunk = chunk
        self.pause = pause
        self.pulled = 0
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        while True:
            time.sleep(self.pause)
            self.pulled += 1
            yield self.chunk

    def close(self) -> None:
        self.closed = True


def test_exchange_json_reads_no_more_than_it_needs() -> None:
    body = Drip(b"x" * 1000)
    pusher = pusher_over(httpx.MockTransport(lambda _: httpx.Response(200, stream=body)))
    assert pusher.exchange_json("POST", "events", b"{}") == (200, {})
    assert body.pulled == 5
    assert body.closed


def test_exchange_json_gives_up_on_a_body_that_drips(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each byte arrives in time, so no timeout of the transport ends it."""
    monkeypatch.setattr(push, "TOTAL_TIMEOUT", 0.1)
    body = Drip(b" ", pause=0.01)
    pusher = pusher_over(httpx.MockTransport(lambda _: httpx.Response(200, stream=body)))
    with pytest.raises(PushError, match="timed out"):
        pusher.exchange_json("POST", "events", b"{}")
    assert body.closed


def test_exchange_json_does_not_unpack_a_compressed_answer() -> None:
    """A few KiB can unpack to many MiB, so it asks for none and reads none."""
    asked: list[str] = []
    body = Drip(b"x")

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.headers["accept-encoding"])
        return httpx.Response(200, stream=body, headers={"Content-Encoding": "gzip"})

    pusher = pusher_over(httpx.MockTransport(answer))
    assert pusher.exchange_json("POST", "events", b"{}") == (200, {})
    assert asked == ["identity"]
    assert body.pulled == 0


@pytest.mark.parametrize("encoding", ["identity", " Identity ", "IDENTITY"])
def test_exchange_json_reads_an_answer_marked_as_not_encoded(encoding: str) -> None:
    pusher = pusher_answering(200, b'{"a": 1}', {"Content-Encoding": encoding})
    assert pusher.exchange_json("POST", "events", b"{}") == (200, {"a": 1})


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout])
def test_exchange_json_raises_push_error_without_the_credential(
    error: type[httpx.TransportError],
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise error(f"failed with {PUSH_DESK}", request=request)

    with pytest.raises(PushError) as caught:
        pusher_over(httpx.MockTransport(answer)).exchange_json("POST", "events", b"{}")
    assert PUSH_DESK not in str(caught.value)


def test_exchange_json_without_its_token_file(tmp_path: Path) -> None:
    config = HubClientConfig(url=HUB_URL, token_file=tmp_path / "missing")
    with pytest.raises(PushError):
        HubPusher(config, "desk").exchange_json("POST", "events", b"{}")


# The loop.


class Stores:
    """Opens the store at `path`, and counts the connections now open."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.open = 0
        self.fail = 0
        """How many of the next calls fail."""

    def __call__(self) -> sqlite3.Connection:
        if self.fail:
            self.fail -= 1
            raise sqlite3.OperationalError("secret words")
        stores = self

        class Counted(sqlite3.Connection):
            def close(self) -> None:
                super().close()
                stores.open -= 1

        open_store(self.path).close()
        conn = sqlite3.connect(self.path, factory=Counted)
        conn.row_factory = sqlite3.Row
        self.open += 1
        return conn


@pytest.fixture
def stores(tmp_path: Path) -> Stores:
    return Stores(tmp_path / "fleet.db")


async def until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


async def stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_the_loop_sends_new_events_when_the_feed_says_so(
    fleet_db: sqlite3.Connection, stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox, "SEND_EVERY", 60.0)
    hub = Recorder()
    feed = FleetFeed()

    async def main() -> None:
        add(fleet_db, 0)
        task = asyncio.create_task(run_outbox(EventSender(pusher_over(hub)), stores, feed))
        await until(lambda: len(hub.bodies) == 1)
        add(fleet_db, 1)
        feed.publish(last_seq(fleet_db))
        await until(lambda: len(hub.bodies) == 2)
        await stop(task)

    asyncio.run(main())
    assert [body["first_seq"] for body in hub.bodies] == [1, 2]
    assert stores.open == 0


def test_the_loop_sends_without_the_feed_too(
    fleet_db: sqlite3.Connection, stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox, "SEND_EVERY", 0.01)
    hub = Recorder()

    async def main() -> None:
        task = asyncio.create_task(run_outbox(EventSender(pusher_over(hub)), stores, FleetFeed()))
        await asyncio.sleep(0.05)
        add(fleet_db, 0)
        await until(lambda: len(hub.bodies) == 1)
        await stop(task)

    asyncio.run(main())


def test_new_events_do_not_cut_a_back_off_short(
    fleet_db: sqlite3.Connection, stores: Stores
) -> None:
    asked = 0

    def refuse(_: httpx.Request) -> httpx.Response:
        nonlocal asked
        asked += 1
        return httpx.Response(500)

    feed = FleetFeed()

    async def main() -> None:
        add(fleet_db, 0)
        sender = EventSender(pusher_over(httpx.MockTransport(refuse)))
        task = asyncio.create_task(run_outbox(sender, stores, feed))
        await until(lambda: sender.retry_in > 0)
        for record in range(1, 6):
            add(fleet_db, record)
            feed.publish(last_seq(fleet_db))
            await asyncio.sleep(0.02)
        await stop(task)

    asyncio.run(main())
    assert asked == 1


def test_the_loop_outlives_a_store_that_cannot_be_opened(
    fleet_db: sqlite3.Connection, stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(outbox, "BACKOFF_START", 0.05)
    hub = Recorder()
    sender = EventSender(pusher_over(hub))
    stores.fail = 1
    add(fleet_db, 0)

    async def main() -> None:
        task = asyncio.create_task(run_outbox(sender, stores, FleetFeed()))
        await until(lambda: sender.last_error is not None)
        assert sender.last_error == "the fleet store failed (OperationalError)"
        await until(lambda: len(hub.bodies) == 1 and sender.last_error is None)
        await stop(task)

    asyncio.run(main())
    assert stores.open == 0


def test_a_cancel_waits_for_the_step_in_flight(
    fleet_db: sqlite3.Connection, stores: Stores
) -> None:
    asked, answer = threading.Event(), threading.Event()

    def slow(_: httpx.Request) -> httpx.Response:
        asked.set()
        assert answer.wait(5)
        return httpx.Response(200, json={"ok": True, "acked": 1, "dropped": 0})

    async def main() -> None:
        add(fleet_db, 0)
        sender = EventSender(pusher_over(httpx.MockTransport(slow)))
        task = asyncio.create_task(run_outbox(sender, stores, FleetFeed()))
        await until(asked.is_set)
        for _ in range(2):  # a second cancel does not cut the wait short either
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
        assert stores.open == 1
        answer.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stores.open == 0

    asyncio.run(main())
    assert cursor(fleet_db) == 1  # what the hub had already taken is recorded
