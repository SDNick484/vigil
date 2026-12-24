"""Git for delegation: the only module of `vigil.delegate` that runs it.

A workspace is hostile once a worker has run in it, and git runs programs that a repository's
configuration, hooks, and attributes name. So:

- **No command here uses a workspace's own git directory**, but for `fill`, which makes it, before
  any worker exists, and the serving side of `fetch`, which runs confined (`Confinement`).
- `fetch` and `measure` run in the owner's repository, and `measure` reads commits only.
- `left_behind` runs with an empty git directory of vigil's own.
- As a second layer, every command starts from an empty environment (`_env`), which leaves out the
  user's and the system's git configuration, and overrides the settings that name a program
  (`OVERRIDES`). The owner's repository has a configuration too, and its hooks and helpers do not
  run either.

This is what was tested with git 2.56.1. What another version does was not."""

import contextlib
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import tempfile
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from vigil.delegate.sensitive import is_sensitive

TIMEOUT = 600.0
"""Seconds a git command may take. A worker can make a workspace that takes for ever to read."""
MAX_REASON = 500

OVERRIDES: Mapping[str, str] = {
    "core.hooksPath": "/dev/null",
    "core.fsmonitor": "false",
    "core.untrackedCache": "false",
    "core.pager": "cat",
    "core.editor": "false",
    "core.sshCommand": "false",
    "core.askPass": "",
    "core.attributesFile": "/dev/null",
    "core.excludesFile": "/dev/null",
    # An empty value would run the path of the alternate itself.
    "core.alternateRefsCommand": "true",
    "credential.helper": "",
    "diff.external": "",
    "gc.auto": "0",
    "maintenance.auto": "false",
    "protocol.version": "2",
    "protocol.allow": "never",
    "protocol.file.allow": "always",
    "submodule.recurse": "false",
    "fetch.recurseSubmodules": "false",
    "fetch.writeCommitGraph": "false",
    "fetch.fsckObjects": "true",
    "transfer.fsckObjects": "true",
}
"""Not here: `uploadpack.packObjectsHook`. Git takes it only from the configuration that `_env`
leaves out or from the command line, and an empty value there makes it try to run an empty name."""

_OBJECT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class GitError(Exception):
    """Git failed, or found something that vigil refuses. The message is user-facing. It can end
    with git's own words, which a workspace can choose: one line of at most `MAX_REASON` printable
    characters."""


class UnconfinedError(Exception):
    """A fetch was asked for without a confinement for its serving side."""


class Confinement(Protocol):
    """How the serving side of a fetch is kept to the workspace. That side is `git upload-pack`,
    which reads the workspace's git directory: with the owner's access it would follow a borrowed
    object store into any repository of the owner's."""

    def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
        """The command that runs `argv` where nothing of the owner's can be read but the workspace,
        read-only, at the path `workspace`. Git appends the path of the workspace's `.git` as the
        last argument, and the command must hand it on to `argv`.

        `workspace_fd` is the workspace, open, and the command inherits it under that number. Mount
        that and not the path: the path can lead elsewhere by the time the command runs."""
        ...


def _program() -> tuple[str, str]:
    """Git's absolute path, and the `PATH` for it. A relative entry of `PATH` is left out: git runs
    with a workspace as its folder, where one would find the worker's programs."""
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    path = os.pathsep.join(entry for entry in entries if os.path.isabs(entry))
    found = shutil.which("git", path=path)
    if found is None:
        raise GitError("git was not found on PATH")
    return found, path


def _env(path: str) -> dict[str, str]:
    """The whole environment of a git command. `HOME` is not in it."""
    return {
        "PATH": path,
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "false",
        "GIT_SSH_COMMAND": "false",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_PAGER": "cat",
    }


def _argv(program: str, *args: str) -> list[str]:
    settings = [part for key, value in OVERRIDES.items() for part in ("-c", f"{key}={value}")]
    return [program, "--no-pager", *settings, *args]


def _reason(stderr: bytes) -> str:
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    last = lines[-1] if lines else "it gave no reason"
    return "".join(c for c in last if unicodedata.category(c)[0] != "C")[:MAX_REASON]


def _git(
    *args: str, cwd: Path | int, env: Mapping[str, str] | None = None, keep_fd: int | None = None
) -> str:
    """Run git in `cwd` (a folder, or one that is open) and return what it printed. `keep_fd` stays
    open in it and in what it starts. Raises `GitError`."""
    program, path = _program()
    try:
        process = subprocess.Popen(  # noqa: S603 - built here, and never a shell
            _argv(program, *args),
            # In the child, before it becomes git, `self` is the child, which has the descriptor.
            cwd=f"/proc/self/fd/{cwd}" if isinstance(cwd, int) else cwd,
            env=_env(path) | dict(env or {}),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=() if keep_fd is None else (keep_fd,),
            start_new_session=True,
        )
    except OSError as error:
        raise GitError(f"git {args[0]} could not start ({type(error).__name__})") from error
    with process:
        try:
            out, err = process.communicate(timeout=TIMEOUT)
        except BaseException as error:
            # The whole group: the serving side of a fetch is a child of git.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            if isinstance(error, subprocess.TimeoutExpired):
                raise GitError(f"git {args[0]} took more than {TIMEOUT:g} seconds") from error
            raise
    if process.returncode:
        raise GitError(f"git {args[0]} failed: {_reason(err)}")
    return out.decode("utf-8", "replace")


