"""The rollup of a finished run: when it started and ended, its tool calls per kind, its tokens, its
requests that were denied, the kind, result, and outcome of its hand-off, and its seconds per state.
It stays when the run's events expire
(`vigil.fleet.retention`).

`vigil.fleet.store.append` writes a rollup when a run ends, and again whenever an ended run gets
another event. A run that is reopened keeps the one it has until it ends again. A run that never got
an end is given one by retention once it was quiet for long enough, which ends at its newest event
and is marked `guessed`. The next one replaces it, guessed or not.

Before events are deleted, `fold` moves the run's `folded_to` past them and keeps what they add to
the totals in `folded`. From then on an event from before `folded_to` counts as already counted,
whether it is still stored or arrives once more. So a rollup can be written again at any time, and
nothing in it is lost or counted twice.

A limit: one that arrives for the first time only then is not counted either, and expires with the
next pass. Its id is as unknown as that of an event that was counted and deleted."""

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from vigil.fleet.events import SETTLED_HANDOFFS
from vigil.index.db import from_db, to_db

ENDS = ("session.ended", "agent.finished")
"""The events that end a run."""

IN_TIME = "(received_at IS NULL OR julianday(observed_at) <= julianday(received_at) + 1) "
"""SQL: whether an event may change its run (`vigil.fleet.store.MAX_AHEAD`)."""

IS_SETTLED = (
    "(name = 'handoff.changed' AND coalesce(json_extract(attrs, '$.\"vigil.handoff.state\"'), '') "
    f"IN {SETTLED_HANDOFFS}) "
)
"""SQL: whether an event says what became of a hand-off after its run was over."""

_TOKENS = {
    "gen_ai.usage.input_tokens": "input_tokens",
    "gen_ai.usage.output_tokens": "output_tokens",
    "gen_ai.usage.cache_read.input_tokens": "cache_read_tokens",
    "gen_ai.usage.cache_write.input_tokens": "cache_write_tokens",
}
_MAX_INTEGER = 2**63 - 1
"""The largest integer SQLite holds: a machine can send counts that add up to more."""


@dataclass(frozen=True, slots=True)
class Rollup:
    """What the lanes need of a run whose detail has expired, at least in part."""

    machine: str
    run: str
    started_at: datetime
    ended_at: datetime
    """The run's last end so far: one that was reopened since has gone on after it."""
    states: dict[str, float]
    """Seconds per state."""
    folded_to: datetime
    """The run's detail is complete from here on, and not before."""
    guessed: bool = False
    """Whether `ended_at` is only the time of the newest event of a run that never got an end."""


@dataclass(slots=True)
class _Totals:
    tools: Counter[str] = field(default_factory=Counter)
    tokens: Counter[str] = field(default_factory=Counter)
    states: dict[str, float] = field(default_factory=dict)
    denied: int = 0
    """Requests that were answered with a denial."""

    @classmethod
    def load(cls, text: str | None) -> _Totals:
        data: dict[str, Any] = json.loads(text) if text else {}
        return cls(
            Counter(data.get("tools", {})),
            Counter(data.get("tokens", {})),
            data.get("states", {}),
            data.get("denied", 0),
        )

    def dump(self) -> str:
        return json.dumps(
            {
                "tools": self.tools,
                "tokens": self.tokens,
                "states": self.states,
                "denied": self.denied,
            }
        )

    def plus(self, other: _Totals) -> _Totals:
        states = dict(self.states)
        for state, seconds in other.states.items():
            states[state] = round(states.get(state, 0.0) + seconds, 3)
        return _Totals(
            self.tools + other.tools,
            self.tokens + other.tokens,
            states,
            self.denied + other.denied,
        )


@dataclass(slots=True)
class _Measured:
    totals: _Totals
    model: str | None = None
    handoff: str | None = None
    handoff_kind: str | None = None
    handoff_result: str | None = None
    """The last state of the hand-off before anything was said of what became of the work."""


type _Change = tuple[datetime, str, str]
"""When a state was entered, the state, and the event's source."""


