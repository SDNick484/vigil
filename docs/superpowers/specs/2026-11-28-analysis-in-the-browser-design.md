# Analysis in the browser: design

Status: approved by the author on 2026-11-28, including the review prompt wording in section 7. Builds on the session analysis design
(`2026-11-28-vigil-analysis-design.md`, "the analysis spec" below), which landed as #77 to #83.

## 1. Intent

`vigil analyze` answers "where did the time and tokens go, what did it cost, and what can I do
better", but only in a terminal, and only as numbers. The author wants the same answer in the
browser, from the machine's own vigil page and from the hub, and wants it to end in a judgement:
either "this ran efficiently, and here is why", or a short, ranked list of what to do differently
next time, each tied to evidence in the session.

The author reads sessions on the hub (`hub.example.com` in this document) and on each machine's
own page. The hub never computes analysis (a constraint from the analysis spec), so the hub links
to the machine that ran the session, and the analysis happens there.

## 2. Goals

1. A per-session analysis page on each machine, linked from the session page, showing the
   session report in full detail (layout "B" from the brainstorm: its own page, not a section).
2. A per-project analysis page on each machine: that machine's sessions of one project side by
   side over a time window, reached from a session's analysis page.
3. A verdict at the bottom of the session analysis page, made by Claude, run only when the author
   clicks, and saved. It says either that the session ran efficiently (with a short why) or what
   to improve, ranked, with evidence.
4. From the hub's session page, a link to that session's analysis page on the machine that ran it.
5. Written steps for letting the laptop and the desktop (WSL2) serve on the LAN so the hub's links
   open from another machine.

## 3. Non-goals

- A combined, cross-machine project view. Each machine's project page shows its own sessions only.
- A project-level verdict ("across these nine sessions you keep doing X"). A natural follow-on;
  it would change the review prompt a second time, so it waits.
- Analysis on the hub, cached copies of analysis on the hub, or the hub fetching from machines.
- HTTPS on the LAN, or any new way to reach a machine from outside the LAN.
- New charts libraries or a JavaScript build. The pages are server-rendered Jinja like the rest.

## 4. Anti-goals (would make this a failure even if it works)

- A verdict that runs on page load, on a schedule, or without a click. Each one costs money.
- A verdict that pads: inventing improvements for a session that went fine. "Nothing significant"
  must come back as "ran efficiently", plainly.
- A page that shows `0` where the transcript recorded nothing. Absent data reads "not recorded",
  as the analysis spec already requires of its report (`seen: false`, null).
- Transcript content on the analysis pages beyond what the report allows (names, ids, counts,
  sizes, timings, line numbers, validated pull request links). The verdict's text is the one
  exception and is labelled as Claude's (section 7).
- Real hostnames, LAN addresses, or tokens in anything committed, including the setup steps.

## 5. Constraints

Everything in `CLAUDE.md` holds. The ones this work touches:

- The review command line does not change. Its flags are fixed and changing them needs the
  author's approval; this design changes only the prompt text and the schema, which also needs
  the author's approval (section 7 is that request).
- Review suggestions are untrusted: every text field is cut to 500 characters and they act only
  through the allow-lists. The verdict's text is treated the same way.
- Analysis is local and peer-forwarded; a hub neither computes nor stores it.
- Hub mode never runs `claude`.
- Binds to `127.0.0.1` unless remote access is configured.
- Every PR updates `CHANGELOG.md` under `[Unreleased]`, and the repo is public.

## 6. What the author decided

- **Layout B.** The session's analysis is its own page, linked from the session page.
- **Full detail** on that page, not a summary.
- **The verdict is Claude's**, not rules ("Deeper"), runs **on click**, and covers how to improve
  next time or, when there is nothing significant, says it ran efficiently.
- **The hub links to the machine's page**, and analysis happens there.
- **Machines serve on the LAN** so those links work from another machine. The author accepts the
  wider attack surface and plain HTTP on the LAN. The desktop's WSL2 is in mirrored networking
  mode.
- **The project page is in scope**, reached from a session's analysis page, with no verdict.

## 7. The verdict, as an upgrade of Review (needs the author's approval)

Review already does most of what the verdict needs: it forks the session with no tools and no MCP
servers, runs under a budget, stores its result, shows ranked suggestions with evidence, and lets
the author Apply a flag or file suggestion through the allow-lists. The verdict is Review with two
changes, so there is one Claude-made judgement of a session, not two that can disagree.

