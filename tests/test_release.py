"""CI upkeep and release bookkeeping: pinned actions, Dependabot, the audit job, the changelog."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _jobs(text: str) -> dict[str, str]:
    """Each job of a workflow and its block of text (no YAML parser among the dependencies)."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_every_action_is_pinned_to_a_commit_with_its_version() -> None:
    uses = [
        line.strip()
        for workflow in WORKFLOWS
        for line in workflow.read_text().splitlines()
        if re.match(r"\s*(- )?uses:", line)
    ]
    assert uses
    pinned = re.compile(r"(- )?uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+")
    assert [line for line in uses if not pinned.fullmatch(line)] == []


def test_ci_runs_weekly_and_by_hand_with_read_only_permissions() -> None:
    text = CI.read_text()
    assert re.search(r"^  schedule:\n(    #.*\n)*    - cron: ", text, re.MULTILINE)
    assert re.search(r"^  workflow_dispatch:$", text, re.MULTILINE)
    assert re.search(r"^permissions:\n  contents: read\n(?!  )", text, re.MULTILINE)


def test_every_job_has_a_timeout() -> None:
    jobs = _jobs(CI.read_text())
    assert set(jobs) == {"gate", "ebuild-syntax", "release", "audit", "privacy"}
    for name, block in jobs.items():
        assert re.search(r"^    timeout-minutes: \d+$", block, re.MULTILINE), name


def test_audit_checks_the_runtime_install_and_ignores_nothing() -> None:
    audit = _jobs(CI.read_text())["audit"]
    assert "[dev]" not in audit
    assert "--path" in audit
    assert "--ignore-vuln" not in audit
    assert "continue-on-error" not in audit


def test_dependabot_updates_only_the_actions_weekly_in_one_group() -> None:
    text = (ROOT / ".github" / "dependabot.yml").read_text()
    settings = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert re.findall(r"package-ecosystem: (\S+)", settings) == ["github-actions"]
    assert "interval: weekly" in settings
    assert 'patterns: ["*"]' in settings


def test_changelog_has_a_section_for_the_version() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    headings = re.findall(r"^## (.*)$", (ROOT / "CHANGELOG.md").read_text(), re.MULTILINE)
    assert headings[0] == "[Unreleased]"
    assert re.fullmatch(rf"\[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}", headings[1])
