"""Shared fixtures. Append new fixtures at the end of this file."""

import contextlib
import json
import stat
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

NO_JOB = "No job matching '{}'. Run 'claude agents' to list running sessions.\n"
"""What the real `claude attach`, `stop` and `logs` print (to stderr, exiting 1) for an id that
is not a job id; a fake `claude` does the same (`FakeBin.install`, `tests.test_api`)."""
JOB_COMMANDS = ("attach", "stop", "logs")

_STUB = """#!{python}
import json, os, re, sys
with open({log!r}, "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
# As the real `claude`: attach, stop and logs take the 8-character job id, never a session id.
job = sys.argv[1:3]
JOB_COMMANDS, NO_JOB = {job_commands!r}, {no_job!r}
if os.path.basename(sys.argv[0]) == "claude" and len(job) == 2 and job[0] in JOB_COMMANDS:
    if not re.fullmatch("[0-9a-f]{{8}}", job[1]):
        sys.stderr.write(NO_JOB.format(job[1]))
        sys.exit(1)
sys.stdout.write({stdout!r})
sys.exit({exit_code})
"""


def freeze_tree(root: Path) -> None:
    """Make a tree read-only, so a test can prove vigil never writes under it."""
    for path in [root, *root.rglob("*")]:
        if not path.is_symlink():
            path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def thaw_tree(root: Path) -> None:
    """Undo freeze_tree so the tree can be changed or cleaned up."""
    for path in [root, *root.rglob("*")]:
        if not path.is_symlink():
            path.chmod(path.stat().st_mode | stat.S_IWUSR)


@pytest.fixture
def claude_home(tmp_path: Path) -> Iterator[Path]:
    """An empty Claude home. Populate it, then call freeze_tree() to make it read-only.

    The tree is made writable again at teardown so pytest can clean it up.
    """
    home = tmp_path / "claude_home"
    home.mkdir()
    yield home
    thaw_tree(home)


@dataclass(frozen=True)
class Call:
    argv: list[str]
    cwd: str


class FakeBin:
    """Recording stand-ins for external programs, installed on PATH."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._logs = directory / ".calls"
        self._logs.mkdir(parents=True, exist_ok=True)

    def install(self, name: str, stdout: str = "", exit_code: int = 0) -> Path:
        """Install an executable `name` that records argv and cwd, prints stdout, exits. As
        `claude`, it refuses `attach`, `stop` and `logs` with anything but an 8-character job id,
        as the real one does (`NO_JOB`)."""
        log = self._logs / f"{name}.jsonl"
        script = self.directory / name
        script.write_text(
            _STUB.format(
                python=sys.executable,
                log=str(log),
                stdout=stdout,
                exit_code=exit_code,
                job_commands=JOB_COMMANDS,
                no_job=NO_JOB,
            )
        )
        script.chmod(0o755)
        return script

    def calls(self, name: str) -> list[Call]:
        """Every recorded invocation of `name`, in order."""
        log = self._logs / f"{name}.jsonl"
        if not log.exists():
            return []
        lines = log.read_text().splitlines()
        return [Call(argv=entry["argv"], cwd=entry["cwd"]) for entry in map(json.loads, lines)]


@pytest.fixture
def fake_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeBin:
    """Put recording fakes on PATH. PATH is only the fake directory, so no real `claude`,
    `tmux` or terminal can ever be launched; an executable that is not installed is missing."""
    directory = tmp_path / "fakebin"
    directory.mkdir()
    monkeypatch.setenv("PATH", str(directory))
    return FakeBin(directory)


# Imported here rather than at the top so this file stays append-only.
import shutil  # noqa: E402
import sqlite3  # noqa: E402

from vigil.harness.adapters import claude_code  # noqa: E402
from vigil.index.db import connect  # noqa: E402
from vigil.index.scanner import scan  # noqa: E402

FIXTURE_TRANSCRIPTS = Path(__file__).parent / "fixtures" / "transcripts"
FIXTURE_PROJECT_DIR = "-home-user-src-fixture-repo"
HANDMADE_PROJECT_DIR = "-home-user-src-broken-repo"
SKIP_REMOTE_FIXTURE = shutil.ignore_patterns("remote-control.jsonl", "usage.jsonl")
"""For copying the hand-made transcripts: the Remote Control and usage ones are only for tests that
name them."""


def install_fixture_transcripts(claude_home: Path) -> Path:
    """Copy the fixture transcripts into `claude_home/projects/` in Claude Code's layout (the
    real ones, with their subagent folder, in one project folder; the hand-made one in another;
    `remote-control.jsonl` is left out, tests that need it copy it themselves).
    Returns the `projects` folder."""
    projects = claude_home / "projects"
    shutil.copytree(FIXTURE_TRANSCRIPTS / "2.1.312", projects / FIXTURE_PROJECT_DIR)
    shutil.copytree(
        FIXTURE_TRANSCRIPTS / "handmade",
        projects / HANDMADE_PROJECT_DIR,
        ignore=SKIP_REMOTE_FIXTURE,
    )
    return projects


@pytest.fixture
def index_db(tmp_path: Path, claude_home: Path) -> Iterator[sqlite3.Connection]:
    """An index at `tmp_path/data/index.db` built by scanning the fixture transcripts, which are
    installed in the `claude_home` fixture (left writable; call freeze_tree() to lock it)."""
    install_fixture_transcripts(claude_home)
    conn = connect(tmp_path / "data" / "index.db")
    scan(conn, claude_code(claude_home))
    yield conn
    conn.close()


@pytest.fixture
def proc_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point WSL detection at a fake `/proc/version` (a plain Linux kernel string), so tests never
    depend on the real machine. Overwrite the file to simulate WSL."""
    import vigil.terminal

    path = tmp_path / "proc_version"
    path.write_text("Linux version 6.0.0 (builder@example) (gcc) #1 SMP\n")
    monkeypatch.setattr(vigil.terminal, "PROC_VERSION", path)
    return path


