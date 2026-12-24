"""The workspaces of delegations: making one, fetching and measuring the work done in it, and taking
or discarding that work.

Each delegation has a folder in vigil's data directory:

    delegations/<id>/record.json    what vigil knows of it (`Delegation`)
    delegations/<id>/workspace/     the worker's repository

The worker can reach `workspace/` and nothing above it. The record outlives the workspace, so an id
is not given out twice.

In the owner's repository vigil writes one hidden ref, `refs/vigil/delegations/<id>`, and, when the
owner takes the work, one branch, `delegate/<id>`.

**Paths.** An id is checked by its pattern. Every folder below the data directory is opened by its
name, from the open folder above it, and a symlink is refused (`_open_folder`). What is done with a
workspace is done through the open folder, or, where git needs a path, checked again after
(`vigil.delegate.gitsafe.fetch`). A workspace must also still be the folder that vigil made."""

import contextlib
import dataclasses
import fcntl
import json
import os
import re
import secrets
import stat
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from vigil.delegate import gitsafe
from vigil.delegate.gitsafe import Confinement, GitError, Measurement
from vigil.fleet.audit import AuditError, AuditLog

ROOT = "delegations"
WORKSPACE = "workspace"
RECORD = "record.json"
KEEP_FOR = timedelta(days=14)
"""How long a delegation that is neither taken nor discarded is kept."""
EXPIRY = "expiry"
"""Who discards a delegation that is too old, in the audit log."""

_ID = re.compile(r"d-[0-9]{8}-[0-9]{2,4}")
_MAX_PER_DAY = 9999
_FOLDER = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

State = Literal["open", "taken", "discarded", "expired"]


class DelegationError(Exception):
    """vigil refuses, or could not do, what was asked. The message is user-facing."""


@dataclass(frozen=True, slots=True)
class Delegation:
    """What vigil keeps of a delegation. `repo` is the top folder of the owner's repository, `base`
    the commit the workspace was made at, and `head` the commit last fetched from it."""

    id: str
    repo: Path
    base: str
    created_at: datetime
    workspace_inode: int
    head: str | None = None
    taken_at: datetime | None = None
    discarded_at: datetime | None = None
    expired_at: datetime | None = None

    @property
    def state(self) -> State:
        """Work that was taken stays taken when its workspace is discarded later."""
        if self.taken_at is not None:
            return "taken"
        if self.discarded_at is not None:
            return "discarded"
        return "open" if self.expired_at is None else "expired"

    @property
    def pruned(self) -> bool:
        """Whether the workspace and the hidden ref are gone."""
        return self.discarded_at is not None or self.expired_at is not None

    @property
    def ref(self) -> str:
        return f"refs/vigil/delegations/{self.id}"

    @property
    def branch(self) -> str:
        """The branch that `take` makes, and the worker's branch in the workspace."""
        return f"delegate/{self.id}"


@dataclass(frozen=True, slots=True)
class Work:
    """What vigil found in a workspace. `uncommitted_left_behind` is about files that no commit
    holds: they are not in the hidden ref."""

    head: str
    measured: Measurement
    uncommitted_left_behind: bool


@dataclass(frozen=True, slots=True)
class Expired:
    """What `Delegations.expire` did: the ids it pruned, and why it could not prune others."""

    pruned: tuple[str, ...]
    failed: Mapping[str, str]


