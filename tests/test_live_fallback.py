"""Resume, restart, and start when `claude agents --json` fails: Claude Code's registry is asked,
and when it cannot tell either, nothing starts until the author says so."""

import io
import json
import os
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import VigilEnv
from tests.test_api import (  # noqa: F401
    CLAUDE_BG,
    LINK,
    NAMED,
    remote_client,  # a fixture, used by name
    start_in,
    started,
)
from tests.test_commands import run, set_cwd
from tests.test_peers import HANDMADE, Machines, machines, peer_b_review  # noqa: F401
from tests.test_review_web import flag_card, flag_review
from vigil.fleet.store import open_store
from vigil.harness.claude.cli import registry_session
from vigil.harness.claude.live import session_entries
from vigil.paths import fleet_path
from vigil.resume import LIVE_UNKNOWN

RESUME = f"/sessions/{NAMED}/resume"
RESTART = f"/sessions/{NAMED}/restart-remote"
YES = {"confirm_unknown": "yes"}


def own_start() -> int:
    stat = Path(f"/proc/{os.getpid()}/stat").read_text()
    return int(stat.rpartition(")")[2].split()[19])


def register(home: Path, session_id: str, *, pid: int | None = None, **fields: object) -> Path:
    """A registry file naming `session_id` for a running process (this one unless `pid`)."""
    folder = home / "sessions"
    folder.mkdir(exist_ok=True)
    pid = os.getpid() if pid is None else pid
    path = folder / f"{pid}.json"
    data: Mapping[str, object] = {"pid": pid, "sessionId": session_id, **fields}
    path.write_text(json.dumps(data))
    return path


def empty_registry(home: Path) -> None:
    (home / "sessions").mkdir(exist_ok=True)


def torn_registry(home: Path) -> None:
    """A registry with a running process's file that does not parse."""
    empty_registry(home)
    (home / "sessions" / f"{os.getpid()}.json").write_text('{"sessionId": ')


def probe_fails(env: VigilEnv) -> None:
    """A `claude` that reports `--bg` and `agents`, and prints no JSON when asked who is live."""
    env.bin.install("claude", stdout=CLAUDE_BG)


def bg_calls(env: VigilEnv) -> list[list[str]]:
    return [c.argv for c in env.bin.calls("claude") if c.argv[:1] in (["--bg"], ["stop"])]


def audit_rows() -> list[tuple[str, str]]:
    conn = open_store(fleet_path())
    rows = [(row[0], row[1]) for row in conn.execute("SELECT action, outcome FROM audit")]
    conn.close()
    return rows


# What the registry says, on its own.


def test_session_entries_tell_not_listed_from_could_not_read(claude_home: Path) -> None:
    def entries() -> list[dict[str, object]] | None:
        return session_entries(claude_home, NAMED, sleep=lambda seconds: None)

    assert entries() is None  # no registry folder is not an answer
    empty_registry(claude_home)
    assert entries() == []
    register(claude_home, HANDMADE)
    assert entries() == []  # read, and it is not listed
    path = register(claude_home, NAMED)
    assert entries() == [{"pid": os.getpid(), "sessionId": NAMED}]
    path.write_text('{"sessionId": ')  # torn
    assert entries() is None
    path.write_text('{"pid": 1}')  # not a registry object
    assert entries() is None
    path.unlink()
    path.mkdir()  # cannot be read
    assert entries() is None


def test_session_entries_skip_processes_that_are_gone(claude_home: Path) -> None:
    gone = 2**22 + 1  # above the largest pid Linux gives out
    register(claude_home, NAMED, pid=gone)
    (claude_home / "sessions" / f"{gone + 1}.json").write_text("{")
    register(claude_home, NAMED, procStart=str(own_start() + 1))  # the pid was reused
    assert session_entries(claude_home, NAMED) == []


