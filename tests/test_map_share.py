"""What a machine sends its hub for the map (`vigil.touches.share`): the repositories in
`[hub] maps`, and nothing of any other (ADR 0019)."""

import asyncio
import contextlib
import dataclasses
import json
import re
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import FULL, HUB_URL, FakeHub, HubRelay, VigilEnv
from tests.delegation import Desk
from tests.test_fleet_end_to_end import WITHIN, with_hub
from tests.test_hub_maps import NOW, Hub
from tests.test_hub_mode import local
from tests.test_map import git as git  # `seen` uses it
from tests.test_map import seen as seen  # git on PATH, and the fleet on
from tests.test_watcher import wait_for
from vigil.config import ConfigError, FleetConfig, HubClientConfig, load_config
from vigil.fleet.feed import FleetFeed
from vigil.harness import Touch
from vigil.maps import store as map_store
from vigil.maps import wire
from vigil.push import HubPusher
from vigil.touches import repository, share
from vigil.touches.share import MapSender
from vigil.touches.store import open_store, record
from vigil.web.app import create_app

SRC = Path(share.__file__).parents[1]
FILES = {"src/a.py": "a\n" * 100, "src/b.py": "b\n" * 50, ".gitignore": ".env\n"}
MARK = "marked"


class Machine:
    """A machine that sends to a hub's store, with a clock that a test moves."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.store = folder / "touches.db"
        self.now = NOW
        self.time = 1000.0
        self.calls = 0
        (folder / "hub").mkdir()
        self.hub = Hub(folder / "hub")
        self.bodies: list[bytes] = []
        self.answers: list[int | httpx.Response | type[httpx.TransportError]] = []
        """What the hub answers instead, the next one first."""
        self.token = folder / "token"
        self.token.write_text("x" * 40)
        self.token.chmod(0o600)
        self.sender = self.start()

    def start(
        self, *folders: Path, keeps: bool = True, home: str = "/home/placeholder"
    ) -> MapSender:
        """vigil starts with these folders in `hub.maps`."""
        config = HubClientConfig(url=HUB_URL, token_file=self.token)
        self.sender = MapSender(
            folders,
            self.store if keeps else None,
            {"claude-code": "lines"},
            HubPusher(config, "laptop", transport=httpx.MockTransport(self._answer)),
            home=home,
            clock=lambda: self.now,
            monotonic=lambda: self.time,
        )
        return self.sender

    def _answer(self, request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/ingest/laptop/map")
        body = request.read()
        self.bodies.append(body)
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, int):
                return httpx.Response(answer, json={"ok": False})
            if isinstance(answer, httpx.Response):
                return answer
            raise answer("placeholder", request=request)
        self.hub.now = self.now
        try:
            taken = self.hub.maps.take("laptop", wire.parse(body))
        except map_store.NeedsAll:
            return httpx.Response(409, json={"ok": False, "need_all": True})
        return httpx.Response(200, json={"ok": True, "base": taken.base})

    def later(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.time += seconds

    def did(
        self, op: Any, path: Path, lines: tuple[int, int] | None = None, **changes: Any
    ) -> None:
        self.calls += 1
        self.later(1)
        first, last = lines or (None, None)
        touch = Touch(
            ts=self.now,
            harness="claude-code",
            session="s1",
            run="s1",
            call_id=f"c{self.calls}",
            path=str(path),
            op=op,
            first_line=first,
            last_line=last,
            ok=True,
        )
        with contextlib.closing(open_store(self.store)) as conn:
            record(conn, [dataclasses.replace(touch, **changes)], now=self.now)

    def sent(self) -> list[dict[str, Any]]:
        return [json.loads(body) for body in self.bodies]

    def shown(self) -> dict[str, Any]:
        """What the hub draws now."""
        self.hub.now = self.now
        return self.hub.maps.read(cols=120, rows=40, minutes=1440, silent=(), runs=lambda *_: {})

    def files(self) -> list[str]:
        return sorted(file["path"] for file in self.shown()["files"])


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    return Machine(tmp_path)


@pytest.fixture
def repo(desk: Desk, tmp_path: Path) -> Path:
    return desk.repository(tmp_path / "app", FILES)


# What is sent.


def test_the_hub_draws_what_the_machine_does(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py", (3, 9))
    machine.did("edit", repo / "src/b.py", ok=False)
    (repo / "src/b.py").write_text("b\n" * 60)
    assert machine.start(repo).step() > 0
    data = machine.shown()
    assert [(one["name"], one["machine"]) for one in data["repositories"]] == [("app", "laptop")]
    assert {tile["path"] for tile in data["tiles"]} >= {"src/a.py", "src/b.py"}
    files = {file["path"]: file for file in data["files"]}
    assert files["src/a.py"]["ranges"]["read"] == [[3, 9]] and files["src/a.py"]["total"] == 100
    assert files["src/b.py"]["failed"] and files["src/b.py"]["changed"]
    assert machine.sender.status() == {"shared": ["app"], "not_shared": [], "last_error": None}


def test_a_message_says_no_more_than_the_decision_allows(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py", (3, 9))
    machine.start(repo).step()
    (sent,) = machine.sent()
    assert sent["base"] is None and sent["harnesses"] == {"claude-code": "lines"}
    (one,) = sent["repositories"]
    assert one["name"] == "app"
    assert sorted(path for path, _ in one["files"]) == [".gitignore", "src/a.py", "src/b.py"]
    at = machine.now.isoformat()
    assert one["uses"] == [[at, "claude-code", "s1", "c1", "src/a.py", "read", 3, 9, True, 100]]
    assert str(repo).encode() not in machine.bodies[0]
    assert str(repo.parent).encode() not in machine.bodies[0]


def test_nothing_is_said_of_a_repository_that_is_not_listed(
    machine: Machine, desk: Desk, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = desk.repository(tmp_path / f"{MARK}-other", {f"{MARK}.py": "x\n"})
    inside = desk.repository(repo / f"{MARK}-inside", {f"{MARK}.py": "x\n"})
    asked: list[Path] = []
    for name in ("read", "worktrees"):
        real = getattr(repository, name)

        def noted(top: Path, real: Callable[[Path], Any] = real) -> Any:
            asked.append(top)
            return real(top)

        monkeypatch.setattr(repository, name, noted)
    for top in (other, inside, repo):
        machine.did("edit", next(top.rglob("*.py")), (1, 1))
    machine.did("read", other / f"{MARK}.py")
    machine.start(repo).step()
    assert machine.files() == ["src/a.py"] or machine.files() == ["src/b.py"]
    assert not [body for body in machine.bodies if MARK.encode() in body]
    assert MARK not in json.dumps(machine.sender.status())
    assert asked and set(asked) == {repo}  # git was not even run there


def test_a_file_that_git_does_not_list_is_not_mentioned(
    machine: Machine, repo: Path, tmp_path: Path
) -> None:
    (repo / ".env").write_text("placeholder\n")
    for path in (repo / ".env", tmp_path / f"{MARK}.py", repo / f"{MARK}-gone.py", repo / "src"):
        machine.did("read", path)
    machine.did("search", repo / MARK)
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    assert len(machine.sent()[0]["repositories"][0]["uses"]) == 1
    assert b".env" not in machine.bodies[0] and MARK.encode() not in machine.bodies[0]


def test_a_path_that_looks_like_a_credential_is_left_out(machine: Machine, repo: Path) -> None:
    secret = "ghp_" + "a1B2c3D4e5" * 4  # a placeholder with the prefix of a real kind
    (repo / f"{secret}.txt").write_text("x\n")
    machine.did("read", repo / f"{secret}.txt")
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    assert b"ghp_" not in machine.bodies[0] and b"redacted" not in machine.bodies[0]
    assert machine.files() == ["src/a.py"]


def test_a_new_file_is_named_even_when_it_is_not_tracked(machine: Machine, repo: Path) -> None:
    (repo / "new.py").write_text("x\n")
    machine.did("create", repo / "new.py", (1, 1))
    machine.start(repo).step()
    assert machine.files() == ["new.py"]


def test_all_worktrees_of_a_listed_repository_are_one(
    machine: Machine, desk: Desk, repo: Path, tmp_path: Path
) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    tree = tmp_path / "tree"
    desk.git("worktree", "add", "-q", "-b", "fix", str(tree), cwd=repo)
    machine.did("edit", tree / "src/b.py", (1, 2))
    machine.sender.step()
    machine.later(share.LIST_EVERY)
    machine.sender.step()
    assert machine.files() == ["src/a.py", "src/b.py"]


def test_a_folder_that_is_a_link_is_followed(machine: Machine, repo: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(repo)
    machine.did("read", link / "src/a.py")
    machine.did("read", repo / "src/b.py")
    machine.start(link).step()
    assert machine.files() == ["src/a.py", "src/b.py"]


def test_two_folders_of_one_name_get_two_names(
    machine: Machine, desk: Desk, repo: Path, tmp_path: Path
) -> None:
    second = desk.repository(tmp_path / "other" / "app", FILES)
    machine.did("read", repo / "src/a.py")
    machine.did("read", second / "src/b.py")
    machine.start(repo, second).step()
    assert machine.hub.names() == [("laptop", "app"), ("laptop", "app (2)")]


def test_the_home_folder_does_not_tell_the_login_name(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo, home=str(repo)).step()
    assert machine.hub.names() == [("laptop", "~")]


def test_a_use_that_the_hub_refuses_holds_up_no_other(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py", run="a b")
    machine.did("read", repo / "src/b.py")
    machine.start(repo).step()
    assert machine.files() == ["src/b.py"] and machine.sender.status()["last_error"] is None


# When.


def test_nothing_new_is_nothing_sent(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo)
    for _ in range(3):
        assert machine.sender.step() > 0
        machine.later(400)
    assert len(machine.bodies) == 1


def test_only_what_is_new_is_sent(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py", (1, 5))
    machine.start(repo).step()
    machine.did("read", repo / "src/b.py", (1, 5))
    machine.sender.step()
    second = machine.sent()[1]["repositories"][0]
    assert (second["files"], second["changed"]) == (None, None)
    assert [use[4] for use in second["uses"]] == ["src/b.py"]
    assert machine.files() == ["src/a.py", "src/b.py"]


def test_a_running_call_is_sent_and_then_its_result(machine: Machine, repo: Path) -> None:
    machine.did("edit", repo / "src/a.py", ok=None)
    machine.start(repo).step()
    assert machine.shown()["files"][0]["last"]["ok"] is None
    machine.did("edit", repo / "src/a.py", (4, 6), call_id="c1")
    machine.sender.step()
    (file,) = machine.shown()["files"]
    assert (file["last"]["ok"], file["ranges"]["edit"]) == (True, [[4, 6]])


def test_a_repository_is_listed_at_most_once_a_minute(
    machine: Machine, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed: list[Path] = []
    real = repository.read

    def noted(top: Path) -> repository.Repository:
        listed.append(top)
        return real(top)

    monkeypatch.setattr(repository, "read", noted)
    machine.start(repo)
    for _ in range(50):
        machine.did("read", repo / "src/a.py")
        machine.later(1)
        machine.sender.step()
    assert len(listed) == 2  # in 100 seconds
    machine.later(3600)
    machine.sender.step()
    machine.later(3600)
    machine.sender.step()
    assert len(listed) == 3  # for the touches after the second, and then no more


def test_a_file_made_since_the_list_waits_for_the_next(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    (repo / "new.py").write_text("x\n")
    machine.did("create", repo / "new.py", (1, 1))
    wait = machine.sender.step()
    assert 0 < wait <= share.LIST_EVERY and machine.files() == ["src/a.py"]
    machine.later(wait)
    machine.sender.step()
    assert machine.files() == ["new.py", "src/a.py"]


def test_what_does_not_fit_into_one_message_follows(
    machine: Machine, desk: Desk, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = desk.repository(tmp_path / "second", FILES)
    for number in range(7):
        machine.did("read", repo / "src/a.py", (number + 1, number + 1))
    machine.did("read", second / "src/a.py", (1, 1))
    monkeypatch.setattr(wire, "MAX_USES", 3)
    monkeypatch.setattr(share, "_ROOM", 500)
    machine.start(repo, second)
    for _ in range(20):
        if machine.sender.step() > 0:
            break
    assert len(machine.bodies) >= 3 and max(map(len, machine.bodies)) < 1100
    assert len(machine.hub.calls()) == 8
    assert machine.hub.names() == [("laptop", "app"), ("laptop", "second")]


# What is no longer shared.


def test_a_repository_that_leaves_the_list_leaves_the_hub(
    machine: Machine, desk: Desk, repo: Path, tmp_path: Path
) -> None:
    other = desk.repository(tmp_path / f"{MARK}-other", {f"{MARK}.py": "x\n"})
    machine.did("read", other / f"{MARK}.py")
    machine.did("read", repo / "src/a.py")
    machine.start(repo, other).step()
    assert machine.hub.holds(MARK)
    machine.start(repo).step()
    assert machine.hub.names() == [("laptop", "app")] and not machine.hub.holds(MARK)


@pytest.mark.parametrize("how", ["nothing listed", "touches off"])
def test_with_nothing_to_share_the_hub_is_told_once(machine: Machine, repo: Path, how: str) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    if how == "nothing listed":
        machine.start()
    else:
        machine.start(repo, keeps=False)
    machine.bodies.clear()
    for _ in range(3):
        machine.sender.step()
        machine.later(400)
    (sent,) = machine.sent()
    assert (sent["base"], sent["repositories"]) == (None, [])
    assert machine.hub.names() == [] and not machine.hub.holds("src/a.py")


# When something is wrong.


def test_a_hub_that_lost_its_store_gets_everything_again(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    for path in machine.hub.path.parent.glob("maps.db*"):
        path.unlink()
    machine.did("read", repo / "src/b.py")
    assert machine.sender.step() == 0  # at once
    assert machine.sender.step() > 0
    assert machine.files() == ["src/a.py", "src/b.py"]
    assert machine.sender.status()["last_error"] is None


def test_after_a_day_of_rest_the_hub_gets_the_files_again(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    machine.later(25 * 3600)
    machine.hub.now = machine.now
    machine.hub.maps.expire()
    assert not machine.hub.holds("src/a.py")
    machine.did("read", repo / "src/b.py")
    for _ in range(3):
        machine.sender.step()
    assert machine.files() == ["src/b.py"]
    assert {tile["path"] for tile in machine.shown()["tiles"]} >= {"src/a.py", "src/b.py"}


def test_an_older_hub_is_asked_seldom(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.answers = [404]
    machine.start(repo).step()
    assert machine.sender.retry_in == share.BACKOFF_MAX
    assert machine.sender.status()["not_shared"] == [{"name": "app", "reason": share.OLD_HUB}]
    machine.sender.step()
    assert machine.sender.retry_in == 0 and machine.files() == ["src/a.py"]


def test_an_older_hub_has_nothing_to_delete(machine: Machine) -> None:
    machine.answers = [404]
    machine.start()
    machine.sender.step()
    machine.sender.step()
    assert len(machine.bodies) == 1 and machine.sender.retry_in == 0


@pytest.mark.parametrize("answer", [403, 422, 500, 507, 409, httpx.ConnectError])
def test_a_failure_is_tried_again_ever_later(machine: Machine, repo: Path, answer: Any) -> None:
    machine.did("read", repo / "src/a.py")
    machine.answers = [answer] * 3
    machine.start(repo)
    waits = [machine.sender.step() for _ in range(3)]
    assert waits == [5, 10, 20] and machine.sender.status()["last_error"]
    machine.sender.step()
    assert machine.sender.retry_in == 0 and machine.files() == ["src/a.py"]


def test_a_failure_is_logged_once_and_only_with_something_to_share(
    machine: Machine, repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    machine.did("read", repo / "src/a.py")
    for folders, lines in (((), 0), ((repo,), 1)):
        machine.answers = [403] * 3
        machine.start(*folders)
        for _ in range(3):
            machine.sender.step()
        assert caplog.text.count("the hub refused") == lines


def test_an_answer_that_was_lost_does_no_harm(machine: Machine, repo: Path) -> None:
    machine.did("read", repo / "src/a.py")
    machine.start(repo).step()
    machine.did("read", repo / "src/b.py")
    machine.answers = [httpx.ReadTimeout]
    machine.sender.step()
    machine.sender.step()
    assert machine.files() == ["src/a.py", "src/b.py"] and len(machine.hub.calls()) == 2


def test_an_error_names_no_path(
    machine: Machine, repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_: Any) -> Any:
        raise OSError(f"/srv/{MARK}")

    machine.did("read", repo / "src/a.py")
    monkeypatch.setattr(share, "stored", broken)
    machine.start(repo).step()
    assert "OSError" in machine.sender.status()["last_error"]
    assert MARK not in caplog.text + json.dumps(machine.sender.status())


@pytest.mark.parametrize("what", ["loose", "missing", "below", "twice"])
def test_a_folder_that_is_wrong_is_named_and_holds_up_no_other(
    machine: Machine, repo: Path, tmp_path: Path, what: str
) -> None:
    (tmp_path / "loose").mkdir()
    link = tmp_path / "twice"
    link.symlink_to(repo)
    folder = {"below": repo / "src"}.get(what, tmp_path / what)
    machine.did("read", repo / "src/a.py")
    machine.start(repo, folder).step()
    status = machine.sender.status()
    reason = "it is the same repository as app" if what == "twice" else share.NO_REPOSITORY
    assert status["shared"] == ["app"]
    assert status["not_shared"] == [{"name": folder.name, "reason": reason}]


def test_a_repository_that_is_too_large_says_so(
    machine: Machine, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine.did("read", repo / "src/a.py")
    monkeypatch.setattr(wire, "MAX_FILES", 2)
    machine.start(repo).step()
    (one,) = machine.sender.status()["not_shared"]
    assert one["reason"] == "it has 3 files, and at most 2 are sent"
    assert machine.sent()[0]["repositories"] == []


def test_a_repository_nobody_used_is_no_error(machine: Machine, repo: Path) -> None:
    machine.start(repo).step()
    assert machine.sender.status()["not_shared"] == [{"name": "app", "reason": share.NOT_USED}]


# In the service.


def test_one_module_reads_touches_and_sends() -> None:
    both = set()
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        if re.search(r"from vigil\.touches|import vigil\.touches", text) and re.search(
            r"from vigil\.push|import vigil\.push|from vigil\.fleet\.outbox|httpx", text
        ):
            both.add(path.relative_to(SRC).as_posix())
    # The app starts both, and `vigil.web` names the types.
    assert both == {"touches/share.py", "web/app.py", "web/__init__.py"}


@pytest.fixture
def machine_and_hub(
    repo: Path, git: str, hub_app: FastAPI, seen: Path, tmp_path: Path
) -> Iterator[tuple[FastAPI, HubRelay]]:
    relay = HubRelay(hub_app)
    config = with_hub(load_config(), tmp_path)
    assert config.hub is not None
    config = dataclasses.replace(config, hub=dataclasses.replace(config.hub, maps=(seen,)))
    yield create_app(config, hub_transport=relay), relay
    relay.close_hub()


def test_from_a_tool_call_to_the_hubs_map(
    machine_and_hub: tuple[FastAPI, HubRelay], hub_client_for: Callable[..., TestClient]
) -> None:
    app, _ = machine_and_hub
    browser = hub_client_for(FULL)

    def files() -> list[str]:
        data = browser.get("/api/v1/map?cols=120&rows=40").json()
        return [file["path"] for file in data["files"]]

    with local(app) as client:
        assert wait_for(lambda: files() == ["src/a.py"], WITHIN)
        assert wait_for(lambda: client.get("/api/v1/health").json()["hub"]["maps"]["shared"], 5)
        assert client.get("/api/v1/health").json()["hub"]["maps"] == {
            "shared": ["app"],
            "not_shared": [],
            "last_error": None,
        }


def test_with_nothing_listed_health_says_nothing_of_maps(
    vigil_env_with_fleet: VigilEnv, tmp_path: Path
) -> None:
    hub = FakeHub()
    with local(create_app(with_hub(load_config(), tmp_path), hub_transport=hub)) as client:
        assert client.get("/api/v1/health").json()["hub"]["maps"] is None
        assert wait_for(lambda: ("POST", "/ingest/desk/map") in hub.sent(), WITHIN)
    (sent,) = [one.content for one in hub.requests if one.url.path.endswith("/map")]
    assert json.loads(sent)["repositories"] == []


def test_the_task_waits_between_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    class Steps:
        retry_in = 0.0
        times: list[float] = []

        def step(self) -> float:
            self.times.append(asyncio.new_event_loop().time())
            return 60.0

    monkeypatch.setattr(share, "SEND_EVERY", 0.2)

    async def busy() -> None:
        feed, steps = FleetFeed(), Steps()
        task = asyncio.create_task(share.run(steps, feed))  # type: ignore[arg-type]
        for number in range(1, 60):
            feed.publish(number)
            await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(busy())
    assert 2 <= len(Steps.times) <= 5


# The setting.


def hub_table(maps: str) -> str:
    return (
        'machine = "desk"\n[hub]\nurl = "https://hub.example.com"\n'
        f'token_file = "/srv/placeholder/token"\nmaps = {maps}\n'
    )


def test_the_default_is_none(vigil_env: VigilEnv) -> None:
    assert HubClientConfig(url="https://hub.example.com").maps == ()
    assert FleetConfig().enabled is False


@pytest.mark.parametrize(
    "maps",
    ['"~/src/app"', "[1]", '["src/app"]', '["~/src/*"]', '["~/src/a", "~/src/a/"]', '[""]']
    + [str([f"/srv/placeholder/{number}" for number in range(21)])],
)
def test_a_setting_that_is_wrong_is_refused(tmp_path: Path, maps: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(hub_table(maps))
    with pytest.raises(ConfigError, match=r"hub\.maps"):
        load_config(path)


def test_the_setting_lists_folders(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(hub_table('["~/src/app", "/srv/placeholder/lib/"]'))
    hub = load_config(path).hub
    assert hub is not None
    assert hub.maps == (Path.home() / "src/app", Path("/srv/placeholder/lib"))
