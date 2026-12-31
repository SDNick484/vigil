"""The live page's script and style (`static/fleet`).

The script runs in node, which has no page to draw on: `tests/js/browser.mjs` stands in for the few
parts of a browser that it uses. What a real browser does with the drawing is not checked here."""

import contextlib
import json
import re
import shutil
import subprocess
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import vigil.web
from tests.conftest import READ, HubEnv, make_event, state_event
from vigil.fleet.events import Event
from vigil.fleet.store import append, open_store

ClientFor = Callable[..., TestClient]

FLEET = Path(vigil.web.__file__).parent / "static" / "fleet"
SCRIPTS = Path(__file__).parent / "js"
NODE = shutil.which("node")  # now: the fixtures put another PATH in place
SUITES = sorted(path.name for path in SCRIPTS.glob("*.test.mjs"))


def child(run: str, at: datetime, *, ended: datetime | None = None) -> list[Event]:
    """A subagent of `s1` that started `at`, and has just done something if it has not `ended`."""
    whose: dict[str, Any] = {"run": run, "parent_run": "s1"}
    last = (
        make_event(at=datetime.now(UTC), **whose)
        if ended is None
        else make_event(name="agent.finished", at=ended, **whose)
    )
    return [
        make_event(name="agent.started", attrs={"gen_ai.agent.name": "Explore"}, at=at, **whose),
        last,
    ]


def scenes(now: datetime) -> dict[str, Iterable[Event]]:
    """What the fleet store holds in each scene."""

    def ago(minutes: float) -> datetime:
        return now - timedelta(minutes=minutes)

    named = make_event(name="session.started", attrs={"vigil.project": "demo"}, at=ago(40))
    one = [named, state_event("s1", ago(40), "running")]
    crowd = {count: [child(f"a{n}", ago(20 - n / 10)) for n in range(count)] for count in (50, 100)}
    asks = make_event(
        name="permission.requested", attrs={"vigil.permission.id": "p1"}, at=ago(5), run="s1"
    )
    turn = make_event(
        name="turn.finished", attrs={"vigil.turn.asks": True}, at=ago(3), run="s2", session="s2"
    )
    woke = make_event(name="machine.resumed", attrs={"vigil.suspended_ms": 600_000}, at=ago(10))
    return {
        "none": [],
        "one": one,
        "eleven": [
            *one,
            state_event("s2", ago(30), "running"),
            *(event for n in range(9) for event in child(f"a{n}", ago(9 - n))),
            *(event for n in range(12) for event in child(f"f{n}", ago(35 - n), ended=ago(34 - n))),
            *(
                make_event(name=name, at=ago(at), run="g1", parent_run="a0")
                for name, at in (("agent.started", 7), ("agent.finished", 6))
            ),
            *(
                make_event(name=name, at=ago(at), run="g2", parent_run="a0")
                for name, at in (("agent.started", 5), ("agent.finished", 4))
            ),
        ],
        "needs": [*one, asks, turn, state_event("s2", ago(3), "idle")],
        "fifty": [*one, *(event for run in crowd[50] for event in run)],
        "hundred": [*one, *(event for run in crowd[100] for event in run)],
        "asleep": [*one, woke],
    }


@pytest.fixture
def workshop(tmp_path: Path, hub_env: HubEnv, hub_client_for: ClientFor) -> Path:
    """A folder with the page's scripts, the tests of them, and what vigil answers in each scene."""
    folder = tmp_path / "js"
    shutil.copytree(SCRIPTS, folder)
    (folder / "fleet").mkdir()
    for script in FLEET.glob("*.js"):
        shutil.copy(script, folder / "fleet")
    # The page loads them as modules, and node goes by this.
    (folder / "package.json").write_text('{"type": "module"}')
    answers = {}
    client = hub_client_for(READ)
    store = hub_env.data_dir / "fleet.db"
    for name, events in scenes(datetime.now(UTC)).items():
        with contextlib.closing(open_store(store)) as conn:
            with conn:
                for table in ("events", "runs", "rollups"):
                    conn.execute(f"DELETE FROM {table}")
            append(conn, events)
        lanes, needs = (client.get(f"/api/v1/{path}").json() for path in ("lanes", "needs-you"))
        # No machine pushes here, so each would be silent.
        lanes["contact"] = {}
        for item in needs["items"]:
            item["last_known"], item["known_at"] = False, None
        answers[name] = {"lanes": lanes, "needs": needs}
    (folder / "scenes.json").write_text(json.dumps(answers))
    return folder


def test_there_are_suites() -> None:
    assert SUITES == ["feed.test.mjs", "lanes.test.mjs", "page.test.mjs"]


@pytest.mark.parametrize("suite", SUITES)
def test_the_script(workshop: Path, suite: str) -> None:
    """Fails, never skips, when node is missing: CI installs it."""
    assert NODE, "node is not installed; install it to run this gate"
    done = subprocess.run(
        [NODE, "--test", "--test-reporter=tap", suite],
        cwd=workshop,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert re.search(r"^# pass [1-9]", done.stdout, re.M) and "\n# fail 0\n" in done.stdout


# The style.

LIVE_CSS = (FLEET / "live.css").read_text()


def tokens(theme: str) -> dict[str, str]:
    light, dark = re.findall(r":root \{(.*?)\}", LIVE_CSS, re.S)[:2]
    found = dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", light))
    if theme == "dark":
        found |= dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", dark))
    return found


def contrast(one: str, other: str) -> float:
    """As WCAG 2 defines it."""

    def luminance(color: str) -> float:
        parts = [int(color[at : at + 2], 16) / 255 for at in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return sum(k * c for k, c in zip((0.2126, 0.7152, 0.0722), linear, strict=True))

    dim, bright = sorted((luminance(one), luminance(other)))
    return (bright + 0.05) / (dim + 0.05)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_contrast_meets_wcag_aa(theme: str) -> None:
    color = tokens(theme)
    for text, ground in [
        ("ink", "panel"),
        ("ink", "desk"),
        ("quiet", "panel"),
        ("quiet", "desk"),
        ("ink", "seam"),  # a button under the pointer
        ("on-stop", "stop"),
        ("on-stop", "possession"),  # the same card, once it is old
    ]:
        assert contrast(color[text], color[ground]) >= 4.5, (text, ground)
    for mark in ("stop", "caution-line", "clear", "possession"):
        assert contrast(color[mark], color["panel"]) >= 3, mark


def test_red_is_for_what_needs_a_person_and_nothing_else() -> None:
    rules = re.findall(r"([^{}]+)\{([^{}]*var\(--stop\)[^{}]*)\}", LIVE_CSS)
    assert rules
    for selector, _ in rules:
        assert re.search(r"\.stop|\.maybe|#needs", selector), selector


def test_there_is_one_motion_and_a_setting_turns_it_off() -> None:
    assert re.findall(r"@keyframes (\w+)", LIVE_CSS) == ["lay"]
    assert "transition" not in LIVE_CSS
    calm = LIVE_CSS.partition("@media (prefers-reduced-motion: reduce) {")[2]
    assert re.match(r"\s*\.fresh \{ animation: none; \}", calm)
    assert re.findall(r"(\S+) \{[^}]*animation: lay", LIVE_CSS) == [".fresh"]


def test_the_focus_is_visible() -> None:
    assert re.search(r"\.live :focus-visible \{ outline: 3px solid var\(--ink\);", LIVE_CSS)
    assert "outline: none" not in LIVE_CSS and "outline: 0" not in LIVE_CSS
