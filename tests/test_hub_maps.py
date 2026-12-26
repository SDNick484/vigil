"""Map data on a hub (`vigil.maps.wire`, `vigil.maps.store`, `POST /ingest/{name}/map`)."""

import contextlib
import json
import sqlite3
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import FULL, PUSH_DESK, PUSH_LAPTOP, READ, HubEnv, state_event
from tests.test_hub_mode import local
from tests.test_watcher import wait_for
from vigil.config import load_config
from vigil.fleet.events import to_wire
from vigil.maps import store, wire
from vigil.maps.store import HubMaps
from vigil.web.app import create_app
from vigil.web.fleet import LIVE_CSP

ClientFor = Callable[..., TestClient]
NOW = datetime(2026, 1, 31, 12, tzinfo=UTC)
LISTING = "a" * 64
MARK = "marked-path"


def use(path: str = "src/a.py", call: str = "c1", **changes: Any) -> list[Any]:
    given: dict[str, Any] = {
        "at": NOW.isoformat(),
        "harness": "claude-code",
        "run": "s1",
        "call": call,
        "path": path,
        "op": "read",
        "first": 3,
        "last": 9,
        "ok": True,
        "total": 100,
    }
    return list((given | changes).values())


def repository(name: Any = "app", **changes: Any) -> dict[str, Any]:
    files = [["src/a.py", 900], ["src/b.py", 40]]
    return {
        "name": name,
        "listing": LISTING,
        "files": files,
        "changed": ["src/b.py"],
        "uses": [use()],
    } | changes


