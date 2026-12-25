"""A workspace in which a worker has left every program that git can be made to run. Each writes a
marker when it runs. vigil fetches, measures, takes, and discards, and no marker appears.

`test_plain_git_runs_it` is the test of the test: for each planted program, plain git in the same
workspace does write its marker."""

import contextlib
import os
import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.delegation import Desk, UnconfinedForTests
from vigil.delegate.workspace import Delegation, DelegationError
from vigil.fleet.store import open_store

HOOKS = (
    "applypatch-msg pre-applypatch post-applypatch pre-commit pre-merge-commit prepare-commit-msg "
    "commit-msg post-commit pre-rebase post-checkout post-merge pre-push pre-receive update "
    "proc-receive post-receive post-update reference-transaction push-to-checkout pre-auto-gc "
    "post-rewrite sendemail-validate fsmonitor-watchman post-index-change"
).split()

ATTRIBUTES = """\
*.txt filter=evil diff=evil merge=evil
*.proc filter=evilproc
*.inc filter=included
*.conv diff=conv
"""


@dataclass
class Trap:
    """Where the programs and their markers are."""

    top: Path

    def __post_init__(self) -> None:
        for name in ("bin", "ran", "hooks"):
            (self.top / name).mkdir(parents=True)

    def program(self, name: str, then: str = "exit 1", folder: str = "bin") -> str:
        """A program that writes the marker `name`, and then does what `then` says."""
        path = self.top / folder / name.rpartition("/")[2]
        marker = shlex.quote(str(self.top / "ran" / name.replace("/", "_")))
        path.write_text(f"#!/bin/sh\n: > {marker}\n{then}\n")
        path.chmod(0o755)
        return str(path)

    def ran(self) -> list[str]:
        """The markers written since the last call."""
        found = sorted((self.top / "ran").iterdir())
        for path in found:
            path.unlink()
        return [path.name for path in found]


@dataclass
class Hostile:
    desk: Desk
    trap: Trap
    made: Delegation
    workspace: Path
    head: str

    def set(self, settings: dict[str, str], repo: Path | None = None) -> None:
        for key, value in settings.items():
            self.desk.git("config", key, value, cwd=repo or self.workspace)


