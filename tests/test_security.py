import asyncio
import socket
import sqlite3
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import VigilEnv
from vigil import cli
from vigil.config import ServerConfig, load_config
from vigil.web.app import create_app
from vigil.web.auth import FULL, SESSION_COOKIE, Grant
from vigil.web.security import (
    BindRefused,
    LoopbackGuard,
    Refusal,
    authorize,
    check_bind_address,
    check_request,
    host_name,
    is_loopback_host,
    is_same_origin,
)


@pytest.mark.parametrize(
    ("host", "name"),
    [
        ("127.0.0.1:7787", "127.0.0.1"),
        ("LOCALHOST", "localhost"),
        ("[::1]:7787", "[::1]"),
        ("[::1]", "[::1]"),
        ("localhost:", None),
        ("localhost:http", None),
        ("[::1", None),
        ("[::1]x", None),
        (":7787", None),
        ("", None),
    ],
)
def test_host_name(host: str, name: str | None) -> None:
    assert host_name(host) == name


@pytest.mark.parametrize(
    ("host", "ok"),
    [
        ("127.0.0.1:7787", True),
        ("localhost:7787", True),
        ("[::1]:7787", True),
        (None, False),
        ("evil.example", False),
        ("127.0.0.1.evil.example", False),
        ("localhost.evil.example:7787", False),
        ("127.0.0.2", False),  # loopback range, but not a name vigil answers on
        ("0.0.0.0", False),
        ("[::ffff:127.0.0.1]", False),
    ],
)
def test_is_loopback_host(host: str | None, ok: bool) -> None:
    assert is_loopback_host(host) is ok


@pytest.mark.parametrize(
    ("origin", "ok"),
    [
        ("http://127.0.0.1:7787", True),
        ("HTTP://127.0.0.1:7787", True),
        ("https://127.0.0.1:7787", True),
        ("http://127.0.0.1:7787/", True),
        (None, False),
        ("", False),
        ("null", False),
        ("http://127.0.0.1", False),
        ("http://127.0.0.1:7788", False),
        ("http://evil.example", False),
        ("http://127.0.0.1:7787.evil.example", False),
        ("http://127.0.0.1:7787/path", False),
        ("ftp://127.0.0.1:7787", False),
        ("http://[::1", False),
    ],
)
def test_is_same_origin(origin: str | None, ok: bool) -> None:
    assert is_same_origin(origin, "127.0.0.1:7787") is ok


def guarded_app() -> FastAPI:
    app = FastAPI()

    @app.get("/thing")
    def read() -> dict[str, bool]:
        return {"read": True}

    @app.post("/thing")
    def write() -> dict[str, bool]:
        return {"written": True}

    @app.delete("/thing")
    def remove() -> dict[str, bool]:
        return {"removed": True}

    app.add_middleware(LoopbackGuard)
    return app


def test_guard_checks_every_route() -> None:
    client = TestClient(guarded_app(), base_url="http://127.0.0.1:7787")
    assert client.get("/thing").json() == {"read": True}
    assert client.head("/thing").status_code not in (400, 403)  # passes the guard
    # Unknown routes are guarded too: nothing reaches the app from a foreign Host.
    assert client.get("/nothing", headers={"Host": "evil.example"}).status_code == 400
    assert client.post("/thing").status_code == 403
    assert client.delete("/thing").status_code == 403
    same_origin = {"Origin": "http://127.0.0.1:7787"}
    assert client.post("/thing", headers=same_origin).json() == {"written": True}
    assert client.delete("/thing", headers=same_origin).json() == {"removed": True}


