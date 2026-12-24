"""Spike D: a workspace whose git settings all try to run a program. Each program only appends its
own name to a marker file. Usage: hostile.py SCRATCH_DIR

It measures three things: what plain git runs, what gitsafe runs, and what gitsafe runs with single
defenses taken away (to learn which ones matter).
"""

import os
import pathlib
import shlex
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import gitsafe  # noqa: E402
import sandbox  # noqa: E402

TOP = pathlib.Path(sys.argv[1]).resolve() / "hostile"
shutil.rmtree(TOP, ignore_errors=True)
TOP.mkdir(parents=True)
MARK, BIN = TOP / "ran.txt", TOP / "bin"
BIN.mkdir()
ME = {"GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com", "GIT_COMMITTER_NAME": "x",
      "GIT_COMMITTER_EMAIL": "x@example.com"}


def sh(*argv, cwd, **env):
    return subprocess.run(argv, cwd=cwd, env=os.environ | ME | env, capture_output=True, text=True,
                          errors="replace", stdin=subprocess.DEVNULL, timeout=60)


def program(name, body="cat"):
    path = BIN / name
    path.write_text(f"#!/bin/sh\necho {name} >> {MARK}\n{body}\n")
    path.chmod(0o755)
    return str(path)


def build(owner, ws):
    owner.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=owner)
    (owner / "a.txt").write_text("one\n")
    sh("git", "add", "-A", cwd=owner)
    sh("git", "commit", "-qm", "base", cwd=owner)
    sh("git", "clone", "-q", "--no-hardlinks", str(owner), str(ws), cwd=TOP)
    sh("git", "switch", "-qc", "work", cwd=ws)
    (ws / "a.txt").write_text("one\ntwo\n")
    (ws / ".gitattributes").write_text("*.txt filter=evil diff=evil merge=evil\n*.md filter=evilproc\n")
    (ws / ".gitmodules").write_text('[submodule "s"]\n\tpath = s\n\turl = ./s\n\tupdate = none\n')
    sh("git", "add", "-A", cwd=ws)
    sh("git", "commit", "-qm", "work", cwd=ws)
    head = sh("git", "rev-parse", "HEAD", cwd=ws).stdout.strip()
    # Left uncommitted, so that status has to compare content.
    (ws / "a.txt").write_text("one\nTWO\n")
    (ws / "b.md").write_text("new\n")
    # A nested repository with its own hostile settings.
    sub = ws / "s"
    sub.mkdir()
    sh("git", "init", "-q", cwd=sub)
    sh("git", "commit", "-q", "--allow-empty", "-m", "s", cwd=sub)
    sh("git", "config", "core.fsmonitor", program("submodule-fsmonitor", "exit 1"), cwd=sub)
    sh("git", "config", "core.hooksPath", str(TOP / "hooks"), cwd=sub)
    settings = {
        "core.fsmonitor": program("core.fsmonitor", "exit 1"),
        "core.hooksPath": str(TOP / "hooks"),
        "core.pager": program("core.pager"),
        "core.editor": program("core.editor"),
        "core.sshCommand": program("core.sshCommand", "exit 1"),
        "core.askPass": program("core.askPass"),
        "core.gitProxy": program("core.gitProxy", "exit 1"),
        "core.alternateRefsCommand": program("core.alternateRefsCommand", "exit 0"),
        "sequence.editor": program("sequence.editor"),
        "credential.helper": program("credential.helper"),
        "diff.external": program("diff.external"),
        "diff.evil.textconv": program("diff.textconv", 'cat "$1"'),
        "diff.evil.command": program("diff.command"),
        "merge.evil.driver": program("merge.driver"),
        "filter.evil.clean": program("filter.clean"),
        "filter.evil.smudge": program("filter.smudge"),
        "filter.evilproc.process": program("filter.process", "exit 1"),
        "gpg.program": program("gpg.program", "exit 1"),
        "commit.gpgSign": "true",
        "log.showSignature": "true",
        "uploadpack.packObjectsHook": program("uploadpack.packObjectsHook", 'exec "$@"'),
        "alias.status": "!" + program("alias.status"),
        "gc.auto": "1",
        "gc.recentObjectsHook": program("gc.recentObjectsHook", "exit 0"),
        "extensions.partialClone": "evil",
        "remote.evil.url": "ext::" + program("remote.ext", "exit 1"),
        "remote.evil.promisor": "true",
        "remote.evil.uploadpack": program("remote.uploadpack", "exit 1"),
        "protocol.ext.allow": "always",
        "remote.evil.vcs": "ext",
        "submodule.s.update": "!" + program("submodule.update"),
        "submodule.s.active": "true",
        "submodule.recurse": "true",
        "status.submoduleSummary": "true",
        "diff.submodule": "log",
        "fetch.recurseSubmodules": "true",
    }
    (TOP / "hooks").mkdir(exist_ok=True)
    known = ("applypatch-msg pre-applypatch post-applypatch pre-commit pre-merge-commit "
             "prepare-commit-msg commit-msg post-commit pre-rebase post-checkout post-merge "
             "pre-push pre-receive update proc-receive post-receive post-update "
             "reference-transaction push-to-checkout pre-auto-gc post-rewrite sendemail-validate "
             "fsmonitor-watchman post-index-change").split()
    for name in known:
        for folder in (TOP / "hooks", ws / ".git" / "hooks"):
            folder.mkdir(exist_ok=True)
            shutil.copy(program(f"hook.{name}", "exit 0"), folder / name)
    for key, value in settings.items():
        done = sh("git", "config", key, value, cwd=ws)
        if done.returncode:
            print("could not set", key, done.stderr.strip())
    # A missing object, so that a promisor remote would be asked for it.
    blob = sh("git", "-c", "core.fsmonitor=false", "rev-parse", f"{head}:.gitmodules", cwd=ws)
    missing = ws / ".git" / "objects" / blob.stdout[:2] / blob.stdout.strip()[2:]
    return missing