def test_a_session_found_is_live_whatever_else_cannot_be_read(claude_home: Path) -> None:
    register(claude_home, NAMED)
    (claude_home / "sessions" / f"{os.getppid()}.json").write_text("{")
    found = session_entries(claude_home, NAMED, sleep=lambda seconds: None)
    assert found is not None and len(found) == 1


def test_registry_kind_defaults_to_interactive() -> None:
    def kind(*entries: dict[str, object]) -> str | None:
        found = registry_session([{"sessionId": NAMED, **entry} for entry in entries])
        return None if found is None else found.kind

    assert kind() is None
    assert kind({}) == "interactive"
    assert kind({"kind": "bg"}) == "background"
    assert kind({"kind": "bg"}, {"kind": "interactive"}) == "interactive"


# The web, on this machine.


def test_probe_fails_and_the_registry_lists_it_as_live(
    vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path
) -> None:
    start_in(vigil_env, tmp_path)
    probe_fails(vigil_env)
    register(vigil_env.claude_home, NAMED, kind="interactive")
    response = web_client.post(RESUME, data=YES)  # a yes never overrides what is known
    assert response.status_code == 409
    assert response.json()["reason"].startswith("already open in a terminal")
    assert "unknown" not in response.json()

    register(vigil_env.claude_home, NAMED, kind="bg")
    response = web_client.post(RESUME)
    assert response.status_code == 200, response.text
    assert response.json()["attach"] == f"claude attach {NAMED[:8]}"
    assert started(vigil_env) == []  # attached to, not started again


def test_probe_fails_and_the_registry_does_not_list_it(
    vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path
) -> None:
    start_in(vigil_env, tmp_path)
    probe_fails(vigil_env)
    empty_registry(vigil_env.claude_home)
    response = web_client.post(RESUME)
    assert response.status_code == 200, response.text
    assert started(vigil_env) == [["--bg", "--resume", NAMED, "--remote-control"]]


@pytest.mark.parametrize("registry", ["missing", "torn"])
def test_probe_fails_and_the_registry_cannot_be_read(
    vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path, registry: str
) -> None:
    start_in(vigil_env, tmp_path)
    probe_fails(vigil_env)
    if registry == "torn":
        torn_registry(vigil_env.claude_home)
    for data in ({}, {"confirm_unknown": "no"}, {"confirm_unknown": ""}):
        response = web_client.post(RESUME, data=data)
        assert response.status_code == 409
        assert response.json() == {
            "ok": False,
            "reason": LIVE_UNKNOWN,
            "restartable": False,
            "unknown": True,
        }
    assert bg_calls(vigil_env) == []
    assert audit_rows() == [("resume", "refused")] * 3

    response = web_client.post(RESUME, data=YES)
    assert response.status_code == 200, response.text
    assert started(vigil_env) == [["--bg", "--resume", NAMED, "--remote-control"]]
    assert audit_rows()[-1] == ("resume", "allowed")


def test_other_refusals_come_before_the_question(
    vigil_env: VigilEnv, web_client: TestClient
) -> None:
    probe_fails(vigil_env)  # the fixtures' folders do not exist
    response = web_client.post(RESUME)
    assert response.status_code == 409
    assert "folder no longer exists" in response.json()["reason"]
    assert "unknown" not in response.json()


def test_the_pages_ask_with_a_second_post(web_client: TestClient) -> None:
    page = web_client.get("/").text
    assert "data.unknown === true" in page and 'confirm_unknown: "yes"' in page


# Restart with Remote Control.


def stopping_claude(env: VigilEnv, registry_file: Path, *, stop_code: int = 0) -> None:
    """As `probe_fails`, and `stop` removes `registry_file` when it succeeds."""
    probe_fails(env)
    script = env.bin.directory / "claude"
    log = env.bin.directory / ".calls" / "claude.jsonl"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(log)!r}, 'a') as out:\n"
        "    out.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}) + '\\n')\n"
        "if sys.argv[1:2] == ['stop']:\n"
        f"    if {stop_code} == 0 and os.path.exists({str(registry_file)!r}):\n"
        f"        os.remove({str(registry_file)!r})\n"
        f"    sys.exit({stop_code})\n"
        f"print({CLAUDE_BG!r}, end='')\n"
    )


