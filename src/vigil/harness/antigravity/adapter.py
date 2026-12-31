"""Antigravity CLI as a `vigil.harness.Harness`. The sessions its owner runs are only observed: from
their transcripts, the link files of their subagents, the locks of the open ones, and, when allowed,
one flag of the summaries. As a worker it is started by `vigil delegate` alone. The work is in the
modules beside this one."""

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from vigil.fleet.events import Event
from vigil.harness import (
    ANTIGRAVITY,
    Capabilities,
    Installed,
    Launcher,
    LiveRun,
    Parsed,
    ParseResult,
    SessionFacts,
    Source,
    VersionRange,
    records,
)
from vigil.harness.antigravity import events, facts, files, presence, program, summaries
from vigil.harness.antigravity.summaries import Summaries

VERIFIED = VersionRange(*events.VERIFIED)
CLOCK_SLACK = 2.0
"""How far (s) the clock of a file's time may be behind the one of a process's start."""


@dataclass(frozen=True, slots=True)
class Antigravity:
    """Antigravity CLI, whose home folder (`~/.gemini/antigravity-cli`) is `home`."""

    home: Path
    locks: Path = presence.LOCKS
    """Where the system lists the locks that are held."""
    flags: Summaries | None = None
    """What says that a session waits. None unless the owner allowed it to be read."""
    id = ANTIGRAVITY
    verified = VERIFIED

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(
            history="yes",
            live="yes",
            waiting="unknown" if self.flags is None else "yes",
            subagents="yes",
            usage="yes",
            launch="yes",
            answer="yes",
            touches="paths",
        )

    def detect(self) -> Installed | None:
        return program.installed()

    def launcher(self) -> Launcher | None:
        # Here, because a hub loads this module and must not load that one.
        from vigil.harness.antigravity.launch import AntigravityLauncher

        return AntigravityLauncher()

    def root(self) -> Path:
        return files.brain(self.home)

    def folders(self) -> list[Path]:
        """One: every conversation is in it."""
        try:
            with os.scandir(self.root()):
                return [self.root()]
        except FileNotFoundError:
            return []

    def transcript(self, folder: Path, session: str) -> Path:
        return files.transcript(folder, session)

    def folder_of(self, source: Source) -> Path:
        return self.root()

    def transcripts(self) -> list[Path]:
        return files.transcripts(self.home)

    def is_transcript(self, path: Path) -> bool:
        conversation = files.conversation_of(self.home, path)
        return conversation is not None and files.parent_of(self.home, conversation) is None

    def is_source(self, path: str) -> bool:
        return files.conversation_of(self.home, Path(path)) is not None

    def facts(self, path: Path, offset: int, prior: SessionFacts | None) -> ParseResult:
        session = files.conversation_of(self.home, path)
        if session is None:
            raise ValueError("not a transcript of this harness")
        return facts.read_facts(path, session, offset, prior)

    def sources(self) -> list[Source]:
        return files.discover(self.home)

    def session_sources(
        self, folder: Path, session: str, *, skip: Collection[str] = ()
    ) -> list[Source]:
        return files.discover_session(self.home, session, skip=skip)

    def source_of(self, path: Path, *, skip: Collection[str] = ()) -> Source | None:
        return files.source_of(self.home, path, skip=skip)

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
        return events.parse_source(
            source, offset, machine=machine, limit=limit, touches_since=touches_since
        )

    def read_mark(self, source: Source, offset: int) -> int:
        return records.read_mark(source.path, offset)

    def is_finished(self, source: Source) -> bool:
        """Never: no file says that a subagent is done. Its run ends with its session."""
        return False

    def finish_event(self, source: Source, *, machine: str, at: datetime, offset: int) -> Event:
        raise NotImplementedError("Antigravity marks no agent finished")

    def live(
        self, previous: Mapping[str, LiveRun] | None = None, *, skip_gone: bool = False
    ) -> dict[str, LiveRun] | None:
        """The open sessions. Whether one works or is idle is not known (`unknown`), and that one
        waits for a person only with `flags`; what it waits for is not known then. Nothing says
        since when either, so a state counts from the look that first saw it."""
        open_now = presence.held(self.home, self.locks)
        if open_now is None:
            return None
        waiting = self._waiting(open_now)
        now = datetime.now(UTC)
        runs = {}
        for session, pid in open_now.items():
            old = (previous or {}).get(session)
            state = "requires_action" if session in waiting else "unknown"
            since = old.at if old is not None and old.state == state else now
            version = old.version if old and old.pid == pid else program.version_of(pid)
            runs[session] = LiveRun(session, state, None, since, version, pid)
        return runs

    def _waiting(self, open_now: Mapping[str, int]) -> set[str]:
        """Those of the open sessions that wait for a person, themselves or in a subagent.

        A process that was killed while it waited leaves the flag set, and the session can be opened
        again since. So the flag counts only when the conversation was written to after the process
        that has it open now had started: a call is in the transcript before it is asked about."""
        if self.flags is None or not open_now:
            return set()
        flagged = self.flags.waiting()
        if not flagged:
            return set()
        return {
            session
            for session, pid in open_now.items()
            if (since := summaries.started(pid)) is not None
            and any(
                self._written(one) >= since - CLOCK_SLACK
                for one in files.family(self.home, session)
                if one in flagged
            )
        }

    def _written(self, conversation: str) -> float:
        """When the transcript of `conversation` was last written; 0 when there is none."""
        try:
            return files.transcript(self.root(), conversation).stat().st_mtime
        except OSError:
            return 0.0
