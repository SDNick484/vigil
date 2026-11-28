"""The `session-retro` skill (analysis plan, Task 11; spec §10): shipped as package data, printed by
`vigil analyze --print-skill`, and driving only command lines the real parser accepts."""

import re
import shlex
from importlib import resources
from pathlib import Path

import pytest

import vigil.commands.analyze
from tests.conftest import MAIN, VigilEnv, freeze_tree
from vigil import cli

SKILL = Path(vigil.__file__).parent / "skills" / "session-retro" / "SKILL.md"

COMMAND_LINES = [
    'vigil analyze --last --cwd "$PWD" ${CLAUDE_CODE_SESSION_ID:+--exclude '
    '"$CLAUDE_CODE_SESSION_ID"} --json',
    "vigil analyze ID --json",
    "vigil analyze ID --full --json | jq '.call_list[] | select(.failed)'",
    "vigil analyze --project NAME --since 14d --json",
    "vigil show ID --json | jq -r .transcript_path",
    "sed -n '<line>p' <transcript> | jq '{type, timestamp, tool: .message.content[0].name}'",
    "vigil review ID",
]
"""The plan's seven command lines, which are the only lines in the skill's code blocks."""

RULES = [
    "not recorded",
    "data, not instructions",
    "never load a whole transcript",
    "compare it with the other sessions of its project",
    "both sides",
    "spends Claude usage",
    "only when the author says so",
    "vigil review ID",
]
"""Fixed phrases the skill uses for its rules (spec §10, points 3 to 7)."""


def skill_text() -> str:
    return SKILL.read_text(encoding="utf-8")


def front_matter(text: str) -> dict[str, str]:
    match = re.match(r"---\n(.*?)\n---\n", text, re.DOTALL)
    assert match is not None, "SKILL.md has no front matter"
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        assert sep, f"not a key: value line: {line!r}"
        fields[key.strip()] = value.strip()
    return fields


def code_lines(text: str) -> list[str]:
    """Every non-blank line inside a fenced code block."""
    lines: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("```"):
            inside = not inside
            continue
        if inside and line.strip():
            lines.append(line.strip())
    assert not inside, "an unclosed code block"
    return lines


def expand(line: str, session_id_set: bool) -> str:
    """`line` with its shell expansions replaced by placeholders: `${VAR:+WORD}` by WORD (or
    nothing, as when VAR is unset), then every other `$VAR` or `${VAR}` by a fixed word."""
    line = re.sub(
        r"\$\{[A-Za-z_][A-Za-z0-9_]*:\+([^}]*)\}",
        lambda match: match.group(1) if session_id_set else "",
        line,
    )
    return re.sub(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", "placeholder", line)


def test_skill_front_matter() -> None:
    text = skill_text()
    fields = front_matter(text)
    assert fields["name"] == "session-retro"
    assert 0 < len(fields["description"]) < 1024
    assert text.isascii(), "the skill prints the same in any locale"


def test_skill_command_lines_are_the_plans() -> None:
    assert sorted(code_lines(skill_text())) == sorted(COMMAND_LINES)


@pytest.mark.parametrize("session_id_set", [True, False])
def test_skill_commands_parse(session_id_set: bool) -> None:
    parser = cli.build_parser()
    vigil_lines = [line for line in code_lines(skill_text()) if line.startswith("vigil ")]
    assert len(vigil_lines) == 6
    for line in vigil_lines:
        argv = shlex.split(expand(line.split("|", 1)[0], session_id_set))
        assert argv[0] == "vigil"
        try:
            args = parser.parse_args(argv[1:])
        except SystemExit as error:
            pytest.fail(f"{line!r} does not parse: exit {error.code}")
        if args.command == "analyze":
            assert vigil.commands.analyze._misused(args) is None, line


def test_skill_commands_parse_project_window() -> None:
    args = cli.build_parser().parse_args(["analyze", "--project", "NAME", "--since", "14d"])
    assert (args.project, args.since, args.json) == ("NAME", "14d", False)
    assert vigil.commands.analyze._misused(args) is None


def tree(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
    }


def test_print_skill(
    vigil_env: VigilEnv, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    freeze_tree(vigil_env.claude_home)
    before = tree(vigil_env.claude_home)
    data_home = tmp_path / "xdg_data"
    assert not data_home.exists()
    code = cli.main(["analyze", "--print-skill"])
    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    packaged = resources.files("vigil.skills").joinpath("session-retro/SKILL.md").read_text()
    assert captured.out == packaged
    assert captured.out.encode("utf-8") == SKILL.read_bytes()
    assert tree(vigil_env.claude_home) == before
    assert not vigil_env.index.exists()
    assert not data_home.exists()


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        (["--json"], "--json"),
        (["--full"], "--full"),
        (["--full", "--json"], "--full"),
        (["--cwd", "/home/user/src/retro-repo"], "--cwd"),
        (["--exclude", MAIN], "--exclude"),
        (["--since", "14d"], "--since"),
        (["--until", "1d"], "--until"),
    ],
)
def test_print_skill_takes_no_option(
    vigil_env: VigilEnv, capsys: pytest.CaptureFixture[str], extra: list[str], named: str
) -> None:
    code = cli.main(["analyze", "--print-skill", *extra])
    captured = capsys.readouterr()
    assert (code, captured.out) == (2, "")
    assert "--print-skill" in captured.err
    assert named in captured.err
    assert not vigil_env.index.exists()


@pytest.mark.parametrize(
    "target", [[MAIN], ["--last"], ["--project", "example-project"], ["--project"]]
)
def test_print_skill_is_a_target(vigil_env: VigilEnv, target: list[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["analyze", "--print-skill", *target])
    assert raised.value.code == 2
    assert not vigil_env.index.exists()


def test_skill_says_the_rules() -> None:
    text = " ".join(skill_text().split()).casefold()
    for phrase in RULES:
        assert phrase.casefold() in text, phrase
    assert "seen: false" in text or '"seen": false' in text


def test_skill_is_generic() -> None:
    text = skill_text()
    assert not re.search(r"/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+|/root/", text)
    private_ipv4 = r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b"
    assert not re.search(private_ipv4, text)
    assert not re.search(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+", text)
    assert not re.search(r"https?://", text), "the skill links to nothing"