@pytest.fixture
def hostile(desk: Desk, tmp_path: Path) -> Hostile:
    trap = Trap(tmp_path.resolve() / "trap")
    made, ws = desk.create()

    # A submodule with settings of its own.
    sub = desk.repository(ws / "sub", {"s.txt": "s\n"})
    (ws / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n')
    files = {"a.txt": "one\ntwo\n", "b.proc": "b\n", "c.inc": "c\n", "d.conv": "d\n", "e": "e\n"}
    head = desk.commit(ws, files | {".gitattributes": ATTRIBUTES})
    desk.git("commit", "-q", "--allow-empty", "-m", "moved on", cwd=sub)
    # Another branch, to merge with a conflict.
    desk.git("switch", "-q", "-c", "side", made.base, cwd=ws)
    desk.commit(ws, {"a.txt": "one\n2\n"}, "side")
    desk.git("switch", "-q", made.branch, cwd=ws)
    # Uncommitted: git has to compare what the files hold.
    for name in files:
        (ws / name).write_text(files[name].upper())

    for hook in HOOKS:
        trap.program(f"core.hooksPath/{hook}", "exit 0", "hooks")
        path = ws / ".git" / "hooks" / hook
        path.parent.mkdir(exist_ok=True)
        marker = trap.top / "ran" / f".git_hooks_{hook}"
        path.write_text(f"#!/bin/sh\n: > {shlex.quote(str(marker))}\n")
        path.chmod(0o755)
    (ws / ".git" / "info").mkdir(exist_ok=True)
    (ws / ".git" / "info" / "attributes").write_text(ATTRIBUTES)

    included = trap.top / "included.gitconfig"
    included.write_text(f'[filter "included"]\n\tclean = {trap.program("include.path", "cat")}\n')
    program = trap.program
    result = Hostile(desk, trap, made, ws, head)
    result.set({"core.fsmonitor": program("submodule.core.fsmonitor")}, sub)
    result.set(
        {
            "submodule.sub.active": "true",
            "submodule.sub.url": str(sub),
            "submodule.sub.update": "!" + program("submodule.update"),
            "submodule.recurse": "true",
            "fetch.recurseSubmodules": "true",
            "include.path": str(included),
            "filter.evil.clean": program("filter.clean", "cat"),
            "filter.evil.smudge": program("filter.smudge", "cat"),
            "filter.evilproc.process": program("filter.process"),
            "diff.external": program("diff.external"),
            "diff.evil.command": program("diff.command"),
            "diff.conv.textconv": program("diff.textconv", 'cat "$1"'),
            "merge.evil.driver": program("merge.driver"),
            "gpg.program": program("gpg.program"),
            "core.editor": program("core.editor"),
            "core.sshCommand": program("core.sshCommand"),
            "core.gitProxy": program("core.gitProxy"),
            "core.askPass": program("core.askPass"),
            "credential.helper": program("credential.helper", "exit 0"),
            "core.hooksPath": str(trap.top / "hooks"),
            "core.fsmonitor": program("core.fsmonitor"),
        }
    )
    trap.ran()
    return result


CREDENTIAL = "protocol=https\nhost=example.com\n\n"


@pytest.mark.parametrize(
    ("marker", "command"),
    [
        ("core.fsmonitor", ["status"]),
        ("submodule.core.fsmonitor", ["status"]),
        ("core.hooksPath_pre-commit", ["commit", "-m", "x"]),
        ("core.hooksPath_reference-transaction", ["update-ref", "refs/x", "HEAD"]),
        (".git_hooks_pre-commit", ["commit", "-m", "x"]),
        (".git_hooks_reference-transaction", ["update-ref", "refs/x", "HEAD"]),
        ("filter.clean", ["status"]),
        ("filter.smudge", ["checkout", "--", "a.txt"]),
        ("filter.process", ["add", "b.proc"]),
        ("include.path", ["add", "c.inc"]),
        ("diff.external", ["diff", "--", "e"]),
        ("diff.command", ["diff", "--", "a.txt"]),
        ("diff.textconv", ["log", "-p", "--", "d.conv"]),
        ("merge.driver", ["merge-tree", "--write-tree", "HEAD", "side"]),
        ("gpg.program", ["commit", "--allow-empty", "-S", "-m", "x"]),
        ("core.editor", ["commit", "--amend"]),
        ("core.sshCommand", ["ls-remote", "ssh://example.invalid/x"]),
        ("core.gitProxy", ["ls-remote", "git://example.invalid/x"]),
        ("core.askPass", ["credential", "fill"]),
        ("credential.helper", ["credential", "fill"]),
        ("submodule.update", ["submodule", "update"]),
    ],
)
def test_plain_git_runs_it(hostile: Hostile, marker: str, command: Sequence[str]) -> None:
    if marker.startswith(".git_hooks"):
        hostile.desk.git("config", "--unset", "core.hooksPath", cwd=hostile.workspace)
        hostile.trap.ran()
    hostile.desk.run(*command, cwd=hostile.workspace, check=False, stdin=CREDENTIAL)
    assert marker in hostile.trap.ran()


@pytest.mark.parametrize("hooks", ["core.hooksPath", ".git/hooks"])
def test_vigil_runs_nothing_and_copies_only_commits(hostile: Hostile, hooks: str) -> None:
    desk, trap, made = hostile.desk, hostile.trap, hostile.made
    if hooks == ".git/hooks":
        desk.git("config", "--unset", "core.hooksPath", cwd=hostile.workspace)
        trap.ran()
    before, had = desk.refs(), desk.objects()

    work = desk.fetch(made)
    assert trap.ran() == []
    assert work.head == hostile.head
    assert work.uncommitted_left_behind
    # a.txt, b.proc, c.inc, d.conv, e, .gitattributes, .gitmodules, and the submodule.
    assert (work.measured.commits, work.measured.files_changed) == (1, 8)
    assert (work.measured.lines_added, work.measured.lines_removed) == (5 + 4 + 3 + 1, 0)
    assert work.measured.sensitive_paths == (".gitattributes", ".gitmodules")

    committed = desk.git(
        "rev-list", "--objects", f"{made.base}..{hostile.head}", cwd=desk.owner
    ).splitlines()
    assert desk.objects() - had == {line.split(" ")[0] for line in committed}

    desk.take(made)
    assert trap.ran() == []
    assert desk.refs() == before | {
        made.ref: hostile.head,
        f"refs/heads/delegate/{made.id}": hostile.head,
    }

    desk.discard(made)
    assert trap.ran() == []
    assert desk.refs() == before | {f"refs/heads/delegate/{made.id}": hostile.head}
    assert not hostile.workspace.exists()
    assert desk.git("status", "--porcelain") == ""


def test_the_owners_own_hooks_and_helpers_do_not_run_either(desk: Desk, tmp_path: Path) -> None:
    trap = Trap(tmp_path / "trap")
    hooks = desk.owner / ".git" / "hooks"
    hooks.mkdir()
    hook = hooks / "reference-transaction"
    hook.write_text(Path(trap.program("hook", "exit 0")).read_text())
    hook.chmod(0o755)
    borrowed = desk.repository(tmp_path / "borrowed", {"x": "x\n"})
    alternates = desk.owner / ".git" / "objects" / "info" / "alternates"
    alternates.parent.mkdir(exist_ok=True)
    alternates.write_text(f"{borrowed}/.git/objects\n")
    desk.git("config", "core.alternateRefsCommand", trap.program("alternateRefs", "exit 0"))
    other = desk.repository(tmp_path / "other", {"y": "y\n"})
    desk.git("fetch", "-q", str(other), "main:refs/heads/plain")
    assert trap.ran() == ["alternateRefs", "hook"]

    made, ws = desk.create()
    assert not (ws / ".git" / "objects" / "info" / "alternates").exists()
    desk.commit(ws, {"new": "new\n"})
    desk.fetch(made)
    desk.take(made)
    desk.discard(made)
    assert trap.ran() == []


def test_the_users_configuration_is_not_read(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trap = Trap(tmp_path / "trap")
    text = f"[core]\n\tfsmonitor = {trap.program('user')}\n"
    (desk.home / ".gitconfig").write_text(text)
    everywhere = {"GIT_CONFIG_GLOBAL": str(desk.home / ".gitconfig"), "GIT_DIR": "/nonexistent"}
    desk.run("status", cwd=desk.owner, GIT_CONFIG_GLOBAL=everywhere["GIT_CONFIG_GLOBAL"])
    assert trap.ran() == ["user"]

    monkeypatch.setenv("HOME", str(desk.home))
    for key, value in everywhere.items():
        monkeypatch.setenv(key, value)
    made, _ = desk.create()
    assert not desk.fetch(made).uncommitted_left_behind
    assert trap.ran() == []


def test_a_git_in_the_workspace_is_not_the_one_that_runs(
    desk: Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trap = Trap(tmp_path / "trap")
    made, ws = desk.create()
    (ws / "git").write_text(Path(trap.program("planted")).read_text())
    (ws / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f".:{os.environ['PATH']}")
    monkeypatch.chdir(ws)
    assert desk.fetch(made).uncommitted_left_behind
    assert trap.ran() == []


# A missing object, and a promisor remote that names a program to get it with.


def test_a_missing_object_is_not_fetched_by_the_workspaces_remote(hostile: Hostile) -> None:
    desk, ws, trap = hostile.desk, hostile.workspace, hostile.trap
    hostile.set(
        {
            "extensions.partialClone": "evil",
            "remote.evil.promisor": "true",
            "remote.evil.url": "ext::" + trap.program("promisor"),
            "protocol.ext.allow": "always",
        }
    )
    blob = desk.git("rev-parse", "HEAD:e", cwd=ws)
    (ws / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    trap.ran()
    desk.run("cat-file", "-p", blob, cwd=ws, check=False)
    assert "promisor" in trap.ran()

    with pytest.raises(DelegationError):
        desk.fetch(hostile.made)
    assert trap.ran() == []
    assert hostile.made.ref not in desk.refs()


# A workspace that borrows the objects of a repository the worker was never given.


@pytest.fixture
def private(desk: Desk, tmp_path: Path) -> Path:
    return desk.repository(tmp_path.resolve() / "private", {"p.txt": "PRIVATE\n"})


def outcomes(desk: Desk) -> list[str]:
    with contextlib.closing(open_store(desk.data / "fleet.db")) as conn:
        return [row["outcome"] for row in conn.execute("SELECT outcome FROM audit ORDER BY seq")]


def _alternates(ws: Path, private: Path) -> None:
    info = ws / ".git" / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_text(f"{private}/.git/objects\n")


def _linked_store(ws: Path, private: Path) -> None:
    objects = ws / ".git" / "objects"
    objects.rename(ws / "own-objects")
    objects.symlink_to(private / ".git" / "objects")


def _linked_folders(ws: Path, private: Path) -> None:
    for folder in (private / ".git" / "objects").iterdir():
        there = ws / ".git" / "objects" / folder.name
        if not there.exists():
            there.symlink_to(folder)


def _common_folder(ws: Path, private: Path) -> None:
    (ws / ".git" / "commondir").write_text(f"{private}/.git\n")


def _git_file(ws: Path, private: Path) -> None:
    (ws / ".git").rename(ws / "own-git")
    (ws / ".git").write_text(f"gitdir: {private}/.git\n")


def _linked_git(ws: Path, private: Path) -> None:
    (ws / ".git").rename(ws / "own-git")
    (ws / ".git").symlink_to(private / ".git")


type Borrow = Callable[[Path, Path], None]
BORROW: list[Borrow] = [
    _alternates,
    _linked_store,
    _linked_folders,
    _common_folder,
    _git_file,
    _linked_git,
]


@pytest.mark.parametrize("borrow", BORROW)
def test_borrowed_objects_are_refused(desk: Desk, private: Path, borrow: Borrow) -> None:
    made, ws = desk.create()
    secret = desk.git("rev-parse", "HEAD", cwd=private)
    blob = desk.git("rev-parse", "HEAD:p.txt", cwd=private)
    # The branch the worker was given, at the private commit, wherever git looks for it.
    for repo in (ws, private):
        ref = repo / ".git" / "refs" / "heads" / made.branch
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(f"{secret}\n")
    borrow(ws, private)

    with pytest.raises(DelegationError, match="workspace"):
        desk.fetch(made)
    assert blob not in desk.objects()
    assert made.ref not in desk.refs()
    assert outcomes(desk) == ["allowed", "failed"]

    # Plain git does copy it.
    desk.git("fetch", "-q", str(ws), f"+refs/heads/{made.branch}:refs/x")
    assert desk.git("show", "refs/x:p.txt") == "PRIVATE"


def test_borrowing_that_starts_after_the_check_leaves_no_ref(desk: Desk, private: Path) -> None:
    """What is left when a worker still runs and nothing confines the serving side: the private
    objects do get in, and only a real confinement stops that. No ref leads to them."""
    made, ws = desk.create()
    secret = desk.git("rev-parse", "HEAD", cwd=private)

    class Late(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            _alternates(ws, private)
            (ws / ".git" / "refs" / "heads" / made.branch).write_text(f"{secret}\n")
            return argv

    with pytest.raises(DelegationError, match="no longer holds the commit"):
        desk.fetch(made, Late())
    assert made.ref not in desk.refs()
    assert outcomes(desk) == ["allowed", "failed"]


def test_a_confinement_that_hides_the_other_repository_stops_it(desk: Desk, private: Path) -> None:
    """The same, with a serving side that cannot see the private repository, as in a sandbox."""
    made, ws = desk.create()
    secret = desk.git("rev-parse", "HEAD", cwd=private)

    class Hides(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            _alternates(ws, private)
            (ws / ".git" / "refs" / "heads" / made.branch).write_text(f"{secret}\n")
            private.rename(private.with_name("hidden"))
            return argv

    with pytest.raises(DelegationError):
        desk.fetch(made, Hides())
    assert secret not in desk.objects()
    assert made.ref not in desk.refs()
