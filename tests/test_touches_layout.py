"""The treemap (`vigil.touches.layout`), held to the cases that codemap's layout, of which this one
is a port, is tested with too (`tests/fixtures/map/layout.json`)."""

import json
import random
import time
from pathlib import Path
from typing import Any

import pytest

from vigil.touches.layout import FileSize, Layout, layout

CASES = json.loads((Path(__file__).parent / "fixtures" / "map" / "layout.json").read_text())


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_shared_case(case: dict[str, Any]) -> None:
    drawn = layout([FileSize(*one) for one in case["files"]], case["cols"], case["rows"])
    tiles = [[t.kind, t.path, t.label, t.files, t.x, t.y, t.w, t.h] for t in drawn.tiles]
    assert tiles == case["tiles"]
    assert [[h.path, h.label, h.x, h.y, h.w] for h in drawn.headers] == case["headers"]
    assert sorted([path, *slot] for path, slot in drawn.slots.items()) == sorted(case["slots"])


def covered(drawn: Layout) -> list[int]:
    """How many tiles or headers are on each cell."""
    seen = [0] * (drawn.cols * drawn.rows)
    for x, y, w, h in [(t.x, t.y, t.w, t.h) for t in drawn.tiles] + [
        (h.x, h.y, h.w, 1) for h in drawn.headers
    ]:
        for row in range(y, y + h):
            for column in range(x, x + w):
                seen[row * drawn.cols + column] += 1
    return seen


def test_every_cell_is_covered_once_and_every_file_has_a_place() -> None:
    dice = random.Random(147)
    names = ["a", "b", "src", "lib", "x.py", "y.py", "é"]
    for _ in range(150):
        paths = {
            "/".join(dice.choices(names, k=dice.randrange(1, 7))) + f"{number}"
            for number in range(dice.randrange(1, 300))
        }
        files = [FileSize(path, dice.choice([0, 100, 5_000, 9_000_000])) for path in paths]
        drawn = layout(files, dice.randrange(1, 120), dice.randrange(1, 50))
        assert set(covered(drawn)) == {1}
        assert drawn.slots.keys() == paths
        assert sum(tile.files for tile in drawn.tiles) == len(paths)


def test_a_repository_made_to_be_awkward_is_drawn() -> None:
    """An agent can write any path into a repository."""
    deep = FileSize("d/" * 1_900 + "file", 9)
    stairs = [FileSize("d/" * depth + "file", 10_000) for depth in range(1_200)]
    for files in ([deep], [deep, FileSize("other", 5)], stairs):
        drawn = layout(files, 200, 60)
        assert set(covered(drawn)) == {1}
        assert drawn.slots.keys() == {file.path for file in files}


def test_a_large_repository_is_quick() -> None:
    files = [
        FileSize(f"pkg{number % 40}/part{number % 900}/file{number}.py", number % 20_000)
        for number in range(15_000)
    ]
    began = time.monotonic()
    layout(files, 200, 60)
    assert time.monotonic() - began < 3
