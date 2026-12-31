"""The list of runs that need the owner (`vigil.fleet.needs`): events in, list out."""

import contextlib
import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import (
    FULL,
    PUSH_DESK,
    READ,
    T0,
    HubEnv,
    install_fixture_transcripts,
    make_event,
    state_event,
)
from tests.test_harness_claude_live import alive, write_registry
from tests.test_web_fleet import heartbeat
from vigil.fleet import needs_facts
from vigil.fleet.collector import collect_files, collect_live
from vigil.fleet.events import AttrValue, Event, to_wire
from vigil.fleet.needs import (
    REASONS,
    RULES,
    SETTLED,
    STALLED,
    Candidate,
    Contact,
    Facts,
    Item,
    Needs,
    needs_you,
    to_json,
)
from vigil.fleet.store import append, open_store
from vigil.harness.adapters import claude_code
from vigil.harness.claude import live

ClientFor = Callable[..., TestClient]


def after(**time: float) -> datetime:
    return T0 + timedelta(**time)


def turn(
    at: datetime,
    *,
    asks: bool | None = True,
    background: int | None = 0,
    run: str = "s1",
    parent: str | None = None,
) -> Event:
    given = {"vigil.turn.asks": asks, "vigil.pending_background": background}
    attrs: dict[str, AttrValue] = {key: value for key, value in given.items() if value is not None}
    return make_event(
        name="turn.finished", attrs=attrs, at=at, run=run, parent_run=parent, record=at.isoformat()
    )


def child(name: str = "agent.started", *, at: datetime, run: str = "a1", **attrs: Any) -> Event:
    """An event of the subagent `run`, which `s1` started."""
    return make_event(
        name=name, at=at, run=run, parent_run="s1", record=at.isoformat(), attrs=attrs
    )


def child_state(
    at: datetime, state: str, waiting_on: str | None = None, run: str = "a1", parent: str = "s1"
) -> Event:
    attrs: dict[str, AttrValue] = {"vigil.state": state}
    if waiting_on is not None:
        attrs["vigil.waiting_on"] = waiting_on
    return make_event(
        name="session.state_changed",
        at=at,
        run=run,
        parent_run=parent,
        source="runner",
        attrs=attrs,
        record=f"{state}@{at.isoformat()}",
    )


def request(at: datetime, id: str, *, source: str = "runner", run: str = "w1") -> Event:
    attrs: dict[str, AttrValue] = {"vigil.permission.id": id, "vigil.tool.kind": "execute"}
    return make_event(
        name="permission.requested",
        at=at,
        run=run,
        parent_run="s1",
        source=source,
        attrs=attrs,
        record=id,
    )


def answer(at: datetime, id: str) -> Event:
    attrs: dict[str, AttrValue] = {
        "vigil.permission.id": id,
        "vigil.permission.decided_by": "owner",
    }
    return make_event(
        name="permission.resolved", at=at, run="w1", parent_run="s1", attrs=attrs, record=id
    )


def handoff(at: datetime, state: str) -> Event:
    attrs: dict[str, AttrValue] = {"vigil.handoff.id": "h1", "vigil.handoff.state": state}
    return make_event(
        name="handoff.changed",
        at=at,
        run="w1",
        parent_run="s1",
        source="runner",
        attrs=attrs,
        record=state,
    )


def resumed(at: datetime, **slept: float) -> Event:
    """What the collector is to record when the machine wakes `at`, having slept for so long."""
    milliseconds = timedelta(**slept) // timedelta(milliseconds=1)
    return make_event(
        name="machine.resumed",
        at=at,
        session="machine",
        run="machine",
        source="inferred",
        record=at.isoformat(),
        attrs={"vigil.suspended_ms": milliseconds},
    )


type Look = Callable[..., Needs]


