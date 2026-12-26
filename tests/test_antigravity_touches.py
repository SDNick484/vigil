"""Which files Antigravity CLI's tool calls used, as its transcripts tell it
(`vigil.harness.antigravity.touches`, through `Harness.parse`)."""

import asyncio
import contextlib
import dataclasses
import functools
import json
import shutil
from collections import deque
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.antigravity import FIXTURES, AgyHome, at, prompt, response, result, row, uses
from tests.conftest import FakeBin, FakeHub, VigilEnv
from tests.delegation import Desk
from tests.test_fleet_end_to_end import WITHIN, with_hub
from tests.test_hub_mode import local
from tests.test_touches import session_that_reads
from tests.test_watcher import wait_for
from vigil.config import FleetConfig, load_config
from vigil.fleet import collector, service
from vigil.fleet.events import to_wire
from vigil.fleet.feed import FleetFeed
from vigil.fleet.store import open_store as open_fleet
from vigil.harness import ANTIGRAVITY, CLAUDE_CODE, Harness, Parsed, Touch
from vigil.harness.adapters import antigravity, claude_code
from vigil.harness.antigravity import events as antigravity_events
from vigil.paths import config_path, touches_path
from vigil.touches.store import Keeper, open_store, recent
from vigil.web.app import create_app

FILE = "/home/user/src/app/main.py"
OTHER = "/home/user/src/app/other.py"
START = at(0)
LATER = START + timedelta(hours=1)
SECRET = "marked-text"


def read(home: AgyHome, offset: int = 0, since: datetime | None = START, **options: Any) -> Parsed:
    harness = antigravity(home.path)
    (source,) = harness.sources()
    return harness.parse(source, offset, machine="desk", touches_since=since, **options)


def told(touches: list[Touch]) -> list[tuple[str, str, str, bool | None]]:
    assert all(touch.first_line is touch.last_line is None for touch in touches)
    return [(touch.call_id, touch.op, touch.path, touch.ok) for touch in touches]


def test_the_recorded_conversations_give_these_touches() -> None:
    harness = antigravity(FIXTURES)
    found = [
        (source.run[-2:], touch.call_id.partition(":")[2], touch.op, touch.path[-9:], touch.ok)
        for source in harness.sources()
        for touch in harness.parse(
            source, 0, machine="desk", touches_since=at(0) - timedelta(days=400)
        ).touches
    ]
    assert found == [
        ("01", "2", "read", "file1.txt", True),
        ("04", "2", "read", "file2.txt", True),
        ("09", "2", "edit", "file3.txt", True),
        ("09", "4", "edit", "file3.txt", True),
        ("10", "2", "read", "file4.txt", False),
        ("10", "5", "edit", "file5.txt", False),
        ("10", "8", "edit", "file6.txt", True),
    ]


def test_a_touch_joins_the_events_of_its_call(agy: AgyHome) -> None:
    rows = [
        prompt(0, 0),
        response(1, 1, tool_calls=[uses("read_file", FILE), uses("edit_file", OTHER)]),
        result(2, 6),
        result(3, 8, "ERROR"),
        response(4, 9),
    ]
    agy.transcript("one", *rows, modified=LATER)
    parsed = read(agy)
    assert told(parsed.touches) == [("one:2", "read", FILE, True), ("one:3", "edit", OTHER, False)]
    started = {
        event.attrs["gen_ai.tool.call.id"]: event.observed_at
        for event in parsed.events
        if event.name == "tool.started"
    }
    assert {touch.call_id: touch.ts for touch in parsed.touches} == started
    for touch in parsed.touches:
        assert (touch.harness, touch.session, touch.run) == (ANTIGRAVITY, "one", "one")


@pytest.mark.parametrize("given", [{}, {"Overwrite": False}, {"Overwrite": True}])
def test_a_file_that_was_written_is_not_said_to_be_new(
    agy: AgyHome, given: dict[str, object]
) -> None:
    call = uses("write_file", FILE, Content="x", **given)
    agy.transcript("one", response(0, 0, tool_calls=[call]), result(1, 1))
    assert told(read(agy).touches) == [("one:1", "edit", FILE, True)]


@pytest.mark.parametrize("status", ["ERROR", "CANCELED"])
def test_a_call_that_failed_is_told_as_failed(agy: AgyHome, status: str) -> None:
    call = uses("edit_file", FILE)
    agy.transcript("one", response(0, 0, tool_calls=[call]), result(1, 1, status))
    assert told(read(agy).touches) == [("one:1", "edit", FILE, False)]


