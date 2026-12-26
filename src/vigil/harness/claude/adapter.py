"""Claude Code as a `vigil.harness.Harness`. The work is in the modules beside this one."""

import os
import shutil
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from vigil.fleet.events import Event
from vigil.harness import (
    CLAUDE_CODE,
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
from vigil.harness.claude import cli, events, live, transcript

VERIFIED = VersionRange(*events.VERIFIED)


@dataclass(frozen=True, slots=True)
class ClaudeCode:
    """Claude Code, whose home folder (`~/.claude`) is `home`."""

    home: Path
    id = CLAUDE_CODE
    verified = VERIFIED
    capabilities = Capabilities(
        history="yes",
        live="yes",
        waiting="yes",
        subagents="yes",
        usage="yes",
        launch="no",
        answer="no",
        touches="lines",
    )

    def detect(self) -> Installed | None:
        path = shutil.which("claude")
        version = None if path is None else cli.capabilities(path).version
        return None if path is None or version is None else Installed(Path(path), version)

    def launcher(self) -> Launcher | None:
        """None: sessions are resumed and started by `vigil.resume`."""
        return None

    def root(self) -> Path:
        return self.home / "projects"

    def folders(self) -> list[Path]:
        try:
            with os.scandir(self.root()) as entries:
                return sorted(Path(entry.path) for entry in entries if entry.is_dir())
        except FileNotFoundError:
            return []

    def transcript(self, folder: Path, session: str) -> Path:
        return folder / f"{session}.jsonl"

    def folder_of(self, source: Source) -> Path:
        return source.path.parent

    def transcripts(self) -> list[Path]:
        return sorted(self.root().glob("*/*.jsonl"))

    def is_transcript(self, path: Path) -> bool:
        return path.parent.parent == self.root()

    def is_source(self, path: str) -> bool:
        return path.endswith(".jsonl")

    def facts(self, path: Path, offset: int, prior: SessionFacts | None) -> ParseResult:
        return transcript.parse_transcript(path, start_offset=offset, prior=prior)

    def sources(self) -> list[Source]:
        return events.discover(self.home)

    def session_sources(
        self, folder: Path, session: str, *, skip: Collection[str] = ()
    ) -> list[Source]:
        return events.discover_session(self.home, folder, session, skip=skip)

    def source_of(self, path: Path, *, skip: Collection[str] = ()) -> Source | None:
        return events.source_of(self.home, path, skip=skip)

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
            source, offset, machine=machine, home=home, limit=limit, touches_since=touches_since
        )

    def read_mark(self, source: Source, offset: int) -> int:
        return records.read_mark(source.path, offset)

    def is_finished(self, source: Source) -> bool:
        return events.is_finished(source)

    def finish_event(self, source: Source, *, machine: str, at: datetime, offset: int) -> Event:
        return events.finish_event(source, machine=machine, at=at, offset=offset)

    def live(
        self, previous: Mapping[str, LiveRun] | None = None, *, skip_gone: bool = False
    ) -> dict[str, LiveRun] | None:
        return live.read_registry(self.home, previous=previous, skip_gone=skip_gone)