@pytest.fixture
def look(fleet_db: sqlite3.Connection) -> Look:
    """Stores the events given, and returns the list as of `now`."""

    def now_listed(
        *events: Event,
        now: datetime,
        contacts: dict[str, Contact] | None = None,
        received_at: datetime | None = None,
    ) -> Needs:
        append(fleet_db, events, received_at=received_at)
        return needs_you(needs_facts.read(fleet_db), now=now, contacts=contacts)

    return now_listed


def brief(needs: Needs) -> list[tuple[str, str, str]]:
    return [(one.item.run, one.item.reason, one.item.certainty) for one in needs.items]


# What gets on the list.


@pytest.mark.parametrize("what", ["permission", "question"])
def test_an_open_prompt_or_question_is_reported(look: Look, what: str) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on=what)
    needs = look(waits, now=after(minutes=1))
    assert brief(needs) == [("s1", what, "reported")]
    assert needs.items[0].item.since == T0


def test_a_harness_that_does_not_say_what_it_waits_for(look: Look) -> None:
    needs = look(state_event("s1", T0, "requires_action"), now=after(minutes=1))
    assert brief(needs) == [("s1", "waiting", "reported")]


def test_a_turn_that_ended_with_a_question_is_inferred(look: Look) -> None:
    needs = look(turn(T0), state_event("s1", after(seconds=1), "idle"), now=after(minutes=1))
    assert brief(needs) == [("s1", "asked", "inferred")]


def test_the_registry_can_say_idle_before_the_transcript_says_that_the_turn_ended(
    look: Look,
) -> None:
    needs = look(state_event("s1", T0, "idle"), turn(after(seconds=1)), now=after(minutes=1))
    assert brief(needs) == [("s1", "asked", "inferred")]


@pytest.mark.parametrize(
    ("error", "reason"),
    [("overloaded", "failed"), ("timeout", "timed_out"), ("timed_out", "timed_out")],
)
def test_a_run_that_ended_with_an_error(look: Look, error: str, reason: str) -> None:
    ended = child("agent.finished", at=after(minutes=1), **{"error.type": error})
    needs = look(
        state_event("s1", T0, "running"), child(at=T0), ended, now=after(minutes=1, seconds=1)
    )
    assert brief(needs) == [("a1", reason, "reported")]


@pytest.mark.parametrize("state", ["failed", "timed_out"])
def test_a_hand_off_that_failed(look: Look, state: str) -> None:
    needs = look(
        state_event("s1", T0, "idle"), handoff(after(minutes=1), state), now=after(minutes=2)
    )
    assert brief(needs) == [("w1", state, "reported")]


def test_a_running_run_with_no_event_for_long_is_stalled(look: Look) -> None:
    running = state_event("s1", T0, "running")
    assert brief(look(running, now=T0 + STALLED - timedelta(seconds=1))) == []
    needs = look(now=T0 + STALLED)
    assert brief(needs) == [("s1", "stalled", "inferred")]
    assert needs.items[0].item.since == T0


def test_a_request_of_a_worker(look: Look) -> None:
    lead = state_event("s1", T0, "running")
    needs = look(lead, request(T0, "p1"), request(after(seconds=1), "p2"), now=after(minutes=1))
    assert brief(needs) == [("w1", "permission", "reported")] * 2
    assert [one.item.request for one in needs.items] == ["p1", "p2"]
    guessed = look(answer(after(minutes=1), "p1"), now=after(minutes=2))
    assert [one.item.request for one in guessed.items] == ["p2"]
    assert brief(look(request(T0, "p3", source="inferred", run="w2"), now=after(minutes=2))) == [
        ("w1", "permission", "reported"),
        ("w2", "permission", "inferred"),
    ]


def test_a_request_and_a_waiting_state_of_one_run_are_one_item(look: Look) -> None:
    waits = child_state(T0, "requires_action", "permission", run="w1")
    needs = look(request(T0, "p1"), waits, now=after(minutes=1))
    assert [one.item.request for one in needs.items] == ["p1"]