**Prompt (`src/vigil/review/prompt.txt`).** A new `$analysis` placeholder, filled with the
session report as `render_session` prints it (the text `vigil analyze` shows, every line within
its width). It holds names and figures only, and gives Claude the time split, the slow and failed
calls, the subagents, the skills, the compactions, and the cost Claude Code recorded. Approving
this document approves the prompt below exactly; any other wording comes back to the author.
The first paragraph, the "Kinds of suggestion" list, the length limits, and everything from
"Flags this session was launched with" on are unchanged. The second paragraph and the token
advice sentence are replaced, and the analysis block is added after the numbers:

```
Your reader is the person who ran this session. First judge whether it ran efficiently for what
it set out to do: where the time, the tokens, and the cost went, and whether any of it was
wasted. Put that judgement in "verdict": "efficient" is true when nothing would make a
significant difference, and "summary" says why in one to three sentences, naming the biggest
uses of time, tokens, and cost.

Then give what would make sessions like this one go better or cost less, and tie each
suggestion to evidence in this session (a turn number, a transcript line number from the
analysis below, or a short quote). Rank the suggestions by expected benefit, most first, and
give at most ten. When "efficient" is true, give none. Do not pad.

[Kinds of suggestion: unchanged]

Separately, in "token_advice", give a few short points on using fewer tokens, drawing on the
numbers below, only where they would save a significant amount; otherwise leave it empty.

[Length limits: unchanged]

Numbers vigil computed from the transcript:
$numbers

vigil's analysis of the transcript (names, counts and timings only; "line" is a line number in
the transcript file):
$analysis

[Flags and catalog: unchanged]
```

**An answer that contradicts itself** (`efficient` true with suggestions, or false with none) is
shown as given: the heading follows `efficient`, and the suggestions and advice are listed under
it. Nothing is dropped, because a suggestion the author can ignore costs less than one silently
thrown away. (My call.)

**An out-of-date verdict.** When the session has activity after the review started, the verdict
block says "The session continued after this review" next to its date. (My call.)

**Schema (`src/vigil/review/schema.py`).** A new required top-level `verdict` object:

| Field | Type | Rule |
| --- | --- | --- |
| `efficient` | boolean | True when nothing would make a significant difference. |
| `summary` | string | At most 500 characters, cleaned like every other text field. |

`parse_output` reads it the way it reads suggestions: an invalid or missing verdict is dropped,
never failing the review; the review is then shown as before, with no verdict.

**Storage.** Migration `0008` adds nullable `verdict_efficient` and `verdict_summary` columns to
the reviews table. Older reviews have neither and show as they do now.

**Where it shows.** The same review appears on the session page (as today) and at the bottom of
the session analysis page, which shows the newest review of that session and a button labelled
"Get the verdict" (or "Run it again" once one exists). The button starts a review through the
existing endpoint, including through a peer. While it runs, the block reloads itself as the review
block does now. The verdict is drawn above the suggestions: a short "Ran efficiently" or "Could go
better" heading, the summary, then the suggestions with their Apply actions and the token advice,
using the existing `_review.html` partial.

**`vigil review`** prints the verdict before the suggestions.

## 8. The session analysis page

**Address.** `GET /sessions/{id}/analysis` (local, `local_only`), and
`GET /peers/{peer}/sessions/{id}/analysis` for a peer's session, filled from the peer-forwarded
analysis endpoint that already exists. The session page (local and peer) gets an "Analysis" link.
A peer's full report may not be cached and can take longer than the peers' 3 second timeout; the
builder gives this one forwarded request a longer timeout (on the order of 30 seconds) and shows
"the peer did not answer in time" when it runs out. A peer session's analysis page has no project
link, since the project page is local only. (My calls.)

**Content.** Built from the session report with `detail=full`, top to bottom:

1. Headline figures: active time against the span, cost as Claude Code recorded it (labelled as
   reported and possibly partial), and the main cache hit share.
2. Where the time went: model, tools, waiting on the author, background, and unknown, as a
   horizontal bar drawn with CSS, plus the longest idle gaps.
3. Where the tokens went: by model, by skill, by subagent, by MCP server, by plugin; main and
   subagents shown apart.
4. Tools: per tool calls, failures, denials, time, and result size; the slowest and largest calls;
   the failures; repeats after a failure and exact repeats.
5. Subagents, compactions (before and after tokens), interrupts, hooks, permissions, errors, and
   pull requests (as links, already validated by the report).
6. The longest exchanges.
7. The verdict block (section 7).

Each item that names a record shows its transcript line number, as the CLI does.

**Missing data.** A section whose report part is null or `seen: false` shows "not recorded", never
a zero. A transcript that cannot be read gives the page's own "cannot be read" message with the
404 the API already returns.

