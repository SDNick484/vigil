"""What a shell command read (`vigil.touches.shell`), held to the cases that codemap's parser, of
which this one is a port, is tested with too (`tests/fixtures/map/shell.json`)."""

import json
import random
import time
from pathlib import Path
from typing import Any

import pytest

from vigil.touches.shell import Access, accesses

CASES = json.loads((Path(__file__).parent / "fixtures" / "map" / "shell.json").read_text())


@pytest.mark.parametrize(
    "case", CASES, ids=[f"{case['group']}: {case['command'] or '(empty)'}" for case in CASES]
)
def test_shared_case(case: dict[str, Any]) -> None:
    found = accesses(case["command"], case["stdout"])
    assert [[one.op, one.path, one.first, one.last] for one in found] == case["expected"]


def test_there_are_cases_of_every_kind() -> None:
    assert len(CASES) > 100
    assert {one[0] for case in CASES for one in case["expected"]} == {"read", "search", "delete"}


PIECES = (
    "cat head tail sed grep rg rm cd nl cut -n -5 -n5 +3 5,9p '5,9p' a.py src/b.py $X * ~ "
    "&& || | & ; > >> < << 2>&1 &> |& ( ) { } ` $( ' \" \\ # \n \t \r \0 é 日 - -- = X=1 {a,b}"
).split(" ")


def test_no_command_raises_or_takes_long() -> None:
    """The commands are whatever an agent wrote."""
    dice = random.Random(147)
    began = time.monotonic()
    for _ in range(5000):
        command = dice.choice(["", " "]).join(dice.choices(PIECES, k=dice.randrange(1, 14)))
        for one in accesses(command, "a.py:3:x\n:\n7:y\n"):
            assert one.path and not one.path.startswith("~")
            assert one.first is not None or one.last is None
    for long in ("\\" * 9_999, "cat a;" * 1_600, "cat a | " * 1_200, "'" * 9_999, "a&&" * 3_300):
        accesses(long, None)
    assert accesses("cat " + "a" * 10_000, None) == []
    assert time.monotonic() - began < 20


def test_a_number_longer_than_python_converts_is_passed_over() -> None:
    nines = "9" * 5_000
    for command in (f"sed -n {nines}p a", f"sed -n 1,{nines}p a", f"head -{nines} a"):
        assert accesses(command, None) == []
        assert accesses(command.replace(nines, "9"), None) != []
    assert accesses(f"tail -n {nines} a", None) == []
    assert accesses("rg -n x", f"a.py:{nines}:x") == [Access("a.py", "search", None, None)]


def test_a_search_never_gives_a_line_0() -> None:
    assert accesses("rg -n x a.py", "0:x") == [Access("a.py", "search", None, None)]
