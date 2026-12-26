"""Antigravity CLI as a `vigil.harness.Harness`: observed only, from its transcripts, the link files
of its subagents, and the locks of its open sessions. The work is in the modules beside this one."""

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
from vigil.harness.antigravity import events, facts, files, presence, program

VERIFIED = VersionRange(*events.VERIFIED)


@dataclass(frozen=True, slots=True)
class Antigravity:
    """Antigravity CLI, whose home folder (`~/.gemini/antigravity-cli`) is `home`."""

    home: Path
    locks: Path = presence.LOCKS
    """Where the system lists the locks that are held."""
    id = ANTIGRAVITY
    verified = VERIFIED
    capabilities = Capabilities(
        history="yes",
        live="yes",
        waiting="unknown",
        subagents="yes",
        usage="yes",
        launch="no",
        answer="no",
        touches="none",
    )

    def detect(self) -> Installed | None:
        return program.installed()

    def launcher(self) -> Launcher | None:
        return None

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
        """It tells of no touches yet (`capabilities.touches`)."""
        return events.parse_source(source, offset, machine=machine, limit=limit)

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
        """The open sessions. Whether one works, waits, or is idle is not known (`unknown`). Nothing
        says since when either, so a state counts from the look that first saw it."""
        open_now = presence.held(self.home, self.locks)
        if open_now is None:
            return None
        now = datetime.now(UTC)
        runs = {}
        for session, pid in open_now.items():
            old = (previous or {}).get(session)
            since = old.at if old is not None and old.state == "unknown" else now
            version = old.version if old and old.pid == pid else program.version_of(pid)
            runs[session] = LiveRun(session, "unknown", None, since, version, pid)
        return runs
