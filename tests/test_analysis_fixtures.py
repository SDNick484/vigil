import subprocess
import sys
from pathlib import Path

from tests.conftest import ANALYSIS_FIXTURES, COPY, MAIN

BUILD = ANALYSIS_FIXTURES / "build.py"


def _files(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix != ".py" and "__pycache__" not in path.parts
    }


def test_fixtures_are_generated(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(BUILD), str(tmp_path)], check=True)
    generated = _files(tmp_path)
    assert sorted(generated) == [
        f"{MAIN}.jsonl",
        f"{MAIN}/subagents/agent-aaaa1111.jsonl",
        f"{MAIN}/subagents/agent-aaaa1111.meta.json",
        f"{MAIN}/subagents/agent-bbbb2222.jsonl",
        f"{MAIN}/subagents/agent-bbbb2222.meta.json",
        f"{COPY}.jsonl",
    ]
    assert _files(ANALYSIS_FIXTURES) == generated


def test_fixtures_have_markers() -> None:
    for name in (
        f"{MAIN}.jsonl",
        f"{COPY}.jsonl",
        f"{MAIN}/subagents/agent-aaaa1111.jsonl",
        f"{MAIN}/subagents/agent-bbbb2222.jsonl",
    ):
        assert b"LEAK-MARKER" in (ANALYSIS_FIXTURES / name).read_bytes(), name


def test_copy_starts_as_main() -> None:
    """COPY's first records are MAIN's from the first prompt to the interrupt marker, byte for
    byte except the session id."""
    main = (ANALYSIS_FIXTURES / f"{MAIN}.jsonl").read_bytes().split(b"\n")
    copy = (ANALYSIS_FIXTURES / f"{COPY}.jsonl").read_bytes().split(b"\n")
    start = next(i for i, line in enumerate(main) if b'"uuid":"p1"' in line)
    end = next(i for i, line in enumerate(main) if b'"uuid":"i1"' in line)
    shared = [line.replace(MAIN.encode(), COPY.encode()) for line in main[start : end + 1]]
    assert copy[: len(shared)] == shared
