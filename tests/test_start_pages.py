"""Starting a new session from a handed-over prompt (`vigil.web.start_pages`, `plan_start_new`
with a prompt). Only fakes on PATH are ever run: the fake `claude`, `tmux` and terminals record
their argv and cwd. Every refusal is checked to launch nothing."""

import logging
import sqlite3
from collections.abc import Iterator
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from tests.conftest import FakeBin, HubEnv, VigilEnv
from tests.test_api import (
    LINK,
    NEW_BG,
    REMOTE_URL,
    TOKEN,
    install_claude,
    remote_client,  # noqa: F401 - a fixture, used by name
)
from tests.test_hub_mode import local
from tests.test_resume import ALL_CAPS, NEW_ID, OLD_CAPS, RC
from vigil.config import ResumeConfig
from vigil.index.db import connect
from vigil.resume import (
    PROMPT_MAX,
    ResumeRefused,
    check_prompt,
    execute,
    plan_start_new,
    shown_command,
)
from vigil.web.auth import Grant
from vigil.web.security import ACCESS_KEY, GRANT_KEY
from vigil.web.start_pages import (
    PAGE_HEADERS,
    DropStartQuery,
    drop_start_queries,
    from_a_browser,
)

pytestmark = pytest.mark.usefixtures("proc_version")

NAMED = "e47d2def-0bb3-4d50-9f9c-8e38e4cdcfba"
"""A fixture session; the tests move it to a folder under tmp and give it `PROJECT`."""
PROJECT = "example.com/placeholder/start-repo"
SECRET = "placeholder-marker-7f3a"
"""Put in prompts to check that a prompt never reaches a log line, a refusal or the index."""
PROMPT = f"""Fix the build; then run `make check` && echo "$HOME" | cat 'it'\n{SECRET}\tdone"""
"""A prompt full of what a shell would act on: it must reach `claude` as one argv element."""
CATALOG = [
    ("--model", "Model for the current session"),
    ("--effort", "Effort level for the current session (low, medium, high, xhigh, max)"),
    ("--name", "Set a display name for this session"),
]


# --- the prompt rule and the command line ---------------------------------------------------


def test_check_prompt_keeps_the_text_and_makes_crlf_lf() -> None:
    assert check_prompt(PROMPT) == PROMPT
    assert check_prompt("one\r\ntwo\tthree") == "one\ntwo\tthree"
    assert check_prompt("x" * PROMPT_MAX) == "x" * PROMPT_MAX
    assert check_prompt("  not -a flag") == "  not -a flag"


@pytest.mark.parametrize(
    ("prompt", "reason"),
    [
        ("", "the prompt is empty"),
        (" \n\t", "the prompt is empty"),
        ("x" * (PROMPT_MAX + 1), f"at most {PROMPT_MAX}"),
        (f"{SECRET}\x00", "control character"),
        (f"{SECRET}\x1b[31m", "control character"),
        (f"{SECRET}\rnext", "control character"),
        (f"{SECRET}\x7f", "control character"),
        (f"{SECRET}\x85", "control character"),
        (f"{SECRET}\u202e", "control character"),
        (f"\u2066{SECRET}\u2069", "control character"),
        (f"-{SECRET}", "must not start with -"),
        (f"  \n--help {SECRET}", "must not start with -"),
    ],
)
def test_check_prompt_refusals(prompt: str, reason: str) -> None:
    with pytest.raises(ResumeRefused, match=reason) as refused:
        check_prompt(prompt)
    assert SECRET not in refused.value.reason


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


@pytest.fixture
def env(fake_bin: FakeBin) -> dict[str, str]:
    fake_bin.install("claude")
    return {"PATH": str(fake_bin.directory)}


def test_start_new_bg_with_prompt_puts_it_last_as_one_element(
    workdir: Path, env: dict[str, str]
) -> None:
    cfg = ResumeConfig(default_flags=("--worktree",))
    plan = plan_start_new(str(workdir), ["--model", "opus"], ALL_CAPS, cfg, env, NEW_ID, PROMPT)
    # `--` first: `--worktree [name]` and `--remote-control [name]` take an optional value.
    assert plan.start == [
        "claude",
        "--bg",
        "--remote-control",
        "--worktree",
        "--model",
        "opus",
        "--",
        PROMPT,
    ]
    assert plan.start_cwd == str(workdir)


