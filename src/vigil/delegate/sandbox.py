"""The sandbox that a delegated worker runs in, and the one for the serving side of a fetch.
Decisions: ADR 0015 and 0017.

An allowed command such as `pytest` runs code that the worker wrote, so what bounds a worker is the
operating system and not the list of commands. `worker_command` is the one way to get a worker's
command line. It either contains the worker or raises `NotContained`: there is no other mode.

A worker's sandbox is bubblewrap (`bwrap`) inside pasta (from `passt`):

- **Files.** The workspace is writable. `/usr`, `/etc`, and the library folders are read-only. The
  rest is not there: the home folder is empty but for the harness's home and program, and there is
  no `/run`, `/var`, `/mnt`, or `/tmp` of the machine's. What is written elsewhere than in the
  workspace and the harness's home goes to memory and ends with the sandbox.
- **The harness's home** is a folder made for the run, with the sign-in files of the owner's mounted
  into it, read-only (`vigil.harness.adapters.SIGN_INS`).
- **Environment.** `env -i` starts the whole chain, so that no program in it ever holds the caller's
  environment. `bwrap --clearenv` alone does not do that: bubblewrap's own process in the sandbox
  keeps the environment that it was started with where `/proc/1/environ` shows it. There is no
  session bus: a harness that wants the address of one gets one that leads nowhere.
- **Network.** pasta gives the sandbox a network of its own, in which `127.0.0.1` is the sandbox's.
  Left to itself pasta connects the two loopbacks, by port and through the gateway's address, and
  every option in `_PASTA` that says `none` turns one of those ways off. The internet stays
  reachable, and so does a service of this machine that listens on more than loopback.

What it does not do: hide the sign-in files from the worker, or limit where the worker sends what it
can read. No system call filter is used. vigil does not count on a sandbox of the harness's own.

**The network part is UNVERIFIED** until `scripts/manual/probe_sandbox.py` has run on a real
machine. The login that `[delegate] enabled = true` requires stays required either way."""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from vigil import paths
from vigil.delegate.gitsafe import Confinement
from vigil.harness import SignIn
from vigil.harness.adapters import SIGN_INS
from vigil.scrub import scrub

INSTALL = (
    "Install both as root: `emerge --ask sys-apps/bubblewrap net-misc/passt` (Gentoo), "
    "`pacman -S bubblewrap passt` (Arch), or `apk add bubblewrap passt` (Alpine)."
)
_CANNOT_START = (
    "This needs unprivileged user namespaces (`cat /proc/sys/user/max_user_namespaces` must not "
    "say 0, and no security module may forbid them) and current versions of both programs. "
    f"{INSTALL}"
)
TIMEOUT = 20.0
"""Seconds a sandbox that runs `true` may take."""
MAX_REASON = 300

_ENV = "/usr/bin/env"
_PATH = "/usr/local/bin:/usr/bin:/bin"
_SYSTEM = ("/usr", "/etc")
_LINKED = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
"""Folders that are links into `/usr` on most systems."""

_RESOLV_CONF = Path(__file__).with_name("resolv.conf")
DNS = "169.254.1.1"
"""Where the sandbox asks for names, as `resolv.conf` beside this file says. pasta hands what
arrives there to the machine's own resolver, which often listens on a loopback address."""
_PASTA = (
    "--config-net",
    # No port of either side appears on the other. The default of all four is `auto`.
    *("--tcp-ports", "none"),
    *("--udp-ports", "none"),
    *("--tcp-ns", "none"),
    *("--udp-ns", "none"),
    # By default the gateway's address leads to this machine's loopback.
    *("--map-host-loopback", "none"),
    *("--map-guest-addr", "none"),
    *("--dns-forward", DNS),
)
_NAMESPACES = (
    "--unshare-user",
    "--unshare-pid",
    "--unshare-ipc",
    "--unshare-uts",
    "--unshare-cgroup-try",
    # As root of its user namespace, which it is inside pasta, bubblewrap would keep them all.
    *("--cap-drop", "ALL"),
    "--die-with-parent",
    # No controlling terminal, into which a worker could type.
    "--new-session",
)

