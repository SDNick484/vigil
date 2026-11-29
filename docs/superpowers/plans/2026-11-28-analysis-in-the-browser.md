# Analysis in the Browser Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show a session's analysis, a project's analysis and a Claude-made verdict in vigil's web UI, and link to them from the hub.

**Architecture:** Two new server-rendered pages in a new router (`vigil.web.analysis_pages`) built on the reports `vigil.analysis` already makes; the verdict is Review with a new prompt paragraph, a `verdict` object in its schema and two new columns; the hub reuses `[[machines]] url` for one more link.

**Tech Stack:** Python 3.14, FastAPI, Jinja2 (the shared `templates` in `vigil.web.pages`), htmx (vendored), SQLite migrations, pytest.

**Spec:** `docs/superpowers/specs/2026-11-28-analysis-in-the-browser-design.md` (read it whole; section numbers below are its sections). It builds on `docs/superpowers/specs/2026-11-28-vigil-analysis-design.md` (report shapes in its 6.2 and 8.3).

## Global Constraints

- Everything in `CLAUDE.md`, and the gate before every commit: `ruff check . && ruff format --check . && mypy && pytest`.
- Every PR adds one line per change to `CHANGELOG.md` under `[Unreleased]`.
- The review command line (`vigil.review.runner.review_argv`) does not change. `tests/test_review_runner.py`'s argv test passes untouched.
- `prompt.txt` takes exactly the wording in spec section 7. Any other wording goes back to the author.
- Analysis pages are `local_only` (404 on a hub). A hub never computes or stores analysis and never requests a machine.
- Pages show report fields only (names, ids, counts, sizes, timings, line numbers, validated pull request links). The verdict and suggestions are Claude's text, already cleaned to 500 characters (80 for titles).
- Missing data reads `not recorded` (`vigil.analysis.render.NOT_RECORDED`), never `0`.
- Public repo: placeholders only (`laptop.example.com`, `desktop.example.com`, `192.0.2.x`), never real hosts, addresses or tokens. Run the privacy grep from the global instructions on the staged diff.
- Prose on pages and in docs: no en or em dashes, Oxford comma.
- Templates are read from disk per request; Python is loaded once. Test through `TestClient`, not a running server.

## Review Focus

1. **Hostile text from a peer.** A peer's report or review holding `<script>`, control characters, or a non-GitHub "pull request" URL must render escaped and cleaned, never as markup or a link. Test in Task 1 (`test_peer_page_escapes_hostile_report`).
2. **Project keys that hold `/`, `&`, `#`, or spaces** (a key is a remote URL or a folder). Every link to the project page must survive the round trip. Test in Task 2 (`test_project_link_round_trips_awkward_key`).
3. **A malformed window** (`since=yesterday`, or `until` before `since`) must give the page with a plain message and 422, never a 500. Test in Task 2 (`test_project_page_bad_window`).
4. **A transcript that has gone from disk** after indexing must give the page's "cannot be read" message with 404. Test in Task 1 (`test_session_page_transcript_gone`).
5. **A peer running an older vigil** must say "runs an older vigil without analysis" when the forwarded analysis endpoint answers 404 with no such route, and a peer review with no `verdict` must render as before. Tests in Task 1 (`test_peer_page_older_vigil`) and Task 3 (`test_peer_review_without_verdict`).

---

### Task 1: The session analysis page

Spec sections 8 and 7 ("Where it shows"; the verdict itself comes in Task 3).

**Files:**
- Create: `src/vigil/web/analysis_pages.py` (router `router`, HTML pages only)
- Create: `src/vigil/web/templates/analysis_session.html`, `src/vigil/web/templates/_analysis_sections.html`
- Modify: `src/vigil/web/app.py` (append `analysis_pages.router` to `ROUTERS`)
- Modify: `src/vigil/analysis/render.py` (public `duration`, `count`)
- Modify: `src/vigil/web/analysis.py` (`ANALYSIS_PEER_TIMEOUT`; the API mirror uses it)
- Modify: `src/vigil/web/templates/session_detail.html` (an "Analysis" link under the title, local and peer)
- Modify: `src/vigil/web/static/` stylesheet (the time bar)
- Modify: `README.md` (an "Analysis in the browser" paragraph in the analysis section), `CHANGELOG.md`
- Test: `tests/test_analysis_pages.py`

