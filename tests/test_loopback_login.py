"""`server.loopback_actions = "login"`: a request from this machine that acts needs a login, over
every route of the app, and the one-time link that logs a browser on this machine in."""

import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from tests.conftest import LOOPBACK_URL, HubEnv, VigilEnv
from tests.test_observe_scope import add_token, paths_of
from vigil import cli
from vigil.config import ConfigError, load_config
from vigil.fleet.store import open_store
from vigil.harness.adapters import claude_code
from vigil.index.db import connect
from vigil.index.scanner import scan
from vigil.paths import config_path, data_dir, fleet_path
from vigil.web.app import create_app
from vigil.web.auth import SESSION_COOKIE, AuthError
from vigil.web.login_link import LIFETIME, LINK_FILE, LoginLinks
from vigil.web.security import Refusal, check_request

LOCAL_PEER = ("127.0.0.1", 50000)
REMOTE_PEER = ("192.0.2.10", 50000)  # TEST-NET-1: never a real client
ORIGIN = {"Origin": LOOPBACK_URL}
FULL_TOKEN = "full-token-placeholder-" + "1" * 16
PAGE = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
SESSION = "e47d2def-0bb3-4d50-9f9c-8e38e4cdcfba"
PUBLIC = {"/login", "/logout"}


def configure(text: str) -> None:
    with config_path().open("a") as config:
        config.write(text)


def app_of(env: VigilEnv) -> FastAPI:
    conn = connect(env.index)
    scan(conn, claude_code(env.claude_home))
    conn.close()
    app = create_app(load_config(), start_watcher=False)
    app.state.vigil.feed.close()
    return app


def browser(
    app: FastAPI, *, peer: tuple[str, int] = LOCAL_PEER, url: str = LOOPBACK_URL
) -> TestClient:
    return TestClient(app, base_url=url, client=peer, follow_redirects=False)


def log_in(client: TestClient) -> None:
    code = LoginLinks(data_dir()).mint(time.time())
    answer = client.post("/login", data={"token": code}, headers=ORIGIN)
    assert (answer.status_code, answer.headers["location"]) == (303, "/")


@pytest.fixture
def login_app(vigil_env: VigilEnv) -> FastAPI:
    """A machine without remote access where acting needs a login."""
    configure('\n[server]\nloopback_actions = "login"\n')
    return app_of(vigil_env)


