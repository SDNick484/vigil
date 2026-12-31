"""Lays runs and their state changes out as the lanes, segments, and links the live page draws.

Pure: no I/O, no clock, and no database. Every time in the result is clamped into the window, so a
machine whose clock is wrong cannot draw outside it."""

import dataclasses
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from vigil.fleet.rollups import Rollup
from vigil.fleet.store import LASTING, MAX_DEPTH, Gap, RunRow, Sleep, StateChange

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
class Summary:
    """What is left of a run whose detail has expired in the window. Its times are not clamped."""

    start: datetime
    end: datetime
    """The end that `states` counts to: a run that was reopened since has gone on after it."""
    states: Mapping[str, float]
    """Seconds per state, over the whole run."""
    guessed: bool = False
    """Whether `end` is a guess, the time of the newest event of a run that never got an end."""


@dataclass(frozen=True, slots=True)
class Fold:
    """A time in which children that get no lane ran."""

    start: datetime
    end: datetime
    count: int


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
    """How many of its finished children get no lane."""
    summary: Summary | None = None
    """Set when the run is summarized: its segments then start where its detail does, if at all."""
    folds: tuple[Fold, ...] = ()
    """When the hidden children ran, oldest first: those that overlap are one, so the counts add up
    to `hidden_children`."""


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
    sleeps: tuple[Sleep, ...] = ()
    """When each of `machines` slept, oldest first for each, and no two at one time."""


def layout(
    runs: Sequence[RunRow],
    changes: Sequence[StateChange],
    gaps: Sequence[Gap] = (),
    rollups: Sequence[Rollup] = (),
    sleeps: Sequence[Sleep] = (),
    *,
    start: datetime,
    end: datetime,
) -> Layout:
    """Lay out the runs that belong to the window from `start` to `end` (as
    `vigil.fleet.store.runs_between` picks them): a block of rows for each machine, each child
    below its parent. A run that ended and went on is one lane, with a segment in the state "ended"
    for each of its `gaps`. One of `rollups` stands in for the detail of its run that has expired,
    when any of the window is from before that. The `sleeps` of a machine that is not drawn are
    left out."""

    def clamp(at: datetime) -> datetime:
        return min(max(at, start), end)

    history: defaultdict[tuple[str, str], list[StateChange]] = defaultdict(list)
    for change in sorted(changes, key=lambda change: change.at):
        history[change.machine, change.run].append(change)
    closed: defaultdict[tuple[str, str], list[Gap]] = defaultdict(list)
    for gap in sorted(gaps, key=lambda gap: gap.start):
        closed[gap.machine, gap.run].append(gap)
    summaries = {
        (rollup.machine, rollup.run): rollup for rollup in rollups if rollup.folded_to > start
    }
    machines: defaultdict[str, list[RunRow]] = defaultdict(list)
    parents: defaultdict[str, dict[str, str | None]] = defaultdict(dict)
    for run in runs:
        parents[run.machine][run.run] = run.parent_run
    for run in _belonging(runs, start, end):
        machines[run.machine].append(run)

    lanes: list[Lane] = []
    for machine in sorted(machines):
        for run, left_out in _ordered(machines[machine], parents[machine]):
            ended = _ended_at(run)
            segments = []
            key = (machine, run.run)
            rollup = summaries.get(key)
            for first, last, state, waiting_on, inferred in _spans(
                run, history.get(key, []), closed.get(key, []), end
            ):
                if rollup is not None:
                    first = max(first, rollup.folded_to)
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
                    hidden_children=len(left_out),
                    summary=None
                    if rollup is None
                    else Summary(rollup.started_at, rollup.ended_at, rollup.states, rollup.guessed),
                    folds=tuple(
                        Fold(first, last, count)
                        for first, last, count in _merged(
                            (clamp(child.started_at), clamp(_ended_at(child) or end))
                            for child in left_out
                        )
                    ),
                )
            )

    kept = {(lane.machine, lane.run) for lane in lanes}
    links = tuple(
        Link(lane.machine, lane.parent, lane.run, lane.start)
        for lane in lanes
        if lane.parent is not None and (lane.machine, lane.parent) in kept
    )
    asleep: defaultdict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for sleep in sleeps:
        first, last = clamp(sleep.start), clamp(sleep.end)
        if sleep.machine in machines and first < last:
            asleep[sleep.machine].append((first, last))
    slept = tuple(
        Sleep(machine, first, last)
        for machine in sorted(asleep)
        for first, last, _ in _merged(asleep[machine])
    )
    return Layout(start, end, tuple(sorted(machines)), tuple(lanes), links, slept)