**Interfaces:**
- Consumes: `vigil.analysis.load_report(conn, row) -> dict` (raises OSError when unreadable), `summary_of`, `vigil.analysis.report.clean_report(data) -> dict | None`, `vigil.web.pages.templates`, `vigil.review.store.list_reviews`, `state(request).peers.forward(peer, method, path, timeout=) -> (status, answer)`, `vigil.peers.review_from_dict`.
- Produces:
  - `GET /sessions/{session_id}/analysis` and `GET /peers/{peer}/sessions/{session_id}/analysis` (HTML).
  - `ANALYSIS_PEER_TIMEOUT: float = 30.0` in `vigil.web.analysis`.
  - `fetch_peer_report(request: Request, peer: str, session_id: str) -> tuple[dict[str, Any] | None, str | None]` in `vigil.web.analysis`: the cleaned full report, or None and the reason to show. `session_analysis_on_peer` is rewritten on top of it, with its responses unchanged.
  - `duration(value: Any) -> str` and `count(value: Any) -> str` in `vigil.analysis.render` (delegating to `_ms` and `_int`), registered as Jinja filters `duration` and `count`.
  - Template context for `analysis_session.html`: `row`, `report` (full), `machine`, `peer` (None locally), `reviews` (newest first), `review_peer`, `catalog`, `review_budget`, `error` (None, or the message shown instead of the report). Task 2 and Task 3 rely on these names.

- [ ] **Step 1: Write the failing tests** in `tests/test_analysis_pages.py`, using `client`, `indexed`, `MAIN` and the peer `laptop` fixture the way `tests/test_analysis_web.py` and `tests/test_analysis_peers.py` do:

```python
def test_session_page_sections(client: TestClient) -> None:
    report = client.get(f"/api/v1/sessions/{MAIN}/analysis?detail=full").json()
    page = client.get(f"/sessions/{MAIN}/analysis")
    assert page.status_code == 200
    for heading in ("Where the time went", "Where the tokens went", "Tools", "Subagents",
                    "Compactions", "Longest exchanges", "Verdict"):
        assert f">{heading}<" in page.text
    assert duration(report["time"]["active_ms"]) in page.text
    assert count(report["tools"]["calls"]) in page.text
    assert f'href="/sessions/{MAIN}"' in page.text            # back to the session

def test_session_page_not_recorded(client: TestClient) -> None:
    # A fixture session with no compaction, interrupt or pull request records (seen: false).
    page = client.get(f"/sessions/{SPARSE}/analysis")
    assert "not recorded" in page.text
    assert ">0 compactions<" not in page.text

def test_session_page_line_numbers(client: TestClient) -> None:
    report = client.get(f"/api/v1/sessions/{MAIN}/analysis").json()
    slowest = report["tools"]["slowest"][0]
    assert f"line {slowest['line']}" in client.get(f"/sessions/{MAIN}/analysis").text

def test_session_page_by_prefix_links_full_id(client: TestClient) -> None:
    page = client.get(f"/sessions/{MAIN[:8]}/analysis")
    assert page.status_code == 200 and f"/sessions/{MAIN}\"" in page.text

def test_session_page_unknown(client: TestClient) -> None:
    assert client.get("/sessions/nope/analysis").status_code == 404

def test_session_page_transcript_gone(client: TestClient, vigil_env: VigilEnv) -> None:
    # thaw, delete the MAIN transcript, refreeze (as test_session_analysis_transcript_gone does)
    page = client.get(f"/sessions/{MAIN}/analysis")
    assert page.status_code == 404 and "cannot be read" in page.text

def test_session_page_capped_lists(client: TestClient) -> None:
    page = client.get(f"/sessions/{MAIN}/analysis").text
    assert "<details" in page                                  # full lists folded away

def test_session_page_review_block(client: TestClient) -> None:
    page = client.get(f"/sessions/{MAIN}/analysis").text
    assert f'hx-post="/sessions/{MAIN}/review"' in page and "Get the verdict" in page

def test_session_page_links_from_session_page(client: TestClient) -> None:
    assert f'href="/sessions/{MAIN}/analysis"' in client.get(f"/sessions/{MAIN}").text

def test_session_page_not_on_a_hub(hub_client_for: Callable[..., TestClient]) -> None:
    assert hub_client_for(FULL).get(f"/sessions/{MAIN}/analysis").status_code == 404

def test_peer_page(laptop: Laptop) -> None:
    page = laptop.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert page.status_code == 200 and "peer-b" in page.text
    assert "/projects/analysis" not in page.text              # no project link for a peer

def test_peer_page_escapes_hostile_report(laptop: Laptop) -> None:
    # serve hostile_report(...) from peer-b (tests/test_analysis_peers.py), with a tool named
    # "<script>alert(1)</script>" and a pull request url "javascript:alert(1)"
    text = laptop.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis").text
    assert "<script>alert(1)</script>" not in text and "javascript:" not in text

def test_peer_page_older_vigil(laptop: Laptop) -> None:
    # peer-b answers 404 {"detail": "Not Found"} for the analysis path
    page = laptop.client.get(f"/peers/peer-b/sessions/{MAIN}/analysis")
    assert "runs an older vigil without analysis" in page.text

def test_peer_page_timeout_used(laptop: Laptop, monkeypatch: pytest.MonkeyPatch) -> None:
    # record the timeout passed to forward(); assert it is ANALYSIS_PEER_TIMEOUT
```

