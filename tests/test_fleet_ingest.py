"""The hub's event ingest (`POST /ingest/{name}/events`): who may send, what is stored, and what
the hub logs and answers."""

import contextlib
import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.types import Receive, Scope, Send

from tests.conftest import (
    FULL,
    HUB_HOST,
    HUB_REMOTE_PEER,
    PUSH_DESK,
    PUSH_GHOST,
    PUSH_LAPTOP,
    READ,
    HubEnv,
    VigilEnv,
    batch,
)
from tests.test_ingest import call_asgi
from vigil.config import load_config
from vigil.fleet.store import get_cursor, last_seq, open_store
from vigil.web import ingest
from vigil.web.app import create_app

ClientFor = Callable[..., TestClient]
EVENTS = "/ingest/desk/events"
EPOCH = "e" * 16
LIMIT = 524_288


@pytest.fixture
def hub_store(hub_env: HubEnv) -> Iterator[Callable[[], sqlite3.Connection]]:
    """Opens the hub's own `fleet.db`."""
    with contextlib.ExitStack() as opened:
        yield lambda: opened.enter_context(
            contextlib.closing(open_store(hub_env.data_dir / "fleet.db"))
        )


def call_post(app: FastAPI, headers: dict[str, str], chunks: Iterator[bytes]) -> tuple[int, bytes]:
    """POST to `EVENTS` as `call_asgi` does, its body read only as the app asks for it."""

    async def post(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "method": "POST"}, receive, send)

    return call_asgi(cast(FastAPI, post), EVENTS, {"Host": HUB_HOST, **headers}, chunks)


