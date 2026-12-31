"""The fleet event (`docs/design.md`, section 6): the type, the names, the attribute allow-list,
stable ids, and the wire format.

Events carry names, ids, counts, kinds, and times only, never content. The two sides hold to that
differently: a collector drops what `ATTRS` does not allow (`clean_attrs`), and a hub refuses the
whole event (`parse_event`)."""

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

SEMCONV = "genai-0.1.0"
"""The version of the name mapping these events use."""
STATES = ("running", "idle", "requires_action", "unknown")
SOURCES = frozenset({"registry", "transcript", "meta", "hook", "acp", "runner", "inferred"})
"""How a fact is known."""
EVENT_NAMES = frozenset(
    {
        "session.started",
        "session.state_changed",
        "session.ended",
        "agent.started",
        "agent.finished",
        "turn.finished",
        "usage.recorded",
        "tool.started",
        "tool.finished",
        "permission.requested",
        "permission.resolved",
        "context.compacted",
        "handoff.changed",
        "audit.recorded",
        "machine.resumed",
        "adapter.drift",
    }
)

type AttrValue = str | int | bool

SETTLED_HANDOFFS = ("taken", "discarded", "expired")
"""The states of a hand-off that say what became of the work, some time after its run ended. They
are no part of the run: such an event neither reopens it nor moves its times."""

_MAX_STRING = 200
"""The longest string `parse_event` takes in any field."""
_MAX_COUNT = 2**53
"""The largest integer every JSON reader holds exactly."""
_NAME = re.compile(r"[a-z]+(\.[a-z_]+)+")
_ID = re.compile(r"[0-9a-f]{32}")
_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@\[\]-]*(/[A-Za-z0-9_.:@\[\]-]+)?")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DIGITS = re.compile(r"[0-9]{1,16}")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}")
"""What a `harness_version` may be."""


REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Cn", "Co", "Cs", "Zl", "Zp"})
"""Unicode categories no string may have a character of: controls, format characters (among them
those that turn the reading direction, which could reorder the text around a label), characters
that are unassigned or private, lone surrogates (which SQLite and UTF-8 cannot hold), and the line
and paragraph separators."""

JOINERS = frozenset({"\u200c", "\u200d"})
"""The two format characters that are allowed all the same: Persian and Indic names are written with
them, and joined emoji. They change the shape of the letters beside them, never their order."""


def _is_printable(value: str) -> bool:
    """True when `value` has no character of a category in `REFUSED_CATEGORIES`, except the
    `JOINERS`. Letters of any script pass, those written from right to left too. A name with a
    refused character is not cleaned: a collector drops the attribute, and a hub drops the event."""
    return not any(
        unicodedata.category(char) in REFUSED_CATEGORIES and char not in JOINERS for char in value
    )


@dataclass(frozen=True, slots=True)
class Name:
    """A short free label, such as a project's name. It can never be a path."""

    max_len: int = 120

    def accepts(self, value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) <= self.max_len
            and _is_printable(value)
            and "/" not in value
            and "\\" not in value
            and value not in (".", "..")
        )


@dataclass(frozen=True, slots=True)
class Ident:
    """An id, or the name of a tool or agent: ASCII letters, digits, `_`, `.`, `:`, and `-`,
    starting with a letter or digit. No space or path fits."""

    max_len: int = 120

    def accepts(self, value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) <= self.max_len
            and _IDENT.fullmatch(value) is not None
        )


@dataclass(frozen=True, slots=True)
class Model:
    """A model's name, which may have a provider before one `/` or a suffix such as `[1m]`."""

    max_len: int = 120

    def accepts(self, value: object) -> bool:
        return (
            isinstance(value, str)
            and len(value) <= self.max_len
            and _MODEL.fullmatch(value) is not None
        )


@dataclass(frozen=True, slots=True)
class Count:
    """A whole number from 0 to 2**53."""

    def accepts(self, value: object) -> bool:
        # bool is a subclass of int, and is not a count.
        return type(value) is int and 0 <= value <= _MAX_COUNT


MAX_DRIFT_NAMES = 20
"""The most names one `adapter.drift` event holds, `other` among them."""


