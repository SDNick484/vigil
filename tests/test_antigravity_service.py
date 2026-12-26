"""A vigil on a machine that has Antigravity CLI too, and on one that does not."""

import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.antigravity import AgyHome, at, prompt, response, result, row
from tests.conftest import LOOPBACK_URL, VigilEnv, freeze_tree, thaw_tree
from tests.test_harness_antigravity_live import holding
from vigil import cli
from vigil.config import Config, ConfigError, load_config
from vigil.fleet import collector, retention
from vigil.fleet.store import open_store
from vigil.harness import ANTIGRAVITY, CLAUDE_CODE, Harness, here
from vigil.harness.adapters import antigravity
from vigil.harness.antigravity import presence, program
from vigil.index.db import connect
from vigil.paths import config_path
from vigil.web import watcher
from vigil.web.app import create_app

WITHIN = 15.0


def wait_for(check: Callable[[], object]) -> bool:
    end = time.monotonic() + WITHIN
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def both(vigil_env_with_fleet: VigilEnv, agy: AgyHome) -> Iterator[AgyHome]:
    """A machine with sessions of both harnesses, and the live view on."""
    with config_path().open("a") as handle:
        handle.write(f'\n[harness.antigravity]\nhome = "{agy.path}"\n')
    rows = [
        prompt(0, 0, "a question"),
        response(1, 1, "invoke_subagent"),
        result(2, 2),
        response(3, 3, content="an answer"),
    ]
    agy.transcript("agy-root", *rows)
    agy.transcript("agy-child", row(0, "SYSTEM_MESSAGE", 2, content="x"), response(1, 2))
    agy.started("agy-root", "agy-child")
    agy.presence("agy-root")
    yield agy
    if agy.path.is_dir():
        thaw_tree(agy.path)


def client_of(app: Any) -> TestClient:
    return TestClient(app, base_url=LOOPBACK_URL, headers={"Origin": LOOPBACK_URL})


def sessions(env: VigilEnv) -> dict[str, str]:
    with closing(connect(env.index)) as conn:
        return dict(conn.execute("SELECT session_id, harness FROM sessions").fetchall())


# With it.


def test_an_open_session_is_on_the_live_page_until_it_closes(
    vigil_env: VigilEnv, both: AgyHome
) -> None:
    lock = both.path / "presence" / "agy-root.lock"
    app = create_app(load_config())
    with client_of(app) as client:

        def lanes() -> dict[str, dict[str, Any]]:
            data = client.get("/api/v1/lanes?minutes=1440").json()
            assert data["no_waiting"] == [ANTIGRAVITY]
            return {lane["run"]: lane for lane in data["lanes"] if lane["harness"] == ANTIGRAVITY}

        with holding(lock):
            # Frozen with its lock held, so that whatever vigil writes there fails.
            freeze_tree(both.path)
            assert wait_for(lambda: sessions(vigil_env).get("agy-root") == ANTIGRAVITY)
            assert wait_for(lambda: "agy-root" in lanes())
            root = lanes()["agy-root"]
            assert root["end"] is None and root["segments"][-1]["state"] == "unknown"
            assert not root["segments"][-1]["inferred"]
        assert wait_for(lambda: lanes()["agy-root"]["end"] is not None)
        with closing(app.state.vigil.fleet()) as conn:
            ended = dict(
                conn.execute(
                    "SELECT run, ended_at IS NOT NULL FROM runs WHERE harness = ?", (ANTIGRAVITY,)
                ).fetchall()
            )
            assert ended == {"agy-root": 1, "agy-child": 1}
        assert client.get("/api/v1/health").json()["fleet"]["collector_running"]
        # The subagent is no session of its own, and Claude Code's are there as ever.
        found = sessions(vigil_env)
        assert "agy-child" not in found
        assert CLAUDE_CODE in found.values()


