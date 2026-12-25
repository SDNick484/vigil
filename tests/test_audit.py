"""The audit log (`vigil.fleet.audit`): a row for each control action, an action that cannot be
recorded and so is not taken, the chain, `vigil audit verify`, and the hub's copy."""

import contextlib
import hashlib
import json
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    ACCESS_AUD,
    ACCESS_TEAM,
    HUB_HOST,
    HUB_URL,
    LOOPBACK_URL,
    PUSH_DESK,
    PUSH_LAPTOP,
    T0,
    AccessKeys,
    CertsServer,
    HubEnv,
    VigilEnv,
    make_assertion,
    state_event,
)
from tests.test_api import LINK, background_live, claude_calls, install_claude, start_in
from tests.test_commands import run
from tests.test_fleet_ends import draw, lanes_of
from tests.test_fleet_retention import (
    MINUTE,
    ago,
    ended,
    left,
    rolled,
    sweep_collector,
    sweep_hub,
    tool,
)
from tests.test_observe_scope import add_token
from tests.test_review_runner import ANSWER, claude_result
from tests.test_review_web import (
    NAMED,
    before_hash,
    file_card,
    file_review,
    flag_card,
    flag_review,
    set_cwd,
    wait_done,
    web_state,
)
from vigil.config import Config, ResumeConfig, load_config
from vigil.fleet import audit
from vigil.fleet.audit import AuditError, AuditLog, clean_actor, policy_hash, verify
from vigil.fleet.collector import DriftTotals
from vigil.fleet.events import event_id, to_wire
from vigil.fleet.outbox import EventSender
from vigil.fleet.store import (
    NOT_OF_A_RUN,
    append,
    batch_after,
    epoch,
    gaps,
    open_store,
    runs_between,
)
from vigil.harness import CLAUDE_CODE
from vigil.index.db import connect
from vigil.paths import config_path, fleet_path
from vigil.web.app import create_app

pytestmark = pytest.mark.usefixtures("proc_version")

SECRET = "placeholder-marker-9d1c"
PROMPT = f"Tidy the tests {SECRET}"
FULL_TOKEN = "full-token-placeholder-" + "6" * 16


