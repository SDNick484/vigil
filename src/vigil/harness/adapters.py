"""The adapters vigil has. The rest of vigil gets a `Harness` here and names no adapter's module."""

from pathlib import Path

from vigil.harness import CLAUDE_CODE, Harness, VersionRange
from vigil.harness.claude.adapter import VERIFIED, ClaudeCode

VERIFIED_VERSIONS: dict[str, VersionRange] = {CLAUDE_CODE: VERIFIED}
"""`Harness.verified` by harness id. A hub shows runs of harnesses that it has no home of."""


def claude_code(home: Path) -> Harness:
    """Claude Code, whose home folder is `home`."""
    return ClaudeCode(home)