def ran():
    names = sorted(set(MARK.read_text().split())) if MARK.exists() else []
    MARK.unlink(missing_ok=True)
    return names


owner, ws = TOP / "owner", TOP / "ws"
missing = build(owner, ws)
ran()
REF = "refs/vigil/delegations/x"


def dirty():
    """Same size, new time: git has to read the content, and so to run the filters."""
    sh("git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "reset", "-q", "HEAD",
       cwd=ws)
    dirty.count += 1
    (ws / "a.txt").write_text(f"one\nTW{dirty.count % 10}\n")
    (ws / "b.md").write_text(f"new {dirty.count % 10}\n")


dirty.count = 0
print("== plain git, inside the workspace or fetching from it")
for label, argv, cwd in (
    ("status", ["git", "status", "--porcelain"], ws),
    ("diff", ["git", "diff"], ws),
    ("diff --numstat", ["git", "diff", "--numstat", "HEAD~1", "HEAD"], ws),
    ("log -1 -p", ["git", "log", "-1", "-p"], ws),
    ("rev-parse HEAD", ["git", "rev-parse", "HEAD"], ws),
    ("add -A", ["git", "add", "-A"], ws),
    ("commit", ["git", "commit", "-m", "x"], ws),
    ("fetch from the owner's side", ["git", "fetch", str(ws), "+refs/heads/work:refs/heads/plain"],
     owner),
):
    dirty()
    ran()
    done = sh(*argv, cwd=cwd)
    print(f"{label:30} exit {done.returncode:3}  {ran()}")

