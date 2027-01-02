"""Where Antigravity CLI keeps its conversations, and which of them started which.

Seen with `agy` 1.6.4 under its home, `~/.gemini/antigravity-cli`:

- `brain/<conversation>/.system_generated/logs/transcript.jsonl`: the transcript.
- `brain/<conversation>/.system_generated/subagents/<child>.json`: one file for each subagent the
  conversation started. The folder names the parent and the file names the child, whose own
  conversation is beside its parent's. Its `state` said "alive" also after the child had ended, so
  it is not read. The file was there half a second or more before the child's transcript (3 of 3),
  so a child is not taken for a session at first.

A conversation that no such file names is a session. Files are only ever opened for reading, and
the databases beside them never: opening one in place, even to read, makes files next to it."""

import functools
import json
import os
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from vigil.harness import SignIn, Source
from vigil.harness.records import identifier, utf8

SIGN_IN = SignIn(
    program="agy",
    home=".gemini",
    files=(
        "antigravity-cli/antigravity-oauth-token-unified",
        "antigravity-cli/antigravity-oauth-token-unified-session",
    ),
    checked="1.6.4",
    # Versions 1.6.1 and 1.6.7 loaded the sign-in file only with both of these. The first is an
    # empty file. The second is the address of a session bus that is not there: without an address
    # `agy` passes the file over, and with this one it finds no keyring and reads the file.
    also=("antigravity-unified-session",),
    environment=(("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent/bus"),),
)

_GENERATED = ".system_generated"
_TRANSCRIPT = (_GENERATED, "logs", "transcript.jsonl")
_LINKS = (_GENERATED, "subagents")
_MAX_LINK_BYTES = 2**20
"""The most a subagent's link file may hold; a real one is well under this."""


@dataclass(frozen=True, slots=True)
class _Place:
    """Where a conversation is among the others."""

    session: str
    parent: str | None
    depth: int


def brain(home: Path) -> Path:
    """The folder of the conversations."""
    return home / "brain"


def transcript(folder: Path, conversation: str) -> Path:
    """The transcript of `conversation`, in `folder`, which is `brain(home)`."""
    return folder.joinpath(conversation, *_TRANSCRIPT)


def conversation_of(home: Path, path: Path) -> str | None:
    """The conversation whose transcript is at `path`, by the path alone; None when it is none."""
    try:
        conversation, *rest = path.relative_to(brain(home)).parts
    except ValueError:
        return None
    return identifier(conversation) if tuple(rest) == _TRANSCRIPT else None


def _conversations(folder: Path) -> list[str]:
    """Every conversation in `folder`, sorted: none when it cannot be listed."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    return [name for name in names if identifier(name) is not None]


def link(folder: Path, parent: str, child: str) -> Path:
    """The link file of `child`, a subagent that `parent` started."""
    return folder.joinpath(parent, *_LINKS, f"{child}.json")


def children(folder: Path, conversation: str) -> list[str]:
    """The subagents that `conversation` started, sorted. It lists one folder."""
    try:
        names = sorted(os.listdir(folder.joinpath(conversation, *_LINKS)))
    except OSError:
        return []
    found = (identifier(name.removesuffix(".json")) for name in names if name.endswith(".json"))
    return [child for child in found if child is not None and child != conversation]


def _type_name(folder: Path, parent: str, child: str) -> str | None:
    """The type of the subagent `child`, or None when its link file does not say."""
    try:
        with link(folder, parent, child).open("rb") as handle:
            content = handle.read(_MAX_LINK_BYTES + 1)
        data = json.loads(content) if len(content) <= _MAX_LINK_BYTES else None
    except OSError, ValueError, RecursionError:
        return None
    descriptor = data.get("subagentDescriptor") if isinstance(data, dict) else None
    name = descriptor.get("typeName") if isinstance(descriptor, dict) else None
    return name if isinstance(name, str) else None


def _source(home: Path, conversation: str, place: _Place) -> Source | None:
    """The source of `conversation`; None when it has no transcript yet."""
    path = transcript(brain(home), conversation)
    if not path.is_file():
        return None
    label = None
    if place.parent is not None:
        label = _type_name(brain(home), place.parent, conversation)
    return Source(
        key=utf8(path.relative_to(home).as_posix()),
        path=path,
        session=place.session,
        run=conversation,
        parent_run=place.parent,
        kind="main" if place.parent is None else "subagent",
        label=label,
        model=None,
        depth=place.depth,
        finished=False,  # no file says so
    )


def _tree(
    session: str, children_of: Callable[[str], Iterable[str]]
) -> Iterator[tuple[str, _Place]]:
    """`session` and every subagent under it, at any depth."""
    seen = {session}
    left = [(session, _Place(session, None, 0))]
    while left:
        conversation, place = left.pop()
        yield conversation, place
        for child in children_of(conversation):
            if child not in seen:
                seen.add(child)
                left.append((child, _Place(session, conversation, place.depth + 1)))


def family(home: Path, session: str) -> list[str]:
    """`session` and every subagent under it."""
    return [one for one, _ in _tree(session, functools.partial(children, brain(home)))]


def _by_key(sources: Iterator[Source | None]) -> list[Source]:
    return sorted((source for source in sources if source is not None), key=lambda s: s.key)


def _families(folder: Path) -> tuple[list[str], dict[str, list[str]]]:
    """The sessions in `folder`, sorted, and the subagents that each conversation started."""
    started = {parent: children(folder, parent) for parent in _conversations(folder)}
    agents = {child for found in started.values() for child in found}
    return [conversation for conversation in started if conversation not in agents], started


def discover(home: Path) -> list[Source]:
    """Every source under `home`, sorted by key."""
    sessions, started = _families(brain(home))
    return _by_key(
        _source(home, conversation, place)
        for session in sessions
        for conversation, place in _tree(session, lambda parent: started.get(parent, []))
    )


def discover_session(home: Path, session: str, *, skip: Collection[str] = ()) -> list[Source]:
    """The sources of one session: its own transcript and those of its subagents. An agent whose
    key (`Source.key`) is in `skip` is left out, and its files are not looked at; those it started
    itself are not."""
    if identifier(session) is None:
        return []
    folder = brain(home)
    return _by_key(
        _source(home, conversation, place)
        for conversation, place in _tree(session, functools.partial(children, folder))
        if place.parent is None
        or utf8(transcript(folder, conversation).relative_to(home).as_posix()) not in skip
    )


def parent_of(home: Path, conversation: str) -> str | None:
    """The conversation that started `conversation`; None for a session. Only the parent's folder
    says it, so this looks for one file in the folder of every conversation."""
    folder = brain(home)
    for parent in _conversations(folder):
        if parent != conversation and link(folder, parent, conversation).is_file():
            return parent
    return None


def source_of(home: Path, path: Path, *, skip: Collection[str] = ()) -> Source | None:
    """The source that the file `path` is, as `discover` lists it, or None when it is none, or
    belongs to one of the sessions in `skip`."""
    conversation = conversation_of(home, path)
    if conversation is None or conversation in skip:
        return None
    above: list[str] = []
    while (parent := parent_of(home, above[-1] if above else conversation)) is not None:
        if parent == conversation or parent in above:
            return None  # a circle, which `discover` finds no session for either
        above.append(parent)
    session = above[-1] if above else conversation
    if session in skip:
        return None
    return _source(home, conversation, _Place(session, above[0] if above else None, len(above)))


def transcripts(home: Path) -> list[Path]:
    """The transcript of every session, sorted: a subagent's is none."""
    folder = brain(home)
    paths = (transcript(folder, session) for session in _families(folder)[0])
    return [path for path in paths if path.is_file()]
