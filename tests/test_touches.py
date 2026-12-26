"""The touch store (`vigil.touches`): what it keeps and for how long, who creates and deletes
`touches.db`, and that nothing in it can leave the machine."""

import asyncio
import contextlib
import dataclasses
import json
import logging
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import READ, T0, FakeHub, HubEnv, VigilEnv
from tests.test_fleet_end_to_end import WITHIN, with_hub
from tests.test_hub_mode import local
from tests.test_watcher import wait_for
from vigil.config import FleetConfig, load_config
from vigil.harness import Touch
from vigil.paths import touches_path
from vigil.touches import store as touches
from vigil.touches.store import KEEP, Keeper, expire, open_store, recent, record, remove, run
from vigil.web.app import create_app

HOUR = timedelta(hours=1)
PATH = "/srv/placeholder-repo/src/marked-path.py"
SESSION = "22222222-2222-4222-8222-222222222222"


def touch(**changes: Any) -> Touch:
    """A finished read of lines 3 to 9."""
    made = Touch(
        ts=T0,
        harness="claude-code",
        session="s1",
        run="s1",
        call_id="c1",
        path=PATH,
        op="read",
        first_line=3,
        last_line=9,
        ok=True,
    )
    return dataclasses.replace(made, **changes)


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    with contextlib.closing(open_store(tmp_path / "touches.db")) as conn:
        yield conn


# What is stored.


def test_a_touch_comes_back_as_it_was(db: sqlite3.Connection) -> None:
    made = [
        touch(),
        touch(call_id="c2", op="edit", ok=False, ts=T0 + HOUR),
        touch(call_id="c3", op="delete", first_line=None, last_line=None, ts=T0 + 2 * HOUR),
    ]
    assert record(db, made, now=T0) == 3
    assert recent(db, T0) == made
    assert recent(db, T0 + HOUR) == made[1:]


def test_a_second_read_of_the_same_file_adds_nothing(db: sqlite3.Connection) -> None:
    made = [
        touch(),
        touch(first_line=20, last_line=30),
        touch(op="search", first_line=None, last_line=None),
    ]
    assert record(db, made, now=T0) == 3
    # A forked session's file begins with copies: the call is the same one in another session.
    copies = [dataclasses.replace(one, session="s2", run="s2") for one in made]
    assert record(db, made + copies, now=T0) == 0
    assert recent(db, T0) == made


def test_what_a_running_call_said_is_replaced_when_it_ends(db: sqlite3.Connection) -> None:
    running = touch(first_line=None, last_line=None, ok=None)
    more = dataclasses.replace(running, path=PATH + "i")
    assert record(db, [running, more, touch(call_id="c2", ok=None)], now=T0) == 3
    done = [touch(first_line=1, last_line=5), touch(first_line=8, last_line=9)]
    record(db, done, now=T0)
    assert recent(db, T0) == [touch(call_id="c2", ok=None), *done]
    # A later read of the start of the call does not bring it back.
    assert record(db, [running], now=T0) == 0
    assert len(recent(db, T0)) == 3


def test_one_call_id_in_two_harnesses_is_two_calls(db: sqlite3.Connection) -> None:
    assert record(db, [touch(ok=None), touch(harness="other")], now=T0) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"path": "src/a.py"},
        {"path": ""},
        {"path": "/srv/a\0b"},
        {"path": "/srv/a\udc80"},
        {"op": "execute"},
        {"first_line": None},
        {"last_line": None},
        {"first_line": 0},
        {"first_line": 10},
    ],
)
def test_a_touch_that_makes_no_sense_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as caught:
        touch(**changes)
    assert "srv" not in str(caught.value)  # what is logged must hold no path


def test_only_the_owner_can_read_the_file(db: sqlite3.Connection, tmp_path: Path) -> None:
    record(db, [touch()], now=T0)
    files = sorted(tmp_path.glob("touches.db*"))
    assert len(files) > 1  # the write-ahead log holds paths too
    assert {file.stat().st_mode & 0o777 for file in files} == {0o600}


# For how long.


def test_touches_are_kept_for_a_day() -> None:
    assert timedelta(hours=24) == KEEP


def test_what_is_older_is_deleted_and_not_taken_again(db: sqlite3.Connection) -> None:
    old, edge = touch(), touch(call_id="c2", ts=T0 + HOUR)
    record(db, [old, edge], now=T0 + HOUR)
    now = T0 + HOUR + KEEP
    assert expire(db, now) == 1
    assert recent(db, T0) == [edge]
    # A sweep that reads the transcript from the start finds it again.
    assert record(db, [old], now=now) == 0
    assert recent(db, T0) == [edge]


