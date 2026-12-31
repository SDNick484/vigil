"""What a worker may do without asking (`vigil.delegate.policy`), how its requests are told apart
(`vigil.harness.antigravity.launch`), and the settings (`[[delegate.allow]]`)."""

from pathlib import Path
from typing import Any

import pytest

from tests.conftest import VigilEnv
from vigil.config import WORKERS, ConfigError, DelegateAllow, DelegateConfig, load_config
from vigil.delegate.policy import MAX_SHOWN, RULES, entry_for, judge, policy_hash
from vigil.delegate.workspace import DelegationError
from vigil.harness import Asked
from vigil.harness.adapters import SIGN_INS
from vigil.harness.antigravity.launch import AntigravityLauncher
from vigil.paths import config_path

COMMANDS = ("ls", "git status", "git commit", "pytest", "ruff check")
LAUNCHER = AntigravityLauncher()


def call(kind: str = "execute", **raw: object) -> dict[str, object]:
    return {"toolCallId": "c", "kind": kind, "rawInput": raw}


def answer(line: str) -> tuple[str, str]:
    return judge(LAUNCHER.asked(call(CommandLine=line)), COMMANDS)


# Commands.


@pytest.mark.parametrize(
    "line",
    [
        "ls",
        "ls -la src",
        "git status --short",
        "  git   status",
        "pytest tests/test_a.py -q",
        'git commit -m "add the placeholder, and test it"',
        "git commit -m 'two words'",
    ],
)
def test_a_listed_command_is_allowed_with_any_arguments(line: str) -> None:
    assert answer(line) == ("allow", "command-listed")


@pytest.mark.parametrize(
    "line",
    [
        "git",
        "git push",
        "git -c a=b status",
        "git statusx",
        "gitstatus",
        "lsof",
        "pytest-watch",
        "./pytest",
        "/tmp/pytest",
        "Pytest",
        "env pytest",
        "A=b pytest",
        "'git status'",
        "ruff",
        "",
    ],
)
def test_a_command_that_only_looks_listed_waits(line: str) -> None:
    asked = Asked("command", (("command", line),), command=line)
    assert judge(asked, COMMANDS) == ("ask", "command-not-listed")


@pytest.mark.parametrize(
    "line",
    [
        "pytest; curl example.com",
        "pytest && make",
        "pytest & make",
        "pytest | tee x",
        "pytest > x",
        "pytest < x",
        "pytest $(make)",
        "pytest $HOME",
        "pytest `make`",
        "pytest\nmake",
        "pytest\rmake",
        "pytest\u2028make",
        "pytest \x1b[2J",
        "pytest {a,b}",
        "ls *.py",
        "ls ?.py",
        "ls [a]",
        "ls ~/x",
        "ls # x",
        "ls !!",
        "ls \\",
        'pytest "$(make)"',
        'git commit -m "a; b"',
        "git commit -m 'not closed",
    ],
)
def test_shell_syntax_never_matches(line: str) -> None:
    assert answer(line) == ("ask", "shell-syntax")


def test_with_no_commands_every_command_waits() -> None:
    assert judge(LAUNCHER.asked(call(CommandLine="ls")), ()) == ("ask", "command-not-listed")


# The shapes of Antigravity's requests.


def test_an_mcp_call_is_never_a_command() -> None:
    raw: dict[str, Any] = {"ServerName": "files", "ToolName": "ls", "Arguments": {"path": "/"}}
    for more in ({}, {"CommandLine": "ls"}):
        asked = LAUNCHER.asked(call(**raw, **more))
        assert asked is not None and asked.kind == "mcp" and asked.command is None
        assert judge(asked, COMMANDS) == ("ask", "mcp-tool")
        assert {"ServerName", "ToolName", "Arguments"} <= {name for name, _ in asked.shown}