def _spans(
    changes: list[_Change], begin: datetime, end: datetime, *, reopened: bool
) -> list[tuple[datetime, datetime, str]]:
    """The states of one stretch of a run, from `begin` to its `end`, as the live page draws them
    (`vigil.fleet.lanes`)."""
    if not changes:
        return [(begin, end, "running")]
    worked = reopened or changes[0][1:] == ("idle", "inferred")
    untils = [at for at, _, _ in changes[1:]] + [end]
    return [(begin, min(changes[0][0], end), "running" if worked else "unknown")] + [
        (max(at, begin), min(until, end), state)
        for (at, state, _), until in zip(changes, untils, strict=True)
    ]


def _measure(
    conn: sqlite3.Connection,
    run: sqlite3.Row,
    end: str,
    since: datetime | None,
    until: datetime | None,
) -> _Measured:
    """What the stored events of a `run` (its row in `runs`) that ended at `end` say: the totals of
    the time from `since` up to and without `until`, and the model and hand-off of the whole run.
    Hand-off events never expire, so those are read from all of them."""
    found = _Measured(_Totals(), model=run["model"])
    totals = found.totals
    spans: list[tuple[datetime, datetime, str]] = []
    changes: list[_Change] = []
    begin = datetime.fromisoformat(run["started_at"])
    ended: datetime | None = None
    reopened = False
    rows = conn.execute(
        "SELECT observed_at, name, source, attrs FROM events INDEXED BY events_run "
        f"WHERE machine = ? AND run = ? AND {IN_TIME}ORDER BY observed_at, seq",
        (run["machine"], run["run"]),
    )
    for row in rows:
        at, name = datetime.fromisoformat(row["observed_at"]), row["name"]
        if name in ENDS:
            ended = at
            continue
        attrs = json.loads(row["attrs"])
        if name == "handoff.changed":
            found.handoff = attrs.get("vigil.handoff.state", found.handoff)
            found.handoff_kind = attrs.get("vigil.handoff.kind", found.handoff_kind)
            if found.handoff in SETTLED_HANDOFFS:
                continue
            found.handoff_result = found.handoff
        if ended is not None and at > ended:
            spans += _spans(changes, begin, ended, reopened=reopened)
            begin, ended, reopened, changes = at, None, True, []
        found.model = attrs.get("gen_ai.response.model", found.model)
        if name == "session.state_changed":
            changes.append((at, attrs.get("vigil.state", "unknown"), row["source"]))
        if (since is not None and at < since) or (until is not None and at >= until):
            continue
        if name == "tool.started":
            totals.tools[attrs.get("vigil.tool.kind", "other")] += 1
        elif name == "usage.recorded":
            for key, column in _TOKENS.items():
                totals.tokens[column] += attrs.get(key, 0)
        elif name == "permission.resolved":
            totals.denied += attrs.get("vigil.permission.outcome") == "denied"
    spans += _spans(changes, begin, datetime.fromisoformat(end), reopened=reopened)
    for first, last, state in spans:
        first = first if since is None else max(first, since)
        last = last if until is None else min(last, until)
        if first < last:
            seconds = totals.states.get(state, 0.0) + (last - first).total_seconds()
            totals.states[state] = round(seconds, 3)
    return found


def _rows(
    conn: sqlite3.Connection, machine: str, run: str
) -> tuple[sqlite3.Row | None, sqlite3.Row | None]:
    """The run's row in `runs`, and its rollup."""
    key = (machine, run)
    return (
        conn.execute("SELECT * FROM runs WHERE machine = ? AND run = ?", key).fetchone(),
        conn.execute("SELECT * FROM rollups WHERE machine = ? AND run = ?", key).fetchone(),
    )