# What never does.


def test_a_menu_that_the_owner_opened_is_not_on_it(look: Look) -> None:
    """The registry says `dialog open`, which is stored as `other`."""
    needs = look(state_event("s1", T0, "requires_action", waiting_on="other"), now=after(days=1))
    assert needs == Needs((), None)


def test_a_short_wait_is_not_on_it_and_the_list_says_when_it_will_be(look: Look) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on="permission")
    assert look(waits, now=T0 + SETTLED - timedelta(milliseconds=1)) == Needs((), T0 + SETTLED)
    assert brief(look(now=T0 + SETTLED)) == [("s1", "permission", "reported")]


def test_a_prompt_that_a_rule_denied_at_once_is_not_on_it(look: Look) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on="permission")
    went_on = state_event("s1", after(milliseconds=100), "running")
    assert brief(look(waits, went_on, now=after(seconds=5))) == []


@pytest.mark.parametrize("asks", [False, None])
def test_that_a_turn_ended_is_no_reason(look: Look, asks: bool | None) -> None:
    idle = state_event("s1", after(seconds=1), "idle")
    assert brief(look(turn(T0, asks=asks), idle, now=after(days=1))) == []


def test_a_question_with_agents_in_the_background_is_not_on_it(look: Look) -> None:
    idle = state_event("s1", after(seconds=1), "idle")
    assert brief(look(turn(T0, background=1), idle, now=after(minutes=1))) == []


def background_shell(at: datetime) -> Event:
    return make_event(
        name="session.state_changed",
        at=at,
        source="registry",
        record=f"shell@{at.isoformat()}",
        attrs={"vigil.state": "idle", "vigil.pending_background": 1},
    )


def test_a_question_with_a_shell_in_the_background_waits_for_it_to_end(look: Look) -> None:
    needs = look(turn(T0), background_shell(after(seconds=1)), now=after(minutes=1))
    assert brief(needs) == []
    needs = look(state_event("s1", after(minutes=1), "idle"), now=after(minutes=2))
    assert brief(needs) == [("s1", "asked", "inferred")]


def test_a_question_of_a_session_that_is_busy_is_not_on_it(look: Look) -> None:
    assert brief(look(turn(T0), state_event("s1", T0, "running"), now=after(minutes=1))) == []


def test_a_question_of_a_session_with_no_reported_state_is_not_on_it(look: Look) -> None:
    assert brief(look(turn(T0), now=after(minutes=1))) == []
    guessed = state_event("s1", after(seconds=1), "idle", source="inferred")
    assert brief(look(guessed, now=after(minutes=1))) == []


def test_a_question_that_was_answered_does_not_come_back(look: Look) -> None:
    """An interrupted turn has no end in the transcript: the last that has one is the one before."""
    needs = look(
        turn(T0),
        state_event("s1", after(seconds=1), "idle"),
        state_event("s1", after(minutes=1), "running"),
        state_event("s1", after(minutes=2), "idle"),
        now=after(minutes=3),
    )
    assert brief(needs) == []


def test_work_after_a_question_says_that_it_was_answered(look: Look) -> None:
    """The registry can be busy for less than the time between two looks at it."""
    idle = state_event("s1", after(seconds=1), "idle")
    worked = make_event(name="usage.recorded", at=after(minutes=1))
    assert brief(look(turn(T0), idle, worked, now=after(minutes=3))) == []


def test_a_question_that_a_subagent_ends_with_is_for_its_parent(look: Look) -> None:
    ended = turn(T0, run="a1", parent="s1")
    assert brief(look(ended, child_state(T0, "idle"), now=after(minutes=1))) == []


def test_a_run_whose_child_works_is_not_stalled(look: Look) -> None:
    running = state_event("s1", T0, "running")
    works = child(at=T0), child("tool.started", at=after(minutes=15))
    assert brief(look(running, *works, now=after(minutes=16))) == []
    assert brief(look(now=after(minutes=25))) == [("s1", "stalled", "inferred")]


