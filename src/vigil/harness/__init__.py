"""What vigil needs of an agent harness, such as Claude Code: `Harness`, and the records it returns.

One package under this one knows each harness's files and command line, and `vigil.harness.adapters`
is where the rest of vigil gets them. An adapter reads and never writes. Decision: ADR 0004."""

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol, get_args

from vigil.fleet.events import Event

CLAUDE_CODE = "claude-code"
"""The `Harness.id` of Claude Code, the only harness that vigil can resume, start, and review."""
ANTIGRAVITY = "antigravity"
"""The `Harness.id` of Antigravity CLI. vigil observes the sessions its owner runs, and starts it as
a contained worker (`vigil delegate`)."""

type Support = Literal["yes", "no", "unknown"]
"""Whether an adapter can tell or do something. `unknown`: it cannot tell, so a page must not say
that nothing is there."""


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What an adapter can observe and control, for a page to say what it cannot show."""

    history: Support
    """It reads what past sessions did."""
    live: Support
    """It tells which sessions are running."""
    waiting: Support
    """It tells that a running session waits for a person, and for what."""
    subagents: Support
    usage: Support
    """It reads the tokens used."""
    launch: Support
    """It has a `Launcher`."""
    answer: Support
    """It can answer a permission request, of a worker that vigil started."""
    touches: Literal["lines", "paths", "none"]
    """What it tells of the files a tool call used (`Touch`): the files with their lines where they
    are known, the files only, or nothing."""


_RELEASE = re.compile(r"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})")


def _release(version: str) -> tuple[int, ...] | None:
    match = _RELEASE.fullmatch(version)
    return None if match is None else tuple(int(part) for part in match.groups())


@dataclass(frozen=True, slots=True)
class VersionRange:
    """The oldest and newest versions of a harness that an adapter's fixtures cover, as `x.y.z`.
    The adapter runs on any version; outside this range vigil says so."""

    oldest: str
    newest: str

    def holds(self, version: str) -> bool:
        """Whether `version` is in the range. One that is not `x.y.z` never is."""
        release, oldest, newest = (_release(v) for v in (version, self.oldest, self.newest))
        assert oldest is not None and newest is not None
        return release is not None and oldest <= release <= newest


@dataclass(frozen=True, slots=True)
class Installed:
    """The harness's own program on this machine."""

    path: Path
    version: str


@dataclass(frozen=True, slots=True)
class SignIn:
    """What a harness needs to be signed in, for a worker's sandbox, which gets these files and
    nothing else of the harness's home. Decision: ADR 0017."""

    program: str
    """The name of the harness's program on `PATH`."""
    home: str
    """The harness's home, relative to the user's home folder."""
    files: tuple[str, ...]
    """The files that hold the sign-in, relative to `home`. vigil never reads them."""
    checked: str
    """The version of the harness that worked with these files and no others. No harness documents
    their names, so they can change with any version."""
    also: tuple[str, ...] = ()
    """Files beside them, relative to `home`, that the harness looks for and that hold no sign-in:
    with these alone it is not signed in."""
    environment: tuple[tuple[str, str], ...] = ()
    """What the harness must find in its environment to read `files`. Never a secret."""


# Sessions, for the index.

FeatureKind = Literal[
    "tool", "slash_command", "skill", "subagent", "mcp_server", "mcp_tool", "plan_mode", "model"
]


@dataclass
class SessionFacts:
    """What the index holds of a session, from its transcript."""

    session_id: str
    cwd: str | None = None
    git_branch: str | None = None
    version: str | None = None
    title: str | None = None
    first_prompt: str | None = None
    last_user: str | None = None
    last_assistant: str | None = None
    started_at: datetime | None = None
    last_activity_at: datetime | None = None
    message_count: int = 0
    models: set[str] = field(default_factory=set)
    features: Counter[tuple[FeatureKind, str]] = field(default_factory=Counter)
    previous_session_id: str | None = None
    remote_url: str | None = None
    remote_url_at: datetime | None = None
    remote_urls: list[str] = field(default_factory=list)