@dataclass(frozen=True)
class VigilEnv:
    """A CLI run's whole world, all under tmp: HOME, XDG dirs, a config pointing at `claude_home`
    (holding the fixture transcripts) and fakes on PATH."""

    claude_home: Path
    index: Path
    bin: FakeBin


@pytest.fixture
def vigil_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claude_home: Path, fake_bin: FakeBin
) -> VigilEnv:
    """Isolate a CLI run from the real config, data folder and `~/.claude`. No `claude` is on PATH
    until a test installs a fake; there is no display, so no terminal is found."""
    install_fixture_transcripts(claude_home)
    config_home = tmp_path / "xdg_config"
    data_home = tmp_path / "xdg_data"
    (config_home / "vigil").mkdir(parents=True)
    (config_home / "vigil" / "config.toml").write_text(f'claude_home = "{claude_home}"\n')
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "WSL_DISTRO_NAME", "TERMINAL"):
        monkeypatch.delenv(name, raising=False)
    return VigilEnv(claude_home, data_home / "vigil" / "index.db", fake_bin)


# The web service (Task 7).
from fastapi.testclient import TestClient  # noqa: E402

from vigil.config import load_config  # noqa: E402
from vigil.web.app import create_app  # noqa: E402

LOOPBACK_URL = "http://127.0.0.1:7787"
"""Where tests reach the service. As an `Origin` header it makes a POST same-origin."""


@pytest.fixture
def web_client(vigil_env: VigilEnv) -> Iterator[TestClient]:
    """The web service over the fixture transcripts (scanned before the app starts; no watcher),
    in the `vigil_env` world. Requests go to `LOOPBACK_URL` with `Origin: LOOPBACK_URL`, as from a
    vigil page in the browser; `del client.headers["origin"]` to send none."""
    conn = connect(vigil_env.index)
    scan(conn, claude_code(vigil_env.claude_home))
    conn.close()
    app = create_app(
        load_config(), conn_factory=lambda: connect(vigil_env.index), start_watcher=False
    )
    with TestClient(app, base_url=LOOPBACK_URL, headers={"Origin": LOOPBACK_URL}) as client:
        yield client


# Cloudflare Access (hub plan, Task 6).
import threading  # noqa: E402
import time  # noqa: E402
from typing import Any  # noqa: E402

import httpx  # noqa: E402
import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from jwt.algorithms import RSAAlgorithm  # noqa: E402

ACCESS_TEAM = "example-team.cloudflareaccess.com"
ACCESS_ISSUER = f"https://{ACCESS_TEAM}"
CERTS_URL = f"https://{ACCESS_TEAM}/cdn-cgi/access/certs"
ACCESS_AUD = "aud-placeholder"