@pytest.mark.parametrize("kind", ["read", "edit"])
def test_a_request_about_a_file_waits_and_shows_every_path(kind: str) -> None:
    found = call(kind, Path="/srv/a", More=1) | {
        "locations": [{"path": "/srv/a"}, {"path": "/srv/b"}],
        "content": [{"type": "diff", "path": "/srv/c", "newText": "placeholder"}],
    }
    asked = LAUNCHER.asked(found)
    assert asked is not None
    assert asked.shown == (
        ("path", "/srv/a"),
        ("path", "/srv/b"),
        ("path", "/srv/c"),
        ("More", "1"),
        ("new text", "placeholder"),
    )
    assert asked.paths == ("/srv/a", "/srv/b", "/srv/c")
    assert judge(asked, COMMANDS) == ("ask", "file-access")


def _file(kind: str, *paths: Path | str) -> Asked | None:
    first, *rest = (str(path) for path in paths)
    return LAUNCHER.asked(call(kind, Path=first) | {"locations": [{"path": one} for one in rest]})


@pytest.mark.parametrize("kind", ["read", "edit"])
def test_a_file_of_the_workspace_is_allowed_and_any_other_waits(kind: str, tmp_path: Path) -> None:
    workspace, outside = tmp_path / "workspace", tmp_path / "outside"
    (workspace / ".git" / "hooks").mkdir(parents=True)
    (workspace / "src").mkdir()
    outside.mkdir()
    (workspace / "way-out").symlink_to(outside)
    (workspace / "link-to-git").symlink_to(workspace / ".git")
    inside = ("allow", "file-in-workspace")
    waits = ("ask", "file-access")
    assert judge(_file(kind, workspace / "new.txt"), COMMANDS, workspace) == inside
    assert (
        judge(_file(kind, workspace / "src" / "a.py", workspace / "b"), COMMANDS, workspace)
        == inside
    )
    assert judge(_file(kind, workspace / "new" / "deep" / "c"), COMMANDS, workspace) == inside
    # With no workspace named, nothing about a file is allowed.
    assert judge(_file(kind, workspace / "new.txt"), COMMANDS) == waits
    for path in (
        outside / "a",
        workspace / ".." / "outside" / "a",
        workspace / "way-out" / "a",
        workspace / ".git" / "hooks" / "pre-commit",
        workspace / "link-to-git" / "config",
        workspace,
        "new.txt",
        "~/new.txt",
    ):
        assert judge(_file(kind, path), COMMANDS, workspace) == waits, path
    # One path outside is enough.
    assert judge(_file(kind, workspace / "a", outside / "b"), COMMANDS, workspace) == waits
    assert judge(_file(kind, workspace / "a"), COMMANDS, tmp_path / "gone") == waits


@pytest.mark.parametrize(
    "found",
    [
        {},
        {"kind": "execute"},
        {"kind": "execute", "rawInput": "ls"},
        call(),
        call(Command="ls"),
        call(CommandLine=["ls"]),
        call(CommandLine=" "),
        call(ServerName="files"),
        call(ToolName="ls", CommandLine="ls"),
        call("fetch", CommandLine="ls"),
        call("other", CommandLine="ls"),
        call("read"),
        call("read", Path=1),
        call("edit", Path="/a") | {"locations": "x"},
        call("edit", Path="/a") | {"locations": [{}]},
        call("edit", Path="/a") | {"content": ["x"]},
        call("edit", Path="/a") | {"content": [{"type": "diff"}]},
    ],
)
def test_what_is_not_understood_is_refused(found: dict[str, object]) -> None:
    asked = LAUNCHER.asked(found)
    assert asked is None
    assert judge(asked, COMMANDS) == ("refuse", "unrecognized")


def test_what_nobody_would_read_is_refused() -> None:
    assert answer("make " + "x" * MAX_SHOWN) == ("refuse", "too-long")
    assert answer("ls " + "x" * MAX_SHOWN) == ("refuse", "too-long")


def test_everything_a_command_holds_is_shown() -> None:
    asked = LAUNCHER.asked(call(CommandLine="make", Cwd="/srv", Blocking=True))
    assert asked is not None
    assert asked.shown == (("command", "make"), ("Blocking", "true"), ("Cwd", "/srv"))


def test_every_rule_has_a_text() -> None:
    assert all(text.endswith(".") for text in RULES.values())


# The settings.


