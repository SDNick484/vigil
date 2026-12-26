"""What the map page draws: one repository's files as tiles, and what agents did in them.

Nothing here runs by itself. An answer is made when a page asks for one, from the touch store and
from what git says of the repository, and holds paths and line numbers only."""

import contextlib
import hashlib
import os
import stat
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from vigil.fleet.store import RunRow
from vigil.harness import Touch, TouchOp
from vigil.touches import repository
from vigil.touches.layout import FileSize, Layout, layout
from vigil.touches.store import KEEP, open_store, recent, utc_now

LIST_AGAIN = 3.0
"""Seconds that a list of files is used again, or ten times what git took when that is more."""
FIND_AGAIN = 30.0
"""Seconds that the repository of a folder, and its worktrees, are remembered."""
MAX_TREES = 8
"""Worktrees of one repository that are listed at most: the main one, and those used last."""
MAX_COUNTED = 4 * 1024 * 1024
"""The size in bytes of the largest file whose lines are counted."""
STUCK = timedelta(minutes=10)
"""How long a call without a result counts as running at most."""
CHANGES: frozenset[TouchOp] = frozenset({"edit", "create", "delete"})

type Lines = list[int] | None
"""The first and the last line; None when they are not known."""


@dataclass(frozen=True, slots=True)
class Repo:
    """A repository with all its worktrees."""

    id: str
    main: Path
    """The top folder of its main worktree."""
    roots: tuple[Path, ...]


@dataclass(slots=True)
class _File:
    """What is known of one file in the window."""

    path: str
    where: str = ""
    """The absolute path it was last touched at."""
    ranges: dict[str, list[tuple[int, int]]] = field(
        default_factory=lambda: {"search": [], "read": [], "edit": []}
    )
    whole: set[str] = field(default_factory=set)
    """The operations whose lines are not known."""
    agents: set[tuple[str, str]] = field(default_factory=set)
    failed: bool = False
    last: Touch | None = None


def _joined(ranges: Iterable[tuple[int, int]]) -> list[list[int]]:
    """`ranges` in order, with those that overlap or follow each other made one."""
    found: list[list[int]] = []
    for first, last in sorted(ranges):
        if found and first <= found[-1][1] + 1:
            found[-1][1] = max(found[-1][1], last)
        else:
            found.append([first, last])
    return found


def _lines(touch: Touch) -> Lines:
    if touch.first_line is None or touch.last_line is None:
        return None
    return [touch.first_line, touch.last_line]


def _is_told(touch: Touch, run: RunRow | None, now: datetime) -> bool:
    """Whether the touch says something: a failed read does not, nor does a call with no result
    once its run has stopped, as when it was interrupted."""
    if touch.ok is False:
        return touch.op in CHANGES
    if touch.ok is None:
        stopped = run is not None and (
            run.ended_at is not None or (run.state == "idle" and run.state_at > touch.ts)
        )
        return not stopped and now - touch.ts < STUCK
    return True


def _gathered(touches: Iterable[tuple[str, Touch]]) -> dict[str, _File]:
    """What the touches, oldest first, each with its path in the repository, add up to."""
    files: dict[str, _File] = {}
    for path, touch in touches:
        file = files.setdefault(path, _File(path))
        file.last, file.where = touch, touch.path
        if touch.op in CHANGES and touch.ok is not None:
            file.failed = not touch.ok
        if touch.ok is False:
            continue
        if touch.op != "search":
            file.agents.add((touch.harness, touch.run))
        if touch.op == "delete":
            file.ranges = {"search": [], "read": [], "edit": []}
            file.whole.clear()
            continue
        kind = "edit" if touch.op == "create" else touch.op
        if touch.first_line is None or touch.last_line is None:
            file.whole.add(kind)
        else:
            file.ranges[kind].append((touch.first_line, touch.last_line))
    return files


def _names(repos: Sequence[Repo]) -> list[str]:
    """What to call each repository: its folder, with the one above when two have the same."""
    count = Counter(repo.main.name for repo in repos)
    return [
        repo.main.name if count[repo.main.name] == 1 else "/".join(repo.main.parts[-2:])
        for repo in repos
    ]