@dataclass(frozen=True)
class AccessKeys:
    """A signing key as Cloudflare Access holds it, and its public half as the certs endpoint
    serves it (a JWK with `kid`)."""

    private_key: rsa.RSAPrivateKey
    kid: str
    jwks: dict[str, Any]


def generate_access_keys(kid: str = "kid-placeholder-1", key_size: int = 2048) -> AccessKeys:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    jwk = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    return AccessKeys(private_key, kid, {**jwk, "kid": kid, "alg": "RS256", "use": "sig"})


@pytest.fixture
def access_keys() -> AccessKeys:
    """A fresh RSA 2048 Access signing key."""
    return generate_access_keys()


def make_assertion(keys: AccessKeys, **claims: Any) -> str:
    """A `Cf-Access-Jwt-Assertion` signed with `keys` (RS256, `kid` in the header): a user's for
    `author@example.com`, issued now and valid for 5 minutes, unless `claims` say otherwise; a
    claim given as None is left out."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": ACCESS_ISSUER,
        "aud": [ACCESS_AUD],
        "iat": now,
        "exp": now + 300,
        "email": "author@example.com",
        **claims,
    }
    payload = {name: value for name, value in payload.items() if value is not None}
    return jwt.encode(payload, keys.private_key, algorithm="RS256", headers={"kid": keys.kid})


class CertsServer(httpx.MockTransport):
    """The team's certs endpoint (`CERTS_URL`) serving `{"keys": [...]}` for `keys`. Counts
    `fetches`; with `fail` it cannot be reached; with `block` each fetch waits (up to 10 s) for
    the event to be set; with `redirect` it answers 302 to that URL. Every request it sees is in
    `requests`."""

    def __init__(self, *keys: AccessKeys) -> None:
        self.jwks = [key.jwks for key in keys]
        self.fetches = 0
        self.fail = False
        self.block: threading.Event | None = None
        self.redirect: str | None = None
        self.requests: list[httpx.Request] = []
        super().__init__(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) != CERTS_URL:
            return httpx.Response(404)
        self.fetches += 1
        if self.block is not None:
            self.block.wait(10)
        if self.fail:
            raise httpx.ConnectError("certs endpoint unreachable", request=request)
        if self.redirect is not None:
            return httpx.Response(302, headers={"Location": self.redirect})
        return httpx.Response(200, json={"keys": self.jwks})


# Hub mode (vigil hub, Task 9).
from fastapi import FastAPI  # noqa: E402

FULL = "hub-full-token-placeholder-" + "0" * 16
"""The hub's `server.token_file` token (scope `full`). Every hub token is a placeholder."""
READ = "hub-read-token-placeholder-" + "1" * 16
PUSH_LAPTOP = "hub-push-laptop-placeholder-" + "2" * 16
PUSH_DESK = "hub-push-desk-placeholder-" + "3" * 16
PUSH_GHOST = "hub-push-ghost-placeholder-" + "4" * 16
"""A `push` token for `ghost`, a machine the hub's `[[machines]]` does not list."""
HUB_HOST = "hub.example.com"


@dataclass(frozen=True)
class HubEnv:
    """A hub's world, all under tmp: its config file, its data folder and fakes on PATH."""

    config_path: Path
    data_dir: Path
    bin: FakeBin


