"""The map (`vigil.touches.view`, `vigil.web.maps`): one repository, and what agents did in it."""

import contextlib
import dataclasses
import os
import re
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    FakeBin,
    VigilEnv,
    make_event,
    state_event,
)
from tests.delegation import Desk
from tests.test_hub_mode import local
from vigil.config import FleetConfig, load_config
from vigil.fleet.store import append, runs_named
from vigil.fleet.store import open_store as open_fleet
from vigil.harness import Touch
from vigil.maps import draw
from vigil.paths import fleet_path, touches_path
from vigil.touches import repository, view
from vigil.touches.store import open_store, record
from vigil.web.app import create_app
from vigil.web.auth import Grant
from vigil.web.fleet import LIVE_CSP
from vigil.web.security import authorize

ClientFor = Callable[..., TestClient]
NOW = datetime(2026, 1, 31, 12, tzinfo=UTC)
FILES = {"src/a.py": "a\n" * 100, "src/b.py": "b\n" * 50, "docs/c.md": "c\n" * 10}


@pytest.fixture
def repo(desk: Desk, tmp_path: Path) -> Path:
    return desk.repository(tmp_path / "placeholder", FILES)


class Agents:
    """What agents did, put into a store that a map is made from."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "touches.db"
        self.now = NOW
        self.calls = 0
        self.maps = view.Maps(self.path, {"claude-code": "lines"}, clock=lambda: self.now)

    def did(
        self, op: Any, path: Path, lines: tuple[int, int] | None = None, **changes: Any
    ) -> None:
        self.calls += 1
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
        with contextlib.closing(open_store(self.path)) as conn:
            record(conn, [dataclasses.replace(touch, **changes)], now=self.now)

    def later(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def map(self, **asked: Any) -> dict[str, Any]:
        given: dict[str, Any] = {"cols": 120, "rows": 40, "minutes": 180} | asked
        return self.maps.read(runs=given.pop("runs", lambda _: {}), **given)

    def file(self, path: str, **asked: Any) -> dict[str, Any]:
        (found,) = [one for one in self.map(**asked)["files"] if one["path"] == path]
        return dict(found)


@pytest.fixture
def agents(tmp_path: Path) -> Agents:
    return Agents(tmp_path)


# Which repository.


def test_with_nothing_touched_there_is_nothing_to_show(agents: Agents) -> None:
    data = agents.map()
    assert (data["repositories"], data["repo"], data["tiles"], data["files"]) == ([], None, [], [])
    assert data["elsewhere"] == 0
    assert not agents.path.exists()


def test_the_repository_used_last_comes_first(
    agents: Agents, desk: Desk, repo: Path, tmp_path: Path
) -> None:
    other = desk.repository(tmp_path / "second", {"x.py": "x\n"})
    agents.did("read", other / "x.py")
    agents.later(60)
    agents.did("read", repo / "src/a.py")
    data = agents.map()
    assert [one["name"] for one in data["repositories"]] == ["placeholder", "second"]
    assert data["repo"] == data["repositories"][0]["id"]
    second = agents.map(repo=data["repositories"][1]["id"])
    assert [one["path"] for one in second["files"]] == ["x.py"]
    assert agents.map(repo="0" * 12)["repo"] == data["repo"]  # one that is no longer known


def test_repositories_of_one_name_are_told_apart(
    agents: Agents, desk: Desk, tmp_path: Path
) -> None:
    for folder in ("one", "two"):
        top = desk.repository(tmp_path / folder / "app", {"x.py": "x\n"})
        agents.did("read", top / "x.py")
        agents.later(1)
    assert [one["name"] for one in agents.map()["repositories"]] == ["two/app", "one/app"]


def test_the_window_limits_the_files_and_not_the_list(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "src/a.py")
    agents.later(3600)
    assert agents.map(minutes=30)["files"] == []
    assert len(agents.map(minutes=30)["repositories"]) == 1
    assert len(agents.map(minutes=90)["files"]) == 1


def test_a_file_in_no_repository_is_left_out(agents: Agents, tmp_path: Path) -> None:
    agents.did("read", tmp_path / "loose.py")
    assert agents.map()["repositories"] == []


def test_files_in_no_repository_are_counted(agents: Agents, repo: Path, tmp_path: Path) -> None:
    """So that a page with no map can say why: nothing was used, or nothing in a repository."""
    for name in ("one.py", "two.py", "two.py"):
        agents.did("read", tmp_path / name)
        agents.later(1)
    agents.did("read", tmp_path / "missing.py", ok=False)
    data = agents.map()
    assert (data["repo"], data["elsewhere"]) == (None, 2)
    agents.did("read", repo / "src/a.py")
    assert agents.map()["elsewhere"] == 2


# Which files, and which lines.


def test_every_file_has_a_tile_and_the_lines_of_each_operation(agents: Agents, repo: Path) -> None:
    path = repo / "src/a.py"
    agents.did("read", path, (1, 10))
    agents.did("read", path, (11, 20))
    agents.did("read", path, (40, 50))
    agents.did("search", path, (70, 70))
    agents.did("edit", path, (15, 18))
    data = agents.map()
    assert {tile["path"] for tile in data["tiles"]} == set(FILES)
    (found,) = data["files"]
    assert data["tiles"][found["tile"]]["path"] == found["path"] == "src/a.py"
    assert found["total"] == 100
    assert found["ranges"] == {
        "search": [[70, 70]],
        "read": [[1, 20], [40, 50]],
        "edit": [[15, 18]],
    }
    assert found["whole"] == []
    assert (found["last"]["op"], found["last"]["lines"]) == ("edit", [15, 18])


def test_unknown_lines_are_said_to_be_unknown(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "src/a.py")
    found = agents.file("src/a.py")
    assert found["whole"] == ["read"] and found["ranges"]["read"] == []


def test_a_new_file_counts_as_an_edit_and_as_changed(agents: Agents, repo: Path) -> None:
    (repo / "new.py").write_text("n\n" * 3)
    agents.did("create", repo / "new.py", (1, 3))
    data = agents.map()
    (found,) = data["files"]
    assert found["ranges"]["edit"] == [[1, 3]] and found["last"]["op"] == "create"
    assert found["changed"] is True and found["tile"] in data["changed"]


def test_a_changed_file_is_marked_though_nobody_touched_it(agents: Agents, repo: Path) -> None:
    (repo / "src/b.py").write_text("other\n")
    agents.did("read", repo / "src/a.py")
    data = agents.map()
    assert [data["tiles"][number]["path"] for number in data["changed"]] == ["src/b.py"]


def test_a_deleted_file_is_told_and_has_no_tile(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "src/a.py", (1, 5))
    (repo / "src/a.py").unlink()
    agents.did("delete", repo / "src/a.py")
    found = agents.file("src/a.py")
    assert found["tile"] is None and found["last"]["op"] == "delete"
    assert found["ranges"]["read"] == []


def test_an_ignored_file_is_told_and_has_no_tile(agents: Agents, desk: Desk, repo: Path) -> None:
    desk.commit(repo, {".gitignore": "*.log\n"})
    (repo / "x.log").write_text("x\n")
    agents.did("read", repo / "x.log", (1, 1))
    assert agents.file("x.log")["tile"] is None


def test_a_search_of_a_folder_is_no_file(agents: Agents, repo: Path) -> None:
    agents.did("search", repo / "src")
    agents.did("search", repo / "src/a.py")
    assert [one["path"] for one in agents.map()["files"]] == ["src/a.py"]


def test_a_failed_edit_is_marked_until_one_succeeds(agents: Agents, repo: Path) -> None:
    path = repo / "src/a.py"
    agents.did("edit", path, ok=False)
    found = agents.file("src/a.py")
    assert found["failed"] is True and found["whole"] == [] and found["last"]["ok"] is False
    agents.later(1)
    agents.did("edit", path, (1, 2))
    assert agents.file("src/a.py")["failed"] is False


def test_a_failed_read_says_nothing(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "src/a.py", ok=False)
    assert agents.map()["files"] == []


def test_the_lines_of_a_file_are_counted_and_nothing_else_is_opened(
    agents: Agents, repo: Path, tmp_path: Path
) -> None:
    (repo / "open.txt").write_text("one\ntwo")
    (tmp_path / "outside").write_text("x\n" * 9)
    (repo / "link").symlink_to(tmp_path / "outside")
    (repo / "large").write_bytes(b"\n" * (view.MAX_COUNTED + 1))
    totals = {}
    for name in ("open.txt", "link", "large"):
        agents.did("read", repo / name, (1, 1))
        totals[name] = agents.file(name)["total"]
    assert totals == {"open.txt": 2, "link": None, "large": None}


def test_a_folder_that_is_a_file_in_another_worktree_has_no_lines(
    agents: Agents, desk: Desk, repo: Path, tmp_path: Path
) -> None:
    tree = tmp_path / "tree"
    desk.git("worktree", "add", "-q", "-b", "fix", str(tree), cwd=repo)
    (tree / "notes").write_text("x\n")
    (repo / "notes").mkdir()
    agents.did("search", repo / "notes")
    agents.did("read", tree / "src/a.py")
    opened = len(os.listdir("/proc/self/fd"))
    files = {file["path"]: file for file in agents.map()["files"]}
    assert files["notes"]["total"] is None
    assert files["src/a.py"]["total"] == 100
    assert len(os.listdir("/proc/self/fd")) == opened


def test_lines_past_the_end_do_not_leave_the_tile(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "docs/c.md", (5, 40))  # the file was longer then
    assert agents.file("docs/c.md")["total"] == 40


# Who.


def test_two_worktrees_light_the_same_file(
    agents: Agents, desk: Desk, repo: Path, tmp_path: Path
) -> None:
    other = tmp_path / "tree"
    desk.git("worktree", "add", "-q", "-b", "b1", str(other), cwd=repo)
    (other / "only-here.py").write_text("x\n")
    agents.did("read", repo / "src/a.py", (1, 5))
    agents.did("edit", other / "src/a.py", (8, 9), run="r2", session="s2")
    data = agents.map()
    assert [one["name"] for one in data["repositories"]] == ["placeholder"]
    (found,) = data["files"]
    assert found["agents"] == 2
    assert found["ranges"]["read"] == [[1, 5]] and found["ranges"]["edit"] == [[8, 9]]
    # What is new in a worktree that an agent works in is on the map too.
    assert "only-here.py" in {tile["path"] for tile in data["tiles"]}


@pytest.mark.parametrize("folder", [".claude/worktrees/one", ".worktrees/one"])
def test_a_worktree_that_is_gone_still_lights_the_file(
    agents: Agents, desk: Desk, repo: Path, folder: str
) -> None:
    gone = repo / folder
    desk.git("worktree", "add", "-q", "-b", "b1", str(gone), cwd=repo)
    agents.did("edit", gone / "src/a.py", (8, 9))
    desk.git("worktree", "remove", str(gone), cwd=repo)
    found = agents.file("src/a.py")
    assert found["tile"] is not None
    assert (found["total"], found["ranges"]["edit"]) == (100, [[8, 9]])


def test_a_search_is_not_counted_as_an_agent_in_the_file(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "src/a.py", (1, 5))
    agents.did("search", repo / "src/a.py", (1, 1), run="r2")
    assert agents.file("src/a.py")["agents"] == 1


def rows(folder: Path, *events: Any) -> Callable[[list[str]], Any]:
    with contextlib.closing(open_fleet(folder / "fleet.db")) as conn:
        append(conn, list(events))

    def named(runs: list[str]) -> Any:
        with contextlib.closing(open_fleet(folder / "fleet.db")) as conn:
            return runs_named(conn, "desk", runs)

    return named


def test_the_agents_are_named_and_say_where_they_are(
    agents: Agents, repo: Path, tmp_path: Path
) -> None:
    child = make_event(name="agent.started", at=NOW, run="a1", parent_run="s1")
    named = rows(tmp_path, state_event("s1", NOW, "running"), child)
    agents.did("read", repo / "src/a.py", (1, 5))
    agents.later(1)
    agents.did("read", repo / "src/b.py", (3, 4), run="a1")
    agents.later(1)
    main, sub = agents.map(runs=named)["runs"]
    assert (main["run"], main["parent"], main["ended"]) == ("s1", None, False)
    assert (sub["run"], sub["parent"]) == ("a1", "s1")
    assert (sub["last"]["path"], sub["last"]["lines"]) == ("src/b.py", [3, 4])
    assert main["harness"] == "claude-code"


def test_a_call_that_runs_is_shown_only_while_its_run_does(
    agents: Agents, repo: Path, tmp_path: Path
) -> None:
    agents.did("edit", repo / "src/a.py", ok=None)
    working = rows(tmp_path, state_event("s1", NOW, "running"))
    found = agents.file("src/a.py", runs=working)
    assert found["last"]["ok"] is None and found["whole"] == ["edit"]
    stopped = rows(tmp_path, state_event("s1", NOW + timedelta(seconds=1), "idle"))
    assert agents.map(runs=stopped)["files"] == []
    # One that was idle before the call has gone on since.
    earlier = {**working(["s1"])}
    earlier["s1"] = dataclasses.replace(earlier["s1"], state="idle", state_at=NOW)
    assert len(agents.map(runs=lambda _: earlier)["files"]) == 1
    # With nothing known of the run, only for a while.
    assert len(agents.map()["files"]) == 1
    agents.later(draw.STUCK.total_seconds() + 1)
    assert agents.map()["files"] == []


# What is sent, and how often git is asked.


def test_the_tiles_are_sent_once(agents: Agents, repo: Path) -> None:
    agents.did("read", repo / "src/a.py", (1, 5))
    first = agents.map()
    again = agents.map(have=first["layout"])
    assert again["layout"] == first["layout"]
    assert again["tiles"] is None and again["headers"] is None
    assert again["files"] == first["files"]
    assert agents.map(have=first["layout"], cols=60)["tiles"]


def test_git_is_not_asked_at_every_look(
    agents: Agents, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []
    real = repository.read

    def read(top: Path) -> repository.Repository:
        asked.append(top)
        return real(top)

    monkeypatch.setattr(repository, "read", read)
    agents.did("read", repo / "src/a.py", (1, 5))
    for _ in range(3):
        agents.map()
    assert asked == [repo]


def test_a_repository_that_git_cannot_list_is_said(agents: Agents, tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    (broken / ".git").mkdir(parents=True)
    (broken / "a.py").write_text("x\n")
    agents.did("read", broken / "a.py", (1, 1))
    data = agents.map()
    assert data["listed"] is False and data["tiles"] == []
    assert [one["path"] for one in data["files"]] == ["a.py"]


# The routes.


@pytest.fixture
def git() -> str:
    """The real one, looked for before `vigil_env` hides it."""
    found = shutil.which("git")
    assert found is not None
    return found


@pytest.fixture
def seen(repo: Path, git: str, vigil_env_with_fleet: VigilEnv, fake_bin: FakeBin) -> Path:
    """The service's own store holds a read of `src/a.py`."""
    (fake_bin.directory / "git").symlink_to(git)
    now = datetime.now(UTC)
    touch = Touch(now, "claude-code", "s1", "s1", "c1", str(repo / "src/a.py"), "read", 1, 5, True)
    with contextlib.closing(open_store(touches_path())) as conn:
        record(conn, [touch], now=now)
    return repo