`SPARSE` is the fixture-transcript session whose id starts `7fb815ab` (the one `tests/test_analysis_report.py::test_seen_false_and_nulls` reads), indexed by `vigil_env`; `FULL` is the hub token constant in `tests/conftest.py`.

- [ ] **Step 2: Run them to see them fail**

Run: `pytest tests/test_analysis_pages.py -v`
Expected: FAIL (404s, import errors for `duration` and `count`).

- [ ] **Step 3: Add `duration` and `count`** to `vigil.analysis.render`. Then add `ANALYSIS_PEER_TIMEOUT` and `fetch_peer_report` to `vigil.web.analysis`, and rebuild `session_analysis_on_peer` on top of them. The reasons it returns: `None` when the report is fine; `f"{peer} runs an older vigil without analysis."` when the peer's 404 is FastAPI's `{"detail": "Not Found"}`; otherwise the forwarded reason, or `PEER_UNREADABLE`.

- [ ] **Step 4: Write `analysis_pages.py`.** It has one handler per route, each with `dependencies=[Depends(local_only)]`, and registers the two filters at import. The local handler calls `get_session`, `load_report` (OSError becomes `error = "This session's transcript cannot be read."` and a 404), `list_reviews`, and `current_catalog`. The peer handler calls `fetch_peer_report` and gets the reviews the way `peer_session_page` does. Then write the templates:
  - `analysis_session.html` holds the headline figures, then includes `_analysis_sections.html`, then the "Verdict" section. That section has the review form posting to `{{ session_url(row) }}/review` like `session_detail.html`, labelled "Get the verdict" when there is no review and "Run it again" otherwise, and the newest review through `_review.html`.
  - Lists are capped as the summary caps them, with the full detail list under `<details>`.
  - A part with `seen` false, or a null figure, prints `not recorded`.
  - A pull request is a link only when its `url` starts with `https://github.com/`.
  - The time bar is one `<div>` per kind, with `style="flex-grow: N"` from the ms values.

- [ ] **Step 5: Add the link** in `session_detail.html`, `<a href="{{ session_url(row) }}/analysis">Analysis</a>`, and append the router to `ROUTERS` in `app.py`.

- [ ] **Step 6: Run the tests**

Run: `pytest tests/test_analysis_pages.py tests/test_analysis_peers.py tests/test_analysis_web.py tests/test_pages.py -v`
Expected: PASS

- [ ] **Step 7: README paragraph and CHANGELOG line, run the gate, commit**

```bash
git add src/vigil/web/analysis_pages.py src/vigil/web/templates/analysis_session.html \
  src/vigil/web/templates/_analysis_sections.html src/vigil/web/templates/session_detail.html \
  src/vigil/web/app.py src/vigil/web/analysis.py src/vigil/analysis/render.py \
  src/vigil/web/static tests/test_analysis_pages.py README.md CHANGELOG.md
git commit -m "feat(web): a session's analysis page"
```

