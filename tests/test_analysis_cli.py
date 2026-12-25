"""`vigil analyze` (analysis plan, Task 8): a session's report on the command line."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import vigil.commands.analyze
from tests.conftest import (
    ANALYSIS_PROJECT_DIR,
    COPY,
    LOOPBACK_URL,
    MAIN,
    VigilEnv,
    freeze_tree,
    thaw_tree,
)
from vigil import cli
from vigil.analysis import DETAIL_KEYS, analyze_session, summary_of
from vigil.analysis.render import render_session
from vigil.config import load_config
from vigil.harness.adapters import claude_code
from vigil.index.db import connect
from vigil.index.scanner import scan
from vigil.web.app import create_app

REPO = "/home/user/src/retro-repo"
"""The analysis fixtures' working folder."""
OLD = "7bf4d32d-3526-48a2-9532-46c8ec375e87"
"""A real 2.1.312 fixture: no hooks, interrupts, compactions or pull requests recorded."""
HOSTILE = "66666666-6666-4666-8666-666666666666"


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def env(vigil_env: VigilEnv, analysis_home: Path) -> VigilEnv:
    """`vigil_env` with the analysis fixtures in its (frozen) Claude home; each command scans."""
    return vigil_env


@pytest.fixture
def api(env: VigilEnv) -> Iterator[TestClient]:
    """The web service over the same index, to compare `--json` with what the API serves."""
    conn = connect(env.index)
    scan(conn, claude_code(env.claude_home))
    conn.close()
    app = create_app(load_config(), conn_factory=lambda: connect(env.index), start_watcher=False)
    with TestClient(app, base_url=LOOPBACK_URL, headers={"Origin": LOOPBACK_URL}) as client:
        yield client


def picked(out: str) -> str:
    """The session id a JSON report is of."""
    found: str = json.loads(out)["session_id"]
    return found


def test_analyze_json(
    env: VigilEnv, api: TestClient, analysis_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "analyze", MAIN, "--json")
    assert (code, err) == (0, "")
    body = json.loads(out)
    assert body == api.get(f"/api/v1/sessions/{MAIN}/analysis").json()
    assert body == summary_of(analyze_session(analysis_home / f"{MAIN}.jsonl"))
    assert not set(DETAIL_KEYS) & set(body)


