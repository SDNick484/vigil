"""The layout of runs into lanes, segments and links (`vigil.fleet.lanes`)."""

import json
from dataclasses import replace
from datetime import timedelta

from tests.conftest import T0
from vigil.fleet.lanes import (
    MAX_FINISHED_CHILDREN,
    WORKING_FOR,
    Fold,
    Layout,
    Link,
    Segment,
    layout,
    to_json,
)
from vigil.fleet.store import MAX_DEPTH, RunRow, Sleep, StateChange

W0, W1 = T0, T0 + timedelta(hours=2)


def minute(count: int) -> timedelta:
    return timedelta(minutes=count)


def run_row(
    run: str,
    *,
    parent: str | None = None,
    at: int = 0,
    ended: int | None = None,
    machine: str = "desk",
) -> RunRow:
    """A run that started `at` minutes after `T0`. A child's session is the run that its chain of
    parents starts from, which these tests always name `s1`."""
    started = T0 + minute(at)
    return RunRow(
        machine=machine,
        run=run,
        session=run if parent is None else "s1",
        parent_run=parent,
        harness="claude-code",
        label=None,
        kind="main" if parent is None else "subagent",
        depth=0 if parent is None else 1,
        model=None,
        started_at=started,
        ended_at=None if ended is None else T0 + minute(ended),
        last_event_at=started,
        state="unknown",
        waiting_on=None,
        state_source="inferred",
        state_at=started,
    )


def change(
    run: str,
    at: int,
    state: str,
    waiting_on: str | None = None,
    *,
    source: str = "registry",
    machine: str = "desk",
) -> StateChange:
    return StateChange(machine, run, T0 + minute(at), state, waiting_on, source)


def test_an_empty_window() -> None:
    assert layout([], [], start=W0, end=W1) == Layout(W0, W1, (), (), ())


def test_one_run_with_no_state_is_unknown_and_inferred() -> None:
    (lane,) = layout([run_row("s1")], [], start=W0, end=W1).lanes
    assert lane.segments == (Segment(W0, W1, "unknown", None, True),)


def test_a_run_with_no_state_is_running_until_its_last_event() -> None:
    run = run_row("s1", at=10)
    run = replace(run, last_event_at=T0 + minute(40))
    (lane,) = layout([run], [], start=W0, end=W1).lanes
    assert lane.segments == (
        Segment(T0 + minute(10), T0 + minute(40), "running", None, True),
        Segment(T0 + minute(40), W1, "unknown", None, True),
    )


def last_heard(run: RunRow, before_end: timedelta) -> RunRow:
    return replace(run, last_event_at=W1 - before_end)


def test_a_subagent_with_a_recent_event_is_probably_running() -> None:
    run = last_heard(run_row("a1", parent="s1", at=10), timedelta(seconds=10))
    (lane,) = layout([run], [], start=W0, end=W1).lanes
    assert lane.segments == (Segment(T0 + minute(10), W1, "running", None, True),)


def test_a_subagent_is_unknown_once_it_has_been_quiet_for_long() -> None:
    run = last_heard(run_row("a1", parent="s1", at=10), minute(5))
    (lane,) = layout([run], [], start=W0, end=W1).lanes
    quiet = W1 - minute(5) + WORKING_FOR
    assert lane.segments == (
        Segment(T0 + minute(10), quiet, "running", None, True),
        Segment(quiet, W1, "unknown", None, True),
    )


def test_a_subagent_that_ended_ran_to_its_end_and_no_longer() -> None:
    run = replace(run_row("a1", parent="s1", at=10, ended=119), last_event_at=T0 + minute(119))
    (lane,) = layout([run], [], start=W0, end=W1).lanes
    assert lane.segments == (Segment(T0 + minute(10), T0 + minute(119), "running", None, True),)


def test_a_main_run_with_no_state_gets_no_such_grace() -> None:
    run = last_heard(run_row("s1", at=10), timedelta(seconds=10))
    (lane,) = layout([run], [], start=W0, end=W1).lanes
    assert lane.segments[-1] == Segment(W1 - timedelta(seconds=10), W1, "unknown", None, True)


def test_a_run_with_no_end_leaves_once_it_is_quiet_and_not_in_a_lasting_state() -> None:
    old = [run_row(name, at=-300) for name in ("idle", "unknown", "running", "requires_action")]
    runs = [replace(run, state=run.run) for run in old]
    heard = replace(run_row("heard", at=-300), last_event_at=W0, state="idle")
    changed = replace(run_row("changed", at=-300), state_at=W0, state="idle")
    result = layout([*runs, heard, changed], [], start=W0, end=W1)
    assert {lane.run for lane in result.lanes} == {
        "running",
        "requires_action",
        "heard",
        "changed",
    }