**Size.** The detail lists can be long. Lists on the page are capped as the summary caps them
(ten slowest, twenty failures, and so on), with the full list behind a `<details>` element.

## 9. The project page

**Address.** `GET /projects/analysis?project=<key>&since=<when>&until=<when>` (local,
`local_only`). The key is a query parameter because project keys hold slashes, as the API already
does. `since` and `until` take what the CLI takes (`14d`, `36h`, or an ISO 8601 date or time);
`since` defaults to 14 days.

**Content.** From the project report (analysis spec 8.3): what was asked for, a small form to
change the window, one row per session (start, active time, prompts from the author, turns,
subagents, failed calls, pull requests, cost), each linking to its session analysis page; the
totals over the window; the breakdowns by model, skill, and tool; one line per day; and the
omitted and truncated notes. No verdict.

**Scope.** This machine's sessions only. Peers' sessions are not included, because the project
report is not peer-forwarded and this design does not add that.

## 10. The hub link

The hub already has each machine's address: `[[machines]] url` in its config, used today for
"Resume on <machine>". The hub session page, and each hub list row that has a Resume link, gets
"Analysis on <machine>" linking to `{machine_url}/sessions/{id}/analysis`. No `url`, no link. No
new setting, no push change, and the hub still never requests the machine.

## 11. Serving on the LAN (documentation and configuration)

No code is required: vigil already accepts `server.bind = "0.0.0.0"` with remote access
configured, keeps loopback working without a token, and logs a browser in with a `full` token.
The work is a README section, "Opening a machine's pages from the hub", with placeholders only:

- On each machine: `server.bind = "0.0.0.0"`, a `full` token file (mode 0600), and
  `server.allowed_hosts` naming the machine's LAN host name (`laptop.example.com`).
- On the hub: `url = "http://laptop.example.com:7787"` in that machine's `[[machines]]` entry.
- First visit from another machine: the login page, with the `full` token.
- Gentoo/OpenRC: restart with `vigil upgrade` or the service, and allow 7787 in any host firewall.
- Windows 11 for WSL2 in mirrored mode, written for someone who does not use Windows: which app to
  open (Terminal as administrator, PowerShell), the exact command to allow inbound TCP 7787 to WSL
  (a Hyper-V firewall rule for the WSL VM creator id, plus a Windows Defender Firewall rule if the
  first is not enough), and how to check it from the laptop (`curl -I http://desktop.example.com:7787/login`).
  The builder verifies the exact commands against Microsoft's WSL networking documentation; the
  author tries them on the desktop.
- The risks, stated plainly: the token travels in clear text on the LAN, and anyone on the LAN can
  try it.

## 12. Testing

- Pages: render the session and project pages from the existing handmade analysis fixtures;
  assert every section, the "not recorded" cases, line numbers, the capped lists, and that no
  string outside the report's cleaned fields appears. A hub-mode app gets 404 for both pages.
- Peer page: a fake peer answering the forwarded endpoint, as the peer analysis tests do.
- Verdict: the fake `claude` returns answers with a valid verdict, an efficient verdict with no
  suggestions, a missing verdict, and an oversized or control-character summary; assert parsing,
  storage through migration 0008, the page and CLI output, and that the review argv is unchanged
  (the existing argv test keeps passing untouched).
- Prompt: `$analysis` is filled, and the prompt holds no transcript text beyond the report's.
- Hub: the link appears with a `url` and not without, on the session page and list row.
- The privacy grep and the verification gate as usual.

## 13. Left to the builder

- Template structure and partials, CSS for the bars and tables, and the exact wording on the pages
  (plain, no dashes in prose, Oxford comma).
- How the project page's window form submits (a GET form is enough).
- Whether the session page's link reads "Analysis" or "Where the time went".
- How the work splits into PRs. A natural split: the session page; the project page (builds on
  the first); the verdict (prompt, schema, migration, and both displays; builds on the first); the
  hub link and the LAN section (independent).

## 14. My calls (not the author's)

- The verdict is an upgrade of Review rather than a second, separate Claude call.
- Review keeps `$numbers` and gains `$analysis`, rather than replacing one with the other.
- The verdict's shape: a boolean and a 500-character summary.
- Peer sessions get the analysis page (the forwarding exists); the project page stays local only.
- The hub list row gets the link too, not only the hub session page.
- `vigil review` prints the verdict.
- Token advice becomes optional: empty when there is no significant saving.
- A self-contradicting answer is shown as given, under the heading `efficient` picks.
- A verdict older than the session's last activity says so.
- The peer analysis request gets a longer timeout than other peer requests.
