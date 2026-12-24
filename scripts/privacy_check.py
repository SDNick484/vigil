#!/usr/bin/env python3
"""Keep private details out of a public repository.

Two kinds of rule:

* Built-in patterns, always on: private LAN addresses, personal mail addresses, and real home
  directories. They are safe to publish because they name no one.
* The private list, never in the repository: `PRIVACY_LIST` holds the terms themselves (one per
  line, or separated by commas) or the path of a file that does. Without it, the file
  `$XDG_CONFIG_HOME/privacy-list` is read if it exists. A term with a capital letter matches that
  spelling only; a term without one matches any case. `term|unless=other` lets a file through
  when it also holds `other` (a conventional placeholder pair).

A finding never prints the text that matched, so a CI log does not leak the list: a term is
reported by its number in the list.

    privacy_check.py                 every tracked file
    privacy_check.py --staged        the lines the index adds
    privacy_check.py --range A..B    the lines A..B adds, its commit messages and identities

A line that holds the marker `privacy-ok` is skipped. Exit status 1 when anything is found.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

MARKER = "privacy-ok"

# Names that stand in for a real login in fixtures and examples.
PLACEHOLDER_USERS = frozenset(
    {"a", "alex", "example", "jordan", "runner", "sam", "user", "username", "you"}
)

_IDENTITY_OK = re.compile(r"@users\.noreply\.github\.com$|^noreply@(github|anthropic)\.com$")


@dataclass(frozen=True)
class Rule:
    label: str
    pattern: re.Pattern[str]
    unless: re.Pattern[str] | None = None
    # When set, a match counts only if this group is not a placeholder login.
    user_group: int | None = None


@dataclass(frozen=True)
class Finding:
    where: str
    line: int
    label: str

    def __str__(self) -> str:
        return f"{self.where}:{self.line}: {self.label}"


BUILTIN: tuple[Rule, ...] = (
    Rule("private LAN address", re.compile(r"(?<![0-9.])192\.168\.[0-9]")),
    Rule("personal mail address", re.compile(r"[A-Za-z0-9._%+-]+@gmail\.com", re.IGNORECASE)),
    Rule("home directory", re.compile(r"/home/([A-Za-z0-9._-]+)"), user_group=1),
    Rule("home directory", re.compile(r"/mnt/[a-z]/Users/([A-Za-z0-9._-]+)"), user_group=1),
    Rule("home directory", re.compile(r"[A-Za-z]:\\Users\\([A-Za-z0-9._-]+)"), user_group=1),
    Rule("home directory", re.compile(r"(?<![A-Za-z0-9])-home-([a-z0-9]+)-"), user_group=1),
)


def _word(term: str) -> re.Pattern[str]:
    flags = 0 if any(c.isupper() for c in term) else re.IGNORECASE
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", flags)


def parse_terms(text: str) -> list[Rule]:
    rules: list[Rule] = []
    for raw in re.split(r"[\n,]", text):
        entry = raw.strip()
        if not entry or entry.startswith("#"):
            continue
        term, _, option = entry.partition("|")
        term = term.strip()
        unless = None
        if option.strip().startswith("unless="):
            unless = _word(option.strip().removeprefix("unless=").strip())
        if term:
            rules.append(Rule(f"PRIVACY_LIST term #{len(rules) + 1}", _word(term), unless))
    return rules


def load_terms(environ: dict[str, str]) -> list[Rule]:
    value = environ.get("PRIVACY_LIST", "").strip()
    if value:
        path = Path(value).expanduser()
        if "\n" not in value and path.is_file():
            return parse_terms(path.read_text(encoding="utf-8"))
        return parse_terms(value)
    config = Path(environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "privacy-list"
    if config.is_file():
        return parse_terms(config.read_text(encoding="utf-8"))
    return []


def _hits(rule: Rule, line: str) -> bool:
    for match in rule.pattern.finditer(line):
        if rule.user_group is None:
            return True
        if match.group(rule.user_group).lower() not in PLACEHOLDER_USERS:
            return True
    return False


def scan_lines(
    where: str, lines: Iterable[tuple[int, str]], rules: Iterable[Rule], context: str
) -> Iterator[Finding]:
    """Yield a finding for each rule a line breaks; `context` is what `unless` looks through."""
    active = [r for r in rules if r.unless is None or not r.unless.search(context)]
    for number, line in lines:
        if MARKER in line:
            continue
        for rule in active:
            if _hits(rule, line):
                yield Finding(where, number, rule.label)


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], check=True, capture_output=True)
    return done.stdout.decode("utf-8", errors="replace")


def scan_tree(rules: list[Rule]) -> Iterator[Finding]:
    for name in _git("ls-files", "-z").split("\0"):
        path = Path(name)
        if not name or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="replace")
        yield from scan_lines(name, enumerate(text.splitlines(), 1), rules, text)


_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")


def scan_diff(diff: str, rules: list[Rule]) -> Iterator[Finding]:
    """Scan the lines a unified diff adds. `unless` looks through the added lines of the file."""
    added: dict[str, list[tuple[int, str]]] = {}
    name, number = "", 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[4:].removeprefix("b/")
        elif match := _HUNK.match(line):
            number = int(match.group(1))
        elif line.startswith("+") and name != "/dev/null":
            added.setdefault(name, []).append((number, line[1:]))
            number += 1
    for where, lines in added.items():
        yield from scan_lines(where, lines, rules, "\n".join(text for _, text in lines))


def scan_commits(revs: str, rules: list[Rule]) -> Iterator[Finding]:
    for sha in _git("rev-list", revs).split():
        short = sha[:9]
        author, committer, message = _git("show", "-s", "--format=%ae%n%ce%n%B", sha).split("\n", 2)
        for role, address in (("author", author), ("committer", committer)):
            if not _IDENTITY_OK.search(address):
                yield Finding(f"commit {short}", 0, f"{role} address is not a noreply address")
        lines = list(enumerate(message.splitlines(), 1))
        yield from scan_lines(f"commit {short} message", lines, rules, message)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="scan the lines the index adds")
    mode.add_argument("--range", metavar="A..B", help="scan what a commit range adds")
    args = parser.parse_args(argv)

    terms = load_terms(dict(os.environ))
    rules = [*BUILTIN, *terms]
    if args.staged:
        found = list(scan_diff(_git("diff", "--cached", "-U0", "--no-color"), rules))
    elif args.range:
        # Three dots: what the range adds since it left its base, not the base's later changes.
        base, _, tip = args.range.partition("..")
        diff = _git("diff", "-U0", "--no-color", f"{base}...{tip.lstrip('.') or 'HEAD'}")
        found = [*scan_diff(diff, rules), *scan_commits(args.range, rules)]
    else:
        found = list(scan_tree(rules))

    for finding in found:
        print(finding)
    listed = f"{len(terms)} listed terms" if terms else "no PRIVACY_LIST (built-in patterns only)"
    print(f"privacy check: {len(found)} findings, {listed}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