@dataclass(frozen=True, slots=True)
class Counts:
    """Counts by name, as `name=count` joined by `,`: at most `MAX_DRIFT_NAMES` names, each an
    identifier and there once. No attribute value is an object, hence the string."""

    def accepts(self, value: object) -> bool:
        if not isinstance(value, str) or len(value) > MAX_DRIFT_NAMES * 140:
            return False
        names: set[str] = set()
        for part in value.split(","):
            name, _, count = part.partition("=")
            if name in names or not Ident().accepts(name) or not _DIGITS.fullmatch(count):
                return False
            if int(count) > _MAX_COUNT:
                return False
            names.add(name)
        return len(names) <= MAX_DRIFT_NAMES


@dataclass(frozen=True, slots=True)
class Flag:
    """True or false."""

    def accepts(self, value: object) -> bool:
        return isinstance(value, bool)


@dataclass(frozen=True, slots=True)
class Choice:
    """One of a fixed set of strings."""

    values: frozenset[str]

    def accepts(self, value: object) -> bool:
        return isinstance(value, str) and value in self.values


@dataclass(frozen=True, slots=True)
class Digest:
    """A SHA-256, as 64 lowercase hexadecimal digits."""

    def accepts(self, value: object) -> bool:
        return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


type AttrKind = Name | Ident | Model | Count | Counts | Flag | Choice | Digest


def _choice(*values: str) -> Choice:
    return Choice(frozenset(values))


ATTRS: Mapping[str, AttrKind] = {
    "vigil.project": Name(),
    "vigil.session.origin": _choice("new", "resumed", "forked", "delegated"),
    "vigil.run.kind": _choice("main", "subagent", "workflow", "worker"),
    "vigil.state": _choice(*STATES),
    "vigil.waiting_on": _choice("permission", "question", "reply", "other"),
    "vigil.pending_background": Count(),
    "vigil.turn.asks": Flag(),
    "vigil.end.reason": Name(),
    "gen_ai.agent.name": Ident(),
    "gen_ai.request.model": Model(),
    "vigil.agent.depth": Count(),
    "error.type": Name(),
    "vigil.duration_ms": Count(),
    "gen_ai.response.model": Model(),
    "gen_ai.response.finish_reasons": Name(),
    "gen_ai.usage.input_tokens": Count(),
    "gen_ai.usage.output_tokens": Count(),
    "gen_ai.usage.cache_read.input_tokens": Count(),
    "gen_ai.usage.cache_write.input_tokens": Count(),
    "gen_ai.provider.name": Name(),
    "gen_ai.tool.name": Ident(),
    "gen_ai.tool.call.id": Ident(),
    "vigil.tool.kind": _choice("read", "edit", "execute", "search", "fetch", "agent", "other"),
    "vigil.tool.status": _choice("completed", "failed", "cancelled"),
    "vigil.permission.id": Ident(),
    "vigil.permission.outcome": Name(),
    "vigil.permission.decided_by": _choice("policy", "owner", "timeout"),
    "vigil.handoff.id": Ident(),
    "vigil.handoff.state": _choice(
        "offered",
        "running",
        "waiting",
        "finished",
        "failed",
        "cancelled",
        "timed_out",
        "taken",
        "discarded",
        "expired",
    ),
    "gen_ai.transfer.target.name": Ident(),
    "vigil.handoff.kind": Name(),
    "vigil.handoff.task_sha256": Digest(),
    "vigil.policy.hash": Ident(),
    "vigil.audit.action": Name(),
    "vigil.audit.actor": Name(),
    "vigil.audit.outcome": Name(),
    "vigil.audit.hash": Ident(),
    "vigil.suspended_ms": Count(),
    "vigil.drift.kind": _choice("unknown_record", "missing_field"),
    "vigil.drift.name": Name(),
    "vigil.drift.count": Count(),
    "vigil.drift.counts": Counts(),
    "vigil.audit.seq": Count(),
}
"""Every attribute an event may carry, and what its value may be."""


class EventError(ValueError):
    """A wire event that is refused. The message names the field, never what it held."""


@dataclass(frozen=True, slots=True)
class Event:
    """One fact about one agent run, as `docs/design.md` section 6 describes it."""

    id: str
    name: str
    observed_at: datetime
    """When it happened, on the machine's clock: aware, UTC."""
    machine: str
    harness: str
    harness_version: str | None
    session: str
    run: str
    parent_run: str | None
    source: str
    attrs: Mapping[str, AttrValue]