class Delegations:
    """The delegations in the data directory `data_dir`."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir

    def create(
        self,
        repo: Path,
        revision: str = "HEAD",
        *,
        allowed: Collection[Path],
        now: datetime | None = None,
    ) -> Delegation:
        """Make a workspace from the commit that `revision` names in `repo`, which must be the top
        folder of a repository in `allowed`. Uncommitted changes are not in it."""
        now = now or datetime.now(UTC)
        try:
            top = repo.resolve(strict=True)
        except OSError as error:
            raise DelegationError("the repository's folder was not found") from error
        if top not in {path.resolve() for path in allowed}:
            raise DelegationError("vigil may not delegate work on this repository")
        base = _git(gitsafe.resolve, top, revision)
        with self._root(create=True) as root_fd:
            ident = _new_folder(root_fd, now)
            try:
                with _open_folder(ident, root_fd) as folder_fd:
                    fcntl.flock(folder_fd, fcntl.LOCK_EX)
                    os.mkdir(WORKSPACE, 0o700, dir_fd=folder_fd)
                    with _open_folder(WORKSPACE, folder_fd) as workspace_fd:
                        made = Delegation(ident, top, base, now, os.fstat(workspace_fd).st_ino)
                        # Before the work: what a crash leaves then expires like any other.
                        _save(made, folder_fd)
                        _git(gitsafe.fill, top, base, workspace_fd, made.branch)
            except BaseException:
                _remove(ident, root_fd)
                raise
        return made

    def path(self, ident: str) -> Path:
        """The workspace's path, checked: it leads to the folder that vigil made, through no
        symlink. It is only a path, so whoever mounts it does better to check it once more."""
        with self._opened(ident) as (found, folder_fd), _workspace(found, folder_fd):
            return self._workspace_path(ident)

    def get(self, ident: str) -> Delegation:
        with self._opened(ident) as (found, _):
            return found

    def all(self) -> list[Delegation]:
        """Every delegation whose record can be read, oldest first."""
        found = []
        for ident in self._ids():
            with contextlib.suppress(DelegationError):
                found.append(self.get(ident))
        return found

    def fetch(
        self,
        ident: str,
        confinement: Confinement | None,
        *,
        audit: AuditLog,
        actor: str,
        policy: str,
    ) -> Work:
        """Copy the worker's commits to the hidden ref and measure them.

        The audit row comes first: this is when something a worker made enters the owner's
        repository. Raises `vigil.fleet.audit.AuditError`, with nothing done, when it cannot be
        written, and `vigil.delegate.gitsafe.UnconfinedError` without a confinement."""
        with (
            self._opened(ident) as (found, folder_fd),
            audit.action(
                "delegate-fetch", actor=actor, policy=policy, targets={"delegation": found.id}
            ) as action,
        ):
            if found.state != "open":
                raise DelegationError(f"{ident} is {found.state} already")
            confinement = gitsafe.confined(confinement)
            with _workspace(found, folder_fd) as workspace_fd:
                action.allow()
                head = _git(
                    gitsafe.fetch,
                    found.repo,
                    self._workspace_path(ident),
                    workspace_fd,
                    found.branch,
                    found.ref,
                    found.base,
                    confinement,
                )
                # For the second row, when what follows fails.
                action.targets["commit"] = head
                _save(dataclasses.replace(found, head=head), folder_fd)
                scratch = self._workspace_path(ident).parent
                return Work(
                    head,
                    _git(gitsafe.measure, found.repo, found.base, head),
                    _git(gitsafe.left_behind, found.repo, head, workspace_fd, scratch),
                )

    def take(self, ident: str, *, audit: AuditLog, actor: str, policy: str) -> str:
        """Make the branch `delegate/<id>` at the commit that was fetched and measured, and return
        the branch's name. Nothing else: no merge, no push, and no checkout.

        The audit row comes first. Raises `vigil.fleet.audit.AuditError`, with nothing done, when it
        cannot be written."""
        with (
            self._opened(ident) as (found, folder_fd),
            audit.action(
                "delegate-take", actor=actor, policy=policy, targets=_targets(found)
            ) as action,
        ):
            if found.state != "open":
                raise DelegationError(f"{ident} is {found.state} already")
            if found.head is None:
                raise DelegationError(f"nothing was fetched from {ident} yet")
            if _git(gitsafe.find_ref, found.repo, found.ref) != found.head:
                raise DelegationError(f"{found.ref} is not at the commit that vigil measured")
            branch = f"refs/heads/{found.branch}"
            there = _git(gitsafe.find_ref, found.repo, branch)
            # At the same commit it is what an earlier `take` made and could not record.
            if there not in (None, found.head):
                raise DelegationError(f"the branch {found.branch} exists already")
            action.allow()
            if there is None:
                _git(gitsafe.create_ref, found.repo, branch, found.head)
            _save(dataclasses.replace(found, taken_at=datetime.now(UTC)), folder_fd)
            return found.branch

    def discard(self, ident: str, *, audit: AuditLog, actor: str, policy: str) -> None:
        """Delete the hidden ref and the workspace. A branch that `take` made stays. The audit row
        comes first, as in `take`."""
        self._prune(ident, audit=audit, actor=actor, policy=policy, expire=None)

    def expire(self, *, audit: AuditLog, policy: str, now: datetime | None = None) -> Expired:
        """Mark each delegation that was neither taken nor discarded in `KEEP_FOR` as expired, and
        delete what `discard` deletes. One that cannot be pruned does not hold up the others."""
        now = now or datetime.now(UTC)
        pruned: list[str] = []
        failed: dict[str, str] = {}
        for ident in self._ids():
            try:
                if self._prune(ident, audit=audit, actor=EXPIRY, policy=policy, expire=now):
                    pruned.append(ident)
            except (DelegationError, AuditError) as error:
                failed[ident] = str(error)
        return Expired(tuple(pruned), failed)

    def _prune(
        self, ident: str, *, audit: AuditLog, actor: str, policy: str, expire: datetime | None
    ) -> bool:
        with self._opened(ident) as (found, folder_fd):
            if expire is not None and (
                found.state != "open" or expire - found.created_at < KEEP_FOR
            ):
                return False
            with audit.action(
                "delegate-discard", actor=actor, policy=policy, targets=_targets(found)
            ) as action:
                if found.pruned:
                    raise DelegationError(f"{ident} is {found.state} already")
                # Before anything is deleted: a workspace that is not vigil's own is left alone. One
                # that is gone is what an earlier try left.
                if _is_there(WORKSPACE, folder_fd):
                    # `O_PATH`: a worker can make its folder one that cannot be read.
                    with _workspace(found, folder_fd, os.O_PATH):
                        pass
                action.allow()
                # A repository that is gone took its refs with it.
                if found.repo.is_dir():
                    _git(gitsafe.delete_ref, found.repo, found.ref)
                for name in os.listdir(folder_fd):
                    if name != RECORD:
                        _remove(name, folder_fd)
                if expire is None:
                    done = dataclasses.replace(found, discarded_at=datetime.now(UTC))
                else:
                    done = dataclasses.replace(found, expired_at=expire)
                _save(done, folder_fd)
                return True

    def _workspace_path(self, ident: str) -> Path:
        return self._data_dir.resolve() / ROOT / ident / WORKSPACE

    def _ids(self) -> list[str]:
        try:
            with self._root() as root_fd:
                return sorted(name for name in os.listdir(root_fd) if _ID.fullmatch(name))
        except FileNotFoundError:
            return []

    @contextlib.contextmanager
    def _root(self, *, create: bool = False) -> Iterator[int]:
        # What leads to the data directory is the owner's to choose, symlinks included.
        if create:
            self._data_dir.mkdir(parents=True, exist_ok=True)
        with _open_folder(str(self._data_dir.resolve(strict=True)), None) as data_fd:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(ROOT, 0o700, dir_fd=data_fd)
            with _open_folder(ROOT, data_fd) as root_fd:
                yield root_fd

    @contextlib.contextmanager
    def _opened(self, ident: str) -> Iterator[tuple[Delegation, int]]:
        """The delegation and its open folder, which nobody else has open meanwhile."""
        if _ID.fullmatch(ident) is None:
            raise DelegationError("that is not the id of a delegation")
        with contextlib.ExitStack() as stack:
            try:
                root_fd = stack.enter_context(self._root())
                folder_fd = stack.enter_context(_open_folder(ident, root_fd))
            except FileNotFoundError as error:
                raise DelegationError(f"there is no delegation {ident}") from error
            fcntl.flock(folder_fd, fcntl.LOCK_EX)
            yield _load(ident, folder_fd), folder_fd


def _git[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """`call`, with git's failure as a `DelegationError`."""
    try:
        return call(*args, **kwargs)
    except GitError as error:
        raise DelegationError(str(error)) from error


