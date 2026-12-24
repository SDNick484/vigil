"""The session record on the wire: what a machine pushes, what a hub stores and serves, what the
local API serves, and what is kept of a peer.

Each is compared with a stored copy (`tests/fixtures/wire/`), byte for byte after key sorting. The
copies were recorded before the record had one definition: a change to them is a change to the
wire format, which other machines, on other releases, read.
"""

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import vigil
from tests.conftest import PUSH_LAPTOP, READ, HubEnv
from vigil.config import Config, Peer
from vigil.hub import HubStore
from vigil.index.queries import SessionRow
from vigil.peers import fetch_peer_sessions
from vigil.push import build_snapshot
from vigil.web import LiveStatus

ClientFor = Callable[..., TestClient]
WIRE = Path(__file__).parent / "fixtures" / "wire"
AT = datetime(2026, 11, 25, 18, 0, 0, 250000, tzinfo=UTC)
LINK = "https://claude.ai/code/session_placeholder"

FULL_ROW = SessionRow(
    session_id="aaaaaaaa-1111-4111-8111-111111111111",
    cwd="/home/user/src/app",
    git_branch="feature/one",
    version="2.1.312",
    title="placeholder é title",
    first_prompt="first prompt",
    last_user="last message",
    last_assistant="last answer",
    started_at=AT - timedelta(hours=2),
    last_activity_at=AT,
    message_count=12,
    previous_session_id="bbbbbbbb-2222-4222-8222-222222222222",
    machine="local",
    project_key="git@example.com:user/app",
    project_label="app",
    chain_id="bbbbbbbb-2222-4222-8222-222222222222",
    transcript_path="/home/user/.claude/projects/-home-user-src-app/a.jsonl",
    label="placeholder label",
    pinned=True,
    archived=True,
    note="n" * 520,  # over the 500 characters a hub keeps
    models=("model-a", "model-b"),
    status="running",
    remote_url=LINK,
    remote_url_at=AT - timedelta(hours=1),
    remote_urls=(f"{LINK}_old", LINK),
    open_url=LINK,
    waiting_on="permission",
    stale=True,
    received_at=AT + timedelta(minutes=1),
    resume_url="https://hub.example.com/machines/a/sessions/b",
    machine_url="http://a.example.com:7787",
)
"""Every optional field set."""

BARE_ROW = SessionRow(
    session_id="cccccccc-3333-4333-8333-333333333333",
    cwd=None,
    git_branch=None,
    version=None,
    title=None,
    first_prompt=None,
    last_user=None,
    last_assistant=None,
    started_at=None,
    last_activity_at=None,
    message_count=0,
    previous_session_id=None,
    machine="local",
    project_key="",
    project_label="",
    chain_id="cccccccc-3333-4333-8333-333333333333",
    transcript_path="",
)
"""No optional field set."""

BUSY_ROW = SessionRow(
    session_id="dddddddd-4444-4444-8444-444444444444",
    cwd="/home/user/src/app",
    git_branch=None,
    version="2.1.312",
    title="placeholder at work",
    first_prompt=None,
    last_user=None,
    last_assistant=None,
    started_at=AT - timedelta(hours=3),
    last_activity_at=AT - timedelta(minutes=5),
    message_count=3,
    previous_session_id=None,
    machine="local",
    project_key="/home/user/src/app",
    project_label="app",
    chain_id="dddddddd-4444-4444-8444-444444444444",
    transcript_path="/home/user/.claude/projects/-home-user-src-app/d.jsonl",
    status="background",
    busy=True,
)
"""Working, which a session waiting on someone (`FULL_ROW`) cannot be."""

ROWS = [FULL_ROW, BUSY_ROW, BARE_ROW]


def canonical(data: Any) -> str:
    return json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def same_as_stored(name: str, data: Any) -> None:
    assert canonical(data).encode() == (WIRE / f"{name}.json").read_bytes()


