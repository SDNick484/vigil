"""How delegated work turned out (`docs/design.md`, section 12): sums over the rollups of the runs
that were handed off, per harness, model, and kind of task.

Only a finished run has a rollup, so one that still goes on is not counted. Nothing here reads
events, runs git, or knows a price: a hub answers from its own rollups as a collector does."""

import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from vigil.index.db import to_db

OUTCOMES = ("taken", "discarded", "expired", "failed", "open")
"""What became of a run: each is in exactly one."""
_FAILED = ("failed", "timed_out", "cancelled")
_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


@dataclass(frozen=True, slots=True)
class Row:
    """The runs of one harness, model, and kind of task. None is "not known", never zero."""

    harness: str
    model: str | None
    kind: str | None
    runs: int
    outcomes: dict[str, int]
    median_seconds: float | None
    """Of the runs whose end was recorded: a guessed end says nothing of how long one took."""
    total_seconds: float | None
    timed_runs: int
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    token_runs: int
    """The runs that reported tokens: the four counts are theirs."""
    denied_requests: int | None
    """Of the runs whose denials are known."""
    denied_runs: int
    """How many those are."""


def _outcome(handoff: str, result: str | None) -> str:
    """The owner's `taken` counts whatever the run did. A run that did not finish is `failed`, also
    when its work was thrown away or left until it expired."""
    if handoff == "taken":
        return "taken"
    if result in _FAILED:
        return "failed"
    return handoff if handoff in ("discarded", "expired") else "open"


def _row(harness: str, model: str | None, kind: str | None, found: list[sqlite3.Row]) -> Row:
    outcomes = Counter(_outcome(run["handoff"], run["handoff_result"]) for run in found)
    seconds = [
        (
            datetime.fromisoformat(run["ended_at"]) - datetime.fromisoformat(run["started_at"])
        ).total_seconds()
        for run in found
        if not run["guessed"]
    ]
    # A worker that reported nothing has zeros, which are no count of anything.
    reported = [run for run in found if any(run[column] for column in _TOKENS)]
    tokens = [sum(run[column] for run in reported) if reported else None for column in _TOKENS]
    denied = [run["denied"] for run in found if run["denied"] is not None]
    input_tokens, output_tokens, cache_read, cache_write = tokens
    return Row(
        harness=harness,
        model=model,
        kind=kind,
        runs=len(found),
        outcomes={name: outcomes[name] for name in OUTCOMES},
        median_seconds=round(statistics.median(seconds), 3) if seconds else None,
        total_seconds=round(sum(seconds), 3) if seconds else None,
        timed_runs=len(seconds),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        token_runs=len(reported),
        denied_requests=sum(denied) if denied else None,
        denied_runs=len(denied),
    )


def scorecard(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[Row]:
    """The rows of the runs that started from `start` up to and without `end`."""
    groups: dict[tuple[str, str | None, str | None], list[sqlite3.Row]] = {}
    for run in conn.execute(
        "SELECT * FROM rollups WHERE handoff IS NOT NULL AND started_at >= ? AND started_at < ?",
        (to_db(start), to_db(end)),
    ):
        groups.setdefault((run["harness"], run["model"], run["handoff_kind"]), []).append(run)
    order = sorted(groups, key=lambda key: (key[0], key[2] or "", key[1] or ""))
    return [_row(*key, groups[key]) for key in order]


def to_json(row: Row) -> dict[str, Any]:
    return {
        "harness": row.harness,
        "model": row.model,
        "kind": row.kind,
        "runs": row.runs,
        "outcomes": row.outcomes,
        "wall_seconds": {
            "median": row.median_seconds,
            "total": row.total_seconds,
            "runs": row.timed_runs,
        },
        "tokens": {
            "input": row.input_tokens,
            "output": row.output_tokens,
            "cache_read": row.cache_read_tokens,
            "cache_write": row.cache_write_tokens,
            "runs": row.token_runs,
        },
        "denied_requests": {"count": row.denied_requests, "runs": row.denied_runs},
    }
