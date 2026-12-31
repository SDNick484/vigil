"""The fleet event type, its attribute allow-list and its wire format (`vigil.fleet.events`)."""

import unicodedata
from datetime import timedelta, timezone
from typing import Any

import pytest

from tests.conftest import T0, make_event
from vigil.fleet.events import (
    ATTRS,
    EVENT_NAMES,
    SEMCONV,
    Choice,
    Count,
    Digest,
    EventError,
    Flag,
    Ident,
    Model,
    Name,
    clean_attrs,
    event_id,
    parse_event,
    to_wire,
)


def test_event_id_is_stable_and_depends_on_every_part() -> None:
    parts = ["desk", "claude-code", "f1", "r1", "tool.started"]
    a = event_id(*parts)
    assert a == event_id(*parts)
    assert len(a) == 32 and int(a, 16) >= 0
    for index in range(len(parts)):
        changed = [*parts]
        changed[index] += "x"
        assert event_id(*changed) != a


def test_the_names_and_attribute_keys_of_the_design() -> None:
    assert len(EVENT_NAMES) == 16
    assert {"session.started", "usage.recorded", "adapter.drift"} <= EVENT_NAMES
    assert len(ATTRS) == 43
    assert ATTRS["vigil.run.kind"] == Choice(frozenset({"main", "subagent", "workflow", "worker"}))
    assert ATTRS["vigil.pending_background"] == Count()
    assert ATTRS["vigil.project"] == Name()
    idents = {key for key, kind in ATTRS.items() if kind == Ident()}
    assert idents == {
        "gen_ai.tool.name",
        "gen_ai.tool.call.id",
        "gen_ai.agent.name",
        "gen_ai.transfer.target.name",
        "vigil.permission.id",
        "vigil.handoff.id",
        "vigil.policy.hash",
        "vigil.audit.hash",
    }
    models = {key for key, kind in ATTRS.items() if kind == Model()}
    assert models == {"gen_ai.request.model", "gen_ai.response.model"}


REFUSED_CHARACTERS = [
    ("Cc", "\x07"),
    ("Cf", "\u202e"),
    # The neighbours of the two joiners, which are allowed.
    ("Cf", "\u200b"),
    ("Cf", "\u200e"),
    ("Cf", "\u200f"),
    ("Cf", "\u2066"),
    ("Cf", "\ufeff"),
    ("Cn", "\u0378"),
    ("Co", "\ue000"),
    ("Cs", "\ud800"),
    ("Zl", "\u2028"),
    ("Zp", "\u2029"),
]


@pytest.mark.parametrize(("category", "char"), REFUSED_CHARACTERS)
def test_a_name_with_an_invisible_character_is_dropped_and_refused(
    category: str, char: str
) -> None:
    assert unicodedata.category(char) == category
    attrs = {"vigil.project": f"tools{char}x", "vigil.run.kind": "main"}
    assert clean_attrs(attrs) == {"vigil.run.kind": "main"}
    sent = to_wire(make_event(name="session.started")) | {"attrs": attrs}
    with pytest.raises(EventError, match="bad field: attrs"):
        parse_event(sent, "desk")


@pytest.mark.parametrize(
    "name",
    [
        "caf\u00e9",
        "\u05db\u05dc\u05d9\u05dd",
        "\u0623\u062f\u0648\u0627\u062a 2",
        "\u5de5\u5177",
        "a \U0001f527",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # a non-joiner, as Persian writes it
        "\u0915\u094d\u200d\u0937",  # a joiner, as Hindi does
        "\U0001f468\u200d\U0001f4bb",  # a joined emoji
    ],
)
def test_a_name_in_any_script_passes(name: str) -> None:
    attrs = {"vigil.project": name}
    assert clean_attrs(attrs) == attrs
    sent = to_wire(make_event(name="session.started", attrs=attrs))
    assert parse_event(sent, "desk").attrs == attrs


def test_clean_attrs_keeps_only_listed_keys_with_valid_values() -> None:
    kept = clean_attrs(
        {
            "gen_ai.tool.name": "Bash",
            "vigil.tool.kind": "execute",
            "gen_ai.usage.input_tokens": 12,
            "command": "rm -rf /",  # not a listed key
            "vigil.state": "sleeping",  # not a listed choice
            "gen_ai.agent.name": "x" * 121,  # too long
            "gen_ai.request.model": "a\nb",  # control character
        }
    )
    assert kept == {
        "gen_ai.tool.name": "Bash",
        "vigil.tool.kind": "execute",
        "gen_ai.usage.input_tokens": 12,
    }


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        (Name(), ["", "x" * 120], ["x" * 121, "a\tb", "a\x7fb", "\ud800", 1, None, ["a"]]),
        (Name(), ["my app", "...", "a.b"], ["a/b", "a\\b", "/", ".", ".."]),
        (
            Ident(),
            ["Bash", "toolu_01Ab", "mcp__0a1b2c3d", "plugin:agent", "7", "a.b-c", "x" * 120],
            ["", "x" * 121, "a b", "a/b", "a\\b", "-a", ".a", "_a", "a\n", "é", 1, None],
        ),
        (
            Model(),
            ["haiku", "claude-opus-5-5[1m]", "vendor/model", "model@20260101", "a.b:0"],
            ["", "x" * 121, "/models/home/user", "a/b/c", "a/", "/a", "a b", "a\\b", "[1m]", 1],
        ),
        (Count(), [0, 2**53], [-1, 2**53 + 1, True, 1.0, "1"]),
        (Flag(), [True, False], [0, 1, "true"]),
        (Digest(), ["0a" * 32], ["0A" * 32, "0a" * 31, "0a" * 32 + "\n", "g" * 64, 1]),
        (Choice(frozenset({"a"})), ["a"], ["b", 1, ["a"]]),
    ],
)
def test_attribute_kinds(
    kind: Name | Ident | Model | Count | Flag | Choice | Digest, good: list[Any], bad: list[Any]
) -> None:
    assert all(kind.accepts(value) for value in good)
    assert not any(kind.accepts(value) for value in bad)


