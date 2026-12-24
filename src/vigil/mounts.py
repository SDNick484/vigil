"""Whether file change notifications can arrive for a folder, from the mount table.

Under WSL2 a Windows drive is a `9p` mount whose options hold `aname=drvfs` (seen on Linux
6.18 under WSL2). inotify accepts a watch there and never reports anything, so the only sign is
the type of the mount. It is read from `/proc/self/mountinfo`; nothing is guessed from the path.

Every `9p` mount is treated alike, whoever serves it. Two other types are treated the same way,
both UNVERIFIED here: `drvfs` (a Windows drive under WSL1) and `virtiofs` under WSL (WSL2 with
virtiofs turned on for Windows drives)."""

import platform
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

MOUNTINFO = Path("/proc/self/mountinfo")
"""Read for the mounts. Tests point it at a fixture file."""
_SILENT = frozenset({"9p", "drvfs"})
_SILENT_UNDER_WSL = frozenset({"virtiofs"})
_ESCAPE = re.compile(r"\\([0-7]{3})")


@dataclass(frozen=True, slots=True)
class Mount:
    point: Path
    fstype: str


@dataclass(frozen=True, slots=True)
class WatchMode:
    """How the watcher notices changed transcripts."""

    narrow: bool
    """True when no notifications arrive, so the live sessions are polled."""
    reason: str


def _unescape(text: str) -> str:
    """A path as mountinfo writes it, with a space as `\\040` and the like."""
    return _ESCAPE.sub(lambda match: chr(int(match[1], 8)), text)


def mount_of(path: Path) -> Mount | None:
    """The mount that holds `path`, or None when the mount table cannot be read.

    `path` is resolved first, so a symlink counts as where it leads. Of a path that does not exist
    yet, the part that exists is resolved, which gives the mount it would be made on."""
    try:
        real = path.resolve()
        table = MOUNTINFO.read_text(errors="replace")
    except OSError, RuntimeError:
        return None
    found: Mount | None = None
    for line in table.splitlines():
        # Six fields, then any number of optional ones, then "-", the type, and the source.
        before, separator, after = line.partition(" - ")
        fields, rest = before.split(" "), after.split(" ")
        if not separator or len(fields) < 5 or not rest[0]:
            continue
        point = Path(_unescape(fields[4]))
        # The deepest mount point wins, and of two at one point the later one is on top.
        if real.is_relative_to(point) and (
            found is None or len(point.parts) >= len(found.point.parts)
        ):
            found = Mount(point, rest[0])
    return found


def _is_wsl() -> bool:
    return "microsoft" in platform.uname().release.lower()


def watch_mode(claude_home: Path) -> WatchMode:
    """How to watch the transcripts under `claude_home`. With no mount table to read, it waits for
    notifications, as on any local disk."""
    mount = mount_of(claude_home / "projects")
    if mount is None:
        return WatchMode(False, "the mount table could not be read")
    where = f"a {mount.fstype} mount"
    if mount.fstype in _SILENT or (mount.fstype in _SILENT_UNDER_WSL and _is_wsl()):
        return WatchMode(
            True, f"the Claude home is on {where}, which sends no change notifications"
        )
    return WatchMode(False, f"the Claude home is on {where}")


def library_polls(env: Mapping[str, str]) -> bool:
    """Whether `watchfiles` polls the whole tree rather than waiting for notifications: by itself
    under WSL2, whatever the mount, unless `WATCHFILES_FORCE_POLLING` says otherwise."""
    forced = env.get("WATCHFILES_FORCE_POLLING")
    if forced:
        return forced.lower() not in {"false", "disable", "disabled"}
    return "microsoft-standard" in platform.uname().release.lower()