def stored(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    rows = conn.execute("SELECT machine, id FROM events ORDER BY seq")
    return [(row["machine"], row["id"]) for row in rows]


def fleet_bytes(hub_env: HubEnv) -> bytes:
    """Every byte of the hub's `fleet.db`, its write-ahead log included."""
    return b"".join(path.read_bytes() for path in hub_env.data_dir.glob("fleet.db*"))


def test_a_batch_is_stored_and_acked(
    hub_client_for: ClientFor, hub_store: Callable[[], sqlite3.Connection]
) -> None:
    client = hub_client_for(PUSH_DESK)
    body = batch(first_seq=1, count=3)
    before = datetime.now(UTC)
    answer = client.post(EVENTS, json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ok": True, "acked": 3, "dropped": 0}
    assert client.post(EVENTS, json=body).json()["acked"] == 3  # a repeat
    conn = hub_store()
    assert stored(conn) == [("desk", event["id"]) for event in body["events"]]
    for row in conn.execute("SELECT received_at FROM events"):
        assert before <= datetime.fromisoformat(row["received_at"]) <= datetime.now(UTC)


def test_an_empty_batch_from_an_unknown_epoch_leaves_no_row(
    hub_client_for: ClientFor, hub_store: Callable[[], sqlite3.Connection]
) -> None:
    client = hub_client_for(PUSH_DESK)
    for epoch in ("a" * 16, "b" * 16):
        answer = client.post(EVENTS, json=batch(count=0, epoch=epoch))
        assert answer.json() == {"ok": True, "acked": 0, "dropped": 0}
    assert hub_store().execute("SELECT count(*) FROM cursors").fetchone()[0] == 0


def test_an_empty_batch_reports_the_cursor(hub_client_for: ClientFor) -> None:
    client = hub_client_for(PUSH_DESK)
    client.post(EVENTS, json=batch(first_seq=1, count=2))
    assert client.post(EVENTS, json=batch(first_seq=3, count=0)).json()["acked"] == 2


def test_a_gap_does_not_move_the_cursor(hub_client_for: ClientFor) -> None:
    client = hub_client_for(PUSH_DESK)
    assert client.post(EVENTS, json=batch(first_seq=1, count=2)).json()["acked"] == 2
    assert client.post(EVENTS, json=batch(first_seq=9, count=2)).json()["acked"] == 2


def test_the_feed_hears_of_new_events(hub_app: FastAPI, hub_client_for: ClientFor) -> None:
    assert hub_app.state.vigil.feed.cursor == 0
    hub_client_for(PUSH_DESK).post(EVENTS, json=batch(count=3))
    assert hub_app.state.vigil.feed.cursor == 3


# Who may send.


@pytest.mark.parametrize(
    ("token", "name", "answer"),
    [
        (PUSH_LAPTOP, "desk", {"detail": "needs scope push for desk"}),
        (READ, "desk", {"detail": "needs scope push for desk"}),
        (FULL, "desk", {"detail": "needs scope push for desk"}),
        (PUSH_GHOST, "ghost", {"ok": False, "reason": "no machine called 'ghost' on this hub"}),
    ],
)
def test_only_the_machines_own_push_credential_may_send(
    hub_env: HubEnv, hub_client_for: ClientFor, token: str, name: str, answer: dict[str, Any]
) -> None:
    response = hub_client_for(token).post(f"/ingest/{name}/events", json=batch())
    assert response.status_code == 403
    assert response.json() == answer
    assert not (hub_env.data_dir / "fleet.db").exists()


def test_no_credential_is_refused_unread(hub_env: HubEnv, hub_app: FastAPI) -> None:
    pulled = 0

    def chunks() -> Iterator[bytes]:
        nonlocal pulled
        pulled += 1
        yield b"{}"

    for headers in ({}, {"Authorization": "Bearer " + "x" * 43}):
        status, _ = call_post(hub_app, headers, chunks())
        assert status == 401
    assert pulled == 0
    assert not (hub_env.data_dir / "fleet.db").exists()


def test_other_methods_are_refused(hub_client_for: ClientFor) -> None:
    client = hub_client_for(PUSH_DESK)
    for method in ("GET", "PUT", "DELETE"):
        assert client.request(method, EVENTS, json=batch()).status_code == 403, method


def test_an_event_speaks_only_for_its_own_machine(
    hub_client_for: ClientFor, hub_store: Callable[[], sqlite3.Connection]
) -> None:
    client = hub_client_for(PUSH_DESK)
    body = batch(count=3)
    body["events"][1]["machine"] = "laptop"
    answer = client.post(EVENTS, json=body)
    assert answer.status_code == 422
    assert answer.json() == {"ok": False, "reason": "machine"}
    conn = hub_store()
    assert stored(conn) == []
    assert get_cursor(conn, "desk", EPOCH) == 0
    body["events"][1]["machine"] = "desk"
    assert client.post(EVENTS, json=body).json() == {"ok": True, "acked": 3, "dropped": 0}


def test_a_machine_cannot_move_or_shadow_another(
    hub_client_for: ClientFor, hub_store: Callable[[], sqlite3.Connection]
) -> None:
    """The same epoch and the same event ids, sent by another machine, are that machine's own."""
    body = batch(count=2)
    assert hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/events", json=body).json()["acked"] == 2
    conn = hub_store()
    assert get_cursor(conn, "laptop", EPOCH) == 2
    assert get_cursor(conn, "desk", EPOCH) == 0
    assert hub_client_for(PUSH_DESK).post(EVENTS, json=body).json()["acked"] == 2
    assert sorted(machine for machine, _ in stored(conn)) == ["desk", "desk", "laptop", "laptop"]


# What is dropped.


def test_content_is_dropped_not_stored(
    hub_env: HubEnv,
    hub_client_for: ClientFor,
    hub_store: Callable[[], sqlite3.Connection],
    caplog: pytest.LogCaptureFixture,
) -> None:
    body = batch(first_seq=1, count=1)
    body["events"][0]["attrs"] = {"command": "ls -la"}
    with caplog.at_level(logging.DEBUG):
        answer = hub_client_for(PUSH_DESK).post(EVENTS, json=body)
    assert answer.status_code == 200
    assert answer.json() == {"ok": True, "acked": 1, "dropped": 1}
    conn = hub_store()
    assert stored(conn) == []
    assert get_cursor(conn, "desk", EPOCH) == 1
    assert b"ls -la" not in fleet_bytes(hub_env)
    assert "ls -la" not in caplog.text and "command" not in caplog.text


def test_a_malformed_event_does_not_hold_up_the_others(
    hub_client_for: ClientFor,
    hub_store: Callable[[], sqlite3.Connection],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = hub_client_for(PUSH_DESK)
    body = batch(count=3)
    body["events"][1]["session"] = "secret words"
    assert client.post(EVENTS, json=body).json() == {"ok": True, "acked": 3, "dropped": 1}
    conn = hub_store()
    assert stored(conn) == [("desk", body["events"][n]["id"]) for n in (0, 2)]
    # The next batch follows on, as if all three had been stored.
    assert client.post(EVENTS, json=batch(first_seq=4)).json()["acked"] == 4
    lines = [r.getMessage() for r in caplog.records if r.name == "vigil.web.ingest"]
    assert lines == ["hub: dropped 1 of 3 events from desk: bad field: session"]


def test_one_log_line_for_a_batch_whatever_was_dropped(
    hub_client_for: ClientFor, caplog: pytest.LogCaptureFixture
) -> None:
    body = batch(count=4)
    body["events"][0] = "secret words"
    del body["events"][1]["run"]
    body["events"][2]["machine"] = "laptop"  # malformed too, so it says nothing of a machine
    body["events"][2]["source"] = "secret words"
    answer = hub_client_for(PUSH_DESK).post(EVENTS, json=body)
    assert answer.json() == {"ok": True, "acked": 4, "dropped": 3}
    lines = [r.getMessage() for r in caplog.records if r.name == "vigil.web.ingest"]
    assert lines == ["hub: dropped 3 of 4 events from desk: not an object"]


def test_an_events_own_time_is_not_judged(
    hub_client_for: ClientFor, hub_store: Callable[[], sqlite3.Connection]
) -> None:
    client = hub_client_for(PUSH_DESK)
    now = datetime.now(UTC)
    times = [now - timedelta(days=4000), now + timedelta(days=4000)]
    for seq, at in enumerate(times, 1):
        assert client.post(EVENTS, json=batch(first_seq=seq, at=at)).json()["acked"] == seq
    rows = hub_store().execute("SELECT observed_at FROM events ORDER BY seq")
    assert [datetime.fromisoformat(row["observed_at"]) for row in rows] == times


# The envelope.


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"format": 2}, "format"),
        ({"format": True}, "format"),
        ({"format": None}, "format"),
        ({"epoch": "E" * 16}, "epoch"),
        ({"epoch": "e" * 15}, "epoch"),
        ({"epoch": "e" * 16 + "\n"}, "epoch"),
        ({"epoch": 7}, "epoch"),
        ({"first_seq": 0}, "first_seq"),
        ({"first_seq": -1}, "first_seq"),
        ({"first_seq": 1.0}, "first_seq"),
        ({"first_seq": True}, "first_seq"),
        ({"first_seq": "1"}, "first_seq"),
        ({"events": {}}, "events"),
        ({"events": None}, "events"),
        ({"events": [0] * 501}, "events"),
    ],
)
def test_a_malformed_envelope_is_refused(
    hub_env: HubEnv, hub_client_for: ClientFor, change: dict[str, Any], reason: str
) -> None:
    answer = hub_client_for(PUSH_DESK).post(EVENTS, json={**batch(), **change})
    assert answer.status_code == 422
    assert answer.json()["ok"] is False
    assert answer.json()["reason"].startswith(f"{reason}: ")
    assert not (hub_env.data_dir / "fleet.db").exists()


