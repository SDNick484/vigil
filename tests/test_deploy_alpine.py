"""deploy/alpine/: the hub's Alpine install script, OpenRC script and example config.

Nothing here installs anything: the dry run runs with PATH holding recording fakes only.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from vigil.config import load_config

DEPLOY = Path(__file__).resolve().parent.parent / "deploy" / "alpine"
SCRIPT = DEPLOY / "install.sh"
SH = shutil.which("sh") or "/bin/sh"
FAKES = ("apk", "uv", "adduser", "addgroup", "install", "id")


def test_shellcheck_alpine_install() -> None:
    """Fails, never skips, when shellcheck is missing: CI installs it, and so does `.[dev]`."""
    found = shutil.which("shellcheck") or str(Path(sys.executable).parent / "shellcheck")
    assert Path(found).exists(), "shellcheck is not installed; install it to run this gate"
    done = subprocess.run([found, "-s", "sh", str(SCRIPT)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_initd_syntax_and_service() -> None:
    initd = DEPLOY / "vigil.initd"
    assert subprocess.run([SH, "-n", str(initd)]).returncode == 0
    text = initd.read_text()
    assert text.startswith("#!/sbin/openrc-run\n")
    assert 'command_args="-m vigil serve"' in text
    assert "supervisor=supervise-daemon" in text
    assert "need net" in text


def test_initd_environment() -> None:
    text = (DEPLOY / "vigil.initd").read_text()
    assert "XDG_CONFIG_HOME=/etc" in text
    assert "XDG_DATA_HOME=/var/lib" in text
    assert 'command_user="vigil:vigil"' in text
    # supervise-daemon opens the log after dropping to "vigil", so the file must be its own.
    assert "checkpath -f -m 0640 -o vigil:vigil /var/log/vigil.log" in text


def initd_command(tmp_path: Path) -> str:
    """The command vigil.initd would start, with `/opt/vigil` moved to `tmp_path`."""
    text = (DEPLOY / "vigil.initd").read_text().replace("/opt/vigil", str(tmp_path))
    done = subprocess.run(
        [SH, "-c", text + '\nprintf "%s" "$command $command_args"'], capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_initd_runs_the_plain_install(tmp_path: Path) -> None:
    assert initd_command(tmp_path) == f"{tmp_path}/venv/bin/python -m vigil serve"


@pytest.mark.parametrize("built", [True, False])
def test_initd_runs_the_current_release(tmp_path: Path, built: bool) -> None:
    """Also when the release is gone: that must fail to start, not run an old plain install."""
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "releases").mkdir()
    release = tmp_path / "releases" / ("a1" * 20)
    if built:
        release.mkdir()
    (tmp_path / "current").symlink_to(f"releases/{release.name}")
    assert initd_command(tmp_path) == f"{release.resolve()}/venv/bin/python -m vigil serve"


def test_example_config_loads() -> None:
    config = load_config(DEPLOY / "config.example.toml")
    assert config.mode == "hub"
    assert config.hub_mode.public_url == "https://hub.example.com"
    assert [machine.name for machine in config.machines] == ["laptop"]
    assert config.server.bind == "127.0.0.1"
    assert config.server.allowed_hosts == ("hub.example.com",)
    access = config.server.access
    assert access is not None
    assert access.team_domain == "example-team.cloudflareaccess.com"
    assert [(token.scope, token.machine) for token in access.service_tokens] == [("push", "laptop")]
    assert [(token.file, token.scope) for token in config.server.tokens] == [
        (Path("/etc/vigil/read.token"), "read")
    ]


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    fakes = tmp_path / "fakebin"
    fakes.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("")
    for name in FAKES:
        fake = fakes / name
        fake.write_text(f'#!/bin/sh\nprintf \'%s\\n\' "{name} $*" >> "{log}"\n')
        fake.chmod(0o755)
    root = tmp_path / "root"
    root.mkdir()

    done = subprocess.run(
        [SH, str(SCRIPT), "--dry-run"],
        env={"PATH": str(fakes), "ROOT": str(root)},
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert log.read_text() == ""
    assert list(root.iterdir()) == []
    out = done.stdout
    assert "would run: addgroup -S vigil" in out
    assert "would run: adduser -S -D -H -G vigil vigil" in out
    assert "would run: apk add --no-cache uv" in out
    assert "uv python install 3.14" in out
    assert f"{root}/opt/vigil/venv" in out
    assert f"would run: install -m 0755 {DEPLOY}/vigil.initd {root}/etc/init.d/vigil" in out
    assert f"install -d -m 0750 -o root -g vigil {root}/etc/vigil" in out
    assert f"install -d -m 0700 -o vigil -g vigil {root}/var/lib/vigil" in out
    assert f"{DEPLOY}/config.example.toml {root}/etc/vigil/config.toml" in out
    assert "rc-update add vigil default" in out
    assert "rc-service vigil start" in out


def test_no_real_hostnames() -> None:
    """Every URL under deploy/alpine/ points at a placeholder host."""
    allowed = ("example.com", "example-tailnet.ts.net", "cloudflareaccess.com", "github.com")
    seen = 0
    for path in DEPLOY.iterdir():
        for match in re.finditer(r"https?://([^/\s:\"'`]+)", path.read_text()):
            seen += 1
            host = match.group(1).lower()
            assert any(host == name or host.endswith("." + name) for name in allowed), (
                f"{path.name}: {host}"
            )
    assert seen > 0


GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
"""No git settings of whoever runs the tests."""


def run_install(
    tmp_path: Path,
    *,
    running: bool,
    root: str,
    args: tuple[str, ...] = (),
    source: str | None = None,
    git: bool = True,
    env: dict[str, str] | None = None,
    refused: bool = False,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the script for real with every command it calls faked (`id -u` says root, and
    `rc-service vigil status` says whether the service is `running`); returns the run and the
    commands the fakes recorded. It installs `source` (default: `tmp_path`, which is not a git
    checkout). The commands that read are real (PATH holds a git unless told otherwise), and those
    that write the commit's stamp only with a `root`: without one they would reach this machine's
    own /opt/vigil."""
    fakes = tmp_path / "fakebin"
    fakes.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    log.write_text("")
    record = f'printf \'%s\\n\' "$(basename "$0") $*" >> "{log}"\n'
    for name in FAKES:
        (fakes / name).write_text(f"#!/bin/sh\n{record}")
    readers = ("basename", "env", *(["git"] if git else []))
    for name in (*readers, "chmod", "mv", "rm"):
        real = shutil.which(name, path="/usr/bin:/bin") or shutil.which(name)
        assert real is not None, name
        (fakes / name).unlink(missing_ok=True)
        if root or name in readers:
            (fakes / name).write_text(f'#!{SH}\nexec {real} "$@"\n')
        else:
            (fakes / name).write_text(f"#!/bin/sh\n{record}")
    (fakes / "id").write_text(f'#!/bin/sh\n{record}[ "$1" = -u ] && echo 0\nexit 0\n')
    status = 0 if running else 3
    (fakes / "rc-service").write_text(
        f'#!/bin/sh\n{record}[ "$2" = status ] && exit {status}\nexit 0\n'
    )
    for fake in fakes.iterdir():
        fake.chmod(0o755)
    done = subprocess.run(
        [SH, str(SCRIPT), "--from", source or str(tmp_path), *args],
        env={"PATH": str(fakes), "ROOT": root, **GIT_ENV, **(env or {})},
        capture_output=True,
        text=True,
    )
    assert done.returncode == (1 if refused else 0), done.stdout + done.stderr
    return done, log.read_text()


