"""Which commit of vigil is running (`running_commit`), for `/healthz` and `/api/v1/health`.

The version says little between releases, so the service also reports the commit its code was
installed from. The service asks once, when it starts: the answer then names the code the process
loaded, not what was installed underneath it later.
"""

import json
import re
import sys
from importlib.metadata import distribution
from pathlib import Path

DISTRIBUTION = "vigil-sessions"

STAMP_NAME = "COMMIT"
"""The file beside the virtual environment: `deploy/alpine/install.sh` writes the commit in it, and
ha-deploy (`deploy/app.toml`) the commit and, on a second line, the repository."""

MAX_DIRECT_URL_BYTES = 16 * 1024
"""Largest `direct_url.json` looked at; pip's and uv's are a few hundred bytes."""

MAX_STAMP_BYTES = 256
"""Largest `COMMIT` file looked at: the commit and the longest `owner/name` GitHub allows (39 and
100 characters) with their line ends are 182."""

_COMMIT = re.compile(r"[0-9a-f]{40}")

_STAMP = re.compile(r"([0-9a-f]{40})(?:\n[A-Za-z0-9_-]{1,39}/[A-Za-z0-9._-]{1,100})?\n?")
"""A `COMMIT` file's whole text: the commit, then `owner/name` or nothing."""


def _valid(value: object) -> str | None:
    return value if isinstance(value, str) and _COMMIT.fullmatch(value) else None


def _read(path: Path, limit: int) -> str | None:
    """The text of the regular file `path`, read up to `limit` bytes; None when it is larger."""
    if not path.is_file():  # a FIFO, say, would block
        return None
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    return data.decode("utf-8") if len(data) <= limit else None


def _from_direct_url() -> str | None:
    """`vcs_info.commit_id` in the installed distribution's `direct_url.json` (PEP 610), which
    pip and uv write for an install from a git URL."""
    for file in distribution(DISTRIBUTION).files or []:
        if file.name == "direct_url.json" and file.parent.name.endswith(".dist-info"):
            text = _read(Path(str(file.locate())), MAX_DIRECT_URL_BYTES)
            return _valid(json.loads(text)["vcs_info"]["commit_id"]) if text is not None else None
    return None


def _from_stamp() -> str | None:
    """The `COMMIT` file beside the virtual environment, for an install from a checkout, whose
    `direct_url.json` names only a folder. Only the commit is used; `owner/name` is not reported
    anywhere."""
    text = _read(Path(sys.prefix).parent / STAMP_NAME, MAX_STAMP_BYTES)
    stamp = _STAMP.fullmatch(text) if text is not None else None
    return stamp.group(1) if stamp is not None else None


def running_commit() -> str | None:
    """The commit vigil was installed from, as 40 lowercase hex characters, or None when it is not
    known. `direct_url.json` comes first: it always describes the installed package, while a file
    can outlive it. Never raises: whatever is wrong with one source, it says nothing."""
    for source in (_from_direct_url, _from_stamp):
        try:
            commit = source()
        except Exception:  # vigil starts whatever these files hold
            continue
        if commit is not None:
            return commit
    return None
