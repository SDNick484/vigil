"""Lays runs and their state changes out as the lanes, segments, and links the live page draws.

Pure: no I/O, no clock, and no database. Every time in the result is clamped into the window, so a
machine whose clock is wrong cannot draw outside it."""

import dataclasses
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from vigil.fleet.store import LASTING, MAX_DEPTH, RunRow, StateChange

MAX_FINISHED_CHILDREN = 8
"""How many of a parent's finished children get a lane, the newest ones, not counting those with a
descendant still running."""
WORKING_FOR = timedelta(seconds=120)
"""How long after its last event a subagent still counts as running: one long tool call, or a long
reply, sends nothing until it is over."""


@dataclass(frozen=True, slots=True)
class Segment:
    """A stretch of one lane in one state."""

    start: datetime
    end: datetime
    state: str  # one of STATES, or "ended"
    waiting_on: str | None
    inferred: bool


@dataclass(frozen=True, slots=True)
class Lane:
    """One run's row."""

    machine: str
    run: str
    parent: str | None
    harness: str
    label: str
    kind: str
    depth: int
    row: int
    start: datetime
    end: datetime | None
    """None while the run has not ended."""
    segments: tuple[Segment, ...]
    hidden_children: int


@dataclass(frozen=True, slots=True)
class Link:
    """Where a child's lane branches off its parent's."""

    machine: str
    parent: str
    child: str
    at: datetime


@dataclass(frozen=True, slots=True)
class Layout:
    """Everything in one window."""

    start: datetime
    end: datetime
    machines: tuple[str, ...]
    lanes: tuple[Lane, ...]
    links: tuple[Link, ...]


def layout(
    runs: Sequence[RunRow], changes: Sequence[StateChange], *, start: datetime, end: datetime
) -> Layout:
    """Lay out the runs that belong to the window from `start` to `end` (as
    `vigil.fleet.store.runs_between` picks them): a block of rows for each machine, each child
    below its parent."""

    def clamp(at: datetime) -> datetime:
        return min(max(at, start), end)

    history: defaultdict[tuple[str, str], list[StateChange]] = defaultdict(list)
    for change in sorted(changes, key=lambda change: change.at):
        history[change.machine, change.run].append(change)
    machines: defaultdict[str, list[RunRow]] = defaultdict(list)
    for run in _belonging(runs, start, end):
        machines[run.machine].append(run)

    lanes: list[Lane] = []
    for machine in sorted(machines):
        for run, hidden in _ordered(machines[machine]):
            ended = _ended_at(run)
            segments = []
            for first, last, state, waiting_on, inferred in _spans(
                run, history.get((machine, run.run), []), end
            ):
                first, last = clamp(first), clamp(last)
                if first < last:
                    segments.append(Segment(first, last, state, waiting_on, inferred))
            lanes.append(
                Lane(
                    machine=machine,
                    run=run.run,
                    parent=run.parent_run,
                    harness=run.harness,
                    label=run.label or run.kind,
                    kind=run.kind,
                    depth=min(run.depth, MAX_DEPTH),
                    row=len(lanes),
                    start=clamp(run.started_at),
                    end=None if ended is None else clamp(ended),
                    segments=tuple(segments),
                    hidden_children=hidden,
                )
            )

    kept = {(lane.machine, lane.run) for lane in lanes}
    links = tuple(
        Link(lane.machine, lane.parent, lane.run, lane.start)
        for lane in lanes
        if lane.parent is not None and (lane.machine, lane.parent) in kept
    )
    return Layout(start, end, tuple(sorted(machines)), tuple(lanes), links)


def to_json(result: Layout, *, cursor: int) -> dict[str, Any]:
    """`result` as plain data with ISO 8601 times, plus the `cursor` it was read at."""
    data: dict[str, Any] = _plain(dataclasses.asdict(result))
    data["cursor"] = cursor
    return data


def _plain(value: Any) -> Any:
    match value:
        case dict():
            return {key: _plain(item) for key, item in value.items()}
        case list() | tuple():
            return [_plain(item) for item in value]
        case datetime():
            return value.isoformat()
        case _:
            return value


