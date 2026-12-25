"""Sessions of more than one harness in the index, on the wire, and on the pages (migration 0009),
and that vigil acts only on Claude Code's."""

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import FULL, PUSH_LAPTOP, VigilEnv, snapshot_body
from tests.test_api import NAMED, claude_calls, install_claude
from vigil.cli import main
from vigil.harness import CLAUDE_CODE
from vigil.harness.claude.cli import Capabilities, LiveSession
from vigil.index import db
from vigil.index.db import connect
from vigil.index.queries import chain, get_session, list_sessions, set_meta
from vigil.index.scanner import link_chains
from vigil.serialize import apply_status

ClientFor = Callable[..., TestClient]
OTHER = "antigravity"
AT = "2026-11-25T18:00:00.000000+00:00"

OLD_ROWS = """
INSERT INTO sessions (session_id, cwd, title, machine, project_key, project_label, chain_id,
    transcript_path, message_count, previous_session_id, remote_url, remote_urls)
VALUES ('s1', '/home/user/src/app', 'one', 'desk', 'app', 'app', 's1', '/t/s1.jsonl', 4, NULL,
        'https://claude.ai/code/session_PLACEHOLDER', '["https://claude.ai/code/session_P"]'),
       ('s2', NULL, NULL, 'desk', 'app', 'app', 's1', '/t/s2.jsonl', 0, 's1', NULL, '[]');
INSERT INTO session_models VALUES ('s1', 'model-a'), ('s1', 'model-b'), ('s2', 'model-a');
INSERT INTO session_features VALUES ('s1', 'tool', 'Read', 3), ('s2', 'tool', 'Bash', 1);
INSERT INTO session_meta VALUES
    ('s1', 'a label', 1, 0, 'a note' || char(10) || 'of two lines', '2026-11-25'),
    ('s2', NULL, 0, 1, NULL, '2026-11-26'),
    ('gone', 'of a session no longer indexed', 0, 0, '', '2026-11-27');
INSERT INTO launches (at, source, subcommand, flags, session_id)
VALUES ('2026-11-25', 'vigil', NULL, '["--bg"]', 's1'), ('2026-11-26', 'shell', NULL, '[]', NULL);
INSERT INTO session_analysis VALUES ('s1', 1, 'f', '2026-11-25', '{}');
INSERT INTO reviews (id, session_id, machine, created_at, status, numbers, verdict_efficient)
VALUES (3, 's1', 'desk', '2026-11-25', 'done', '{}', 1), (9, 's2', 'desk', '2026-11-26',
        'failed', '{}', NULL);
DELETE FROM reviews WHERE id = 9;
INSERT INTO file_state VALUES ('/t/s1.jsonl', 10, 20, 10);
"""
KEYED = (
    "sessions",
    "session_models",
    "session_features",
    "session_meta",
    "session_analysis",
    "reviews",
    "launches",
)