def test_nothing_acts_on_its_sessions(
    vigil_env: VigilEnv, both: AgyHome, capsys: pytest.CaptureFixture[str]
) -> None:
    freeze_tree(both.path)
    vigil_env.bin.install("claude", stdout="2.1.312 (Claude Code)")
    assert cli.main(["scan"]) == 0
    app = create_app(load_config(), start_watcher=False)
    with client_of(app) as client:
        for action in ("resume", "restart-remote", "review"):
            answer = client.post(f"/sessions/agy-root/{action}", data={"confirm": "yes"})
            assert answer.status_code == 409, action
            assert "is a session of antigravity" in answer.json()["reason"]
        answer = client.get("/api/v1/sessions/agy-root/analysis")
        assert answer.status_code == 409
        assert "vigil can analyze only Claude Code sessions" in answer.json()["detail"]
        page = client.get("/sessions/agy-root/analysis")
        assert page.status_code == 409 and "only Claude Code sessions" in page.text
        shown = client.get("/sessions/agy-root")
        assert "a question" in shown.text and "an answer" in shown.text
    for command in ("resume", "review", "analyze"):
        capsys.readouterr()
        assert cli.main([command, "agy-root"]) != 0
        assert "is a session of antigravity" in capsys.readouterr().err
    sessions_run = [call.argv for call in vigil_env.bin.calls("claude")]
    assert all(argv[0].startswith("-") and "--resume" not in argv for argv in sessions_run)