def _hub_token(directory: Path, name: str, token: str) -> Path:
    path = directory / name
    path.write_text(token + "\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def hub_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_bin: FakeBin) -> HubEnv:
    """A vigil in hub mode: machines `laptop` (with a URL) and `desk`, a full `token_file`, a
    read token and push tokens for `laptop`, `desk` and the unlisted `ghost`, `HUB_HOST`
    allowed. Its `claude_home` does not exist, and a fake `claude` is installed so a test can
    assert it was never run."""
    root = tmp_path / "hub_env"  # apart from `vigil_env`'s, so a test can have both
    config_home = root / "xdg_config"
    data_home = root / "xdg_data"
    tokens = root / "tokens"
    (config_home / "vigil").mkdir(parents=True)
    tokens.mkdir()
    entries: list[tuple[str, str, str, str | None]] = [
        ("read", READ, "read", None),
        ("laptop", PUSH_LAPTOP, "push", "laptop"),
        ("desk", PUSH_DESK, "push", "desk"),
        ("ghost", PUSH_GHOST, "push", "ghost"),
    ]
    server = [
        "[server]",
        f'allowed_hosts = ["{HUB_HOST}"]',
        f'token_file = "{_hub_token(tokens, "full", FULL)}"',
    ]
    for name, token, scope, machine in entries:
        server += ["", "[[server.tokens]]", f'file = "{_hub_token(tokens, name, token)}"']
        server += [f'scope = "{scope}"'] + ([f'machine = "{machine}"'] if machine else [])
    config = config_home / "vigil" / "config.toml"
    config.write_text(
        "\n".join(
            [
                'mode = "hub"',
                f'claude_home = "{root / "no-claude-home"}"',
                "",
                "[hub_mode]",
                f'public_url = "https://{HUB_HOST}"',
                "",
                *server,
                "",
                "[[machines]]",
                'name = "laptop"',
                'url = "http://laptop.example.com:7787"',
                "",
                "[[machines]]",
                'name = "desk"',
                "",
            ]
        )
    )
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    fake_bin.install("claude", stdout="2.1.312 (Claude Code)\n")
    return HubEnv(config, data_home / "vigil", fake_bin)


@pytest.fixture
def hub_app(hub_env: HubEnv) -> FastAPI:
    """The service in hub mode (`hub_env`), as `vigil serve` builds it: no index, no watcher."""
    return create_app(load_config(hub_env.config_path))


# Ingest (vigil hub, Task 12).
import uuid  # noqa: E402
from collections.abc import Callable  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402

import vigil  # noqa: E402
from vigil.index.queries import SessionRow  # noqa: E402
from vigil.wire import session_to_dict  # noqa: E402

HUB_REMOTE_PEER = ("192.0.2.10", 50000)  # TEST-NET-1: never a real client
HUB_URL = f"http://{HUB_HOST}"


@pytest.fixture
def hub_client_for(hub_app: FastAPI) -> Iterator[Callable[..., TestClient]]:
    """Make clients of `hub_app` from another machine (`HUB_REMOTE_PEER`, `HUB_URL`), each
    sending `token` (one of the hub token constants) as its bearer token. The app's lifespan
    runs while they are open."""
    clients: list[TestClient] = []

    def make(token: str, **kwargs: Any) -> TestClient:
        kwargs.setdefault("follow_redirects", False)
        client = TestClient(
            hub_app,
            base_url=HUB_URL,
            client=HUB_REMOTE_PEER,
            headers={"Authorization": f"Bearer {token}"},
            **kwargs,
        )
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


def snapshot_body(
    machine: str = "laptop", sessions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """A snapshot `machine` would push (`PUT /ingest/{machine}/sessions`): `sessions` as given,
    else two placeholder sessions built with `session_to_dict` (ids derived from `machine`)."""
    if sessions is None:
        at = datetime(2026, 11, 25, 18, 0, tzinfo=UTC)
        sessions = []
        for number in range(2):
            session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"vigil-test/{machine}/{number}"))
            row = SessionRow(
                session_id=session_id,
                cwd="/home/user/src/app",
                git_branch="main",
                version="2.1.312",
                title=f"placeholder {number}",
                first_prompt="hello",
                last_user="hello",
                last_assistant="hi",
                started_at=at - timedelta(hours=1 + number),
                last_activity_at=at - timedelta(minutes=10 * number),
                message_count=2,
                previous_session_id=None,
                machine=machine,
                project_key="/home/user/src/app",
                project_label="app",
                chain_id=session_id,
                transcript_path=f"/home/user/.claude/projects/-home-user-src-app/{session_id}.jsonl",
                models=("claude-placeholder",),
                status="idle",
            )
            sessions.append(session_to_dict(row))
    return {
        "format": 1,
        "machine": machine,
        "generated_at": "2026-11-25T18:04:05Z",
        "vigil_version": vigil.__version__,
        "live_checked_at": None,
        "sessions": sessions,
    }