def _owner(repo: Path, *args: str, keep_fd: int | None = None) -> str:
    """Run git in the owner's repository, whose top folder is `repo`: git looks no higher."""
    return _git(*args, cwd=repo, env={"GIT_CEILING_DIRECTORIES": str(repo.parent)}, keep_fd=keep_fd)


def _absolute(repo: Path, *args: str) -> str:
    return _owner(repo, "rev-parse", "--path-format=absolute", *args).removesuffix("\n")


def resolve(repo: Path, revision: str) -> str:
    """The id of the commit that `revision` names in the owner's repository."""
    found = _owner(
        repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
    ).strip()
    if _OBJECT_ID.fullmatch(found) is None:
        raise GitError("git did not answer with a commit id")
    return found


def find_ref(repo: Path, ref: str) -> str | None:
    """The object that the ref with this full name points to, or None when there is no such ref."""
    listed = _owner(repo, "for-each-ref", "--format=%(refname) %(objectname)", ref)
    # `ref` also matches as a folder of refs.
    found = dict(line.split(" ") for line in listed.splitlines())
    return found.get(ref)


def create_ref(repo: Path, ref: str, commit: str) -> None:
    """Make `ref` in the owner's repository, and fail when it exists."""
    _owner(repo, "update-ref", "--no-deref", ref, commit, "0" * len(commit))


def delete_ref(repo: Path, ref: str) -> None:
    """Delete `ref` from the owner's repository. One that is not there is no error."""
    _owner(repo, "update-ref", "--no-deref", "-d", ref)


def fill(repo: Path, commit: str, workspace_fd: int, branch: str) -> None:
    """Make the open, empty folder a repository on the new branch `branch` at `commit`, checked out.

    This is a clone made in steps, for what `git clone` would add: a remote, the owner's other
    branches, and, from a repository that borrows objects, the borrowing. Here the workspace holds a
    copy of the commit and its history, which came through a pack, so it shares no file with the
    owner's object store."""
    program, _ = _program()
    object_format = _owner(repo, "rev-parse", "--show-object-format").strip()

    def git(*args: str) -> None:
        _git(*args, cwd=workspace_fd, env={"GIT_CEILING_DIRECTORIES": "/"})

    git(
        "init",
        "--quiet",
        "--template=",
        f"--object-format={object_format}",
        f"--initial-branch={branch}",
    )
    git(
        "fetch",
        *_FETCH,
        # For an owner's repository that is itself a shallow clone.
        "--update-shallow",
        "--update-head-ok",
        f"--upload-pack={shlex.join(_argv(program, 'upload-pack'))}",
        str(repo),
        f"{commit}:refs/heads/{branch}",
    )
    git("reset", "--quiet", "--hard", commit)


_FETCH = (
    "--quiet",
    "--no-tags",
    "--no-prune",
    "--no-recurse-submodules",
    "--no-write-fetch-head",
    "--no-auto-maintenance",
)


def confined(confinement: Confinement | None) -> Confinement:
    """The confinement, or `UnconfinedError` when there is none."""
    if confinement is None:
        raise UnconfinedError(
            "vigil fetches from a workspace only with the serving side of the fetch confined"
        )
    return confinement


