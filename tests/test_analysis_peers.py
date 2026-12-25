"""The peer mirror of the session analysis (analysis plan, Task 12):
`GET /peers/{name}/api/v1/sessions/{id}/analysis`, and `clean_report`, which rebuilds what a peer
sends before it is served.

As in `tests/test_peers.py`, two `create_app` services play two machines: "laptop" (peers
configured, reached from loopback) and "peer-b" (remote access on, over the analysis fixtures,
reached through an httpx mock transport). "peer-c" is a canned handler that answers whatever a
test puts in `Laptop.canned`. No request leaves the process.
"""

import copy
import json
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.conftest import COPY, FULL, LOOPBACK_URL, MAIN, VigilEnv
from tests.test_analysis_report import FIXTURES_312
from tests.test_peers import (
    PEER_B_CLIENT,
    PEER_B_HOST,
    PEER_B_URL,
    PEER_C_HOST,
    PEER_C_URL,
    TOKEN_B,
    TOKEN_C,
    Network,
    app_handler,
    laptop_config,
    peer_toml,
    write_token,
)
from vigil.analysis import DETAIL_KEYS, FORMAT, analyze_session, check_report, summary_of
from vigil.analysis.records import NAME_CHARS, clean_name
from vigil.analysis.report import clean_report
from vigil.config import Config, ServerConfig, load_config
from vigil.harness.adapters import claude_code
from vigil.index.db import connect
from vigil.index.scanner import scan
from vigil.web.app import create_app

UNREADABLE = "the peer sent an analysis this vigil cannot read"
HOSTILE = "‮\x1b[31m\nBash" + "x" * 10_000  # bidi override, ANSI escape, newline


@dataclass
class Laptop:
    client: TestClient
    network: Network
    canned: list[Any]  # what peer-c answers: [body] or [status, body]
    analysis_home: Path

    def mirror(self, session_id: str = MAIN, peer: str = "peer-b", **params: str) -> httpx.Response:
        path = f"/peers/{peer}/api/v1/sessions/{session_id}/analysis"
        response: httpx.Response = self.client.get(path, params=params)
        return response


@pytest.fixture
def laptop(vigil_env: VigilEnv, analysis_home: Path, tmp_path: Path) -> Iterator[Laptop]:
    """laptop with peer-b (a vigil over the frozen Claude home, analysis fixtures included, with
    its own index) and peer-c (canned) configured."""
    stack = ExitStack()
    network = Network()
    canned: list[Any] = []

    index_b = tmp_path / "peer_b" / "index.db"
    conn = connect(index_b)
    scan(conn, claude_code(vigil_env.claude_home))
    conn.close()
    config_b = Config(
        claude_home=vigil_env.claude_home,
        server=ServerConfig(
            token_file=write_token(tmp_path / "peer_b_server_token", TOKEN_B),
            allowed_hosts=(PEER_B_HOST,),
        ),
    )
    app_b = create_app(config_b, conn_factory=lambda: connect(index_b), start_watcher=False)
    client_b = stack.enter_context(
        TestClient(app_b, base_url=PEER_B_URL, client=PEER_B_CLIENT, follow_redirects=False)
    )
    network.hosts[PEER_B_HOST] = app_handler(client_b)

    def peer_c(request: httpx.Request) -> httpx.Response:
        status, body = canned if len(canned) == 2 else (200, canned[0])
        return httpx.Response(status, json=body)

    network.hosts[PEER_C_HOST] = peer_c

    token_b = write_token(tmp_path / "laptop_peer_b_token", TOKEN_B)
    token_c = write_token(tmp_path / "laptop_peer_c_token", TOKEN_C)
    laptop_config(
        vigil_env,
        peer_toml("peer-b", PEER_B_URL, token_b) + peer_toml("peer-c", PEER_C_URL, token_c),
    )
    app = create_app(
        load_config(),
        conn_factory=lambda: connect(vigil_env.index),
        start_watcher=False,
        peer_transport=network.transport(),
    )
    client = stack.enter_context(
        TestClient(app, base_url=LOOPBACK_URL, headers={"Origin": LOOPBACK_URL})
    )
    with stack:
        yield Laptop(client, network, canned, analysis_home)


def without_machine(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key != "machine"}


