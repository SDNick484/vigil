"""The changes in which sessions of a harness are running, and in what state, as fleet events."""

from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta

from vigil.fleet.events import Event, clean_attrs, event_id
from vigil.harness import LiveRun

ENDED = "ended"
"""The `state` of a `LiveRun` read from the store whose run has ended. No harness reports it, so the
session's return is always a change."""
_STEP = timedelta(milliseconds=1)
"""The least time between two states recorded for one session."""


def _state_event(
    run: LiveRun,
    *,
    harness: str,
    machine: str,
    state: str,
    waiting_on: str | None,
    record_key: str,
    at: datetime,
    source: str,
    background: int = 0,
) -> Event:
    name = "session.state_changed"
    attrs = {
        "vigil.state": state,
        "vigil.waiting_on": waiting_on,
        "vigil.pending_background": background or None,
    }
    return Event(
        id=event_id(machine, harness, f"registry/{run.session}", record_key, name),
        name=name,
        observed_at=at,
        machine=machine,
        harness=harness,
        harness_version=run.version,
        session=run.session,
        run=run.session,
        parent_run=None,
        source=source,
        attrs=clean_attrs(attrs),
    )


def _said(run: LiveRun) -> tuple[str, str | None, int]:
    """What the harness says of `run`: another answer is a change of its state."""
    return run.state, run.waiting_on, run.background


def _after(old: LiveRun | None, time: datetime) -> datetime:
    """`time`, or just after the state recorded in `old` when it is not later than that."""
    return time if old is None else max(time, old.at + _STEP)


def state_events(
    before: Mapping[str, LiveRun] | None,
    now: Mapping[str, LiveRun] | None,
    *,
    harness: str,
    machine: str,
    at: datetime,
) -> list[Event]:
    """The `session.state_changed` events that turn `before` into `now`. `advance` gives the map
    to pass as `before` the next time.

    `before` is what was last recorded for each session, each `at` the time of that event. The `at`
    argument is the time of this probe. It stamps what is inferred (a session that is gone is idle,
    and after a failed probe, where `now` is None, a session is unknown), and a change whose own
    time is not later than the recorded one, so that a session can recover from an inferred state:
    an event keyed on the old time could have an id the store already holds. No registry time
    later than `at` is used: the store takes only a later state, so a time ahead of this clock
    would block every change until then. For the same reason the states of one session only move
    forward in time: when this clock was set back, an event is stamped just after the recorded
    state, and so later than `at`."""
    before = before or {}

    def inferred(run: LiveRun, state: str) -> Event:
        stamp = _after(run, at)
        return _state_event(
            run,
            harness=harness,
            machine=machine,
            state=state,
            waiting_on=None,
            record_key=f"{state}@{stamp.isoformat()}",
            at=stamp,
            source="inferred",
        )

    if now is None:
        return [inferred(run, "unknown") for run in before.values() if run.state != "unknown"]
    events: list[Event] = []
    for session, run in now.items():
        old = before.get(session)
        if old is not None and _said(old) == _said(run):
            continue
        own = at if run.at > at or (old is not None and run.at <= old.at) else run.at
        stamp = _after(old, own)
        events.append(
            _state_event(
                run,
                harness=harness,
                machine=machine,
                state=run.state,
                waiting_on=run.waiting_on,
                record_key=f"{run.state}|{run.waiting_on or ''}@{stamp.isoformat()}",
                at=stamp,
                source="registry",
                background=run.background,
            )
        )
    events += [
        inferred(run, "idle")
        for session, run in before.items()
        if session not in now and run.state != "idle"
    ]
    return events


def after_failure(before: Mapping[str, LiveRun] | None, at: datetime) -> dict[str, LiveRun]:
    """What is recorded for each session of `before` once a probe at `at` has failed: unknown, at
    the time of the event that says so."""
    return {
        session: run
        if run.state == "unknown"
        else replace(run, state="unknown", waiting_on=None, background=0, at=_after(run, at))
        for session, run in (before or {}).items()
    }


def advance(
    before: Mapping[str, LiveRun] | None,
    now: Mapping[str, LiveRun] | None,
    events: Iterable[Event],
    *,
    at: datetime,
    keep: timedelta = timedelta(minutes=10),
) -> dict[str, LiveRun]:
    """The map to record after one pass, where `events` is what `state_events` returned for
    `before`, `now`, and `at`.

    A session that is gone stays as idle for `keep`: a file being replaced can be missing from one
    listing (the Claude home may be on a Windows drive), and a session forgotten then would come
    back with the id of an event already stored."""
    if now is None:
        return after_failure(before, at)
    before = before or {}
    stamps = {event.session: event.observed_at for event in events}
    recorded: dict[str, LiveRun] = {}
    for session, run in now.items():
        old = before.get(session)
        kept = run.at if old is None else old.at
        recorded[session] = replace(run, at=stamps.get(session, kept))
    for session, run in before.items():
        if session in now:
            continue
        # No pid: its process may now serve another session (`/clear`), and `Harness.live` must
        # not carry this one over that session's file.
        if run.state != "idle":
            recorded[session] = replace(
                run,
                state="idle",
                waiting_on=None,
                background=0,
                at=stamps[session],
                pid=0,
                gone_at=run.gone_at or stamps[session],
            )
        elif run.pid:
            recorded[session] = replace(run, pid=0, gone_at=max(at, run.at))
        elif at - (run.gone_at or run.at) < keep:
            recorded[session] = run
    return recorded


def end_event(
    session: str, run: str, *, harness: str, machine: str, parent_run: str | None, at: datetime
) -> Event:
    """The end at `at` of a run that said nothing of it: `session.ended` for a session that is no
    longer running, and `agent.finished` for an agent of one."""
    name = "session.ended" if run == session else "agent.finished"
    return Event(
        id=event_id(machine, harness, f"registry/{session}", f"{run}@{at.isoformat()}", name),
        name=name,
        observed_at=at,
        machine=machine,
        harness=harness,
        harness_version=None,
        session=session,
        run=run,
        parent_run=parent_run,
        source="inferred",
        attrs={},
    )


def guessed_idle(session: str, *, harness: str, machine: str, at: datetime) -> Event:
    """The guess that a session which was never seen running is idle since its last event, `at`."""
    return _state_event(
        LiveRun(session, "idle", None, at, version=None),
        harness=harness,
        machine=machine,
        state="idle",
        waiting_on=None,
        record_key=f"idle@{at.isoformat()}",
        at=at,
        source="inferred",
    )
