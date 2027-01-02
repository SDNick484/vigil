"""The sandbox of a worker (`vigil.delegate.sandbox`): the command lines it builds, checked with a
fake `bwrap` and a fake `pasta` that record what they were started with and run the rest of the
line. What the real ones hide is for `scripts/manual/probe_sandbox.py`."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.delegation import Desk
from vigil.delegate import sandbox
from vigil.delegate.sandbox import NotContained, SandboxError
from vigil.delegate.workspace import DelegationError
from vigil.harness import ANTIGRAVITY
from vigil.harness.adapters import SIGN_INS, VERIFIED_VERSIONS

TOKEN = "messaging-token-placeholder"

_FAKE = """#!{python}
import json, os, sys
with open({log!r}, "a") as log:
    log.write(json.dumps({{"argv": sys.argv[1:], "env": dict(os.environ)}}) + "\\n")
if {stderr!r}:
    sys.stderr.write({stderr!r})
    sys.exit(1)
rest = sys.argv[sys.argv.index("--") + 1 :]
os.execvp(rest[0], rest)
"""


@dataclass(frozen=True)
class World:
    """A home folder with an Antigravity that is signed in, and the fakes on `PATH`."""

    top: Path
    bin: Path

    @property
    def home(self) -> Path:
        return self.top / "home"

    @property
    def workspace(self) -> Path:
        return self.top / "data" / "vigil" / "delegations" / "d-20260102-01" / "workspace"

    @property
    def private_home(self) -> Path:
        return self.workspace.with_name("harness")

    def fake(self, name: str, stderr: str = "") -> None:
        script = self.bin / name
        log = str(self.top / f"{name}.jsonl")
        script.write_text(_FAKE.format(python=sys.executable, log=log, stderr=stderr))
        script.chmod(0o755)

    def calls(self, name: str) -> list[dict[str, Any]]:
        log = self.top / f"{name}.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def command(self, *args: str) -> list[str]:
        return sandbox.worker_command(ANTIGRAVITY, args, self.workspace, self.private_home)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    top = tmp_path.resolve()
    made = World(top, top / "bin")
    for folder in (made.bin, made.workspace, made.private_home):
        folder.mkdir(parents=True)
    owners = made.home / ".gemini"
    (owners / "config").mkdir(parents=True)
    (owners / "config" / "mcp.json").write_text("{}")
    (owners / "antigravity-cli").mkdir()
    for name in SIGN_INS[ANTIGRAVITY].files:
        (owners / name).write_text("sign-in")
    (made.home / ".ssh").mkdir()
    monkeypatch.setenv("PATH", str(made.bin))
    monkeypatch.setenv("HOME", str(made.home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(made.home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(top / "data"))
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", TOKEN)
    made.fake("bwrap")
    made.fake("pasta")
    (made.bin / "agy").write_text('#!/bin/sh\necho "worker $*"\n')
    (made.bin / "agy").chmod(0o755)
    return made


def bwrap_part(command: Sequence[str]) -> list[str]:
    """What bubblewrap gets of a worker's command line, without the command it runs."""
    pasta = command.index("--")
    rest = list(command[pasta + 2 :])
    return rest[: rest.index("--")]


def mounts(options: Sequence[str]) -> list[tuple[str, str, str]]:
    """The mounts of the machine's own files, in order: option, source, and target."""
    binds = {"--bind", "--ro-bind", "--ro-bind-try", "--ro-bind-fd"}
    return [
        (option, options[at + 1], options[at + 2])
        for at, option in enumerate(options)
        if option in binds
    ]


def environment(options: Sequence[str]) -> dict[str, str]:
    return {options[at + 1]: options[at + 2] for at, o in enumerate(options) if o == "--setenv"}


# The command line of a worker.


def test_a_worker_runs_in_bubblewrap_in_pasta(world: World) -> None:
    command = world.command("acp", "--flag=it's quoted")
    assert command[:3] == ["/usr/bin/env", "-i", str(world.bin / "pasta")]
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    assert done.stdout == "worker acp --flag=it's quoted\n"
    assert world.calls("bwrap")[-1]["argv"][-3:] == [
        str(world.bin / "agy"),
        "acp",
        "--flag=it's quoted",
    ]