def rows(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or fleet_path()
    if not path.exists():
        return []
    with contextlib.closing(open_store(path)) as conn:
        found = [dict(row) for row in conn.execute("SELECT * FROM audit ORDER BY seq")]
    return [row | {"targets": json.loads(row["targets"])} for row in found]


def said(path: Path | None = None) -> list[tuple[str, str]]:
    """The action and the outcome of each row."""
    return [(row["action"], row["outcome"]) for row in rows(path)]


# A row for each action, and none taken without one.


@dataclass
class World:
    """What an action is tried on: a session whose folder is `folder`, and a fake `claude`."""

    env: VigilEnv
    client: TestClient
    folder: Path

    def effects(self) -> tuple[object, ...]:
        """Everything an action could have changed."""
        calls = [argv for argv in claude_calls(self.env) if argv]
        files = sorted(path for path in self.folder.rglob("*"))
        conn = connect(self.env.index)
        reviews = conn.execute("SELECT count(*) FROM reviews").fetchone()[0]
        conn.close()
        return calls, files, config_path().read_text(), reviews


@pytest.fixture
def world(vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path) -> World:
    folder = tmp_path / "work"
    folder.mkdir()
    set_cwd(vigil_env, folder)
    install_claude(vigil_env, transcript=tmp_path / "unused.jsonl", link=None)
    return World(vigil_env, web_client, folder)


type Act = Callable[[], httpx.Response]


def _resume(world: World) -> Act:
    return lambda: world.client.post(f"/sessions/{NAMED}/resume")


def _restart(world: World) -> Act:
    transcript = start_in(world.env, world.folder)
    install_claude(world.env, transcript=transcript, link=LINK, live=background_live(world.folder))
    url = f"/sessions/{NAMED}/restart-remote"
    return lambda: world.client.post(url, data={"confirm": "yes"})


def _start(world: World) -> Act:
    form = {"folder": str(world.folder), "prompt": PROMPT, "confirm": "yes"}
    return lambda: world.client.post("/start", data=form)


def _review(world: World) -> Act:
    world.env.bin.install("claude", stdout=claude_result(structured_output=ANSWER))
    return lambda: world.client.post(f"/sessions/{NAMED}/review")


def _apply(world: World) -> Act:
    url = f"/reviews/{file_review(world.env, file_card('project_claude_md', 'Test.'))}"
    shown = before_hash(world.client.get(f"{url}/suggestions/0/change").text)
    return lambda: world.client.post(f"{url}/suggestions/0/apply", data={"before_hash": shown})


def _suggested(action: str) -> Callable[[World], Act]:
    def prepare(world: World) -> Act:
        review_id = flag_review(world.env, flag_card("--model", "opus"))
        return lambda: world.client.post(f"/reviews/{review_id}/suggestions/0/{action}")

    return prepare


SESSION = {"session": NAMED}
SUGGESTION = {**SESSION, "review": 1, "suggestion": 0}
ACTIONS: list[Any] = [
    pytest.param(_resume, "resume", SESSION, id="resume"),
    pytest.param(_restart, "restart-remote", SESSION, id="restart"),
    pytest.param(_start, "start", {"project": "work"}, id="start"),
    pytest.param(_review, "review", SESSION, id="review"),
    pytest.param(_apply, "apply", SUGGESTION, id="apply"),
    pytest.param(_suggested("resume"), "resume", SUGGESTION, id="resume-suggested"),
    pytest.param(_suggested("start-new"), "start", SUGGESTION, id="start-suggested"),
    pytest.param(_suggested("always-use"), "always-use", SUGGESTION, id="always-use"),
]


@pytest.mark.parametrize(("prepare", "action", "targets"), ACTIONS)
def test_each_action_writes_one_row(
    world: World, prepare: Callable[[World], Act], action: str, targets: dict[str, object]
) -> None:
    act = prepare(world)
    policy = policy_hash(web_state(world.client).config)
    before = world.effects()
    assert rows() == []
    answer = act()
    assert answer.status_code in (200, 202), answer.text
    if action == "review":
        wait_done(world.client)
    assert world.effects() != before
    [row] = rows()
    assert (row["seq"], row["actor"], row["action"]) == (1, "loopback", action)
    assert (row["outcome"], row["targets"], row["policy"]) == ("allowed", targets, policy)
    # The live view is off here: the row is kept, and nothing waits to be sent.
    with contextlib.closing(open_store(fleet_path())) as conn:
        assert batch_after(conn, 0) == []
        assert verify(conn).broken is None


@pytest.mark.parametrize(("prepare", "action", "targets"), ACTIONS)
def test_an_action_that_cannot_be_recorded_is_not_taken(
    world: World, prepare: Callable[[World], Act], action: str, targets: dict[str, object]
) -> None:
    act = prepare(world)
    fleet_path().mkdir(parents=True)  # no database can be opened there
    before = world.effects()
    answer = act()
    assert answer.status_code == 500
    body = answer.json()
    assert body["ok"] is False and "the audit log" in body["reason"]
    assert str(fleet_path().parent) not in body["reason"]
    assert world.effects() == before
    # The slot of a review was given back.
    assert web_state(world.client).review_slot.try_start()
    web_state(world.client).review_slot.finish()
    # And it works again once the log does.
    fleet_path().rmdir()
    assert act().status_code in (200, 202)
    if action == "review":
        wait_done(world.client)


def test_the_prompt_leaves_no_trace(world: World) -> None:
    with config_path().open("a") as config:
        config.write("\n[fleet]\nenabled = true\n")
    app = create_app(load_config(), start_watcher=False)
    client = TestClient(app, base_url=LOOPBACK_URL, headers={"Origin": LOOPBACK_URL})
    form = {"folder": str(world.folder), "prompt": PROMPT, "confirm": "yes"}
    assert client.post("/start", data=form).status_code == 200
    assert client.post("/start", data=form | {"prompt": f"-{SECRET}"}).status_code == 409
    assert said() == [("start", "allowed"), ("start", "refused")]
    assert [set(row["targets"]) for row in rows()] == [{"project"}, set()]
    with contextlib.closing(open_store(fleet_path())) as conn:
        assert len(batch_after(conn, 0)) == 2
        kept = "\n".join(conn.iterdump())
    for trace in (SECRET, hashlib.sha256(PROMPT.encode()).hexdigest(), str(world.folder)):
        assert trace not in kept


def test_a_refusal_and_a_failure_are_recorded(world: World, tmp_path: Path) -> None:
    install_claude(world.env, transcript=tmp_path / "unused.jsonl", link=None, bg_code=3)
    assert _resume(world)().status_code == 409
    assert said() == [("resume", "allowed"), ("resume", "failed")]
    set_cwd(world.env, tmp_path / "gone")
    assert _resume(world)().status_code == 409
    assert said()[2:] == [("resume", "refused")]
    # What names no session, or was not confirmed, is no action.
    assert world.client.post("/sessions/no-such-session/resume").status_code == 404
    assert world.client.post(f"/sessions/{NAMED}/restart-remote").status_code == 400
    assert len(rows()) == 3


def test_a_restart_that_cannot_start_again_is_a_failure(world: World) -> None:
    transcript = start_in(world.env, world.folder)
    live = background_live(world.folder)
    install_claude(world.env, transcript=transcript, link=LINK, live=live, bg_code=3)
    answer = world.client.post(f"/sessions/{NAMED}/restart-remote", data={"confirm": "yes"})
    assert answer.status_code == 409
    assert answer.json()["reason"].startswith("stopped, but could not start it again")
    assert said() == [("restart-remote", "allowed"), ("restart-remote", "failed")]


def test_reading_and_labels_write_no_row(world: World) -> None:
    for path in ("/", f"/sessions/{NAMED}", "/api/v1/sessions", "/live"):
        assert world.client.get(path).status_code == 200
    assert world.client.post(f"/sessions/{NAMED}/meta", data={"label": "x"}).status_code == 200
    assert not fleet_path().exists()


def test_the_commands_write_a_row_too(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "resume", NAMED, "--print")[0] == 0
    assert not fleet_path().exists()
    assert run(capsys, "resume", NAMED)[0] == 0
    world.env.bin.install("claude", stdout=claude_result(structured_output=ANSWER))
    assert run(capsys, "review", NAMED)[0] == 0
    assert said() == [("resume", "allowed"), ("review", "allowed")]
    assert {row["actor"] for row in rows()} == {"cli"}


@pytest.mark.parametrize("command", ["resume", "review"])
def test_a_command_that_cannot_be_recorded_does_nothing(
    world: World, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    fleet_path().mkdir(parents=True)
    before = world.effects()
    code, _, err = run(capsys, command, NAMED)
    assert code == 2 and "the audit log" in err
    assert world.effects() == before


# Who asked.


def remote(app: Any, **headers: str) -> TestClient:
    return TestClient(app, base_url=HUB_URL, client=("192.0.2.10", 50000), headers=headers)


def test_the_actor_is_a_name_and_never_the_token(world: World, tmp_path: Path) -> None:
    with config_path().open("a") as config:
        config.write(f'\n[server]\nallowed_hosts = ["{HUB_HOST}"]\n')
    unnamed = "un" + FULL_TOKEN
    add_token(tmp_path, FULL_TOKEN, "full", 'name = "phone"\n')
    app = create_app(load_config(), start_watcher=False)
    client = remote(app, Authorization=f"Bearer {FULL_TOKEN}")
    assert client.post(f"/sessions/{NAMED}/resume").status_code == 200
    browser = remote(app, Origin=HUB_URL)
    browser.post("/login", data={"token": FULL_TOKEN})
    browser.post(f"/sessions/{NAMED}/resume")
    # A script may not start a session with a prompt, and its try is recorded.
    form = {"folder": str(world.folder), "prompt": PROMPT, "confirm": "yes"}
    assert client.post("/start", data=form).status_code == 403
    assert [row["actor"] for row in rows()] == ["phone"] * len(rows())
    assert said()[-1] == ("start", "refused")

    second = tmp_path / "second"
    second.mkdir()
    add_token(second, unnamed, "full")
    app = create_app(load_config(), start_watcher=False)
    remote(app, Authorization=f"Bearer {unnamed}").post(f"/sessions/{NAMED}/resume")
    assert rows()[-1]["actor"] == "server.tokens[2]"
    browser = remote(app, Origin=HUB_URL)
    browser.post("/login", data={"token": unnamed})
    browser.post(f"/sessions/{NAMED}/resume")
    assert rows()[-1]["actor"] == "login"  # the cookie does not say which of the two
    with contextlib.closing(open_store(fleet_path())) as conn:
        assert FULL_TOKEN not in "\n".join(conn.iterdump())


def test_the_actor_behind_access_is_the_identity(world: World, access_keys: AccessKeys) -> None:
    with config_path().open("a") as config:
        config.write(
            f'\n[server]\nallowed_hosts = ["{HUB_HOST}"]\n[server.access]\n'
            f'team_domain = "{ACCESS_TEAM}"\naud = "{ACCESS_AUD}"\n'
            'emails = ["author@example.com"]\n'
        )
    app = create_app(load_config(), start_watcher=False, access_transport=CertsServer(access_keys))
    assertion = make_assertion(access_keys)
    client = remote(
        app,
        **{
            "Cf-Access-Jwt-Assertion": assertion,
            "X-Forwarded-For": "192.0.2.10",
            "Origin": HUB_URL,
        },
    )
    assert client.post(f"/sessions/{NAMED}/resume").status_code == 200
    [row] = rows()
    assert row["actor"] == "author@example.com"


def test_an_actor_is_cut_and_cleaned() -> None:
    assert clean_actor("a\x1b[2J\u202eb\u200d\n@example.com") == "a[2Jb@example.com"
    assert clean_actor("a/b\\c@example.com") == "a_b_c@example.com"
    assert len(clean_actor("x" * 500)) == 120
    assert clean_actor("\u202e \n") == "unknown"


def test_the_policy_hash_follows_the_settings() -> None:
    plain = policy_hash(Config())
    assert plain == policy_hash(Config(port=1))
    assert plain != policy_hash(Config(resume=ResumeConfig(default_flags=("--verbose",))))


# The chain.


@pytest.fixture
def chain(vigil_env: VigilEnv) -> AuditLog:
    """A log of five rows in `fleet_path()`."""
    made = AuditLog(lambda: open_store(fleet_path()), "desk", emit=True)
    for number in range(5):
        add(made, f"s{number + 1}")
    return made


def add(to: AuditLog, session: str) -> None:
    to.record("resume", "allowed", actor="loopback", policy="p", targets={"session": session})


def tamper(sql: str, *values: object) -> None:
    with contextlib.closing(sqlite3.connect(fleet_path())) as conn, conn:
        assert conn.execute(sql, values).rowcount == 1


def test_a_whole_chain_holds(chain: AuditLog, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "audit", "verify")
    assert code == 0
    assert f"5 rows, and the chain holds. Last hash: {rows()[-1]['hash']}" in out
    assert "does not show rows deleted from the end" in out


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("at", "2026-01-01T00:00:00.000000+00:00"),
        ("actor", "somebody\x1b[2J"),
        ("action", "apply"),
        ("targets", "{}"),
        ("policy", "q"),
        ("outcome", "refused"),
        ("prev_hash", "0"),
        ("hash", "0"),
        ("actor", b"\xff\x00"),
    ],
)
def test_a_row_edited_by_hand_breaks_the_chain_there(
    chain: AuditLog, capsys: pytest.CaptureFixture[str], column: str, value: object
) -> None:
    tamper(f"UPDATE audit SET {column} = ? WHERE seq = 3", value)
    code, out, _ = run(capsys, "audit", "verify")
    assert code == 1
    assert "Broken at row 3: it was changed" in out
    assert "The 2 rows before it hold." in out
    assert "\x1b" not in out