def acting_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every route with a method other than GET and HEAD, but for login and logout."""
    found = []
    for route in iter_route_contexts(app.routes):
        for method in getattr(route, "methods", None) or ():
            assert route.path is not None
            if method not in ("GET", "HEAD") and route.path not in PUBLIC:
                found.append((method, re.sub(r"\{[^}]*\}", "desk", route.path)))
    return sorted(found)


# The guard.


def test_every_acting_route_needs_a_login(login_app: FastAPI) -> None:
    routes = acting_routes(login_app)
    for path in ("/start", "/sessions/desk/resume", "/sessions/desk/restart-remote"):
        assert ("POST", path) in routes
    for path in ("review", "meta"):
        assert ("POST", f"/sessions/desk/{path}") in routes
    assert any(path.endswith("/apply") for _, path in routes)
    assert any(path.endswith("/always-use") for _, path in routes)
    assert any(path.startswith("/peers/") for _, path in routes)
    stranger, member = browser(login_app), browser(login_app)
    log_in(member)
    for method, path in routes:
        if path.startswith("/ingest/"):
            continue  # takes a `push` token only, in either setting
        answer = stranger.request(method, path, headers=ORIGIN)
        assert (answer.status_code, answer.json()["login"]) == (401, "/login"), (method, path)
        # The cookie counts only with this service's Origin.
        for origin in ({}, {"Origin": "http://127.0.0.1:3000"}):
            assert member.request(method, path, headers=origin).status_code == 403, (method, path)
        # Whatever the route itself says (400, 404, 409, or 422) for this request.
        answer = member.request(method, path, headers=ORIGIN)
        assert answer.status_code not in (401, 403, 500), (method, path)


def test_the_rule_is_the_method_and_not_the_route(login_app: FastAPI) -> None:
    ran: list[str] = []
    methods = ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
    login_app.add_api_route("/new-action", lambda: ran.append("ran"), methods=methods)
    client = browser(login_app)
    for path in paths_of(login_app):
        for method in methods:
            if path not in PUBLIC:
                answer = client.request(method, path, headers=ORIGIN)
                assert answer.status_code == 401, (method, path)
        # Reading stays open, whatever the route says to this request.
        assert client.get(path).status_code not in (401, 403, 500) or path.startswith("/ingest/")
    assert ran == []


def test_open_is_the_default_and_changes_nothing(vigil_env: VigilEnv) -> None:
    app = app_of(vigil_env)
    assert load_config().server.loopback_actions == "open"
    assert app.state.vigil_loopback is None
    client = browser(app)
    for method, path in acting_routes(app):
        if not path.startswith("/ingest/"):
            assert client.request(method, path).status_code == 403, (method, path)  # no Origin
            answer = client.request(method, path, headers=ORIGIN)
            assert answer.status_code not in (401, 403, 500), (method, path)
    assert client.get("/login").status_code == 404
    assert '<a href="/login">' not in client.get("/").text
    assert not (data_dir() / "session.key").exists()


@pytest.mark.parametrize("scope", ["full", "read", "observe"])
def test_a_token_acts_only_with_full(vigil_env: VigilEnv, tmp_path: Path, scope: str) -> None:
    configure('\n[server]\nloopback_actions = "login"\n')
    add_token(tmp_path, FULL_TOKEN, scope)
    client = browser(app_of(vigil_env))
    path = "/sessions/desk/resume"
    answer = client.post(path, headers={"Authorization": f"Bearer {FULL_TOKEN}"})  # and no Origin
    assert answer.status_code == (404 if scope == "full" else 403)
    assert client.post(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/", headers={"Authorization": "Bearer wrong"}).status_code == 200


def test_a_full_token_logs_in_here_and_each_cookie_is_for_its_side(
    vigil_env: VigilEnv, tmp_path: Path
) -> None:
    configure('\n[server]\nloopback_actions = "login"\nallowed_hosts = ["vigil.example"]\n')
    add_token(tmp_path, FULL_TOKEN, "full")
    app = app_of(vigil_env)
    remote_origin = {"Origin": "http://vigil.example:7787"}
    here = browser(app)
    there = browser(app, peer=REMOTE_PEER, url=remote_origin["Origin"])
    data = {"token": FULL_TOKEN}
    assert here.post("/login", data=data, headers=ORIGIN).status_code == 303
    assert there.post("/login", data=data, headers=remote_origin).status_code == 303
    path = "/sessions/desk/resume"
    assert here.post(path, headers=ORIGIN).status_code == 404
    assert there.post(path, headers=remote_origin).status_code == 404
    mine, theirs = here.cookies[SESSION_COOKIE], there.cookies[SESSION_COOKIE]
    here.cookies.clear()
    there.cookies.clear()
    crossed = {"Cookie": f"{SESSION_COOKIE}={theirs}"}
    assert here.post(path, headers=ORIGIN | crossed).status_code == 401
    crossed = {"Cookie": f"{SESSION_COOKIE}={mine}"}
    assert there.post(path, headers=remote_origin | crossed).status_code == 401
    # A one-time code is for this machine only.
    code = LoginLinks(data_dir()).mint(time.time())
    answer = there.post("/login", data={"token": code}, headers=remote_origin)
    assert (answer.status_code, "set-cookie" in answer.headers) == (401, False)
    assert "vigil login-token" not in there.get("/login").text


def test_host_proxy_and_websocket_rules_stand(login_app: FastAPI) -> None:
    client = browser(login_app)
    log_in(client)
    path = "/sessions/desk/resume"
    rebound = {"Host": "evil.example", "Origin": "http://evil.example"}
    assert client.post(path, headers=rebound).status_code == 400
    assert client.post(path, headers=ORIGIN | {"X-Forwarded-For": "192.0.2.7"}).status_code == 403
    assert client.post("/login", data={"token": "x"}).status_code == 403  # no Origin
    socket = {
        "type": "websocket",
        "path": "/",
        "headers": [(b"host", b"127.0.0.1:7787")],
        "client": LOCAL_PEER,
        "query_string": b"",
    }
    refusal = check_request(socket, None, None, login_app.state.vigil_loopback)
    assert isinstance(refusal, Refusal) and refusal.status == 401


def test_at_the_desk_and_in_the_audit_log(login_app: FastAPI, vigil_env: VigilEnv) -> None:
    vigil_env.bin.install("claude", "2.1.312 (Claude Code)\n")
    client = browser(login_app)
    assert client.post(f"/sessions/{SESSION}/resume", headers=ORIGIN).status_code == 401
    assert not fleet_path().exists()  # turned away at the door: no row
    log_in(client)
    seen: list[bool] = []

    def look() -> None:
        from vigil.resume import TERMINAL_ALLOWED

        seen.append(TERMINAL_ALLOWED.get())

    login_app.add_api_route("/look", look, methods=["POST"])
    client.post("/look", headers=ORIGIN)
    assert seen == [True]
    assert client.post(f"/sessions/{SESSION}/resume", headers=ORIGIN).status_code == 409
    store = open_store(fleet_path())
    actors = [row[0] for row in store.execute("SELECT actor FROM audit")]
    store.close()
    assert set(actors) == {"login"}


# What a browser is shown.


def test_a_refused_action_leads_to_the_login_page(login_app: FastAPI) -> None:
    client = browser(login_app)
    form = client.post("/sessions/desk/resume", headers=ORIGIN | PAGE)
    assert (form.status_code, form.headers["location"]) == (303, "/login")
    script = client.post("/sessions/desk/resume", headers=ORIGIN | PAGE | {"HX-Request": "true"})
    assert script.status_code == 401
    assert "vigil login-token" in script.json()["detail"]
    page = client.get("/").text
    assert 'data.login === "/login"' in page
    assert '<a href="/login">Log in</a>' in page
    assert "vigil login-token" in client.get("/login").text
    log_in(client)
    page = client.get("/").text
    assert '<a href="/login">Log in</a>' not in page and "Log out" in page
    assert client.post("/logout", headers=ORIGIN).headers["location"] == "/login"
    assert client.post("/sessions/desk/resume", headers=ORIGIN).status_code == 401


# The link.


def test_login_token_prints_a_link_that_works_once(
    login_app: FastAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["login-token"]) == 0
    link = capsys.readouterr().out.strip()
    parts = urlsplit(link)
    # In the fragment: no request line, log, or Referer holds it.
    assert (parts.netloc, parts.path, parts.query) == ("127.0.0.1:7787", "/login", "")
    code = parts.fragment.removeprefix("code=")
    kept = data_dir() / LINK_FILE
    assert kept.stat().st_mode & 0o777 == 0o600
    assert code not in kept.read_text()
    first, second = browser(login_app), browser(login_app)
    wrong = first.post("/login", data={"token": "x" * 43}, headers=ORIGIN)
    assert wrong.status_code == 401  # and does not use up the link
    answer = first.post("/login", data={"token": code, "next": "/usage"}, headers=ORIGIN)
    assert (answer.status_code, answer.headers["location"]) == (303, "/usage")
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    again = second.post("/login", data={"token": code}, headers=ORIGIN)
    assert (again.status_code, "set-cookie" in again.headers) == (401, False)
    assert code not in again.text
    assert not kept.exists()


def test_login_token_names_where_vigil_listens(
    vigil_env: VigilEnv, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["login-token"]) == 2
    assert 'is "open"' in capsys.readouterr().err
    assert not (data_dir() / LINK_FILE).exists()
    add_token(tmp_path, FULL_TOKEN, "full")
    base = config_path().read_text()
    for bind, host in (("0.0.0.0", "127.0.0.1"), ("::1", "[::1]")):
        text = f'[server]\nbind = "{bind}"\nloopback_actions = "login"\n\n[[server.tokens]]'
        config_path().write_text(base.replace("[[server.tokens]]", text))
        assert cli.main(["login-token", "--port", "9000"]) == 0
        assert capsys.readouterr().out.startswith(f"http://{host}:9000/login#code=")
    config_path().write_text(config_path().read_text().replace("::1", "192.0.2.1"))
    assert cli.main(["login-token"]) == 2
    assert "192.0.2.1 only" in capsys.readouterr().err


def test_a_link_expires_and_a_new_one_replaces_it(tmp_path: Path) -> None:
    links = LoginLinks(tmp_path / "data")
    now = 1_000_000.0
    assert not links.redeem("", now)  # there is none
    old = links.mint(now)
    new = links.mint(now)
    assert old != new and len(new) >= 43
    assert not links.redeem(old, now)
    assert links.redeem(new, now + LIFETIME - 1)
    late = links.mint(now)
    assert not links.redeem(late, now + LIFETIME)
    assert not links.redeem(late, now)  # used up all the same
    early = links.mint(now)
    assert not links.redeem(early, now - 60)  # the clock went back: it would last too long
    assert [path.name for path in links.path.parent.iterdir()] == []


def test_one_of_many_at_once_gets_in(tmp_path: Path) -> None:
    links = LoginLinks(tmp_path)
    code = links.mint(time.time())
    results: list[bool] = []
    start = threading.Barrier(8)

    def use() -> None:
        start.wait()
        results.append(links.redeem(code, time.time()))

    threads = [threading.Thread(target=use) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False] * 7 + [True]


def test_a_link_file_that_is_not_private_is_not_believed(tmp_path: Path) -> None:
    links = LoginLinks(tmp_path)
    code = links.mint(time.time())
    links.path.chmod(0o644)
    assert not links.redeem(code, time.time())
    links.path.chmod(0o600)
    moved = links.path.rename(tmp_path / "elsewhere")
    links.path.symlink_to(moved)
    assert not links.redeem(code, time.time())
    links.path.unlink()
    links.path.mkdir()
    with pytest.raises(AuthError, match="cannot write"):
        links.mint(time.time())


# The settings.


def test_serve_says_that_a_login_is_needed(
    vigil_env: VigilEnv, served: list[uvicorn.Server], capsys: pytest.CaptureFixture[str]
) -> None:
    configure('\n[server]\nloopback_actions = "login"\n')
    assert cli.main(["serve"]) == 0
    assert "vigil login-token" in capsys.readouterr().err


@pytest.mark.parametrize("server", ["", '\n[server]\nloopback_actions = "open"\n'])
def test_delegation_with_open_loopback_does_not_start(
    vigil_env: VigilEnv,
    served: list[uvicorn.Server],
    capsys: pytest.CaptureFixture[str],
    server: str,
) -> None:
    configure(f"\n[delegate]\nenabled = true\n{server}")
    assert cli.main(["serve"]) == 2
    error = capsys.readouterr().err
    assert 'needs `server.loopback_actions = "login"`' in error and "worker" in error
    assert served == []


def test_delegation_with_a_login_starts(vigil_env: VigilEnv, served: list[uvicorn.Server]) -> None:
    configure('\n[delegate]\nenabled = true\n\n[server]\nloopback_actions = "login"\n')
    assert load_config().delegate.enabled
    assert cli.main(["serve"]) == 0
    assert len(served) == 1


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('[server]\nloopback_actions = "closed"\n', "must be one of open, login"),
        ("[server]\nloopback_actions = true\n", "must be one of open, login"),
        ('[delegate]\nenabled = "yes"\n', "must be true or false"),
        ("[delegate]\nmax_minutes = 5\n", "unknown config key: delegate.max_minutes"),
    ],
)
def test_settings_that_do_not_load(vigil_env: VigilEnv, text: str, problem: str) -> None:
    configure(f"\n{text}")
    with pytest.raises(ConfigError, match=problem):
        load_config()


@pytest.mark.parametrize(
    "text", ['[server]\nloopback_actions = "login"\n', "[delegate]\nenabled = false\n"]
)
def test_a_hub_takes_neither(vigil_env: VigilEnv, text: str) -> None:
    config_path().write_text(f'mode = "hub"\n\n{text}')
    with pytest.raises(ConfigError, match='cannot be used with `mode = "hub"`'):
        load_config()


def test_a_hub_is_as_before(hub_env: HubEnv) -> None:
    app = create_app(load_config())
    assert app.state.vigil_loopback is None