def test_every_way_from_pasta_to_the_loopback_is_closed(world: World) -> None:
    command = world.command("acp")
    options = command[3 : command.index("--")]
    assert options == [
        "--config-net",
        *("--tcp-ports", "none"),
        *("--udp-ports", "none"),
        *("--tcp-ns", "none"),
        *("--udp-ns", "none"),
        *("--map-host-loopback", "none"),
        *("--map-guest-addr", "none"),
        *("--dns-forward", sandbox.DNS),
    ]


def test_the_namespaces_and_privileges(world: World) -> None:
    options = bwrap_part(world.command("acp"))
    for option in ("user", "pid", "ipc", "uts", "cgroup-try"):
        assert f"--unshare-{option}" in options
    # The network is pasta's: one of bubblewrap's own would have no way out.
    assert "--unshare-net" not in options
    assert "--die-with-parent" in options and "--new-session" in options
    assert options[options.index("--cap-drop") + 1] == "ALL"
    assert options[options.index("--uid") + 1] == str(os.getuid())
    assert options[options.index("--gid") + 1] == str(os.getgid())


def test_only_the_workspace_and_the_private_home_are_writable(world: World) -> None:
    options = bwrap_part(world.command("acp"))
    writable = [(source, target) for how, source, target in mounts(options) if how == "--bind"]
    assert writable == [
        (str(world.private_home), str(world.home / ".gemini")),
        (str(world.workspace), str(world.workspace)),
    ]
    assert not {"--dev-bind", "--bind-try", "--bind-fd", "--share-net"} & set(options)
    assert options[-2:] == ["--chdir", str(world.workspace)]
    assert options[options.index("--tmpfs") + 1] == "/tmp"


def test_of_the_home_folder_only_the_sign_in_files_and_the_program_are_there(world: World) -> None:
    (world.home / "bin").mkdir()
    shutil.move(world.bin / "agy", world.home / "bin" / "agy-1.6.4")
    (world.bin / "agy").symlink_to(world.home / "bin" / "agy-1.6.4")
    command = world.command("acp")
    found = [mount for mount in mounts(bwrap_part(command)) if str(world.home) in mount[1]]
    files = [str(world.home / ".gemini" / name) for name in SIGN_INS[ANTIGRAVITY].files]
    program = str(world.home / "bin" / "agy-1.6.4")
    assert found == [("--ro-bind", path, path) for path in (*files, program)]
    assert command[-2:] == [program, "acp"]


def test_no_mount_shows_a_folder_that_must_be_hidden(world: World) -> None:
    hidden = [
        world.home,
        world.home / ".ssh",
        world.home / ".gemini",
        world.home / ".gemini" / "config",
        world.top / "data" / "vigil",
        Path("/run/docker.sock"),
        Path("/var/run/docker.sock"),
    ]
    for _, source, _ in mounts(bwrap_part(world.command("acp"))):
        assert not any(path.is_relative_to(source) for path in hidden), source


def test_the_sign_in_files_are_mounted_over_the_private_home(world: World) -> None:
    sources = [source for _, source, _ in mounts(bwrap_part(world.command("acp")))]
    first = str(world.home / ".gemini" / SIGN_INS[ANTIGRAVITY].files[0])
    assert sources.index(str(world.private_home)) < sources.index(first)


def test_one_of_the_sign_in_files_is_enough_and_none_is_refused(world: World) -> None:
    first, second = (world.home / ".gemini" / name for name in SIGN_INS[ANTIGRAVITY].files)
    second.unlink()
    assert str(second) not in world.command("acp")
    first.unlink()
    with pytest.raises(SandboxError, match="`agy` is not signed in"):
        world.command("acp")


def test_a_file_that_holds_no_sign_in_is_mounted_beside_one_and_does_not_count_as_one(
    world: World,
) -> None:
    sign_in = SIGN_INS[ANTIGRAVITY]
    (marker,) = (world.home / ".gemini" / name for name in sign_in.also)
    assert str(marker) not in world.command("acp")
    marker.touch()
    assert ("--ro-bind", str(marker), str(marker)) in mounts(bwrap_part(world.command("acp")))
    for name in sign_in.files:
        (world.home / ".gemini" / name).unlink()
    with pytest.raises(SandboxError, match="`agy` is not signed in"):
        world.command("acp")


