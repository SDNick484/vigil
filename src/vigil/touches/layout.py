"""A treemap on a grid of character cells: files and a size in, tiles out, and nothing else.

Items keep the order of their names and are halved by weight, so a small change to the list of files
moves few tiles, and cuts at whole cells leave no gaps and no overlaps. It is a port of
`src/layout.ts` of SDNick484/codemap, and both are held to the same cases
(`tests/fixtures/map/layout.json`)."""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple

MIN_CELLS = 4
"""Cells that each item needs, or its folder is drawn as one tile."""
MAX_SHARE = 0.05
"""The most of the map that one file may take."""
MIN_BYTES = 256
"""What an empty file counts as, so that it can be seen."""
CELL_ASPECT = 2
"""How many times taller than wide a cell is."""
MAX_DEPTH = 100
"""Folders drawn inside one another at most; the next one is drawn as one tile. Without a limit, a
path made for it could go deeper than Python can follow. codemap has no such limit."""


class FileSize(NamedTuple):
    path: str
    size: int


@dataclass(frozen=True, slots=True)
class Tile:
    kind: Literal["file", "folder"]
    path: str
    """The file, or the folder the tile stands for (empty for the root)."""
    label: str
    files: int
    """How many files the tile stands for."""
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True, slots=True)
class Header:
    """The name of a folder, one cell high, above what is in it."""

    path: str
    label: str
    x: int
    y: int
    w: int


class Slot(NamedTuple):
    """Where a file is: its tile, by number, and which part of it, from 0 to 1 in reading order."""

    tile: int
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class Layout:
    cols: int
    rows: int
    tiles: list[Tile] = field(default_factory=list)
    headers: list[Header] = field(default_factory=list)
    slots: dict[str, Slot] = field(default_factory=dict)


@dataclass(eq=False, slots=True)
class _Item:
    """A file, or a folder when it has `items`."""

    name: str
    path: str
    weight: float = 0
    count: int = 0
    items: dict[str, _Item] | None = None

    def sorted(self) -> list[_Item]:
        return sorted((self.items or {}).values(), key=lambda item: item.name)

    def files(self) -> list[str]:
        """The paths of the files in it, in order."""
        found: list[str] = []
        rest = [self]
        while rest:
            item = rest.pop()
            if item.items is None:
                found.append(item.path)
            else:
                rest.extend(reversed(item.sorted()))
        return found


@dataclass(frozen=True, slots=True)
class _Rect:
    x: int
    y: int
    w: int
    h: int


def _weight(items: Iterable[_Item]) -> float:
    # Not `sum`, which rounds floats otherwise than adding one by one, as codemap does.
    total: float = 0
    for item in items:
        total += item.weight
    return total


def _size_cap(sizes: Iterable[int]) -> float:
    """The size above which files count as that size, so that none is over its share."""
    ordered = sorted((max(size, MIN_BYTES) for size in sizes), reverse=True)
    share = max(MAX_SHARE, 2 / max(1, len(ordered)))
    rest = sum(ordered)
    # With the `count` largest cut to `cap`: cap = share * (count * cap + rest)
    for count, size in enumerate(ordered):
        room = 1 - share * count
        if room <= 0:
            break
        cap = share * rest / room
        if size <= cap:
            return cap
        rest -= size
    return ordered[-1] if ordered else MIN_BYTES


def _tree(files: Sequence[FileSize]) -> _Item:
    cap = _size_cap(file.size for file in files)
    root = _Item("", "", items={})
    for path, size in files:
        weight = min(cap, max(size, MIN_BYTES))
        *folders, name = path.split("/")
        folder = root
        folder.weight += weight
        folder.count += 1
        for part in folders:
            assert folder.items is not None  # made with some
            inner = folder.items.get(part)
            if inner is None or inner.items is None:
                inner = folder.items[part] = _Item(part, f"{folder.path}{part}/", items={})
            folder = inner
            folder.weight += weight
            folder.count += 1
        assert folder.items is not None
        folder.items[name] = _Item(name, path, weight, 1)
    return root