def _ended_at(run: RunRow) -> datetime | None:
    """When the run ended, never before it started."""
    return None if run.ended_at is None else max(run.ended_at, run.started_at)


def _reaches(run: RunRow, start: datetime) -> bool:
    """Whether a run is still part of what goes on at `start` or later."""
    ended = _ended_at(run)
    if ended is not None:
        return ended >= start
    return max(run.last_event_at, run.state_at) >= start or run.state in LASTING


def _belonging(runs: Sequence[RunRow], start: datetime, end: datetime) -> list[RunRow]:
    """Those of `runs` that belong to the window, and their ancestors, up to `MAX_DEPTH` levels
    above them."""
    given = {(run.machine, run.run): run for run in runs}
    level = {key for key, run in given.items() if run.started_at <= end and _reaches(run, start)}
    kept = set(level)
    for _ in range(MAX_DEPTH):
        above = {(machine, given[machine, run].parent_run) for machine, run in level}
        level = {key for key in given if key in above} - kept
        kept |= level
    return [run for key, run in given.items() if key in kept]


def _spans(
    run: RunRow, changes: Sequence[StateChange], end: datetime
) -> list[tuple[datetime, datetime, str, str | None, bool]]:
    """The run's `(start, end, state, waiting_on, inferred)` stretches, not yet clamped to the
    window. `changes` are the run's own, oldest first."""
    ended = _ended_at(run)
    stop = end if ended is None else ended
    if changes:
        untils = [change.at for change in changes[1:]] + [stop]
        first = min(max(changes[0].at, run.started_at), stop)
        return [(run.started_at, first, "unknown", None, True)] + [
            (
                max(change.at, run.started_at),
                min(until, stop),
                change.state,
                change.waiting_on,
                change.source == "inferred",
            )
            for change, until in zip(changes, untils, strict=True)
        ]
    if ended is not None:
        return [(run.started_at, ended, "running", None, True)]
    seen = max(run.last_event_at, run.started_at)
    if run.kind != "main":  # Only main runs report their state.
        seen += WORKING_FOR
    return [
        (run.started_at, seen, "running", None, True),
        (seen, end, "unknown", None, True),
    ]


def _ordered(runs: Sequence[RunRow]) -> list[tuple[RunRow, int]]:
    """One machine's runs in row order, each with the number of its children left out. Main runs
    come first, then the children whose parent is not among `runs`; each is followed by its
    descendants. Siblings and each of those two groups are in order of `started_at`. A child that
    is left out takes all its descendants with it."""
    runs = sorted(runs, key=lambda run: (run.started_at, run.run))
    parents = {run.run: run.parent_run for run in runs}
    children: defaultdict[str, list[RunRow]] = defaultdict(list)
    for run in runs:
        if run.parent_run in parents:
            children[run.parent_run].append(run)

    # The runs that have a descendant still running.
    busy: set[str] = set()
    for run in runs:
        if run.ended_at is None:
            above = run.parent_run
            while above in parents and above not in busy:
                busy.add(above)
                above = parents[above]

    placed: dict[str, tuple[RunRow, int]] = {}
    hidden: set[str] = set()

    def hide(top: RunRow) -> None:
        stack = [top]
        while stack:
            run = stack.pop()
            if run.run not in hidden and run.run not in placed:
                hidden.add(run.run)
                stack.extend(children.get(run.run, []))

    def place(top: RunRow) -> None:
        # A stack, not recursion: there is no limit to how deep a chain of agents goes.
        stack = [top]
        while stack:
            run = stack.pop()
            if run.run in placed:
                continue
            own = children.get(run.run, [])
            finished = [c for c in own if c.ended_at is not None and c.run not in busy]
            left_out = finished[:-MAX_FINISHED_CHILDREN]
            placed[run.run] = (run, len(left_out))
            for child in left_out:
                hide(child)
            stack.extend(child for child in reversed(own) if child.run not in hidden)

    for run in runs:
        if run.parent_run is None:
            place(run)
    for run in runs:
        if run.parent_run is not None and run.parent_run not in parents:
            place(run)
    # What is left names itself as an ancestor, which only bad data does.
    for run in runs:
        if run.run not in placed and run.run not in hidden:
            place(run)
    return list(placed.values())
