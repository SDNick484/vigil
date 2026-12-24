"""scripts/privacy_check.py: built-in patterns, the private list, and what a finding may print.

Every value that the check itself would flag is put together from pieces, so that this file
passes the check it tests.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "privacy_check.py"

LAN = "192." + "168.1.20"
MAIL = "someone@" + "gmail.com"
HOME = "/home/" + "realperson/src"
NOREPLY = "dev@users.noreply.github.com"


def git(repo: Path, *args: str, email: str = NOREPLY) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Dev", "-c", f"user.email={email}", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def repo_with(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    return repo


def check(
    repo: Path, tmp_path: Path, *args: str, terms: str = ""
) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin", "XDG_CONFIG_HOME": str(tmp_path / "no-config")}
    if terms:
        env["PRIVACY_LIST"] = terms
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=repo, env=env, capture_output=True, text=True
    )


def test_clean_tree_passes(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": "cwd is /home/user/src/app at 192.0.2.7\n"})
    done = check(repo, tmp_path)
    assert done.returncode == 0, done.stdout
    assert "built-in patterns only" in done.stderr


def test_builtin_patterns_are_found_with_file_and_line(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": f"ok\nhost {LAN}\nmail {MAIL}\npath {HOME}\n"})
    done = check(repo, tmp_path)
    assert done.returncode == 1
    assert done.stdout.splitlines() == [
        "a.txt:2: private LAN address",
        "a.txt:3: personal mail address",
        "a.txt:4: home directory",
    ]


def test_a_listed_term_is_reported_by_number_and_never_printed(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": "first line\nZebediah was here\n"})
    done = check(repo, tmp_path, terms="Quillon\nZebediah")
    assert done.returncode == 1
    assert done.stdout.strip() == "a.txt:2: PRIVACY_LIST term #2"
    assert "Zebediah" not in done.stdout + done.stderr


def test_a_capitalised_term_matches_that_spelling_only_and_whole_words(tmp_path: Path) -> None:
    text = "the sky is azure\nAzureish\nlowercase HOSTY.example\n"
    repo = repo_with(tmp_path, {"a.txt": text})
    done = check(repo, tmp_path, terms="Azure,hosty")
    assert done.stdout.splitlines() == ["a.txt:3: PRIVACY_LIST term #2"]


def test_unless_lets_a_placeholder_pair_through(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"pair.txt": "Zed sends to Yan\n", "alone.txt": "Zed alone\n"})
    done = check(repo, tmp_path, terms="Zed|unless=Yan")
    assert done.stdout.splitlines() == ["alone.txt:1: PRIVACY_LIST term #1"]


def test_the_list_may_be_a_file_path(tmp_path: Path) -> None:
    listing = tmp_path / "terms"
    listing.write_text("# comment\nZebediah\n", encoding="utf-8")
    repo = repo_with(tmp_path, {"a.txt": "Zebediah\n"})
    assert check(repo, tmp_path, terms=str(listing)).returncode == 1


def test_marker_skips_a_line(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": f"host {LAN}  # privacy-ok: documented example\n"})
    assert check(repo, tmp_path).returncode == 0


def test_staged_scans_only_added_lines(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": f"old {LAN}\n"})
    git(repo, "commit", "-qm", "init")
    (repo / "a.txt").write_text(f"old {LAN}\nnew line\n{MAIL}\n", encoding="utf-8")
    git(repo, "add", "-A")
    done = check(repo, tmp_path, "--staged")
    assert done.stdout.splitlines() == ["a.txt:3: personal mail address"]


def test_range_scans_added_lines_messages_and_identities(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": "base\n"})
    git(repo, "commit", "-qm", "init")
    git(repo, "checkout", "-qb", "work")
    (repo / "b.txt").write_text(f"{HOME}\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "feat: add b\n\nZebediah asked for it", email=MAIL)
    done = check(repo, tmp_path, "--range", "main..work", terms="Zebediah")
    lines = done.stdout.splitlines()
    assert "b.txt:1: home directory" in lines
    assert sum("author address is not a noreply address" in line for line in lines) == 1
    assert sum("committer address is not a noreply address" in line for line in lines) == 1
    assert any(line.endswith("message:3: PRIVACY_LIST term #1") for line in lines)
    assert MAIL not in done.stdout


def test_range_passes_for_noreply_commits(tmp_path: Path) -> None:
    repo = repo_with(tmp_path, {"a.txt": "base\n"})
    git(repo, "commit", "-qm", "init")
    git(repo, "checkout", "-qb", "work")
    (repo / "b.txt").write_text("fine\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "feat: add b")
    assert check(repo, tmp_path, "--range", "main..work").returncode == 0