def _cut(rect: _Rect, share: float, before: int, after: int) -> tuple[_Rect, _Rect] | None:
    """Cut `rect` in two at a whole cell near `share`, and leave each side the cells its items
    need."""
    is_wide = rect.w >= rect.h * CELL_ASPECT
    for cells in (MIN_CELLS, 1):
        for across in (is_wide, not is_wide):
            length, depth = (rect.w, rect.h) if across else (rect.h, rect.w)
            low = max(1, math.ceil(before * cells / depth))
            high = length - max(1, math.ceil(after * cells / depth))
            if low > high:
                continue
            at = min(high, max(low, math.floor(length * share + 0.5)))
            if across:
                return replace(rect, w=at), replace(rect, x=rect.x + at, w=rect.w - at)
            return replace(rect, h=at), replace(rect, y=rect.y + at, h=rect.h - at)
    return None


class _Drawing:
    def __init__(self, out: Layout) -> None:
        self.out = out

    def tile(
        self,
        kind: Literal["file", "folder"],
        path: str,
        label: str,
        rect: _Rect,
        items: Iterable[_Item],
    ) -> None:
        paths = [found for item in items for found in item.files()]
        number, count = len(self.out.tiles), len(paths)
        self.out.tiles.append(Tile(kind, path, label, count, rect.x, rect.y, rect.w, rect.h))
        for index, found in enumerate(paths):
            self.out.slots[found] = Slot(number, index / count, (index + 1) / count)

    def rest(self, items: Sequence[_Item], parent: str, rect: _Rect) -> None:
        """Items with no room of their own share one tile of the folder they are in."""
        total = sum(item.count for item in items)
        self.tile("folder", parent, f"+{total} files", rect, items)

    def folder(self, folder: _Item, rect: _Rect, depth: int) -> None:
        # src/main/java with nothing beside it reads as one folder.
        names = [folder.name] if folder.name else []
        while folder.items is not None and len(folder.items) == 1:
            (only,) = folder.items.values()
            if only.items is None:
                break
            folder = only
            names.append(folder.name)
        label = "/".join(names)
        items = folder.sorted()
        has_header = label != "" and len(items) > 1 and rect.h >= 4 and rect.w >= 8
        body = replace(rect, y=rect.y + 1, h=rect.h - 1) if has_header else rect
        room = body.w * body.h // MIN_CELLS
        if depth and (len(items) > room or depth > MAX_DEPTH):
            self.tile("folder", folder.path, f"{label}/", rect, [folder])
            return
        if has_header:
            self.out.headers.append(Header(folder.path, f"{label}/", rect.x, rect.y, rect.w))
        if len(items) <= room:
            self.split(items, body, folder.path, depth)
            return
        # The root cannot be one tile: it keeps its heaviest items, and the rest share a tile.
        kept = set(sorted(items, key=lambda item: -item.weight)[: max(0, room - 1)])
        rest = [item for item in items if item not in kept]
        parts = _cut(body, _weight(rest) / folder.weight, 1, len(kept)) if kept else None
        if parts is None:
            self.rest(items, folder.path, body)
            return
        self.rest(rest, folder.path, parts[0])
        self.split([item for item in items if item in kept], parts[1], folder.path, depth)

    def split(self, items: Sequence[_Item], rect: _Rect, parent: str, depth: int) -> None:
        """Draw `items`, which are in the folder `parent`, into `rect`."""
        waiting = [(items, rect)]
        while waiting:
            items, rect = waiting.pop()
            if len(items) == 1:
                (item,) = items
                if item.items is None:
                    self.tile("file", item.path, item.name, rect, items)
                else:
                    self.folder(item, rect, depth + 1)
                continue
            half = _weight(items) / 2
            left = items[0].weight
            at = 1
            while at < len(items) - 1 and abs(left + items[at].weight - half) < abs(left - half):
                left += items[at].weight
                at += 1
            parts = _cut(rect, left / _weight(items), at, len(items) - at)
            if parts is None:
                self.rest(items, parent, rect)
                continue
            waiting += [(items[at:], parts[1]), (items[:at], parts[0])]


def layout(files: Sequence[FileSize], cols: int, rows: int) -> Layout:
    """The map of `files`, which have different paths, on a grid of `cols` by `rows` cells."""
    out = Layout(cols, rows)
    if files and cols > 0 and rows > 0:
        _Drawing(out).folder(_tree(files), _Rect(0, 0, cols, rows), 0)
    return out
