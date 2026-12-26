"""The installed `agy`, asked for its version and nothing else."""

import functools
import os
import re
import shutil
import subprocess
from pathlib import Path

from vigil.harness import Installed

_VERSION = re.compile(r"\s*([0-9]+\.[0-9]+\.[0-9]+)\s*")
_TIMEOUT = 10.0


@functools.lru_cache(maxsize=8)
def _version(path: str, modified: int, size: int) -> str | None:
    """What the program at `path` says it is. It is asked once for each file it was: `agy` replaces
    itself."""
    try:
        done = subprocess.run(  # noqa: S603 - a fixed command
            [path, "--version"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    match = _VERSION.fullmatch(done.stdout) if done.returncode == 0 else None
    return None if match is None else match[1]


def installed() -> Installed | None:
    """The `agy` on PATH, or None when there is none that answers."""
    path = shutil.which("agy")
    if path is None:
        return None
    try:
        status = os.stat(path)
    except OSError:
        return None
    version = _version(path, status.st_mtime_ns, status.st_size)
    return None if version is None else Installed(Path(path), version)


def version_of(pid: int) -> str | None:
    """The version that process `pid` runs, when it runs the installed program. One that was started
    before `agy` replaced itself runs the old one, whose version is not known."""
    path = shutil.which("agy")
    if path is None:
        return None
    try:
        if not os.path.samefile(path, f"/proc/{pid}/exe"):
            return None
    except OSError:
        return None
    program = installed()
    return None if program is None else program.version