def test_depth_is_limited() -> None:
    runs = [replace(run_row("a1", parent="s1"), depth=depth) for depth in (3, 2**53)]
    depths = [layout([run], [], start=W0, end=W1).lanes[0].depth for run in runs]
    assert depths == [3, MAX_DEPTH]


def test_an_ended_run_with_no_state_was_running_to_its_end() -> None:
    (lane,) = layout([run_row("s1", at=10, ended=20)], [], start=W0, end=W1).lanes
    assert (lane.start, lane.end) == (T0 + minute(10), T0 + minute(20))
    assert lane.segments == (Segment(T0 + minute(10), T0 + minute(20), "running", None, True),)


def test_a_lane_is_labelled_by_its_label_or_else_its_kind() -> None:
    named = replace(run_row("s2", at=1), label="retro-repo")
    result = layout([run_row("s1"), named], [], start=W0, end=W1)
    assert [lane.label for lane in result.lanes] == ["main", "retro-repo"]


def test_children_sit_under_their_parent_with_links() -> None:
    runs = [
        run_row("s1"),
        run_row("a1", parent="s1", at=5),
        run_row("a2", parent="a1", at=9),
        run_row("s2", at=1),
    ]
    result = layout(runs, [], start=W0, end=W1)
    assert [(lane.run, lane.row) for lane in result.lanes] == [
        ("s1", 0),
        ("a1", 1),
        ("a2", 2),
        ("s2", 3),
    ]
    assert result.links == (
        Link("desk", "s1", "a1", T0 + minute(5)),
        Link("desk", "a1", "a2", T0 + minute(9)),
    )


def test_a_child_with_no_parent_in_the_result_comes_last_without_a_link() -> None:
    runs = [run_row("a1", parent="gone"), run_row("s1", at=5), run_row("a2", parent="a1", at=8)]
    result = layout(runs, [], start=W0, end=W1)
    assert [lane.run for lane in result.lanes] == ["s1", "a1", "a2"]
    assert [(link.parent, link.child) for link in result.links] == [("a1", "a2")]


def test_runs_that_name_each_other_as_parent_are_still_shown_once() -> None:
    runs = [run_row("a1", parent="a2"), run_row("a2", parent="a1", at=1)]
    result = layout(runs, [], start=W0, end=W1)
    assert [lane.run for lane in result.lanes] == ["a1", "a2"]


def test_a_very_deep_chain_of_children() -> None:
    runs = [run_row("r0")] + [run_row(f"r{i}", parent=f"r{i - 1}") for i in range(1, 3000)]
    assert len(layout(runs, [], start=W0, end=W1).lanes) == 3000


def test_state_changes_become_segments() -> None:
    changes = [
        change("s1", 0, "running"),
        change("s1", 30, "requires_action", "permission"),
        change("s1", 33, "running", source="inferred"),
    ]
    (lane,) = layout([run_row("s1")], changes, start=W0, end=W1).lanes
    assert [(s.state, s.waiting_on, s.inferred) for s in lane.segments] == [
        ("running", None, False),
        ("requires_action", "permission", False),
        ("running", None, True),
    ]
    assert lane.segments[1].end == lane.segments[2].start == W0 + timedelta(minutes=33)
    assert lane.segments[2].end == W1


def test_a_run_is_unknown_until_its_first_state_change() -> None:
    (lane,) = layout([run_row("s1")], [change("s1", 10, "running")], start=W0, end=W1).lanes
    assert lane.segments == (
        Segment(W0, T0 + minute(10), "unknown", None, True),
        Segment(T0 + minute(10), W1, "running", None, False),
    )


def test_state_changes_are_cut_to_the_runs_start_and_end() -> None:
    changes = [change("s1", 2, "idle"), change("s1", 5, "running"), change("s1", 50, "idle")]
    (lane,) = layout([run_row("s1", at=10, ended=40)], changes, start=W0, end=W1).lanes
    assert lane.segments == (Segment(T0 + minute(10), T0 + minute(40), "running", None, False),)