def test_deleting_leaves_no_path_in_the_file(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    with contextlib.closing(open_store(path)) as conn:
        record(conn, [touch()], now=T0)
        expire(conn, T0 + 2 * KEEP)
    assert b"marked-path" not in path.read_bytes()


def test_the_task_deletes_at_once_and_again_later(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    with contextlib.closing(open_store(path)) as conn:
        record(conn, [touch(), touch(call_id="c2", ts=T0 + HOUR)], now=T0)
        times = iter([T0 + KEEP + timedelta(minutes=1), T0 + KEEP + 2 * HOUR])
        left: list[int] = []

        async def main() -> None:
            def clock() -> Any:
                left.append(len(recent(conn, T0)))
                try:
                    return next(times)
                except StopIteration:
                    raise asyncio.CancelledError from None

            with contextlib.suppress(asyncio.CancelledError):
                await run(path, clock=clock, every=0)

        asyncio.run(main())
    assert left == [2, 1, 0]


def test_the_task_makes_no_file_and_survives_a_bad_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "touches.db"

    async def for_a_moment() -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(run(path, every=0.01), 0.2)

    asyncio.run(for_a_moment())
    assert not path.exists()
    path.write_text("not a database, and long enough to be read as one" * 100)
    with caplog.at_level(logging.WARNING):
        asyncio.run(for_a_moment())
    assert "touches: expiry failed: DatabaseError" in caplog.text
    assert str(tmp_path) not in caplog.text


# The setting.


def test_removing_takes_the_log_files_too(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    other = tmp_path / "fleet.db"
    other.touch()
    with contextlib.closing(open_store(path)) as conn:
        record(conn, [touch()], now=T0)
        remove(path)
    assert list(tmp_path.iterdir()) == [other]
    remove(path)  # nothing there is nothing to do


def test_the_keeper_opens_the_store_for_the_first_touch(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    keeper = Keeper(path, clock=lambda: T0)
    assert keeper.since() == T0 - KEEP
    keeper.close()  # nothing is open yet
    assert not path.exists()
    keeper.add([touch()])
    keeper.add([touch(), touch(call_id="c2"), touch(call_id="old", ts=T0 - 2 * KEEP)])
    with contextlib.closing(open_store(path)) as conn:
        assert [one.call_id for one in recent(conn, T0 - 3 * KEEP)] == ["c1", "c2"]
    keeper.close()


def test_the_keeper_goes_on_after_the_file_is_deleted(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    keeper = Keeper(path, clock=lambda: T0)
    keeper.add([touch()])
    remove(path)
    keeper.add([touch(call_id="c2")])
    with contextlib.closing(open_store(path)) as conn:
        assert [one.call_id for one in recent(conn, T0)] == ["c2"]
    keeper.close()


def test_the_keeper_opens_the_store_again_after_a_failure(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    path.mkdir()
    keeper = Keeper(path, clock=lambda: T0)
    with pytest.raises(sqlite3.Error):
        keeper.add([touch()])
    path.rmdir()
    keeper.add([touch()])
    keeper.close()
    assert path.is_file()


def test_the_keeper_remembers_which_harness_it_was_filled_from(tmp_path: Path) -> None:
    path = tmp_path / "touches.db"
    keeper = Keeper(path, clock=lambda: T0)
    assert not keeper.is_filled("claude-code")
    assert not path.exists()  # asking makes no file
    keeper.set_filled("claude-code")
    keeper.set_filled("claude-code")
    keeper.close()
    again = Keeper(path, clock=lambda: T0)
    assert again.is_filled("claude-code") and not again.is_filled("antigravity")
    remove(path)
    assert not again.is_filled("claude-code")
    again.close()


def _leave_a_touch() -> None:
    with contextlib.closing(open_store(touches_path())) as conn:
        record(conn, [touch(ts=touches.utc_now())], now=touches.utc_now())


@pytest.mark.parametrize(
    "fleet", [FleetConfig(enabled=True, touches=False), FleetConfig(enabled=False)]
)
def test_turning_them_off_deletes_the_file(vigil_env: VigilEnv, fleet: FleetConfig) -> None:
    _leave_a_touch()
    config = dataclasses.replace(load_config(), fleet=fleet)
    with local(create_app(config)):
        assert wait_for(lambda: not touches_path().exists(), WITHIN)


def test_with_them_on_the_file_stays_and_old_ones_go(vigil_env_with_fleet: VigilEnv) -> None:
    _leave_a_touch()
    with contextlib.closing(open_store(touches_path())) as conn:
        now = touches.utc_now()
        record(conn, [touch(call_id="old", ts=now - 2 * KEEP)], now=now - 2 * KEEP)
        with local(create_app(load_config())):
            assert wait_for(lambda: len(recent(conn, T0)) == 1, WITHIN)
        assert [one.call_id for one in recent(conn, T0)] == ["c1"]


# Nothing leaves.


@pytest.mark.parametrize(
    "module", ["vigil.fleet.outbox", "vigil.fleet.collector", "vigil.push", "vigil.web.ingest"]
)
def test_what_sends_and_receives_does_not_load_them(module: str) -> None:
    code = f"import sys, {module}; print([m for m in sys.modules if m.startswith('vigil.touches')])"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


def session_that_reads(claude_home: Path, file: str = PATH) -> None:
    """A transcript of a session that just read lines 3 to 9 of `file`."""
    path = claude_home / "projects" / "-srv-placeholder-repo" / f"{SESSION}.jsonl"
    path.parent.mkdir(parents=True)
    call = {"type": "tool_use", "id": "read1", "name": "Read", "input": {"file_path": file}}
    done = {"type": "tool_result", "tool_use_id": "read1", "content": "placeholder"}
    lines = {"filePath": file, "content": "placeholder", "startLine": 3, "numLines": 7}
    records: list[dict[str, Any]] = [
        {"type": "user", "message": {"content": "placeholder"}},
        {"type": "assistant", "message": {"content": [call]}},
        {
            "type": "user",
            "message": {"content": [done]},
            "toolUseResult": {"type": "text", "file": lines},
        },
    ]
    common = {
        "timestamp": touches.utc_now().isoformat(),
        "cwd": "/srv/placeholder-repo",
        "sessionId": SESSION,
        "version": "2.1.312",
    }
    path.write_text(
        "".join(
            json.dumps({"uuid": f"u{number}", **common, **record}) + "\n"
            for number, record in enumerate(records)
        )
    )


def test_the_service_keeps_what_a_session_read(vigil_env_with_fleet: VigilEnv) -> None:
    session_that_reads(vigil_env_with_fleet.claude_home)
    with local(create_app(load_config())):
        assert wait_for(touches_path().is_file, WITHIN)
        with contextlib.closing(open_store(touches_path())) as conn:
            assert wait_for(lambda: bool(recent(conn, T0)), WITHIN)
            (found,) = recent(conn, T0)
    assert (found.path, found.first_line, found.last_line, found.ok) == (PATH, 3, 9, True)
    assert (found.session, found.call_id) == (SESSION, "read1")


@pytest.mark.parametrize("has_store", [False, True])
def test_what_a_session_read_before_they_were_kept_is_there_after_a_restart(
    vigil_env_with_fleet: VigilEnv, has_store: bool
) -> None:
    """As after an upgrade from a version that kept none, also when a newer one, which did not look
    back, has run since."""
    session_that_reads(vigil_env_with_fleet.claude_home)
    config = load_config()
    without = dataclasses.replace(config, fleet=FleetConfig(enabled=True, touches=False))
    with local(create_app(without)) as client:
        assert wait_for(lambda: SESSION in client.get("/api/v1/lanes").text, WITHIN)
    if has_store:
        _leave_a_touch()
    with local(create_app(config)):
        assert wait_for(touches_path().is_file, WITHIN)
        with contextlib.closing(open_store(touches_path())) as conn:
            assert wait_for(lambda: "read1" in {one.call_id for one in recent(conn, T0)}, WITHIN)


def test_with_them_off_none_are_kept(vigil_env_with_fleet: VigilEnv) -> None:
    session_that_reads(vigil_env_with_fleet.claude_home)
    config = load_config()
    config = dataclasses.replace(config, fleet=FleetConfig(enabled=True, touches=False))
    with local(create_app(config)) as client:
        assert wait_for(lambda: SESSION in client.get("/api/v1/lanes").text, WITHIN)
    assert not touches_path().exists()


def test_no_path_is_sent_to_the_hub(vigil_env_with_fleet: VigilEnv, tmp_path: Path) -> None:
    hub = FakeHub()
    session_that_reads(vigil_env_with_fleet.claude_home)
    with local(create_app(with_hub(load_config(), tmp_path), hub_transport=hub)) as client:
        kinds = ("/events", "/sessions")
        assert wait_for(
            lambda: all(any(path.endswith(kind) for _, path in hub.sent()) for kind in kinds),
            WITHIN,
        )
        # The call itself was sent, and its file was kept here.
        assert wait_for(lambda: any(b"read1" in one.content for one in hub.requests), WITHIN)
        # An event is stored, and may be sent, a moment before the touches of its call are kept.
        with contextlib.closing(open_store(touches_path())) as conn:
            assert wait_for(lambda: [one.path for one in recent(conn, T0)] == [PATH], WITHIN)
        pages = ["/", "/live", "/api/v1/sessions", "/api/v1/lanes", "/api/v1/health"]
        shown = [client.get(page).content for page in pages]
    sent = [request.content for request in hub.requests]
    assert not [one for one in sent + shown if b"marked-path" in one]


def test_a_hub_has_no_touches(
    hub_env: HubEnv, hub_app: FastAPI, hub_client_for: Callable[..., TestClient]
) -> None:
    with local(hub_app):
        assert hub_client_for(READ).get("/api/v1/sessions").status_code == 200
    assert not list(hub_env.data_dir.glob("touches.db*"))