def test_a_subagent_is_not_said_to_be_stalled(look: Look) -> None:
    """It reports no state, and many are never marked finished."""
    idle = state_event("s1", after(minutes=1), "idle")
    assert brief(look(idle, child(at=T0), now=after(hours=2))) == []


# Children.


def test_a_waiting_child_of_a_parent_that_looks_idle(look: Look) -> None:
    started = make_event(name="session.started", at=T0, attrs={"vigil.project": "example-app"})
    needs = look(
        started,
        state_event("s1", after(minutes=1), "idle"),
        child_state(after(minutes=2), "requires_action", "permission"),
        now=after(minutes=3),
    )
    assert brief(needs) == [("a1", "permission", "reported")]
    (item,) = to_json(needs)
    assert (item["parent"], item["parent_label"]) == ("s1", "example-app")


def test_a_parent_that_a_waiting_child_holds_up_is_not_stalled(look: Look) -> None:
    lead = state_event("s1", T0, "running")
    between = child(at=T0)
    waits = child_state(T0, "requires_action", "question", run="a2", parent="a1")
    assert brief(look(lead, between, waits, now=after(hours=1))) == [("a2", "question", "reported")]


def test_a_lead_whose_worker_asks_is_not_stalled(look: Look) -> None:
    lead = state_event("s1", T0, "running")
    needs = look(lead, request(T0, "p1"), now=after(hours=1))
    assert brief(needs) == [("w1", "permission", "reported")]


# What takes an item off.


@pytest.mark.parametrize("what", ["permission", "question"])
def test_an_open_prompt_goes_when_the_state_changes_and_not_with_time(
    look: Look, what: str
) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on=what)
    assert brief(look(waits, now=after(days=400))) == [("s1", what, "reported")]
    went_on = state_event("s1", after(days=1), "running")
    assert brief(look(went_on, now=after(days=1, minutes=1))) == []


def test_a_question_goes_when_the_session_ends_and_not_with_time(look: Look) -> None:
    needs = look(turn(T0), state_event("s1", after(seconds=1), "idle"), now=after(days=400))
    assert brief(needs) == [("s1", "asked", "inferred")]
    ended = make_event(name="session.ended", at=after(days=1), source="inferred")
    assert brief(look(ended, now=after(days=2))) == []


def test_an_open_prompt_goes_when_its_run_ends(look: Look) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on="permission")
    ended = make_event(name="session.ended", at=after(minutes=1), source="inferred")
    assert brief(look(waits, ended, now=after(minutes=2))) == []


def test_a_request_goes_when_its_run_ends_or_with_its_answer_in_any_order(look: Look) -> None:
    lead = state_event("s1", T0, "running")
    answered = answer(after(minutes=1), "p1")
    assert brief(look(lead, answered, request(T0, "p1"), now=after(minutes=2))) == []
    assert len(look(request(after(minutes=2), "p2"), now=after(minutes=3)).items) == 1
    ended = make_event(name="agent.finished", at=after(minutes=3), run="w1", parent_run="s1")
    assert brief(look(ended, now=after(minutes=4))) == []


def failed(at: datetime) -> Event:
    return child("agent.finished", at=at, **{"error.type": "overloaded"})


def test_a_failure_goes_when_the_run_goes_on(look: Look) -> None:
    lead = state_event("s1", T0, "running")
    assert len(look(lead, failed(after(minutes=1)), now=after(minutes=2)).items) == 1
    went_on = child("tool.started", at=after(minutes=3))
    assert brief(look(went_on, now=after(minutes=4))) == []