def event_id(machine: str, harness: str, source_key: str, record_key: str, name: str) -> str:
    """The same id for the same record of the same source, so a rescan adds nothing."""
    joined = "\x1f".join((machine, harness, source_key, record_key, name))
    return hashlib.sha256(joined.encode()).hexdigest()[:32]


def _allows(key: str, value: object) -> bool:
    kind = ATTRS.get(key)
    return kind is not None and kind.accepts(value)


def clean_attrs(attrs: Mapping[str, object]) -> dict[str, AttrValue]:
    """The attributes of `attrs` that may be sent: a listed key with a value of its kind."""
    return {
        key: value
        for key, value in attrs.items()
        if isinstance(value, str | int) and _allows(key, value)
    }


EVENTS_FORMAT = 1
"""The `format` of a batch of events: a machine sends this one, and a hub takes no other."""


def to_wire(event: Event) -> dict[str, Any]:
    """`event` as a JSON object. The machine is not in it: a hub takes that from the URL."""
    return {
        "id": event.id,
        "name": event.name,
        "t": event.observed_at.astimezone(UTC).isoformat(),
        "harness": event.harness,
        "harness_version": event.harness_version,
        "session": event.session,
        "run": event.run,
        "parent_run": event.parent_run,
        "source": event.source,
        "semconv": SEMCONV,
        "attrs": dict(event.attrs),
    }


def _field(data: Mapping[object, object], key: str) -> object:
    if key not in data:
        raise EventError(f"missing field: {key}")
    return data[key]


def _string(data: Mapping[object, object], key: str) -> str:
    value = _field(data, key)
    if not isinstance(value, str) or len(value) > _MAX_STRING or not _is_printable(value):
        raise EventError(f"bad field: {key}")
    return value


def _optional_string(data: Mapping[object, object], key: str) -> str | None:
    return None if _field(data, key) is None else _string(data, key)


def _ident(data: Mapping[object, object], key: str) -> str:
    value = _string(data, key)
    if not Ident().accepts(value):
        raise EventError(f"bad field: {key}")
    return value


def _optional_ident(data: Mapping[object, object], key: str) -> str | None:
    return None if _field(data, key) is None else _ident(data, key)


def _version(data: Mapping[object, object]) -> str | None:
    value = _optional_string(data, "harness_version")
    if value is not None and not VERSION.fullmatch(value):
        raise EventError("bad field: harness_version")
    return value


def _time(data: Mapping[object, object]) -> datetime:
    text = _string(data, "t")
    try:
        parsed = datetime.fromisoformat(text)
        # A time with no zone would be read as this machine's, so it is refused.
        if parsed.utcoffset() is not None:
            return parsed.astimezone(UTC)
    except ValueError, OverflowError:
        pass
    raise EventError("bad field: t")


def _attrs(data: Mapping[object, object]) -> dict[str, AttrValue]:
    value = _field(data, "attrs")
    if not isinstance(value, dict):
        raise EventError("bad field: attrs")
    cleaned = clean_attrs(value)
    if len(cleaned) != len(value):
        raise EventError("bad field: attrs")
    return cleaned


def parse_event(data: object, machine: str) -> Event:
    """The event in the wire object `data`, sent by `machine`. A name this version does not know
    is accepted when well formed, so a newer machine does not break an older hub; anything else
    that does not fit raises `EventError`."""
    if not isinstance(data, dict):
        raise EventError("not an object")
    event = Event(
        id=_string(data, "id"),
        name=_string(data, "name"),
        observed_at=_time(data),
        machine=machine,
        harness=_ident(data, "harness"),
        harness_version=_version(data),
        session=_ident(data, "session"),
        run=_ident(data, "run"),
        parent_run=_optional_ident(data, "parent_run"),
        source=_string(data, "source"),
        attrs=_attrs(data),
    )
    _string(data, "semconv")  # required; any version is taken
    if not _ID.fullmatch(event.id):
        raise EventError("bad field: id")
    if not _NAME.fullmatch(event.name):
        raise EventError("bad field: name")
    if event.source not in SOURCES:
        raise EventError("bad field: source")
    return event