# The push client (vigil hub, Task 18).
class FakeHub(httpx.MockTransport):
    """A hub for a pushing machine: every request it gets is in `requests` (body read). Answers
    are taken from `script` first (a status code, a response, or a transport error class to
    raise); then `fail` (the same kinds) when set; else 200 with what the real hub answers."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.script: list[int | httpx.Response | type[httpx.TransportError]] = []
        self.fail: int | httpx.Response | type[httpx.TransportError] | None = None
        super().__init__(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        answer = self.script.pop(0) if self.script else self.fail
        if answer is None:
            if request.url.path.endswith("/heartbeat"):
                return httpx.Response(200, json={"ok": True})
            if request.url.path.endswith("/map"):
                return httpx.Response(200, json={"ok": True, "base": "0" * 16})
            return httpx.Response(200, json={"ok": True, "received_at": "2026-11-25T18:04:06Z"})
        if isinstance(answer, int):
            return httpx.Response(answer, json={"ok": False, "need_snapshot": answer == 409})
        if isinstance(answer, httpx.Response):
            return answer
        raise answer("the hub cannot be reached", request=request)

    def sent(self) -> list[tuple[str, str]]:
        """`(method, path)` of every request, in order."""
        return [(request.method, request.url.path) for request in self.requests]


class HubRelay(httpx.MockTransport):
    """Sends each request on to a hub app, as a client on another machine
    (`HUB_REMOTE_PEER`) reaching `HUB_URL`, while `down` is False; while it is True, every request
    fails to connect. `restart(app)` puts another app (its lifespan started) in place of the
    current one."""

    def __init__(self, app: FastAPI) -> None:
        self.down = False
        self._client = self._open(app)
        super().__init__(self._answer)

    @staticmethod
    def _open(app: FastAPI) -> TestClient:
        client = TestClient(app, base_url=HUB_URL, client=HUB_REMOTE_PEER, follow_redirects=False)
        client.__enter__()
        return client

    def restart(self, app: FastAPI) -> None:
        self.close_hub()
        self._client = self._open(app)

    def close_hub(self) -> None:
        self._client.__exit__(None, None, None)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        skip = {"host", "content-length", "transfer-encoding"}
        response = self._client.request(
            request.method,
            request.url.raw_path.decode("ascii"),
            headers={key: value for key, value in request.headers.items() if key not in skip},
            content=request.read(),
        )
        return httpx.Response(
            response.status_code,
            headers={"content-type": response.headers.get("content-type", "")},
            content=response.content,
        )


@pytest.fixture
def hub_transport(hub_app: FastAPI) -> Iterator[HubRelay]:
    """A transport that relays a pushing machine's requests to `hub_app` (`HubRelay`)."""
    relay = HubRelay(hub_app)
    yield relay
    relay.close_hub()


# Analysis (analysis plan, Task 2).
ANALYSIS_FIXTURES = FIXTURE_TRANSCRIPTS / "handmade" / "analysis"
"""The hand-made analysis fixtures, written by `build.py` in that folder."""
ANALYSIS_PROJECT_DIR = "-home-user-src-retro-repo"
"""Where `analysis_home` puts them, as Claude Code names the project folder of their `cwd`."""
T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
"""The time the fixtures count from."""
MAIN = "44444444-4444-4444-8444-444444444444"
"""The main hand-made session: every record kind the analysis reads, and two subagents."""
COPY = "55555555-5555-4555-8555-555555555555"
"""A session that starts as a copy of MAIN's records (same ids), then has an exchange of its own."""


