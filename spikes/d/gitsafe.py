"""Spike D: git commands that touch an untrusted workspace without running its programs. Throwaway."""

import os
import subprocess
import tempfile

# Settings that name a program, or that start other work, and that a command line can override.
OVERRIDES = {
    "core.hooksPath": "/dev/null",
    "core.fsmonitor": "false",
    "core.untrackedCache": "false",
    "core.pager": "cat",
    "core.editor": "false",
    "core.sshCommand": "false",
    "core.askPass": "",
    "core.attributesFile": "/dev/null",
    "credential.helper": "",
    "diff.external": "",
    "gc.auto": "0",
    "maintenance.auto": "false",
    "protocol.allow": "never",
    "protocol.file.allow": "always",
    "submodule.recurse": "false",
    "fetch.recurseSubmodules": "false",
    "transfer.fsckObjects": "true",
    "uploadpack.packObjectsHook": "",
}


def env():
    keep = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    return keep | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "false",
        "GIT_SSH_COMMAND": "false",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_PAGER": "cat",
    }


def git(args, *, cwd, extra_env=None, check=True):
    argv = ["git", "--no-pager"]
    for key, value in OVERRIDES.items():
        argv += ["-c", f"{key}={value}"]
    return subprocess.run([*argv, *args], cwd=cwd, env=env() | (extra_env or {}), check=check,
                          capture_output=True, text=True, errors="replace")


def fetch(owner, workspace, branch, ref, upload_pack=None):
    """Copy one branch into a hidden ref of the owner's repository."""
    args = ["fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
            "--no-auto-maintenance", "--quiet"]
    if upload_pack:
        args.append(f"--upload-pack={upload_pack}")
    git([*args, str(workspace), f"+refs/heads/{branch}:{ref}"], cwd=owner)


def measure(owner, base, ref):
    """Numbers from the fetched objects only."""
    commits = int(git(["rev-list", "--count", f"{base}..{ref}"], cwd=owner).stdout)
    raw = git(["diff", "--numstat", "-z", "--text", "--no-renames", "--no-ext-diff", "--no-textconv",
               "--ignore-submodules=all", base, ref], cwd=owner).stdout
    rows = [r.split("\t", 2) for r in raw.split("\0") if r]
    return commits, [(int(a), int(d), path) for a, d, path in rows]


def left_behind(owner, workspace, ref):
    """Is there uncommitted work? Uses an empty git dir of our own, never the workspace's."""
    with tempfile.TemporaryDirectory(prefix="vigil-spike-d-git-") as tmp:
        git(["init", "--quiet", "--bare", "--template=", tmp], cwd="/")
        objects = git(["rev-parse", "--path-format=absolute", "--git-path", "objects"],
                      cwd=owner).stdout.strip()
        commit = git(["rev-parse", ref], cwd=owner).stdout.strip()
        extra = {"GIT_DIR": tmp, "GIT_WORK_TREE": str(workspace), "GIT_CEILING_DIRECTORIES": "/",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES": objects}
        git(["update-ref", "--no-deref", "HEAD", commit], cwd=workspace, extra_env=extra)
        git(["read-tree", commit], cwd=workspace, extra_env=extra)
        out = git(["-c", "core.bare=false", "status", "--porcelain", "--ignore-submodules=all"],
                  cwd=workspace, extra_env=extra)
        return bool(out.stdout.strip())