@pytest.mark.parametrize("bad", [failed, lambda at: handoff(at, "failed")])
def test_a_failure_goes_when_what_started_the_run_begins_another_turn(
    look: Look, bad: Callable[[datetime], Event]
) -> None:
    lead = state_event("s1", T0, "running")
    idle = state_event("s1", after(minutes=2), "idle")
    assert len(look(lead, bad(after(minutes=1)), idle, now=after(days=30)).items) == 1
    # It stays gone once that turn is over.
    again = state_event("s1", after(minutes=3), "running")
    over = state_event("s1", after(minutes=4), "idle")
    assert brief(look(again, over, now=after(days=30))) == []


def test_a_failure_goes_when_what_started_the_run_ends(look: Look) -> None:
    lead = state_event("s1", T0, "running")
    ended = make_event(name="session.ended", at=after(minutes=2), source="inferred")
    assert brief(look(lead, failed(after(minutes=1)), ended, now=after(minutes=3))) == []


def test_a_failed_hand_off_goes_when_the_owner_discards_it(look: Look) -> None:
    lead = state_event("s1", T0, "idle")
    # The end of the run says the same, and the hand-off has the last word.
    ended = make_event(
        name="agent.finished",
        at=after(minutes=1),
        run="w1",
        parent_run="s1",
        attrs={"error.type": "denied"},
    )
    needs = look(lead, handoff(after(minutes=1), "failed"), ended, now=after(hours=1))
    assert brief(needs) == [("w1", "failed", "reported")]
    assert brief(look(handoff(after(hours=1), "discarded"), now=after(hours=2))) == []


def test_a_stall_goes_with_the_next_event(look: Look) -> None:
    assert len(look(state_event("s1", T0, "running"), now=after(hours=1)).items) == 1
    needs = look(make_event(at=after(hours=1)), now=after(hours=1, minutes=1))
    assert needs == Needs((), after(hours=1) + STALLED)


def test_a_failed_look_at_the_registry_takes_nothing_off(look: Look) -> None:
    """The state is then unknown, which is no sign that anything changed."""
    waits = state_event("s1", T0, "requires_action", waiting_on="permission")
    lost = state_event("s1", after(minutes=1), "unknown", source="inferred")
    needs = look(waits, lost, now=after(minutes=30))
    assert brief(needs) == [("s1", "permission", "reported")]
    (one,) = needs.items
    assert (one.last_known, one.known_at) == (True, after(minutes=1))
    assert brief(look(state_event("s1", after(hours=1), "running"), now=after(hours=1))) == []


def test_a_harness_that_says_it_does_not_know_takes_an_item_off(look: Look) -> None:
    """Antigravity never says more of a session than that it waits, or that it is open."""
    waits = state_event("s1", T0, "requires_action")
    opened = state_event("s1", after(minutes=1), "unknown")
    assert brief(look(waits, opened, now=after(minutes=2))) == []


# Sleep and silence.


def test_a_machine_that_sleeps_while_an_item_is_open_raises_no_stall_when_it_wakes(
    look: Look,
) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on="permission")
    runs = state_event("s2", T0, "running")
    before = look(waits, runs, now=after(minutes=5))
    assert brief(before) == [("s1", "permission", "reported")]
    woke = resumed(after(hours=8), hours=7, minutes=55)
    needs = look(woke, now=after(hours=8))
    assert needs.items == before.items
    # Awake for 5 minutes before and none since, so 5 more to go.
    assert needs.next_at == after(hours=8, minutes=5)
    assert brief(look(now=after(hours=8, minutes=5)))[1:] == [("s2", "stalled", "inferred")]


def test_time_asleep_counts_once_and_only_since_the_last_event(look: Look) -> None:
    runs = state_event("s1", after(minutes=30), "running")
    asleep = (
        resumed(after(minutes=20), minutes=20),  # before the event
        resumed(after(minutes=40), minutes=20),  # half of it before
        resumed(after(minutes=41), minutes=6),  # five of these minutes are in the last one
    )
    needs = look(runs, *asleep, now=after(minutes=41))
    assert needs == Needs((), after(minutes=30) + STALLED + timedelta(minutes=11))