def test_a_worker_gets_the_address_of_no_session_bus_and_never_the_owners(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")
    command = world.command("acp")
    address = environment(bwrap_part(command))["DBUS_SESSION_BUS_ADDRESS"]
    assert address == "unix:path=/nonexistent/bus"
    assert not any("/run/user" in part for part in command)


def test_names_are_asked_of_pasta(world: World) -> None:
    found = [mount for mount in mounts(bwrap_part(world.command("acp"))) if "resolv" in mount[1]]
    if not os.path.lexists("/etc/resolv.conf"):
        assert found == []
        return
    [(how, source, target)] = found
    assert (how, target) == ("--ro-bind", os.path.realpath("/etc/resolv.conf"))
    lines = Path(source).read_text().splitlines()
    assert [line for line in lines if not line.startswith("#")] == [f"nameserver {sandbox.DNS}"]


# The environment.


def test_nothing_of_the_callers_environment_reaches_any_program(world: World) -> None:
    command = world.command("acp")
    assert not any(TOKEN in part for part in command)
    before = {name: len(world.calls(name)) for name in ("pasta", "bwrap")}
    subprocess.run(command, capture_output=True, check=True)
    for name, count in before.items():
        [call] = world.calls(name)[count:]
        # Python may set `LC_CTYPE` for itself.
        assert set(call["env"]) <= {"LC_CTYPE"}, name


def test_the_check_passes_on_no_environment_either(world: World) -> None:
    sandbox.check()
    for name in ("pasta", "bwrap"):
        assert all(TOKEN not in json.dumps(call) for call in world.calls(name))


def test_the_environment_of_a_worker(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in sandbox.PASSED:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.example.com")
    options = bwrap_part(world.command("acp"))
    assert options.index("--clearenv") < options.index("--setenv")
    assert environment(options) == {
        **sandbox.SET,
        **dict(SIGN_INS[ANTIGRAVITY].environment),
        "LANG": "en_US.UTF-8",
        "HOME": str(world.home),
    }


@pytest.mark.parametrize(
    "value", ["", "two words", "a\nb", "x" * 65, "ghp_" + "a1B2" * 8, "$(id)", "ü"]
)
def test_a_value_that_is_not_plain_is_left_out(
    world: World, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("LC_ALL", value)
    assert "LC_ALL" not in environment(bwrap_part(world.command("acp")))


# What is refused.


def test_without_bubblewrap_or_pasta_nothing_runs(world: World) -> None:
    (world.bin / "bwrap").unlink()
    with pytest.raises(NotContained) as missing:
        world.command("acp")
    assert "bubblewrap (`bwrap`)" in str(missing.value) and "pasta" not in missing.value.reason
    assert "emerge --ask sys-apps/bubblewrap net-misc/passt" in str(missing.value)
    assert world.calls("pasta") == []

    (world.bin / "pasta").unlink()
    with pytest.raises(NotContained, match=r"bubblewrap \(`bwrap`\) and passt \(`pasta`\)"):
        world.command("acp")
    world.fake("bwrap")
    with pytest.raises(NotContained, match=r"PATH: passt \(`pasta`\)\. Install"):
        world.command("acp")
    with pytest.raises(NotContained):
        sandbox.serving_side()
    assert world.calls("bwrap") == []


def test_a_sandbox_that_does_not_start_is_refused_with_its_reason(world: World) -> None:
    world.fake("bwrap", stderr="first\nbwrap: No permissions to create a new\x1b namespace.\n")
    with pytest.raises(NotContained) as refused:
        world.command("acp")
    assert refused.value.reason == (
        "the sandbox of a worker could not start (bwrap: No permissions to create a new namespace)"
    )
    assert "user namespaces" in refused.value.fix and sandbox.INSTALL in refused.value.fix


def test_a_sandbox_that_hangs_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    (world.bin / "pasta").write_text("#!/bin/sh\nexec /bin/sleep 60\n")
    monkeypatch.setattr(sandbox, "TIMEOUT", 0.2)
    with pytest.raises(NotContained, match="did not start within 0.2 seconds"):
        world.command("acp")


def test_a_bubblewrap_too_old_for_a_fetch_is_refused(world: World) -> None:
    (world.bin / "bwrap").write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '*--ro-bind-fd*) echo "bwrap: Unknown option --ro-bind-fd" >&2; exit 1;;\n'
        "esac\n"
    )
    with pytest.raises(NotContained, match="sandbox of a fetch .*Unknown option --ro-bind-fd"):
        world.command("acp")


def test_a_relative_entry_of_path_does_not_count(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(world.top)
    monkeypatch.setenv("PATH", "bin")
    with pytest.raises(NotContained, match="not found on PATH"):
        world.command("acp")


def test_a_harness_that_cannot_be_a_worker_is_refused(world: World) -> None:
    with pytest.raises(SandboxError, match="which files sign other in"):
        sandbox.worker_command("other", [], world.workspace, world.private_home)
    (world.bin / "agy").unlink()
    with pytest.raises(SandboxError, match="`agy` was not found"):
        world.command("acp")


def test_the_private_home_must_be_new_and_apart(world: World) -> None:
    def refused(private_home: Path, why: str) -> None:
        with pytest.raises(SandboxError, match=why):
            sandbox.worker_command(ANTIGRAVITY, [], world.workspace, private_home)

    inside = world.workspace / "home"
    inside.mkdir()
    refused(inside, "overlap")
    refused(world.workspace.parent, "holds folders|overlap")
    refused(world.home / ".gemini", "holds folders")
    refused(world.top / "missing", "cannot be opened")
    link = world.top / "link"
    link.symlink_to(world.private_home)
    refused(link, "through a link")
    refused(Path("harness"), "cannot be opened|not a folder")
    (world.private_home / "antigravity-cli").symlink_to(world.home)
    refused(world.private_home, "not empty")


def test_a_workspace_that_shows_what_is_hidden_is_refused(world: World) -> None:
    for folder in (Path("/"), world.top, world.home, world.home / ".ssh", world.top / "data"):
        with pytest.raises(SandboxError, match="may not see"):
            sandbox.contain(["true"], folder)


def test_a_home_in_a_system_folder_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/etc/someone")
    with pytest.raises(SandboxError, match="is in /etc, which a worker can read"):
        sandbox.contain(["true"], world.workspace)


# The serving side of a fetch.


def test_a_fetch_goes_through_the_sandbox(
    desk: Desk, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = shutil.which("git", path=os.defpath)
    assert git is not None
    monkeypatch.setenv("PATH", f"{world.bin}{os.pathsep}{os.defpath}")
    made, ws = desk.create()
    head = desk.commit(ws, {"a.txt": "two\n"})
    assert desk.fetch(made, sandbox.serving_side()).head == head

    [call] = world.calls("bwrap")
    argv = call["argv"]
    options = argv[: argv.index("--")]
    assert argv[argv.index("--") + 1] == git
    assert argv[-2:] == ["upload-pack", str(ws / ".git")]
    assert "--unshare-net" in options and "--clearenv" not in options
    # The workspace comes by its open descriptor, read-only, and nothing else of the owner's.
    assert [(how, target) for how, _, target in mounts(options)][-1] == ("--ro-bind-fd", str(ws))
    assert {source for _, source, _ in mounts(options)[:-1]} <= {
        *("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32"),
        "/etc/ld.so.cache",
    }
    assert "--bind" not in options
    # Made by `gitsafe` from nothing. The rest of it is what git tells its serving side.
    assert "CLAUDE_CODE_MESSAGING_TOKEN" not in call["env"] and "HOME" not in call["env"]
    assert call["env"]["GIT_NO_LAZY_FETCH"] == "1"


def test_a_fetch_whose_sandbox_does_not_start_leaves_no_ref(
    desk: Desk, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", f"{world.bin}{os.pathsep}{os.defpath}")
    made, _ = desk.create()
    world.fake("bwrap", stderr="bwrap: no\n")
    with pytest.raises(DelegationError):
        desk.fetch(made, sandbox.serving_side())
    assert made.ref not in desk.refs()


# The table of sign-in files.


def test_the_table_of_sign_in_files() -> None:
    for harness, sign_in in SIGN_INS.items():
        assert VERIFIED_VERSIONS[harness].holds(sign_in.checked)
        assert sign_in.files
        for path in (sign_in.home, *sign_in.files):
            assert not os.path.isabs(path) and ".." not in Path(path).parts