def test_host_rebinding_rejected_without_a_host_header() -> None:
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        raise AssertionError("the guard let a request without Host through")

    scope = {"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""}
    asyncio.run(LoopbackGuard(app)(scope, receive, send))
    assert sent[0]["status"] == 400


MACHINE_HOST = "vigil.example.com"
MACHINE_URL = f"http://{MACHINE_HOST}:7787"
LOOPBACK_URL = "http://127.0.0.1:7787"
LOCAL_PEER = ("127.0.0.1", 50000)
REMOTE_PEER = ("192.0.2.10", 50000)  # TEST-NET-1: never a real client
PROXIED = {"X-Forwarded-For": "192.0.2.7"}
COMMIT = "0123456789abcdef0123456789abcdef01234567"
MACHINE_TOKENS = {
    scope: f"machine-{scope}-token-placeholder-" + "0" * 16 for scope in ("full", "read", "push")
}


def no_index() -> sqlite3.Connection:
    raise AssertionError("the index was opened")


@pytest.fixture
def machine_app(vigil_env: VigilEnv, tmp_path: Path) -> FastAPI:
    """A machine's service with a full, a read and a push token, `MACHINE_HOST` allowed, running
    `COMMIT`. Opening its index fails the test, so its lifespan must not run."""
    config = tmp_path / "xdg_config" / "vigil" / "config.toml"
    text = f'{config.read_text()}\n[server]\nallowed_hosts = ["{MACHINE_HOST}"]\n'
    for scope, token in MACHINE_TOKENS.items():
        path = tmp_path / f"{scope}.token"
        path.write_text(token)
        path.chmod(0o600)
        text += f'\n[[server.tokens]]\nfile = "{path}"\nscope = "{scope}"\n'
        text += 'machine = "laptop"\n' if scope == "push" else ""
    config.write_text(text)
    app = create_app(load_config(), conn_factory=no_index, start_watcher=False)
    app.state.vigil.commit = COMMIT
    return app


def machine_client(app: FastAPI, peer: tuple[str, int], base_url: str = MACHINE_URL) -> TestClient:
    return TestClient(app, base_url=base_url, client=peer, follow_redirects=False)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Accept": "text/html"},  # a browser is not sent to the login page either
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic d3Jvbmc="},
        {"Authorization": f"Bearer {MACHINE_TOKENS['full']}"},
        {"Authorization": f"Bearer {MACHINE_TOKENS['read']}"},
        {"Authorization": f"Bearer {MACHINE_TOKENS['push']}"},
        {"Cookie": f"{SESSION_COOKIE}=forged"},
    ],
)
@pytest.mark.parametrize("proxy", [{}, PROXIED])
@pytest.mark.parametrize("peer", [LOCAL_PEER, REMOTE_PEER])
def test_healthz_needs_no_credentials(
    machine_app: FastAPI, peer: tuple[str, int], proxy: dict[str, str], headers: dict[str, str]
) -> None:
    client = machine_client(machine_app, peer)
    response = client.get("/healthz", headers={**proxy, **headers})
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "commit": COMMIT}
    assert client.head("/healthz", headers={**proxy, **headers}).status_code == 200


@pytest.mark.parametrize("proxy", [{}, PROXIED])
def test_healthz_host_rule_applies(machine_app: FastAPI, proxy: dict[str, str]) -> None:
    for peer in (LOCAL_PEER, REMOTE_PEER):
        client = machine_client(machine_app, peer)
        for host in ("evil.example", f"{MACHINE_HOST}.evil.example", "localhost:http"):
            for method in ("GET", "HEAD"):
                response = client.request(method, "/healthz", headers={**proxy, "Host": host})
                assert response.status_code == 400, (peer, host, method)


def test_healthz_exception_is_that_path_and_those_methods(machine_app: FastAPI) -> None:
    client = machine_client(machine_app, REMOTE_PEER)
    origin = {"Origin": MACHINE_URL}
    read = {"Authorization": f"Bearer {MACHINE_TOKENS['read']}"}
    for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"):
        for proxy in ({}, PROXIED):
            response = client.request(method, "/healthz", headers={**proxy, **origin})
            assert response.status_code == 401, method
        response = client.request(method, "/healthz", headers=read)
        assert response.json() == {"detail": "needs scope full"}, method
    for path in (
        "/healthz/",
        "/healthz/anything",
        "/healthz/..",
        "/healthzz",
        "/HEALTHZ",
        "/health",
    ):
        for method in ("GET", "HEAD"):
            response = client.request(method, path)
            assert response.status_code == 401, (method, path)
        assert client.get(path, headers=read).status_code == 403, path
        response = client.get(path, headers={"Accept": "text/html"})
        assert response.status_code == 303, path
        assert response.headers["location"].startswith("/login?next="), path
    for path in ("/api/v1/health", "/api/v1/sessions"):
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers=PROXIED).status_code == 401, path