def test_upgrade_restarts_a_running_hub(tmp_path: Path) -> None:
    done, calls = run_install(tmp_path, running=True, root="")
    assert "rc-service vigil status\nrc-service vigil restart\n" in calls
    assert "+ rc-service vigil restart" in done.stdout
    assert "Edit /etc/vigil/config.toml" not in done.stdout  # not a first install
    assert "curl -s 127.0.0.1:7787/api/v1/health" in done.stdout


def test_first_install_does_not_start_anything(tmp_path: Path) -> None:
    done, calls = run_install(tmp_path, running=False, root="")
    assert "rc-service vigil status\n" in calls
    # Only the service calls: other lines carry the checkout's path, which may hold "start".
    service = [line for line in calls.splitlines() if line.startswith("rc-service ")]
    assert service == ["rc-service vigil status"]
    assert "Edit /etc/vigil/config.toml" in done.stdout
    assert "rc-service vigil start" in done.stdout


def test_staging_tree_leaves_the_service_alone(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    done, calls = run_install(tmp_path, running=True, root=str(root))
    assert "rc-service" not in calls


@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("dangling", [True, False])
def test_refuses_where_ha_deploy_deploys(
    tmp_path: Path, args: tuple[str, ...], dangling: bool
) -> None:
    """A copy installed beside `/opt/vigil/current` would never run."""
    root = tmp_path / "root"
    opt = root / "opt" / "vigil"
    (opt / "releases").mkdir(parents=True)
    if not dangling:
        (opt / "releases" / "a").mkdir()
    (opt / "current").symlink_to("releases/a")
    (opt / "COMMIT").write_text("0" * 40 + "\n")
    before = sorted(root.rglob("*"))
    done, calls = run_install(tmp_path, running=True, root=str(root), args=args, refused=True)
    assert "ha-deploy deploys this hub" in done.stderr
    assert "Nothing was changed" in done.stderr
    assert done.stdout == ""
    assert calls == ""
    assert sorted(root.rglob("*")) == before
    assert (opt / "COMMIT").read_text() == "0" * 40 + "\n"


def run_git(folder: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=Alex", "-c", "user.email=alex@example.com", *args],
        cwd=folder,
        env={"PATH": os.environ["PATH"], **GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A git checkout with one committed file."""
    folder = tmp_path / "checkout"
    folder.mkdir()
    (folder / "code.py").write_text("print()\n")
    run_git(folder, "init", "-q")
    run_git(folder, "add", "code.py")
    run_git(folder, "commit", "-q", "-m", "first")
    return folder


@pytest.fixture
def staged(tmp_path: Path) -> Path:
    """The `COMMIT` file of a staging tree that has an earlier install's stamp."""
    folder = tmp_path / "root" / "opt" / "vigil"
    folder.mkdir(parents=True)
    (folder / "COMMIT").write_text("0" * 40 + "\n")
    return folder / "COMMIT"


def staging_root(stamp: Path) -> str:
    return str(stamp.parent.parent.parent)


def test_stamps_the_commit_of_a_clean_checkout(
    tmp_path: Path, checkout: Path, staged: Path
) -> None:
    head = run_git(checkout, "rev-parse", "HEAD")
    (checkout / "untracked.txt").write_text("")
    # The index is stale (a new mtime), and still not written to: root would come to own it.
    os.utime(checkout / "code.py", (1, 1))
    index = (checkout / ".git" / "index").read_bytes()
    done, calls = run_install(
        tmp_path, running=False, root=staging_root(staged), source=str(checkout)
    )
    assert "uv pip install" in calls
    assert staged.read_text() == head + "\n"
    assert staged.stat().st_mode & 0o777 == 0o644
    assert [path.name for path in staged.parent.iterdir()] == ["COMMIT"]
    assert (checkout / ".git" / "index").read_bytes() == index
    # Stamped only once the package is in.
    assert done.stdout.index("+ uv pip install") < done.stdout.index("+ write ")


def test_stamps_a_checkout_another_user_owns(tmp_path: Path, checkout: Path, staged: Path) -> None:
    other = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}  # git's own switch for testing this
    refused = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=checkout,
        env={"PATH": os.environ["PATH"], **GIT_ENV, **other},
        capture_output=True,
        text=True,
    )
    assert refused.returncode != 0 and "dubious ownership" in refused.stderr
    link = tmp_path / "link"
    link.symlink_to(checkout)
    run_install(tmp_path, running=False, root=staging_root(staged), source=str(link), env=other)
    assert staged.read_text() == run_git(checkout, "rev-parse", "HEAD") + "\n"


def test_stamps_a_linked_worktree(tmp_path: Path, checkout: Path, staged: Path) -> None:
    run_git(checkout, "worktree", "add", "-q", "--detach", str(tmp_path / "linked"))
    run_install(tmp_path, running=False, root=staging_root(staged), source=str(tmp_path / "linked"))
    assert staged.read_text() == run_git(checkout, "rev-parse", "HEAD") + "\n"


def test_git_environment_does_not_name_another_checkout(
    tmp_path: Path, checkout: Path, staged: Path
) -> None:
    env = {"GIT_DIR": str(checkout / ".git")}
    run_install(tmp_path, running=False, root=staging_root(staged), env=env)
    assert not staged.exists()


@pytest.mark.parametrize(
    "case", ["modified", "added", "inside", "no commit", "not a checkout", "requirement", "no git"]
)
def test_no_stamp_and_the_old_one_removed(
    tmp_path: Path, checkout: Path, staged: Path, case: str
) -> None:
    source = str(checkout)
    if case == "modified":
        (checkout / "code.py").write_text("print(1)\n")
    elif case == "added":
        (checkout / "new.py").write_text("")
        run_git(checkout, "add", "new.py")
    elif case == "inside":  # a folder in some other repository, not a checkout of its own
        (checkout / "inner").mkdir()
        source = str(checkout / "inner")
    elif case == "no commit":
        (tmp_path / "empty").mkdir()
        run_git(tmp_path / "empty", "init", "-q")
        source = str(tmp_path / "empty")
    elif case == "not a checkout":
        source = str(tmp_path)
    elif case == "requirement":
        source = "vigil-sessions @ git+https://github.com/SDNick484/vigil"
    root = staging_root(staged)
    done, _ = run_install(tmp_path, running=False, root=root, source=source, git=case != "no git")
    assert not staged.exists()
    assert f"+ rm -f {staged}" in done.stdout
    # Again, with nothing to remove.
    done, _ = run_install(tmp_path, running=False, root=root, source=source, git=case != "no git")
    assert not staged.exists()
    assert "rm -f" not in done.stdout


def test_dry_run_leaves_the_stamp(tmp_path: Path, checkout: Path, staged: Path) -> None:
    root = staging_root(staged)
    head = run_git(checkout, "rev-parse", "HEAD")
    for source, said in (
        (checkout, f"would write: {staged} ({head})"),
        (tmp_path, f"would run: rm -f {staged}"),
    ):
        done, calls = run_install(
            tmp_path, running=False, root=root, source=str(source), args=("--dry-run",)
        )
        assert calls == ""
        assert said in done.stdout
        assert staged.read_text() == "0" * 40 + "\n"
        assert [path.name for path in staged.parent.iterdir()] == ["COMMIT"]


def test_dry_run_says_it_would_restart(tmp_path: Path) -> None:
    done, calls = run_install(tmp_path, running=True, root="", args=("--dry-run",))
    assert calls == ""
    assert "would run: rc-service vigil restart (if it is running)" in done.stdout