def snapshot_of_rows(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr("vigil.push.list_sessions", lambda *args, **kwargs: ROWS)
    monkeypatch.setattr(vigil, "__version__", "0.0.0")
    conn = sqlite3.connect(":memory:")
    try:
        return build_snapshot(conn, Config(machine="laptop"), LiveStatus(), AT)
    finally:
        conn.close()


def hub_store(app: FastAPI) -> HubStore:
    store = app.state.vigil.hub
    assert isinstance(store, HubStore)
    return store


def placeholder_peer(tmp_path: Path) -> Peer:
    token = tmp_path / "token"
    token.write_text("peer-token-" + "0123456789abcdef" * 2)
    token.chmod(0o600)
    return Peer("peer-b", "http://peer-b.example:7787", token)


def test_what_is_pushed(monkeypatch: pytest.MonkeyPatch) -> None:
    same_as_stored("pushed", snapshot_of_rows(monkeypatch))


def test_what_a_hub_stores_and_serves(
    hub_env: HubEnv, hub_app: FastAPI, hub_client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = hub_store(hub_app)
    now = AT + timedelta(minutes=1)
    monkeypatch.setattr(store, "_clock", lambda: now)
    body = json.dumps(snapshot_of_rows(monkeypatch)).encode()
    response = hub_client_for(PUSH_LAPTOP).put("/ingest/laptop/sessions", content=body)
    assert response.status_code == 200, response.text
    same_as_stored("stored", json.loads((store.directory / "laptop.json").read_bytes()))

    client = hub_client_for(READ)
    same_as_stored("hub_api", client.get("/api/v1/sessions?all=true").json())
    detail = client.get(f"/api/v1/sessions/{FULL_ROW.session_id}").json()
    same_as_stored("hub_api_detail", detail)
    # A machine not heard from lately: its sessions are served as last known.
    now += timedelta(days=1)
    same_as_stored("hub_api_stale", client.get("/api/v1/sessions?all=true").json())


def test_what_the_api_serves(web_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vigil.web.api.list_sessions", lambda *args, **kwargs: ROWS)
    same_as_stored("api", web_client.get("/api/v1/sessions").json())


def test_what_is_kept_of_a_peer(tmp_path: Path) -> None:
    served = (WIRE / "api.json").read_bytes()
    peer = placeholder_peer(tmp_path)
    cache = tmp_path / "peers"
    answering = httpx.MockTransport(lambda request: httpx.Response(200, content=served))
    fresh = fetch_peer_sessions(peer, transport=answering, cache_dir=cache)
    assert fresh.error is None
    same_as_stored("peer_cache", json.loads((cache / "peer-b.json").read_bytes())["sessions"])

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    stale = fetch_peer_sessions(peer, transport=httpx.MockTransport(refuse), cache_dir=cache)
    assert [row.session_id for row in stale.sessions] == [row.session_id for row in fresh.sessions]
    assert all(row.stale and row.status == "unknown" for row in stale.sessions)


def test_a_hub_takes_a_snapshot_from_the_previous_release(
    hub_app: FastAPI, hub_client_for: ClientFor
) -> None:
    # Recorded with vigil 0.2.0 itself, from `ROWS` (see the fixtures' README).
    body = (WIRE / "pushed-0.2.0.json").read_bytes()
    sent = json.loads(body)
    assert sent["vigil_version"] == "0.2.0"
    response = hub_client_for(PUSH_LAPTOP).put("/ingest/laptop/sessions", content=body)
    assert response.status_code == 200, response.text
    served = hub_client_for(READ).get("/api/v1/sessions?all=true").json()
    assert [row["id"] for row in served] == [row.session_id for row in ROWS]
    set_by_the_hub = {"stale", "received_at", "resume_url", "machine_url"}
    for got, was in zip(served, sent["sessions"], strict=True):
        assert set(got) == set(was)
        for key in set(got) - set_by_the_hub:
            assert got[key] == (was[key][:500] if key == "note" and was[key] else was[key]), key


def test_a_peer_on_the_previous_release_is_read(tmp_path: Path) -> None:
    # `GET /api/v1/sessions` served the same records as the push did.
    sessions = json.loads((WIRE / "pushed-0.2.0.json").read_bytes())["sessions"]
    peer = placeholder_peer(tmp_path)
    answering = httpx.MockTransport(lambda request: httpx.Response(200, json=sessions))
    cache = tmp_path / "peers"
    assert fetch_peer_sessions(peer, transport=answering, cache_dir=cache).error is None
    same_as_stored("peer_cache", json.loads((cache / "peer-b.json").read_bytes())["sessions"])
