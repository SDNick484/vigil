"""The analysis endpoints (analysis plan, Task 7): `GET /api/v1/sessions/{id}/analysis`."""

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    FULL,
    LOOPBACK_URL,
    MAIN,
    READ,
    VigilEnv,
    freeze_tree,
    thaw_tree,
)
from tests.test_auth import (
    PUSH_TOKEN,
    READ_TOKEN,
    REMOTE_HOST,
    REMOTE_PEER,
    REMOTE_URL,
    bearer,
    write_config,
    write_token,
)
from vigil.analysis import DETAIL_KEYS, FORMAT, analyze_session, fingerprint, summary_of
from vigil.config import load_config
from vigil.index.db import connect
from vigil.index.scanner import scan
from vigil.web.app import create_app


def indexed(env: VigilEnv) -> None:
    """Scan the Claude home into the CLI's index again, so the analysis fixtures copied in after
    `vigil_env` are indexed (scanning only reads the Claude home)."""
    conn = connect(env.index)
    scan(conn, env.claude_home)
    conn.close()


@pytest.fixture
def client(vigil_env: VigilEnv, analysis_home: Path) -> Iterator[TestClient]:
    """The web service over the fixture transcripts and the analysis fixtures (frozen)."""
    indexed(vigil_env)
    app = create_app(
        load_config(), conn_factory=lambda: connect(vigil_env.index), start_watcher=False
    )
    with TestClient(app, base_url=LOOPBACK_URL, headers={"Origin": LOOPBACK_URL}) as found:
        yield found


def url(session_id: str = MAIN) -> str:
    return f"/api/v1/sessions/{session_id}/analysis"


def test_session_analysis_summary(client: TestClient, analysis_home: Path) -> None:
    response = client.get(url())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["format"] == FORMAT == 1
    assert body["session_id"] == MAIN
    assert not set(DETAIL_KEYS) & set(body)
    assert body == summary_of(analyze_session(analysis_home / f"{MAIN}.jsonl"))
    assert client.get(url(), params={"detail": "summary"}).json() == body


def test_session_analysis_full(client: TestClient, analysis_home: Path) -> None:
    response = client.get(url(), params={"detail": "full"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(DETAIL_KEYS) <= set(body)
    assert body == analyze_session(analysis_home / f"{MAIN}.jsonl")


def test_session_analysis_bad_detail(client: TestClient) -> None:
    assert client.get(url(), params={"detail": "nope"}).status_code == 422


def test_session_analysis_unknown(client: TestClient) -> None:
    response = client.get(url("nothing"))
    assert response.status_code == 404
    assert response.json() == {
        "detail": "no session matches 'nothing' (unknown, or an ambiguous id prefix)"
    }


def test_session_analysis_transcript_gone(client: TestClient, vigil_env: VigilEnv) -> None:
    thaw_tree(vigil_env.claude_home)
    next(vigil_env.claude_home.rglob(f"{MAIN}.jsonl")).unlink()
    freeze_tree(vigil_env.claude_home)
    response = client.get(url())
    assert response.status_code == 404
    assert response.json() == {"detail": "this session's transcript cannot be read"}


def test_session_analysis_by_prefix(client: TestClient) -> None:
    response = client.get(url(MAIN[:8]))
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == MAIN


def test_cache_stale_after_append(
    client: TestClient, vigil_env: VigilEnv, analysis_home: Path
) -> None:
    """Review Focus 1: a session that is still running. Its half-written last line is not read,
    the report is served, and once the line is finished (and another prompt begun) the next
    request recomputes it because the fingerprint changed."""
    path = analysis_home / f"{MAIN}.jsonl"
    before = client.get(url(), params={"detail": "full"}).json()
    assert before["source"]["partial_last_line"] is True
    assert before["exchanges"]["total"] == 5
    old = fingerprint(path)

    thaw_tree(vigil_env.claude_home)
    with path.open("ab") as handle:
        handle.write(b'tten"}}\n')
    freeze_tree(vigil_env.claude_home)

    after = client.get(url(), params={"detail": "full"}).json()
    assert after["source"]["partial_last_line"] is False
    assert after["exchanges"]["total"] == 6
    assert after["exchange_list"][-1]["active_source"] == "derived"
    assert after == analyze_session(path)
    conn = sqlite3.connect(vigil_env.index)
    stored = conn.execute(
        "SELECT fingerprint FROM session_analysis WHERE session_id = ?", (MAIN,)
    ).fetchone()
    conn.close()
    assert stored[0] == fingerprint(path) != old


def test_session_analysis_not_on_a_hub(hub_client_for: Callable[..., TestClient]) -> None:
    for token in (FULL, READ):
        response = hub_client_for(token).get(url())
        assert response.status_code == 404
        assert response.json() == {"detail": "not available on a hub"}


def test_session_analysis_scopes(vigil_env: VigilEnv, analysis_home: Path, tmp_path: Path) -> None:
    """As for `/numbers`: a `read` bearer token may read the analysis, a `push` one may not."""
    token_file = write_token(tmp_path / "token")
    read = write_token(tmp_path / "read", READ_TOKEN)
    push = write_token(tmp_path / "push", PUSH_TOKEN)
    write_config(
        vigil_env,
        f'token_file = "{token_file}"\nallowed_hosts = ["{REMOTE_HOST}"]\n\n'
        f'[[server.tokens]]\nfile = "{read}"\nscope = "read"\n\n'
        f'[[server.tokens]]\nfile = "{push}"\nscope = "push"\nmachine = "laptop"',
    )
    indexed(vigil_env)
    app = create_app(
        load_config(), conn_factory=lambda: connect(vigil_env.index), start_watcher=False
    )
    with TestClient(app, base_url=REMOTE_URL, client=REMOTE_PEER) as remote:
        for path in (url(), f"/api/v1/sessions/{MAIN}/numbers"):
            response = remote.get(path, headers=bearer(READ_TOKEN))
            assert response.status_code == 200, (path, response.text)
            response = remote.get(path, headers=bearer(PUSH_TOKEN))
            assert response.status_code == 403, path
            assert response.json() == {"detail": "needs scope read"}
        assert remote.get(url(), headers=bearer()).json()["session_id"] == MAIN