def _targets(found: Delegation) -> dict[str, object]:
    return {"delegation": found.id, "project": found.repo.name}


@contextlib.contextmanager
def _open_folder(name: str, parent_fd: int | None, flags: int = os.O_RDONLY) -> Iterator[int]:
    """The folder `name` of the open folder `parent_fd`, open. A symlink is refused, and so is
    anything else that is not a folder. Raises `FileNotFoundError` when there is none."""
    try:
        fd = os.open(name, flags | _FOLDER, dir_fd=parent_fd)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise DelegationError(
            "a folder of vigil's data directory is a symlink, or cannot be opened"
        ) from error
    try:
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _workspace(found: Delegation, folder_fd: int, flags: int = os.O_RDONLY) -> Iterator[int]:
    """The delegation's workspace, open, when it is still the folder that vigil made."""
    with contextlib.ExitStack() as stack:
        try:
            fd = stack.enter_context(_open_folder(WORKSPACE, folder_fd, flags))
        except FileNotFoundError as error:
            raise DelegationError(f"the workspace of {found.id} is gone") from error
        if os.fstat(fd).st_ino != found.workspace_inode:
            raise DelegationError(f"the workspace of {found.id} was replaced")
        yield fd


def _new_folder(root_fd: int, now: datetime) -> str:
    for number in range(1, _MAX_PER_DAY + 1):
        ident = f"d-{now:%Y%m%d}-{number:02}"
        try:
            os.mkdir(ident, 0o700, dir_fd=root_fd)
        except FileExistsError:
            continue
        return ident
    raise DelegationError("too many delegations in one day")