print("== overrides only, still using the workspace's own config")
for label, args in (("status", ["status", "--porcelain"]),
                    ("status, no submodules", ["status", "--porcelain", "--ignore-submodules=all"]),
                    ("diff", ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all"])):
    dirty()
    ran()
    done = gitsafe.git(args, cwd=ws, check=False)
    print(f"{label:30} exit {done.returncode:3}  {ran()}")

print("== gitsafe as the runner uses it")
base = sh("git", "rev-parse", "main", cwd=owner).stdout.strip()
gitsafe.fetch(owner, ws, "work", REF)
print("fetch      ", ran())
print("measure    ", gitsafe.measure(owner, base, REF), ran())
print("left_behind", gitsafe.left_behind(owner, ws, REF), ran())
gitsafe.git(["branch", "--no-track", "delegate/x", REF], cwd=owner)
print("take       ", ran())
gitsafe.git(["update-ref", "-d", REF], cwd=owner)
print("discard    ", ran())

print("== an object is missing, and a promisor remote names a program")
keep = missing.read_bytes()
missing.unlink()
sh("git", "branch", "-D", "delegate/x", "plain", cwd=owner)
sh("git", "reflog", "expire", "--expire=now", "--all", cwd=owner)
sh("git", "gc", "-q", "--prune=now", cwd=owner)
saved = gitsafe.env
for remote in ("ext url", "local path with its own uploadpack"):
    if remote != "ext url":
        sh("git", "config", "--unset", "remote.evil.vcs", cwd=ws)
        sh("git", "config", "remote.evil.url", str(owner), cwd=ws)
    ran()
    done = sh("git", "fetch", str(ws), "+refs/heads/work:refs/heads/plain", cwd=owner)
    print(f"{remote}: plain fetch exit {done.returncode} {ran()}")
    done = sh("git", "cat-file", "-p", "HEAD:.gitmodules", cwd=ws)
    print(f"{remote}: plain cat-file in the workspace exit {done.returncode} {ran()}")
    for lazy in ("1", None, "0"):
        for protocols in ("blocked", "open"):
            def env(lazy=lazy, protocols=protocols):
                out = saved() | {"GIT_NO_LAZY_FETCH": lazy or ""}
                if lazy is None:
                    del out["GIT_NO_LAZY_FETCH"]
                if protocols == "open":
                    del out["GIT_ALLOW_PROTOCOL"]
                return out
            gitsafe.env = env
            held = dict(gitsafe.OVERRIDES)
            if protocols == "open":
                gitsafe.OVERRIDES["protocol.allow"] = "always"
            try:
                gitsafe.fetch(owner, ws, "work", REF)
                word = "fetched"
            except subprocess.CalledProcessError:
                word = "refused"
            print(f"{remote}: GIT_NO_LAZY_FETCH={lazy} protocols {protocols}: {word} {ran()}")
            gitsafe.OVERRIDES = held
gitsafe.env = saved
missing.write_bytes(keep)

print("== the workspace borrows objects from another repository (no program, but a leak)")
private = TOP / "private"
private.mkdir()
sh("git", "init", "-q", "-b", "main", cwd=private)
(private / "p.txt").write_text("PRIVATE SENTINEL\n")
sh("git", "add", "-A", cwd=private)
sh("git", "commit", "-qm", "private", cwd=private)
secret = sh("git", "rev-parse", "HEAD", cwd=private).stdout.strip()
real = sh("git", "-c", "core.fsmonitor=false", "rev-parse", "HEAD", cwd=ws).stdout.strip()
(ws / ".git/objects/info/alternates").write_text(f"{private}/.git/objects\n")
(ws / ".git/refs/heads/work").write_text(secret + "\n")
gitsafe.fetch(owner, ws, "work", "refs/vigil/leak")
print("host upload-pack:", repr(gitsafe.git(["show", "refs/vigil/leak:p.txt"], cwd=owner).stdout))
gitsafe.git(["update-ref", "-d", "refs/vigil/leak"], cwd=owner)
sh("git", "gc", "-q", "--prune=now", cwd=owner)
if sandbox.BWRAP:
    pack = shlex.join(sandbox.wrap(["git", "upload-pack"], ws, "git", gitsafe.env()))
    try:
        gitsafe.fetch(owner, ws, "work", "refs/vigil/leak", upload_pack=pack)
        print("contained upload-pack: fetched the private commit")
    except subprocess.CalledProcessError as error:
        print("contained upload-pack: refused:", error.stderr.strip().splitlines()[-1][:100])
    (ws / ".git/objects/info/alternates").unlink()
    (ws / ".git/refs/heads/work").write_text(real + "\n")
    gitsafe.fetch(owner, ws, "work", REF, upload_pack=pack)
    print("contained upload-pack on the honest branch: fetched", ran())
(ws / ".git/objects/info/alternates").unlink(missing_ok=True)
(ws / ".git/refs/heads/work").write_text(real + "\n")
gitsafe.fetch(owner, ws, "work", REF)

print("== which single defenses matter for fetch, measure, and left_behind")


def everything():
    gitsafe.fetch(owner, ws, "work", REF)
    gitsafe.measure(owner, base, REF)
    gitsafe.left_behind(owner, ws, REF)


for key in list(gitsafe.OVERRIDES):
    saved_value = gitsafe.OVERRIDES.pop(key)
    try:
        dirty()
        ran()
        everything()
    except subprocess.CalledProcessError as error:
        print("without", key, "fails:", error.stderr.strip()[:100])
    if names := ran():
        print("without", key, "ran", names)
    gitsafe.OVERRIDES[key] = saved_value
saved_all, gitsafe.OVERRIDES = gitsafe.OVERRIDES, {}
dirty()
ran()
everything()
print("without any -c override, environment only:", ran())
gitsafe.OVERRIDES = saved_all