def test_start_new_tmux_with_prompt(workdir: Path, fake_bin: FakeBin, env: dict[str, str]) -> None:
    fake_bin.install("tmux")
    plan = plan_start_new(str(workdir), [], OLD_CAPS, RC, env, NEW_ID, "one\r\ntwo")
    assert plan.method == "tmux"
    assert plan.start is not None
    assert plan.start[:7] == [
        "tmux",
        "new-session",
        "-d",
        "-s",
        "vigil-0123abcd",
        "-c",
        str(workdir),
    ]
    assert plan.start[7:] == [
        "claude",
        "--session-id",
        NEW_ID,
        "--remote-control",
        "--",
        "one\ntwo",
    ]


def test_start_new_tmux_refuses_a_trailing_semicolon(
    workdir: Path, fake_bin: FakeBin, env: dict[str, str]
) -> None:
    fake_bin.install("tmux")
    with pytest.raises(ResumeRefused, match="tmux would take"):
        plan_start_new(str(workdir), [], OLD_CAPS, RC, env, NEW_ID, "do this;")
    with pytest.raises(ResumeRefused, match="tmux would take"):
        plan_start_new(str(workdir), ["--name", "x;"], OLD_CAPS, RC, env, NEW_ID, "do this")
    # `claude --bg` is run directly: a semicolon is just text there.
    plan = plan_start_new(str(workdir), [], ALL_CAPS, RC, env, NEW_ID, "do this;")
    assert plan.start is not None and plan.start[-1] == "do this;"
    assert fake_bin.calls("tmux") == []


def test_start_new_checks_the_prompt_again(workdir: Path, env: dict[str, str]) -> None:
    for bad in (f"-{SECRET}", f"{SECRET}\x00", "x" * (PROMPT_MAX + 1)):
        with pytest.raises(ResumeRefused):
            plan_start_new(str(workdir), [], ALL_CAPS, RC, env, NEW_ID, bad)


def test_shown_command_never_shows_the_prompt() -> None:
    argv = ["claude", "--bg", "--remote-control", "--", PROMPT]
    assert shown_command(argv) == "claude --bg --remote-control -- '<prompt>'"
    assert shown_command(["claude", "--bg"]) == "claude --bg"