def _merged(
    times: Iterable[tuple[datetime, datetime]],
) -> Iterator[tuple[datetime, datetime, int]]:
    """`times` in order, those that overlap or touch as one, each with how many it is made of."""
    first = last = None
    count = 0
    for start, end in sorted(times):
        if first is None or last is None or start > last:
            if first is not None and last is not None:
                yield first, last, count
            first, last, count = start, end, 0
        last = max(last, end)
        count += 1
    if first is not None and last is not None:
        yield first, last, count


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


type _Span = tuple[datetime, datetime, str, str | None, bool]


def _spans(
    run: RunRow, changes: Sequence[StateChange], gaps: Sequence[Gap], end: datetime
) -> list[_Span]:
    """The run's `(start, end, state, waiting_on, inferred)` stretches, not yet clamped to the
    window. `changes` and `gaps` are the run's own, oldest first."""
    spans: list[_Span] = []
    begin = run.started_at
    left = list(changes)
    for gap in gaps:
        own = [change for change in left if change.at < gap.end]
        left = left[len(own) :]
        spans += _stretch(run, own, begin, gap.start, end, reopened=begin != run.started_at)
        spans.append((gap.start, gap.end, "ended", None, True))
        begin = gap.end
    return spans + _stretch(run, left, begin, _ended_at(run), end, reopened=bool(gaps))


def _stretch(
    run: RunRow,
    changes: Sequence[StateChange],
    begin: datetime,
    ended: datetime | None,
    end: datetime,
    *,
    reopened: bool,
) -> list[_Span]:
    """One stretch of the run, from `begin` until it `ended`, or until now, which is `end`."""
    stop = end if ended is None else ended
    if changes:
        untils = [change.at for change in changes[1:]] + [stop]
        first = min(max(changes[0].at, begin), stop)
        # Before its first state it did something: what reopened it, or, when that state is only
        # a guess that it has stopped, all that is known of it.
        worked = reopened or (changes[0].state, changes[0].source) == ("idle", "inferred")
        return [(begin, first, "running" if worked else "unknown", None, True)] + [
            (
                max(change.at, begin),
                min(until, stop),
                change.state,
                change.waiting_on,
                change.source == "inferred",
            )
            for change, until in zip(changes, untils, strict=True)
        ]
    if ended is not None:
        return [(begin, ended, "running", None, True)]
    seen = max(run.last_event_at, begin)
    if run.kind != "main":  # Only main runs report their state.
        seen += WORKING_FOR
    return [
        (begin, seen, "running", None, True),
        (seen, end, "unknown", None, True),
    ]


def _ordered(
    runs: Sequence[RunRow], ancestry: Mapping[str, str | None]
) -> list[tuple[RunRow, list[RunRow]]]:
    """One machine's runs in row order, each with those of its children that are left out. Main runs
    come first: those that are not over, oldest first, and then those that are, the last to end
    first. The children whose parent is not among `runs` come after them, oldest first. Each is
    followed by its descendants, the newest child nearest to it: a branch goes down from the
    parent's line at the time the child started, and so meets the line of no other on its way. A
    child that is left out takes all its descendants with it. `ancestry` has the parent of every run
    that is known, also of those that are not among `runs`."""
    runs = sorted(runs, key=lambda run: (run.started_at, run.run))
    parents = {run.run for run in runs}
    children: defaultdict[str, list[RunRow]] = defaultdict(list)
    for run in runs:
        if run.parent_run in parents:
            children[run.parent_run].append(run)

    # The runs that have a descendant still running, also through one that is not in the window.
    busy: set[str] = set()
    for run in runs:
        if run.ended_at is None:
            above = run.parent_run
            while above is not None and above not in busy:
                busy.add(above)
                above = ancestry.get(above)

    placed: dict[str, tuple[RunRow, list[RunRow]]] = {}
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
            placed[run.run] = (run, left_out)
            for child in left_out:
                hide(child)
            # The last one here is placed first.
            stack.extend(child for child in own if child.run not in hidden)

    mains = [run for run in runs if run.parent_run is None]
    over = [(run.ended_at, run) for run in mains if run.ended_at and run.run not in busy]
    for run in mains:
        if run.ended_at is None or run.run in busy:
            place(run)
    for _, run in sorted(over, key=lambda one: one[0], reverse=True):
        place(run)
    for run in runs:
        if run.parent_run is not None and run.parent_run not in parents:
            place(run)
    # What is left names itself as an ancestor, which only bad data does.
    for run in runs:
        if run.run not in placed and run.run not in hidden:
            place(run)
    return list(placed.values())