PASSED = ("USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
"""What a worker gets of the caller's environment, when the value is a plain one."""
_PLAIN = re.compile(r"[A-Za-z0-9_.,:@/+-]{1,64}")
SET: Mapping[str, str] = {
    "PATH": _PATH,
    "TERM": "dumb",
    # A worker that finds this is one, and may not delegate.
    "VIGIL_DELEGATE_DEPTH": "1",
    # The owner's git configuration is not there, and git does not commit without a name.
    "GIT_AUTHOR_NAME": "Delegated worker",
    "GIT_AUTHOR_EMAIL": "worker@example.com",
    "GIT_COMMITTER_NAME": "Delegated worker",
    "GIT_COMMITTER_EMAIL": "worker@example.com",
}
"""What vigil sets for a worker, besides `HOME`."""


class SandboxError(Exception):
    """vigil does not build this sandbox. The message is user-facing."""


class NotContained(SandboxError):
    """This machine cannot contain a worker, so vigil starts none. `fix` says what to do, with the
    command that installs what is needed, and is part of the message."""

    def __init__(self, reason: str, fix: str) -> None:
        super().__init__(f"{reason}. {fix}")
        self.reason = reason
        self.fix = fix


def worker_command(
    harness: str, args: Sequence[str], workspace: Path, private_home: Path
) -> list[str]:
    """The command line that runs the program of `harness` (a harness id) with `args`, contained,
    in the folder `workspace`. `private_home` is an empty folder made for this run, outside the
    workspace, which becomes the harness's home.

    Raises `NotContained` when containment does not work here, which it tries each time, and
    `SandboxError` when the harness cannot be a worker or a folder is not one to give to it.

    Start it as it is: it brings its own environment, passes on standard input and output and the
    exit status, and ends with whoever starts it. Pass it no other open file."""
    sign_in = SIGN_INS.get(harness)
    if sign_in is None:
        raise SandboxError(f"vigil does not know which files sign {harness} in")
    check()
    found = _find(sign_in.program)
    if found is None:
        raise SandboxError(f"`{sign_in.program}` was not found on PATH")
    program = Path(os.path.realpath(found))
    return contain(
        [str(program), *args],
        workspace,
        sign_in=sign_in,
        private_home=private_home,
        program=program,
    )


def contain(
    argv: Sequence[str],
    workspace: Path,
    *,
    sign_in: SignIn | None = None,
    private_home: Path | None = None,
    program: Path | None = None,
) -> list[str]:
    """The command line that runs `argv` in a worker's sandbox, for `worker_command`, and for what
    looks at the sandbox itself (`check`, and the probe under `scripts/manual/`). With `sign_in`
    comes `private_home`. `program` is a file outside the system folders that is there too.

    Raises like `worker_command`, but does not try whether the sandbox starts."""
    tools = _tools()
    home = Path.home()
    hidden = _hidden(home)
    system = _system(hidden)
    workspace = _given(workspace, "the workspace", hidden)
    mounts = [
        *system,
        *("--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"),
        *_resolver(),
        *("--dir", str(home)),
    ]
    if sign_in is not None:
        if private_home is None:
            raise SandboxError("a worker needs a home of its own for its harness")
        private_home = _given(private_home, "the harness's home for this run", hidden)
        if private_home.is_relative_to(workspace) or workspace.is_relative_to(private_home):
            raise SandboxError("the workspace and the harness's home for this run overlap")
        # A link in it could lead a mount of bubblewrap's elsewhere.
        if any(private_home.iterdir()):
            raise SandboxError("the harness's home for this run is not empty")
        mounts += _harness_home(sign_in, home, private_home)
    if program is not None:
        mounts += _program(program)
    variables = _environment(home) | dict(sign_in.environment if sign_in is not None else ())
    environment = [part for name, value in variables.items() for part in ("--setenv", name, value)]
    return [
        *(_ENV, "-i"),
        *(tools.pasta, *_PASTA, "--"),
        *(tools.bwrap, *_NAMESPACES),
        # pasta runs this as root of a user namespace. Inside, files have their usual owner again.
        *("--uid", str(os.getuid()), "--gid", str(os.getgid())),
        "--clearenv",
        *environment,
        *mounts,
        *("--bind", str(workspace), str(workspace), "--chdir", str(workspace)),
        *("--", *argv),
    ]


@dataclass(frozen=True, slots=True)
class _ServingSide:
    """The serving side of a fetch, with no network and nothing to read but the workspace and the
    system's programs. Its environment is the one that `vigil.delegate.gitsafe` made from nothing,
    and what git adds to that for it."""

    bwrap: str

    def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> list[str]:
        libraries = "/etc/ld.so.cache"
        return [
            *(self.bwrap, *_NAMESPACES, "--unshare-net"),
            *("--ro-bind", "/usr", "/usr", *_linked()),
            *("--ro-bind-try", libraries, libraries),
            *("--proc", "/proc", "--dev", "/dev"),
            # bubblewrap checks that it mounted this very folder, and closes the descriptor.
            *("--ro-bind-fd", str(workspace_fd), str(workspace)),
            *("--chdir", "/", "--", *argv),
        ]


def serving_side() -> Confinement:
    """The confinement for `Delegations.fetch`. Raises `NotContained` without bubblewrap."""
    return _ServingSide(_tools().bwrap)


def check() -> None:
    """Start both sandboxes, each to run `true`. Raises `NotContained` when one does not start.

    That they start says nothing of what they hide: the probe under `scripts/manual/` does."""
    tools = _tools()
    with tempfile.TemporaryDirectory(prefix="vigil-sandbox-") as folder:
        workspace = Path(folder).resolve()
        _try("the sandbox of a worker", contain(["true"], workspace))
        fd = os.open(workspace, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            serving = _ServingSide(tools.bwrap).wrap(["true"], workspace, fd)
            _try("the sandbox of a fetch", serving, fd)
        finally:
            os.close(fd)


def _try(what: str, argv: Sequence[str], *fds: int) -> None:
    try:
        done = subprocess.run(  # noqa: S603 - built here, and never a shell
            argv,
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=fds,
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        reason = f"{what} did not start within {TIMEOUT:g} seconds"
        raise NotContained(reason, _CANNOT_START) from error
    except OSError as error:
        reason = f"{what} could not start ({type(error).__name__})"
        raise NotContained(reason, _CANNOT_START) from error
    if done.returncode:
        raise NotContained(f"{what} could not start ({_reason(done.stderr)})", _CANNOT_START)


def _reason(stderr: bytes) -> str:
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    last = lines[-1] if lines else "it gave no reason"
    return "".join(c for c in last if unicodedata.category(c)[0] != "C")[:MAX_REASON].rstrip(".")


@dataclass(frozen=True, slots=True)
class _Tools:
    bwrap: str
    pasta: str


def _tools() -> _Tools:
    bwrap, pasta = _find("bwrap"), _find("pasta")
    missing = [
        f"{package} (`{name}`)"
        for name, package, found in (("bwrap", "bubblewrap", bwrap), ("pasta", "passt", pasta))
        if found is None
    ]
    if bwrap is None or pasta is None:
        raise NotContained(f"not found on PATH: {' and '.join(missing)}", INSTALL)
    return _Tools(bwrap, pasta)


def _find(name: str) -> str | None:
    """The program's absolute path. A relative entry of `PATH` does not count: it can lead into a
    repository. Links are not followed: `pasta` is one, and goes by the name it is called."""
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    return shutil.which(name, path=os.pathsep.join(e for e in entries if os.path.isabs(e)))


def _hidden(home: Path) -> list[Path]:
    """The folders that no mount may show, links resolved."""
    harnesses = [home / sign_in.home for sign_in in SIGN_INS.values()]
    vigil = [paths.config_path().parent, paths.data_dir()]
    return [path.resolve() for path in (home, home / ".ssh", *harnesses, *vigil)]


def _system(hidden: Sequence[Path]) -> list[str]:
    for folder in (*_SYSTEM, *_LINKED):
        if any(path.is_relative_to(Path(folder).resolve()) for path in hidden):
            raise SandboxError(
                f"your home folder, or vigil's config or data, is in {folder}, which a worker can "
                "read"
            )
    system = [part for folder in _SYSTEM for part in ("--ro-bind", folder, folder)]
    return [*system, *_linked()]


def _linked() -> list[str]:
    parts = []
    for folder in _LINKED:
        if os.path.islink(folder):
            parts += ["--symlink", os.readlink(folder), folder]
        elif os.path.isdir(folder):
            parts += ["--ro-bind", folder, folder]
    return parts


def _resolver() -> list[str]:
    """Mount `resolv.conf` from beside this file where the system's is. That is often a link out of
    `/etc`, to a place that is not in the sandbox, and a mount cannot replace a link."""
    if not os.path.lexists("/etc/resolv.conf"):
        return []
    return ["--ro-bind", str(_RESOLV_CONF), os.path.realpath("/etc/resolv.conf")]


def _given(path: Path, what: str, hidden: Sequence[Path]) -> Path:
    """`path`, checked: a folder, reached through no link, that shows none of `hidden`. It may be in
    one of them, as the workspaces are in vigil's data folder."""
    try:
        plain = path.is_absolute() and path.resolve(strict=True) == path
        folder = stat.S_ISDIR(path.lstat().st_mode)
    except OSError as error:
        raise SandboxError(f"{what} cannot be opened ({type(error).__name__})") from error
    if not plain or not folder:
        raise SandboxError(f"{what} is not a folder, or its path leads through a link")
    if any(secret.is_relative_to(path) for secret in hidden):
        raise SandboxError(f"{what} holds folders that a worker may not see")
    return path


def _harness_home(sign_in: SignIn, home: Path, private_home: Path) -> list[str]:
    owners = home / sign_in.home
    files = [owners / name for name in sign_in.files if (owners / name).is_file()]
    if not files:
        raise SandboxError(
            f"`{sign_in.program}` is not signed in, or keeps its sign-in elsewhere than version "
            f"{sign_in.checked} did: none of its sign-in files is in ~/{sign_in.home}"
        )
    also = [owners / name for name in sign_in.also if (owners / name).is_file()]
    parts = ["--bind", str(private_home), str(owners)]
    for file in (*files, *also):
        parts += ["--ro-bind", str(file), str(file)]
    return parts


def _program(program: Path) -> list[str]:
    if any(program.is_relative_to(Path(folder).resolve()) for folder in (*_SYSTEM, *_LINKED)):
        return []
    if not program.is_file():
        raise SandboxError(f"{program.name} is not a file")
    return ["--ro-bind", str(program), str(program)]


def _environment(home: Path) -> dict[str, str]:
    """The whole environment of a worker."""
    passed = {
        name: value
        for name in PASSED
        if (value := os.environ.get(name)) is not None
        and _PLAIN.fullmatch(value)
        and scrub(value, "") == value
    }
    return {**passed, **SET, "HOME": str(home)}