def test_a_failed_start_neither_logs_nor_shows_the_prompt(
    workdir: Path, fake_bin: FakeBin, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    fake_bin.install("claude", exit_code=3)
    env = {"PATH": str(fake_bin.directory)}
    plan = plan_start_new(str(workdir), [], ALL_CAPS, RC, env, NEW_ID, PROMPT)
    conn = connect(tmp_path / "index.db")
    with caplog.at_level(logging.DEBUG), pytest.raises(ResumeRefused) as refused:
        execute(plan, conn=conn)
    assert "exited with 3" in refused.value.reason
    assert "<prompt>" in refused.value.reason
    assert SECRET not in refused.value.reason
    assert SECRET not in caplog.text
    # It was run with the prompt, as one element.
    [call] = fake_bin.calls("claude")
    assert call.argv[-2:] == ["--", PROMPT]
    conn.close()


def test_a_start_records_flag_names_only(
    workdir: Path, fake_bin: FakeBin, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake_bin.install("claude")
    env = {"PATH": str(fake_bin.directory)}
    plan = plan_start_new(str(workdir), ["--model", "opus"], ALL_CAPS, RC, env, NEW_ID, PROMPT)
    conn = connect(tmp_path / "index.db")
    with caplog.at_level(logging.DEBUG):
        execute(plan, conn=conn)
    flags = [row[0] for row in conn.execute("SELECT flags FROM launches")]
    assert flags == ['["--bg", "--remote-control", "--model"]']
    assert SECRET not in "\n".join(conn.iterdump())
    assert SECRET not in caplog.text
    conn.close()


# --- the confirm page and the start ---------------------------------------------------------


def prepare(env: VigilEnv, folder: Path) -> None:
    """Move NAMED to `folder` under `PROJECT`, and store a catalog for the installed claude."""
    conn = sqlite3.connect(env.index)
    with conn:
        conn.execute(
            "UPDATE sessions SET cwd = ?, project_key = ? WHERE session_id = ?",
            (str(folder), PROJECT, NAMED),
        )
        conn.executemany(
            "INSERT OR IGNORE INTO catalog (version, kind, name, short, parent, description) "
            "VALUES ('2.1.312', 'flag', ?, NULL, NULL, ?)",
            CATALOG,
        )
    conn.close()


@pytest.fixture
def folder(vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path) -> Path:
    """An indexed folder (NAMED's) that exists, and a fake `claude` that starts sessions."""
    path = tmp_path / "work"
    path.mkdir()
    prepare(vigil_env, path)
    install_claude(vigil_env, transcript=tmp_path / "unused.jsonl", link=None)
    return path


def ran(env: VigilEnv) -> list[Any]:
    """Every program a fake recorded."""
    return env.bin.calls("claude") + env.bin.calls("tmux")


def launched(env: VigilEnv) -> list[tuple[list[str], str]]:
    starts = [c for c in env.bin.calls("claude") if "--bg" in c.argv]
    return [(c.argv, c.cwd) for c in starts + env.bin.calls("tmux")]


def start_url(**params: str) -> str:
    return "/start?" + urlencode(params)


def form(folder: Path, prompt: str = PROMPT, **extra: str) -> dict[str, str]:
    return {"folder": str(folder), "prompt": prompt, "confirm": "yes", **extra}


def test_confirm_page_shows_what_would_start_and_runs_nothing(
    vigil_env: VigilEnv, web_client: TestClient, folder: Path
) -> None:
    prompt = f"<script>alert(1)</script>\n{SECRET}"
    url = start_url(project=PROJECT, prompt=prompt, model="opus", effort="high", name="demo")
    response = web_client.get(url)
    assert response.status_code == 200, response.text
    for header, value in PAGE_HEADERS.items():
        assert response.headers[header] == value
    page = response.text
    assert f"<code>{folder}</code>" in page
    assert "<code>--remote-control --model opus --effort high --name demo</code>" in page
    assert f"<pre>{escape(prompt, quote=False)}</pre>" in page
    assert "<script>alert(1)" not in page
    assert f'name="folder" value="{folder}"' in page
    assert f'name="prompt" value="{escape(prompt)}"' in page
    assert 'name="model" value="opus"' in page
    assert 'name="confirm" value="yes"' in page
    assert 'hx-post="/start"' in page
    # Nothing was run: not `claude` (not even --version), not tmux.
    assert ran(vigil_env) == []
    # A folder works as well as a project key.
    assert web_client.get(start_url(project=str(folder), prompt="go")).status_code == 200
    assert ran(vigil_env) == []


def test_confirm_page_takes_a_remote_url_for_a_key(web_client: TestClient, folder: Path) -> None:
    url = start_url(project=f"https://{PROJECT}.git", prompt="go")
    response = web_client.get(url)
    assert response.status_code == 200, response.text
    assert f"<code>{folder}</code>" in response.text


@pytest.mark.parametrize(
    ("params", "reason", "copyable"),
    [
        ({"project": "example.com/nobody/nothing"}, "no indexed project has the key", True),
        ({"project": "/srv/not-indexed"}, "no indexed session ran in the folder", True),
        ({"prompt": "x" * (PROMPT_MAX + 1)}, f"at most {PROMPT_MAX}", True),
        ({"prompt": f"{SECRET}\x00"}, "control character", False),
        ({"prompt": f"{SECRET}\x1b[2J"}, "control character", False),
        ({"prompt": f"--{SECRET}"}, "must not start with -", True),
        ({"model": "opus; rm"}, "not a valid model name", True),
        ({"model": "-x"}, "--model needs a value", True),
        ({"effort": "ultra"}, "is not one of low, medium, high, xhigh, max", True),
        ({"effort": "high;"}, "is not one of low, medium, high, xhigh, max", True),
    ],
)
def test_confirm_page_refusals(
    vigil_env: VigilEnv,
    web_client: TestClient,
    folder: Path,
    params: dict[str, str],
    reason: str,
    copyable: bool,
) -> None:
    query = {"project": PROJECT, "prompt": f"go {SECRET}", **params}
    response = web_client.get(start_url(**query))
    assert response.status_code == 409, response.text
    page = response.text
    assert "Not started: " in page
    assert escape(reason) in page
    assert 'name="confirm"' not in page  # no Start button
    assert ('class="copy"' in page) is copyable
    if copyable:
        assert f"<code>{escape(query['prompt'], quote=False)}</code>" in page
    else:
        assert SECRET not in page
    assert ran(vigil_env) == []


def test_confirm_page_refuses_a_folder_that_is_gone(
    vigil_env: VigilEnv, web_client: TestClient, folder: Path
) -> None:
    folder.rmdir()
    response = web_client.get(start_url(project=PROJECT, prompt="go"))
    assert response.status_code == 409
    assert f"folder no longer exists: {folder}" in response.text
    assert ran(vigil_env) == []


def test_start_runs_claude_with_the_prompt_as_one_element(
    vigil_env: VigilEnv, web_client: TestClient, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        response = web_client.post(
            "/start",
            data=form(folder, PROMPT.replace("\n", "\r\n"), model="opus", effort="high"),
        )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": True,
        "attach": f"claude attach {NEW_BG[:8]}",
        "opened_terminal": False,
        "remote_url": None,
        "pending": False,
        "at_desk": True,
    }
    [(argv, cwd)] = launched(vigil_env)
    assert argv == ["--bg", "--remote-control", "--model", "opus", "--effort", "high", "--", PROMPT]
    assert argv.count(PROMPT) == 1
    assert cwd == str(folder)
    # The prompt is not in the index (launches keep flag names only) nor in a log line.
    conn = connect(vigil_env.index)
    assert SECRET not in "\n".join(conn.iterdump())
    conn.close()
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"prompt": "x" * (PROMPT_MAX + 1)}, f"at most {PROMPT_MAX}"),
        ({"prompt": f"{SECRET}\x00"}, "control character"),
        ({"prompt": f"{SECRET}\x07"}, "control character"),
        ({"prompt": f" -{SECRET}"}, "must not start with -"),
        ({"model": "opus$(id)"}, "not a valid model name"),
        ({"effort": "-x"}, "--effort needs a value"),
        ({"name": "-n"}, "--name needs a value"),
        ({"folder": "/srv/not-indexed"}, "no indexed session ran in the folder"),
        ({"folder": PROJECT}, "no indexed session ran in the folder"),
        ({"folder": "relative/work"}, "no indexed session ran in the folder"),
    ],
)
def test_start_refusals_run_nothing(
    vigil_env: VigilEnv,
    web_client: TestClient,
    folder: Path,
    change: dict[str, str],
    reason: str,
) -> None:
    response = web_client.post("/start", data={**form(folder, f"go {SECRET}"), **change})
    assert response.status_code == 409, response.text
    assert response.json()["ok"] is False
    assert reason in response.json()["reason"]
    assert SECRET not in response.json()["reason"]
    # Refused before `claude` is asked anything.
    assert ran(vigil_env) == []