def _is_there(name: str, dir_fd: int) -> bool:
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _remove(name: str, dir_fd: int) -> None:
    """Delete `name` from the open folder `dir_fd`, with all that is in it. No symlink is followed.

    A worker can make folders that may not be read or changed, and folders nested deeper than a
    process may have files open. So each is unlocked, and what is in it is moved up before it is
    emptied in its turn."""
    try:
        if not stat.S_ISDIR(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
            os.unlink(name, dir_fd=dir_fd)
            return
        _unlock(name, dir_fd)
        pending = [name]
        while pending:
            current = pending.pop()
            with _open_folder(current, dir_fd) as fd:
                with os.scandir(fd) as entries:
                    found = [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]
                for inner, is_folder in found:
                    if is_folder:
                        _unlock(inner, fd)
                        moved = f".delete-{secrets.token_hex(8)}"
                        os.rename(inner, moved, src_dir_fd=fd, dst_dir_fd=dir_fd)
                        pending.append(moved)
                    else:
                        os.unlink(inner, dir_fd=fd)
            os.rmdir(current, dir_fd=dir_fd)
    except OSError as error:
        raise DelegationError(
            f"the workspace could not be deleted ({type(error).__name__})"
        ) from error


def _unlock(name: str, dir_fd: int) -> None:
    """Give the folder `name` the mode 0700. A symlink stays as it is, and so does what it leads
    to."""
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            os.chmod(f"/proc/self/fd/{fd}", 0o700)
    finally:
        os.close(fd)


def _save(found: Delegation, folder_fd: int) -> None:
    """Write the record in one step: a reader finds the old one or the new one."""
    values = {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in dataclasses.asdict(found).items()
    }
    text = json.dumps(values | {"repo": os.fspath(found.repo)}, indent=2)
    draft = f".{RECORD}-{secrets.token_hex(4)}"
    try:
        fd = os.open(
            draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=folder_fd
        )
        with open(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(fd)
        os.replace(draft, RECORD, src_dir_fd=folder_fd, dst_dir_fd=folder_fd)
    except OSError as error:
        raise DelegationError(
            f"the record of {found.id} could not be written ({type(error).__name__})"
        ) from error


def _load(ident: str, folder_fd: int) -> Delegation:
    def when(value: object) -> datetime | None:
        return None if value is None else datetime.fromisoformat(str(value))

    try:
        fd = os.open(RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder_fd)
        with open(fd, encoding="utf-8") as file:
            values = json.load(file)
        found = Delegation(
            id=str(values["id"]),
            repo=Path(values["repo"]),
            base=str(values["base"]),
            created_at=datetime.fromisoformat(values["created_at"]),
            workspace_inode=int(values["workspace_inode"]),
            head=None if values["head"] is None else str(values["head"]),
            taken_at=when(values["taken_at"]),
            discarded_at=when(values["discarded_at"]),
            expired_at=when(values["expired_at"]),
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DelegationError(f"the record of {ident} cannot be read") from error
    if found.id != ident or not found.repo.is_absolute():
        raise DelegationError(f"the record of {ident} is not its own")
    return found
