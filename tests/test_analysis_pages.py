"""The session analysis page (browser plan, Task 1): `GET /sessions/{id}/analysis` and
`GET /peers/{peer}/sessions/{id}/analysis`.

The local page runs over the handmade analysis fixtures like `tests/test_analysis_web.py`; the
peer page over the peers of `tests/test_analysis_peers.py` (its `laptop` fixture and
`hostile_report` are imported, not copied).
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import FULL, MAIN, VigilEnv, freeze_tree, thaw_tree
from tests.test_analysis_peers import Laptop, hostile_report, laptop  # noqa: F401
from tests.test_analysis_web import client  # noqa: F401
from tests.test_peers import PEER_B_HOST
from tests.test_review_store import FLAG, NUMBERS
from vigil.analysis import analyze_session
from vigil.analysis.render import count, duration
from vigil.index.db import connect
from vigil.peers import PeerHub
from vigil.review.schema import Verdict
from vigil.review.store import finish, insert_running
from vigil.web.analysis import ANALYSIS_PEER_TIMEOUT

NEWER = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

SPARSE = "7fb815ab-28b5-4123-85d0-64e6fd3b4141"
"""A real fixture session with none of the sparse records (hooks, interrupts, compactions, pull
requests, errors): `tests/test_analysis_report.py::test_seen_false_and_nulls` reads it."""


def full_report(web: TestClient, session_id: str = MAIN) -> dict[str, Any]:
    body: dict[str, Any] = web.get(
        f"/api/v1/sessions/{session_id}/analysis", params={"detail": "full"}
    ).json()
    return body


def test_session_page_sections(client: TestClient) -> None:  # noqa: F811
    report = full_report(client)
    page = client.get(f"/sessions/{MAIN}/analysis")
    assert page.status_code == 200
    for heading in (
        "Where the time went",
        "Where the tokens went",
        "Tools",
        "Subagents",
        "Compactions",
        "Interrupts",
        "Hooks",
        "Permissions",
        "Errors",
        "Pull requests",
        "Longest exchanges",
        "Verdict",
    ):
        assert f">{heading}<" in page.text, heading
    assert duration(report["time"]["active_ms"]) in page.text
    assert count(report["tools"]["calls"]) in page.text
    assert f'href="/sessions/{MAIN}"' in page.text  # back to the session


def test_session_page_figures(client: TestClient) -> None:  # noqa: F811
    report = full_report(client)
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert f"${report['reported']['cost_usd']:.2f}" in text
    assert "as Claude Code recorded it" in text and "only part of the session" in text
    assert f"{report['tokens']['main']['cache_hit_share']:.0%}" in text
    for kind in ("model_ms", "tool_ms", "idle_author_ms", "idle_background_ms"):
        assert f'style="flex-grow: {report["time"][kind]}"' in text
    for pr in report["outcomes"]["pull_requests"]:
        assert f'<a href="{pr["url"]}"' in text
    for name in report["tools"]["by_name"]:
        assert f"<td>{name}</td>" in text
    assert report["subagents"]["agents"][0]["agent_id"] in text


def test_session_page_not_recorded(client: TestClient) -> None:  # noqa: F811
    report = full_report(client, SPARSE)
    assert report["compactions"] == {"seen": False}
    page = client.get(f"/sessions/{SPARSE}/analysis")
    assert page.status_code == 200
    for section in ("compactions", "interrupts", "hooks", "errors", "pull-requests"):
        block = page.text.split(f'<section id="{section}">')[1].split("</section>")[0]
        assert "not recorded" in block, section
    assert ">0 compactions<" not in page.text
    assert report["time"]["thinking_ms"] is None
    assert "Time Claude spent thinking: <span" in page.text
    assert "not recorded</span>" in page.text


def test_session_page_line_numbers(client: TestClient) -> None:  # noqa: F811
    report = full_report(client)
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert f"line {report['tools']['slowest'][0]['line']}" in text
    assert f"line {report['compactions']['entries'][0]['line']}" in text
    assert f"line {report['exchanges']['longest'][0]['line']}" in text
    assert f"line {report['outcomes']['pull_requests'][0]['line']}" in text


def test_session_page_by_prefix_links_full_id(client: TestClient) -> None:  # noqa: F811
    page = client.get(f"/sessions/{MAIN[:8]}/analysis")
    assert page.status_code == 200 and f'href="/sessions/{MAIN}"' in page.text


def test_session_page_unknown(client: TestClient) -> None:  # noqa: F811
    page = client.get("/sessions/nope/analysis")
    assert page.status_code == 404 and "No such session" in page.text


def test_session_page_transcript_gone(client: TestClient, vigil_env: VigilEnv) -> None:  # noqa: F811
    thaw_tree(vigil_env.claude_home)
    next(vigil_env.claude_home.rglob(f"{MAIN}.jsonl")).unlink()
    freeze_tree(vigil_env.claude_home)
    page = client.get(f"/sessions/{MAIN}/analysis")
    assert page.status_code == 404 and "cannot be read" in page.text
    assert f'href="/sessions/{MAIN}"' in page.text


def test_session_page_capped_lists(client: TestClient) -> None:  # noqa: F811
    report = full_report(client)
    page = client.get(f"/sessions/{MAIN}/analysis").text
    # The full lists are folded away, with their sizes.
    assert f"<summary>Every tool call ({len(report['call_list'])})</summary>" in page
    assert f"<summary>Every exchange ({len(report['exchange_list'])})</summary>" in page
    # Nothing is folded under a cap that the list does not pass.
    assert "<summary>1 more</summary>" not in page


def test_session_page_review_block(client: TestClient) -> None:  # noqa: F811
    page = client.get(f"/sessions/{MAIN}/analysis").text
    assert f'hx-post="/sessions/{MAIN}/review"' in page and "Get the verdict" in page
    assert 'id="reviews"' in page and 'id="review-result"' in page
    assert "Run it again" not in page


def test_session_page_review_block_with_a_review(
    client: TestClient,  # noqa: F811
    vigil_env: VigilEnv,
) -> None:
    conn = connect(vigil_env.index)
    review_id = insert_running(
        conn,
        session_id=MAIN,
        machine="placeholder-host",
        numbers=NUMBERS,
        claude_version=None,
        model=None,
        created_at=NEWER,
    )
    finish(conn, review_id, suggestions=[FLAG], advice=[], cost_usd=0.5)
    older = insert_running(
        conn,
        session_id=MAIN,
        machine="placeholder-host",
        numbers=NUMBERS,
        claude_version=None,
        model=None,
        created_at=NEWER - timedelta(days=1),
    )
    finish(conn, older, suggestions=[], advice=[], cost_usd=0.1)
    conn.close()
    page = client.get(f"/sessions/{MAIN}/analysis").text
    assert "Run it again" in page and "Get the verdict" not in page
    assert f'id="review-{review_id}"' in page and f'id="review-{older}"' not in page  # the newest
    assert "Plan first" in page


def test_session_page_links_from_session_page(client: TestClient) -> None:  # noqa: F811
    assert f'href="/sessions/{MAIN}/analysis"' in client.get(f"/sessions/{MAIN}").text


def test_session_page_not_on_a_hub(hub_client_for: Callable[..., TestClient]) -> None:
    assert hub_client_for(FULL).get(f"/sessions/{MAIN}/analysis").status_code == 404


def test_session_page_shows_no_transcript_content(client: TestClient) -> None:  # noqa: F811
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert "LEAK-MARKER" not in text


@pytest.fixture
def peers(laptop: Laptop) -> Laptop:  # noqa: F811
    """`laptop` with peer-c listing no sessions (it answers whatever is in `canned`)."""
    laptop.canned[:] = [[]]
    return laptop


def serve_analysis(peers: Laptop, answer: Callable[[httpx.Request], httpx.Response]) -> None:
    """Make peer-b answer its analysis path with `answer`, and everything else as it does."""
    original = peers.network.hosts[PEER_B_HOST]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/analysis"):
            return answer(request)
        return original(request)

    peers.network.hosts[PEER_B_HOST] = handle


def test_peer_page(peers: Laptop) -> None:
    report = analyze_session(peers.analysis_home / f"{MAIN}.jsonl")
    page = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert page.status_code == 200 and "peer-b" in page.text
    assert "/projects/analysis" not in page.text  # no project link for a peer
    assert duration(report["time"]["active_ms"]) in page.text
    assert f'href="/peers/peer-b/sessions/{MAIN}"' in page.text
    # The verdict button posts to the peer's mirror.
    assert f'hx-post="/peers/peer-b/sessions/{MAIN}/review"' in page.text
    assert "Get the verdict" in page.text
    asked = [r.url.path + "?" + r.url.query.decode() for r in peers.network.to(PEER_B_HOST)]
    assert f"/api/v1/sessions/{MAIN}/analysis?detail=full" in asked


def test_peer_page_unknown_session(peers: Laptop) -> None:
    assert peers.client.get("/peers/peer-b/sessions/nope/analysis").status_code == 404
    assert peers.client.get(f"/peers/nosuch/sessions/{MAIN}/analysis").status_code == 404


def test_peer_page_escapes_hostile_report(peers: Laptop) -> None:
    sent = hostile_report(analyze_session(peers.analysis_home / f"{MAIN}.jsonl"))
    sent["tools"]["by_name"]["<script>alert(1)</script>"] = sent["tools"]["by_name"].pop("Read")
    sent["tools"]["slowest"][1]["tool"] = "<script>alert(2)</script>"
    sent["outcomes"]["pull_requests"][0]["url"] = "javascript:alert(1)"
    sent["outcomes"]["pull_requests"][0]["repository"] = "<img src=x onerror=alert(3)>"
    serve_analysis(peers, lambda request: httpx.Response(200, json=sent))
    page = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert page.status_code == 200
    text = page.text
    assert "<script>alert" not in text and "<img src=x" not in text
    assert "javascript:" not in text and "LEAK-MARKER" not in text
    assert "\x1b" not in text and "\u202e" not in text and "\u001b" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text  # shown, as text
    assert "x" * 201 not in text  # a name is cut to its cleaner's length


def test_peer_page_older_vigil(peers: Laptop) -> None:
    serve_analysis(peers, lambda request: httpx.Response(404, json={"detail": "Not Found"}))
    page = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert "runs an older vigil without analysis" in page.text
    assert "Where the time went" not in page.text


def test_peer_page_gone_session_is_not_called_older(peers: Laptop) -> None:
    """A peer's own 404 for a session it does not have keeps its reason."""
    serve_analysis(
        peers,
        lambda request: httpx.Response(404, json={"detail": "no session matches 'x'"}),
    )
    page = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert "older vigil" not in page.text and "no session matches" in page.text