@pytest.mark.parametrize("key", ["format", "epoch", "first_seq", "events"])
def test_a_missing_envelope_field_is_refused(hub_client_for: ClientFor, key: str) -> None:
    body = batch()
    del body[key]
    answer = hub_client_for(PUSH_DESK).post(EVENTS, json=body)
    assert answer.status_code == 422
    assert answer.json()["reason"].startswith(f"{key}: ")


@pytest.mark.parametrize(
    "content",
    [b"", b"[]", b"null", b"\xff", b"[" * 100_000, b'{"first_seq": ' + b"9" * 5000 + b"}"],
)
def test_a_body_that_is_not_a_json_object_is_refused(
    hub_client_for: ClientFor, content: bytes
) -> None:
    answer = hub_client_for(PUSH_DESK).post(EVENTS, content=content)
    assert answer.status_code == 422
    assert answer.json()["ok"] is False


def test_a_full_batch_is_taken(hub_client_for: ClientFor) -> None:
    answer = hub_client_for(PUSH_DESK).post(EVENTS, json=batch(count=500))
    assert answer.json() == {"ok": True, "acked": 500, "dropped": 0}


def test_an_enormous_first_seq_moves_nothing(hub_client_for: ClientFor) -> None:
    """A number SQLite cannot hold is only ever a gap, so it is never written."""
    client = hub_client_for(PUSH_DESK)
    body = {**batch(count=2), "first_seq": 10**30}
    assert client.post(EVENTS, json=body).json() == {"ok": True, "acked": 0, "dropped": 0}


# The body's size.


def test_an_oversized_body_is_refused(hub_client_for: ClientFor) -> None:
    answer = hub_client_for(PUSH_DESK).post(
        EVENTS, content=b"x" * 600_000, headers={"Content-Type": "application/json"}
    )
    assert answer.status_code == 413
    assert answer.json() == {"ok": False, "reason": f"batch larger than {LIMIT} bytes"}