def test_healthz_exception_is_not_for_websockets(machine_app: FastAPI) -> None:
    scope = {
        "type": "websocket",
        "path": "/healthz",
        "headers": [(b"host", MACHINE_HOST.encode())],
        "client": REMOTE_PEER,
        "query_string": b"",
    }
    refusal = check_request(scope, machine_app.state.vigil_auth)
    assert isinstance(refusal, Refusal)
    assert refusal.status == 401


def test_healthz_without_remote_access(vigil_env: VigilEnv) -> None:
    app = create_app(load_config(), conn_factory=no_index, start_watcher=False)
    assert app.state.vigil_auth is None
    local = machine_client(app, LOCAL_PEER, LOOPBACK_URL)
    remote = machine_client(app, REMOTE_PEER, LOOPBACK_URL)
    for method in ("GET", "HEAD"):
        assert local.request(method, "/healthz").status_code == 200
        assert local.request(method, "/healthz", headers=PROXIED).status_code == 403
        assert remote.request(method, "/healthz").status_code == 403
        response = local.request(method, "/healthz", headers={"Host": MACHINE_HOST})
        assert response.status_code == 400
    assert local.post("/healthz").status_code == 403  # no Origin, as for any POST


def test_check_bind_address() -> None:
    check_bind_address("127.0.0.1", ServerConfig())
    for host in ("0.0.0.0", "::", "192.0.2.1", "localhost", "::1"):
        with pytest.raises(BindRefused, match="127.0.0.1 only"):
            check_bind_address(host, ServerConfig())


def test_serve_refuses_non_loopback(
    vigil_env: VigilEnv, served: list[uvicorn.Server], capsys: pytest.CaptureFixture[str]
) -> None:
    for host in ("0.0.0.0", "192.0.2.1", "::"):
        assert cli.main(["serve", "--host", host]) == 2
        assert f"refusing to listen on {host}" in capsys.readouterr().err
    assert served == []


def test_serve_binds_loopback_on_the_configured_port(
    vigil_env: VigilEnv, served: list[uvicorn.Server]
) -> None:
    assert cli.main(["serve"]) == 0
    assert cli.main(["serve", "--port", "9000"]) == 0
    expected = [("127.0.0.1", 7787), ("127.0.0.1", 9000)]
    assert [(server.config.host, server.config.port) for server in served] == expected


def test_serve_ends_with_status_3_when_it_could_not_start(
    vigil_env: VigilEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        with pytest.raises(SystemExit) as ended:  # by uvicorn, as with `uvicorn.run`
            cli.main(["serve", "--port", str(port)])
    assert ended.value.code == 3
    # And when the server gives up without a word.
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: None)
    assert cli.main(["serve"]) == 3


