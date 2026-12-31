"""Workspaces (`vigil.delegate.workspace`) and the git they are handled with
(`vigil.delegate.gitsafe`): made, fetched, measured, taken, discarded, and expired, the paths that
are refused, and what is written first in the audit log."""

import contextlib
import json
import os
import re
import resource
import shutil
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

import vigil
from tests.delegation import Desk, UnconfinedForTests
from vigil.delegate import gitsafe
from vigil.delegate.gitsafe import Measurement, UnconfinedError
from vigil.delegate.sensitive import is_sensitive
from vigil.delegate.workspace import Delegation, DelegationError
from vigil.fleet.audit import AuditError, AuditLog
from vigil.fleet.store import open_store

SRC = Path(vigil.__file__).parent


def rows(desk: Desk) -> list[tuple[str, str, str, dict[str, Any]]]:
    with contextlib.closing(open_store(desk.data / "fleet.db")) as conn:
        found = conn.execute("SELECT * FROM audit ORDER BY seq").fetchall()
    return [
        (row["action"], row["actor"], row["outcome"], json.loads(row["targets"])) for row in found
    ]


def broken_audit() -> AuditLog:
    def store() -> Any:
        raise OSError("no space left")

    return AuditLog(store, "desk", emit=False)


# Making one.


def test_a_workspace_is_a_copy_that_shares_nothing(desk: Desk) -> None:
    desk.git("branch", "unrelated")
    desk.git("tag", "v1")
    desk.git("remote", "add", "origin", "https://example.com/x.git")
    first = desk.git("rev-parse", "HEAD")
    desk.commit(desk.owner, {"a.txt": "two\n"})
    (desk.owner / "a.txt").write_text("not committed\n")
    (desk.owner / "untracked").write_text("x\n")
    before = desk.refs()

    made, ws = desk.create()
    assert made.state == "open"
    assert made.repo == desk.owner
    assert ws == desk.data / "delegations" / made.id / "workspace"
    assert sorted(path.name for path in ws.iterdir()) == [".git", "a.txt", "src"]
    assert (ws / "a.txt").read_text() == "two\n"
    assert desk.git("status", "--porcelain", cwd=ws) == ""
    assert desk.git("symbolic-ref", "HEAD", cwd=ws) == f"refs/heads/delegate/{made.id}"
    assert desk.refs(ws) == {f"refs/heads/delegate/{made.id}": made.base}
    assert desk.git("rev-list", "HEAD", cwd=ws).splitlines()[-1] == first
    assert desk.git("remote", cwd=ws) == ""
    assert str(desk.owner) not in (ws / ".git" / "config").read_text()
    assert not (ws / ".git" / "objects" / "info" / "alternates").exists()
    assert not (ws / ".git" / "hooks").exists()
    inodes = {path.stat().st_ino for path in (desk.owner / ".git").rglob("*")}
    assert inodes.isdisjoint(path.stat().st_ino for path in (ws / ".git").rglob("*"))
    assert (ws.parent.stat().st_mode & 0o777, ws.stat().st_mode & 0o777) == (0o700, 0o700)
    assert desk.refs() == before


def test_a_workspace_at_an_older_commit_holds_nothing_newer(desk: Desk) -> None:
    newer = desk.commit(desk.owner, {"later.txt": "x\n"})
    made, ws = desk.create("HEAD~1")
    assert made.base == desk.git("rev-parse", "HEAD~1")
    assert not (ws / "later.txt").exists()
    assert desk.run("cat-file", "-e", newer, cwd=ws, check=False).returncode != 0


def test_a_shallow_repository_and_one_with_sha256_work_too(desk: Desk, tmp_path: Path) -> None:
    desk.commit(desk.owner, {"a.txt": "two\n"})
    shallow = tmp_path.resolve() / "shallow"
    desk.git("clone", "-q", "--depth=1", f"file://{desk.owner}", str(shallow))
    sha256 = tmp_path.resolve() / "sha256"
    sha256.mkdir()
    desk.git("init", "-q", "-b", "main", "--object-format=sha256", cwd=sha256)
    desk.commit(sha256, {"a.txt": "x\n"})
    for repo in (shallow, sha256):
        made = desk.delegations.create(repo, allowed=[repo])
        desk.commit(desk.delegations.path(made.id), {"new.txt": "x\n"})
        work = desk.fetch(made)
        assert (work.measured.commits, work.measured.files_changed) == (1, 1)
        assert not work.uncommitted_left_behind


