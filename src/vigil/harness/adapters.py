"""The adapters vigil has. The rest of vigil gets a `Harness` here and names no adapter's module."""

from pathlib import Path

from vigil.config import Config
from vigil.harness import ANTIGRAVITY, CLAUDE_CODE, Harness, Launcher, SignIn, VersionRange
from vigil.harness.antigravity import adapter as antigravity_cli
from vigil.harness.antigravity import files as antigravity_files
from vigil.harness.antigravity.summaries import Summaries
from vigil.harness.claude.adapter import VERIFIED, ClaudeCode

VERIFIED_VERSIONS: dict[str, VersionRange] = {
    CLAUDE_CODE: VERIFIED,
    ANTIGRAVITY: antigravity_cli.VERIFIED,
}
"""`Harness.verified` by harness id. A hub shows runs of harnesses that it has no home of."""

SIGN_INS: dict[str, SignIn] = {
    ANTIGRAVITY: antigravity_files.SIGN_IN,
}
"""What a contained worker gets of its harness's home, by harness id, with the version each was
checked against. A harness that is not here cannot be a worker."""


def claude_code(home: Path) -> Harness:
    """Claude Code, whose home folder is `home`."""
    return ClaudeCode(home)


def antigravity(home: Path, *, read_summaries: bool = False) -> Harness:
    """Antigravity CLI, whose home folder is `home`. Its summaries database is not opened unless
    `read_summaries` (`vigil.harness.antigravity.summaries`)."""
    flags = Summaries(home) if read_summaries else None
    return antigravity_cli.Antigravity(home, flags=flags)


def others(config: Config) -> list[Harness]:
    """The harnesses besides Claude Code, whether or not this machine has them
    (`vigil.harness.here`). vigil only observes the sessions that the owner runs in them."""
    own = config.antigravity
    return [antigravity(own.home, read_summaries=own.read_summaries)]


def launcher(harness: str, config: Config) -> Launcher | None:
    """What starts `harness` as a worker, for `vigil delegate run` alone; None when nothing
    does."""
    return next((one.launcher() for one in others(config) if one.id == harness), None)
