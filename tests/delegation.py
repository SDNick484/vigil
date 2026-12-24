"""What the tests of `vigil.delegate` share: git with a fixed environment, an owner's repository,
and the one confinement that confines nothing."""

import functools
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from vigil.delegate.gitsafe import Confinement
from vigil.delegate.workspace import Delegation, Delegations, Work
from vigil.fleet.audit import AuditLog
from vigil.fleet.store import open_store


class UnconfinedForTests:
    """The serving side of a fetch, run with everything the test can read. No code under `src/` may
    have one: `test_delegate_workspace.py` looks."""

    def wrap(self, argv: Sequence[str], workspace: Path, workspace_fd: int) -> Sequence[str]:
        return argv


@dataclass(frozen=True)
class Desk:
    """`home` is the empty home folder of every git command a test runs itself."""

    home: Path
    owner: Path
    data: Path

    @property
    def delegations(self) -> Delegations:
        return Delegations(self.data)

    @property
    def audit(self) -> AuditLog:
        return AuditLog(functools.partial(open_store, self.data / "fleet.db"), "desk", emit=False)

    def run(
        self, *args: str, cwd: Path, check: bool = True, stdin: str = "", **env: str
    ) -> subprocess.CompletedProcess[str]:
        """Plain git, as someone would type it, with nobody's configuration but the repository's."""
        fixed = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CEILING_DIRECTORIES": str(self.home.parent),
            "GIT_AUTHOR_NAME": "Alex",
            "GIT_AUTHOR_EMAIL": "alex@example.com",
            "GIT_COMMITTER_NAME": "Alex",
            "GIT_COMMITTER_EMAIL": "alex@example.com",
        }
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=fixed | env,
            input=stdin,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
            check=check,
        )

    def git(self, *args: str, cwd: Path | None = None) -> str:
        """The same, in the owner's repository unless told otherwise. It must succeed."""
        return self.run(*args, cwd=cwd or self.owner).stdout.strip()

    def repository(self, path: Path, files: dict[str, str]) -> Path:
        """A new repository with one commit."""
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "main", "--template=", cwd=path)
        self.commit(path, files, "base")
        return path

    def commit(self, repo: Path, files: dict[str, str], message: str = "work") -> str:
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        self.git("add", "-A", cwd=repo)
        self.git("commit", "-q", "-m", message, cwd=repo)
        return self.git("rev-parse", "HEAD", cwd=repo)

    def refs(self, repo: Path | None = None) -> dict[str, str]:
        listed = self.git("for-each-ref", "--format=%(refname) %(objectname)", cwd=repo)
        return dict(line.split(" ") for line in listed.splitlines())

    def objects(self) -> set[str]:
        """Every object in the owner's repository, whether something leads to it or not."""
        return set(
            self.git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
        )

    def create(self, revision: str = "HEAD") -> tuple[Delegation, Path]:
        """A delegation and its workspace."""
        made = self.delegations.create(self.owner, revision, allowed=[self.owner])
        return made, self.delegations.path(made.id)

    def fetch(self, made: Delegation, confinement: Confinement | None = None) -> Work:
        return self.delegations.fetch(
            made.id,
            confinement or UnconfinedForTests(),
            audit=self.audit,
            actor="cli",
            policy="p",
        )

    def take(self, made: Delegation) -> str:
        return self.delegations.take(made.id, audit=self.audit, actor="cli", policy="p")

    def discard(self, made: Delegation) -> None:
        self.delegations.discard(made.id, audit=self.audit, actor="cli", policy="p")


def make_desk(top: Path) -> Desk:
    # A real path: pytest's own may lead through a symlink.
    top = top.resolve()
    (top / "home").mkdir()
    desk = Desk(top / "home", top / "owner", top / "data")
    desk.repository(desk.owner, {"a.txt": "one\n", "src/app.py": "print()\n"})
    return desk