def test_reports_on_claude_code_leave_its_sessions_out(
    vigil_env: VigilEnv, both: AgyHome, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["scan"]) == 0
    with closing(connect(vigil_env.index)) as conn, conn:
        # Newer than every other session, and in the project of one of them.
        key = conn.execute(
            "SELECT project_key FROM sessions WHERE harness = ? ORDER BY last_activity_at DESC",
            (CLAUDE_CODE,),
        ).fetchone()[0]
        conn.execute(
            "UPDATE sessions SET last_activity_at = '2099-01-01T00:00:00.000Z', project_key = ? "
            "WHERE harness = ?",
            (key, ANTIGRAVITY),
        )
    capsys.readouterr()
    assert cli.main(["analyze", "--last", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["session_id"] != "agy-root"
    assert cli.main(["analyze", "--project", key, "--since", "2020-01-01", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "agy-root" not in json.dumps(report)
    assert cli.main(["usage", "--json"]) == 0
    assert "invoke_subagent" not in capsys.readouterr().out


def drift(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    capsys.readouterr()
    cli.main(["doctor", "--json"])
    checks = json.loads(capsys.readouterr().out)["checks"]
    return {check["id"]: check for check in checks if check["id"].startswith("drift")}


def test_doctor_is_quiet_about_a_version_and_not_about_drift(
    vigil_env: VigilEnv, both: AgyHome, capsys: pytest.CaptureFixture[str]
) -> None:
    program._version.cache_clear()
    vigil_env.bin.install("agy", stdout="1.6.9\n")
    found = drift(capsys)["drift_antigravity"]
    assert found["status"] == "ok"
    assert found["message"] == (
        "antigravity: installed 1.6.9 (unverified version), verified 1.6.4 to 1.6.4; drift in 2 "
        "transcripts of the last 7 days: none"
    )
    both.transcript("agy-new", prompt(0, 0), row(1, "CHECKPOINT", 1))
    found = drift(capsys)["drift_antigravity"]
    assert found["status"] == "warning" and "unknown_record:CHECKPOINT=1" in found["message"]


def test_the_detail_of_a_session_that_never_ended_expires(tmp_path: Path, agy: AgyHome) -> None:
    """Retention asks for the open sessions of this harness too, and leaves those alone."""
    harness = antigravity(agy.path)
    for name in ("closed", "open"):
        rows = [prompt(0, 0), response(1, 1, "read_file"), result(2, 2)]
        agy.transcript(name, *rows, modified=at(3))
        agy.presence(name)

    def store() -> sqlite3.Connection:
        return open_store(tmp_path / "fleet.db")

    def tools() -> dict[str, int]:
        with closing(store()) as conn:
            rows = conn.execute(
                "SELECT run, count(*) FROM events WHERE name LIKE 'tool.%' GROUP BY run"
            )
            return dict(rows.fetchall())

    with closing(store()) as conn:
        collector.collect_files(conn, harness, "desk")
        # Nothing was open when vigil first looked: both are idle as far as it can tell.
        collector.collect_live(conn, harness, "desk", {}, at=at(60))
        assert conn.execute("SELECT count(*) FROM runs WHERE ended_at IS NULL").fetchone()[0] == 2
    assert tools() == {"closed": 2, "open": 2}
    later = at(0) + retention.COLLECTOR.keep + timedelta(days=1)
    with holding(agy.path / "presence" / "open.lock"):
        retention._pass(
            store,
            retention.COLLECTOR,
            later,
            threading.Event(),
            sends=False,
            harnesses=[harness],
        )
    # The newest event of a run whose end is a guess stays.
    assert tools() == {"closed": 1, "open": 2}


# Without it.


def test_a_machine_without_it_looks_for_a_folder_and_does_nothing_else(
    vigil_env_with_fleet: VigilEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    looked: list[str] = []
    is_here = here.is_here

    def look(harness: Harness) -> bool:
        looked.append(harness.id)
        return is_here(harness)

    monkeypatch.setattr(here, "is_here", look)

    def never(*_: object, **__: object) -> None:
        raise AssertionError("Antigravity was read")

    for name in ("held", "_write_locks"):
        monkeypatch.setattr(presence, name, never)
    monkeypatch.setattr(program, "installed", never)
    watched: list[str] = []
    run = watcher.run

    async def counted(factory: Any, harness: Any, **options: Any) -> None:
        watched.append(harness.id)
        await run(factory, harness, **options)

    monkeypatch.setattr(watcher, "run", counted)
    app = create_app(load_config())
    with client_of(app) as client:
        assert app.state.vigil.watcher_ready.wait(WITHIN)
        assert wait_for(lambda: client.get("/api/v1/lanes?minutes=1440").status_code == 200)
        assert client.get("/api/v1/health").json()["fleet"]["collector_running"]
    # Once for the watcher and once for the collector; the next look is a minute later.
    assert looked == [ANTIGRAVITY] * 2
    assert watched == [CLAUDE_CODE]
    assert set(drift(capsys)) == {"drift"}
    assert set(sessions(vigil_env_with_fleet).values()) == {CLAUDE_CODE}


def test_it_is_picked_up_when_it_appears(
    vigil_env: VigilEnv, agy: AgyHome, monkeypatch: pytest.MonkeyPatch
) -> None:
    with config_path().open("a") as handle:
        handle.write(f'\n[harness.antigravity]\nhome = "{agy.path}"\n')
    monkeypatch.setattr(here.until_here, "__defaults__", (0.05,))
    with client_of(create_app(load_config())):
        time.sleep(0.2)
        assert ANTIGRAVITY not in sessions(vigil_env).values()
        agy.transcript("agy-root", prompt(0, 0))
        assert wait_for(lambda: sessions(vigil_env).get("agy-root") == ANTIGRAVITY)


def test_a_hub_looks_for_no_harness(tmp_path: Path) -> None:
    config = Config(mode="hub")
    app = create_app(config, conn_factory=lambda: sqlite3.connect(":memory:"))
    assert app.state.vigil.no_waiting == ()


# The setting.


def test_the_home_folder_is_a_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "config.toml"
    path.write_text("")
    assert load_config(path).antigravity.home == tmp_path / ".gemini" / "antigravity-cli"
    path.write_text('[harness.antigravity]\nhome = "~/elsewhere"\n')
    assert load_config(path).antigravity.home == tmp_path / "elsewhere"


@pytest.mark.parametrize(
    "text",
    [
        "harness = 1\n",
        "[harness.other]\n",
        "[harness]\nantigravity = 1\n",
        "[harness.antigravity]\nhome = 1\n",
        '[harness.antigravity]\nhome = ""\n',
        "[harness.antigravity]\nlaunch = true\n",
    ],
)
def test_a_setting_that_makes_no_sense_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(text)
    with pytest.raises(ConfigError, match="harness"):
        load_config(path)