def test_analyze_full(
    env: VigilEnv, api: TestClient, analysis_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run(capsys, "analyze", MAIN[:8], "--full", "--json")
    assert code == 0
    body = json.loads(out)
    assert set(DETAIL_KEYS) <= set(body)
    assert body == api.get(f"/api/v1/sessions/{MAIN}/analysis?detail=full").json()
    assert body == analyze_session(analysis_home / f"{MAIN}.jsonl")


def test_analyze_full_needs_json(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "analyze", MAIN, "--full")
    assert (code, out) == (2, "")
    assert "--full" in err


def line_of(text: str, label: str) -> str:
    """The line of `text` that starts with `label`."""
    found = [line for line in text.splitlines() if line.startswith(label)]
    assert len(found) == 1, (label, text)
    return found[0]


def test_analyze_text(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "analyze", MAIN)
    assert (code, err) == (0, "")
    assert "17 turns" in out
    assert "LEAK-MARKER" not in out
    assert len(out.splitlines()) <= 40
    assert "not recorded" not in line_of(out, "Hooks")
    for label in ("Permissions", "Interrupts", "Compactions", "Pull requests", "Reported cost"):
        assert "not recorded" not in line_of(out, label), label
    assert "example-org/example-repo#7" in line_of(out, "Pull requests")
    assert "$1.50" in line_of(out, "Reported cost")

    code, out, err = run(capsys, "analyze", OLD)
    assert (code, err) == (0, "")
    assert "not recorded" in line_of(out, "Hooks")
    for label in ("Interrupts", "Compactions", "Pull requests"):
        assert "not recorded" in line_of(out, label), label
    assert len(out.splitlines()) <= 40


def test_last(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "analyze", "--last", "--json")
    assert (code, err) == (0, "")
    assert picked(out) == COPY


def test_last_exclude(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(
        capsys, "analyze", "--last", "--cwd", REPO, "--exclude", "55555555", "--json"
    )
    assert code == 0
    assert picked(out) == MAIN
    # A full id works too, an unknown one is ignored, and both may be given.
    code, out, _ = run(
        capsys, "analyze", "--last", "--cwd", REPO, "--exclude", COPY, "--exclude", "zz", "--json"
    )
    assert (code, picked(out)) == (0, MAIN)
    # Excluding every session of the folder leaves nothing.
    code, out, err = run(
        capsys, "analyze", "--last", "--cwd", REPO, "--exclude", COPY, "--exclude", MAIN
    )
    assert (code, out) == (1, "")
    assert REPO in err


def test_last_cwd_exact(
    env: VigilEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out, err = run(capsys, "analyze", "--last", "--cwd", REPO, "--json")
    assert (code, err) == (0, "")
    assert picked(out) == COPY
    # Made absolute (not resolved) against the current folder.
    monkeypatch.chdir("/")
    code, out, err = run(capsys, "analyze", "--last", "--cwd", REPO.lstrip("/"), "--json")
    assert (code, err, picked(out)) == (0, "", COPY)


def test_last_cwd_project_fallback(
    env: VigilEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str | None] = []

    def project_for(cwd: str | None) -> tuple[str, str]:
        asked.append(cwd)
        return REPO, "retro-repo"

    monkeypatch.setattr(vigil.commands.analyze, "project_for", project_for)
    code, out, err = run(capsys, "analyze", "--last", "--cwd", f"{REPO}/src/deep", "--json")
    assert code == 0
    assert picked(out) == COPY
    assert asked == [f"{REPO}/src/deep"]
    assert err == (f"No session in {REPO}/src/deep; showing the newest of project retro-repo.\n")
    # The notice is on standard error in text mode too, and the report on standard output.
    code, out, err = run(capsys, "analyze", "--last", "--cwd", f"{REPO}/src/deep")
    assert code == 0
    assert err.startswith(f"No session in {REPO}/src/deep;")
    assert "No session in" not in out


def test_last_no_match(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    """Review Focus 5: a folder vigil has never seen."""
    code, out, err = run(capsys, "analyze", "--last", "--cwd", "/nowhere")
    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1
    assert "/nowhere" in err


def test_unknown_id(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "analyze", "nothing")
    assert (code, out) == (1, "")
    assert "'nothing'" in err


def test_transcript_gone(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    run(capsys, "scan")
    thaw_tree(env.claude_home)
    next(env.claude_home.rglob(f"{MAIN}.jsonl")).unlink()
    freeze_tree(env.claude_home)
    code, out, err = run(capsys, "analyze", MAIN, "--json")
    assert (code, out) == (1, "")
    assert "cannot be read" in err


@pytest.mark.parametrize(
    "argv",
    [
        [MAIN, "--last"],
        [],
        ["--cwd", REPO],
    ],
)
def test_id_and_last_conflict(
    env: VigilEnv, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["analyze", *argv])
    assert raised.value.code == 2


@pytest.mark.parametrize("extra", [["--cwd", REPO], ["--exclude", COPY]])
def test_last_options_need_last(
    env: VigilEnv, capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    code, out, err = run(capsys, "analyze", MAIN, *extra)
    assert (code, out) == (2, "")
    assert extra[0] in err


def record(kind: str, uuid: str, at: str, **fields: Any) -> str:
    return json.dumps(
        {
            "parentUuid": None,
            "isSidechain": False,
            "type": kind,
            "uuid": uuid,
            "timestamp": at,
            "cwd": "/home/user/src/hostile-repo",
            "sessionId": HOSTILE,
            "version": "2.1.325",
            **fields,
        }
    )


def test_hostile_name_in_text(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    hostile = "Bash\x1b[2J\x1b]0;title\x07‮evil\n" + "x" * 10_000
    usage = {
        "input_tokens": 1,
        "output_tokens": 2,
        "cache_creation_input_tokens": 3,
        "cache_read_input_tokens": 4,
    }
    lines = [
        record(
            "user",
            "p1",
            "2026-11-19T09:00:00.000Z",
            message={"role": "user", "content": "LEAK-MARKER prompt"},
            promptSource="typed",
        ),
        record(
            "assistant",
            "a1",
            "2026-11-19T09:00:01.000Z",
            message={
                "model": "claude-\x1b[31mred",
                "id": "msg_H1",
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "toolu_H1", "name": hostile, "input": {}}],
                "stop_reason": "tool_use",
                "usage": usage,
            },
        ),
        record(
            "user",
            "r1",
            "2026-11-19T09:00:02.000Z",
            message={
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_H1", "content": "LEAK-MARKER"}
                ],
            },
        ),
    ]
    thaw_tree(env.claude_home)
    path = env.claude_home / "projects" / ANALYSIS_PROJECT_DIR / f"{HOSTILE}.jsonl"
    path.write_text("".join(line + "\n" for line in lines))
    freeze_tree(env.claude_home)
    code, out, err = run(capsys, "analyze", HOSTILE)
    assert (code, err) == (0, "")
    assert "Bash" in out
    for bad in ("\x1b", "\x07", "‮", "LEAK-MARKER"):
        assert bad not in out
    assert all(len(line) <= 200 for line in out.splitlines())
    assert len(out.splitlines()) <= 40


def test_render_bounded(analysis_home: Path) -> None:
    """A large session (many tools, subagents, skills and slash commands) still fits on one
    screen: at most 40 lines, none longer than 200 characters."""
    report = summary_of(analyze_session(analysis_home / f"{MAIN}.jsonl"))
    tool = report["tools"]["by_name"]["Bash"]
    report["tools"]["by_name"] = {f"tool-{n}-" + "y" * 300: tool for n in range(60)}
    agent = report["subagents"]["agents"][0]
    report["subagents"]["agents"] = [agent] * 50
    report["subagents"]["by_type"] = {f"type-{n}": 1 for n in range(50)}
    report["prompts"]["slash_commands"] = {f"/cmd-{n}": n for n in range(50)}
    report["turns"]["by_model"] = {
        f"model-{n}": report["turns"]["by_model"]["claude-opus-5-5"] for n in range(30)
    }
    report["hooks"]["by_hook"] = report["hooks"]["by_hook"] * 40
    report["outcomes"]["pull_requests"] = report["outcomes"]["pull_requests"] * 40
    text = render_session(report)
    assert len(text.splitlines()) <= 40
    assert all(len(line) <= 200 for line in text.splitlines())


# `vigil analyze --project` (analysis plan, Task 10).
from datetime import UTC, datetime, timedelta  # noqa: E402

SINCE = "2026-11-01"
"""A window start before everything the analysis fixtures record."""
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """`vigil analyze` takes `NOW` for now."""
    monkeypatch.setattr(vigil.commands.analyze, "_now", lambda: NOW)
    return NOW


def project_json(out: str) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(out)
    assert set(found) >= {"project_key", "sessions", "totals", "by_day"}
    return found


def test_project_json_matches_api(
    env: VigilEnv, api: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "analyze", "--project", REPO, "--since", SINCE, "--json")
    assert (code, err) == (0, "")
    body = project_json(out)
    assert [row["session_id"] for row in body["sessions"]] == [MAIN, COPY]
    assert body["totals"]["turns"]["total"] == 18
    response = api.get("/api/v1/analysis", params={"project": REPO, "since": SINCE})
    assert response.status_code == 200, response.text
    assert body == response.json()


def test_project_by_label(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    for label in ("retro-repo", "RETRO-Repo"):
        code, out, err = run(capsys, "analyze", "--project", label, "--since", SINCE, "--json")
        assert (code, err) == (0, "")
        assert project_json(out)["project_key"] == REPO


def write_session(env: VigilEnv, session_id: str, cwd: str) -> None:
    """A one-prompt transcript in folder `cwd`, put into the (frozen) Claude home."""
    line = record(
        "user",
        "q1",
        "2026-11-19T09:00:00.000Z",
        message={"role": "user", "content": "LEAK-MARKER prompt"},
        promptSource="typed",
    ).replace("/home/user/src/hostile-repo", cwd)
    line = line.replace(HOSTILE, session_id)
    thaw_tree(env.claude_home)
    folder = env.claude_home / "projects" / cwd.replace("/", "-")
    folder.mkdir(exist_ok=True)
    (folder / f"{session_id}.jsonl").write_text(line + "\n")
    freeze_tree(env.claude_home)


def test_project_ambiguous_label(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    """Review Focus 5: a label two projects share names both keys, and nothing is reported."""
    other = "/home/user/work/retro-repo"
    write_session(env, "88888888-8888-4888-8888-888888888888", other)
    code, out, err = run(capsys, "analyze", "--project", "Retro-Repo", "--json")
    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1
    assert REPO in err
    assert other in err
    # A key still names its project exactly.
    code, out, _ = run(capsys, "analyze", "--project", other, "--since", SINCE, "--json")
    assert code == 0
    assert project_json(out)["project_key"] == other


def test_project_unknown(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    """Review Focus 5: a project vigil has never seen."""
    code, out, err = run(capsys, "analyze", "--project", "nosuch")
    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1
    assert "'nosuch'" in err


def test_project_cwd(
    env: VigilEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out, err = run(capsys, "analyze", "--project", "--cwd", REPO, "--since", SINCE, "--json")
    assert (code, err) == (0, "")
    assert project_json(out)["project_key"] == REPO

    asked: list[str | None] = []

    def project_for(cwd: str | None) -> tuple[str, str]:
        asked.append(cwd)
        return REPO, "retro-repo"

    # Not `monkeypatch.undo()`: that would also undo the `HOME` and XDG folders of `env`.
    with monkeypatch.context() as patched:
        patched.setattr(vigil.commands.analyze, "project_for", project_for)
        patched.chdir("/")
        code, out, _ = run(
            capsys, "analyze", "--project", "--cwd", "home/user/src/retro-repo/src",
            "--since", SINCE,
        )  # fmt: skip
    assert code == 0
    assert asked == [f"{REPO}/src"]  # made absolute
    assert MAIN[:8] in out

    code, out, err = run(capsys, "analyze", "--project", "--cwd", "/nowhere")
    assert (code, out) == (1, "")
    assert len(err.splitlines()) == 1
    assert "/nowhere" in err


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        (["--project"], "--project"),
        (["--project", REPO, "--cwd", REPO], "--project"),
        (["--project", REPO, "--full", "--json"], "--full"),
        (["--project", REPO, "--exclude", MAIN], "--exclude"),
        ([MAIN, "--since", "14d"], "--since"),
        (["--last", "--until", "1d"], "--until"),
    ],
)
def test_project_options(
    env: VigilEnv, capsys: pytest.CaptureFixture[str], argv: list[str], named: str
) -> None:
    code, out, err = run(capsys, "analyze", *argv)
    assert (code, out) == (2, "")
    assert named in err


def test_project_conflicts_with_session(env: VigilEnv) -> None:
    for argv in ([MAIN, "--project", REPO], ["--last", "--project", REPO]):
        with pytest.raises(SystemExit) as raised:
            cli.main(["analyze", *argv])
        assert raised.value.code == 2


def test_project_since_forms(
    env: VigilEnv, clock: datetime, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv, since in (
        ([], clock - timedelta(days=14)),
        (["--since", "36h"], clock - timedelta(hours=36)),
        (["--since", "2026-11-20"], datetime(2026, 11, 20, tzinfo=UTC)),
        (["--since", "2026-11-20T11:00:00+01:00"], datetime(2026, 11, 20, 10, tzinfo=UTC)),
    ):
        code, out, err = run(capsys, "analyze", "--project", REPO, *argv, "--json")
        assert (code, err) == (0, ""), argv
        body = project_json(out)
        assert datetime.fromisoformat(body["since"]) == since, argv
        assert body["until"] is None
    # Both sessions overlap a window from 10:00; only MAIN's last exchanges and COPY's own fall
    # in one from 10:01:40 to 10:30.
    code, out, _ = run(
        capsys,
        "analyze",
        "--project",
        REPO,
        "--since",
        "2026-11-20T10:01:40Z",
        "--until",
        "2026-11-20T10:30:00Z",
        "--json",
    )
    body = project_json(out)
    assert code == 0
    assert datetime.fromisoformat(body["until"]) == datetime(2026, 11, 20, 10, 30, tzinfo=UTC)
    assert body["totals"]["turns"]["total"] == 8


@pytest.mark.parametrize(
    "argv",
    [
        ["--since", "soon"],
        ["--since", "0d"],
        ["--since", ""],
        ["--until", "yesterday"],
        ["--since", "2026-11-20", "--until", "2026-11-19"],
    ],
)
def test_project_bad_since(
    env: VigilEnv, clock: datetime, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    code, out, err = run(capsys, "analyze", "--project", REPO, *argv)
    assert (code, out) == (2, "")
    assert len(err.splitlines()) == 1


def test_project_text(env: VigilEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "analyze", "--project", REPO, "--since", SINCE)
    assert (code, err) == (0, "")
    assert "LEAK-MARKER" not in out
    lines = out.splitlines()
    main = line_of(out, _local(MAIN))
    copy = [line for line in lines if MAIN[:8] not in line and COPY[:8] in line]
    assert len(copy) == 1
    assert "#7" in main
    assert "$1.50" in main
    assert "not recorded" in copy[0]  # COPY records no pull request link and no cost
    totals = line_of(out, "Totals")
    assert "18 turns (9 copied turns counted once)" in totals
    assert "5 prompts from the author (6 in all)" in totals
    assert "pull requests #7" in totals
    assert any(line.strip().startswith("2026-11-20  2 sessions") for line in lines)
    assert all(len(line) <= 200 for line in lines)


def _local(session_id: str) -> str:
    """The start of MAIN's table row: its start time in local time, as the table prints it."""
    started = (datetime(2026, 11, 20, 10, 0, tzinfo=UTC)).astimezone()
    return started.strftime("%Y-%m-%d %H:%M:%S") + "  " + session_id[:8]
