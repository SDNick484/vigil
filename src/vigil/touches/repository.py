"""Which files a repository on this machine has, and which of them are changed.

An agent may have written the repository's configuration, so nothing is run that it names
(`vigil.delegate.gitsafe.listing`), and nothing in the repository is written."""

import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from vigil.delegate import gitsafe
from vigil.touches.layout import FileSize

GitError = gitsafe.GitError
"""What git could not do. Only this module may use `vigil.delegate`."""
TIMEOUT = 20.0
"""Seconds that each git command may take."""
UNKNOWN_SIZE = 1_000
"""The size in bytes of a file whose own is not known."""

_AGENTS_TREE = re.compile(r"\A(?:\.claude/worktrees|\.worktrees)/[^/]+/(?=.)", re.DOTALL)
_ABOUT = re.compile(r"(?:  [^\n]*\n)*")
_SIZE = re.compile(r"^  size: ([0-9]{1,15})", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class Repository:
    """What one worktree holds. Paths are from its top folder."""

    files: tuple[FileSize, ...]
    changed: frozenset[str] | None
    """The files that are new or differ from the last commit; None when git could not say."""


def _tracked(listing: str) -> dict[str, int]:
    """The files in `git ls-files -z -t --debug`, with the sizes the index holds. Files that a
    sparse checkout leaves out are not in it. To ask for the size of the objects instead would make
    a partial clone download each one it lacks."""
    found: dict[str, int] = {}
    path: str | None = None
    for piece in listing.split("\0"):
        # The indented lines after a path's NUL are about it, and the next tag and path follow them.
        about = _ABOUT.match(piece)
        end = about.end() if about else 0
        if path is not None:
            size = _SIZE.search(piece, 0, end)
            found[path] = int(size[1]) if size else UNKNOWN_SIZE
        tag, _, name = piece[end:].partition(" ")
        path = name if name and tag not in ("S", "s") else None
    return found


def _size(path: str) -> int:
    """The size of a file that is not in the index; a link counts as itself."""
    try:
        status = os.lstat(path)
    except OSError:
        return UNKNOWN_SIZE
    return status.st_size if stat.S_ISREG(status.st_mode) else 0


def read(top: Path) -> Repository:
    """The files of the worktree whose top folder is `top`: those in its index that are on disk, and
    new ones that nothing in the repository ignores. Raises `vigil.delegate.gitsafe.GitError`."""
    listing = gitsafe.listing(top, timeout=TIMEOUT)
    sizes = _tracked(listing.index)
    if listing.status is None:
        changed = None
    else:
        changed = set()
        # Entries are "XY path": X is about the index, and Y about the file on disk.
        for entry in listing.status.split("\0"):
            state, path = entry[:2], entry[3:]
            if not path or path.endswith("/"):  # a folder is another repository inside this one
                continue
            if state[1] == "D" or state == "D ":
                sizes.pop(path, None)
                continue
            changed.add(path)
            if path not in sizes:
                sizes[path] = _size(f"{top}/{path}")
    files = tuple(FileSize(path, size) for path, size in sizes.items())
    return Repository(files, None if changed is None else frozenset(changed))


def find_top(path: str) -> Path | None:
    """The top folder of the worktree that the file at the absolute `path` is in, or would be."""
    for folder in Path(os.path.normpath(path)).parents:
        if os.path.lexists(folder / ".git"):
            return folder
    return None


def worktrees(top: Path) -> list[Path]:
    """The top folders of every worktree of the repository that has one at `top`, the main one
    first. Raises `vigil.delegate.gitsafe.GitError`."""
    found = gitsafe.worktrees(top, timeout=TIMEOUT)
    return found if top in found else [*found, top]  # git names a folder by its real path


def in_repository(path: str, roots: Iterable[Path]) -> str | None:
    """The absolute `path` as the repository with these worktrees names it: from the top folder of
    the innermost one it is in. None when it is in none. A worktree in a folder that agents make
    them in (`_AGENTS_TREE`) counts after it is deleted too, when git no longer names it."""
    path = os.path.normpath(path)
    inside = [f"{root}/" for root in roots if path.startswith(f"{root}/")]
    return _AGENTS_TREE.sub("", path[len(max(inside, key=len)) :]) if inside else None