---

### Task 2: The project analysis page

Spec section 9.

**Files:**
- Modify: `src/vigil/web/analysis_pages.py` (one more route)
- Create: `src/vigil/web/templates/analysis_project.html`
- Modify: `src/vigil/web/templates/analysis_session.html` (the project link, local only)
- Modify: `README.md`, `CHANGELOG.md`
- Test: `tests/test_analysis_pages.py` (append)

**Interfaces:**
- Consumes: `vigil.analysis.project_report(conn, project_key, since, until) -> dict | None`, `vigil.analysis.project.parse_when(text, now) -> datetime` (ValueError on bad input), `DEFAULT_SINCE`, Task 1's filters and `row` context.
- Produces: `GET /projects/analysis?project=<key>&since=<when>&until=<when>` (HTML). The `since` and `until` query parameters are strings in the CLI's forms. The form's fields are named the same.

- [ ] **Step 1: Write the failing tests**

```python
def test_project_page(client: TestClient) -> None:
    report = client.get("/api/v1/analysis", params={"project": KEY}).json()
    page = client.get("/projects/analysis", params={"project": KEY})
    assert page.status_code == 200
    for row in report["sessions"]:
        assert f'href="/sessions/{row["session_id"]}/analysis"' in page.text
    assert "By day" in page.text and 'name="since"' in page.text and 'value="14d"' in page.text

def test_project_page_window(client: TestClient) -> None:
    page = client.get("/projects/analysis", params={"project": KEY, "since": "2026-11-01",
                                                     "until": "2026-11-20"})
    assert page.status_code == 200 and "2026-11-01" in page.text

def test_project_page_bad_window(client: TestClient) -> None:
    for params in ({"since": "yesterday"}, {"since": "2026-11-20", "until": "2026-11-01"}):
        page = client.get("/projects/analysis", params={"project": KEY, **params})
        assert page.status_code == 422 and "14d, 36h" in page.text

def test_project_page_unknown(client: TestClient) -> None:
    assert client.get("/projects/analysis", params={"project": "nope"}).status_code == 404

def test_project_page_omitted_listed(client: TestClient, vigil_env: VigilEnv) -> None:
    # delete one session's transcript in the window; its short id shows under "Omitted"

def test_project_link_round_trips_awkward_key(client: TestClient, vigil_env: VigilEnv) -> None:
    # index a session whose project key is "https://example.com/a&b/c#d e" (a fixture copy with
    # that git remote), follow the session analysis page's project link, expect 200 and that key

def test_project_page_not_on_a_hub(hub_client_for: Callable[..., TestClient]) -> None:
    page = hub_client_for(FULL).get("/projects/analysis", params={"project": KEY})
    assert page.status_code == 404
```

`KEY` is `REPO`, the analysis fixtures' project key used in `tests/test_analysis_web.py::test_project_analysis`.

- [ ] **Step 2: Run them to see them fail**

Run: `pytest tests/test_analysis_pages.py -k project -v`
Expected: FAIL (404)

- [ ] **Step 3: Implement the route.**
  - Parse `since` (default `DEFAULT_SINCE`) and `until` with `parse_when` against `datetime.now(UTC)`.
  - A ValueError, or `until` earlier than `since`, renders the page with the error and status 422.
  - An unknown project renders "No such project" with status 404.
  - Write `analysis_project.html` with:
    - the window form, a GET form;
    - the session table, one row each, the columns in spec section 9;
    - the totals;
    - the `by_model`, `by_skill`, and `by_tool` breakdowns;
    - one line per day;
    - the omitted and truncated notes.
  - Add `<a href="/projects/analysis?project={{ row.project_key|urlencode }}">Compare with the project's other sessions</a>` to `analysis_session.html` when `peer` is none.

- [ ] **Step 4: Run the tests**

Run: `pytest tests/test_analysis_pages.py -v`
Expected: PASS

- [ ] **Step 5: README and CHANGELOG lines, gate, commit**