def test_forty_eight_finished_children_collapse() -> None:
    runs = [run_row("s1")] + [run_row(f"a{i}", parent="s1", at=i, ended=i + 1) for i in range(48)]
    result = layout(runs, [], start=W0, end=W1)
    (parent,) = [lane for lane in result.lanes if lane.run == "s1"]
    assert parent.hidden_children == 40 and len(result.lanes) == 1 + MAX_FINISHED_CHILDREN
    assert [lane.run for lane in result.lanes[1:]] == [f"a{i}" for i in reversed(range(40, 48))]
    assert [link.child for link in result.links] == [f"a{i}" for i in reversed(range(40, 48))]
    # They ran one after the other, so they are one stretch of the parent's line.
    assert parent.folds == (Fold(T0, T0 + minute(40), 40),)


def test_a_collapsed_child_takes_its_subtree_with_it() -> None:
    runs = [run_row("s1")]
    runs += [run_row(f"a{i}", parent="s1", at=i, ended=i + 1) for i in range(10)]
    runs += [run_row(f"b{i}", parent=f"a{i}", at=i, ended=i + 1) for i in range(10)]
    result = layout(runs, [], start=W0, end=W1)
    expected = ["s1"] + [name for i in reversed(range(2, 10)) for name in (f"a{i}", f"b{i}")]
    assert [lane.run for lane in result.lanes] == expected
    assert [link.child for link in result.links] == expected[1:]
    assert [lane.hidden_children for lane in result.lanes] == [2] + [0] * 16


def test_a_finished_child_with_a_running_descendant_is_always_kept() -> None:
    runs = [run_row("s1")]
    runs += [run_row(f"a{i}", parent="s1", at=i, ended=i + 1) for i in range(10)]
    runs += [run_row("b0", parent="a0", at=0, ended=1), run_row("c0", parent="b0", at=0)]
    result = layout(runs, [], start=W0, end=W1)
    # a0 does not count toward the eight, so only a1 of the other nine is left out.
    assert [lane.run for lane in result.lanes] == [
        "s1",
        *(f"a{i}" for i in reversed(range(2, 10))),
        *("a0", "b0", "c0"),
    ]
    assert result.lanes[0].hidden_children == 1


def test_hidden_children_that_ran_apart_are_told_apart() -> None:
    times = [(-9, -2), (1, 5), (4, 6), (6, 7), (9, 9), (-5, 3)]  # before the window, or into it
    hidden = [run_row(f"h{i}", parent="s1", at=a, ended=b) for i, (a, b) in enumerate(times)]
    newest = [run_row(f"n{i}", parent="s1", at=60, ended=61) for i in range(MAX_FINISHED_CHILDREN)]
    runs = [run_row("s1"), *hidden, *newest]
    parent = layout(runs, [], start=W0, end=W1).lanes[0]
    assert parent.hidden_children == 5 and parent.folds == (
        Fold(W0, T0 + minute(7), 4),
        Fold(T0 + minute(9), T0 + minute(9), 1),
    )


def test_no_branch_meets_another_line_on_its_way_down() -> None:
    """A branch leaves its parent's line when the child starts, and passes the rows between. A line
    in one of those that had started by then would be crossed."""
    starts = {"a1": 5, "a2": 30, "a3": 12, "a4": 30, "a5": 1}
    runs = [run_row("s1"), run_row("s2", at=3)]
    runs += [run_row(name, parent="s1", at=at) for name, at in starts.items()]
    runs += [run_row(f"b{at}", parent="a1", at=at) for at in (6, 20, 8)]
    runs += [run_row("c1", parent="b8", at=9), run_row("c2", parent="b8", at=40, ended=41)]
    result = layout(runs, [], start=W0, end=W1)
    lanes = {lane.run: lane for lane in result.lanes}
    assert len(result.links) == 10
    for link in result.links:
        between = result.lanes[lanes[link.parent].row + 1 : lanes[link.child].row]
        assert all(lane.start >= link.at for lane in between), link


def test_sessions_that_are_over_come_after_those_that_go_on() -> None:
    runs = [
        run_row("over", ended=10),
        run_row("last", at=1, ended=90),
        run_row("busy", at=2, ended=20),  # over, but for a subagent
        run_row("a1", parent="busy", at=3),
        run_row("open", at=4),
    ]
    result = layout(runs, [], start=W0, end=W1)
    assert [lane.run for lane in result.lanes] == ["busy", "a1", "open", "last", "over"]


