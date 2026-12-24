"""Spike D: bubblewrap command lines for a worker. Throwaway.

"wide" is the design as written (the whole harness home writable). "narrow" also hides
~/.gemini/config, which holds the owner's MCP servers with their keys, hooks, plugins and grants.
"private" gives the worker a harness home of its own, made for the run, and mounts only the
sign-in files into it, read-only. Nothing the worker writes can reach the owner's next session.
"""

import os
import pathlib
import shutil

TOKENS = ("antigravity-cli/antigravity-oauth-token-unified",
          "antigravity-cli/antigravity-oauth-token-unified-session")
BWRAP = os.environ.get("SPIKE_BWRAP") or shutil.which("bwrap")


def wrap(argv, workspace, level, env, extra_ro=(), harness_home=None):
    """Return argv wrapped in bwrap. The environment is set inside, from nothing."""
    home = pathlib.Path.home()
    cmd = [BWRAP, "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
           "--unshare-cgroup-try", "--die-with-parent", "--new-session", "--clearenv"]
    for name, value in env.items():
        cmd += ["--setenv", name, value]
    cmd += ["--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc"]
    for name in ("bin", "sbin", "lib", "lib64"):
        path = pathlib.Path("/", name)
        if path.is_symlink():
            cmd += ["--symlink", os.readlink(path), str(path)]
        elif path.exists():
            cmd += ["--ro-bind", str(path), str(path)]
    resolv = os.path.realpath("/etc/resolv.conf")
    if not resolv.startswith("/etc/"):  # WSL2 and systemd-resolved point elsewhere
        cmd += ["--ro-bind", resolv, resolv]
    cmd += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", str(home)]
    if level in ("wide", "narrow"):
        gemini = str(home / ".gemini")
        cmd += ["--bind", gemini, gemini]
        if level == "narrow":
            cmd += ["--tmpfs", gemini + "/config"]
    if level == "private":
        gemini = home / ".gemini"
        cmd += ["--bind", str(harness_home), str(gemini)]
        for name in TOKENS:
            if (gemini / name).exists():
                cmd += ["--ro-bind", str(gemini / name), str(gemini / name)]
    if level != "git":  # "git" is for our own git commands: no harness, no harness home
        agy = os.path.realpath(shutil.which("agy"))
        cmd += ["--ro-bind", agy, agy]
    for path in extra_ro:
        cmd += ["--ro-bind", str(path), str(path)]
    cmd += ["--bind", str(workspace), str(workspace), "--chdir", str(workspace), "--", *argv]
    return cmd
