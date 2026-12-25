"""The files of a repository (`vigil.touches.repository`), of which an agent may have written the
configuration: nothing it names may run, and nothing in it may change."""

import os
from pathlib import Path

import pytest

from tests.delegation import Desk
from vigil.delegate.gitsafe import GitError
from vigil.touches.layout import FileSize
from vigil.touches.repository import find_top, in_repository, read, worktrees


@pytest.fixture
def repo(desk: Desk, tmp_path: Path) -> Path:
    """Tracked: `kept.py`, `src/changed.py`, `gone.py`. Then changed, deleted, and added to."""
    files = {
        "kept.py": "kept\n",
        "src/changed.py": "one\n",
        "gone.py": "gone\n",
        ".gitignore": "ignored*\n",
    }
    top = desk.repository(tmp_path / "work", files)
    (top / "src/changed.py").write_text("one\ntwo\n")
    (top / "gone.py").unlink()
    (top / "new é.py").write_text("new\n")
    (top / "ignored.log").write_text("x\n")
    (top / ".git/info").mkdir(exist_ok=True)
    (top / ".git/info/exclude").write_text("private*\n")
    (top / "private.txt").write_text("x\n")
    return top


PATHS = {"kept.py", "src/changed.py", ".gitignore", "new é.py"}


def tree(top: Path) -> dict[str, tuple[int, int]]:
    """The size and the time of everything under `top`."""
    found = {}
    for path in top.rglob("*"):
        status = path.lstat()
        found[str(path)] = (status.st_size, status.st_mtime_ns)
    return found


def test_the_files_and_which_are_changed(repo: Path) -> None:
    before = tree(repo)
    found = read(repo)
    assert {file.path for file in found.files} == PATHS
    assert found.changed == frozenset({"src/changed.py", "new é.py"})
    assert FileSize("new é.py", 4) in found.files
    assert tree(repo) == before


def test_a_repository_with_no_commit(desk: Desk, tmp_path: Path) -> None:
    top = tmp_path / "empty"
    top.mkdir()
    desk.git("init", "-q", cwd=top)
    assert read(top).files == ()
    (top / "a.py").write_text("a\n")
    (top / "b.py").write_text("b\n")
    desk.git("add", "a.py", cwd=top)
    found = read(top)
    assert {file.path for file in found.files} == {"a.py", "b.py"}
    assert found.changed == frozenset({"a.py", "b.py"})


def test_what_is_not_a_repository(tmp_path: Path) -> None:
    with pytest.raises(GitError):
        read(tmp_path)


def test_a_link_out_of_the_repository_is_not_followed(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "outside").write_text("x" * 5_000)
    (repo / "link").symlink_to(tmp_path / "outside")
    os.mkfifo(repo / "pipe")
    sizes = {file.path: file.size for file in read(repo).files}
    assert sizes["link"] < 5_000


# Nothing runs.


@pytest.fixture
def planted(desk: Desk, repo: Path, tmp_path: Path) -> Path:
    """Fill `repo` with programs, each of which makes the file that is returned."""
    ran = tmp_path / "ran"
    program = tmp_path / "program"
    program.write_text(f"#!/bin/sh\n: > '{ran}'\ncat\n")
    program.chmod(0o755)
    desk.commit(repo, {".gitattributes": "*.py filter=evil\n"})
    (repo / "src/changed.py").write_text("2\n")
    included = tmp_path / "included"
    included.write_text(f'[filter "evil"]\n\tclean = {program}\n')
    for key, value in {
        "include.path": included,
        "filter.evil.process": program,
        "core.fsmonitor": program,
        "core.hooksPath": tmp_path,
        "core.excludesFile": "/dev/zero",
    }.items():
        desk.git("config", key, str(value), cwd=repo)
    ran.unlink(missing_ok=True)
    return ran


def test_plain_git_runs_what_was_planted(desk: Desk, repo: Path, planted: Path) -> None:
    desk.git("-c", "core.excludesFile=", "status", cwd=repo)
    assert planted.exists()


def test_vigil_does_not(repo: Path, planted: Path) -> None:
    found = read(repo)
    assert not planted.exists()
    assert found.changed is not None and "src/changed.py" in found.changed


def test_an_exclude_file_that_never_ends_is_not_read(repo: Path) -> None:
    (repo / ".git/info/exclude").unlink()
    os.mkfifo(repo / ".git/info/exclude")
    assert "private.txt" in {file.path for file in read(repo).files}


# Settings that say how to compare.


def test_the_mode_of_a_file_counts_as_the_repository_says(desk: Desk, repo: Path) -> None:
    (repo / "kept.py").chmod(0o755)
    changed = read(repo).changed
    assert changed is not None and "kept.py" in changed
    # As on a Windows drive, where every file looks executable.
    desk.git("config", "core.fileMode", "false", cwd=repo)
    changed = read(repo).changed
    assert changed is not None and "kept.py" not in changed


def test_an_index_in_two_parts_is_read(desk: Desk, repo: Path) -> None:
    desk.git("update-index", "--split-index", cwd=repo)
    assert list((repo / ".git").glob("sharedindex.*"))
    assert {file.path for file in read(repo).files} == PATHS


# Which repository, and which file in it.


def test_worktrees_are_one_repository(desk: Desk, repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other tree"
    inside = repo / ".claude/worktrees/one"
    for number, path in enumerate((other, inside)):
        desk.git("worktree", "add", "-q", "-b", f"b{number}", str(path), cwd=repo)
    (inside / "deep").mkdir()
    assert find_top(str(repo / "src/not/there.py")) == repo
    assert find_top(str(inside / "deep/a.py")) == inside
    assert find_top("/a.py") is None
    for top in (repo, other, inside):
        roots = worktrees(top)
        assert set(roots) == {repo, other, inside}
        for path in (repo / "kept.py", other / "kept.py", inside / "kept.py"):
            assert in_repository(str(path), roots) == "kept.py"
    assert in_repository(str(tmp_path / "other tree 2/kept.py"), roots) is None
    assert in_repository(str(repo / "src/../kept.py"), roots) == "kept.py"
    assert in_repository(str(repo / "../elsewhere/kept.py"), roots) is None
    assert {file.path for file in read(inside).files} == {
        "kept.py",
        "src/changed.py",
        "gone.py",
        ".gitignore",
    }