def message(*repositories: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {
        "format": 1,
        "base": None,
        "harnesses": {"claude-code": "lines"},
        "repositories": list(repositories),
    } | changes


class Hub:
    """The hub's store, with a clock that a test moves."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "maps.db"
        self.now = NOW
        self.maps = HubMaps(self.path, ("laptop", "desk"), clock=lambda: self.now)

    def take(self, sent: dict[str, Any], machine: str = "laptop") -> str:
        return self.maps.take(machine, wire.parse(json.dumps(sent).encode())).base

    def rows(self, query: str) -> list[tuple[Any, ...]]:
        with contextlib.closing(sqlite3.connect(self.path)) as conn:
            return [tuple(row) for row in conn.execute(query)]

    def names(self) -> list[tuple[Any, ...]]:
        return self.rows("SELECT machine, name FROM repositories ORDER BY machine, name")

    def calls(self) -> list[tuple[Any, ...]]:
        return self.rows("SELECT call_id, path, ok FROM uses ORDER BY call_id, path")

    def holds(self, text: str) -> bool:
        """Whether `text` is anywhere in the store's files."""
        files = self.path.parent.glob("maps.db*")
        return any(text.encode() in path.read_bytes() for path in files)


@pytest.fixture
def hub(tmp_path: Path) -> Hub:
    return Hub(tmp_path)


# What is kept.


def test_a_first_message_is_stored(hub: Hub) -> None:
    base = hub.take(message(repository()))
    assert len(base) == 16
    assert hub.names() == [("laptop", "app")]
    assert hub.calls() == [("c1", "src/a.py", 1)]


def test_the_store_is_the_owners_alone(hub: Hub) -> None:
    hub.take(message(repository()))
    assert stat.S_IMODE(hub.path.stat().st_mode) == 0o600


def test_a_later_message_adds_to_it(hub: Hub) -> None:
    base = hub.take(message(repository()))
    more = repository(files=None, changed=None, uses=[use(call="c2")])
    assert hub.take(message(more, base=base)) == base
    assert [call for call, *_ in hub.calls()] == ["c1", "c2"]
    assert hub.rows("SELECT changed FROM repositories") == [('["src/b.py"]',)]


def test_a_repeated_use_is_kept_once(hub: Hub) -> None:
    base = hub.take(message(repository()))
    hub.take(message(repository(files=None), base=base))
    assert len(hub.calls()) == 1


def test_a_running_call_is_replaced_by_its_result(hub: Hub) -> None:
    running = use(ok=None, first=None, last=None, total=None)
    base = hub.take(message(repository(uses=[running])))
    assert hub.calls() == [("c1", "src/a.py", None)]
    hub.take(message(repository(files=None), base=base))
    assert hub.calls() == [("c1", "src/a.py", 1)]
    # and it does not come back when the message with it arrives again
    hub.take(message(repository(files=None, uses=[running]), base=base))
    assert hub.calls() == [("c1", "src/a.py", 1)]


def test_a_repository_that_is_not_named_is_deleted(hub: Hub) -> None:
    marked = repository("other", files=[[MARK, 1]], changed=[], uses=[use(MARK)])
    base = hub.take(message(repository(), marked))
    assert hub.holds(MARK)
    hub.take(message(repository(files=None, uses=[]), base=base))
    assert hub.names() == [("laptop", "app")]
    assert not hub.holds(MARK)


def test_a_file_that_is_no_longer_listed_takes_its_uses_along(hub: Hub) -> None:
    base = hub.take(message(repository(files=[["src/a.py", 1], [MARK, 1]], uses=[use(MARK)])))
    hub.take(message(repository(listing="b" * 64, uses=[]), base=base))
    assert hub.calls() == []
    assert not hub.holds(MARK)


def test_a_use_of_a_file_that_is_not_listed_is_not_kept(hub: Hub) -> None:
    hub.take(message(repository(uses=[use(), use(MARK, "c2")])))
    assert hub.calls() == [("c1", "src/a.py", 1)]
    assert not hub.holds(MARK)


def test_a_message_without_a_base_begins_again(hub: Hub) -> None:
    first = hub.take(message(repository(), repository("other")))
    second = hub.take(message(repository(uses=[])))
    assert first != second
    assert hub.names() == [("laptop", "app")] and hub.calls() == []


def test_each_machine_has_its_own(hub: Hub) -> None:
    hub.take(message(repository()))
    hub.take(message(repository()), "desk")
    assert hub.names() == [("desk", "app"), ("laptop", "app")]
    hub.take(message())
    assert hub.names() == [("desk", "app")]


def test_nothing_is_made_for_a_machine_that_lists_nothing(hub: Hub) -> None:
    hub.take(message())
    assert not hub.path.exists()


@pytest.mark.parametrize("lost", ["file", "base", "listing", "repository"])
def test_what_does_not_fit_is_asked_for_again(hub: Hub, lost: str) -> None:
    base = hub.take(message(repository()))
    sent = repository(files=None)
    if lost == "file":
        hub.path.unlink()
    elif lost == "base":
        base = "0" * 16
    elif lost == "listing":
        sent["listing"] = "b" * 64
    else:
        sent["name"] = "new"
    with pytest.raises(store.NeedsAll):
        hub.take(message(sent, base=base))
    if lost != "file":
        assert hub.names() == [("laptop", "app")]  # as it was


# How long.


def test_a_day_later_nothing_is_left(hub: Hub) -> None:
    hub.take(message(repository(files=[[MARK, 1]], changed=[], uses=[use(MARK)])))
    hub.now += timedelta(hours=23)
    hub.maps.expire()
    assert hub.calls()
    hub.now += timedelta(hours=2)
    hub.maps.expire()
    assert hub.names() == [] and hub.calls() == []
    assert not hub.holds(MARK)


def test_an_old_use_goes_while_its_repository_stays(hub: Hub) -> None:
    base = hub.take(message(repository()))
    hub.now += timedelta(hours=20)
    later = use(call="c2", at=hub.now.isoformat())
    hub.take(message(repository(files=None, uses=[later]), base=base))
    hub.now += timedelta(hours=5)
    hub.maps.expire()
    assert [call for call, *_ in hub.calls()] == ["c2"]
    assert hub.names() == [("laptop", "app")]


def test_a_machines_clock_that_is_ahead_keeps_nothing_longer(hub: Hub) -> None:
    ahead = (NOW + timedelta(days=30)).isoformat()
    base = hub.take(message(repository(uses=[use(at=ahead)])))
    assert hub.rows("SELECT ts FROM uses")[0][0].startswith("2026-01-31T12:00")
    hub.now += timedelta(hours=12)
    hub.take(message(repository(files=None, uses=[]), base=base))
    hub.now += timedelta(hours=13)
    hub.maps.expire()
    assert hub.calls() == []


def test_a_use_that_is_already_too_old_is_not_kept(hub: Hub) -> None:
    old = (NOW - timedelta(hours=25)).isoformat()
    hub.take(message(repository(uses=[use(at=old)])))
    assert hub.calls() == []


def test_a_machine_that_leaves_the_config_leaves_the_store(hub: Hub) -> None:
    hub.take(message(repository(files=[[MARK, 1]], changed=[], uses=[])), "desk")
    hub.take(message(repository()))
    HubMaps(hub.path, ("laptop",), clock=lambda: NOW).expire()
    assert hub.names() == [("laptop", "app")]
    assert not hub.holds(MARK)


def test_expiry_makes_no_store(hub: Hub) -> None:
    hub.maps.expire()
    assert not hub.path.exists()


# How much.


def test_the_oldest_uses_go_when_there_are_too_many(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MAX_STORED_USES", 2)
    uses = [use(call=f"c{n}", at=(NOW - timedelta(minutes=9 - n)).isoformat()) for n in range(4)]
    hub.take(message(repository(uses=uses)))
    assert [call for call, *_ in hub.calls()] == ["c2", "c3"]


def test_lists_that_are_too_large_together_are_refused(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = hub.take(message(repository()))
    monkeypatch.setattr(store, "MAX_STORED_BYTES", 70)
    with pytest.raises(store.Full):
        hub.take(message(repository(files=None), repository("second"), base=base))
    assert hub.names() == [("laptop", "app")]


# What is refused. The store never sees it.

BAD_PATHS = [
    "",
    "/etc/passwd",
    "../up",
    "a/../b",
    "a/./b",
    "a//b",
    "a/",
    "a\nb",
    "a\x00b",
    "a\x7fb",
    "a\u2028b",
    "\ud800",
    "x" * 1025,
    7,
    None,
]


@pytest.mark.parametrize("path", BAD_PATHS)
@pytest.mark.parametrize("where", ["files", "changed", "uses"])
def test_a_path_that_is_none_is_refused(path: Any, where: str) -> None:
    given: dict[str, Any] = {"files": [[path, 1]], "changed": [path], "uses": [use(path)]}
    with pytest.raises(wire.MapError) as refused:
        wire.parse(json.dumps(message(repository(**{where: given[where]}))).encode())
    assert where in str(refused.value)


def test_a_path_may_be_unusual() -> None:
    for path in (".env.example", "a b/ü.txt", "...", "a\\b", "-x", "<b>.html", "x" * 1024):
        sent = message(repository(files=[[path, 0]], changed=[path], uses=[use(path)]))
        assert wire.parse(json.dumps(sent).encode()).repositories[0].uses[0].path == path


@pytest.mark.parametrize(
    "changes",
    [
        {"at": "yesterday"},
        {"at": "2026-01-31T12:00:00"},  # with no zone
        {"at": 5},
        {"harness": "a b"},
        {"run": "/etc"},
        {"run": None},
        {"call": "x" * 200},
        {"op": "execute"},
        {"op": None},
        {"first": 0},
        {"first": 9, "last": 3},
        {"first": None},
        {"last": 2**40},
        {"first": True, "last": True},
        {"ok": 1},
        {"ok": "yes"},
        {"total": -1},
        {"total": 1.5},
    ],
)
def test_a_use_that_makes_no_sense_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(wire.MapError, match="uses"):
        wire.parse(json.dumps(message(repository(uses=[use(**changes)]))).encode())


@pytest.mark.parametrize(
    "sent",
    [
        message(format=2),
        message(format=True),
        message(base="x"),
        message(base=0),
        message(note="placeholder"),
        message(harnesses=[]),
        message(harnesses={"claude-code": "contents"}),
        message(harnesses={"a b": "lines"}),
        message(harnesses={f"h{n}": "lines" for n in range(21)}),
        message(repositories={}),
        message(repositories=["app"]),
        message(repository(), repository()),
        message(*(repository(f"r{n}") for n in range(21))),
        message(repository("")),
        message(repository("a/b")),
        message(repository("..")),
        message(repository("a\nb")),
        message(repository(path="/srv/placeholder")),
        message(repository(listing="x")),
        message(repository(listing=None)),
        message(repository(files="src")),
        message(repository(files=["src/a.py"])),
        message(repository(files=[["src/a.py", -1]])),
        message(repository(files=[["src/a.py", True]])),
        message(repository(files=[["src/a.py", 1, 2]])),
        message(repository(files=[["src/a.py", 1], ["src/a.py", 2]])),
        message(repository(changed="src")),
        message(repository(uses=None)),
        message(repository(uses=[[]])),
        message(repository(uses=[[*use(), "print('placeholder')"]])),
        {key: value for key, value in message().items() if key != "base"},
        {"format": 1},
        [],
    ],
)
def test_a_message_of_another_shape_is_refused(sent: Any) -> None:
    with pytest.raises(wire.MapError):
        wire.parse(json.dumps(sent).encode())


@pytest.mark.parametrize("body", [b"", b"{", b"\xff", b"[" * 100_000, b'{"format": NaN}'])
def test_a_body_that_is_not_json_is_refused(body: bytes) -> None:
    with pytest.raises(wire.MapError):
        wire.parse(body)


@pytest.mark.parametrize("limit", ["MAX_FILES", "MAX_USES"])
def test_too_much_at_once_is_refused(limit: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wire, limit, 1)
    sent = message(repository(uses=[use(), use(call="c2")]))
    with pytest.raises(wire.MapError, match="at most 1"):
        wire.parse(json.dumps(sent).encode())


def test_a_refusal_names_no_path() -> None:
    for sent in (repository(files=[[f"/{MARK}", 1]]), repository(uses=[use(f"../{MARK}")])):
        with pytest.raises(wire.MapError) as refused:
            wire.parse(json.dumps(message(sent)).encode())
        assert MARK not in str(refused.value)


# The route.


def now_message() -> dict[str, Any]:
    return message(repository(uses=[use(at=datetime.now(UTC).isoformat())]))


def test_the_route_stores_it_and_names_the_base(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    client = hub_client_for(PUSH_LAPTOP)
    answer = client.post("/ingest/laptop/map", json=now_message())
    assert answer.status_code == 200 and answer.json()["ok"] is True
    base = answer.json()["base"]
    again = message(repository(files=None, changed=None, uses=[]), base=base)
    assert client.post("/ingest/laptop/map", json=again).json() == {"ok": True, "base": base}
    assert (hub_env.data_dir / "maps.db").is_file()
    assert not list(hub_env.data_dir.glob("touches.db*"))


def test_the_route_asks_for_everything(hub_client_for: ClientFor) -> None:
    sent = message(repository(files=None), base="0" * 16)
    answer = hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", json=sent)
    assert (answer.status_code, answer.json()) == (409, {"ok": False, "need_all": True})


@pytest.mark.parametrize("token", [PUSH_DESK, READ, FULL])
def test_only_the_machine_itself_may_send(
    token: str, hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    answer = hub_client_for(token).post("/ingest/laptop/map", json=now_message())
    assert answer.status_code == 403
    assert not (hub_env.data_dir / "maps.db").exists()


def test_a_malformed_message_is_refused_with_the_reason(hub_client_for: ClientFor) -> None:
    sent = message(repository(files=[[f"/{MARK}", 1]]))
    answer = hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", json=sent)
    assert answer.status_code == 422 and "files" in answer.json()["reason"]
    assert MARK not in answer.text


def test_a_body_that_is_too_large_is_refused(hub_client_for: ClientFor) -> None:
    body = b" " * (wire.MAX_BYTES + 1)
    assert hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", content=body).status_code == 413


def test_a_store_that_cannot_be_used_is_an_error(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    (hub_env.data_dir / "maps.db").mkdir(parents=True)
    answer = hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", json=now_message())
    assert (answer.status_code, answer.json()["reason"]) == (500, "could not store the map")


def test_a_full_store_says_so(hub_client_for: ClientFor, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MAX_STORED_BYTES", 1)
    answer = hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", json=now_message())
    assert answer.status_code == 507


def test_a_vigil_that_is_no_hub_takes_none(web_client: TestClient) -> None:
    answer = web_client.post(
        "/ingest/laptop/map", json=message(), headers={"Origin": "http://127.0.0.1"}
    )
    assert answer.status_code in (403, 404)


def test_a_hub_deletes_what_is_old_when_it_starts(hub_env: HubEnv) -> None:
    path = hub_env.data_dir / "maps.db"
    long_ago = datetime.now(UTC) - timedelta(days=2)
    then = HubMaps(path, ("laptop",), clock=lambda: long_ago)
    then.take("laptop", wire.parse(json.dumps(message(repository(uses=[]))).encode()))

    def count() -> int:
        with contextlib.closing(sqlite3.connect(path)) as conn:
            return int(conn.execute("SELECT count(*) FROM repositories").fetchone()[0])

    assert count() == 1
    app: FastAPI = create_app(load_config(hub_env.config_path))
    with local(app):
        assert wait_for(lambda: count() == 0, 5)


# What the hub draws.


def drawn(hub: Hub, **asked: Any) -> dict[str, Any]:
    given: dict[str, Any] = {"cols": 120, "rows": 40, "minutes": 180, "silent": set()} | asked
    return hub.maps.read(runs=given.pop("runs", lambda *_: {}), **given)


def test_with_nothing_sent_there_is_nothing_to_draw(hub: Hub) -> None:
    data = drawn(hub)
    assert (data["repositories"], data["repo"], data["cursor"]) == ([], None, 0)
    assert not hub.path.exists()


def test_a_repository_is_drawn_from_what_was_sent(hub: Hub) -> None:
    hub.take(message(repository(uses=[use(), use("src/b.py", "c2", op="edit", ok=False)])))
    data = drawn(hub)
    assert [(one["machine"], one["name"]) for one in data["repositories"]] == [("laptop", "app")]
    assert data["repo"] == data["repositories"][0]["id"]
    assert {tile["path"] for tile in data["tiles"]} == {"src/a.py", "src/b.py"}
    files = {file["path"]: file for file in data["files"]}
    assert files["src/a.py"]["ranges"]["read"] == [[3, 9]] and files["src/a.py"]["total"] == 100
    assert files["src/b.py"]["failed"] and files["src/b.py"]["changed"]
    assert data["harnesses"] == {"claude-code": "lines"}
    assert data["sent"] == {"machine": "laptop", "at": NOW.isoformat(), "silent": False}


def test_one_repository_on_two_machines_is_two(hub: Hub) -> None:
    hub.take(message(repository()))
    later = (NOW - timedelta(seconds=5)).isoformat()
    hub.take(message(repository(uses=[use("src/b.py", at=later)])), "desk")
    data = drawn(hub)
    assert [one["machine"] for one in data["repositories"]] == ["laptop", "desk"]  # by last use
    first, second = (one["id"] for one in data["repositories"])
    assert first != second
    assert [file["path"] for file in drawn(hub, repo=second)["files"]] == ["src/b.py"]
    assert drawn(hub, repo="0" * 12)["repo"] == first


def test_a_silent_machine_runs_nothing(hub: Hub) -> None:
    hub.take(message(repository(uses=[use(), use("src/b.py", "c2", ok=None)])))
    assert len(drawn(hub)["files"]) == 2
    data = drawn(hub, silent={"laptop"})
    assert [file["path"] for file in data["files"]] == ["src/a.py"]
    assert data["sent"]["silent"] is True


def test_the_runs_are_asked_for_by_machine(hub: Hub) -> None:
    hub.take(message(repository()), "desk")
    asked = []

    def runs(machine: str, wanted: list[str]) -> dict[str, Any]:
        asked.append((machine, wanted))
        return {}

    drawn(hub, runs=runs)
    assert asked == [("desk", ["s1"])]


def test_the_length_that_was_last_told_counts(hub: Hub) -> None:
    longer = use(call="c2", at=(NOW + timedelta(seconds=1)).isoformat(), total=120)
    unknown = use(call="c3", at=(NOW + timedelta(seconds=2)).isoformat(), total=None)
    hub.now += timedelta(minutes=1)
    hub.take(message(repository(uses=[use(), longer, unknown])))
    assert drawn(hub)["files"][0]["total"] == 120


def test_the_tiles_are_left_out_when_the_page_has_them(hub: Hub) -> None:
    hub.take(message(repository()))
    name = drawn(hub)["layout"]
    assert drawn(hub, have=name)["tiles"] is None


def test_the_cursor_moves_with_every_message_also_in_a_new_store(hub: Hub) -> None:
    hub.take(message(repository()))
    first = drawn(hub)["cursor"]
    hub.take(message(repository()))
    second = drawn(hub)["cursor"]
    for path in hub.path.parent.glob("maps.db*"):
        path.unlink()
    hub.now += timedelta(seconds=1)
    hub.take(message(repository()))
    assert first < second < drawn(hub)["cursor"]


ASK = "/api/v1/map?cols=120&rows=40"


def test_the_hub_answers_with_the_map(hub_client_for: ClientFor) -> None:
    client = hub_client_for(FULL)
    assert client.get(ASK).json()["repositories"] == []
    hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", json=now_message())
    data = client.get(ASK).json()
    assert [file["path"] for file in data["files"]] == ["src/a.py"]
    # It pushed no sessions and no heartbeat, so nothing says that it is still there.
    assert data["sent"]["silent"] is True
    assert client.get("/api/v1/map/cursor").json() == {"cursor": data["cursor"]}


@pytest.mark.parametrize("token", [READ, PUSH_LAPTOP])
def test_the_hub_gives_paths_to_no_other_program(token: str, hub_client_for: ClientFor) -> None:
    hub_client_for(PUSH_LAPTOP).post("/ingest/laptop/map", json=now_message())
    answer = hub_client_for(token).get(ASK)
    assert answer.status_code == 403 and "src" not in answer.text


def test_the_label_of_a_run_comes_from_its_events(
    hub_env: HubEnv, hub_client_for: ClientFor
) -> None:
    client = hub_client_for(PUSH_LAPTOP)
    event = to_wire(state_event("s1", datetime.now(UTC), "running", machine="laptop"))
    sent = {"format": 1, "epoch": "0" * 16, "first_seq": 1, "events": [event]}
    assert client.post("/ingest/laptop/events", json=sent).json()["dropped"] == 0
    client.post("/ingest/laptop/map", json=now_message())
    (run,) = hub_client_for(FULL).get(ASK).json()["runs"]
    assert (run["run"], run["label"], run["ended"]) == ("s1", "main", False)


def test_the_stream_tells_of_map_data(hub_app: FastAPI, hub_client_for: ClientFor) -> None:
    feed = hub_app.state.vigil.map_feed
    client = hub_client_for(PUSH_LAPTOP)
    client.post("/ingest/laptop/map", json=now_message())
    assert feed.cursor == hub_client_for(FULL).get("/api/v1/map/cursor").json()["cursor"] > 0
    assert hub_app.state.vigil.feed.cursor == 0  # the live page has nothing to read


def test_a_machine_has_no_stream_of_its_own_for_the_map(web_client: TestClient) -> None:
    assert web_client.get("/api/v1/map/cursor").status_code == 404
    assert web_client.get("/api/v1/map/stream").status_code == 404


def test_the_hub_has_the_page_and_links_to_it(hub_client_for: ClientFor) -> None:
    client = hub_client_for(FULL)
    page = client.get("/map")
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == LIVE_CSP
    assert "data-hub" in page.text and "/usage" not in page.text
    for path in ("/", "/live"):
        assert client.get(path).text.count('<a href="/map">Map</a>') == 1
