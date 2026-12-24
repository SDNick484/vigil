"""The scrubber for free text that leaves the machine (`vigil.push`): a home folder path becomes
`~`, and text that looks like a credential becomes `MARKER`.

`scrub` is a pure function of the text and the home path. It recognizes only shapes (known key
prefixes, private key headers, and long random-looking tokens), so it lowers the risk of sending a
secret and cannot make free text safe: a short or worded password passes.

Every match is longer than what replaces it, so scrubbed text is never longer than the text, and
scrubbing it again changes nothing.
"""

import math
import re
from collections import Counter

MARKER = "[redacted]"

_PRIVATE_KEY = re.compile(
    # From the header to the footer, or to the end of the text: a cut snippet has no footer.
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
    r".*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    re.DOTALL,
)

# Each needs enough after the prefix to be longer than MARKER, and to leave prose such as
# "sk-learn" or "npm_config_cache" alone.
_PREFIXED = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-(?=[A-Za-z_-]{0,200}[0-9])[A-Za-z0-9_-]{16,}"  # OpenAI and Anthropic
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"  # Stripe
    r"|whsec_[A-Za-z0-9]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"  # GitHub
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}"  # GitLab
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"  # AWS access key id
    r"|AIza[A-Za-z0-9_-]{30,}"  # Google API key
    r"|ya29\.[A-Za-z0-9_-]{20,}"  # Google access token
    r"|xox[abeoprs]-[A-Za-z0-9-]{10,}"  # Slack
    r"|hf_[A-Za-z0-9]{20,}"  # Hugging Face
    r"|npm_[A-Za-z0-9]{20,}"
    r"|pypi-AgE[A-Za-z0-9_-]{16,}"
    r"|SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"  # SendGrid
    r"|shp(?:at|ca|pa|ss)_[a-fA-F0-9]{16,}"  # Shopify
    r"|dop_v1_[a-f0-9]{32,}"  # DigitalOcean
    r"|tskey-[A-Za-z0-9-]{12,}"  # Tailscale
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"  # a JSON Web Token
    r")"
)

# A key cut short by the index's own limit (it ends a cut field with an ellipsis).
_PREFIXED_CUT = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:sk-|gh[pousr]_|github_pat_|glpat-|AKIA|ASIA|AIza|xox[abeoprs]-|eyJ)"
    r"[A-Za-z0-9_.-]{8,}(?=…)"
)

_TOKEN = re.compile(r"[A-Za-z0-9+/_-]{32,}={0,2}")
_HEX = re.compile(r"[0-9a-fA-F]+")
_GIT_COMMIT_LENGTH = 40
_MIN_ENTROPY = 3.8
"""Bits per character. 32 random base64 characters have about 4.5."""
_MIN_CLASS_CHANGES = 0.4
"""Share of neighboring letters and digits that differ in class (lower, upper, digit): about 0.6
in a random token, and under 0.3 in names made of words, such as `MyHandlerV2`."""


def _entropy(token: str) -> float:
    return -sum(n / len(token) * math.log2(n / len(token)) for n in Counter(token).values())


def _random_looking(token: str) -> bool:
    """Whether `token` looks like a secret: hex digits (but for the length of a git commit id), or
    mixed case and digits in no order that words would give. A UUID is neither."""
    if len(token) < 32:
        return False
    if _HEX.fullmatch(token):
        return len(token) != _GIT_COMMIT_LENGTH and not token.isdigit() and not token.isalpha()
    classes = [
        "a" if char.islower() else "A" if char.isupper() else "0"
        for char in token
        if char.isalnum()
    ]
    if set(classes) != {"a", "A", "0"}:
        return False
    changes = sum(left != right for left, right in zip(classes, classes[1:], strict=False))
    return changes >= _MIN_CLASS_CHANGES * (len(classes) - 1) and _entropy(token) >= _MIN_ENTROPY


def _token(match: re.Match[str]) -> str:
    """The replacement for a long run of token characters: the segments of it (a path or an
    address) that are tokens by themselves, else the whole run (a secret with `/` in it)."""
    run = match.group()
    parts = run.split("/")
    if any(map(_random_looking, parts)):
        return "/".join(MARKER if _random_looking(part) else part for part in parts)
    return MARKER if _random_looking(run) else run


def _home_patterns(home: str) -> list[re.Pattern[str]]:
    """`home` as a path, and as Claude Code writes it in a transcript folder's name (every other
    character than a letter or digit as `-`)."""
    home = home.rstrip("/")
    if not home:
        return []  # no home, or `/`
    encoded = re.sub(r"[^A-Za-z0-9]", "-", home)
    return [
        # Not inside a longer path or name: under `/srv`, or with `-old` after it, is another folder.
        re.compile(rf"(?<![A-Za-z0-9_.~-]){re.escape(home)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"),
        # Only as a path component: `/root` must not turn "non-root" into "non~".
        re.compile(rf"(?<=/){re.escape(encoded)}(?![A-Za-z0-9])"),
    ]


def scrub(text: str, home: str) -> str:
    """`text` with `home` (an absolute path) as `~` and what looks like a credential as
    `MARKER`."""
    homes = _home_patterns(home)
    while True:
        result = text
        for pattern in homes:
            result = pattern.sub("~", result)
        result = _PRIVATE_KEY.sub(MARKER, result)
        result = _PREFIXED.sub(MARKER, result)
        result = _PREFIXED_CUT.sub(MARKER, result)
        result = _TOKEN.sub(_token, result)
        if result == text:  # a replacement can give its neighbor a new boundary
            return result
        text = result


def keep_marker_whole(text: str, limit: int) -> str:
    """`text`, cut before a `MARKER` that a cut to `limit` characters would split; else `text` as
    it is, however long (the reader cuts it)."""
    for start in range(max(0, limit - len(MARKER) + 1), limit):
        if len(text) > limit and text.startswith(MARKER, start):
            return text[:start]
    return text