@pytest.mark.parametrize(
    "path",
    [
        None,
        7,
        FILE,  # not in JSON
        '"/home/user',
        "[" * 100_000,
        json.dumps([FILE]),
        json.dumps(""),
        json.dumps("src/main.py"),
        json.dumps("~/main.py"),
        json.dumps(f"file://{FILE}"),
        json.dumps("/home/user/\0"),
        json.dumps("/home/user/\ud800"),
    ],
)
def test_a_path_that_is_not_certain_is_left_out(agy: AgyHome, path: object) -> None:
    calls = [{"name": "edit_file", "args": {"Path": path}}, uses("read_file", OTHER)]
    agy.transcript("one", response(0, 0, tool_calls=calls), result(1, 1), result(2, 2))
    parsed = read(agy)
    # The call after it keeps its own result, and the events are as ever.
    assert told(parsed.touches) == [("one:2", "read", OTHER, True)]
    assert sum(event.name == "tool.finished" for event in parsed.events) == 2


def test_a_path_is_told_in_its_shortest_form(agy: AgyHome) -> None:
    call = uses("read_file", "//home/user/./src/lib/../app/main.py")
    agy.transcript("one", response(0, 0, tool_calls=[call]))
    assert [touch.path for touch in read(agy).touches] == [FILE]


@pytest.mark.parametrize(
    "call",
    [
        # Nothing says which folder it runs in, so even a path that looks certain is not taken.
        {"name": "run_command", "args": {"CommandLine": json.dumps(f"cat {FILE}")}},
        uses("new_tool", FILE),
        {"name": "read_file"},
        {"name": "read_file", "args": [FILE]},
        {"name": ["read_file"], "args": {"Path": json.dumps(FILE)}},
        "text",
    ],
)
def test_other_calls_name_no_file(agy: AgyHome, call: object) -> None:
    agy.transcript("one", response(0, 0, tool_calls=[call]), result(1, 1))
    assert read(agy).touches == []


# In more than one read.


