"""One repository's files as tiles, and what agents did in them, as the plain data a page draws.

All of it is made from what it is given: paths from the repository's top folder, sizes, and line
numbers."""

import hashlib
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from vigil.fleet.store import RunRow
from vigil.harness import TouchOp
from vigil.maps.layout import FileSize, Layout, layout

STUCK = timedelta(minutes=10)
"""How long a call without a result counts as running at most."""
CHANGES: frozenset[TouchOp] = frozenset({"edit", "create", "delete"})
LAYOUTS_KEPT = 4
"""How many layouts are kept to be used again."""

type Lines = list[int] | None
"""The first and the last line; None when they are not known."""


@dataclass(frozen=True, slots=True)
class Use:
    """One use of a file of the repository by one tool call."""

    ts: datetime
    harness: str
    run: str
    path: str
    """From the repository's top folder."""
    op: TouchOp
    first_line: int | None
    last_line: int | None
    ok: bool | None
    """Whether the call succeeded; None while it runs."""
    where: str | None = None
    """The absolute path it was at, where that is known. It is never in what is drawn."""


@dataclass(slots=True)
class _File:
    """What is known of one file in the window."""

    path: str
    ranges: dict[str, list[tuple[int, int]]] = field(
        default_factory=lambda: {"search": [], "read": [], "edit": []}
    )
    whole: set[str] = field(default_factory=set)
    """The operations whose lines are not known."""
    agents: set[tuple[str, str]] = field(default_factory=set)
    failed: bool = False
    last: Use | None = None


def _joined(ranges: Iterable[tuple[int, int]]) -> list[list[int]]:
    """`ranges` in order, with those that overlap or follow each other made one."""
    found: list[list[int]] = []
    for first, last in sorted(ranges):
        if found and first <= found[-1][1] + 1:
            found[-1][1] = max(found[-1][1], last)
        else:
            found.append([first, last])
    return found


def _lines(use: Use) -> Lines:
    if use.first_line is None or use.last_line is None:
        return None
    return [use.first_line, use.last_line]


def _is_told(use: Use, run: RunRow | None, now: datetime) -> bool:
    """Whether the use says something: a failed read does not, nor does a call with no result
    once its run has stopped, as when it was interrupted."""
    if use.ok is False:
        return use.op in CHANGES
    if use.ok is None:
        stopped = run is not None and (
            run.ended_at is not None or (run.state == "idle" and run.state_at > use.ts)
        )
        return not stopped and now - use.ts < STUCK
    return True


def _gathered(uses: Iterable[Use]) -> dict[str, _File]:
    """What the uses, oldest first, add up to for each file."""
    files: dict[str, _File] = {}
    for use in uses:
        file = files.setdefault(use.path, _File(use.path))
        file.last = use
        if use.op in CHANGES and use.ok is not None:
            file.failed = not use.ok
        if use.ok is False:
            continue
        if use.op != "search":
            file.agents.add((use.harness, use.run))
        if use.op == "delete":
            file.ranges = {"search": [], "read": [], "edit": []}
            file.whole.clear()
            continue
        kind = "edit" if use.op == "create" else use.op
        if use.first_line is None or use.last_line is None:
            file.whole.add(kind)
        else:
            file.ranges[kind].append((use.first_line, use.last_line))
    return files


def nothing(now: datetime, minutes: int, harnesses: Mapping[str, str]) -> dict[str, Any]:
    """The answer when there is no repository to draw. `harnesses` is what each harness tells of a
    file (`vigil.harness.Capabilities.touches`)."""
    return {
        "now": now.isoformat(),
        "minutes": minutes,
        "harnesses": dict(harnesses),
        "repositories": [],
        "repo": None,
        "listed": True,
        "layout": None,
        "tiles": [],
        "headers": [],
        "changed": [],
        "files": [],
        "runs": [],
    }