def test_peer_analysis(laptop: Laptop) -> None:
    ours = analyze_session(laptop.analysis_home / f"{MAIN}.jsonl")

    response = laptop.mirror()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {**summary_of(ours), "machine": "peer-b"}
    assert check_report(without_machine(body)) == []

    response = laptop.mirror(detail="full")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {**ours, "machine": "peer-b"}
    assert check_report(without_machine(body)) == []

    # The id and `detail` are what is forwarded, to peer-b only; an id prefix resolves there.
    asked = laptop.network.to(PEER_B_HOST)
    assert [(r.method, r.url.path, r.url.query) for r in asked] == [
        ("GET", f"/api/v1/sessions/{MAIN}/analysis", b"detail=summary"),
        ("GET", f"/api/v1/sessions/{MAIN}/analysis", b"detail=full"),
    ]
    assert not laptop.network.to(PEER_C_HOST)
    assert laptop.mirror(MAIN[:8]).json()["session_id"] == MAIN
    assert laptop.mirror(detail="nope").status_code == 422


def hostile_report(ours: dict[str, Any]) -> dict[str, Any]:
    """Review Focus 3, as a peer could send it: a 10 000 character tool name holding a bidi
    override, an ANSI escape and a newline; a key that is not in the report; a link that is not
    a GitHub pull request; and a count that is a string."""
    sent = copy.deepcopy(ours)
    by_name = sent["tools"]["by_name"]
    sent["tools"]["by_name"] = {HOSTILE: by_name.pop("Bash"), **by_name}
    sent["tools"]["slowest"][0]["tool"] = HOSTILE
    sent["prompt_text"] = "LEAK-MARKER the prompt someone typed"
    sent["outcomes"]["pull_requests"][0]["url"] = "https://example.com/x"
    sent["turns"]["total"] = "17"
    return sent


def test_peer_report_cleaned(laptop: Laptop) -> None:
    ours = analyze_session(laptop.analysis_home / f"{MAIN}.jsonl")
    laptop.canned[:] = [hostile_report(ours)]

    response = laptop.mirror(peer="peer-c", detail="full")
    assert response.status_code == 200, response.text
    assert "LEAK-MARKER" not in response.text
    body = response.json()
    assert body["machine"] == "peer-c"
    assert check_report(without_machine(body)) == []

    cleaned = clean_name(HOSTILE)
    assert len(cleaned) == NAME_CHARS
    assert cleaned == "[31mBash" + "x" * (NAME_CHARS - 8)
    assert body["tools"]["by_name"][cleaned] == ours["tools"]["by_name"]["Bash"]
    assert body["tools"]["slowest"][0]["tool"] == cleaned
    for text in (json.dumps(body), response.text):
        assert "‮" not in text and "\\u202e" not in text
        assert "\x1b" not in text and "\\u001b" not in text
        assert "x" * (NAME_CHARS + 1) not in text

    assert "prompt_text" not in body
    assert "url" not in body["outcomes"]["pull_requests"][0]
    assert body["outcomes"]["pull_requests"][0]["repository"] == "example-org/example-repo"
    assert "total" not in body["turns"]
    assert body["turns"]["by_model"] == ours["turns"]["by_model"]
    # Everything else is as the peer sent it.
    unchanged = ("time", "prompts", "tokens", "mcp", "subagents", "hooks", "call_list")
    assert {key: body[key] for key in unchanged} == {key: ours[key] for key in unchanged}

    # Asked for the summary, the mirror serves the summary, whatever the peer sends.
    body = laptop.mirror(peer="peer-c").json()
    assert body["machine"] == "peer-c"
    assert not set(DETAIL_KEYS) & set(body)
    assert body["tools"]["slowest"][0]["tool"] == cleaned


@pytest.mark.parametrize("found", [2, 0, True, 1.0, "1", None, "missing"])
def test_peer_wrong_format(laptop: Laptop, found: Any) -> None:
    sent = summary_of(analyze_session(laptop.analysis_home / f"{MAIN}.jsonl"))
    if found == "missing":
        del sent["format"]
    else:
        sent["format"] = found
    laptop.canned[:] = [sent]
    response = laptop.mirror(peer="peer-c")
    assert (response.status_code, response.json()) == (
        502,
        {"ok": False, "reason": f"peer-c: {UNREADABLE}"},
    )


@pytest.mark.parametrize("sent", [[], [{"format": FORMAT}]])
def test_peer_not_object(laptop: Laptop, sent: Any) -> None:
    laptop.canned[:] = [sent]
    response = laptop.mirror(peer="peer-c")
    assert (response.status_code, response.json()) == (
        502,
        {"ok": False, "reason": f"peer-c: {UNREADABLE}"},
    )


def test_peer_404_passed_on(laptop: Laptop) -> None:
    response = laptop.mirror("nothing")
    assert (response.status_code, response.json()) == (
        404,
        {
            "ok": False,
            "reason": "peer-b: no session matches 'nothing' (unknown, or an ambiguous id prefix)",
        },
    )
    # A canned peer's 404 comes back with its reason too.
    laptop.canned[:] = [404, {"detail": "this session's transcript cannot be read"}]
    response = laptop.mirror(peer="peer-c")
    assert (response.status_code, response.json()) == (
        404,
        {"ok": False, "reason": "peer-c: this session's transcript cannot be read"},
    )
    # An id that cannot be one is refused here, and nothing is sent.
    before = len(laptop.network.requests)
    response = laptop.mirror("not an id")
    assert response.status_code == 404
    assert response.json()["reason"] == (
        "no session matches 'not an id' (unknown, or an ambiguous id prefix)"
    )
    assert len(laptop.network.requests) == before