def test_restart_stops_a_session_the_registry_lists(
    vigil_env: VigilEnv,
    remote_client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    start_in(vigil_env, tmp_path)
    path = register(vigil_env.claude_home, NAMED, kind="bg")
    stopping_claude(vigil_env, path)
    response = remote_client.post(RESTART, data={"confirm": "yes"})
    assert response.status_code == 200, response.text
    assert bg_calls(vigil_env) == [
        ["stop", NAMED[:8]],
        ["--bg", "--resume", NAMED, "--remote-control"],
    ]


def test_restart_asks_when_it_cannot_tell(
    vigil_env: VigilEnv,
    remote_client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    start_in(vigil_env, tmp_path)
    stopping_claude(vigil_env, tmp_path / "none")
    response = remote_client.post(RESTART, data={"confirm": "yes"})
    assert response.status_code == 409
    assert response.json()["unknown"] is True and response.json()["reason"] == LIVE_UNKNOWN
    assert remote_client.post(RESTART, data=YES).status_code == 400  # confirm=yes still needed
    assert bg_calls(vigil_env) == []

    response = remote_client.post(RESTART, data={"confirm": "yes", **YES})
    assert response.status_code == 200, response.text
    assert bg_calls(vigil_env) == [
        ["stop", NAMED[:8]],
        ["--bg", "--resume", NAMED, "--remote-control"],
    ]


def test_restart_when_it_cannot_tell_starts_nothing_if_the_stop_fails(
    vigil_env: VigilEnv,
    remote_client: TestClient,  # noqa: F811
    tmp_path: Path,
) -> None:
    start_in(vigil_env, tmp_path)
    stopping_claude(vigil_env, tmp_path / "none", stop_code=1)
    response = remote_client.post(RESTART, data={"confirm": "yes", **YES})
    assert response.status_code == 409
    assert response.json()["reason"] == "could not stop the session; nothing was restarted"
    assert bg_calls(vigil_env) == [["stop", NAMED[:8]]]


# Review suggestions, and a new session.


def test_suggestion_resume_asks_and_a_new_session_does_not(
    vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path
) -> None:
    start_in(vigil_env, tmp_path)
    probe_fails(vigil_env)
    review_id = flag_review(vigil_env, flag_card("--model", "opus"))
    base = f"/reviews/{review_id}/suggestions/0"
    response = web_client.post(f"{base}/resume")
    assert response.status_code == 409 and response.json()["unknown"] is True
    assert bg_calls(vigil_env) == []
    assert web_client.post(f"{base}/resume", data=YES).status_code == 200
    assert len(bg_calls(vigil_env)) == 1
    # A new session has no id yet, so there is nothing that could be running twice.
    assert web_client.post(f"{base}/start-new").status_code == 200
    response = web_client.post(
        "/start", data={"folder": str(tmp_path), "prompt": "hello", "confirm": "yes"}
    )
    assert response.status_code == 200, response.text
    assert len(bg_calls(vigil_env)) == 3


# `vigil resume`.


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def cli_setup(env: VigilEnv, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "scan")
    set_cwd(env, NAMED, tmp_path)
    probe_fails(env)


def test_cli_without_a_terminal_refuses(
    vigil_env: VigilEnv,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli_setup(vigil_env, tmp_path, capsys)
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))  # piped: not a person's answer
    code, _, err = run(capsys, "resume", NAMED)
    assert code == 2 and LIVE_UNKNOWN in err
    assert bg_calls(vigil_env) == []


@pytest.mark.parametrize("answer", ["\n", "n\n", "", "yeah\n"])
def test_cli_starts_nothing_without_a_yes(
    vigil_env: VigilEnv,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    cli_setup(vigil_env, tmp_path, capsys)
    monkeypatch.setattr(sys, "stdin", Terminal(answer))
    code, _, err = run(capsys, "resume", NAMED)
    assert code == 2 and "Resume anyway? [y/N]" in err
    assert bg_calls(vigil_env) == []
    assert audit_rows() == [("resume", "refused")]


def test_cli_goes_on_after_a_yes(
    vigil_env: VigilEnv,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli_setup(vigil_env, tmp_path, capsys)
    monkeypatch.setattr(sys, "stdin", Terminal("y\n"))
    code, _, _ = run(capsys, "resume", NAMED)
    assert code == 0
    assert started(vigil_env) == [["--bg", "--resume", NAMED, "--remote-control"]]


def test_cli_uses_the_registry_and_print_warns(
    vigil_env: VigilEnv, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_setup(vigil_env, tmp_path, capsys)
    code, out, err = run(capsys, "resume", NAMED, "--print")
    assert code == 0 and LIVE_UNKNOWN in err and "Start:" in out

    register(vigil_env.claude_home, NAMED, kind="interactive")
    code, _, err = run(capsys, "resume", NAMED)
    assert code == 2 and "already open in a terminal" in err

    shutil.rmtree(vigil_env.claude_home / "sessions")
    empty_registry(vigil_env.claude_home)
    code, _, err = run(capsys, "resume", NAMED)
    assert code == 0 and LIVE_UNKNOWN not in err
    assert len(bg_calls(vigil_env)) == 1


# Forwarded by a peer. peer-b's Claude home holds its registry.


def peer_home(machines: Machines) -> Path:  # noqa: F811
    return machines.env.claude_home.parent / "peer_b_home"


def forwarded(machines: Machines, action: str) -> str:  # noqa: F811
    return f"/peers/peer-b/sessions/{HANDMADE}/{action}"


def test_forwarded_resume_the_registry_lists(machines: Machines) -> None:  # noqa: F811
    probe_fails(machines.env)
    register(peer_home(machines), HANDMADE, kind="interactive")
    response = machines.laptop.post(forwarded(machines, "resume"), data=YES)
    assert response.status_code == 409
    assert response.json()["reason"].startswith("peer-b: already open in a terminal")
    assert bg_calls(machines.env) == []


def test_forwarded_resume_the_registry_does_not_list(machines: Machines) -> None:  # noqa: F811
    probe_fails(machines.env)
    response = machines.laptop.post(forwarded(machines, "resume"))
    assert response.status_code == 200, response.text
    assert len(bg_calls(machines.env)) == 1


def test_forwarded_requests_ask_when_the_peer_cannot_tell(machines: Machines) -> None:  # noqa: F811
    probe_fails(machines.env)
    (peer_home(machines) / "sessions").rmdir()
    laptop = machines.laptop
    for action, data in (("resume", {}), ("restart-remote", {"confirm": "yes"})):
        response = laptop.post(forwarded(machines, action), data=data)
        assert response.status_code == 409, action
        assert response.json() == {
            "ok": False,
            "reason": f"peer-b: {LIVE_UNKNOWN}",
            "restartable": False,
            "unknown": True,
        }
    review_id = peer_b_review(machines, flag_card("--model", "opus"))
    suggestion = f"/peers/peer-b/reviews/{review_id}/suggestions/0/resume"
    response = laptop.post(suggestion)
    assert response.status_code == 409 and response.json()["unknown"] is True
    assert bg_calls(machines.env) == []

    assert laptop.post(forwarded(machines, "resume"), data=YES).status_code == 200
    response = laptop.post(forwarded(machines, "restart-remote"), data={"confirm": "yes", **YES})
    assert response.status_code == 200, response.text
    assert laptop.post(suggestion, data=YES).status_code == 200
    assert [argv[0] for argv in bg_calls(machines.env)] == ["--bg", "stop", "--bg", "--bg"]