def test_wire_round_trip() -> None:
    event = make_event(attrs={"gen_ai.tool.name": "Read", "vigil.tool.kind": "read"})
    assert parse_event(to_wire(event), event.machine) == event


def test_the_wire_form() -> None:
    event = make_event(run="a1", parent_run="s1")
    assert to_wire(event) == {
        "id": event.id,
        "name": "tool.started",
        "t": "2026-11-20T10:00:00+00:00",
        "harness": "claude-code",
        "harness_version": "2.1.312",
        "session": "s1",
        "run": "a1",
        "parent_run": "s1",
        "source": "transcript",
        "semconv": SEMCONV,
        "attrs": {},
    }


def test_time_is_sent_and_read_as_utc() -> None:
    local = T0.astimezone(timezone(timedelta(hours=-8)))
    assert to_wire(make_event(at=local))["t"] == "2026-11-20T10:00:00+00:00"
    data = {**to_wire(make_event()), "t": "2026-11-20T02:00:00-08:00"}
    assert parse_event(data, "desk").observed_at.isoformat() == "2026-11-20T10:00:00+00:00"


def test_parse_event_takes_the_machine_from_the_caller() -> None:
    data = {**to_wire(make_event()), "machine": "other"}
    assert parse_event(data, "laptop").machine == "laptop"


@pytest.mark.parametrize(
    "change",
    [
        {"attrs": {"command": "ls"}},
        {"attrs": {"gen_ai.tool.name": "x" * 121}},
        {"attrs": {"gen_ai.tool.name": "a\x00b"}},
        {"attrs": ["gen_ai.tool.name"]},
        {"source": "guess"},
        {"name": "Tool Started"},
        {"name": "tool.started\n"},
        {"name": "tool"},
        {"id": "short"},
        {"id": "g" * 32},
        {"t": "yesterday"},
        {"t": "2026-11-20T10:00:00"},  # no zone
        {"t": "0001-01-01T00:00:00+01:00"},  # before year 1 in UTC
        {"t": 1},
        {"session": "x" * 201},
        {"run": None},
        {"harness": 1},
        {"harness_version": "x" * 201},
        {"harness_version": "x" * 41},
        {"harness_version": "/home/user/secret text"},
        {"harness_version": "2.1 beta"},
        {"harness_version": ""},
        {"harness": ""},
        {"harness": "a b"},
        {"session": ""},
        {"session": "/home/user/secret"},
        {"run": ""},
        {"run": "../x"},
        {"run": "x" * 121},
        {"parent_run": ""},
        {"parent_run": "/home/user/secret prompt text"},
        {"attrs": {"gen_ai.tool.name": "rm -rf /home/user"}},
        {"attrs": {"gen_ai.tool.call.id": "/home/user/secret"}},
        {"attrs": {"gen_ai.agent.name": "/home/user/secret"}},
        {"attrs": {"gen_ai.request.model": "/models/home/user"}},
        {"attrs": {"vigil.project": "C:\\Users\\person\\app"}},
        {"parent_run": "a\ud800b"},
        {"semconv": None},
    ],
)
def test_parse_event_refuses(change: dict[str, Any]) -> None:
    with pytest.raises(EventError):
        parse_event({**to_wire(make_event()), **change}, "desk")


@pytest.mark.parametrize("key", sorted(to_wire(make_event())))
def test_parse_event_refuses_a_missing_field(key: str) -> None:
    data = to_wire(make_event())
    del data[key]
    with pytest.raises(EventError):
        parse_event(data, "desk")


@pytest.mark.parametrize("data", [None, [], "event", 1])
def test_parse_event_refuses_what_is_not_an_object(data: object) -> None:
    with pytest.raises(EventError):
        parse_event(data, "desk")


def test_parse_event_errors_do_not_repeat_the_value() -> None:
    data = {**to_wire(make_event()), "attrs": {"secret words": "more secret words"}}
    with pytest.raises(EventError) as raised:
        parse_event(data, "desk")
    assert "secret" not in str(raised.value)


def test_parse_event_accepts_null_harness_version_and_parent_run() -> None:
    data = {**to_wire(make_event()), "harness_version": None, "parent_run": None}
    assert parse_event(data, "desk").harness_version is None


def test_parse_event_accepts_an_unknown_well_formed_name() -> None:
    data = {**to_wire(make_event()), "name": "future.thing"}
    assert parse_event(data, "desk").name == "future.thing"