def test_start_refuses_an_effort_the_installed_claude_does_not_offer(
    vigil_env: VigilEnv, web_client: TestClient, folder: Path
) -> None:
    response = web_client.post("/start", data=form(folder, effort="ultra"))
    assert response.status_code == 409
    assert "is not one of low, medium, high, xhigh, max" in response.json()["reason"]
    assert launched(vigil_env) == []


def test_start_refuses_a_folder_that_is_gone(
    vigil_env: VigilEnv, web_client: TestClient, folder: Path
) -> None:
    folder.rmdir()
    response = web_client.post("/start", data=form(folder))
    assert response.status_code == 409
    assert response.json()["reason"] == f"folder no longer exists: {folder}"
    assert ran(vigil_env) == []


def test_start_needs_confirm(vigil_env: VigilEnv, web_client: TestClient, folder: Path) -> None:
    data = form(folder)
    del data["confirm"]
    response = web_client.post("/start", data=data)
    assert response.status_code == 400
    assert response.json() == {"ok": False, "reason": "starting needs confirm=yes"}
    assert ran(vigil_env) == []


def test_start_refuses_a_post_without_this_services_origin(
    vigil_env: VigilEnv, web_client: TestClient, folder: Path
) -> None:
    del web_client.headers["origin"]
    assert web_client.post("/start", data=form(folder)).status_code == 403
    other = {"Origin": "http://attacker.example"}
    assert web_client.post("/start", data=form(folder), headers=other).status_code == 403
    assert ran(vigil_env) == []


