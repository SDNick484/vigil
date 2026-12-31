"""Which runs need the owner, and why (`docs/design.md`, section 11).

Pure, as the layout of the lanes is: no I/O, no clock, and no database. `needs_you` takes the time,
and the `Facts` that `vigil.fleet.needs_facts.read` finds in the stored events.

An item is on the list for exactly one `Reason`, and says whether a harness reported it or vigil
inferred it. That a turn ended is not a reason: half of them were continued by an agent. Neither is
a menu that the owner opened (`waiting_on` is `other`), nor a wait shorter than `SETTLED`. An item
goes when an event says that things changed, and never because it is old. When a machine is silent,
its items stay, as what was last known.

**To put something else on the list**, another module has two ways, and needs no change here for the
first:

- Record a `permission.requested` event of the run that asks, with a `vigil.permission.id` of its
  own, and `permission.resolved` with the same id once it is answered, denied, or timed out. The
  request is on the list in between, here and on the hub, for as long as its run has not ended. It
  is "inferred" when the event's `source` is, and else "reported". This is how a worker's request
  gets on it.
- Write a `Rule`, a function from the `Facts` to `Candidate`s, each with an `Item` that says its
  reason and certainty, and append it to `RULES`. What it needs to know goes into `Facts`."""

import dataclasses
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, get_args

from vigil.fleet.store import RunRow

SETTLED = timedelta(seconds=2)
"""How long something must wait to be on the list: Claude Code says that it waits for under 100 ms
when a prompt is denied by a rule."""
STALLED = timedelta(minutes=10)
"""How long a run that is reported running must have no event to count as stalled."""

type Key = tuple[str, str]
"""A machine and a run."""
type Certainty = Literal["reported", "inferred"]
type Reason = Literal[
    "permission",  # a permission prompt is open, or a worker asks for something
    "question",  # a question with answers to pick from is open
    "waiting",  # the harness says that it waits for a person, and not what for
    "failed",
    "timed_out",
    "stalled",  # running, and silent for `STALLED`
    "asked",  # its turn ended with what looks like a question
]
REASONS: tuple[Reason, ...] = get_args(Reason.__value__)
"""Of two reasons for one run, the first here counts."""


@dataclass(frozen=True, slots=True)
class Said:
    """The last that is known of a run's state."""

    at: datetime
    state: str
    waiting_on: str | None
    background: int
    """How much runs in the background, when it is idle."""
    source: str
    received_at: datetime | None
    lost_at: datetime | None = None
    """Since when the harness cannot be asked, so that this may be out of date. That it could not be
    asked is no sign that anything changed."""


@dataclass(frozen=True, slots=True)
class Turn:
    """The last turn of a run that ended."""

    at: datetime
    asks: bool
    """Whether its last message looks like a question."""
    background: int
    """How many agents still ran then."""
    went_on: bool
    """Whether the run worked again since."""


@dataclass(frozen=True, slots=True)
class Quiet:
    """The silence of a running run and of all that it started, at any depth."""

    since: datetime
    """The newest event of any of them, or when it was received if that was later."""
    runs: frozenset[str]
    """Those that have not ended, itself among them."""
    suspended: tuple[tuple[datetime, datetime], ...] = ()
    """When the machine was asleep after `since`."""


@dataclass(frozen=True, slots=True)
class Request:
    """A `permission.requested` event with no answer yet."""

    key: Key
    id: str
    at: datetime
    source: str
    received_at: datetime | None


@dataclass(frozen=True, slots=True)
class Failure:
    """How a run, or the hand-off to it, came out."""

    key: Key
    at: datetime
    timed_out: bool
    source: str
    dealt_with: bool
    """Whether what started the run has begun another turn since, or has ended."""