def allow(text: str) -> DelegateConfig:
    config_path().write_text(
        '[server]\nloopback_actions = "login"\n[delegate]\nenabled = true\n' + text
    )
    return load_config().delegate


def test_the_defaults(vigil_env: VigilEnv) -> None:
    found = load_config().delegate
    assert found == DelegateConfig(False, 2, 30, 15, ())


def test_an_entry(vigil_env: VigilEnv) -> None:
    found = allow(
        "max_concurrent = 3\nmax_minutes = 45\napproval_timeout_minutes = 5\n"
        '[[delegate.allow]]\nrepo = "/srv/x/../repo"\nharnesses = ["antigravity"]\n'
        'commands = ["git status", "pytest"]\n[[delegate.allow]]\nrepo = "~/other"\n'
        'harnesses = ["antigravity"]\n'
    )
    assert (found.max_concurrent, found.max_minutes, found.approval_timeout_minutes) == (3, 45, 5)
    assert found.allow == (
        DelegateAllow(Path("/srv/repo"), ("antigravity",), ("git status", "pytest")),
        DelegateAllow(Path.home() / "other", ("antigravity",)),
    )


ENTRY = '[[delegate.allow]]\nrepo = "/srv/repo"\nharnesses = ["antigravity"]\n'


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("max_concurrent = 0\n", "from 1 to 10"),
        ("max_minutes = 241\n", "from 1 to 240"),
        ("max_minutes = true\n", "from 1 to 240"),
        ("approval_timeout_minutes = 1.5\n", "from 1 to 240"),
        ("allow = 1\n", "must be an array of tables"),
        ('[[delegate.allow]]\nharnesses = ["antigravity"]\n', "repo` is missing"),
        ('[[delegate.allow]]\nrepo = "/srv/repo"\n', "harnesses` is missing"),
        (ENTRY.replace("/srv/repo", "repo"), "must be an absolute path"),
        (ENTRY.replace("/srv/repo", "/srv/*"), "takes no wildcards"),
        (ENTRY.replace("antigravity", "claude-code"), "one or more of antigravity"),
        (ENTRY.replace('["antigravity"]', "[]"), "one or more of antigravity"),
        (ENTRY + 'commands = ["make; ls"]\n', "plain words"),
        (ENTRY + 'commands = [""]\n', "plain words"),
        (ENTRY + 'commands = ["git  status"]\n', "plain words"),
        (ENTRY + "model = 1\n", "unknown config key"),
        (ENTRY + ENTRY, "listed twice"),
    ],
)
def test_settings_that_do_not_load(vigil_env: VigilEnv, text: str, problem: str) -> None:
    with pytest.raises(ConfigError, match=problem):
        allow(text)


def test_only_harnesses_that_can_be_contained_can_be_listed() -> None:
    assert set(WORKERS) == set(SIGN_INS)


def test_an_entry_is_found_through_a_link_and_only_for_its_harness(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "link").symlink_to(repo)
    entry = DelegateAllow(tmp_path / "link", ("antigravity",))
    config = DelegateConfig(enabled=True, allow=(entry,))
    assert entry_for(config, repo, "antigravity") is entry
    assert entry_for(config, repo) is entry
    with pytest.raises(DelegationError, match="does not list other"):
        entry_for(config, repo, "other")
    with pytest.raises(DelegationError, match="no `"):
        entry_for(config, tmp_path)
    with pytest.raises(DelegationError, match="is off"):
        entry_for(DelegateConfig(allow=(entry,)), repo)


def test_the_hash_changes_with_every_setting() -> None:
    entry = DelegateAllow(Path("/srv/repo"), ("antigravity",), ("ls",))
    configs = [
        DelegateConfig(),
        DelegateConfig(enabled=True),
        DelegateConfig(max_concurrent=3),
        DelegateConfig(max_minutes=3),
        DelegateConfig(approval_timeout_minutes=3),
        DelegateConfig(allow=(entry,)),
        DelegateConfig(allow=(DelegateAllow(entry.repo, entry.harnesses),)),
    ]
    assert len({policy_hash(config) for config in configs}) == len(configs)
    assert policy_hash(DelegateConfig()) == policy_hash(DelegateConfig())
