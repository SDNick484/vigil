"""Which commit is running (`vigil.commit`): from the installed distribution, or from the file
beside the virtual environment, and never an error."""

import json
import os
import sys
from collections.abc import Callable
from importlib.metadata import Distribution, PackageNotFoundError
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import vigil.commit
from tests.conftest import HubEnv
from vigil.commit import MAX_DIRECT_URL_BYTES, MAX_STAMP_BYTES, running_commit
from vigil.config import load_config
from vigil.web.app import create_app

INSTALLED = "a1" * 20
STAMPED = "b2" * 20

InstallFactory = Callable[[str | None], Path]


@pytest.fixture
def stamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where the `COMMIT` file goes, beside the virtual environment vigil thinks it runs in."""
    (tmp_path / "opt" / "venv").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "opt" / "venv"))
    return tmp_path / "opt" / "COMMIT"


@pytest.fixture
def install(tmp_path: Path, stamp: Path, monkeypatch: pytest.MonkeyPatch) -> InstallFactory:
    """Install a made-up vigil whose `direct_url.json` holds the text given (None: has none)."""

    def make(direct_url: str | None) -> Path:
        info = tmp_path / "site" / "vigil_sessions-0.0.0.dist-info"
        info.mkdir(parents=True)
        names = ["METADATA", "RECORD"]
        if direct_url is not None:
            (info / "direct_url.json").write_text(direct_url)
            names.append("direct_url.json")
        (info / "METADATA").write_text("Metadata-Version: 2.1\nName: vigil-sessions\n")
        (info / "RECORD").write_text("".join(f"{info.name}/{name},,\n" for name in names))
        monkeypatch.setattr(vigil.commit, "distribution", lambda name: Distribution.at(info))
        return info / "direct_url.json"

    return make


def from_git(commit: object = INSTALLED) -> str:
    return json.dumps(
        {
            "url": "https://github.com/SDNick484/vigil",
            "vcs_info": {"vcs": "git", "requested_revision": "main", "commit_id": commit},
        }
    )


FROM_FOLDER = json.dumps({"url": "file:///home/user/src/vigil", "dir_info": {}})


def test_from_direct_url(install: InstallFactory) -> None:
    install(from_git())
    assert running_commit() == INSTALLED


@pytest.mark.parametrize("direct_url", [FROM_FOLDER, None])
@pytest.mark.parametrize("end", ["\n", ""])
def test_from_the_stamp(
    install: InstallFactory, stamp: Path, direct_url: str | None, end: str
) -> None:
    install(direct_url)
    stamp.write_text(STAMPED + end)
    assert running_commit() == STAMPED


@pytest.mark.parametrize(
    "repository",
    ["SDNick484/vigil", "example/app.name_1-x", "o" * 39 + "/" + "n" * 100],
)
@pytest.mark.parametrize("end", ["\n", ""])
def test_from_a_stamp_that_names_the_repository(
    install: InstallFactory, stamp: Path, repository: str, end: str
) -> None:
    """What ha-deploy writes into a release: the commit, then `owner/name`."""
    install(FROM_FOLDER)
    stamp.write_text(f"{STAMPED}\n{repository}{end}")
    assert running_commit() == STAMPED


@pytest.mark.parametrize("through_link", [True, False])
def test_from_the_stamp_of_a_release(
    tmp_path: Path, install: InstallFactory, monkeypatch: pytest.MonkeyPatch, through_link: bool
) -> None:
    """`/opt/vigil/current` is a link to the release, and `sys.prefix` may name either."""
    install(FROM_FOLDER)
    release = tmp_path / "opt" / "releases" / STAMPED
    (release / "venv").mkdir(parents=True)
    (release / "COMMIT").write_text(f"{STAMPED}\nSDNick484/vigil\n")
    current = tmp_path / "opt" / "current"
    current.symlink_to(f"releases/{STAMPED}")
    monkeypatch.setattr(sys, "prefix", str((current if through_link else release) / "venv"))
    assert running_commit() == STAMPED


def test_direct_url_wins(install: InstallFactory, stamp: Path) -> None:
    install(from_git())
    stamp.write_text(STAMPED + "\n")
    assert running_commit() == INSTALLED


def test_neither(install: InstallFactory) -> None:
    install(FROM_FOLDER)
    assert running_commit() is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        "null",
        '{"vcs_info": null}',
        '{"vcs_info": {"vcs": "git"}}',
        "[" * 10_000,
        from_git(None),
        from_git(7),
        from_git([INSTALLED]),
        from_git(INSTALLED.upper()),
        from_git(INSTALLED[:-1]),
        from_git(INSTALLED + "a"),
        from_git(INSTALLED + "\n"),
        from_git("main"),
        from_git() + " " * MAX_DIRECT_URL_BYTES,  # good, but over the limit
    ],
)
def test_malformed_direct_url(install: InstallFactory, text: str) -> None:
    install(text)
    assert running_commit() is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\n",
        b"main\n",
        STAMPED.upper().encode(),
        STAMPED[:-1].encode(),
        STAMPED.encode() + b"b\n",
        STAMPED.encode() + b"\n" + b"extra",
        STAMPED.encode() + b"\n/vigil\n",
        STAMPED.encode() + b"\nSDNick484/\n",
        STAMPED.encode() + b"\nSDNick484/vigil/x\n",
        STAMPED.encode() + b"\nSDNick484/vi gil\n",
        STAMPED.encode() + b"\nSDNick484/vigil\nextra\n",
        STAMPED.encode() + b"\nSDNick484/vigil\n\n",
        STAMPED.encode() + b"\n\nSDNick484/vigil\n",
        STAMPED.encode() + b" SDNick484/vigil\n",
        STAMPED.encode() + b"\r\nSDNick484/vigil\r\n",
        b"\n" + STAMPED.encode() + b"\n",
        STAMPED.upper().encode() + b"\nSDNick484/vigil\n",
        STAMPED[:-1].encode() + b"\nSDNick484/vigil\n",
        STAMPED.encode() + b"\n" * MAX_STAMP_BYTES,  # good, but over the limit
        b"\xff" * 40,
    ],
)
def test_malformed_stamp(install: InstallFactory, stamp: Path, data: bytes) -> None:
    install(None)
    stamp.write_bytes(data)
    assert running_commit() is None


def test_unreadable_sources(
    install: InstallFactory, stamp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither a folder nor a FIFO (whose open would block) in a file's place stops anything."""
    direct_url = install(from_git())
    direct_url.unlink()
    direct_url.mkdir()
    os.mkfifo(stamp)
    assert running_commit() is None

    def missing(name: str) -> Distribution:
        raise PackageNotFoundError(name)

    monkeypatch.setattr(vigil.commit, "distribution", missing)
    stamp.unlink()
    stamp.write_text(STAMPED)
    assert running_commit() == STAMPED


def test_healthz_does_not_show_the_repository(
    install: InstallFactory, stamp: Path, hub_env: HubEnv
) -> None:
    install(None)
    stamp.write_text(f"{STAMPED}\nSDNick484/vigil\n")
    client = TestClient(
        create_app(load_config(hub_env.config_path)), base_url="http://127.0.0.1:7787"
    )
    assert client.get("/healthz").json() == {"status": "ok", "commit": STAMPED}


def test_looked_up_once_at_startup(install: InstallFactory, stamp: Path, hub_env: HubEnv) -> None:
    """An upgrade underneath a running service does not change what it says it runs."""
    install(None)
    stamp.write_text(STAMPED + "\n")
    app = create_app(load_config(hub_env.config_path))
    stamp.write_text(INSTALLED + "\n")
    assert app.state.vigil.commit == STAMPED