def test_start_from_another_machine_needs_a_browser(
    vigil_env: VigilEnv,
    remote_client: TestClient,  # noqa: F811 - the fixture imported above
    tmp_path: Path,
) -> None:
    path = tmp_path / "work"
    path.mkdir()
    prepare(vigil_env, path)
    project = vigil_env.claude_home / "projects" / "-placeholder-work"
    project.mkdir()
    install_claude(vigil_env, transcript=project / f"{NEW_BG}.jsonl", link=LINK)
    # A bearer token is not a person at a browser.
    response = remote_client.post("/start", data=form(path), headers={"Origin": REMOTE_URL})
    assert response.status_code == 403
    assert "browser" in response.json()["reason"]
    assert ran(vigil_env) == []
    # Signed in with the cookie, from the confirm page: started, and the answer is the link.
    del remote_client.headers["authorization"]
    login = remote_client.post(
        "/login",
        data={"token": TOKEN, "next": "/"},
        headers={"Origin": REMOTE_URL},
        follow_redirects=False,
    )
    assert login.status_code == 303
    page = remote_client.get(start_url(project=PROJECT, prompt=PROMPT))
    assert page.status_code == 200, page.text
    assert ran(vigil_env) == []
    # The cookie without this service's Origin is refused.
    assert remote_client.post("/start", data=form(path)).status_code == 403
    response = remote_client.post("/start", data=form(path), headers={"Origin": REMOTE_URL})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": True,
        "attach": f"claude attach {NEW_BG[:8]}",
        "opened_terminal": False,
        "remote_url": LINK,
        "pending": False,
        "at_desk": False,
    }
    [(argv, cwd)] = launched(vigil_env)
    assert argv[-2:] == ["--", PROMPT]
    assert cwd == str(path)


def browser_request(how: str, grant: Grant) -> Request:
    return Request({"type": "http", "method": "POST", ACCESS_KEY: how, GRANT_KEY: grant})


def test_from_a_browser() -> None:
    assert from_a_browser(browser_request("local", Grant("full")))
    assert from_a_browser(browser_request("cookie", Grant("full")))
    assert from_a_browser(browser_request("access", Grant("full", browser=True)))
    assert not from_a_browser(browser_request("access", Grant("full")))  # a service token
    assert not from_a_browser(browser_request("bearer", Grant("full")))
    assert not from_a_browser(Request({"type": "http", "method": "POST"}))


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_start_is_404_on_a_hub(hub_env: HubEnv, hub_app: FastAPI, method: str) -> None:
    with local(hub_app) as client:
        response = client.request(
            method,
            start_url(project=PROJECT, prompt="go"),
            data={"folder": "/srv/x", "prompt": "go", "confirm": "yes"},
        )
        assert response.status_code == 404, response.text
        assert response.json() == {"detail": "not available on a hub"}
    assert hub_env.bin.calls("claude") == []


# --- the access log -------------------------------------------------------------------------


def access_record(path: str) -> logging.LogRecord:
    """An access log record as uvicorn makes it."""
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", path, "1.1", 200),
        None,
    )


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        (f"/start?project=x&prompt={SECRET}", "/start?<dropped>"),
        (f"/start/?prompt={SECRET}", "/start/?<dropped>"),
        (f"//start?prompt={SECRET}", "//start?<dropped>"),
        ("/start", "/start"),
        ("/?q=search", "/?q=search"),
        ("/sessions/x?tab=1", "/sessions/x?tab=1"),
    ],
)
def test_access_log_drops_the_start_query(path: str, logged: str) -> None:
    record = access_record(path)
    assert DropStartQuery().filter(record) is True
    assert record.getMessage() == f'127.0.0.1:50000 - "GET {logged} HTTP/1.1" 200'


@pytest.fixture
def access_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("uvicorn.access")
    before = list(logger.filters)
    yield logger
    logger.filters[:] = before


def test_serve_drops_the_start_query_from_its_access_log(
    vigil_env: VigilEnv, monkeypatch: pytest.MonkeyPatch, access_logger: logging.Logger
) -> None:
    from vigil import cli

    seen: list[list[logging.Filter | Any]] = []

    def run(app: Any, **kwargs: Any) -> None:
        # uvicorn sets up its logging here; the filter must survive that.
        uvicorn.Config(app, **kwargs)
        seen.append(list(access_logger.filters))

    monkeypatch.setattr(uvicorn, "run", run)
    assert cli.main(["serve"]) == 0
    [filters] = seen
    assert sum(isinstance(item, DropStartQuery) for item in filters) == 1
    drop_start_queries()  # once only
    assert sum(isinstance(item, DropStartQuery) for item in access_logger.filters) == 1
