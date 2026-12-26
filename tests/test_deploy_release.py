"""deploy/app.toml and deploy/release/: what ha-deploy reads and runs to deploy the hub.

The scripts themselves run in CI's `release` job, with the real deployer.
"""

import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from vigil.paths import maps_path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "deploy" / "app.toml"
INITD = ROOT / "deploy" / "alpine" / "vigil.initd"
SCRIPTS = [ROOT / "deploy" / "release" / name for name in ("build.sh", "rehearse.sh")]


@pytest.fixture
def manifest() -> dict[str, Any]:
    return tomllib.loads(MANIFEST.read_text())


def test_manifest_describes_the_hub(manifest: dict[str, Any]) -> None:
    assert manifest["schema"] == 1
    assert manifest["service_user"] == "vigil"
    assert manifest["services"] == ["vigil"]
    assert list(manifest["init_scripts"]) == manifest["services"]
    assert manifest["data_dirs"] == ["/var/lib/vigil"]
    assert manifest["apk_packages"] == ["python3"]
    # Pushed sessions and the signing key are state. The map data must not outlive its 24 hours.
    assert manifest["snapshot_exclude"] == [
        f"/var/lib/vigil/{maps_path().name}{end}" for end in ("", "-wal", "-shm")
    ]
    initd = INITD.read_text()
    assert 'command_user="vigil:vigil"' in initd
    assert "XDG_DATA_HOME=/var/lib" in initd


def test_every_path_in_the_manifest_exists(manifest: dict[str, Any]) -> None:
    """The scripts are executable, too: in CI's checkout the mode is the one git holds."""
    interpreter, build = manifest["build"]
    assert interpreter == "sh"
    scripts = [build, *manifest["init_scripts"].values()]
    for script in scripts:
        path = ROOT / script
        assert path.is_file(), script
        assert path.stat().st_mode & 0o100, f"{script}: git update-index --chmod=+x"
    for ignored in manifest["ignore_paths"]:
        assert (ROOT / ignored).exists(), ignored


def test_ignored_paths_cannot_change_the_running_hub(manifest: dict[str, Any]) -> None:
    """A change under these alone is not deployed, so nothing the hub is built from is there."""
    ignored = [ROOT / path for path in manifest["ignore_paths"]]
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    packages = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    used = [ROOT / package for package in packages]
    used += [ROOT / "pyproject.toml", *(p for p in (ROOT / "deploy").rglob("*") if p.is_file())]
    for path in used:
        assert path.exists(), path
        for prefix in ignored:
            assert not path.is_relative_to(prefix), f"{prefix} covers {path}"
            assert not prefix.is_relative_to(path), f"{prefix} is part of {path}"


def test_shellcheck_release_scripts() -> None:
    found = shutil.which("shellcheck") or str(Path(sys.executable).parent / "shellcheck")
    assert Path(found).exists(), "shellcheck is not installed; install it to run this gate"
    done = subprocess.run([found, *map(str, SCRIPTS)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_rehearsal_pins_the_deployer_to_a_commit() -> None:
    text = SCRIPTS[1].read_text()
    assert re.search(r"^HA_DEPLOY_SHA=[0-9a-f]{40}$", text, re.MULTILINE)
    assert text.rstrip().endswith("printf '\\nALL OK\\n'")