def test_peer_unreachable(laptop: Laptop) -> None:
    del laptop.network.hosts[PEER_B_HOST]
    response = laptop.mirror()
    assert (response.status_code, response.json()) == (
        502,
        {"ok": False, "reason": "peer-b: unreachable: connection refused"},
    )
    # A peer that refuses the request (here, the token) is a 502 too.
    laptop.canned[:] = [401, {"detail": "Unauthorized"}]
    response = laptop.mirror(peer="peer-c")
    assert response.status_code == 502
    assert response.json()["reason"].startswith("peer-c: refused the token (401)")


def test_unknown_peer(laptop: Laptop) -> None:
    response = laptop.mirror(peer="nosuch")
    assert (response.status_code, response.json()) == (
        404,
        {"ok": False, "reason": "no peer called 'nosuch'"},
    )
    assert not laptop.network.requests


def test_peer_analysis_not_on_a_hub(hub_client_for: Callable[..., TestClient]) -> None:
    response = hub_client_for(FULL).get(f"/peers/peer-b/api/v1/sessions/{MAIN}/analysis")
    assert (response.status_code, response.json()) == (404, {"detail": "not available on a hub"})


def test_clean_report_is_identity_on_ours(vigil_env: VigilEnv, analysis_home: Path) -> None:
    """The cleaner keeps every key, and every value, of a report this vigil makes: it cannot drift
    from the report without this failing."""
    paths = [
        analysis_home / f"{MAIN}.jsonl",
        analysis_home / f"{COPY}.jsonl",
        *(next(vigil_env.claude_home.rglob(name)) for name in FIXTURES_312),
    ]
    for path in paths:
        ours = analyze_session(path)
        assert clean_report(copy.deepcopy(ours)) == ours, path.name
        assert clean_report(summary_of(ours)) == summary_of(ours), path.name


def test_clean_report_drops_wrong_types(analysis_home: Path) -> None:
    ours = analyze_session(analysis_home / f"{MAIN}.jsonl")
    assert clean_report(None) is None
    assert clean_report([ours]) is None

    sent = copy.deepcopy(ours)
    sent["tokens"] = 5  # an object expected
    sent["source"]["lines"] = True  # a bool is not a number
    sent["source"]["bytes"] = float("nan")
    sent["span"]["wall_ms"] = 2**63
    sent["span"]["started_at"] = "yesterday"
    sent["claude_versions"] = ["2.1.325", 7, {"x": 1}]  # items of the wrong type are left out
    sent["source"]["partial_last_line"] = 1  # a number is not a bool
    sent["prompts"]["by_source"]["typed"] = "3"
    sent["mcp"]["fixture"]["tools"] = ["mcp__fixture__echo"]  # a list, not a name map
    sent["agent_list"][0]["file"] = "../x.jsonl"
    sent["agent_list"][1] = "not an agent"
    sent["call_list"][0]["tool_use_id"] = {"nested": "LEAK-MARKER"}
    sent["event_list"][-1]["repository"] = "LEAK-MARKER sentence"
    sent["reported"]["by_model"]["\x07"] = {"cost_usd": 0.5, "notes": "LEAK-MARKER"}
    cleaned = clean_report(sent)
    assert cleaned is not None
    assert "LEAK-MARKER" not in json.dumps(cleaned)
    assert check_report(cleaned) == []

    assert "tokens" not in cleaned
    assert "lines" not in cleaned["source"] and "bytes" not in cleaned["source"]
    assert "partial_last_line" not in cleaned["source"]
    assert cleaned["span"] == {"ended_at": ours["span"]["ended_at"]}
    assert cleaned["claude_versions"] == ["2.1.325"]
    assert "typed" not in cleaned["prompts"]["by_source"]
    assert "tools" not in cleaned["mcp"]["fixture"]
    assert "file" not in cleaned["agent_list"][0]
    assert len(cleaned["agent_list"]) == 1
    assert "tool_use_id" not in cleaned["call_list"][0]
    assert "repository" not in cleaned["event_list"][-1]
    assert cleaned["reported"]["by_model"]["unknown"] == {"cost_usd": 0.5}
    # Nulls stay null: not recorded is not a wrong type.
    assert cleaned["subagents"]["agents"][0]["shape"] is None
    assert cleaned["call_list"][0]["denial_kind"] is None