@dataclass
class ParseResult:
    facts: SessionFacts
    end_offset: int  # byte offset just past the last complete line


# Events, for the fleet.


@dataclass(frozen=True, slots=True)
class Source:
    """One file that holds a run, and what is known of the run without reading it."""

    key: str  # path relative to the harness home: what is read, and changes when the file moves
    path: Path
    session: str
    run: str  # the session id for a main transcript, else the agent id
    parent_run: str | None
    kind: str  # "main", "subagent", or "workflow"
    label: str | None  # the agent's type, for a subagent
    model: str | None
    depth: int
    finished: bool  # whether a subagent is marked finished

    @property
    def id_key(self) -> str:
        """What the ids of this source's own events are made from, wherever the file is."""
        if self.kind == "main":
            return f"main/{self.session}"
        return f"agent/{self.session}/{self.run}"


TouchOp = Literal["read", "search", "edit", "create", "delete"]


@dataclass(frozen=True, slots=True)
class Touch:
    """One use of a file by one tool call (ADR 0018). It is not an event: it holds a path, and
    leaves the machine only for the map of a repository in `[hub] maps` (ADR 0019). It never holds a
    line's text, a search pattern, or a command. Making one that makes no sense raises `ValueError`,
    whose text holds no path."""

    ts: datetime
    """When the call was made."""
    harness: str
    session: str
    run: str
    call_id: str
    """As in the call's `tool.started` event."""
    path: str
    """Absolute."""
    op: TouchOp
    first_line: int | None
    last_line: int | None
    """Counted from 1, and both None when the lines are not known."""
    ok: bool | None
    """Whether the call succeeded; None while it runs."""

    def __post_init__(self) -> None:
        if not self.path.startswith("/") or "\0" in self.path:
            raise ValueError("a touch needs an absolute path")
        try:
            self.path.encode()
        except UnicodeEncodeError:
            raise ValueError("a touch needs a path that can be written as UTF-8") from None
        if self.op not in get_args(TouchOp):
            raise ValueError("a touch has no such operation")
        if self.first_line is None or self.last_line is None:
            if self.first_line is not self.last_line:
                raise ValueError("a touch has a first and a last line, or neither")
        elif not 1 <= self.first_line <= self.last_line:
            raise ValueError("a touch's lines are counted from 1, the first before the last")


@dataclass(frozen=True, slots=True)
class Parsed:
    """What one read of a source found."""

    events: list[Event]
    offset: int
    """Where the next read starts: the end of the last complete line."""
    drift: Counter[str]
    """What this version of the adapter did not understand, by name only: `unknown_record:<type>`,
    `missing_field:<record>.<field>`, `bad_line`, or `bad_id`."""
    versioned: Counter[tuple[str | None, str]] = field(default_factory=Counter)
    """The same counts by the harness version that wrote the record, and name."""
    more: bool = False
    """Whether the read stopped at its limit, before the last complete line."""
    mark: int = 0
    """When `more`, the `Harness.read_mark` of the file up to `offset`."""
    touches: list[Touch] = field(default_factory=list)
    """The files the calls used, when asked for: for a call that ended, what it is known to have
    used, and for one that runs, what it says it will. They are not events."""


@dataclass(frozen=True, slots=True)
class LiveRun:
    """One running session, as the harness last said."""

    session: str
    state: str  # one of STATES
    waiting_on: str | None
    at: datetime  # when the harness says it changed, or the file's modification time
    version: str | None
    pid: int = 0
    gone_at: datetime | None = field(default=None, compare=False)
    """When it was first missing from what is running; None while it is there, and when no pass saw
    it leave."""
    background: int = 0
    """How much still runs in the background of a session that is idle: at least 1 when something
    does, whatever the harness says of how much."""


@dataclass(frozen=True, slots=True)
class Asked:
    """What a worker asks permission for, when its shape is a known one. It holds the worker's own
    words, so nothing of it goes into an event or the audit log."""

    kind: Literal["command", "mcp", "read", "edit"]
    shown: tuple[tuple[str, str], ...]
    """Everything the request holds, for the owner to read: names and texts."""
    command: str | None = None
    """The whole command line, of a `command`."""
    paths: tuple[str, ...] = ()
    """Every path that a `read` or an `edit` names, as the worker wrote them."""