def rows_of(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    found = [dict(row) for row in conn.execute(f"SELECT * FROM {table}")]
    return sorted(found, key=repr)


@pytest.fixture
def old_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An index as the previous release left it, with something in every table."""
    path = tmp_path / "old" / "index.db"
    every = db.migrations()
    with monkeypatch.context() as patched:
        patched.setattr(db, "migrations", lambda package: [m for m in every if m[0] < 9])
        conn = connect(path)
        conn.executescript(OLD_ROWS)
        conn.close()
    return path


def read_all(path: Path) -> dict[str, list[dict[str, Any]]]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return {table: rows_of(conn, table) for table in (*KEYED, "file_state")}
    finally:
        conn.close()


def test_the_migration_keeps_every_row(old_index: Path) -> None:
    before = read_all(old_index)
    assert all(before.values())
    connect(old_index).close()
    after = read_all(old_index)
    for table in KEYED:
        expected = sorted(({"harness": CLAUDE_CODE, **row} for row in before[table]), key=repr)
        found = sorted(({"harness": row.pop("harness"), **row} for row in after[table]), key=repr)
        assert found == expected, table
    assert after["file_state"] == before["file_state"]  # nothing has to be read again


def test_what_the_owner_typed_is_also_kept_as_it_was(old_index: Path) -> None:
    before = read_all(old_index)["session_meta"]
    conn = connect(old_index)
    try:
        assert rows_of(conn, "session_meta_before_0009") == before
        set_meta(conn, "s1", label="changed")
        assert rows_of(conn, "session_meta_before_0009") == before
    finally:
        conn.close()


def test_the_migration_loses_nothing_where_foreign_keys_are_on(old_index: Path) -> None:
    """Some builds of SQLite enforce them by default; dropping a table then deletes from it."""
    before = read_all(old_index)
    sql = next(sql for version, _, sql in db.migrations() if version == 9)
    conn = sqlite3.connect(old_index, autocommit=True)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(f"BEGIN; {sql} COMMIT;")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()
    after = read_all(old_index)
    assert {t: len(rows) for t, rows in after.items()} == {t: len(r) for t, r in before.items()}


def test_the_new_keys(old_index: Path) -> None:
    conn = connect(old_index)
    try:
        with conn:
            conn.execute(
                "INSERT INTO sessions (harness, session_id, machine, project_key, project_label, "
                "chain_id, transcript_path) VALUES (?, 's1', 'desk', 'app', 'app', 's1', '/o')",
                (OTHER,),
            )
            conn.execute("INSERT INTO session_models VALUES (?, 's1', 'model-c')", (OTHER,))
            # The number of a review that was deleted is not given to another one.
            conn.execute(
                "INSERT INTO reviews (session_id, machine, created_at, status, numbers) "
                "VALUES ('s1', 'desk', '2026-11-28', 'running', '{}')"
            )
        assert [r["id"] for r in conn.execute("SELECT id FROM reviews ORDER BY id")] == [3, 10]
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute("INSERT INTO session_models VALUES ('nobody', 's1', 'model-c')")
        with conn:
            conn.execute("DELETE FROM sessions WHERE harness = ?", (CLAUDE_CODE,))
        assert [r["model"] for r in rows_of(conn, "session_models")] == ["model-c"]
        assert rows_of(conn, "reviews") == rows_of(conn, "session_analysis") == []
        assert len(rows_of(conn, "session_meta")) == 3  # it outlives its session
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"sessions_last_activity", "sessions_project", "sessions_chain"} <= indexes
        assert {"sessions_transcript", "reviews_session", "launches_at"} <= indexes
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def copy_to_other(
    conn: sqlite3.Connection, session_id: str, new_id: str | None = None, **changes: object
) -> None:
    """Add a copy of an indexed session as a session of `OTHER`."""
    row = dict(
        conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    )
    row |= {"harness": OTHER, "session_id": new_id or session_id, **changes}
    marks = ", ".join("?" * len(row))
    with conn:
        conn.execute(f"INSERT INTO sessions ({', '.join(row)}) VALUES ({marks})", [*row.values()])


def test_the_scanner_says_whose_sessions_it_stored(index_db: sqlite3.Connection) -> None:
    assert {row.harness for row in list_sessions(index_db)} == {CLAUDE_CODE}


def test_an_id_that_two_harnesses_use(index_db: sqlite3.Connection) -> None:
    copy_to_other(index_db, NAMED, title="the other one")
    assert get_session(index_db, NAMED) is None  # ambiguous, as an id prefix can be
    mine = get_session(index_db, NAMED, CLAUDE_CODE)
    other = get_session(index_db, NAMED, OTHER)
    assert mine is not None and other is not None
    assert (mine.harness, other.harness, other.title) == (CLAUDE_CODE, OTHER, "the other one")
    assert mine.models and other.models == ()

    set_meta(index_db, NAMED, OTHER, label="only the other")
    again = get_session(index_db, NAMED, CLAUDE_CODE)
    changed = get_session(index_db, NAMED, OTHER)
    assert again is not None and changed is not None
    assert (again.label, changed.label) == (None, "only the other")


def test_a_chain_stays_in_its_harness(index_db: sqlite3.Connection) -> None:
    copy_to_other(index_db, NAMED)
    copy_to_other(index_db, NAMED, "next", previous_session_id=NAMED)
    with index_db:
        link_chains(index_db)
    assert [row.session_id for row in chain(index_db, NAMED, OTHER)] == [NAMED, "next"]
    assert [row.harness for row in chain(index_db, NAMED, CLAUDE_CODE)] == [CLAUDE_CODE]
    shown = [row for row in list_sessions(index_db) if row.chain_id == NAMED]
    assert sorted(row.harness for row in shown) == [OTHER, CLAUDE_CODE]


def test_claude_codes_live_sessions_say_nothing_of_another_harness(
    index_db: sqlite3.Connection,
) -> None:
    copy_to_other(index_db, NAMED)
    caps = Capabilities(version="2.1.355", has_agents_json=True, has_bg=True, has_attach=True)
    live = {NAMED: LiveSession(NAMED, "background", None, None)}
    rows = apply_status([r for r in list_sessions(index_db) if r.session_id == NAMED], caps, live)
    assert {row.harness: row.status for row in rows} == {
        CLAUDE_CODE: "background",
        OTHER: "unknown",
    }


# On the wire.


def test_a_hub_reads_a_record_with_and_without_a_harness(hub_client_for: ClientFor) -> None:
    body = snapshot_body("laptop")
    first, second = body["sessions"]
    assert first.pop("harness") == CLAUDE_CODE  # as a machine on an older release sends it
    second["harness"] = OTHER
    answer = hub_client_for(PUSH_LAPTOP).put("/ingest/laptop/sessions", json=body)
    assert answer.status_code == 200, answer.text
    served = {s["id"]: s for s in hub_client_for(FULL).get("/api/v1/sessions").json()}
    assert served[first["id"]]["harness"] == CLAUDE_CODE
    assert served[second["id"]]["harness"] == OTHER


@pytest.mark.parametrize("bad", [None, 3, "", "Claude Code", "x" * 65, "<b>"])
def test_a_hub_refuses_what_is_no_harness_id(hub_client_for: ClientFor, bad: object) -> None:
    body = snapshot_body("laptop")
    body["sessions"][0]["harness"] = bad
    answer = hub_client_for(PUSH_LAPTOP).put("/ingest/laptop/sessions", json=body)
    assert answer.status_code == 422
    assert "sessions[0].harness: must be a harness id" in answer.text


# vigil acts on Claude Code's sessions alone.


@pytest.fixture
def other_session(vigil_env: VigilEnv, web_client: TestClient, tmp_path: Path) -> str:
    """`NAMED` as a session of another harness, in a folder that exists, while a `claude` is
    installed that says a session with that id runs in the background."""
    live = [{"sessionId": NAMED, "kind": "background", "cwd": str(tmp_path)}]
    install_claude(vigil_env, transcript=tmp_path / "none.jsonl", link=None, live=live)
    conn = connect(vigil_env.index)
    with conn:
        conn.execute("PRAGMA defer_foreign_keys = ON")
        for table in ("sessions", "session_models", "session_features"):
            conn.execute(f"UPDATE {table} SET harness = ? WHERE session_id = ?", (OTHER, NAMED))
        conn.execute("UPDATE sessions SET cwd = ? WHERE session_id = ?", (str(tmp_path), NAMED))
    conn.close()
    return NAMED


@pytest.mark.parametrize("action", ["resume", "restart-remote", "review"])
def test_an_action_on_another_harness_is_refused(
    vigil_env: VigilEnv, web_client: TestClient, other_session: str, action: str
) -> None:
    url = f"/sessions/{other_session}/{action}"
    answer = web_client.post(url, data={"confirm": "yes"})
    assert answer.status_code == 409, answer.text
    verb = action.removesuffix("-remote")
    assert f"cannot {verb}: e47d2def is a session of antigravity" in answer.json()["reason"]
    assert claude_calls(vigil_env) == []
    conn = connect(vigil_env.index)
    try:
        assert rows_of(conn, "reviews") == rows_of(conn, "launches") == []
    finally:
        conn.close()


@pytest.mark.parametrize("command", ["resume", "review"])
def test_a_command_on_another_harness_is_refused(
    vigil_env: VigilEnv,
    other_session: str,
    command: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([command, other_session]) != 0
    assert "is a session of antigravity" in capsys.readouterr().err
    assert claude_calls(vigil_env) == []


# On the pages.


def test_pages_name_the_harness_only_when_there_are_several(
    vigil_env: VigilEnv, web_client: TestClient
) -> None:
    for path in ("/?all=true", f"/sessions/{NAMED}"):
        page = web_client.get(path).text
        assert 'class="harness"' not in page and "<dt>Harness</dt>" not in page
    conn = connect(vigil_env.index)
    copy_to_other(conn, NAMED, "other-1", title="the other one")
    conn.close()
    listed = web_client.get("/?all=true").text
    assert 'class="harness">Claude Code<' in listed
    assert 'class="harness">antigravity<' in listed
    assert "<dt>Harness</dt><dd>Claude Code</dd>" in web_client.get(f"/sessions/{NAMED}").text


def test_the_page_of_another_harness_offers_nothing_that_runs_claude(
    vigil_env: VigilEnv, web_client: TestClient
) -> None:
    conn = connect(vigil_env.index)
    copy_to_other(conn, NAMED, "other-1", title="the other one")
    conn.close()
    page = web_client.get("/sessions/other-1").text
    assert "<dt>Harness</dt><dd>antigravity</dd>" in page
    assert "/sessions/other-1/meta" in page  # vigil's own label and note
    for offered in ("claude --resume", "/other-1/resume", "/other-1/review", "/other-1/analysis"):
        assert offered not in page
    assert "/sessions/other-1/resume" not in web_client.get("/?all=true").text
    assert web_client.get("/api/v1/sessions/other-1").json()["resume_command"] is None


def test_a_hub_offers_no_command_for_another_harness(hub_client_for: ClientFor) -> None:
    body = snapshot_body("laptop")
    body["sessions"][0]["harness"] = OTHER
    hub_client_for(PUSH_LAPTOP).put("/ingest/laptop/sessions", json=body)
    client = hub_client_for(FULL)
    ident = body["sessions"][0]["id"]
    listed, page = client.get("/").text, client.get(f"/machines/laptop/sessions/{ident}").text
    assert 'class="harness">antigravity<' in listed
    assert "<dt>Harness</dt><dd>antigravity</dd>" in page
    assert f"claude --resume {ident}" not in listed + page
    assert f"claude --resume {body['sessions'][1]['id']}" in listed