def test_an_edited_row_with_a_new_hash_breaks_the_next(
    chain: AuditLog, capsys: pytest.CaptureFixture[str]
) -> None:
    tamper("UPDATE audit SET actor = 'phone' WHERE seq = 3")
    with contextlib.closing(open_store(fleet_path())) as conn:
        row = conn.execute("SELECT * FROM audit WHERE seq = 3").fetchone()
        digest = audit._row_hash(row)
    tamper("UPDATE audit SET hash = ? WHERE seq = 3", digest)
    code, out, _ = run(capsys, "audit", "verify")
    assert code == 1 and "Broken at row 4: it does not follow the row before it" in out


@pytest.mark.parametrize("seq", [1, 3])
def test_a_row_deleted_before_the_end_is_missed(
    chain: AuditLog, capsys: pytest.CaptureFixture[str], seq: int
) -> None:
    tamper("DELETE FROM audit WHERE seq = ?", seq)
    code, out, _ = run(capsys, "audit", "verify")
    assert code == 1
    assert f"Broken at row {seq + 1}: row {seq} is missing before it" in out


def test_a_row_deleted_from_the_end_shows_only_beside_the_events(
    chain: AuditLog, capsys: pytest.CaptureFixture[str]
) -> None:
    last = rows()[-1]
    tamper("DELETE FROM audit WHERE seq = 5")
    assert run(capsys, "audit", "verify")[0] == 0  # the README says so
    with contextlib.closing(open_store(fleet_path())) as conn:
        _, event = batch_after(conn, 0)[-1]
    assert event.attrs["vigil.audit.seq"] == 5
    assert event.attrs["vigil.audit.hash"] == last["hash"]