def test_only_an_allowed_repository_and_a_commit_of_it(desk: Desk, tmp_path: Path) -> None:
    other = desk.repository(tmp_path.resolve() / "other", {"x": "x\n"})
    with pytest.raises(DelegationError, match="may not"):
        desk.delegations.create(other, allowed=[desk.owner])
    with pytest.raises(DelegationError, match="may not"):
        desk.delegations.create(desk.owner, allowed=[])
    with pytest.raises(DelegationError, match="not found"):
        desk.delegations.create(tmp_path / "nothing", allowed=[desk.owner])
    # A folder in a repository is not one, though git would look above it.
    with pytest.raises(DelegationError, match="not a git repository"):
        desk.delegations.create(desk.owner / "src", allowed=[desk.owner / "src"])
    for revision in ("--all", "nothing", "HEAD:a.txt", ""):
        with pytest.raises(DelegationError):
            desk.create(revision)
    assert desk.delegations.all() == []


def test_a_link_to_an_allowed_repository_is_that_repository(desk: Desk, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(desk.owner)
    assert desk.delegations.create(link, allowed=[desk.owner]).repo == desk.owner
    assert desk.delegations.create(desk.owner, allowed=[link]).repo == desk.owner


def test_each_one_of_a_day_has_its_own_id_and_a_failed_one_leaves_nothing(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)

    def create() -> str:
        return desk.delegations.create(desk.owner, allowed=[desk.owner], now=now).id

    assert [create(), create()] == ["d-20260102-01", "d-20260102-02"]

    def fail(*args: object) -> None:
        raise gitsafe.GitError("no")

    with monkeypatch.context() as patch:
        patch.setattr(gitsafe, "fill", fail)
        with pytest.raises(DelegationError, match="no"):
            create()
    assert [made.id for made in desk.delegations.all()] == ["d-20260102-01", "d-20260102-02"]
    assert len(list((desk.data / "delegations").iterdir())) == 2


# Fetching and measuring.


def test_what_is_measured(desk: Desk) -> None:
    made, ws = desk.create()
    assert desk.fetch(made).measured == Measurement(0, 0, 0, 0, 0, ())
    desk.commit(ws, {"a.txt": "uno\ndos\n", "tab\tand\nline.txt": "x\n"})
    # A worker that calls every file binary changes no number, but a zero byte does, and shows.
    desk.commit(ws, {".gitattributes": "* -diff\n", ".github/workflows/ci.yml": "on: push\n"})
    (ws / "src" / "app.py").unlink()
    head = desk.commit(ws, {"blob": "\0\n\0\n"})
    work = desk.fetch(made)
    assert work.head == head == desk.refs()[made.ref]
    assert work.measured == Measurement(
        commits=3,
        files_changed=6,
        lines_added=2 + 1 + 1 + 1,
        lines_removed=1 + 1,
        binary_files=1,
        sensitive_paths=(".gitattributes", ".github/workflows/ci.yml"),
    )
    assert not work.uncommitted_left_behind


def test_a_change_to_a_submodules_commit_counts(desk: Desk) -> None:
    made, ws = desk.create()
    desk.git("update-index", "--add", "--cacheinfo", f"160000,{made.base},.agents", cwd=ws)
    desk.git("commit", "-q", "-m", "x", cwd=ws)
    assert desk.fetch(made).measured == Measurement(1, 1, 1, 0, 0, (".agents",))


@pytest.mark.parametrize("change", ["changed", "new", "deleted", "staged"])
def test_uncommitted_work_is_seen(desk: Desk, change: str) -> None:
    made, ws = desk.create()
    if change == "deleted":
        (ws / "a.txt").unlink()
    else:
        (ws / ("a.txt" if change == "changed" else "n.txt")).write_text("ONE\n")
    if change == "staged":
        desk.git("add", "-A", cwd=ws)
    assert desk.fetch(made).uncommitted_left_behind
    assert sorted(path.name for path in ws.parent.iterdir()) == ["record.json", "workspace"]


def test_a_fetch_without_a_confinement_is_refused(desk: Desk) -> None:
    made, _ = desk.create()
    with pytest.raises(UnconfinedError):
        desk.delegations.fetch(made.id, None, audit=desk.audit, actor="cli", policy="p")
    assert made.ref not in desk.refs()
    assert rows(desk) == [("delegate-fetch", "cli", "refused", {"delegation": made.id})]


def test_a_fetch_that_cannot_be_recorded_brings_nothing_in(desk: Desk) -> None:
    made, ws = desk.create()
    desk.commit(ws, {"a.txt": "two\n"})
    refs, objects = desk.refs(), desk.objects()
    served: list[Path] = []

    class Notes(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            served.append(workspace)
            return argv

    with pytest.raises(AuditError):
        desk.delegations.fetch(made.id, Notes(), audit=broken_audit(), actor="cli", policy="p")
    assert (desk.refs(), desk.objects(), served) == (refs, objects, [])
    assert desk.delegations.get(made.id).head is None


def test_the_row_of_a_fetch_is_there_before_it_starts(desk: Desk) -> None:
    made, _ = desk.create()
    allowed = ("delegate-fetch", "cli", "allowed", {"delegation": made.id})
    seen: list[Any] = []

    class Looks(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            seen.extend(rows(desk))
            return argv

    desk.fetch(made, Looks())
    assert seen == rows(desk) == [allowed]


def test_a_fetch_that_fails_leaves_a_second_row(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    made, ws = desk.create()
    ids: dict[str, str] = {"delegation": made.id}

    def fail(*args: object) -> None:
        raise gitsafe.GitError("no")

    with monkeypatch.context() as patch:
        patch.setattr(gitsafe, "measure", fail)
        with pytest.raises(DelegationError, match="no"):
            desk.fetch(made)
    (ws / ".git" / "link").symlink_to("/")
    with pytest.raises(DelegationError, match="holds a link"):
        desk.fetch(made)
    assert rows(desk) == [
        ("delegate-fetch", "cli", "allowed", ids),
        ("delegate-fetch", "cli", "failed", ids | {"commit": made.base}),
        ("delegate-fetch", "cli", "allowed", ids),
        ("delegate-fetch", "cli", "failed", ids),
    ]


def test_the_confinement_gets_the_command_and_the_open_workspace(desk: Desk) -> None:
    made, ws = desk.create()
    seen: list[tuple[Sequence[str], Path, int]] = []

    class Notes(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            seen.append((argv, workspace, os.fstat(workspace_fd).st_ino))
            # What a sandbox does: run the command, with the descriptor there to mount.
            script = f'test -d /proc/self/fd/{workspace_fd}/.git && exec "$@"'
            return ["sh", "-c", script, "it's quoted", *argv]

    assert desk.fetch(made, Notes()).head == made.base
    [(argv, path, inode)] = seen
    assert (Path(argv[0]).name, argv[-1]) == ("git", "upload-pack")
    assert (path, inode) == (ws, ws.stat().st_ino)


def test_no_code_makes_the_confinement_of_the_tests() -> None:
    texts = {path: path.read_text() for path in SRC.rglob("*.py")}
    assert [path for path, text in texts.items() if "UnconfinedForTests" in text] == []


def test_who_starts_a_program_and_who_uses_the_package() -> None:
    """Only `gitsafe`, `sandbox` to try whether a sandbox starts, and `worker` start a program, and
    `worker` starts one. Outside the package, the map lists a repository's files with it and can do
    nothing else, `vigil doctor` tries the sandbox and can do nothing else, the service looks after
    what was left behind and can do nothing else, and `vigil delegate` is the one that runs a
    worker."""
    package = SRC / "delegate"
    the_doctor = SRC / "commands" / "doctor.py"
    the_map = SRC / "touches" / "repository.py"
    for path in SRC.rglob("*.py"):
        text = path.read_text()
        if path == the_map:
            assert re.findall(r"^[ \t]*(?:from|import) .*delegate.*$", text, re.MULTILINE) == [
                "from vigil.delegate import gitsafe"
            ]
            used = set(re.findall(r"\bgitsafe\.(\w+)", text))
            assert used == {"listing", "worktrees", "GitError"}
        elif path == the_doctor:
            assert re.findall(r"^[ \t]*(?:from|import) .*delegate.*$", text, re.MULTILINE) == [
                "from vigil.delegate import sandbox"
            ]
            used = set(re.findall(r"\bsandbox\.(\w+)", text))
            assert used == {"check", "SandboxError", "NotContained"}
        elif path == SRC / "web" / "app.py":
            assert re.findall(r"^[ \t]*(?:from|import) .*delegate.*$", text, re.MULTILINE) == [
                "        from vigil.delegate import upkeep"
            ]
            assert set(re.findall(r"\bupkeep\.(\w+)", text)) == {"run"}
        elif path == SRC / "commands" / "delegate.py":
            assert "subprocess" not in text and "os.system" not in text
        elif package not in path.parents:
            assert "vigil.delegate" not in text, path
        elif path.name == "sandbox.py":
            assert re.findall(r"subprocess\.(run|Popen|call|check_\w+)\(", text) == ["run"]
            assert "os.system" not in text
        elif path.name == "worker.py":
            assert re.findall(r"subprocess\.(run|Popen|call|check_\w+)\(", text) == ["Popen"]
            assert "os.system" not in text
        elif path.name != "gitsafe.py":
            assert "subprocess" not in text and "os.system" not in text, path


def test_a_second_fetch_replaces_the_first_and_a_failed_one_leaves_no_ref(desk: Desk) -> None:
    made, ws = desk.create()
    desk.commit(ws, {"a.txt": "two\n"})
    desk.fetch(made)
    second = desk.commit(ws, {"a.txt": "three\n"})
    assert desk.fetch(made).head == second
    desk.git("switch", "-q", "--detach", cwd=ws)
    desk.git("branch", "-q", "-D", made.branch, cwd=ws)
    with pytest.raises(DelegationError):
        desk.fetch(made)
    assert made.ref not in desk.refs()
    with pytest.raises(DelegationError, match="not at the commit"):
        desk.take(made)


def test_a_branch_that_git_refuses_quietly_is_an_error(desk: Desk) -> None:
    """Git exits with 0 when it does not take a branch because the workspace says it is shallow."""
    made, ws = desk.create()
    desk.fetch(made)
    head = desk.commit(ws, {"a.txt": "two\n"})
    (ws / ".git" / "shallow").write_text(f"{head}\n")
    with pytest.raises(DelegationError, match="refused the workspace's branch"):
        desk.fetch(made)
    assert made.ref not in desk.refs()


def test_a_branch_with_another_history_is_refused(desk: Desk) -> None:
    made, ws = desk.create()
    desk.git("switch", "-q", "--orphan", "new", cwd=ws)
    head = desk.commit(ws, {"x": "x\n"})
    desk.git("branch", "-q", "-f", made.branch, head, cwd=ws)
    with pytest.raises(DelegationError, match="no longer holds the commit"):
        desk.fetch(made)
    assert made.ref not in desk.refs()


def test_a_workspace_that_never_ends_is_given_up(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    made, ws = desk.create()
    monkeypatch.setattr(gitsafe, "TIMEOUT", 1.0)

    class Hangs(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            return ["sh", "-c", "sleep 60"]

    with pytest.raises(DelegationError, match="more than 1 seconds"):
        desk.fetch(made, Hangs())
    os.mkfifo(ws / ".gitignore")
    with pytest.raises(DelegationError, match="more than 1 seconds"):
        desk.fetch(made)


def test_a_reason_from_git_is_one_short_printable_line() -> None:
    assert gitsafe._reason(b"first\nlast\x1b[31m\xe2\x80\xae" + b"x" * 900) == (
        "last[31m" + "x" * (gitsafe.MAX_REASON - 8)
    )


# Taking and discarding.


def test_take_makes_one_branch_and_discard_leaves_it(desk: Desk) -> None:
    made, ws = desk.create()
    with pytest.raises(DelegationError, match="nothing was fetched"):
        desk.take(made)
    head = desk.commit(ws, {"a.txt": "two\n"})
    before = desk.refs()
    desk.fetch(made)
    assert desk.take(made) == f"delegate/{made.id}"
    branch = {f"refs/heads/delegate/{made.id}": head}
    assert desk.refs() == before | {made.ref: head} | branch
    assert desk.git("symbolic-ref", "HEAD") == "refs/heads/main"
    assert desk.git("status", "--porcelain") == ""
    assert "branch" not in (desk.owner / ".git" / "config").read_text()

    for again in (desk.take, desk.fetch):
        with pytest.raises(DelegationError, match="taken already"):
            again(made)
    desk.discard(made)
    assert desk.refs() == before | branch
    assert sorted(path.name for path in ws.parent.iterdir()) == ["record.json"]
    now = desk.delegations.get(made.id)
    assert (now.state, now.pruned) == ("taken", True)
    with pytest.raises(DelegationError, match="already"):
        desk.discard(made)

    target = {"delegation": made.id, "project": "owner"}
    assert rows(desk) == [
        ("delegate-take", "cli", "refused", target),
        ("delegate-fetch", "cli", "allowed", {"delegation": made.id}),
        ("delegate-take", "cli", "allowed", target),
        ("delegate-take", "cli", "refused", target),
        ("delegate-fetch", "cli", "refused", {"delegation": made.id}),
        ("delegate-discard", "cli", "allowed", target),
        ("delegate-discard", "cli", "refused", target),
    ]


def test_nothing_is_done_that_cannot_be_recorded(desk: Desk) -> None:
    made, ws = desk.create()
    desk.fetch(made)
    before = desk.refs()
    with pytest.raises(AuditError):
        desk.delegations.take(made.id, audit=broken_audit(), actor="cli", policy="p")
    with pytest.raises(AuditError):
        desk.delegations.discard(made.id, audit=broken_audit(), actor="cli", policy="p")
    late = datetime.now(UTC) + timedelta(days=15)
    expired = desk.delegations.expire(audit=broken_audit(), policy="p", now=late)
    assert expired.pruned == () and list(expired.failed) == [made.id]
    assert desk.refs() == before
    assert ws.is_dir()
    assert desk.delegations.get(made.id).state == "open"


def test_take_does_not_move_a_branch_or_trust_a_moved_ref(desk: Desk) -> None:
    made, ws = desk.create()
    desk.commit(ws, {"a.txt": "two\n"})
    head = desk.fetch(made).head
    desk.git("branch", made.branch, made.base)
    with pytest.raises(DelegationError, match="exists already"):
        desk.take(made)
    assert desk.refs()[f"refs/heads/{made.branch}"] == made.base
    desk.git("branch", "-D", made.branch)
    desk.git("update-ref", made.ref, made.base)
    with pytest.raises(DelegationError, match="not at the commit"):
        desk.take(made)
    # What a `take` that could not write its record leaves is taken the second time.
    desk.git("update-ref", made.ref, head)
    desk.git("branch", made.branch, head)
    assert desk.take(made) == made.branch
    assert desk.delegations.get(made.id).state == "taken"


def test_discard_deletes_what_a_worker_locked_and_follows_no_link(
    desk: Desk, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o500)
    made, ws = desk.create()
    (ws / "locked" / "deep").mkdir(parents=True)
    (ws / "locked" / "deep" / "f").touch()
    (ws / "link").symlink_to(outside)
    fd = os.open(ws, os.O_RDONLY)
    for _ in range(400):
        os.mkdir("d", dir_fd=fd)
        inner = os.open("d", os.O_RDONLY, dir_fd=fd)
        os.close(fd)
        fd = inner
    os.close(fd)
    (ws / "locked" / "deep").chmod(0)
    (ws / "locked").chmod(0)
    ws.chmod(0)
    # Fewer open files than the folders are deep.
    limits = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, limits[1]))
    try:
        desk.discard(made)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, limits)
    assert sorted(path.name for path in ws.parent.iterdir()) == ["record.json"]
    assert outside.stat().st_mode & 0o777 == 0o500


def test_discard_when_the_workspace_or_the_repository_is_gone(desk: Desk) -> None:
    first, ws = desk.create()
    second, _ = desk.create()
    shutil.rmtree(ws)
    with pytest.raises(DelegationError, match="is gone"):
        desk.fetch(first)
    desk.discard(first)
    desk.owner.rename(desk.owner.with_name("moved"))
    desk.discard(second)
    assert [made.state for made in desk.delegations.all()] == ["discarded", "discarded"]


def test_expiry_after_14_days(desk: Desk) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)

    def create(now: datetime = start) -> Delegation:
        made = desk.delegations.create(desk.owner, allowed=[desk.owner], now=now)
        desk.fetch(made)
        return made

    old, taken, discarded, broken = create(), create(), create(), create()
    young = create(start + timedelta(seconds=1))
    desk.take(taken)
    desk.discard(discarded)
    replaced = desk.delegations.path(broken.id)
    replaced.rename(replaced.with_name("aside"))
    replaced.symlink_to("aside")
    recorded = len(rows(desk))

    late = start + timedelta(days=14)
    done = desk.delegations.expire(audit=desk.audit, policy="p", now=late)
    assert done.pruned == (old.id,)
    assert list(done.failed) == [broken.id]
    states = {made.id: made.state for made in desk.delegations.all()}
    assert states == {
        old.id: "expired",
        taken.id: "taken",
        discarded.id: "discarded",
        broken.id: "open",
        young.id: "open",
    }
    refs = desk.refs()
    assert old.ref not in refs
    assert {taken.ref, broken.ref, young.ref} <= refs.keys()
    assert [row[:3] for row in rows(desk)[recorded:]] == [
        ("delegate-discard", "expiry", "allowed"),
        ("delegate-discard", "expiry", "refused"),
    ]
    with pytest.raises(DelegationError, match="expired already"):
        desk.take(old)


def test_nothing_to_expire_makes_no_folder(desk: Desk) -> None:
    assert desk.delegations.expire(audit=desk.audit, policy="p").pruned == ()
    assert desk.delegations.all() == []
    assert not desk.data.exists()


# Paths.


@pytest.mark.parametrize(
    "ident",
    ["..", "../x", "d-20260101-01/..", "d-20260101-01/../../x", "/etc", "", ".", "d-20260101-01\n",
     "D-20260101-01", "d-2026010-01", "d-20260101-1", "d-20260101-٠١", "d-20260101-01\0"],
)  # fmt: skip
def test_an_id_is_checked_by_its_pattern(desk: Desk, ident: str) -> None:
    for call in (desk.delegations.get, desk.delegations.path):
        with pytest.raises(DelegationError, match="not the id"):
            call(ident)
    with pytest.raises(DelegationError, match="not the id"):
        desk.delegations.discard(ident, audit=desk.audit, actor="cli", policy="p")
    assert not desk.data.exists()


def test_an_unknown_id(desk: Desk) -> None:
    with pytest.raises(DelegationError, match="there is no delegation"):
        desk.delegations.get("d-20260101-01")


@pytest.mark.parametrize("what", ["workspace", "delegation", "root"])
def test_a_symlink_on_the_way_is_refused(desk: Desk, what: str) -> None:
    """The workspace, or a folder above it, becomes a symlink between two calls, to a place that
    holds the very same files."""
    made, ws = desk.create()
    desk.fetch(made)
    before = desk.refs()
    path = {"workspace": ws, "delegation": ws.parent, "root": ws.parent.parent}[what]
    aside = desk.home / "aside"
    path.rename(aside)
    path.symlink_to(aside)
    for call in (desk.fetch, desk.discard):
        with pytest.raises(DelegationError, match="symlink"):
            call(made)
    with pytest.raises(DelegationError, match="symlink"):
        desk.delegations.path(made.id)
    assert desk.refs() == before
    assert aside.is_dir() and any(aside.iterdir())


def test_another_folder_in_the_workspaces_place_is_refused(desk: Desk) -> None:
    made, ws = desk.create()
    ws.rename(desk.home / "aside")
    shutil.copytree(desk.home / "aside", ws)
    for call in (desk.fetch, desk.discard):
        with pytest.raises(DelegationError, match="was replaced"):
            call(made)
    assert (ws / "a.txt").exists()


def test_a_workspace_replaced_during_the_fetch(desk: Desk) -> None:
    made, ws = desk.create()
    aside = desk.home / "aside"

    class Swaps(UnconfinedForTests):
        def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
            ws.rename(aside)
            ws.symlink_to(aside)
            return argv

    with pytest.raises(DelegationError, match="replaced while"):
        desk.fetch(made, Swaps())
    assert made.ref not in desk.refs()
    assert [row[2] for row in rows(desk)] == ["allowed", "failed"]


def test_uncommitted_work_is_looked_for_in_the_open_folder(desk: Desk) -> None:
    """Whatever the workspace's path leads to by then."""
    made, ws = desk.create()
    fd = os.open(ws, os.O_RDONLY)
    try:
        ws.rename(desk.home / "aside")
        ws.mkdir()
        (ws / "other").touch()
        assert not gitsafe.left_behind(desk.owner, made.base, fd, desk.home)
        (desk.home / "aside" / "new").touch()
        assert gitsafe.left_behind(desk.owner, made.base, fd, desk.home)
    finally:
        os.close(fd)


def test_a_data_directory_reached_through_a_link_works(desk: Desk) -> None:
    real = desk.home / "real"
    real.mkdir()
    desk.data.symlink_to(real)
    made, ws = desk.create()
    assert ws == real / "delegations" / made.id / "workspace"
    assert desk.fetch(made).head == made.base


def test_a_record_that_is_not_its_own_is_refused(desk: Desk) -> None:
    first, ws = desk.create()
    second, other = desk.create()
    record = ws.parent / "record.json"
    shutil.copy(other.parent / "record.json", record)
    with pytest.raises(DelegationError, match="not its own"):
        desk.fetch(first)
    record.write_text("{}")
    with pytest.raises(DelegationError, match="cannot be read"):
        desk.discard(first)
    assert [made.id for made in desk.delegations.all()] == [second.id]


# What is flagged.


@pytest.mark.parametrize(
    "path",
    """.github/workflows/ci.yml .GitHub/workflows/ci.yml .gitlab-ci.yml Jenkinsfile CLAUDE.md
    docs/claude.md AGENTS.md sub/AGENTS.md .claude/settings.json sub/.claude/skills/x/SKILL.md
    .agents/x.md .agents .mcp.json .gitattributes sub/.gitattributes .gitmodules .husky/x
    .githooks/x tools/hooks/pre-commit .pre-commit-config.yaml Makefile build.sh scripts/install.sh
    install.sh setup.py Dockerfile deploy/Dockerfile.hub CMakeLists.txt build.gradle.kts
    pyproject.toml requirements.txt requirements-dev.txt uv.lock package.json web/package-lock.json
    Cargo.toml go.mod Gemfile.lock .vscode/tasks.json""".split(),
)
def test_sensitive(path: str) -> None:
    assert is_sensitive(path)


@pytest.mark.parametrize(
    "path", "README.md src/app.py src/github/x.py docs/claude.html tests/test_x.py hooks/use.ts"
    " builder.py".split()
)  # fmt: skip
def test_not_sensitive(path: str) -> None:
    assert not is_sensitive(path)
