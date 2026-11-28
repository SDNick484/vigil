import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from vigil.analysis.records import (
    NAME_CHARS,
    PR_URL,
    clean_id,
    clean_name,
    integer,
    iso,
    ms_between,
    read_records,
    when,
)

FIXTURES = Path(__file__).parent / "fixtures" / "transcripts"
HANDMADE = FIXTURES / "handmade" / "11111111-1111-4111-8111-111111111111.jsonl"
PLAIN = FIXTURES / "2.1.312" / "7fb815ab-28b5-4123-85d0-64e6fd3b4141.jsonl"


def test_clean_name() -> None:
    assert len(clean_name("x" * 10_000)) == NAME_CHARS == 200
    assert clean_name("a\x1b[31mb‮c\n") == "a[31mbc"
    for value in (5, None, "", "​", ["Bash"], True):
        assert clean_name(value) == "unknown"
    # Line and paragraph separators, private use and unassigned code points go too.
    assert clean_name("a b cd\U000e0001e") == "abcde"
    assert clean_name("  Bash  ") == "Bash"
    assert clean_name("mcp__fixture__echo") == "mcp__fixture__echo"


def test_clean_id() -> None:
    assert clean_id("toolu_C1") == "toolu_C1"
    assert clean_id("​") is None
    assert clean_id(7) is None
    assert clean_id(None) is None


def test_read_records_tolerant() -> None:
    records, source = read_records(HANDMADE)
    assert source.skipped_lines == 2  # the cut JSON line and the JSON array
    assert source.partial_last_line is True
    assert source.bytes == HANDMADE.stat().st_size
    assert source.lines == 6
    lines = HANDMADE.read_bytes().split(b"\n")
    assert [r.line for r in records] == [1, 4, 5, 6]
    for record in records[1:]:
        assert json.loads(lines[record.line - 1])["uuid"] == record.data["uuid"]
    assert records[0].data["uuid"] == "u1"  # invalid UTF-8 replaced, not skipped


def test_read_records_complete_file() -> None:
    records, source = read_records(PLAIN)
    assert source.partial_last_line is False
    assert source.skipped_lines == 0
    assert source.lines == len(PLAIN.read_bytes().splitlines())
    assert len(records) == source.lines


def test_read_records_partial_valid_json_not_read(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    path.write_bytes(b'{"type":"user"}\n\n{"type":"assistant"}')
    records, source = read_records(path)
    assert [r.data["type"] for r in records] == ["user"]
    assert source.skipped_lines == 0  # the blank line is not counted
    assert source.partial_last_line is True
    assert source.lines == 2


def test_read_records_missing(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        read_records(tmp_path / "missing.jsonl")


def test_pr_url_fullmatch() -> None:
    url = "https://github.com/example-org/example-repo/pull/7"
    match = PR_URL.fullmatch(url)
    assert match is not None
    assert match.group(1) == "example-org/example-repo"
    assert match.group(2) == "7"
    assert PR_URL.fullmatch(url + "/files") is None
    assert PR_URL.fullmatch(url.replace("https://", "http://")) is None
    lookalike = "https://github.com.example.com/example-org/example-repo/pull/7"
    assert PR_URL.fullmatch(lookalike) is None


def test_time_and_number_helpers() -> None:
    at = when("2026-11-20T10:00:00.000Z")
    assert at == datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    assert when(12) is None
    assert when("soon") is None
    assert iso(at) == "2026-11-20T10:00:00.000000+00:00"
    assert iso(None) is None
    assert integer(5) == 5
    assert integer(True) is None
    assert integer(5.0) is None
    assert integer("5") is None
    assert ms_between(at, at + timedelta(seconds=1.5)) == 1500
    assert ms_between(at, None) is None
    assert ms_between(None, at) is None