def test_peer_page_timed_out(peers: Laptop) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow", request=request)

    serve_analysis(peers, slow)
    page = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert "the peer did not answer in time" in page.text


def test_peer_page_unreadable_report(peers: Laptop) -> None:
    serve_analysis(peers, lambda request: httpx.Response(200, json={"format": 99}))
    page = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert "this vigil cannot read" in page.text


def test_peer_page_timeout_used(peers: Laptop, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, float]] = []
    original = PeerHub.forward

    def spy(
        self: PeerHub, name: str, method: Any, path: str, form: Any = None, **kwargs: Any
    ) -> Any:
        asked.append((path, kwargs["timeout"]))
        return original(self, name, method, path, form, **kwargs)

    monkeypatch.setattr(PeerHub, "forward", spy)
    peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    analysis = [timeout for path, timeout in asked if "/analysis" in path]
    assert analysis == [ANALYSIS_PEER_TIMEOUT] and ANALYSIS_PEER_TIMEOUT > 10
    others = [timeout for path, timeout in asked if "/analysis" not in path]
    assert others and all(timeout < ANALYSIS_PEER_TIMEOUT for timeout in others)


# The project page (browser plan, Task 2): `GET /projects/analysis`.
import html  # noqa: E402
import re  # noqa: E402
from urllib.parse import parse_qs, urlsplit  # noqa: E402