def test_a_sleep_of_another_machine_does_not_count(look: Look) -> None:
    other = make_event(
        name="machine.resumed",
        at=after(minutes=11),
        machine="laptop",
        run="machine",
        session="machine",
        attrs={"vigil.suspended_ms": 2**53},
    )
    needs = look(state_event("s1", T0, "running"), other, now=after(minutes=11))
    assert brief(needs) == [("s1", "stalled", "inferred")]


def test_a_sleep_longer_than_time_itself(look: Look) -> None:
    woke = make_event(
        name="machine.resumed",
        at=after(minutes=11),
        run="machine",
        session="machine",
        attrs={"vigil.suspended_ms": 2**53},
    )
    needs = look(state_event("s1", T0, "running"), woke, now=after(minutes=11))
    assert brief(needs) == [("s1", "stalled", "inferred")]


def test_a_silent_machine_keeps_its_items_and_gets_no_stall(look: Look) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on="question")
    runs = state_event("s2", T0, "running")
    silent = {"desk": Contact(after(minutes=2), silent=True)}
    needs = look(waits, runs, now=after(days=3), contacts=silent, received_at=T0)
    assert brief(needs) == [("s1", "question", "reported")]
    (one,) = needs.items
    assert (one.last_known, one.known_at) == (True, after(minutes=2))


def test_a_stall_from_before_the_silence_stays(look: Look) -> None:
    runs = state_event("s1", T0, "running")
    silent = {"desk": Contact(after(minutes=12), silent=True)}
    needs = look(runs, now=after(days=3), contacts=silent, received_at=T0)
    assert brief(needs) == [("s1", "stalled", "inferred")]
    assert needs.items[0].last_known


def test_a_machine_that_left_the_config_keeps_its_items_too(look: Look) -> None:
    waits = state_event("s1", T0, "requires_action", waiting_on="question")
    gone = {"desk": Contact(None, silent=True)}
    (one,) = look(waits, now=after(days=3), contacts=gone, received_at=T0).items
    assert (one.last_known, one.known_at) == (True, None)


def test_no_stall_is_raised_past_the_last_contact(look: Look) -> None:
    """A machine that has just gone to sleep is not called silent for some minutes."""
    contact = {"desk": Contact(after(minutes=9), silent=False)}
    runs = state_event("s1", T0, "running")
    needs = look(runs, now=after(minutes=11), contacts=contact, received_at=T0)
    assert brief(needs) == []


def test_events_that_arrive_late_are_no_stall(look: Look) -> None:
    """The machine was offline, and sent what it had when it came back."""
    back = after(hours=1)
    contact = {"desk": Contact(back, silent=False)}
    needs = look(state_event("s1", T0, "running"), now=back, contacts=contact, received_at=back)
    assert needs == Needs((), back + STALLED)


def test_a_clock_that_is_ahead_does_not_hide_a_wait(look: Look) -> None:
    waits = state_event("s1", after(hours=1), "requires_action", waiting_on="permission")
    contact = {"desk": Contact(T0, silent=False)}
    needs = look(waits, now=T0 + SETTLED, contacts=contact, received_at=T0)
    assert brief(needs) == [("s1", "permission", "reported")]


# The list as a whole.


def test_what_is_reported_comes_first_and_then_what_has_waited_longest(look: Look) -> None:
    def waits(run: str, at: datetime, machine: str = "desk") -> Event:
        return state_event(run, at, "requires_action", waiting_on="permission", machine=machine)

    needs = look(
        turn(T0, run="s1"),
        state_event("s1", T0, "idle"),
        waits("s2", after(minutes=2)),
        waits("s3", after(minutes=1)),
        waits("s4", T0, machine="laptop"),
        now=after(minutes=9),
        contacts={
            "laptop": Contact(after(minutes=1), silent=True),
            "desk": Contact(after(minutes=9), silent=False),
        },
    )
    assert [one.item.run for one in needs.items] == ["s3", "s2", "s1", "s4"]