class Drawer:
    """Draws repositories, and keeps the last few layouts. For one thread at a time."""

    def __init__(self) -> None:
        self._layouts: OrderedDict[tuple[str, int, int], tuple[Sequence[FileSize], str, Layout]] = (
            OrderedDict()
        )

    def draw(
        self,
        repo: str,
        files: Sequence[FileSize] | None,
        changed: Iterable[str],
        uses: Iterable[Use],
        *,
        cols: int,
        rows: int,
        since: datetime,
        now: datetime,
        runs: Mapping[str, RunRow],
        total: Callable[[Use], int | None],
        have: str | None = None,
    ) -> dict[str, Any]:
        """The part of the answer that is about the repository `repo`, on a grid of `cols` by `rows`
        cells. `files` are None when they could not be listed. `uses` are in order of time, the
        oldest first, and those before `since` are left out. `total` gives how many lines the file
        of a use has, when that is known. The tiles are left out when `have` names the layout they
        are in."""
        told = [use for use in uses if use.ts >= since and _is_told(use, runs.get(use.run), now)]
        name, drawn = self._layout(repo, files or (), cols, rows)
        marked = set(changed)
        return {
            "repo": repo,
            "listed": files is not None,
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
                    for path in marked
                    if (slot := drawn.slots.get(path)) and drawn.tiles[slot.tile].kind == "file"
                }
            ),
            "files": [
                _file(file, drawn, marked, total)
                for file in sorted(
                    _gathered(told).values(), key=lambda file: _last(file).ts, reverse=True
                )
                # What was only searched, and is no file that git names, is most often a folder.
                if file.agents or file.failed or file.path in drawn.slots or files is None
            ],
            "runs": _runs(told, runs),
        }

    def _layout(
        self, repo: str, files: Sequence[FileSize], cols: int, rows: int
    ) -> tuple[str, Layout]:
        key = (repo, cols, rows)
        known = self._layouts.get(key)
        if known is None or known[0] != files:
            drawn = layout(files, cols, rows)
            name = hashlib.sha256(repr((key, drawn.tiles)).encode("utf-8", "replace")).hexdigest()
            known = self._layouts[key] = (files, name[:12], drawn)
        self._layouts.move_to_end(key)
        while len(self._layouts) > LAYOUTS_KEPT:
            self._layouts.popitem(last=False)
        return known[1], known[2]


def _last(file: _File) -> Use:
    assert file.last is not None  # each has a use
    return file.last


def _file(
    file: _File, drawn: Layout, changed: set[str], total_of: Callable[[Use], int | None]
) -> dict[str, Any]:
    last = _last(file)
    slot = drawn.slots.get(file.path)
    ranges = {kind: _joined(found) for kind, found in file.ranges.items()}
    total = None if slot is None else total_of(last)
    if total is not None:
        total = max([total, 1, *(end for found in ranges.values() for _, end in found)])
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
        "last": _use(last),
    }


def _tile(tile: Any) -> dict[str, Any]:
    names = ("kind", "path", "label", "files", "x", "y", "w", "h")
    return {name: getattr(tile, name) for name in names}


def _use(use: Use) -> dict[str, Any]:
    """One use, without its path."""
    return {
        "op": use.op,
        "lines": _lines(use),
        "ok": use.ok,
        "run": use.run,
        "harness": use.harness,
        "at": use.ts.isoformat(),
    }


def _runs(told: Iterable[Use], known: Mapping[str, RunRow]) -> list[dict[str, Any]]:
    """The runs of these uses, in the order of their first, each with its last."""
    found: dict[tuple[str, str], Use] = {}
    for use in told:
        found[use.harness, use.run] = use
    rows = []
    for (harness, run), use in found.items():
        row = known.get(run)
        rows.append(
            {
                "run": run,
                "harness": harness,
                "label": None if row is None else row.label or row.kind,
                "parent": None if row is None else row.parent_run,
                "ended": row is not None and row.ended_at is not None,
                "last": {"path": use.path, **_use(use)},
            }
        )
    return rows
