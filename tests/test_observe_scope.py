"""The `observe` scope: every route of the app, taken from its own route table, on a machine and on
a hub, with every method. A route added later is covered without a change here."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from tests.conftest import (
    HUB_HOST,
    HUB_REMOTE_PEER,
    HUB_URL,
    HubEnv,
    VigilEnv,
    batch,
)
from vigil.config import ConfigError, load_config
from vigil.harness.adapters import claude_code
from vigil.index.db import connect
from vigil.index.scanner import scan
from vigil.paths import config_path
from vigil.web.app import create_app
from vigil.web.auth import AuthError, Grant
from vigil.web.security import authorize

OBSERVE = "observe-token-placeholder-" + "5" * 16
ACTING = ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT", "post", "PURGE")
OBSERVER = Grant("observe")


def add_token(folder: Path, token: str, scope: str, extra: str = "") -> None:
    """Add a `[[server.tokens]]` entry to the config file in use."""
    path = folder / f"{scope}-token"
    path.write_text(token + "\n")
    path.chmod(0o600)
    with config_path().open("a") as config:
        config.write(f'\n[[server.tokens]]\nfile = "{path}"\nscope = "{scope}"\n{extra}')


def observer_of(app: FastAPI) -> TestClient:
    return TestClient(
        app,
        base_url=HUB_URL,
        client=HUB_REMOTE_PEER,
        headers={"Authorization": f"Bearer {OBSERVE}"},
        follow_redirects=False,
    )


@pytest.fixture(params=["local", "hub"])
def app(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[FastAPI]:
    """A vigil that has an `observe` token, on a machine and in hub mode. Its change stream ends at
    once, as it does when the service stops."""
    if request.param == "hub":
        request.getfixturevalue("hub_env")
        add_token(tmp_path, OBSERVE, "observe")
        made = create_app(load_config())
    else:
        env: VigilEnv = request.getfixturevalue("vigil_env")
        with config_path().open("a") as config:
            config.write(f'\n[fleet]\nenabled = true\n[server]\nallowed_hosts = ["{HUB_HOST}"]\n')
        add_token(tmp_path, OBSERVE, "observe")
        conn = connect(env.index)
        scan(conn, claude_code(env.claude_home))
        conn.close()
        made = create_app(load_config(), start_watcher=False)
    made.state.vigil.end_streams()
    yield made


def paths_of(app: FastAPI) -> list[str]:
    """The path of every route, each parameter filled in with the name of a machine of the hub."""
    routes = [route.path for route in iter_route_contexts(app.routes)]
    assert None not in routes and len(routes) > 30
    return sorted({re.sub(r"\{[^}]*\}", "desk", path) for path in routes if path is not None})


def test_observe_reads_every_route_and_acts_on_none(app: FastAPI) -> None:
    paths = paths_of(app)
    for path in ("/sessions/desk/resume", "/start", "/ingest/desk/events", "/live", "/logout"):
        assert path in paths
    client = observer_of(app)
    for path in paths:
        for method in ACTING:
            answer = client.request(method, path)
            assert answer.status_code == 403, (method, path)
            assert answer.json()["detail"].startswith("needs scope full"), (method, path)
        for method in ("GET", "HEAD"):
            answer = client.request(method, path)
            if path.startswith("/ingest/"):
                assert answer.status_code == 403, (method, path)
            else:
                # Whatever the route itself says (404, 405, 409, or 422) for this request.
                assert answer.status_code not in (401, 403, 500), (method, path)


def test_a_route_added_later_is_refused_too(app: FastAPI) -> None:
    ran: list[str] = []

    def act() -> None:
        ran.append("ran")

    methods = ["POST", "PUT", "PATCH", "DELETE"]
    app.add_api_route("/api/v1/new-action", act, methods=methods)
    client = observer_of(app)
    assert "/api/v1/new-action" in paths_of(app)
    for method in methods:
        assert client.request(method, "/api/v1/new-action").status_code == 403
    assert ran == []


def test_observe_opens_the_pages_the_api_and_the_stream(app: FastAPI) -> None:
    client = observer_of(app)
    pages = ("/", "/live", "/api/v1/sessions", "/api/v1/lanes", "/api/v1/fleet/cursor")
    for path in (*pages, "/api/v1/needs-you"):
        assert client.get(path).status_code == 200, path
    stream = client.get("/api/v1/stream")
    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")


def test_observe_cannot_log_a_browser_in(app: FastAPI) -> None:
    client = observer_of(app)
    del client.headers["authorization"]
    answer = client.post("/login", data={"token": OBSERVE}, headers={"Origin": HUB_URL})
    assert answer.status_code in (401, 404)  # 404: there is no `full` token to log in with
    assert "set-cookie" not in answer.headers


def test_observe_stores_no_event_on_a_hub(hub_env: HubEnv, tmp_path: Path) -> None:
    add_token(tmp_path, OBSERVE, "observe")
    client = observer_of(create_app(load_config()))
    assert client.post("/ingest/desk/events", json=batch()).status_code == 403
    assert client.put("/ingest/desk/sessions", json={}).status_code == 403
    assert client.post("/ingest/desk/heartbeat", json={}).status_code == 403
    assert not (hub_env.data_dir / "fleet.db").exists()


def test_the_rule_does_not_look_at_the_path() -> None:
    for path in ("/", "/healthz", "/login", "/ingest/desk/events", "/static/x", "//", ""):
        refusal = authorize(OBSERVER, "POST", path)
        assert refusal is not None and refusal.status == 403, path
    assert authorize(OBSERVER, "GET", "/healthz") is None
    # `read` still opens the API only.
    assert authorize(Grant("read"), "GET", "/live") is not None
    assert authorize(Grant("read"), "GET", "/api/v1/stream") is None


# The names of tokens.


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ('machine = "desk"\n', "only for scope push"),
        ('name = "a b"\n', "letters, digits"),
        ('name = "Loopback"\n', "a meaning of its own"),
        ('name = "cli"\n', "a meaning of its own"),
    ],
)
def test_an_observe_entry_that_does_not_load(
    vigil_env: VigilEnv, tmp_path: Path, extra: str, problem: str
) -> None:
    add_token(tmp_path, OBSERVE, "observe", extra)
    with pytest.raises(ConfigError, match=problem):
        load_config()


def test_two_tokens_have_two_names(vigil_env: VigilEnv, tmp_path: Path) -> None:
    add_token(tmp_path, OBSERVE, "observe", 'name = "wall"\n')
    assert load_config().server.tokens[0].name == "wall"
    add_token(tmp_path, "read-" + OBSERVE, "read", 'name = "wall"\n')
    with pytest.raises(ConfigError, match="given twice"):
        load_config()


def test_a_token_is_not_its_own_name(vigil_env: VigilEnv, tmp_path: Path) -> None:
    add_token(tmp_path, OBSERVE, "observe", f'name = "{OBSERVE}"\n')
    with pytest.raises(AuthError) as refused:
        create_app(load_config())
    assert OBSERVE not in str(refused.value)