def test_the_api_answers_with_the_map(seen: Path) -> None:
    app = create_app(load_config(), start_watcher=False)
    with local(app) as client:
        data = client.get("/api/v1/map?cols=120&rows=40").json()
        assert [one["path"] for one in data["files"]] == ["src/a.py"]
        assert data["harnesses"] == {"claude-code": "lines", "antigravity": "paths"}
        # The collector may have stored something of its own by now.
        assert 0 <= data["cursor"] <= client.get("/api/v1/fleet/cursor").json()["cursor"]
        datetime.fromisoformat(data["now"])
        assert fleet_path().is_file()


@pytest.mark.parametrize(
    "query",
    [
        "",
        "cols=0&rows=40",
        "cols=120&rows=9999",
        "cols=9&rows=9&minutes=0",
        "cols=9&rows=9&repo=..",
    ],
)
def test_what_is_asked_is_bounded(seen: Path, query: str) -> None:
    with local(create_app(load_config(), start_watcher=False)) as client:
        assert client.get(f"/api/v1/map?{query}").status_code == 422


@pytest.mark.parametrize(
    "fleet", [FleetConfig(enabled=True, touches=False), FleetConfig(enabled=False)]
)
def test_with_touches_off_the_api_says_so_and_the_page_answers(
    vigil_env: VigilEnv, fleet: FleetConfig
) -> None:
    config = dataclasses.replace(load_config(), fleet=fleet)
    with local(create_app(config, start_watcher=False)) as client:
        assert client.get("/api/v1/map?cols=120&rows=40").status_code == 404
        assert client.get("/map").status_code == 200


def test_every_page_of_a_machine_links_to_the_map(web_client: TestClient) -> None:
    for page in ("/", "/live"):
        assert web_client.get(page).text.count('<a href="/map">Map</a>') == 1


def test_a_read_token_gets_no_paths() -> None:
    """`read` is what another program or machine is given; the page's own scopes see the map."""
    refused = authorize(Grant("read"), "GET", "/api/v1/map")
    assert refused is not None and refused.status == 403
    assert authorize(Grant("observe"), "GET", "/api/v1/map") is None
    assert authorize(Grant("full"), "GET", "/api/v1/map") is None


# The page.


def test_the_page_is_strict_and_self_contained(web_client: TestClient) -> None:
    page = web_client.get("/map")
    assert page.headers["content-security-policy"] == LIVE_CSP
    assert "data-hub" not in page.text
    assert "<script>" not in page.text and "style" not in page.text.replace("stylesheet", "")
    assert not re.search(r"\son\w+=", page.text)
    linked = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
    assert linked == [
        "/static/vigil.css",
        "/static/fleet/live.css",
        "/static/fleet/map.css",
        "/static/fleet/map.js",
    ]