def test_verify_creates_nothing(vigil_env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "audit", "verify")
    assert code == 0 and "No audit log" in out
    assert not fleet_path().exists()
    fleet_path().parent.mkdir(parents=True, exist_ok=True)
    fleet_path().write_text("not a database, but long enough to be looked at as one" * 50)
    assert run(capsys, "audit", "verify")[0] == 2


def test_rows_written_at_once_make_one_chain(vigil_env: VigilEnv) -> None:
    logs = [AuditLog(lambda: open_store(fleet_path()), "desk", emit=True) for _ in range(6)]

    def add_five(log: AuditLog) -> None:
        for _ in range(5):
            add(log, "s")

    threads = [threading.Thread(target=add_five, args=(log,)) for log in logs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with contextlib.closing(open_store(fleet_path())) as conn:
        found = verify(conn)
        assert (found.rows, found.broken) == (30, None)
        assert len(batch_after(conn, 0)) == 30


def test_a_row_and_its_event_are_stored_together(
    chain: AuditLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> int:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(audit, "append", full)
    with pytest.raises(AuditError, match="OperationalError"):
        add(chain, "s6")
    assert len(rows()) == 5


# The hub's copy.


def test_the_hub_holds_a_copy_and_writes_no_row(
    hub_env: HubEnv, sender_to_hub: EventSender, tmp_path: Path
) -> None:
    here = tmp_path / "desk.db"
    log = AuditLog(lambda: open_store(here), "desk", emit=True)
    add(log, "s1")
    log.record("start", "refused", actor="phone", policy="p", targets={"project": "work"})
    with contextlib.closing(open_store(here)) as conn:
        sender_to_hub.step(conn)
    assert (sender_to_hub.last_error, sender_to_hub.dropped_total) == (None, 0)
    at_hub = hub_env.data_dir / "fleet.db"
    with contextlib.closing(open_store(at_hub)) as conn:
        found = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        # An action is not a run, so it draws no lane.
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    assert [(e["machine"], e["name"], e["session"]) for e in found] == [
        ("desk", "audit.recorded", "s1"),
        ("desk", "audit.recorded", "audit"),
    ]
    kept = rows(here)
    for event, row in zip(found, kept, strict=True):
        attrs = json.loads(event["attrs"])
        assert attrs["vigil.audit.seq"] == row["seq"]
        assert attrs["vigil.audit.hash"] == row["hash"]
        assert attrs["vigil.audit.actor"] == row["actor"]
        assert attrs["vigil.audit.outcome"] == row["outcome"]
    assert json.loads(found[1]["attrs"])["vigil.project"] == "work"
    assert rows(at_hub) == []


def test_a_push_credential_speaks_for_its_own_machine_only(
    hub_env: HubEnv, hub_client_for: Callable[..., TestClient], tmp_path: Path
) -> None:
    here = tmp_path / "desk.db"
    add(AuditLog(lambda: open_store(here), "desk", emit=True), "s1")
    with contextlib.closing(open_store(here)) as conn:
        [(seq, event)] = batch_after(conn, 0)
        body = {"format": 1, "epoch": epoch(conn), "first_seq": seq, "events": [to_wire(event)]}
    at_hub = hub_env.data_dir / "fleet.db"
    laptop = hub_client_for(PUSH_LAPTOP)
    # To the other machine's address, and to its own with the other's name in the event.
    assert laptop.post("/ingest/desk/events", json=body).status_code == 403
    named = body | {"events": [to_wire(event) | {"machine": "desk"}]}
    assert laptop.post("/ingest/laptop/events", json=named).status_code == 422
    assert not at_hub.exists()
    # With the other machine's id, and no name, it is stored as its own and hides nothing.
    assert laptop.post("/ingest/laptop/events", json=body).status_code == 200
    assert hub_client_for(PUSH_DESK).post("/ingest/desk/events", json=body).status_code == 200
    with contextlib.closing(open_store(at_hub)) as conn:
        machines = [row["machine"] for row in conn.execute("SELECT machine FROM events")]
    assert sorted(machines) == ["desk", "laptop"]
    assert rows(at_hub) == []


def test_a_hub_keeps_no_log_of_its_own(hub_env: HubEnv) -> None:
    assert create_app(load_config()).state.vigil.audit is None


def test_the_event_id_is_the_rows(chain: AuditLog) -> None:
    with contextlib.closing(open_store(fleet_path())) as conn:
        ids = [event.id for _, event in batch_after(conn, 0)]
    assert ids == [
        event_id("desk", "claude-code", "audit", row["hash"], "audit.recorded") for row in rows()
    ]


# An action is no part of the run it was taken on.


type ActAt = Callable[[datetime], None]


@pytest.fixture
def act_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ActAt:
    """Records an action on session `s1` at a time, in the store that `fleet_db` has open."""
    log = AuditLog(lambda: open_store(tmp_path / "fleet.db"), "desk", emit=True)

    def record(at: datetime) -> None:
        monkeypatch.setattr(audit, "datetime", SimpleNamespace(now=lambda _: at))
        add(log, "s1")

    return record


def pauses(conn: sqlite3.Connection) -> list[tuple[datetime, datetime]]:
    start, end = T0, T0 + timedelta(hours=2)
    return [(gap.start, gap.end) for gap in gaps(conn, runs_between(conn, start, end), start, end)]


def test_an_action_on_an_ended_session_does_not_reopen_it(
    fleet_db: sqlite3.Connection, act_at: ActAt
) -> None:
    end = T0 + 5 * MINUTE
    append(fleet_db, [state_event("s1", T0, "running"), tool(T0), ended(end)])
    before = rolled(fleet_db), draw(fleet_db)
    act_at(T0 + 30 * MINUTE)
    assert pauses(fleet_db) == []
    assert (rolled(fleet_db), draw(fleet_db)) == before
    # Real work does, and the pause is up to it, not to the action.
    append(fleet_db, [tool(T0 + 60 * MINUTE), ended(T0 + 61 * MINUTE)])
    assert pauses(fleet_db) == [(end, T0 + 60 * MINUTE)]
    assert rolled(fleet_db)["states"] == {"running": 360.0}


def test_actions_on_one_session_are_events_of_their_own_and_draw_nothing(
    fleet_db: sqlite3.Connection, act_at: ActAt
) -> None:
    act_at(T0)
    act_at(T0)  # even at the same time
    events = [event for _, event in batch_after(fleet_db, 0)]
    assert [(event.session, event.run) for event in events] == [("s1", audit.NO_RUN)] * 2
    assert len({event.id for event in events}) == 2
    assert lanes_of(draw(fleet_db)) == {}
    for table in ("runs", "rollups"):
        assert fleet_db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("sweep", [sweep_hub, sweep_collector])
def test_retention_keeps_every_audit_event(
    fleet_db: sqlite3.Connection, act_at: ActAt, sweep: Callable[..., int]
) -> None:
    append(fleet_db, [tool(ago(400)), ended(ago(399))])
    act_at(ago(399.5))
    act_at(ago(398))
    if sweep is sweep_collector:
        assert sweep(fleet_db, sends=False) == 1
    else:
        assert sweep(fleet_db) == 1
    assert [name for name, _ in left(fleet_db)] == ["session.ended"]
    assert [at for _, at in left(fleet_db, audit.NO_RUN)] == [ago(399.5), ago(398)]


def test_an_event_that_is_not_of_a_run_never_has_the_id_of_one(
    fleet_db: sqlite3.Connection, act_at: ActAt, tmp_path: Path
) -> None:
    append(fleet_db, [tool(T0)])
    act_at(T0)
    log = AuditLog(lambda: open_store(tmp_path / "fleet.db"), "desk", emit=True)
    log.record("start", "refused", actor="phone", policy="p", targets={"project": "work"})
    totals = DriftTotals(CLAUDE_CODE, "desk", lambda: T0)
    totals.add(Counter({("2.1.312", "bad_line"): 1}))
    totals.flush(fleet_db, everything=True)
    stored = [event for _, event in batch_after(fleet_db, 0) if event.name in NOT_OF_A_RUN]
    # Both producers are here. A name added to NOT_OF_A_RUN needs its own here too.
    assert {event.name for event in stored} == NOT_OF_A_RUN
    real = {row["run"] for row in fleet_db.execute("SELECT run FROM runs")}
    assert real == {"s1"}
    assert not real & {event.run for event in stored}
