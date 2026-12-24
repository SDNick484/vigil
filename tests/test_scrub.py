"""The scrubber (`vigil.scrub`). Every key here is made up and joined from parts at run time, so
that no file holds one."""

import random
import string

import pytest

from vigil.scrub import MARKER, keep_marker_whole, scrub

HOME = "/home/user"
FILLER = "a1B2c3D4" * 8


def made_up(prefix: str, length: int = 36) -> str:
    return prefix + FILLER[:length]


def random_token(rng: random.Random, length: int) -> str:
    return "".join(rng.choices(string.ascii_letters + string.digits, k=length))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see /home/user/src/app.py for it", "see ~/src/app.py for it"),
        ("my home is " + HOME + ".", "my home is ~."),
        ("cd /home/user && ls", "cd ~ && ls"),
        ("open file:///home/user/notes", "open file://~/notes"),
        ("PATH=/home/user/bin:/home/user/go", "PATH=~/bin:~/go"),
        (
            "/home/user/.claude/projects/-home-user-src-app/x.jsonl",
            "~/.claude/projects/~-src-app/x.jsonl",
        ),
    ],
)
def test_home_becomes_tilde(text: str, expected: str) -> None:
    assert scrub(text, HOME) == expected


@pytest.mark.parametrize(
    "text",
    [
        HOME + "x/src",
        "/srv" + HOME,
        HOME + "-old",
        HOME + ".bak",
        "the " + HOME.replace("/", "-") + " flag",
    ],
)
def test_other_folders_stay(text: str) -> None:
    assert scrub(text, HOME) == text


def test_root_home_leaves_prose() -> None:
    assert scrub("run it as non-root in /root/app", "/root") == "run it as non-root in ~/app"
    assert scrub("cd /tmp", "/") == "cd /tmp"


@pytest.mark.parametrize(
    "key",
    [
        made_up("sk" + "-"),
        made_up("sk" + "-ant-api03-"),
        made_up("sk" + "_live_", 24),
        made_up("rk" + "_test_", 24),
        made_up("wh" + "sec_", 24),
        made_up("gh" + "p_"),
        made_up("gh" + "o_"),
        made_up("gh" + "u_"),
        made_up("gh" + "s_"),
        made_up("gh" + "r_"),
        made_up("github" + "_pat_"),
        made_up("gl" + "pat-", 20),
        "AK" + "IA" + "ABCD1234" * 2,
        "AS" + "IA" + "ABCD1234" * 2,
        made_up("AI" + "za", 35),
        made_up("ya" + "29."),
        made_up("xo" + "xb-", 24),
        made_up("xo" + "xp-", 24),
        made_up("h" + "f_", 34),
        made_up("np" + "m_"),
        made_up("pypi" + "-AgE", 40),
        made_up("S" + "G.", 22) + "." + FILLER[:43],
        made_up("shp" + "at_", 0) + "0a1b2c3d" * 4,
        "dop" + "_v1_" + "0a1b2c3d" * 8,
        made_up("ts" + "key-auth-", 20),
        made_up("ey" + "J", 20) + "." + FILLER[:20] + "." + FILLER[:20],
    ],
)
def test_each_key_prefix(key: str) -> None:
    assert scrub(f"the key is {key}, keep it", HOME) == f"the key is {MARKER}, keep it"
    assert scrub(f'KEY="{key}"', HOME) == f'KEY="{MARKER}"'


def test_a_key_the_index_cut_short() -> None:
    text = "token " + "gh" + "p_" + FILLER[:9] + "…"
    assert scrub(text, HOME) == f"token {MARKER}…"


@pytest.mark.parametrize("kind", ["", "RSA ", "EC ", "OPENSSH ", "ENCRYPTED ", "PGP "])
def test_private_key_header(kind: str) -> None:
    block = " BLOCK" if kind == "PGP " else ""
    begin = "-" * 5 + "BEGIN " + kind + "PRIVATE " + "KEY" + block + "-" * 5
    end = "-" * 5 + "END " + kind + "PRIVATE " + "KEY" + block + "-" * 5
    whole = f"here:\n{begin}\nabc123\n{end}\nthanks"
    assert scrub(whole, HOME) == f"here:\n{MARKER}\nthanks"
    # A snippet cut before the footer loses everything from the header on.
    assert scrub(f"here: {begin}\nabc123", HOME) == f"here: {MARKER}"


def test_long_random_tokens() -> None:
    rng = random.Random(1)
    for length in (32, 40, 48, 64):
        tokens = [random_token(rng, length) for _ in range(200)]
        missed = [
            token for token in tokens if scrub(f"use {token} now", HOME) != f"use {MARKER} now"
        ]
        assert len(missed) <= 4, f"{len(missed)} of 200 of length {length} passed"


def test_long_hex_and_base64_tokens() -> None:
    hex64 = "0a1b2c3d" * 8
    base64 = "aB3+xY9/kL2m" * 3 + "Qp7="
    assert scrub(f"{hex64} and {base64}", HOME) == f"{MARKER} and {MARKER}"
    token = random_token(random.Random(2), 40)
    assert (
        scrub(f"https://example.com/reset/{token}", HOME) == f"https://example.com/reset/{MARKER}"
    )


@pytest.mark.parametrize(
    "text",
    [
        "Fix the flaky test in the watcher, then run the gate again.",
        "Please ask-me-anything about sk-learn, npm_config_cache, or hf_hub_download.",
        "Session 11111111-1111-4111-8111-111111111111 continued it.",
        "Commit " + "0123456789abcdef" * 2 + "01234567" + " broke the build.",
        "See src/vigil/web/templates/partials/session_list_of_projects.html please",
        "test_uninstall_removes_the_venv_and_the_link_only",
        "AbstractSingletonProxyFactoryBeanConfigurationV2Test",
        "https://github.com/SDNick484/vigil/pull/127/files",
        "claude-haiku-4-5-20251001 on branch claude/vigil-share-scrubber",
        "The password policy says BEGIN with a capital; the PRIVATE KEY stays at home.",
        "-" * 80,
        "1234567890" * 5,
        "",
    ],
)
def test_prose_is_unchanged(text: str) -> None:
    assert scrub(text, HOME) == text


def test_scrubbing_is_idempotent_and_never_longer() -> None:
    rng = random.Random(3)
    pieces = [
        "/home/user", "/home/user/", "-home-user", "/", " ", "~", ".", "-", "_", "=", "…", "[", "]",
        "word", "gh" + "p_", "sk" + "-", "AK" + "IA", "ey" + "J", "-" * 5 + "BEGIN ",
        "PRIVATE " + "KEY" + "-" * 5, MARKER, FILLER[:8], "0a1b2c3d" * 4,
    ]  # fmt: skip
    changed = 0
    for _ in range(600):
        text = "".join(
            rng.choice(pieces) if rng.random() < 0.8 else random_token(rng, rng.randint(1, 40))
            for _ in range(rng.randint(1, 14))
        )
        once = scrub(text, HOME)
        assert scrub(once, HOME) == once, repr(text)
        assert len(once) <= len(text), repr(text)
        changed += once != text
    assert changed > 100  # the generator does reach the patterns


def test_a_cut_never_splits_a_marker() -> None:
    for before in range(480, 510):
        text = "x" * before + MARKER + "y" * 20
        result = keep_marker_whole(text, 500)[:500]  # as the hub cuts it
        assert result.count("[") == result.count(MARKER)
    assert keep_marker_whole("short", 500) == "short"
    assert keep_marker_whole("x" * 600, 500) == "x" * 600