@pytest.mark.parametrize("length", [None, "10"])
def test_an_oversized_body_is_refused_whatever_its_length_says(
    hub_app: FastAPI, length: str | None
) -> None:
    pulled = 0

    def chunks() -> Iterator[bytes]:
        nonlocal pulled
        for _ in range(100):
            pulled += 1
            yield b" " * 65_536

    headers = {"Authorization": f"Bearer {PUSH_DESK}"}
    if length is not None:
        headers["Content-Length"] = length
    status, _ = call_post(hub_app, headers, chunks())
    assert status == 413
    assert pulled == LIMIT // 65_536 + 1  # reading stopped there


def test_a_body_of_exactly_the_limit_is_read(hub_client_for: ClientFor) -> None:
    content = json.dumps(batch()).encode().ljust(LIMIT)
    assert hub_client_for(PUSH_DESK).post(EVENTS, content=content).json()["acked"] == 1


# The hub's store.


def test_a_store_that_fails_is_a_500_that_says_nothing(
    hub_app: FastAPI, hub_client_for: ClientFor, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> sqlite3.Connection:
        raise sqlite3.OperationalError("secret words")

    client = hub_client_for(PUSH_DESK)
    working, hub_app.state.vigil.fleet = hub_app.state.vigil.fleet, broken
    answer = client.post(EVENTS, json=batch())
    assert answer.status_code == 500
    assert answer.json() == {"ok": False, "reason": "could not store the events"}
    assert "OperationalError" in caplog.text and "secret words" not in caplog.text
    hub_app.state.vigil.fleet = working
    assert client.post(EVENTS, json=batch()).json()["acked"] == 1


def test_the_connection_is_closed_when_storing_fails(
    hub_env: HubEnv,
    hub_app: FastAPI,
    hub_client_for: ClientFor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[sqlite3.Connection] = []
    real = hub_app.state.vigil.fleet

    def opening() -> sqlite3.Connection:
        conn: sqlite3.Connection = real()
        opened.append(conn)
        return conn

    def fails(*_: object, **__: object) -> int:
        raise sqlite3.OperationalError("disk full")

    hub_app.state.vigil.fleet = opening
    monkeypatch.setattr(ingest, "store_batch", fails)
    assert hub_client_for(PUSH_DESK).post(EVENTS, json=batch()).status_code == 500
    assert len(opened) == 1  # and still referenced, so nothing but a `close` can have closed it
    # SQLite removes the write-ahead log when the last connection is closed.
    assert not (hub_env.data_dir / "fleet.db-wal").exists()


def test_a_hub_has_no_store_until_the_first_batch(
    hub_env: HubEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """And it starts with no `claude` on PATH."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    app = create_app(load_config(hub_env.config_path))
    path = hub_env.data_dir / "fleet.db"
    client = TestClient(
        app,
        base_url=f"http://{HUB_HOST}",
        client=HUB_REMOTE_PEER,
        headers={"Authorization": f"Bearer {PUSH_DESK}"},
    )
    with client:
        assert client.get("/healthz").status_code == 200
        assert not path.exists()
        assert client.post(EVENTS, json=batch()).status_code == 200
        assert path.exists()
    with contextlib.closing(open_store(path)) as conn:
        assert last_seq(conn) == 1


def test_a_local_vigil_answers_404(
    web_client: TestClient, vigil_env: VigilEnv, tmp_path: Path
) -> None:
    # From this machine the guard already refuses: nothing but a push credential may ingest.
    assert web_client.post(EVENTS, json=batch()).status_code == 403
    token = tmp_path / "push-token"
    token.write_text(PUSH_DESK + "\n")
    token.chmod(0o600)
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "vigil" / "config.toml"
    config.write_text(
        f'claude_home = "{vigil_env.claude_home}"\n\n[server]\n'
        f'allowed_hosts = ["{HUB_HOST}"]\n\n'
        f'[[server.tokens]]\nfile = "{token}"\nscope = "push"\nmachine = "desk"\n'
    )
    app = create_app(load_config(), start_watcher=False)
    assert app.state.vigil.fleet is None
    with TestClient(app, base_url=f"http://{HUB_HOST}", client=HUB_REMOTE_PEER) as client:
        headers = {"Authorization": f"Bearer {PUSH_DESK}"}
        response = client.post(EVENTS, json=batch(), headers=headers)
        assert response.status_code == 404
        assert response.json() == {"detail": "only available on a hub"}