def _refuse_borrowing(workspace_fd: int) -> None:
    """Raise `GitError` when the workspace's git directory leads out of itself: when it is not a
    folder, holds a link or anything else but folders and plain files, or names another object store
    or repository. `fill` makes none of these.

    This is a second layer. A worker that still runs can change it all back, and only the
    confinement stops that."""

    def cannot_read(error: OSError) -> None:
        raise error

    try:
        info = os.stat(".git", dir_fd=workspace_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise GitError("the workspace's .git is not a folder")
        for folder, folders, files, folder_fd in os.fwalk(
            ".git", dir_fd=workspace_fd, onerror=cannot_read
        ):
            for name in (*folders, *files):
                mode = os.stat(name, dir_fd=folder_fd, follow_symlinks=False).st_mode
                if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                    raise GitError("the workspace's .git holds a link or a special file")
            if folder == ".git/objects/info" and not {"alternates", "http-alternates"}.isdisjoint(
                files
            ):
                raise GitError("the workspace borrows objects from another repository")
            if folder == ".git" and "commondir" in files:
                raise GitError("the workspace's .git is part of another repository")
    except OSError as error:
        raise GitError(
            f"the workspace's .git could not be read ({type(error).__name__})"
        ) from error


def fetch(
    repo: Path,
    workspace: Path,
    workspace_fd: int,
    branch: str,
    ref: str,
    base: str,
    confinement: Confinement | None,
) -> str:
    """Copy `branch` of the workspace into `ref` of the owner's repository, and return its commit.
    `base` is the commit the workspace was made at, and the branch must still descend from it.

    `workspace_fd` is the workspace, open, and `workspace` its path. Raises `UnconfinedError`
    without a confinement, before it does anything, and `GitError`, after which there is no
    `ref`."""
    confinement = confined(confinement)
    # Git can refuse the branch and still exit with 0, and then an older ref must not pass for it.
    delete_ref(repo, ref)
    _refuse_borrowing(workspace_fd)
    program, _ = _program()
    # Git appends the path, and splits this as a shell does.
    serve = confinement.wrap(_argv(program, "upload-pack"), workspace, workspace_fd)
    try:
        _owner(
            repo,
            "fetch",
            *_FETCH,
            f"--upload-pack={shlex.join(serve)}",
            str(workspace / ".git"),
            f"+refs/heads/{branch}:{ref}",
            keep_fd=workspace_fd,
        )
        if not _leads_to(workspace, workspace_fd):
            raise GitError("the workspace was replaced while vigil fetched from it")
        head = find_ref(repo, ref)
        if head is None:
            raise GitError("git refused the workspace's branch")
        if resolve(repo, head) != head:
            raise GitError("the workspace's branch is not at a commit")
        if _owner(repo, "rev-list", "--max-count=1", base, f"^{head}"):
            raise GitError("the workspace's branch no longer holds the commit it started from")
    except BaseException:
        delete_ref(repo, ref)
        raise
    return head


def _leads_to(path: Path, fd: int) -> bool:
    try:
        return path.resolve() == path and os.path.samestat(os.lstat(path), os.fstat(fd))
    except OSError:
        return False


@dataclass(frozen=True, slots=True)
class Measurement:
    """What a worker's commits change, read from the commits. The paths are the worker's words:
    escape them wherever they are shown."""

    commits: int
    files_changed: int
    lines_added: int
    lines_removed: int
    binary_files: int
    sensitive_paths: tuple[str, ...]


def measure(repo: Path, base: str, head: str) -> Measurement:
    """Compare two commits of the owner's repository. A submodule counts as one line.

    Git counts no lines in a file it takes for binary, and one zero byte is enough for that. Those
    are counted apart (`binary_files`), so that small numbers do not pass for a small change. The
    attributes that call a file binary come from the owner's checkout, never from the worker."""
    commits = int(_owner(repo, "rev-list", "--count", f"{base}..{head}"))
    listed = _owner(
        repo,
        "diff-tree",
        "-r",
        "-z",
        "--numstat",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
        "--submodule=short",
        base,
        head,
    )
    rows = [row.split("\t", 2) for row in listed.split("\0") if row]
    return Measurement(
        commits=commits,
        files_changed=len(rows),
        lines_added=sum(int(added) for added, _, _ in rows if added != "-"),
        lines_removed=sum(int(removed) for _, removed, _ in rows if removed != "-"),
        binary_files=sum(added == "-" for added, _, _ in rows),
        sensitive_paths=tuple(path for _, _, path in rows if is_sensitive(path)),
    )


def left_behind(repo: Path, head: str, workspace_fd: int, scratch: Path) -> bool:
    """Whether the open workspace holds work that is not in `head`: a changed, missing, or new file
    that its `.gitignore` does not name. A change inside a submodule or another nested repository
    does not count.

    Git gets an empty git directory, made in the folder `scratch` for this one answer, that borrows
    the owner's objects. The workspace's own is not read, nor is that of a repository in it."""
    objects = _absolute(repo, "--git-path", "objects")
    if "\n" in objects:
        raise GitError("the repository's path holds a line break")
    object_format = _owner(repo, "rev-parse", "--show-object-format").strip()
    with tempfile.TemporaryDirectory(prefix="git-", dir=scratch) as folder:
        own = Path(folder)
        _git(
            "init",
            "--quiet",
            "--bare",
            "--template=",
            f"--object-format={object_format}",
            cwd=own,
        )
        alternates = own / "objects" / "info" / "alternates"
        alternates.parent.mkdir(exist_ok=True)
        alternates.write_text(f"{objects}\n", errors="surrogateescape")
        env = {"GIT_DIR": str(own), "GIT_WORK_TREE": "."}

        def git(*args: str) -> str:
            # The work tree is the folder git starts in, so it stays the one that is open here,
            # whatever its path leads to by then.
            return _git(*args, cwd=workspace_fd, env=env)

        git("config", "core.bare", "false")
        git("update-ref", "--no-deref", "HEAD", head)
        git("read-tree", head)
        return bool(
            git("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=all")
        )