def refresh(conn: sqlite3.Connection, machine: str, run: str, *, guess: bool = False) -> None:
    """Write the rollup of `run`, or write it again, from its events and from what was folded. While
    the run has not ended it does nothing, or, with `guess`, takes the newest event for the end:
    only retention knows when it may. The caller commits."""
    row, old = _rows(conn, machine, run)
    if row is None or (row["ended_at"] is None and not guess):
        return
    guessed = row["ended_at"] is None
    end = row["last_event_at"] if guessed else row["ended_at"]
    folded_to = None if old is None else from_db(old["folded_to"])
    found = _measure(conn, row, end, folded_to, None)
    totals = _Totals.load(None if old is None else old["folded"]).plus(found.totals)
    model = found.model or (None if old is None else old["model"])
    # Not known of a run whose detail was deleted by a vigil that did not count them.
    unknown = old is not None and old["folded_to"] is not None and old["denied"] is None
    denied = None if unknown else totals.denied
    conn.execute(
        "INSERT INTO rollups (machine, run, harness, model, started_at, ended_at, tools, "
        "input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, handoff, states, "
        "guessed, handoff_kind, handoff_result, denied) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (machine, run) DO UPDATE SET "
        "harness = excluded.harness, model = excluded.model, started_at = excluded.started_at, "
        "ended_at = excluded.ended_at, tools = excluded.tools, "
        "input_tokens = excluded.input_tokens, output_tokens = excluded.output_tokens, "
        "cache_read_tokens = excluded.cache_read_tokens, "
        "cache_write_tokens = excluded.cache_write_tokens, handoff = excluded.handoff, "
        "states = excluded.states, guessed = excluded.guessed, "
        "handoff_kind = excluded.handoff_kind, handoff_result = excluded.handoff_result, "
        "denied = excluded.denied",
        (
            machine,
            run,
            row["harness"],
            model,
            row["started_at"],
            end,
            json.dumps(totals.tools),
            *(min(totals.tokens[column], _MAX_INTEGER) for column in _TOKENS.values()),
            found.handoff,
            json.dumps(totals.states),
            guessed,
            found.handoff_kind,
            found.handoff_result,
            denied,
        ),
    )


def fold(conn: sqlite3.Connection, machine: str, run: str, cutoff: datetime) -> datetime | None:
    """Make the rollup of `run` independent of its events from before `cutoff`, and return the time
    up to which it now is: that of its end, when the whole run is older. None, with nothing
    changed, unless the rollup is that of the run's last end, or of a guess that still holds: no
    event is newer. The caller holds the write lock from before this until it commits."""
    row, old = _rows(conn, machine, run)
    if row is None or old is None:
        return None
    guessed = row["ended_at"] is None and bool(old["guessed"])
    if old["ended_at"] != (row["last_event_at"] if guessed else row["ended_at"]):
        return None
    ended = datetime.fromisoformat(old["ended_at"])
    # The end itself is folded too: what reopens a run is always later than its end. After a guess
    # an event of the very same time can still come, so what is as new as the guess stays detail.
    until = min(cutoff, ended if guessed else ended + timedelta(microseconds=1))
    since = from_db(old["folded_to"])
    if since is not None and since >= until:
        return since
    folded = _Totals.load(old["folded"]).plus(
        _measure(conn, row, old["ended_at"], since, until).totals
    )
    conn.execute(
        "UPDATE rollups SET folded_to = ?, folded = ? WHERE machine = ? AND run = ?",
        (to_db(until), folded.dump(), machine, run),
    )
    return until


def folded_rollups(conn: sqlite3.Connection, keys: Iterable[tuple[str, str]]) -> list[Rollup]:
    """The rollups of those of the runs `keys` (machine and run) that have expired detail."""
    found = []
    for key in keys:
        row = conn.execute(
            "SELECT * FROM rollups WHERE machine = ? AND run = ? AND folded_to IS NOT NULL", key
        ).fetchone()
        if row is not None:
            found.append(
                Rollup(
                    machine=row["machine"],
                    run=row["run"],
                    started_at=datetime.fromisoformat(row["started_at"]),
                    ended_at=datetime.fromisoformat(row["ended_at"]),
                    states=json.loads(row["states"]),
                    folded_to=datetime.fromisoformat(row["folded_to"]),
                    guessed=bool(row["guessed"]),
                )
            )
    return found