def test_ctrl_c_ends_serve_with_status_0(
    vigil_env: VigilEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(self: uvicorn.Server) -> None:
        self.started = True
        raise KeyboardInterrupt

    monkeypatch.setattr(uvicorn.Server, "run", run)
    assert cli.main(["serve"]) == 0


def test_serve_limits_how_long_it_waits_for_open_requests(
    vigil_env: VigilEnv, served: list[uvicorn.Server]
) -> None:
    assert cli.main(["serve"]) == 0
    limit = served[0].config.timeout_graceful_shutdown
    assert limit is not None and 0 < limit <= 5


READ = Grant("read")
PUSH_LAPTOP = Grant("push", "laptop")


@pytest.mark.parametrize(
    ("grant", "method", "path", "expected"),
    [
        (READ, "GET", "/api/v1/sessions", None),
        (READ, "HEAD", "/api/v1/health", None),
        (READ, "GET", "/api/v1/sessions/x/reviews", None),
        (READ, "GET", "/", "needs scope full"),
        (READ, "GET", "/api/v10/sessions", "needs scope full"),
        (READ, "GET", "/peers/x/api/v1/sessions/x/reviews", "needs scope full"),
        (READ, "POST", "/sessions/x/meta", "needs scope full"),
        (READ, "POST", "/api/v1/sessions", "needs scope full"),
        (READ, "GET", "/static/vigil.css", "needs scope full"),
        (READ, "PUT", "/ingest/laptop/sessions", "needs scope push for laptop"),
        (PUSH_LAPTOP, "PUT", "/ingest/laptop/sessions", None),
        (PUSH_LAPTOP, "POST", "/ingest/laptop/heartbeat", None),
        (PUSH_LAPTOP, "POST", "/ingest/desk/heartbeat", "needs scope push for desk"),
        (PUSH_LAPTOP, "POST", "/ingest/laptop/events", None),
        (PUSH_LAPTOP, "POST", "/ingest/desk/events", "needs scope push for desk"),
        (PUSH_LAPTOP, "PUT", "/ingest/laptop/events", "needs scope push for laptop"),
        (PUSH_LAPTOP, "POST", "/ingest/laptop/map", None),
        (PUSH_LAPTOP, "POST", "/ingest/desk/map", "needs scope push for desk"),
        (PUSH_LAPTOP, "GET", "/ingest/laptop/map", "needs scope push for laptop"),
        (FULL, "POST", "/ingest/laptop/map", "needs scope push for laptop"),
        (PUSH_LAPTOP, "POST", "/ingest/laptop/events/", "needs scope push for laptop"),
        (PUSH_LAPTOP, "POST", "/ingest/laptop/events/x", "needs scope push for laptop"),
        (PUSH_LAPTOP, "PUT", "/ingest/desk/sessions", "needs scope push for desk"),
        (Grant("push", "desk"), "PUT", "/ingest/laptop/sessions", "needs scope push for laptop"),
        (PUSH_LAPTOP, "POST", "/ingest/laptop/sessions", "needs scope push for laptop"),
        (PUSH_LAPTOP, "GET", "/ingest/laptop/sessions", "needs scope push for laptop"),
        (PUSH_LAPTOP, "DELETE", "/ingest/laptop", "needs scope push for laptop"),
        (PUSH_LAPTOP, "GET", "/api/v1/sessions", "needs scope read"),
        (PUSH_LAPTOP, "HEAD", "/api/v1/health", "needs scope read"),
        (PUSH_LAPTOP, "POST", "/api/v1/sessions", "needs scope full"),
        (PUSH_LAPTOP, "GET", "/", "needs scope full"),
        (PUSH_LAPTOP, "POST", "/sessions/x/resume", "needs scope full"),
        (FULL, "PUT", "/ingest/laptop/sessions", "needs scope push for laptop"),
        (FULL, "POST", "/ingest/laptop/heartbeat", "needs scope push for laptop"),
        (FULL, "POST", "/ingest/laptop/events", "needs scope push for laptop"),
        (READ, "POST", "/ingest/laptop/events", "needs scope push for laptop"),
        (FULL, "GET", "/ingest", None),
        (FULL, "POST", "/sessions/x/resume", None),
        (FULL, "GET", "/api/v1/sessions", None),
        (FULL, "GET", "/", None),
        (READ, "GET", "/healthz", None),
        (PUSH_LAPTOP, "HEAD", "/healthz", None),
        (FULL, "GET", "/healthz", None),
        (READ, "POST", "/healthz", "needs scope full"),
        (PUSH_LAPTOP, "GET", "/healthz/", "needs scope full"),
        (READ, "GET", "/healthz/x", "needs scope full"),
    ],
)
def test_authorize_table(grant: Grant, method: str, path: str, expected: str | None) -> None:
    refusal = authorize(grant, method, path)
    if expected is None:
        assert refusal is None
    else:
        assert refusal is not None
        assert (refusal.status, refusal.reason) == (403, expected)


def test_local_requests_are_full_but_not_ingest() -> None:
    client = TestClient(guarded_app(), base_url="http://127.0.0.1:7787")
    assert client.get("/thing").status_code == 200
    response = client.put("/ingest/laptop/sessions", headers={"Origin": "http://127.0.0.1:7787"})
    assert response.status_code == 403
    assert response.json() == {"detail": "needs scope push for laptop"}