class Launcher(Protocol):
    """What `vigil delegate` needs to run a harness as a worker over the Agent Client Protocol. Only
    `vigil delegate run` asks for one, and a hub never loads an adapter's."""

    @property
    def args(self) -> Sequence[str]:
        """The arguments that make the harness's program speak the protocol."""

    def asked(self, call: Mapping[str, object]) -> Asked | None:
        """The request in the `toolCall` of `session/request_permission`, or None when it is not
        fully understood: then it is refused."""


class Harness(Protocol):
    """One harness on this machine, with its home folder. Nothing here writes under it."""

    @property
    def id(self) -> str: ...
    @property
    def capabilities(self) -> Capabilities: ...
    @property
    def verified(self) -> VersionRange: ...

    def detect(self) -> Installed | None:
        """The installed program, or None when there is none that answers."""

    def launcher(self) -> Launcher | None:
        """What starts it as a worker. None: vigil only observes this harness."""

    # Where a session's transcript is.

    def root(self) -> Path:
        """The folder to watch: every transcript is under it. It may not exist yet."""

    def folders(self) -> list[Path]:
        """The folders that may hold a session's transcript, sorted: none before the first session.
        Raises `OSError` when they cannot be listed."""

    def transcript(self, folder: Path, session: str) -> Path:
        """Where the transcript of `session` is if it is in `folder`, one of `folders()`."""

    def folder_of(self, source: Source) -> Path:
        """The one of `folders()` that holds the main transcript `source`."""

    # For the index.

    def transcripts(self) -> list[Path]:
        """Every session's transcript, sorted."""

    def is_transcript(self, path: Path) -> bool:
        """Whether `path`, under `root()`, is where a session's transcript is. The file is not
        opened."""

    def is_source(self, path: str) -> bool:
        """Whether a change to `path`, under `root()`, may be one to a transcript or an agent's
        file. It is not looked at."""

    def facts(self, path: Path, offset: int, prior: SessionFacts | None) -> ParseResult:
        """The facts in the complete lines of the transcript `path` from byte `offset`, merged into
        a copy of `prior`. Raises `OSError`."""

    # For the fleet.

    def sources(self) -> list[Source]:
        """Every source, sorted by key."""

    def session_sources(
        self, folder: Path, session: str, *, skip: Collection[str] = ()
    ) -> list[Source]:
        """The sources of one session whose transcript is in `folder`, less the agents whose key is
        in `skip`, whose files are not looked at."""

    def source_of(self, path: Path, *, skip: Collection[str] = ()) -> Source | None:
        """The source that the file `path` is, or None when it is none, or is of a session in
        `skip`. It lists no more than it takes to tell what started the run."""

    def parse(
        self,
        source: Source,
        offset: int,
        *,
        machine: str,
        home: str | None = None,
        limit: int | None = None,
        touches_since: datetime | None = None,
    ) -> Parsed:
        """The events in the complete lines of `source` from byte `offset`, at most about `limit`
        bytes of them. The same lines always give the same event ids. `home` is the owner's home
        folder, when known. With `touches_since`, also the touches of the calls made since then.
        Raises `OSError`."""

    def read_mark(self, source: Source, offset: int) -> int:
        """A checksum of what ends at byte `offset`, which tells whether a file read up to there was
        replaced since."""

    def is_finished(self, source: Source) -> bool:
        """Whether an agent's run is marked finished now."""

    def finish_event(self, source: Source, *, machine: str, at: datetime, offset: int) -> Event:
        """The end of an agent's run that is marked finished, read up to `offset`."""

    def live(
        self, previous: Mapping[str, LiveRun] | None = None, *, skip_gone: bool = False
    ) -> dict[str, LiveRun] | None:
        """The running sessions by session id; None when that could not be told. A session whose
        state cannot be read now keeps the one in `previous`. With `skip_gone`, less is read, for
        the same result."""