```bash
git add src/vigil/web/analysis_pages.py src/vigil/web/templates/analysis_project.html \
  src/vigil/web/templates/analysis_session.html tests/test_analysis_pages.py README.md CHANGELOG.md
git commit -m "feat(web): a project's analysis page"
```

---

### Task 3: The verdict

Spec section 7. The prompt text is fixed by the spec. Copy it exactly.

**Files:**
- Modify: `src/vigil/review/prompt.txt`, `src/vigil/review/schema.py`, `src/vigil/review/runner.py`, `src/vigil/review/store.py`
- Create: `src/vigil/index/migrations/0008_review_verdict.sql`
- Modify: `src/vigil/peers.py` (`review_from_dict`), `src/vigil/web/review.py` (`ReviewOut`, `review_fragment` context), `src/vigil/commands/review.py` (`render`)
- Modify: `src/vigil/web/templates/_review.html`, `src/vigil/web/pages.py` (`session_last_activity` in both session pages' context), `src/vigil/web/analysis_pages.py` (the same)
- Modify: `README.md` (the Review section says it gives a verdict), `CHANGELOG.md`
- Test: `tests/test_review_runner.py`, `tests/test_review_store.py`, `tests/test_review_web.py`, `tests/test_peers.py`, `tests/test_analysis_pages.py`, `tests/test_commands.py`

**Interfaces:**
- Consumes: Task 1's `analysis_session.html` verdict section (it includes `_review.html`), `vigil.analysis.load_report`, `summary_of`, `vigil.analysis.render.render_session(report) -> str`.
- Produces:
  - `@dataclass(frozen=True) class Verdict: efficient: bool; summary: str` in `vigil.review.schema`.
  - `parse_verdict(data: Any) -> Verdict | None` in `vigil.review.schema`. It returns None unless `data["verdict"]` is an object with a boolean `efficient` and a non-empty string `summary`. The summary is cleaned to `MAX_TEXT`. `parse_output` keeps its signature.
  - `SCHEMA["properties"]["verdict"]` with `efficient` (boolean) and `summary` (string, the description "Why, in one to three sentences, at most 500 characters."). `required` becomes `["verdict", "suggestions", "token_advice"]`.
  - `build_prompt(numbers, catalog, default_flags, analysis: str) -> str`, which fills `$analysis`.
  - `_Outcome.verdict: Verdict | None`.
  - `finish(..., verdict: Verdict | None = None)`.
  - `Review.verdict: Verdict | None = None`, the last field, so `PeerReview` keeps working.
  - `review_to_dict` adds `"verdict": {"efficient", "summary"} | None`.
  - `ReviewOut.verdict: VerdictOut | None`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_review_runner.py
def test_prompt_is_the_approved_text() -> None:
    text = build_prompt(NUMBERS, CATALOG, (), "ANALYSIS-TEXT")
    assert 'Put that judgement in "verdict"' in text
    assert 'When "efficient" is true, give none. Do not pad.' in text
    assert "only where they would save a significant amount; otherwise leave it empty." in text
    assert "vigil's analysis of the transcript" in text and "ANALYSIS-TEXT" in text
    assert text.index("ANALYSIS-TEXT") > text.index("Numbers vigil computed")

def test_parse_verdict() -> None:
    assert parse_verdict({"verdict": {"efficient": True, "summary": "Fine."}}) == Verdict(True, "Fine.")
    assert parse_verdict({"verdict": {"efficient": "yes", "summary": "x"}}) is None
    assert parse_verdict({"verdict": {"efficient": False, "summary": ""}}) is None
    assert parse_verdict({}) is None
    long = parse_verdict({"verdict": {"efficient": False, "summary": "\x1b[2J" + "a" * 900}})
    assert long is not None and len(long.summary) == 500 and "\x1b" not in long.summary

def test_schema_requires_verdict() -> None:
    assert SCHEMA["required"] == ["verdict", "suggestions", "token_advice"]

def test_review_stores_verdict(fake_claude_answering: ...) -> None:
    # fake claude answers {"verdict": {"efficient": false, "summary": "S"}, "suggestions": [...], ...}
    # run_review -> get_review(...).verdict == Verdict(False, "S")

def test_review_without_verdict_still_done(fake_claude_answering: ...) -> None:
    # fake claude answers the old shape; status "done", verdict None, suggestions kept

def test_begin_review_unreadable_analysis(...) -> None:
    # load_report raising OSError: the prompt holds "(not available)" for $analysis, review starts

# tests/test_review_store.py
def test_migration_0008_old_rows_have_no_verdict(...) -> None: ...
def test_review_to_dict_verdict(...) -> None: ...      # {"efficient": True, "summary": "S"} and None

# tests/test_peers.py
def test_peer_review_with_verdict() -> None: ...       # cleaned, 500 cap
def test_peer_review_without_verdict() -> None: ...    # older peer: verdict None, rest unchanged

# tests/test_review_web.py and tests/test_analysis_pages.py
def test_fragment_shows_verdict(...) -> None:
    # "Ran efficiently" for True, "Could go better" for False, the summary, then the suggestions
def test_contradictory_answer_shown_as_given(...) -> None:
    # efficient True with two suggestions: heading "Ran efficiently" and both suggestions shown
def test_verdict_out_of_date_note(...) -> None:
    # session last_activity_at after review.created_at -> "The session continued after this review"
def test_old_review_renders_as_before(...) -> None:  # verdict None: no verdict heading

# tests/test_commands.py, beside test_review_cli_prints_suggestions
def test_cli_prints_verdict_first(...) -> None:
    # render(review) starts with "Verdict: ran efficiently. S" (or "could go better")
```

- [ ] **Step 2: Run them to see them fail**

Run: `pytest tests/test_review_runner.py tests/test_review_store.py tests/test_peers.py tests/test_review_web.py tests/test_analysis_pages.py -v`
Expected: FAIL (`Verdict`, `parse_verdict` not defined, the prompt assertions)

- [ ] **Step 3: Rewrite `prompt.txt`.** Use the block in spec section 7 exactly. Replace the second paragraph and the `token_advice` sentence, and add the analysis block after `$numbers`. Leave the bracketed "unchanged" markers out: those parts stay as they are in the file.

- [ ] **Step 4: Schema, runner, and store.**
  - Schema: add `Verdict`, `parse_verdict`, and the schema property.
  - Runner, `begin_review`: build `analysis = render_session(summary_of(load_report(conn, row)))`, falling back to `"(not available)"` on OSError, and pass it to `build_prompt`.
  - Runner, `interpret`: set `verdict=parse_verdict(answer)`, and pass it through to `complete_review` and `finish`.
  - The migration:

```sql
-- The verdict of a review (spec 2026-11-28-analysis-in-the-browser §7); NULL for reviews made
-- before it, and for an answer without a valid one.
ALTER TABLE reviews ADD COLUMN verdict_efficient INTEGER CHECK (verdict_efficient IN (0, 1));
ALTER TABLE reviews ADD COLUMN verdict_summary TEXT;
```

  - Store: `_review` builds `Verdict` only when both columns are non-null.

- [ ] **Step 5: Peers, API, CLI, and template.**
  - Peers: `review_from_dict` reads `verdict` through `parse_verdict({"verdict": data.get("verdict")})`.
  - API: add `VerdictOut(efficient: bool, summary: str)`.
  - CLI: `render` puts `Verdict: ran efficiently. <summary>` or `Verdict: could go better. <summary>` first.
  - `_review.html`: when `review.verdict` is set, show an `<h4>` with "Ran efficiently" or "Could go better", then the summary, above the suggestions. The suggestions and advice stay as they are.
  - Out-of-date note: when `session_last_activity` is set and later than `review.created_at`, add "The session continued after this review" after the date. Pass `session_last_activity = row.last_activity_at` from `session_page`, `peer_session_page`, `review_fragment`, and both analysis pages.

- [ ] **Step 6: Run the tests**

Run: `pytest tests/test_review_runner.py tests/test_review_store.py tests/test_peers.py tests/test_review_web.py tests/test_analysis_pages.py -v`
Expected: PASS, with the existing argv test unchanged.

- [ ] **Step 7: README and CHANGELOG lines, gate, commit**

```bash
git add src/vigil/review src/vigil/index/migrations/0008_review_verdict.sql src/vigil/peers.py \
  src/vigil/web/review.py src/vigil/web/pages.py src/vigil/web/analysis_pages.py \
  src/vigil/web/templates/_review.html src/vigil/commands/review.py tests README.md CHANGELOG.md
git commit -m "feat(review): a verdict on whether the session ran efficiently"
```

---

### Task 4: The hub link and serving on the LAN

Spec sections 10 and 11. Independent of Tasks 1 to 3: the link points at a page the machine serves once Task 1 is there, and a machine without it answers 404.

**Files:**
- Modify: `src/vigil/web/templates/hub_session.html`, `src/vigil/web/templates/_session_row.html`
- Modify: `README.md` (new section "Opening a machine's pages from the hub", linked from Remote access), `CHANGELOG.md`
- Test: `tests/test_hub_pages.py`

**Interfaces:**
- Consumes: `row.machine_url` (from `[[machines]] url`, already on `HubSession`).
- Produces: nothing new in code.

- [ ] **Step 1: Write the failing tests**

```python
def test_hub_session_links_analysis_on_machine(...) -> None:
    # [[machines]] url = "http://laptop.example.com:7787"
    page = client.get(f"/machines/laptop/sessions/{SID}").text
    assert f'href="http://laptop.example.com:7787/sessions/{SID}/analysis"' in page
    assert "Analysis on laptop" in page

def test_hub_row_links_analysis_on_machine(...) -> None:  # the same href on the hub's list

def test_hub_no_url_no_analysis_link(...) -> None:
    assert "Analysis on" not in client.get(f"/machines/desktop/sessions/{SID}").text
```

- [ ] **Step 2: Run them to see them fail**

Run: `pytest tests/test_hub_pages.py -v`
Expected: FAIL

- [ ] **Step 3: Add the link** next to "Resume on <machine>" in both templates: `<a href="{{ row.machine_url }}/sessions/{{ row.session_id|urlencode }}/analysis" rel="noopener">Analysis on {{ row.machine }}</a>`. The row template uses `s` instead of `row`.

- [ ] **Step 4: Run the tests**

Run: `pytest tests/test_hub_pages.py tests/test_hub_mode.py -v`
Expected: PASS

- [ ] **Step 5: Write the README section** from spec section 11, with placeholders only. It covers:
  - the `[server]` table: `bind = "0.0.0.0"`, `token_file` (mode 0600), and `allowed_hosts = ["laptop.example.com"]`;
  - the hub's `[[machines]]` `url`;
  - the login on the first visit;
  - the restart;
  - the Windows 11 steps for WSL2 in mirrored mode, saying exactly where each runs ("Start menu, type Terminal, right-click, Run as administrator; in the PowerShell tab run:"):
    - a Hyper-V firewall rule allowing inbound TCP 7787 for the WSL VM creator id `{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}` (`New-NetFirewallHyperVRule`);
    - a check of `Get-NetFirewallHyperVVMSetting`;
    - the check from the other machine with `curl -I http://desktop.example.com:7787/login`;
  - the risks: clear-text token on the LAN, and anyone on the LAN can try it.

Check the PowerShell commands against Microsoft's "Accessing network applications with WSL" and "Configure Hyper-V firewall" pages before writing them, and say in the PR that the author tries them on the desktop.

- [ ] **Step 6: CHANGELOG line, privacy grep, gate, commit**

```bash
git add src/vigil/web/templates/hub_session.html src/vigil/web/templates/_session_row.html \
  tests/test_hub_pages.py README.md CHANGELOG.md
git commit -m "feat(hub): link a session to its analysis on its machine; LAN setup steps"
```

---

## Order and parallel work

- Task 1 goes first.
- Tasks 2 and 3 both build on Task 1. They touch different files, except:
  - `analysis_session.html`: Task 2 adds the project link, and Task 3 adds nothing to it beyond the context variable.
  - `analysis_pages.py`: Task 3 adds `session_last_activity` to its context.
  - `README.md` and `CHANGELOG.md`, which are append points.
- Task 4 is independent and can run at any time.
- Suggested merge order: 1, 4, 2, 3.
