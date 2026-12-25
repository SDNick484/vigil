"""What a session waits for from a person (`WaitingOn`), in words, for any harness."""

from vigil.index.queries import WaitingOn

NEEDS_YOU: frozenset[WaitingOn] = frozenset({"permission", "question"})
"""The labels that mean a session is stopped until a person acts (a finished turn, `reply`, is
the normal resting state)."""

LABELS: dict[WaitingOn, str] = {
    "permission": "needs permission",
    "question": "asked a question",
    "reply": "waiting for your reply",
}
"""What the pages say for each label."""


def needs_you(label: WaitingOn | None) -> bool:
    """Whether `label` means the session is stopped until a person acts."""
    return label in NEEDS_YOU