class _Lister:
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
        self._lister = _Lister(monotonic)
        self._lock = threading.Lock()
        self._drawn: tuple[tuple[str, int, int], list[FileSize], str, Layout] | None = None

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
        tiles are left out when `have` names the layout they are in."""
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
        used: dict[str, tuple[Repo, list[Touch]]] = {}
        for touch in reversed(self._touches(now)):
            repo = self._lister.repo_of(touch.path)
            if repo is not None:
                used.setdefault(repo.id, (repo, []))[1].append(touch)
        repos = [repo for repo, _ in used.values()]  # the one used last is first
        answer: dict[str, Any] = {
            "now": now.isoformat(),
            "minutes": minutes,
            "harnesses": self._harnesses,
            "repositories": [
                {"id": repo.id, "name": name, "at": used[repo.id][1][0].ts.isoformat()}
                for repo, name in zip(repos, _names(repos), strict=True)
            ],
            "repo": None,
            "listed": True,
            "layout": None,
            "tiles": [],
            "headers": [],
            "changed": [],
            "files": [],
            "runs": [],
        }
        if not repos:
            return answer
        chosen, touches = used.get(wanted or "") or used[repos[0].id]
        since = now - timedelta(minutes=minutes)
        known = runs(sorted({touch.run for touch in touches}))
        told: list[tuple[str, Touch]] = []
        for touch in reversed(touches):
            path = repository.in_repository(touch.path, chosen.roots)
            if path and touch.ts >= since and _is_told(touch, known.get(touch.run), now):
                told.append((path, touch))
        # The main worktree, and then those that agents used, the last one first.
        tops = {chosen.main: None}
        for touch in touches:
            top = self._lister.top_of(touch.path)
            if top is not None and touch.ts >= since and len(tops) < MAX_TREES:
                tops[top] = None
        listed = self._lister.files(tops)
        files, changed = listed or ([], set[str]())
        name, drawn = self._layout(chosen.id, files, cols, rows)
        return answer | {
            "repo": chosen.id,
            "listed": listed is not None,
            "layout": name,
            "tiles": None if have == name else [_tile(tile) for tile in drawn.tiles],
            "headers": None
            if have == name
            else [
                {"path": h.path, "label": h.label, "x": h.x, "y": h.y, "w": h.w}
                for h in drawn.headers
            ],
            "changed": sorted(
                {
                    slot.tile
                    for path in changed
                    if (slot := drawn.slots.get(path)) and drawn.tiles[slot.tile].kind == "file"
                }
            ),
            "files": [
                self._file(file, chosen.main, drawn, changed)
                for file in sorted(
                    _gathered(told).values(), key=lambda file: _at(file.last), reverse=True
                )
                # What was only searched, and is no file that git names, is most often a folder.
                if file.agents or file.failed or file.path in drawn.slots or listed is None
            ],
            "runs": _runs(told, known),
        }

    def _touches(self, now: datetime) -> list[Touch]:
        if not self._store.is_file():
            return []  # opening it would make it
        with contextlib.closing(open_store(self._store)) as conn:
            return recent(conn, now - KEEP)

    def _layout(self, repo: str, files: list[FileSize], cols: int, rows: int) -> tuple[str, Layout]:
        key = (repo, cols, rows)
        if self._drawn is None or self._drawn[0] != key or self._drawn[1] != files:
            drawn = layout(files, cols, rows)
            name = hashlib.sha256(repr((key, drawn.tiles)).encode("utf-8", "replace")).hexdigest()
            self._drawn = (key, files, name[:12], drawn)
        return self._drawn[2], self._drawn[3]

    def _file(self, file: _File, main: Path, drawn: Layout, changed: set[str]) -> dict[str, Any]:
        assert file.last is not None  # each has a touch
        slot = drawn.slots.get(file.path)
        ranges = {kind: _joined(found) for kind, found in file.ranges.items()}
        total = None
        if slot is not None:
            total = self._lister.count(file.where)
            if total is None:  # as when its worktree is gone
                total = self._lister.count(f"{main}/{file.path}")
        if total is not None:
            total = max([total, 1, *(last for found in ranges.values() for _, last in found)])
        return {
            "path": file.path,
            "tile": None if slot is None else slot.tile,
            "start": None if slot is None else slot.start,
            "end": None if slot is None else slot.end,
            "total": total,
            "ranges": ranges,
            "whole": sorted(file.whole),
            "agents": len(file.agents),
            "failed": file.failed,
            "changed": file.path in changed,
            "last": _use(file.last),
        }


def _at(touch: Touch | None) -> datetime:
    assert touch is not None
    return touch.ts


def _tile(tile: Any) -> dict[str, Any]:
    names = ("kind", "path", "label", "files", "x", "y", "w", "h")
    return {name: getattr(tile, name) for name in names}


def _use(touch: Touch) -> dict[str, Any]:
    """One touch, without its path."""
    return {
        "op": touch.op,
        "lines": _lines(touch),
        "ok": touch.ok,
        "run": touch.run,
        "harness": touch.harness,
        "at": touch.ts.isoformat(),
    }


def _runs(told: Sequence[tuple[str, Touch]], known: Mapping[str, RunRow]) -> list[dict[str, Any]]:
    """The runs of these touches, in the order of their first, each with its last."""
    found: dict[tuple[str, str], tuple[str, Touch]] = {}
    for path, touch in told:
        found[touch.harness, touch.run] = (path, touch)
    rows = []
    for (harness, run), (path, touch) in found.items():
        row = known.get(run)
        rows.append(
            {
                "run": run,
                "harness": harness,
                "label": None if row is None else row.label or row.kind,
                "parent": None if row is None else row.parent_run,
                "ended": row is not None and row.ended_at is not None,
                "last": {"path": path, **_use(touch)},
            }
        )
    return rows