def test_the_list_does_not_depend_on_the_order_of_arrival(tmp_path: Path) -> None:
    events = [
        turn(T0),
        state_event("s1", after(seconds=1), "idle"),
        failed(after(seconds=2)),
        state_event("s2", T0, "running"),
        resumed(after(minutes=9), minutes=2),
        request(after(seconds=3), "p1"),
        request(after(seconds=3), "p2"),
        answer(after(minutes=1), "p1"),
    ]
    lists = []
    for name, ordered in (("one", events), ("two", events[::-1])):
        with contextlib.closing(open_store(tmp_path / name)) as conn:
            append(conn, ordered)
            lists.append(needs_you(needs_facts.read(conn), now=after(minutes=11)))
    assert lists[0] == lists[1]
    assert sorted(brief(lists[0])) == [
        ("a1", "failed", "reported"),
        ("s1", "asked", "inferred"),
        ("w1", "permission", "reported"),
    ]


def test_another_module_can_add_a_rule(fleet_db: sqlite3.Connection) -> None:
    def everything(facts: Facts) -> Iterator[Candidate]:
        for (machine, run), row in facts.runs.items():
            item = Item(machine, run, "waiting", "inferred", row.started_at)
            yield Candidate(item, row.started_at)

    append(fleet_db, [state_event("s1", T0, "idle")])
    facts = needs_facts.read(fleet_db)
    assert needs_you(facts, now=after(minutes=1)).items == ()
    needs = needs_you(facts, now=after(minutes=1), rules=(*RULES, everything))
    assert brief(needs) == [("s1", "waiting", "inferred")]


# From Claude Code's files to the list.