import vigil.web.analysis_pages  # noqa: E402
from tests.test_analysis_web import REPO as KEY  # noqa: E402

THEN = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
"""A "now" that puts the analysis fixtures' sessions inside the default 14 day window."""
AWKWARD = "https://example.com/a&b/c#d e"


def project_page(web: TestClient, **params: str) -> Any:
    return web.get("/projects/analysis", params={"project": KEY, **params})


def test_project_page(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(vigil.web.analysis_pages, "_now", lambda: THEN)
    report = client.get("/api/v1/analysis", params={"project": KEY, "since": "2026-11-07"}).json()
    assert len(report["sessions"]) == 2
    page = project_page(client)
    assert page.status_code == 200
    for row in report["sessions"]:
        assert f'href="/sessions/{row["session_id"]}/analysis"' in page.text
    assert "By day" in page.text and 'name="since"' in page.text and 'value="14d"' in page.text
    assert f"<code>{KEY}</code>" in page.text
    totals = report["totals"]
    assert count(totals["turns"]["total"]) in page.text
    assert duration(totals["time"]["active_ms"]) in page.text
    for model in report["by_model"]:
        assert f"<td>{model}</td>" in page.text
    for tool in report["by_tool"]:
        assert f"<td>{tool}</td>" in page.text
    for day in report["by_day"]:
        assert f"<td>{day['date']}</td>" in page.text
    assert "Nothing was left out" in page.text


def test_project_page_window(client: TestClient) -> None:  # noqa: F811
    page = project_page(client, since="2026-11-01", until="2026-11-20")
    assert page.status_code == 200 and "2026-11-01" in page.text
    assert 'name="until" value="2026-11-20"' in page.text
    # The window is the API's: only the first session begins by 2026-11-20 10:01.
    report = client.get(
        "/api/v1/analysis",
        params={"project": KEY, "since": "2026-11-01", "until": "2026-11-20"},
    ).json()
    shown = re.findall(r'href="/sessions/([0-9a-f-]{36})/analysis"', page.text)
    assert shown == [row["session_id"] for row in report["sessions"]]


def test_project_page_bad_window(client: TestClient) -> None:  # noqa: F811
    for params in ({"since": "yesterday"}, {"since": "2026-11-20", "until": "2026-11-01"}):
        page = project_page(client, **params)
        assert page.status_code == 422 and "14d, 36h" in page.text
        assert 'role="alert"' in page.text and 'name="since"' in page.text
    garbled = project_page(client, since="<script>x</script>")
    assert garbled.status_code == 422 and "<script>x" not in garbled.text
    assert project_page(client, until="soon").status_code == 422
    assert project_page(client, since="0d").status_code == 422


def test_project_page_unknown(client: TestClient) -> None:  # noqa: F811
    page = client.get("/projects/analysis", params={"project": "nope"})
    assert page.status_code == 404 and "No such project" in page.text
    assert client.get("/projects/analysis").status_code == 404
    # A label is not a key.
    assert project_page(client, project="retro-repo").status_code == 404


def test_project_page_omitted_listed(client: TestClient, vigil_env: VigilEnv) -> None:  # noqa: F811
    thaw_tree(vigil_env.claude_home)
    next(vigil_env.claude_home.rglob(f"{MAIN}.jsonl")).unlink()
    freeze_tree(vigil_env.claude_home)
    page = project_page(client, since="2026-11-01")
    assert page.status_code == 200
    omitted = page.text.split('<section id="omitted">')[1].split("</section>")[0]
    assert f"<code>{MAIN[:8]}</code>" in omitted and "transcript cannot be read" in omitted
    assert f'href="/sessions/{MAIN}/analysis"' not in page.text


def test_project_page_truncated_note(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("vigil.analysis.project.MAX_SESSIONS", 1)
    page = project_page(client, since="2026-11-01")
    assert page.status_code == 200 and "more sessions than the report reads" in page.text
    assert len(re.findall(r'href="/sessions/[0-9a-f-]{36}/analysis"', page.text)) == 1


def test_project_page_not_recorded(client: TestClient) -> None:  # noqa: F811
    report = client.get("/api/v1/analysis", params={"project": KEY, "since": "2026-11-01"}).json()
    page = project_page(client, since="2026-11-01").text
    totals = page.split('<section id="totals">')[1].split("</section>")[0]
    for key, label in (
        ("compactions", "Compactions"),
        ("interrupts", "Interrupts"),
        ("pull_requests", "Pull requests"),
    ):
        if report["totals"][key] is None:
            assert f'<dt>{label}</dt><dd class="tabular-nums">not recorded</dd>' in totals
    rows = page.split('<section id="sessions">')[1].split("</section>")[0]
    for row in report["sessions"]:
        if row["pull_requests"] is None:
            assert "not recorded" in rows


def test_project_link_round_trips_awkward_key(
    client: TestClient,  # noqa: F811
    vigil_env: VigilEnv,
) -> None:
    conn = connect(vigil_env.index)
    conn.execute("UPDATE sessions SET project_key = ? WHERE session_id = ?", (AWKWARD, MAIN))
    conn.commit()
    conn.close()
    session = client.get(f"/sessions/{MAIN}/analysis")
    assert session.status_code == 200
    found = re.search(r'<a href="(/projects/analysis\?[^"]*)">Compare with', session.text)
    assert found is not None
    link = html.unescape(found.group(1)) + "&since=2026-11-01"
    assert parse_qs(urlsplit(link).query)["project"] == [AWKWARD]
    page = client.get(link)
    assert page.status_code == 200
    assert f"<code>{html.escape(AWKWARD)}</code>" in page.text
    assert f'href="/sessions/{MAIN}/analysis"' in page.text


def test_project_link_only_on_a_local_session(client: TestClient) -> None:  # noqa: F811
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert f"/projects/analysis?project={KEY}" in text


def test_project_page_not_on_a_hub(hub_client_for: Callable[..., TestClient]) -> None:
    page = hub_client_for(FULL).get("/projects/analysis", params={"project": KEY})
    assert page.status_code == 404


def main_review(env: VigilEnv, verdict: Verdict | None, *cards: Any, at: datetime = NEWER) -> int:
    """A finished review of MAIN made at `at`, with `verdict` and the suggestions `cards`."""
    conn = connect(env.index)
    review_id = insert_running(
        conn,
        session_id=MAIN,
        machine="placeholder-host",
        numbers=NUMBERS,
        claude_version=None,
        model=None,
        created_at=at,
    )
    finish(conn, review_id, suggestions=list(cards), advice=[], cost_usd=0.5, verdict=verdict)
    conn.close()
    return review_id


def test_session_page_shows_the_verdict(client: TestClient, vigil_env: VigilEnv) -> None:  # noqa: F811
    main_review(vigil_env, Verdict(False, "Most of the time went to one slow tool."), FLAG)
    text = client.get(f"/sessions/{MAIN}/analysis").text
    verdict = text[text.index('id="verdict-section"') :]
    assert "<h4>Could go better</h4>" in verdict
    assert "Most of the time went to one slow tool." in verdict
    assert verdict.index("Could go better") < verdict.index("Plan first")
    # MAIN was last active on 2026-11-20, before the review (`NEWER`).
    assert "The session continued after this review" not in text


def test_session_page_contradictory_verdict(client: TestClient, vigil_env: VigilEnv) -> None:  # noqa: F811
    other = replace(FLAG, title="Name the file")
    main_review(vigil_env, Verdict(True, "Fine."), FLAG, other)
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert "<h4>Ran efficiently</h4>" in text and "Could go better" not in text
    assert "Plan first" in text and "Name the file" in text


def test_session_page_verdict_out_of_date(client: TestClient, vigil_env: VigilEnv) -> None:  # noqa: F811
    main_review(vigil_env, Verdict(True, "Fine."), at=datetime(2020, 1, 1, tzinfo=UTC))
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert "The session continued after this review" in text


def test_session_page_old_review_renders_as_before(
    client: TestClient,  # noqa: F811
    vigil_env: VigilEnv,
) -> None:
    main_review(vigil_env, None, FLAG)
    text = client.get(f"/sessions/{MAIN}/analysis").text
    assert "Plan first" in text and "Run it again" in text
    assert "Ran efficiently" not in text and "Could go better" not in text


def test_peer_page_shows_the_peer_verdict(peers: Laptop, tmp_path: Path) -> None:
    conn = connect(tmp_path / "peer_b" / "index.db")  # peer-b's index (`laptop`)
    review_id = insert_running(
        conn,
        session_id=MAIN,
        machine="placeholder-host",
        numbers=NUMBERS,
        claude_version=None,
        model=None,
        created_at=NEWER,
    )
    finish(conn, review_id, suggestions=[], advice=[], cost_usd=0.1, verdict=Verdict(True, "OK."))
    conn.close()
    text = peers.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis").text
    assert f'id="review-{review_id}"' in text
    assert "<h4>Ran efficiently</h4>" in text and "OK." in text