@pytest.fixture
def small_steps(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The call is not in the first stretch that is searched."""
    monkeypatch.setattr(antigravity_events, "LOOK_BACK", (16, 600, 2**22))
    yield


@pytest.mark.usefixtures("small_steps")
def test_a_call_is_found_again_when_its_result_comes(agy: AgyHome) -> None:
    calls = [uses("edit_file", FILE), uses("read_file", OTHER), uses("read_file", FILE)]
    said = f"{antigravity_events.RESPONSE} " * 20  # in the text of a result
    rows = [
        response(0, 0, tool_calls=[uses("read_file", "/home/user/older")]),
        result(1, 1),
        response(2, 2, tool_calls=calls),
        result(3, 5) | {"content": said},
        result(4, 7, "ERROR"),
        result(5, 9),
    ]
    whole = [
        ("one:3", "edit", FILE, True),
        ("one:4", "read", OTHER, False),
        ("one:5", "read", FILE, True),
    ]
    agy.transcript("one", *rows[:3], modified=at(4))
    first = read(agy)
    assert told(first.touches)[1:] == [(*touch[:3], None) for touch in whole]
    assert {touch.ts for touch in first.touches[1:]} == {at(4)}
    offset = first.offset
    for number, touch in enumerate(whole, 4):  # each result in a read of its own
        agy.transcript("one", *rows[:number], modified=at(number * 2))
        parsed = read(agy, offset)
        assert told(parsed.touches) == [touch]
        assert parsed.touches[0].ts == at(5)  # as in a read of the whole file
        offset = parsed.offset
    assert told(read(agy).touches)[1:] == whole


def test_a_call_that_is_too_far_back_is_left_out(
    agy: AgyHome, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(antigravity_events, "LOOK_BACK", (16, 32))
    rows = [response(0, 0, tool_calls=[uses("edit_file", FILE)]), result(1, 1)]
    agy.transcript("one", *rows[:1])
    offset = read(agy).offset
    agy.transcript("one", *rows)
    parsed = read(agy, offset)
    assert parsed.touches == []
    assert [event.name for event in parsed.events] == ["tool.finished"]


def test_a_read_with_a_limit_tells_the_same(agy: AgyHome) -> None:
    calls = [uses("edit_file", FILE), uses("read_file", OTHER)]
    rows = [prompt(0, 0), response(1, 1, tool_calls=calls), result(2, 2), result(3, 3)]
    agy.transcript("one", *rows)
    parts: list[Touch] = []
    offset, more = 0, True
    while more:
        parsed = read(agy, offset, limit=1)
        parts, offset, more = parts + parsed.touches, parsed.offset, parsed.more
    assert [touch for touch in parts if touch.ok is not None] == read(agy).touches


def test_a_row_among_the_results_ends_what_is_certain(agy: AgyHome) -> None:
    calls = [uses("edit_file", FILE), uses("edit_file", OTHER), uses("edit_file", FILE)]
    message = row(2, "SYSTEM_MESSAGE", 2, content="x")
    rows = [response(0, 0, tool_calls=calls), result(1, 1), message, result(3, 3)]
    agy.transcript("one", *rows)
    # The last result may be of the second call or of the third.
    assert [touch for touch in told(read(agy).touches) if touch[3] is not None] == [
        ("one:1", "edit", FILE, True)
    ]


def test_the_calls_of_a_response_that_was_cut_off_need_a_result(agy: AgyHome) -> None:
    cut = response(0, 0, tool_calls=[uses("edit_file", FILE), uses("edit_file", OTHER)])
    cut["status"] = "CANCELED"
    agy.transcript("one", cut)
    assert read(agy).touches == []
    agy.transcript("one", cut, result(1, 1))
    assert told(read(agy).touches) == [("one:1", "edit", FILE, True)]


def test_only_calls_since_then_are_told_and_none_when_not_asked(agy: AgyHome) -> None:
    rows = [
        response(0, 0, tool_calls=[uses("read_file", FILE)]),
        result(1, 10),
        response(2, 20, tool_calls=[uses("read_file", OTHER)]),
        result(3, 30),
    ]
    agy.transcript("one", *rows)
    assert len(read(agy, since=at(0)).touches) == 2
    assert told(read(agy, since=at(20)).touches) == [("one:3", "read", OTHER, True)]
    assert read(agy, since=at(21)).touches == []
    asked, not_asked = read(agy), read(agy, since=None)
    assert not_asked.touches == []
    assert not_asked.events == asked.events and not_asked.offset == asked.offset


def test_no_text_is_in_a_touch_and_no_path_in_an_event(agy: AgyHome) -> None:
    path = "/home/user/src/app/marked-path.py"
    calls = [
        uses("edit_file", path, Target=SECRET, Replacement=SECRET),
        uses("write_file", path, Content=SECRET),
    ]
    rows = [
        prompt(0, 0, SECRET),
        response(1, 1, tool_calls=calls, thinking=SECRET, content=SECRET),
        result(2, 2) | {"content": f"{SECRET} {path}"},
        result(3, 3, "ERROR") | {"error": f"{SECRET} {path}"},
    ]
    agy.transcript("one", *rows)
    parsed = read(agy)
    assert len(parsed.touches) == 2 and SECRET not in repr(parsed.touches)
    sent = json.dumps([to_wire(event) for event in parsed.events]) + repr(parsed.drift)
    assert "marked" not in sent


def test_a_subagent_uses_files_of_its_own(agy: AgyHome) -> None:
    agy.transcript("root", response(0, 0, tool_calls=[uses("read_file", FILE)]))
    agy.transcript("child", response(0, 0, tool_calls=[uses("edit_file", FILE)]))
    agy.started("root", "child")
    harness = antigravity(agy.path)
    found = {
        (touch.session, touch.run, touch.op)
        for source in harness.sources()
        for touch in harness.parse(source, 0, machine="desk", touches_since=at(0)).touches
    }
    assert found == {("root", "root", "read"), ("root", "child", "edit")}


# In the service.


@pytest.fixture
def repo(desk: Desk, tmp_path: Path) -> Path:
    """A repository, made before `vigil_env` hides the real git."""
    return desk.repository(tmp_path / "placeholder", {"src/a.py": "a\n" * 20, "src/b.py": "b\n"})


@pytest.fixture
def git() -> str:
    found = shutil.which("git")
    assert found is not None
    return found


@pytest.fixture
def both(
    repo: Path, git: str, vigil_env_with_fleet: VigilEnv, fake_bin: FakeBin, agy: AgyHome
) -> VigilEnv:
    """A machine on which an Antigravity session just edited `src/a.py` of `repo`, and failed to
    edit `src/b.py`, and a Claude Code session read `src/a.py`."""
    (fake_bin.directory / "git").symlink_to(git)
    with config_path().open("a") as handle:
        handle.write(f'\n[harness.antigravity]\nhome = "{agy.path}"\n')
    calls = [uses("edit_file", str(repo / "src" / name)) for name in ("a.py", "b.py")]
    now = datetime.now(UTC).isoformat()
    rows = [
        prompt(0, 0),
        response(1, 0, tool_calls=calls),
        result(2, 0),
        result(3, 0, "ERROR"),
        response(4, 0),
    ]
    agy.transcript("agy-root", *(one | {"created_at": now} for one in rows))
    session_that_reads(vigil_env_with_fleet.claude_home, str(repo / "src" / "a.py"))
    return vigil_env_with_fleet


@pytest.mark.usefixtures("both")
def test_the_map_shows_the_files_of_both_harnesses() -> None:
    with local(create_app(load_config())) as client:

        def drawn() -> dict[str, Any]:
            return dict(client.get("/api/v1/map?cols=120&rows=40").json())

        assert wait_for(lambda: len(drawn()["runs"]) == 2, WITHIN)
        data = drawn()
    assert data["harnesses"] == {CLAUDE_CODE: "lines", ANTIGRAVITY: "paths"}
    files = {file["path"]: file for file in data["files"]}
    both, failed = files["src/a.py"], files["src/b.py"]
    assert both["agents"] == 2 and both["tile"] is not None and not both["failed"]
    assert both["whole"] == ["edit"]
    assert both["ranges"] == {"search": [], "read": [[3, 9]], "edit": []}
    assert failed["failed"] and failed["whole"] == [] and failed["last"]["harness"] == ANTIGRAVITY
    assert {run["harness"] for run in data["runs"]} == {CLAUDE_CODE, ANTIGRAVITY}


def test_each_collector_has_a_keeper_of_its_own(
    tmp_path: Path, agy: AgyHome, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each works in a thread of its own, and SQLite refuses a connection from another thread."""
    given: dict[str, Any] = {}

    async def collect(
        store: object, harness: Harness, *_: object, touches: object, **__: object
    ) -> None:
        given[harness.id] = touches

    async def main() -> None:
        feed = FleetFeed()
        tasks = service.start(
            lambda: open_fleet(tmp_path / "fleet.db"),
            claude_code(tmp_path / "claude"),
            "desk",
            feed,
            asyncio.Event(),
            None,
            touches=lambda: Keeper(tmp_path / "touches.db"),
            others=[service.Observed(antigravity(agy.path), asyncio.Event(), deque())],
        )
        await asyncio.gather(tasks.collecting, *tasks.observing)
        await service.stop(feed, tasks)

    agy.transcript("one", prompt(0, 0))
    monkeypatch.setattr(collector, "run", collect)
    asyncio.run(main())
    assert set(given) == {CLAUDE_CODE, ANTIGRAVITY}
    assert all(isinstance(keeper, Keeper) for keeper in given.values())
    assert given[CLAUDE_CODE] is not given[ANTIGRAVITY]


def antigravity_is_collected(client: TestClient) -> bool:
    return "agy-root" in client.get("/api/v1/lanes").text


@pytest.mark.usefixtures("both")
def test_with_touches_off_none_are_kept() -> None:
    fleet = FleetConfig(enabled=True, touches=False)
    with local(create_app(dataclasses.replace(load_config(), fleet=fleet))) as client:
        assert wait_for(lambda: antigravity_is_collected(client), WITHIN)
        assert client.get("/api/v1/map?cols=120&rows=40").status_code == 404
    assert not touches_path().exists()


@pytest.mark.usefixtures("both")
def test_no_path_is_sent_to_the_hub(repo: Path, tmp_path: Path) -> None:
    hub = FakeHub()

    def was_sent(call: bytes) -> bool:
        return any(call in request.content for request in hub.requests)

    app = create_app(with_hub(load_config(), tmp_path), hub_transport=hub)
    with local(app) as client:
        assert wait_for(lambda: any(path.endswith("/sessions") for _, path in hub.sent()), WITHIN)
        # The calls were sent, and their files were kept here.
        for call in (b"agy-root:2", b"agy-root:3"):
            assert wait_for(functools.partial(was_sent, call), WITHIN)
        # An event is stored, and may be sent, a moment before the touches of its call are kept.
        with contextlib.closing(open_store(touches_path())) as conn:

            def names() -> list[str]:
                kept = [one for one in recent(conn, START) if one.harness == ANTIGRAVITY]
                return [Path(one.path).name for one in kept]

            assert wait_for(lambda: names() == ["a.py", "b.py"], WITHIN), names()
        pages = ["/", "/live", "/api/v1/sessions", "/api/v1/lanes", "/api/v1/health"]
        shown = [client.get(page).content for page in pages]
        with contextlib.closing(app.state.vigil.fleet()) as conn:
            shown.append("\n".join(conn.iterdump()).encode())
    for content in [request.content for request in hub.requests] + shown:
        assert b"a.py" not in content and b"b.py" not in content
