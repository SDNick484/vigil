"""This machine's map: what the touch store, git, and the disk say, put together for
`vigil.maps.draw` to draw.

Nothing here runs by itself. An answer is made when a page asks for one, and holds paths and line
numbers only."""

import contextlib
import hashlib
import os
import stat
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from vigil.fleet.store import RunRow
from vigil.harness import Touch
from vigil.maps.draw import Drawer, Use, nothing
from vigil.maps.layout import FileSize
from vigil.touches import repository
from vigil.touches.store import KEEP, open_store, recent, utc_now

LIST_AGAIN = 3.0
"""Seconds that a list of files is used again, or ten times what git took when that is more."""
FIND_AGAIN = 30.0
"""Seconds that the repository of a folder, and its worktrees, are remembered."""
MAX_TREES = 8
"""Worktrees of one repository that are listed at most: the main one, and those used last."""
MAX_COUNTED = 4 * 1024 * 1024
"""The size in bytes of the largest file whose lines are counted."""


@dataclass(frozen=True, slots=True)
class Repo:
    """A repository with all its worktrees."""

    id: str
    main: Path
    """The top folder of its main worktree."""
    roots: tuple[Path, ...]


def stored(store: Path, now: datetime) -> list[Touch]:
    """The touches of the last day in the store at `store`, oldest first."""
    if not store.is_file():
        return []  # opening it would make it
    with contextlib.closing(open_store(store)) as conn:
        return recent(conn, now - KEEP)


def uses(touches: Sequence[Touch], repo: Repo) -> Iterator[Use]:
    """These touches, the last one first, as uses of the files of `repo`, the oldest first."""
    for touch in reversed(touches):
        path = repository.in_repository(touch.path, repo.roots)
        if path:
            yield Use(
                ts=touch.ts,
                harness=touch.harness,
                run=touch.run,
                path=path,
                op=touch.op,
                first_line=touch.first_line,
                last_line=touch.last_line,
                ok=touch.ok,
                where=touch.path,
            )


def _names(repos: Sequence[Repo]) -> list[str]:
    """What to call each repository: its folder, with the one above when two have the same."""
    count = Counter(repo.main.name for repo in repos)
    return [
        repo.main.name if count[repo.main.name] == 1 else "/".join(repo.main.parts[-2:])
        for repo in repos
    ]


class Lister:
    """What git and the disk say, remembered for a short time."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._found_at = float("-inf")
        self._tops: dict[str, Path | None] = {}
        self._repos: dict[Path, Repo] = {}
        self._lists: dict[Path, tuple[float, repository.Repository | None]] = {}
        self._counts: dict[str, tuple[tuple[int, int, int], int]] = {}

    def begin(self) -> None:
        """Forget what is too old."""
        now = self._clock()
        if now - self._found_at >= FIND_AGAIN:
            self._found_at = now
            self._tops.clear()
            self._repos.clear()
        self._lists = {top: known for top, known in self._lists.items() if known[0] > now}

    def top_of(self, path: str) -> Path | None:
        folder = os.path.dirname(path)
        if folder not in self._tops:
            self._tops[folder] = repository.find_top(path)
        return self._tops[folder]

    def repo_of(self, path: str) -> Repo | None:
        """The repository that the file at `path` is in."""
        top = self.top_of(path)
        if top is None:
            return None
        if top not in self._repos:
            try:
                roots = repository.worktrees(top)
            except repository.GitError:
                roots = [top]
            name = hashlib.sha256(os.fsencode(roots[0])).hexdigest()[:12]
            repo = Repo(name, roots[0], tuple(roots))
            self._repos |= dict.fromkeys(roots, repo)
        return self._repos[top]

    def used(self, touches: Sequence[Touch]) -> dict[str, tuple[Repo, list[Touch]]]:
        """The repositories in which these touches, oldest first, used a file, by their ids. The one
        used last is first, and so is the last touch of each."""
        found: dict[str, tuple[Repo, list[Touch]]] = {}
        for touch in reversed(touches):
            repo = self.repo_of(touch.path)
            if repo is not None:
                found.setdefault(repo.id, (repo, []))[1].append(touch)
        return found

    def tops(self, repo: Repo, touches: Iterable[Touch]) -> list[Path]:
        """The worktrees of `repo` to list: the main one, and then those that `touches`, the last
        one first, used."""
        tops = {repo.main: None}
        for touch in touches:
            top = self.top_of(touch.path)
            if top is not None and len(tops) < MAX_TREES:
                tops[top] = None
        return list(tops)

    def lines(self, where: str, path: str, repo: Repo) -> int | None:
        """How many lines the file used at the absolute path `where`, which is `path` in `repo`, has
        now. When its worktree is gone, it is the main one's."""
        found = self.count(where)
        return self.count(f"{repo.main}/{path}") if found is None else found

    def _list(self, top: Path) -> repository.Repository | None:
        known = self._lists.get(top)
        if known is not None:
            return known[1]
        began = self._clock()
        try:
            found = repository.read(top)
        except repository.GitError:
            found = None
        now = self._clock()
        self._lists[top] = (now + max(LIST_AGAIN, 10 * (now - began)), found)
        return found

    def files(self, tops: Iterable[Path]) -> tuple[list[FileSize], set[str]] | None:
        """The files of these worktrees together, and those that are changed in one of them; None
        when git can list none."""
        listed = [found for top in tops if (found := self._list(top)) is not None]
        if not listed:
            return None
        files: dict[str, FileSize] = {}
        changed: set[str] = set()
        for one in listed:
            for file in one.files:
                files.setdefault(file.path, file)
            changed |= one.changed or frozenset()
        return list(files.values()), changed

    def count(self, path: str) -> int | None:
        """How many lines the file at `path` has; None when it is not a plain file, or too large. It
        is read for that alone."""
        try:
            opened = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            status = os.fstat(opened)
            if not stat.S_ISREG(status.st_mode) or status.st_size > MAX_COUNTED:
                return None
            key = (status.st_ino, status.st_size, status.st_mtime_ns)
            known = self._counts.get(path)
            if known is not None and known[0] == key:
                return known[1]
            with open(opened, "rb", closefd=False) as file:
                text = file.read(MAX_COUNTED)
        except OSError:
            return None
        finally:
            os.close(opened)
        lines = text.count(b"\n") + (text != b"" and not text.endswith(b"\n"))
        self._counts[path] = (key, lines)
        return lines


