"""`vigil serve` binds its port before it starts anything or opens a database."""

import json
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests.conftest import HubEnv, VigilEnv
from vigil import cli
from vigil.commands.serve import listen
from vigil.paths import data_dir
from vigil.web import app as web_app


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """What `create_app` was called with: nothing may be, when the port cannot be had."""
    calls: list[object] = []

    def create_app(config: object) -> None:
        calls.append(config)
        raise AssertionError("the application was made")

    monkeypatch.setattr(web_app, "create_app", create_app)
    return calls


def contents(folder: Path) -> list[Path]:
    return sorted(folder.rglob("*"))


def test_a_taken_port_is_reported_before_anything_is_opened(
    vigil_env_with_fleet: VigilEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir().mkdir(parents=True)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        assert cli.main(["serve", "--port", str(port)]) == 3
    assert contents(data_dir()) == []
    lines = capsys.readouterr().err.splitlines()
    assert lines == [
        f"vigil: cannot listen on 127.0.0.1:{port}: address already in use, by something "
        "that does not answer as a vigil"
    ]


def test_a_taken_port_never_runs_the_application_startup(
    vigil_env_with_fleet: VigilEnv, started: list[object]
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        assert cli.main(["serve", "--port", str(taken.getsockname()[1])]) == 3
    assert started == []
    assert not data_dir().exists()


def test_a_hub_takes_the_same_path(hub_env: HubEnv, started: list[object]) -> None:
    before = contents(hub_env.data_dir.parent)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        assert cli.main(["serve", "--port", str(taken.getsockname()[1])]) == 3
    assert started == []
    assert contents(hub_env.data_dir.parent) == before


@contextmanager
def answering_as_vigil(version: str) -> Iterator[int]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"status": "ok", "version": version}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def test_a_port_that_a_vigil_holds_says_so_with_its_version(
    vigil_env: VigilEnv, started: list[object], capsys: pytest.CaptureFixture[str]
) -> None:
    with answering_as_vigil("9.8.7") as port:
        assert cli.main(["serve", "--port", str(port)]) == 3
    assert capsys.readouterr().err == (
        f"vigil: cannot listen on 127.0.0.1:{port}: address already in use: "
        "a vigil already runs there (version 9.8.7)\n"
    )
    assert started == []


def test_another_failure_to_bind_gives_the_systems_reason(
    vigil_env: VigilEnv, started: list[object], capsys: pytest.CaptureFixture[str]
) -> None:
    token = data_dir().parent / "token"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("t" * 40 + "\n")
    token.chmod(0o600)
    with (vigil_env.claude_home.parent / "xdg_config/vigil/config.toml").open("a") as handle:
        handle.write(f'\n[server]\ntoken_file = "{token}"\n')
    # A documentation address (RFC 5737), which no machine has.
    assert cli.main(["serve", "--host", "192.0.2.1", "--port", "9000"]) == 3
    error = capsys.readouterr().err
    assert error.startswith("vigil: cannot listen on 192.0.2.1:9000: ")
    assert error.count("\n") == 1 and "in use" not in error
    assert started == []


def test_an_address_that_needs_remote_access_is_refused_before_any_bind(
    vigil_env: VigilEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bind(host: str, port: int) -> socket.socket:
        raise AssertionError("bound")

    monkeypatch.setattr("vigil.commands.serve.listen", bind)
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 2


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_the_port_is_held_from_the_bind_on(host: str) -> None:
    # Linux lets two sockets with SO_REUSEADDR bind one port while neither listens.
    with listen(host, 0) as first:
        with pytest.raises(OSError):
            listen(host, first.getsockname()[1])
        # Not passed on to what vigil runs: a terminal would keep the port after vigil ends.
        assert not first.get_inheritable()


@pytest.mark.parametrize("mode", ["vigil_env", "hub_env"])
def test_with_the_port_free_it_serves_and_stops_cleanly(
    mode: str, request: pytest.FixtureRequest
) -> None:
    request.getfixturevalue(mode)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    command = [sys.executable, "-m", "vigil", "serve", "--port", str(port)]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with subprocess.Popen(command, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL) as serving:
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=10) as answer:
                        assert answer.status == 200
                    break
                except OSError:
                    assert serving.poll() is None and time.monotonic() < deadline
                    time.sleep(0.05)
            serving.send_signal(signal.SIGINT)
            _, log = serving.communicate(timeout=10)
        finally:
            serving.kill()
    assert serving.returncode == 0
    assert f"Uvicorn running on http://127.0.0.1:{port} ".encode() in log
    assert b"Application shutdown complete" in log
    assert b"Traceback" not in log