@pytest.fixture
def analysis_home(claude_home: Path) -> Path:
    """Copy the analysis fixtures (not `build.py`) into
    `claude_home/projects/ANALYSIS_PROJECT_DIR/` and freeze the whole `claude_home`. Returns that
    project folder, so a transcript is `analysis_home / f"{MAIN}.jsonl"`. Request it after any
    fixture that writes into `claude_home` (`index_db`, `vigil_env`)."""
    folder = claude_home / "projects" / ANALYSIS_PROJECT_DIR
    shutil.copytree(ANALYSIS_FIXTURES, folder, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    freeze_tree(claude_home)
    return folder


# Fleet events (fleet walking skeleton, Task 1).
from collections.abc import Mapping  # noqa: E402

from vigil.fleet.events import AttrValue, Event, event_id  # noqa: E402


def make_event(
    *,
    name: str = "tool.started",
    attrs: Mapping[str, AttrValue] | None = None,
    at: datetime = T0,
    record: str = "r1",
    run: str = "s1",
    parent_run: str | None = None,
    machine: str = "desk",
    session: str = "s1",
    source: str = "transcript",
) -> Event:
    """A placeholder fleet event from Claude Code 2.1.312. Its id comes from the machine, the
    session and run, `record` and `name`, as an adapter's would."""
    return Event(
        id=event_id(machine, "claude-code", session + "/" + run, record, name),
        name=name,
        observed_at=at,
        machine=machine,
        harness="claude-code",
        harness_version="2.1.312",
        session=session,
        run=run,
        parent_run=parent_run,
        source=source,
        attrs=dict(attrs or {}),
    )


# Fleet store (fleet walking skeleton, Task 2).
from vigil.fleet.store import open_store  # noqa: E402


def state_event(
    run: str,
    at: datetime,
    state: str,
    *,
    waiting_on: str | None = None,
    source: str = "registry",
    machine: str = "desk",
) -> Event:
    """A `session.state_changed` event for the main run `run`, one per state and time."""
    attrs: dict[str, AttrValue] = {"vigil.state": state}
    if waiting_on is not None:
        attrs["vigil.waiting_on"] = waiting_on
    return make_event(
        name="session.state_changed",
        attrs=attrs,
        at=at,
        record=f"{state}@{at.isoformat()}",
        run=run,
        session=run,
        machine=machine,
        source=source,
    )


@pytest.fixture
def fleet_db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    """An empty fleet store at `tmp_path / "fleet.db"`."""
    conn = open_store(tmp_path / "fleet.db")
    yield conn
    conn.close()


# Fleet outbox and event ingest (fleet walking skeleton, Task 6).
from vigil.config import HubClientConfig  # noqa: E402
from vigil.fleet.events import to_wire  # noqa: E402
from vigil.fleet.outbox import EventSender  # noqa: E402
from vigil.push import HubPusher  # noqa: E402


def batch(
    first_seq: int = 1, count: int = 1, epoch: str = "e" * 16, at: datetime | None = None
) -> dict[str, Any]:
    """The body machine `desk` sends to `POST /ingest/desk/events`: `count` placeholder events
    numbered from `first_seq`, each a record of its own, at `at` (default: now)."""
    at = at or datetime.now(UTC)
    return {
        "format": 1,
        "epoch": epoch,
        "first_seq": first_seq,
        "events": [
            to_wire(make_event(record=str(seq), at=at))
            for seq in range(first_seq, first_seq + count)
        ],
    }


@pytest.fixture
def sender_to_hub(tmp_path: Path, hub_transport: HubRelay) -> EventSender:
    """An `EventSender` for machine `desk` that reaches `hub_app` through `hub_transport`."""
    token_file = _hub_token(tmp_path, "desk-push-token", PUSH_DESK)
    config = HubClientConfig(url=HUB_URL, token_file=token_file)
    return EventSender(HubPusher(config, "desk", transport=hub_transport))


class _TokenPusher(HubPusher):
    """A pusher for `desk` whose credential needs no file."""

    def _credentials(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {PUSH_DESK}"}


def pusher_over(transport: httpx.BaseTransport) -> HubPusher:
    """A `HubPusher` for machine `desk` over `transport`, with no token file."""
    return _TokenPusher(HubClientConfig(url=HUB_URL), "desk", transport=transport)


def pusher_answering(
    status: int, content: bytes = b"{}", headers: dict[str, str] | None = None
) -> HubPusher:
    """A `HubPusher` for machine `desk` whose hub gives every request this answer."""
    return pusher_over(
        httpx.MockTransport(lambda _: httpx.Response(status, content=content, headers=headers))
    )


# The live page (fleet walking skeleton, Task 8).
import socket  # noqa: E402

import uvicorn  # noqa: E402


@pytest.fixture
def unbound(monkeypatch: pytest.MonkeyPatch) -> None:
    """`vigil serve` gets a socket that is bound to nothing: a test of what it hands the server
    takes no port, so a vigil that runs on this machine does not matter."""
    monkeypatch.setattr("vigil.commands.serve.listen", lambda host, port: socket.socket())


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, unbound: None) -> list[uvicorn.Server]:
    """The servers `vigil serve` starts, none of which listens: each returns at once, as if it had
    been told to stop."""
    servers: list[uvicorn.Server] = []

    def run(self: uvicorn.Server, sockets: Any = None) -> None:
        self.started = True
        servers.append(self)

    monkeypatch.setattr(uvicorn.Server, "run", run)
    return servers


from vigil.harness.claude import cli as claude_cli  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_capabilities() -> None:
    """Forget what an earlier test's fake `claude` could do: every fake says the same version, by
    which it is remembered."""
    claude_cli.clear_cache()


# The whole fleet, wired (fleet walking skeleton, Task 9).
@pytest.fixture
def vigil_env_with_fleet(vigil_env: VigilEnv) -> VigilEnv:
    """`vigil_env` with `[fleet] enabled = true` in its config. The XDG folders in the environment
    are those of whichever was set up last, so a test that also has a hub asks for the hub first."""
    with config_path().open("a") as handle:
        handle.write("\n[fleet]\nenabled = true\n")
    return vigil_env


# Delegation workspaces.
from tests.delegation import Desk, make_desk  # noqa: E402
from vigil.paths import config_path  # noqa: E402


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    """An owner's repository, and vigil's delegations in a data directory beside it."""
    return make_desk(tmp_path)


# No test may open the owner's own vigil data.
@pytest.fixture(scope="session", autouse=True)
def nobodys_home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """`HOME`, and so vigil's config and data folders, for the whole run: an empty folder. A test
    that sets no home of its own, or undoes the one it had, is left with this one. The real index
    would get the migrations of the code under test, which the installed vigil may not know."""
    home = tmp_path_factory.mktemp("nobody")
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("HOME", str(home))
        for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
            patched.delenv(name, raising=False)
        yield home


# Antigravity CLI.
from tests.antigravity import AgyHome, install_antigravity_fixtures  # noqa: E402

__all__ = ["install_antigravity_fixtures"]


@pytest.fixture
def agy(tmp_path: Path) -> Iterator[AgyHome]:
    """A home folder of Antigravity CLI. After the test it holds what the test put there, unchanged,
    and nothing else: vigil wrote nothing in it."""
    home = AgyHome(tmp_path / "antigravity-cli")
    yield home
    home.check()


def break_index(path: Path, table: str, key: str) -> None:
    """Damage the database at `path` for real, as a crash on a full disk once did: the row of
    `table` whose `key` is `key` gets another rowid, and the entry of the table's primary-key index
    still points at the old one, where no row is."""
    index = f"sqlite_autoindex_{table}_1"

    def edit_schema(*statements: tuple[str, tuple[object, ...]]) -> None:
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("PRAGMA writable_schema = ON")
            for sql, values in statements:
                conn.execute(sql, values)
            version = conn.execute("PRAGMA schema_version").fetchone()[0]
            conn.execute(f"PRAGMA schema_version = {version + 1}")

    with contextlib.closing(sqlite3.connect(path)) as conn:
        query = "SELECT type, name, tbl_name, rootpage, sql FROM sqlite_schema WHERE name = ?"
        entry = conn.execute(query, (index,)).fetchone()
        sql = conn.execute(query, (table,)).fetchone()[-1]
    # SQLite forgets the index, so that it does not follow the row, and is then told of it again.
    set_sql = "UPDATE sqlite_schema SET sql = ? WHERE type = 'table' AND name = ?"
    plain = sql.replace("PRIMARY KEY", "")
    edit_schema(("DELETE FROM sqlite_schema WHERE name = ?", (index,)), (set_sql, (plain, table)))
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        moved = conn.execute(
            f"UPDATE {table} SET rowid = (SELECT max(rowid) + 2 FROM {table}) WHERE key = ?",
            (key,),
        )
        assert moved.rowcount == 1
    edit_schema(
        (set_sql, (sql, table)),
        (
            "INSERT INTO sqlite_schema (type, name, tbl_name, rootpage, sql) "
            "VALUES (?, ?, ?, ?, ?)",
            entry,
        ),
    )


# Hand-offs to a worker (#123).
from tests.handoff import Office, make_office  # noqa: E402


@pytest.fixture
def office(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Office:
    """A repository that may be delegated, with a fake `agy` to be scripted (`Office.worker`)."""
    return make_office(tmp_path, monkeypatch.setenv)