class Maps:
    """Makes the maps that a page asks for, from the touch store at `store`. `harnesses` is what
    each harness tells of a file (`vigil.harness.Capabilities.touches`). One map is made at a time,
    from any thread."""

    def __init__(
        self,
        store: Path,
        harnesses: Mapping[str, str],
        *,
        clock: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._harnesses = dict(harnesses)
        self._clock = clock
        self._lister = Lister(monotonic)
        self._lock = threading.Lock()
        self._drawer = Drawer()

    def read(
        self,
        *,
        cols: int,
        rows: int,
        minutes: int,
        runs: Callable[[list[str]], Mapping[str, RunRow]],
        repo: str | None = None,
        have: str | None = None,
    ) -> dict[str, Any]:
        """The map of the repository `repo` on a grid of `cols` by `rows` cells, with what was done
        in it in the last `minutes`, as plain data. Without `repo`, or when no agent used a file in
        it for a day, it is the one used last. `runs` gives what is known of runs by their ids. The
        tiles are left out when `have` names the layout they are in. `elsewhere` counts the files
        used in the last day that are in no repository."""
        with self._lock:
            return self._read(cols, rows, minutes, runs, repo, have)

    def _read(
        self,
        cols: int,
        rows: int,
        minutes: int,
        runs: Callable[[list[str]], Mapping[str, RunRow]],
        wanted: str | None,
        have: str | None,
    ) -> dict[str, Any]:
        now = self._clock()
        self._lister.begin()
        told = stored(self._store, now)
        used = self._lister.used(told)
        repos = [repo for repo, _ in used.values()]  # the one used last is first
        elsewhere = {
            touch.path
            for touch in told
            if touch.ok is not False and self._lister.repo_of(touch.path) is None
        }
        answer = nothing(now, minutes, self._harnesses) | {"elsewhere": len(elsewhere)}
        if not repos:
            return answer
        chosen, touches = used.get(wanted or "") or used[repos[0].id]
        since = now - timedelta(minutes=minutes)
        listed = self._lister.files(
            self._lister.tops(chosen, (touch for touch in touches if touch.ts >= since))
        )
        files, changed = listed or (None, set[str]())

        def total(use: Use) -> int | None:
            assert use.where is not None  # `uses` gives it
            return self._lister.lines(use.where, use.path, chosen)

        return (
            answer
            | {
                "repositories": [
                    {"id": repo.id, "name": name, "at": used[repo.id][1][0].ts.isoformat()}
                    for repo, name in zip(repos, _names(repos), strict=True)
                ]
            }
            | self._drawer.draw(
                chosen.id,
                files,
                changed,
                uses(touches, chosen),
                cols=cols,
                rows=rows,
                since=since,
                now=now,
                runs=runs(sorted({touch.run for touch in touches})),
                total=total,
                have=have,
            )
        )