@dataclass(frozen=True, slots=True)
class Facts:
    """What the stored events say that the rules need."""

    runs: Mapping[Key, RunRow]
    """Every run named below, and what started each."""
    said: Mapping[Key, Said]
    """Of the runs that have not ended and whose state was reported."""
    turns: Mapping[Key, Turn]
    """Of the main runs in `said` that are idle."""
    quiet: Mapping[Key, Quiet]
    """Of the runs in `said` that are running."""
    requests: tuple[Request, ...] = ()
    failures: tuple[Failure, ...] = ()


@dataclass(frozen=True, slots=True)
class Contact:
    """When a hub last heard from a machine."""

    at: datetime | None
    silent: bool


@dataclass(frozen=True, slots=True)
class Item:
    """One thing that needs the owner. Names, ids, and times only."""

    machine: str
    run: str
    reason: Reason
    certainty: Certainty
    since: datetime
    request: str | None = None
    """The id of the request, for one that can be answered by it."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """An item that is on the list from `due` on."""

    item: Item
    due: datetime
    when_heard: bool = False
    """Whether it is due only once the machine was heard from after that: it says that nothing
    came, which nobody knows of a machine that is out of contact."""


type Rule = Callable[[Facts], Iterator[Candidate]]


def _certainty(source: str) -> Certainty:
    return "inferred" if source == "inferred" else "reported"


def _settled(at: datetime, received_at: datetime | None) -> datetime:
    """When something that opened `at` has been open for `SETTLED`. The clock of a machine can be
    ahead of the hub's, and the hub has had the event since `received_at`."""
    return (at if received_at is None else min(at, received_at)) + SETTLED


def waits(facts: Facts) -> Iterator[Candidate]:
    """A permission prompt or a question is open."""
    reasons: dict[str | None, Reason] = {
        "permission": "permission",
        "question": "question",
        None: "waiting",
    }
    for (machine, run), said in facts.said.items():
        reason = reasons.get(said.waiting_on)
        if said.state == "requires_action" and reason is not None:
            item = Item(machine, run, reason, _certainty(said.source), said.at)
            yield Candidate(item, _settled(said.at, said.received_at))


def requests(facts: Facts) -> Iterator[Candidate]:
    """A run asked for something, and has no answer yet."""
    for one in facts.requests:
        item = Item(*one.key, "permission", _certainty(one.source), one.at, one.id)
        yield Candidate(item, _settled(one.at, one.received_at))


def asked(facts: Facts) -> Iterator[Candidate]:
    """A turn ended with what looks like a question, nothing runs in the background, and the harness
    says that the session is idle."""
    for (machine, run), turn in facts.turns.items():
        said = facts.said[machine, run]
        if said.state != "idle" or said.source == "inferred" or said.background:
            continue
        if turn.asks and not turn.background and not turn.went_on:
            yield Candidate(Item(machine, run, "asked", "inferred", turn.at), turn.at)


def ended_badly(facts: Facts) -> Iterator[Candidate]:
    """A run failed or timed out, and nothing has gone on with it."""
    for one in facts.failures:
        if not one.dealt_with:
            reason: Reason = "timed_out" if one.timed_out else "failed"
            yield Candidate(Item(*one.key, reason, _certainty(one.source), one.at), one.at)


def stalled(facts: Facts) -> Iterator[Candidate]:
    """A run is reported running, and neither it nor anything it started has had an event for
    `STALLED`, not counting the time the machine slept. One that a waiting run holds up is not
    stalled: that one is on the list."""
    asking = {one.key for one in facts.requests}
    for (machine, run), quiet in facts.quiet.items():
        said = facts.said[machine, run]
        if said.state != "running" or said.source == "inferred" or said.lost_at is not None:
            continue
        below = {(machine, other) for other in quiet.runs}
        held_up = any(
            key in facts.said and facts.said[key].state == "requires_action" for key in below
        )
        if not held_up and asking.isdisjoint(below):
            item = Item(machine, run, "stalled", "inferred", quiet.since)
            due = quiet.since + STALLED + _asleep(quiet)
            yield Candidate(item, due, when_heard=True)