def test_sleep_is_told_per_machine_and_once() -> None:
    def slept(machine: str, start: int, end: int) -> Sleep:
        return Sleep(machine, T0 + minute(start), T0 + minute(end))

    told = [
        slept("desk", 50, 60),
        slept("desk", -30, 10),  # since before the window
        slept("desk", 20, 40),
        slept("desk", 30, 45),  # the same sleep, told again
        slept("desk", -90, -80),
        slept("elsewhere", 20, 40),
    ]
    result = layout([run_row("s1")], [], sleeps=told, start=W0, end=W1)
    assert result.sleeps == (slept("desk", 0, 10), slept("desk", 20, 45), slept("desk", 50, 60))


def test_eleven_live_children_are_all_kept() -> None:
    runs = [run_row("s1")] + [run_row(f"a{i}", parent="s1", at=i) for i in range(11)]
    assert len(layout(runs, [], start=W0, end=W1).lanes) == 12


def test_clocks_far_off_are_clamped_and_never_fail() -> None:
    runs = [
        run_row("past", at=-10_000, ended=-9_000),
        run_row("future", at=10_000),
        run_row("spans", at=-60, ended=600),
        run_row("backwards", at=30, ended=10),
    ]
    changes = [change("spans", -30, "running"), change("spans", 500, "idle")]
    result = layout(runs, changes, start=W0, end=W1)
    assert {lane.run for lane in result.lanes} == {"spans", "backwards"}
    for lane in result.lanes:
        assert all(W0 <= s.start <= s.end <= W1 for s in lane.segments)
    spans, backwards = result.lanes
    assert (spans.start, spans.end) == (W0, W1)
    assert spans.segments == (Segment(W0, W1, "running", None, False),)
    assert backwards.start == backwards.end == T0 + minute(30)
    assert backwards.segments == ()


def test_a_working_child_is_drawn_below_its_long_idle_parent() -> None:
    old = [
        replace(run_row("s1", at=-600), state="idle"),
        run_row("a1", parent="s1", at=-600, ended=-500),
        run_row("quiet", parent="s1", at=-600),
        run_row("s2", at=-600),
    ]
    runs = [*old, run_row("b1", parent="a1", at=5)]
    result = layout(runs, [change("s1", -600, "idle")], start=W0, end=W1)
    assert [lane.run for lane in result.lanes] == ["s1", "a1", "b1"]
    assert [(link.parent, link.child) for link in result.links] == [("s1", "a1"), ("a1", "b1")]
    assert result.lanes[0].segments == (Segment(W0, W1, "idle", None, False),)
    assert (result.lanes[1].start, result.lanes[1].end, result.lanes[1].segments) == (W0, W0, ())


def test_a_parent_whose_clock_is_ahead_is_kept_inside_the_window() -> None:
    runs = [run_row("s1", at=10_000), run_row("a1", parent="s1", at=5)]
    result = layout(runs, [], start=W0, end=W1)
    assert [(lane.run, lane.start, lane.segments == ()) for lane in result.lanes] == [
        ("s1", W1, True),
        ("a1", T0 + minute(5), False),
    ]


def test_ancestors_are_kept_to_the_depth_limit() -> None:
    chain = [run_row(f"a{n}", parent=f"a{n + 1}", at=-600) for n in range(1, 30)]
    result = layout([run_row("a0", parent="a1"), *chain], [], start=W0, end=W1)
    assert {lane.run for lane in result.lanes} == {f"a{n}" for n in range(MAX_DEPTH + 1)}


def test_two_machines_are_separate_blocks() -> None:
    runs = [run_row("s1", machine="laptop"), run_row("s1", machine="desk")]
    changes = [change("s1", 0, "idle", machine="laptop")]
    result = layout(runs, changes, start=W0, end=W1)
    assert result.machines == ("desk", "laptop")
    assert [(lane.machine, lane.row) for lane in result.lanes] == [("desk", 0), ("laptop", 1)]
    assert [lane.segments[0].state for lane in result.lanes] == ["unknown", "idle"]


def test_to_json_is_plain_data() -> None:
    runs = [run_row("s1"), run_row("a1", parent="s1", at=5)]
    data = to_json(layout(runs, [], start=W0, end=W1), cursor=7)
    assert json.loads(json.dumps(data)) == data
    assert data["cursor"] == 7 and data["machines"] == ["desk"]
    assert data["start"] == "2026-11-20T10:00:00+00:00"
    assert data["lanes"][0]["end"] is None
    assert data["lanes"][0]["segments"][0]["end"] == "2026-11-20T12:00:00+00:00"
    assert data["links"] == [
        {"machine": "desk", "parent": "s1", "child": "a1", "at": "2026-11-20T10:05:00+00:00"}
    ]