def test_the_recorded_sessions(
    claude_home: Path, fleet_db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture transcripts, with a registry that says what each session is doing."""
    defaults = {**(live.read_registry.__kwdefaults__ or {}), "alive": alive}
    monkeypatch.setattr(live.read_registry, "__kwdefaults__", defaults)
    install_fixture_transcripts(claude_home)
    says: dict[str, dict[str, str]] = {
        "e47d2def-0bb3-4d50-9f9c-8e38e4cdcfba": {
            "status": "waiting",
            "waitingFor": "permission prompt",
        },
        "c8232e85-1b73-42a7-b6af-192de6b33a26": {
            "status": "waiting",
            "waitingFor": "input needed",
        },
        "68e04fa1-b95c-4610-8221-261395d0ca5d": {"status": "waiting", "waitingFor": "dialog open"},
        "f26f1b2c-d3b2-4389-b0ed-aba7e19e8594": {"status": "idle"},
        "7fb815ab-28b5-4123-85d0-64e6fd3b4141": {"status": "shell"},
        "7bf4d32d-3526-48a2-9532-46c8ec375e87": {"status": "busy"},
    }
    harness = claude_code(claude_home)
    collect_files(fleet_db, harness, "desk")
    now = datetime.now(UTC)
    for pid, (session, status) in enumerate(says.items(), 101):
        updated = int((now - timedelta(minutes=1)).timestamp() * 1000)
        fields = {"sessionId": session, "statusUpdatedAt": updated, **status}
        write_registry(claude_home, pid=pid, **fields)
    collect_live(fleet_db, harness, "desk", {}, at=now)
    facts = needs_facts.read(fleet_db)
    assert brief(needs_you(facts, now=now)) == [
        ("c8232e85-1b73-42a7-b6af-192de6b33a26", "question", "reported"),
        ("e47d2def-0bb3-4d50-9f9c-8e38e4cdcfba", "permission", "reported"),
    ]
    later = brief(needs_you(facts, now=now + STALLED))
    assert later[2:] == [("7bf4d32d-3526-48a2-9532-46c8ec375e87", "stalled", "inferred")]


# The API.


def ask(client: TestClient) -> dict[str, Any]:
    answer = client.get("/api/v1/needs-you")
    assert answer.status_code == 200
    data: dict[str, Any] = answer.json()
    return data


def push(client: TestClient, events: Iterable[Event]) -> None:
    sent = [to_wire(event) for event in events]
    body = {"format": 1, "epoch": "e" * 16, "first_seq": 1, "events": sent}
    answer = client.post("/ingest/desk/events", json=body)
    assert answer.status_code == 200 and answer.json().get("dropped", 0) == 0


def test_a_hub_serves_the_list_and_starts_nothing(
    hub_env: HubEnv, hub_app: FastAPI, hub_client_for: ClientFor
) -> None:
    now = datetime.now(UTC)
    since = now - timedelta(minutes=3)
    waits = state_event("s1", since, "requires_action", waiting_on="permission")
    idle = state_event("s2", since, "idle")
    asks = make_event(
        name="turn.finished", at=since, run="s2", session="s2", attrs={"vigil.turn.asks": True}
    )
    client = hub_client_for(FULL)
    assert ask(client)["items"] == []
    push(hub_client_for(PUSH_DESK), [waits, idle, asks])
    heartbeat(hub_app, "desk", timedelta(0))
    data = ask(client)
    assert data["items"][0] == {
        "machine": "desk",
        "run": "s1",
        "reason": "permission",
        "certainty": "reported",
        "since": since.isoformat(),
        "request": None,
        "session": "s1",
        "harness": "claude-code",
        "label": "main",
        "kind": "main",
        "parent": None,
        "parent_label": None,
        "last_known": False,
        "known_at": None,
    }
    assert [(one["run"], one["reason"]) for one in data["items"][1:]] == [("s2", "asked")]
    assert (data["cursor"], data["next_at"], data["no_waiting"]) == (3, None, [])

    seen = heartbeat(hub_app, "desk", timedelta(minutes=20))
    items = ask(client)["items"]
    assert [(one["run"], one["last_known"], one["known_at"]) for one in items] == [
        ("s1", True, seen.isoformat()),
        ("s2", True, seen.isoformat()),
    ]
    assert hub_env.bin.calls("claude") == []


def test_reading_the_list_writes_nothing(hub_env: HubEnv, hub_client_for: ClientFor) -> None:
    with contextlib.closing(open_store(hub_env.data_dir / "fleet.db")) as conn:
        append(conn, [state_event("s1", T0, "running")])
        before = list(conn.iterdump())
        ask(hub_client_for(READ))
        assert list(conn.iterdump()) == before


def test_the_list_is_not_there_when_fleet_is_off(web_client: TestClient) -> None:
    answer = web_client.get("/api/v1/needs-you")
    assert (answer.status_code, answer.json()) == (404, {"detail": "fleet is not enabled"})


def test_a_machine_of_its_own_says_when_the_list_changes_next(
    web_client: TestClient, tmp_path: Path
) -> None:
    app: Any = web_client.app
    app.state.vigil.fleet = lambda: open_store(tmp_path / "fleet.db")
    now = datetime.now(UTC)
    with contextlib.closing(open_store(tmp_path / "fleet.db")) as conn:
        append(conn, [state_event("s1", now, "running")])
    data = ask(web_client)
    assert data["items"] == [] and data["next_at"] == (now + STALLED).isoformat()


def test_the_page_has_words_for_every_reason(hub_client_for: ClientFor) -> None:
    client = hub_client_for(FULL)
    page = client.get("/live").text
    assert page.index('id="needs"') < page.index('id="panel"')  # above the lanes
    script = client.get("/static/fleet/live.js").text
    reading = client.get("/static/fleet/lanes.js").text
    words = reading.partition("const REASONS = {")[2].partition("};")[0]
    assert set(REASONS) == {line.split(":")[0].strip() for line in words.strip().splitlines()}
    assert json.dumps("/api/v1/needs-you") in script