def _asleep(quiet: Quiet) -> timedelta:
    """How long the machine slept after `quiet.since`. Two reports of one sleep count once."""
    total = timedelta(0)
    upto = quiet.since
    for start, end in sorted(quiet.suspended):
        total += max(end - max(start, upto), timedelta(0))
        upto = max(upto, end)
    return total


RULES: tuple[Rule, ...] = (
    waits,
    requests,
    asked,
    ended_badly,
    stalled,
)
"""Every way onto the list. Append one line to add another."""


@dataclass(frozen=True, slots=True)
class Listed:
    """An item with what a page says of its run."""

    item: Item
    run: RunRow
    parent: RunRow | None
    last_known: bool
    """Whether this may be out of date: the machine is silent, or its harness cannot be asked."""
    known_at: datetime | None
    """When it was last known, when that was ever; None for what is current."""


@dataclass(frozen=True, slots=True)
class Needs:
    """The list, as of one moment."""

    items: tuple[Listed, ...]
    """What is current comes first, then what is reported, then what has waited longest."""
    next_at: datetime | None
    """When the next item is due if no event comes before; None when none is."""


def needs_you(
    facts: Facts,
    *,
    now: datetime,
    contacts: Mapping[str, Contact] | None = None,
    rules: tuple[Rule, ...] = RULES,
) -> Needs:
    """The list as of `now`. A hub gives the `contacts` of its machines; a machine that is not among
    them is this one. A run is on it once, for the first of its reasons in `REASONS`, but for a run
    that made several requests, each of which needs an answer."""
    contacts = contacts or {}
    found: dict[Key, list[Item]] = {}
    later: list[datetime] = []
    for candidate in (candidate for rule in rules for candidate in rule(facts)):
        item = candidate.item
        contact = contacts.get(item.machine)
        limit = contact.at if contact is not None and candidate.when_heard else now
        if limit is not None and candidate.due <= limit:
            found.setdefault((item.machine, item.run), []).append(item)
        elif candidate.due > now:
            later.append(candidate.due)
    items = [
        _listed(item, facts, contacts.get(item.machine))
        for candidates in found.values()
        for item in _chosen(candidates)
    ]
    items.sort(
        key=lambda one: (
            one.last_known,
            one.item.certainty == "inferred",
            one.item.since,
            one.item.machine,
            one.item.run,
            one.item.request or "",
        )
    )
    return Needs(tuple(items), min(later, default=None))


def _chosen(items: list[Item]) -> list[Item]:
    """Of the items of one run, the requests, or else the one for the first reason."""
    asked_for = [item for item in items if item.request is not None]
    return asked_for or [min(items, key=lambda item: REASONS.index(item.reason))]


def _listed(item: Item, facts: Facts, contact: Contact | None) -> Listed:
    run = facts.runs[item.machine, item.run]
    parent = None if run.parent_run is None else facts.runs.get((run.machine, run.parent_run))
    if contact is not None and contact.silent:
        return Listed(item, run, parent, last_known=True, known_at=contact.at)
    said = facts.said.get((item.machine, item.run))
    lost_at = None if said is None else said.lost_at
    return Listed(item, run, parent, last_known=lost_at is not None, known_at=lost_at)


def to_json(needs: Needs) -> list[dict[str, Any]]:
    """The items as plain data with ISO 8601 times."""
    return [
        {
            **dataclasses.asdict(one.item),
            "since": one.item.since.isoformat(),
            "session": one.run.session,
            "harness": one.run.harness,
            "label": one.run.label or one.run.kind,
            "kind": one.run.kind,
            "parent": one.run.parent_run,
            "parent_label": None if one.parent is None else one.parent.label or one.parent.kind,
            "last_known": one.last_known,
            "known_at": None if one.known_at is None else one.known_at.isoformat(),
        }
        for one in needs.items
    ]
