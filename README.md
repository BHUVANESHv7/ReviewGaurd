# ReviewGuard: conflict-aware peer-reviewer matching

**Problem CAT2-089 · Category 2: Agentic AI Engineering**

Journal editors spend days finding qualified reviewers, and undisclosed conflicts (recent co-authors, same
institution) slip through. ReviewGuard is a multi-agent workflow. It reads a manuscript, finds expert reviewers,
vets every candidate for conflicts **in parallel**, and gives the editor a ranked shortlist in which every flag
carries its evidence. Nothing is sent until the editor approves, and invitations are idempotent.

## The unique feature

Publisher tools such as Elsevier Find Reviewers and Prophy already flag some conflicts. ReviewGuard's edge:

1. **Declaration reconciliation.** Journals ask reviewers to declare competing interests, and tools detect some
   conflicts from publication data, but the two are not compared. ReviewGuard compares them: when a reviewer
   replies, it re-checks them on current data and shows, item by item, what they declared that our data
   confirms, what our data shows that they did **not** declare, and what they declared that our data is missing.
   We found no reviewer-finding tool that does this; we have not proven that none exists.
2. **Measured coverage instead of a confidence score.** Every report says how many of the applicable checks
   actually ran and what was missing. Across the journal, declarations show how much of what reviewers
   declare our publication data confirms, and list each blind spot.
3. **Four verdicts, never a silent pass.** CLEAR / FLAG / UNVERIFIED / CONFLICT. Missing affiliations,
   an ambiguous name, an unresolvable author or a failed lookup gives **UNVERIFIED**, never CLEAR.
4. **Evidence on every decision.** For example, the shared paper (title, DOI, year), or the shared institution
   and its overlap years.
5. **Policy as config.** The 3- or 5-year window, second-degree co-authorship and free-mail domains live in
   `config/policy.yaml` and can be overridden per run.
6. **Suggested-reviewer integrity check.** This catches the fake-reviewer-email pattern behind many peer-review
   fraud retractions.
7. **A panel that covers the whole paper.** Beyond ranking individuals, ReviewGuard shows which reviewer can judge
   which part of the manuscript (method, application, data...) from their own papers, and proposes a
   complementary, conflict-free panel, naming any part nobody can cover (see "Research expertise coverage").

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m data.generate_sample          # builds data/reviewguard.db: 5,000 people, 60 manuscripts (~7 s)
uvicorn app.api:app --port 8000         # open http://localhost:8000
```

Command line, no server needed:

```bash
python -m scripts.run_demo MS-R001             # runs until the approval gate
python -m scripts.run_demo MS-R001 --years 5   # 5-year co-authorship policy
python -m scripts.run_demo MS-R001 --approve 2 # approve the top 2 and send (mock outbox: data/outbox/)
python -m pytest -q                            # unit, MCP integration, workflow, HTTP (own test fixture)
python -m scripts.ui_screenshots               # drives the UI in headless Chromium -> design/screenshots/
python -m scripts.evaluate                     # scores the dataset against the oracle -> reports/
```

**Optional real LLM.** It runs fully offline by default, using deterministic fallbacks. To use a real model,
put the key in `.env` at the project root (copy it from `.env.example`; `.env` is git-ignored):

```bash
cp .env.example .env                            # PowerShell: Copy-Item .env.example .env
# then edit .env:
GEMINI_API_KEY=...                              # tried first
OPENAI_API_KEY=...                              # tried second; any OpenAI-compatible server works:
RG_OPENAI_BASE_URL=http://localhost:11434/v1    # e.g. Ollama, with RG_OPENAI_MODEL=llama3.1
```

**Using Groq.** Groq's API is OpenAI-compatible, so it runs through the OpenAI provider. Leave `GEMINI_API_KEY`
empty (Gemini is otherwise tried first) and set:

```bash
OPENAI_API_KEY=gsk_...                              # your Groq key (console.groq.com)
RG_OPENAI_BASE_URL=https://api.groq.com/openai/v1
RG_OPENAI_MODEL=openai/gpt-oss-120b                 # or openai/gpt-oss-20b (cheaper)
```

**Several keys.** Put them in one variable, separated by commas:
`OPENAI_API_KEY=gsk_first,gsk_second` (the same works for `GEMINI_API_KEY`). They are used in turn, and the cycle
continues across runs. A key that hits a rate limit (HTTP 429) rests for the time the server asks (20 s if it
doesn't say), and a rejected key (401/403) rests for 5 minutes; the same call moves straight on to the next key.
Errors name keys only by position ("key 2/2 rate limited"), never by value.

Traces and the cost report then show the provider as `groq`. Costs use the estimates in `app/observability.py`
(gpt-oss-120b: $0.15 / $0.60, gpt-oss-20b: $0.075 / $0.30 per 1M input / output tokens); check Groq's current
pricing.

`app/config.py` loads `.env` on import; variables already set in the shell take precedence, and empty values fall
back to the defaults. Every other setting (paths, timeouts, limits, demo fault injection) is listed in
`.env.example`. Tests and `scripts/ui_screenshots.py` ignore `.env`, so they stay offline and deterministic.

### Real data from OpenAlex (a separate database)

The synthetic dataset and real OpenAlex data live in two separate files, and the app uses whichever one
`RG_DB_PATH` points to. Importing never touches `data/reviewguard.db`: the importer refuses any database that
already holds other data.

1. Get a free key at <https://openalex.org/settings/api> and put it in `.env`: `OPENALEX_API_KEY=...`
2. Import (about 1-2 minutes for two topics):

   ```bash
   python -m data.ingest_openalex --search "graph neural networks" --search "federated learning" --per-query 200 --manuscripts 8
   ```

   This writes `data/openalex.db`:
   - papers matching each search, with their authors (and ORCIDs) and institutions;
   - `--manuscripts N` recent papers become test manuscripts (`MS-OA001`...). Each is removed from the paper
     tables and never re-imported, so it looks unpublished. Its authors' full publication history since `--since`
     is fetched too, so the conflict rules have co-authors and institutions to check;
   - record links (`data/link_records.py`) and demo editor accounts in `data/demo_users-openalex.json` (reviewer
     accounts too, when a manuscript fits the declaration demo).

   Run it again with other `--search` topics to add to the same file. `--db` writes somewhere else.
3. Start either dataset. Each script sets every path itself:

   | Script | Database | Mock outbox | Address |
   |---|---|---|---|
   | `.\run-synthetic.ps1` | `data/reviewguard.db` | `data/outbox/` | http://localhost:8000 |
   | `.\run-openalex.ps1` | `data/openalex.db` | `data/outbox-openalex/` | http://127.0.0.1:8001 |

   Both can run at the same time. They use different host names because browsers share cookies across ports, so
   signing in on one would otherwise sign you out of the other. If PowerShell blocks scripts, run
   `powershell -ExecutionPolicy Bypass -File .\run-openalex.ps1`. Add `-Demo` for the one-click demo sign-in,
   the role switcher and the demo clock (`RG_DEMO_MODE=1`). The header shows which data a server runs on
   ("Data: OpenAlex" or "Data: synthetic"); `GET /api/health` and `/api/auth/me` return it as `dataset`.

   Real data has no scripted replies, so reviewers answer in the reviewer portal (`#/my`). The Invitations page
   shows those answers ("Accepted in reviewer portal", "Invitation withdrawn"), and their declarations are
   compared with the evidence under Declarations.

On a trial import (2 topics, 200 papers each, 4 manuscripts: 2,374 papers and 7,391 authors in total), every
manuscript author was identified and every run reached the approval step. Each manuscript had 1-10 CONFLICT and
1-4 FLAG candidates from shared papers, institutions and co-authors, each with DOI evidence.

What real data lacks: reviewer load (everyone has 0 active reviews, so R8 never fires), institution email domains,
emails (so R7 and email-based author matching don't apply), scripted reviewer replies, and ground truth, so
`scripts.evaluate` can't score it. Author disambiguation is OpenAlex's: two people with a common name merged into
one record show up as false conflicts.

## Sign-in and roles

Everyone signs in (`app/auth.py`, standard library only). Passwords are hashed with `hashlib.scrypt`. The session
is a random token in an HttpOnly, SameSite=Strict cookie; only its SHA-256 is stored. Set `RG_COOKIE_SECURE=1`
behind HTTPS.

| Role | Can use |
|---|---|
| **editor** | Everything for the journal: queue, runs, shortlist, invitations, declarations, policy, audit. `is_senior` marks the editor-in-chief (escalations). |
| **reviewer** | Only `/api/reviewer/*`: their own invitations, declarations and clarification requests. Never other candidates' evidence, rankings, other reviewers or editor notes. |
| author | Reserved; no author screens yet. |

Authorization is enforced server-side for every `/api` request by one middleware: 401 when not signed in, 403 for
the other role's endpoints. A reviewer asking for someone else's invitation gets 404. Hiding links in the UI is
only a convenience. Audit entries name the signed-in user; a name typed into a request is no longer trusted.

**Demo accounts.** `python -m data.generate_sample` (or `python -m data.seed_users`) seeds 2 editors (one senior)
and 3 reviewers linked to real author records, and lists them in `data/demo_users.json` (git-ignored; local demos
only). The reviewers are picked by an offline probe run: three CLEAR candidates of one manuscript, one of whom
shared an institution with a manuscript author years ago, outside the conflict window. With `RG_DEMO_MODE=1` the
header has a **role switcher** to show both sides without signing out.

## Editor UI

A single-page app in `app/static/` built from the Stitch design (`design/stitch/`). It has no build step and no
framework: plain HTML, hand-written CSS (the DESIGN.md tokens as custom properties) and vanilla ES modules, served at
`/` and `/static`. Google Fonts load when online; every font stack has a system fallback, and the icons are inline
SVG, so the app works offline. Avatars are initials, never photos.

| Route | Screen |
|---|---|
| `#/queue` | Manuscripts with their latest run: stat tiles, search, status filters, one action per status (Start, Watch live run, Review candidates, Resume, View invitations) |
| `#/manuscripts/new` | New manuscript: repeatable authors and suggested reviewers, inline validation (client-side, plus the server's 422 `details`) |
| `#/manuscripts/{id}` | Abstract, authors, suggested reviewers, per-run policy controls (3-, 5- or N-year window, sent as `policy_overrides`), previous runs |
| `#/runs/{id}` | Live pipeline over SSE (reconnects with `?after=`): 8-step stepper with durations, topic chips with their provider, widen and injection banners, verdict counters, vetting ledger, execution telemetry. Moves to Review at the approval gate. A failed run shows the step it stopped at and a Resume button |
| `#/runs/{id}/review` | Shortlist matrix; Recommended (score split into expertise and availability, reason, matched papers, load); Needs judgement (each override needs a written justification); Clear but overloaded; Hard conflicts (locked); sticky approval bar; a confirmation dialog that lists exactly who gets emailed |
| `#/runs/{id}/candidates/{cid}` | Reviewer dossier (side panel on desktop, full screen on mobile): verdict, profile, matched papers with similarity, evidence with DOI links, an 8-row verification matrix (pass / hit / skipped) with coverage (how many applicable checks ran, and what was missing), declaration vs evidence once the reviewer has replied, override decision |
| `#/runs/{id}/invitations` | Created vs already sent ("no duplicate email was sent"), send errors, approval record; replies: record a reply with the declared competing interests, **Check replies** re-checks accepting reviewers on current data and shows each declaration as consistent / needs attention / data gap |
| `#/runs/{id}/report` | Totals, an SVG chart of time per step, tool table (calls, latency, retries, failures), LLM table (tokens, cost), event timeline |
| `#/policy` | Every Policy field with plain-English help (writes `config/policy.yaml`, audited) |
| `#/audit` | Data coverage from reviewer declarations (declared relationships our data confirmed, blind spots), then approvals with override justifications, invitation batches, reviewer replies, declaration checks, policy changes |

Layouts: desktop (≥ 1025 px) has a sidebar and a 12-column grid with two-pane screens; tablet has an icon rail and
6 columns; mobile (< 768 px) has a bottom tab bar and a sticky action bar. Accessibility: semantic landmarks, a skip
link, visible focus, focus moved to each new page's heading, focus-trapped dialogs that close on Esc, an `aria-live`
region for streaming updates, and verdicts always shown as icon plus text. All server data passes through an
escaping `html` template tag before it reaches the DOM.

The UI shows only data the backend returns. Rules are deterministic, so there are no confidence percentages: every
verdict shows its evidence instead.

### API endpoints added for the UI

| Endpoint | Returns |
|---|---|
| `GET /api/manuscripts` | Each manuscript with its author names and `latest_run` (id, status, updated_at, verdict counts, error, step) |
| `GET /api/runs?manuscript_id=` | Runs of one manuscript, with verdict counts and window |
| `GET /api/runs/{rid}` | Adds `progress` = {current_node, step_index 1-8, total_steps, vetted, total_candidates, node_ms} and `injection_detected` |
| `GET /api/runs/{rid}/candidates/{cid}` | Candidate, conflict report (with `checks` and `profile`), rank, category, approval/invitation state, latest `reconciliation` (404 if absent) |
| `POST /api/runs/{rid}/approve` | Now takes `justifications: {id: text}`; every id in `override_ids` needs ≥ 10 characters, else 422 with `details` |
| `GET /api/audit?limit=100` | Audit log, newest first |
| `GET /api/runs/{rid}/responses` | Each invited reviewer: reply (`awaiting` / `declined` / `accepted`), declaration and latest reconciliation, plus a summary |
| `POST /api/runs/{rid}/responses` | Record a reviewer's reply: `{invitation_id, accepted, declaration}`. An acceptance needs a declaration (`{"none_declared": true}` or `items`); the first reply on file wins |
| `POST /api/runs/{rid}/reconcile` | For finished runs: fetch replies, re-check each accepting reviewer on current data, compare with their declaration (`confirmed` / `undeclared` / `data_gap` / `outside_policy` / `outside_data`). If a re-check lookup fails, compares with the invitation-time report and says so |
| `GET /api/coverage` | Journal-wide coverage from reconciled declarations: declared co-authorships/institutions, how many our data confirmed, and each blind spot (`not_found` or `check_skipped`). Runs also carry `coverage` (vetted/invited reviewers checked completely, missing checks by rule) and each candidate its own (`ran` of `applicable` checks; checks disabled by policy or not applicable are not counted against it) |
| `PUT /api/policy[?editor=]` | Validates with the Policy model, writes `config/policy.yaml`, audits the change set |
| `POST /api/auth/login` · `POST /api/auth/logout` · `GET /api/auth/me` | Sign in (sets the session cookie), sign out, current user (`{"user": null}` when signed out) |
| `GET /api/auth/demo-users` · `POST /api/auth/demo-switch` | Demo mode only: the seeded demo users, and becoming one of them |
| `GET /api/reviewer/invitations[/{iid}]` | Reviewer only: their own invitations (title, abstract, keywords, status; never the authors) |
| `POST /api/reviewer/invitations/{iid}/respond` | Reviewer: `{response: accepted \| declined}` for their own invitation (first answer wins) |
| `POST /api/reviewer/invitations/{iid}/declaration` | Reviewer: `{answers: [{question_id, answer, details}], free_text}`; a new permanent version each time |
| `POST /api/reviewer/invitations/{iid}/clarification` | Reviewer: `{event_id, response, explanation}` answers an open request about their own declaration |
| `GET /api/declarations/cases[?status=]` | Editor: declaration cases (awaiting_reviewer, awaiting_editor, escalated, resolved, closed_conflict, closed_unresolved) |
| `GET /api/declarations/cases/{cid}` | Editor: the case with every declaration version, results and evidence, events, verdict, correction notes |
| `POST /api/declarations/cases/{cid}/actions` | Editor: `{action, reason, message?, correction?}`; actions `dismiss`, `request_clarification`, `confirm_conflict`, `mark_unresolved`, `escalate` |
| `GET /api/reviewer/invitations/{iid}/manuscript` | Reviewer: the full manuscript once the declaration is cleared (403 before); no authors when double-blind |
| `POST /api/manuscripts/{mid}/consent` | Editor: `{ai_consent: granted \| refused \| not_asked, note}` records the author's decision (or a withdrawal); `GET /api/manuscripts/{mid}` returns `ai_consent` and its history |
| `GET /api/runs/{rid}/send-checklist?selection=` | Editor: the checklist for `{"reviewer_ids", "override_ids", "justifications"}` (JSON): each item `pass`/`fail` with a reason and a fix link. `POST .../approve` re-runs it and answers 409 with the failing items |
| `POST /api/runs/{rid}/topics` | Editor: `{topics, keywords, components}` confirms (and may edit) the extracted topics while the run is `awaiting_topics`; 422 on invalid input, 409 when not paused |
| `POST /api/runs/{rid}/panel` | Recompute the expertise panel: `{size, include, exclude}`; 422 when a CONFLICT reviewer is added |
| `GET /api/runs/{rid}/followups` | Invitation statuses (`SENT` / `ACCEPTED` / `DECLINED` / `NO_RESPONSE`) and follow-up notices, as of the last check |
| `POST /api/runs/{rid}/followups/check` | "Check now": derive each invitation's status with the app clock and create notices for declines and overdue invitations |
| `POST /api/notices/{nid}/invite` | `{editor}`: the editor approves the suggested next reviewer; re-validated, sent once (repeat calls return `already_invited`) |
| `POST /api/notices/{nid}/widen` | `{editor}`: start a new run with a larger candidate pool (202, with the new run id) |
| `POST /api/notices/{nid}/dismiss` | `{editor}`: close a notice without acting |
| `POST /api/dev/clock` | Demo mode only (`RG_DEMO_MODE=1`, else 404): `{advance_hours}` moves the app's clock forward |
| `POST /api/dev/invitations/{iid}/response` | Demo mode only: `{response: accepted \| declined}` simulates a reviewer's answer |
| `GET /api/runs/{rid}` | Also `llm_disclosure`: `{sent, text, fields, redacted, providers, calls, chars}`, from the audit log (no content) |

Each `ConflictReport` also carries `competitor` (`true` / `false`, or `null` when the check is off or its lookup
failed) and `competitor_papers` (title, year, DOI, similarity of each matching recent paper).

Each `ConflictReport` now carries `checks` (one `RuleCheck` per rule R1-R8 with status `pass`, `hit` or `skipped`,
plus a summary; e.g. R2/R3 are skipped when there is no affiliation, R7 when the person was not author-suggested) and
`profile` (ORCID, email domain, affiliations with years, papers indexed, matched works), built from data the Conflict
Checker already fetches. The justification rule is enforced at the HTTP layer, so scripts that call `JobManager.approve`
directly keep working. Justifications are stored in the run's approval state and in the audit log.

### Screenshots

`python -m scripts.ui_screenshots` runs the whole flow at 1440×900 and 390×844 against fresh copies of the
planted test fixture (so each screen shows a known case). It goes
queue → MS-001 → 3-year run → live pipeline → review → dossier → override a FLAG with a justification → approve →
invitations → check replies (the mock inbox delivers scripted ones; the overridden R3 reviewer declared nothing, so it
needs attention) → record a reply by hand (a co-authorship our data lacks: a data gap) → dossier with declaration and
coverage → report → audit with data coverage → policy, then MS-001 with a 5-year window, MS-007 (unresolved author: empty
shortlist with an explanation), MS-008 (injection banner), and a run started with `RG_CRASH_BEFORE=rank_candidates`
that is then resumed. It fails on any console error, page error or horizontal overflow. Add `--out <dir>` to check
the UI without overwriting the committed screenshots.

| | |
|---|---|
| ![Queue](design/screenshots/desktop-01-queue.png) | ![Failed run with Resume](design/screenshots/desktop-25-failed-run.png) |
| ![Review](design/screenshots/desktop-09-review-selected.png) | ![Dossier](design/screenshots/desktop-08-dossier-matrix-override.png) |
| ![Confirm](design/screenshots/desktop-10-approve-confirm.png) | ![Report](design/screenshots/desktop-17-report.png) |
| ![Replies checked](design/screenshots/desktop-14-replies-recorded.png) | ![Declaration vs evidence](design/screenshots/desktop-15-dossier-declaration.png) |
| ![Data coverage](design/screenshots/desktop-19-audit-full.png) | ![Record a reply](design/screenshots/desktop-13-reply-form.png) |

Mobile: ![Queue](design/screenshots/mobile-01-queue.png) ![Review](design/screenshots/mobile-09-review-selected.png)
![Dossier](design/screenshots/mobile-08-dossier-matrix-override.png)

## Declaration reconciliation and coverage

A run ends when invitations are sent; replies come later. When a reviewer accepts, they declare their competing
interests as structured items: a type (co-authorship, institution, advisor/student, family, personal, financial,
other), which manuscript author, an optional year and a note. The editor records a reply on the Invitations page
(or the mock inbox delivers a scripted one), then **Check replies**:

1. fetches replies through editorial-mcp (`list_reviewer_responses`);
2. re-checks each accepting reviewer, and the manuscript authors, **on current data**, without touching the run's
   own reports;
3. compares the declaration with what rules R1-R4 found (`app/conflict/reconcile.py`, pure, no LLM).

| Outcome | Meaning | Counts as |
|---|---|---|
| Confirmed | Declared, and our data shows the same relationship with the same author | consistent |
| Undeclared | Our data shows it, the reviewer did not declare it | **needs attention** |
| Data gap | Declared, publication data should show it, the checks did not (`not_found`) or could not run (`check_skipped`) | blind spot |
| Outside policy window | Declared, but older than the policy window, so the rules do not look for it | not a gap |
| Outside our data | Advisor, family, personal, financial, other: publication data cannot show it | recorded only |

Safety rules:

- A reviewer who names the wrong author cannot hide the real link: the real one stays undeclared.
- If a re-check lookup fails, the declaration is compared with the invitation-time report, and the result says so.
  A failed lookup can never turn "needs attention" into "consistent".
- A paper published after the run is found by the re-check: the reviewer is shown as an undeclared CONFLICT, with
  the verdict change since invitation.
- Declaration notes are untrusted text: scanned for prompt injection, reported, never obeyed.

**Coverage** (`app/conflict/coverage.py`) is counts, not a percentage: per reviewer, how many applicable checks
ran (skips for missing data count against it; checks disabled by policy or not applicable do not); per run, how
many vetted and invited reviewers were checked completely; per journal (`GET /api/coverage`, Audit page), how many
declared co-authorships and institutions our data confirmed, and every blind spot.

## Declaration Reconciliation 2.0

Reviewers are asked to declare conflicts of interest, but self-declaration misses many of them. ReviewGuard
compares each reviewer's declaration with independent evidence, explains differences neutrally, lets the reviewer
clarify, has the editor decide with a written reason, and keeps a permanent trail.

**The declaration** (reviewer portal, `#/my`). After accepting an invitation, and before the full manuscript, the
reviewer answers the journal's questions (`declarations` in `policy.yaml`): co-authorship in the last
`{window}` years, shared institutions (current or past), personal, financial and professional relationships.
Each answer is Yes or No; a Yes asks for details. One optional free-text box covers anything else. Until the
declaration is cleared the reviewer sees only the title and abstract (`GET .../manuscript` answers 403).

**Permanent records.** A declaration is stored with the questions as asked. A correction is a new version that
links to the one it supersedes. Database triggers refuse any UPDATE or DELETE on declarations, results, cases,
case events and correction notes.

**The comparison** (`app/conflict/declarations.py`, deterministic, no LLM). On submission the evidence is
re-checked fresh through the same authors-mcp tools the Conflict Checker uses (`get_author`, `get_coauthors`,
`get_affiliations`, `get_linked_records`, and the manuscript-author resolution), because data may have changed
since selection. Each question then gets one status:

| Reviewer says | Evidence | Status |
|---|---|---|
| No | no link, identity and data complete | MATCH |
| No | a link within the question's own scope | DISCREPANCY |
| Yes | the same link found | MATCH (details recorded) |
| Yes | no link found, or the question can't be checked (personal, financial, professional) | REQUIRES_REVIEW |
| No | the question can't be checked | UNVERIFIED |
| any | identity ambiguous, lookup failed, data missing | UNVERIFIED |
| any | only a "possible" record link shows it | REQUIRES_REVIEW |
| free text | written | REQUIRES_REVIEW |

Scope is the question's own. The institution question asks about "current or past", so a shared institution
from years ago is a DISCREPANCY for a "No" even outside the R3 window; it is then marked **outside the policy
window**, a factual mismatch rather than a conflict. Every non-MATCH item shows the question and answer, the
evidence (paper title, year, DOI; or institution and overlap years), the manuscript author involved, the
evidence source (MCP tool and record) and the policy rule.

**Safety rules** (in code, each tested):
- A MATCH never makes anyone CLEAR; the reviewer's R1–R8 verdict stands.
- Any DISCREPANCY or REQUIRES_REVIEW opens a case for the editor. So does an UNVERIFIED on a question our data can
  check (`case_on_unverified`). An UNVERIFIED on a question no data can check is the reviewer's attestation: it is
  listed, but never counted as a match.
- While a case is open the reviewer can't get the full manuscript and isn't counted as a confirmed reviewer.

**Clarification.** For each DISCREPANCY the reviewer gets a neutral request: "Our records show a co-authored
paper from 2025 ("title", DOI ...). Could you please confirm?" (never "investigation", "violation" or "fraud"; many
differences are data errors). They answer with one of: wrong identity (that's not me), incorrect or outdated
record, the relationship exists but should not count under the policy, relationship confirmed, other, plus a
short explanation. Answers are permanent and go to the editor's queue. In a **double-blind** journal nothing is
sent automatically, since a paper title or DOI would point to the authors; the editor decides what, if anything,
to ask.

**Editor resolution** (Declarations, `#/declarations`). The queue lists cases as awaiting reviewer, awaiting editor
or escalated. The case screen shows:
- every declaration version;
- each answer's status with its evidence;
- the clarification exchange and the policy rule;
- the reviewer's R1–R8 verdict, which a declaration never changes;
- the full history.

Only editors act, and **every action needs a written reason** (`min_reason_chars`):

| Action | Effect |
|---|---|
| Dismiss | A data error, or a link that doesn't count under the policy. The reviewer becomes eligible if nothing else is open. An optional correction note (wrong identity, outdated record) is stored for the data team; author records are never edited automatically. |
| Ask the reviewer | A neutral message goes back to the reviewer. Wording like "investigation" or "fraud" is refused. In a double-blind journal, a message naming an author, an affiliation, or the evidence's title or DOI is refused. |
| Confirm conflict | Treated as CONFLICT. editorial-mcp `withdraw_invitation` withdraws the invitation with a neutral message, and a follow-up notice suggests the next suitable reviewer, who is still only invited when the editor clicks. |
| Mark unresolved | The case closes and the reviewer stays ineligible. |
| Escalate | Assigned to the editor-in-chief. After that, only a senior editor (`is_senior`) can act. |

**Audit trail.** Every step is written to the audit log with a timestamp and the signed-in user:
- `declaration_submitted` and `declaration_checked` (detection);
- `case_opened`;
- `clarification_requested` and `clarification_response`;
- each editor action (`case_dismiss`, `case_confirm_conflict`, `case_request_clarification`, `case_mark_unresolved`,
  `case_escalate`, with the reason and whether a senior editor acted);
- `data_correction_noted`.

The audit log records that something was declared, not what. The case screen shows the full event history.

**Simulation** (`python -m eval.simulate_declarations --seeds 42,7,99`, report in
`reports/declarations_simulation.md`). The realistic world is generated afresh per seed, and the generator's
latent truth (true co-authorships with true years, careers, advisors) is the ground truth. Per manuscript,
reviewers relevant to it answer the questions in one of four ways:
- honest: declares every true link;
- forgetful: declares each true link with probability 0.5;
- concealing: says No to everything;
- wrong identity: their account points to a namesake's record.

The comparison sees only the noisy database through authors-mcp. Results, run once with nothing tuned:

| Seed | Reviewers | Undeclared true links caught | Unseen relations surfaced | False discrepancies (data noise) | Wrong-identity cases | Cases per manuscript |
|---|---|---|---|---|---|---|
| 42 | 420 | 101/106 (95.3%) | 3/6 | 0/501 (0.0%) | 33/60 | 3.10 |
| 7 | 420 | 107/118 (90.7%) | 2/5 | 0/479 (0.0%) | 37/60 | 3.47 |
| 99 | 420 | 113/115 (98.3%) | 1/4 | 2/489 (0.4%) | 33/60 | 3.53 |

How to read it:
- **Caught** means a "No" where the truth is "Yes" came out as DISCREPANCY or REQUIRES_REVIEW: 321 of 339 across
  the three seeds. Of the other 18, 17 came out UNVERIFIED (identity ambiguous or data missing), which also opens
  a case, so 338 of 339 undeclared true links reached the editor.
- **False discrepancies** are truthful "No" answers the data contradicts: 2 in about 1,470.
- **Unseen relations** (advisor/student, which no rule can see) depend on the reviewer saying Yes. Honest
  reviewers always surface them; forgetful and concealing ones don't. The count measures declaring, not detection.
- **Wrong identity:** about 57% of accounts pointing at a namesake's record led to a case. When the namesake has no
  link to the authors and the reviewer truthfully says No, nothing differs and the mismatch stays invisible.
- **Workload:** about 3.4 cases per manuscript. The sample over-represents reviewers with a true link (3 of 6 per
  manuscript are drawn from them, so every kind meets some), so real journals, which mostly invite CLEAR
  reviewers, would see fewer. Honest reviewers open cases too (101 of 360): a Yes to a question the data can't
  check, or data that can't confirm a No.

## Invitation follow-up (48-hour rule)

Reviewers who don't reply leave the editor waiting; good practice is to decline within 48 hours. ReviewGuard
therefore watches every sent invitation:

- **Statuses.** Each invitation is `SENT`, `ACCEPTED`, `DECLINED` or `NO_RESPONSE`. `NO_RESPONSE` means still `SENT`
  after `response_window_hours`. The status is derived on each check from editorial-mcp's record and the app's
  clock. Answers are recorded with editorial-mcp `record_invitation_response(invitation_id, response)`, where
  the first answer wins, or with `record_reviewer_response` when the reply carries a declaration.
- **Notices.** A decline or an overdue invitation creates one notice, e.g. "Emeka Banerjee has not replied in 48
  hours. Next ranked available reviewer: Çağla Ingersoll." with an **Invite** button. The next reviewer is ranked
  like the shortlist and must meet three conditions:
  - not already invited for this manuscript;
  - CLEAR, or a FLAG the editor already overrode with a written reason;
  - under the review limit on a fresh `get_reviewer_load`, since load changes after vetting.

  Candidates passed over are listed with the reason, and two open notices never name the same person. If nobody
  is left, the notice says so and offers **Widen search**: a new run with a larger candidate pool.
- **The editor approves every send.** Nothing is invited automatically. **Invite** sends the reviewer the notice names
  if they are still eligible (not invited, verdict, current load); only otherwise the next eligible one, never a
  person another open notice names. It sends through the same idempotent `send_invitation`, so approving twice sends one invitation. The run's
  invitation list, approval record and audit log (`followup_notice`, `followup_invitation_sent`,
  `followup_widened`) are updated.
- **When.** A background task in the app checks every `check_interval_minutes`, and the invitations screen has
  **Check now**.
- **Clock and demo.** The clock is injectable (tests pass the time explicitly). With `RG_DEMO_MODE=1`, the
  invitations screen shows "Demo: +49 h" and "Simulate decline / accept", backed by `/api/dev/clock` and
  `/api/dev/invitations/{id}/response`. Without demo mode those endpoints return 404.

```yaml
invitations:
  response_window_hours: 48
  check_interval_minutes: 15
  suggest_next_on_decline: true
```

## Manuscript confidentiality for LLM calls

Manuscripts under review are unpublished and confidential, but topic extraction and ranking reasons can use an
external LLM (Gemini or Groq). ReviewGuard makes exactly two kinds of LLM call:

| Call site | What it needs | Sent under `abstract_only` |
|---|---|---|
| `app/agents/topic_extractor.py` (Topic Extractor) | Research field, topics, keywords, components | title, abstract, keywords |
| `app/agents/invitation_ranker.py` (Invitation Ranker) | One-sentence reason per shortlisted reviewer | manuscript title; each reviewer's best-matching paper titles and review load, under a pseudonym |

The schema-repair retry inside the LLM client resends the same input plus the validation error. Nothing else calls
an LLM; the reply re-check creates an LLM client but never uses it.

**One gateway.** Both agents hand `LLMClient.complete_json` named fields, never raw text; raw text is refused with
a `TypeError`. The gateway (`app/privacy.py`) sends only what the policy allows:

```yaml
llm_privacy:
  data_sharing: abstract_only   # none | abstract_only | full_text
  redact_identities: true       # strip author names, emails, affiliations
```

- `none`: no external LLM call at all. The deterministic offline fallback runs, and the run completes as usual.
- `abstract_only` (default): title, abstract and keywords (plus, for ranking reasons, the reviewers' public
  publication facts). Any other field an agent offers is withheld.
- `full_text`: everything the agent uses. The database holds no body text yet, so today this is the same input,
  without the filter.
- `redact_identities`: manuscript author names (and family names, for "Okafor et al."), emails, email domains,
  ORCIDs and affiliations, plus any email address, are replaced by `[redacted]`. Reviewer names in the ranking
  request go out as "Reviewer 1", "Reviewer 2"... and are put back into the reasons afterwards.
- **Audit without content.** Each call to a provider writes `llm_data_sent` with the provider, model, endpoint
  host, policy level, field names, fields withheld, character count, attempts and success. Never the text. With
  `none`, each skipped call writes `llm_not_sent`.
- **On screen.** The pipeline and shortlist screens show one line, e.g. "Sent to LLM: title + abstract + keywords
  + candidate papers (redacted) → Groq", or "No data sent (offline mode)".

**Author consent comes first** (`app/consent.py`). Each manuscript has an `ai_consent` of `granted`, `refused` or
`not_asked` (the default). The author role has no screens yet, so the editor records it on the New manuscript
form ("Author consent obtained": *I allow ReviewGuard to send this manuscript's title and abstract (with author
names removed) to an external AI service to identify research topics. Without consent, ReviewGuard works
offline.*) or later on the manuscript page.

Consent is checked by the same gateway at every call, after `llm_privacy`. Without `granted` no external call is
made and the offline fallback runs. Consent only narrows the journal's setting: with `data_sharing: none`, a
granted consent still sends nothing. The run screens say "Author consent: not given. Running offline."

Consent is stored as an append-only history. A withdrawal is recorded as `refused` with a note and applies to
future calls only; earlier entries and audit records stay. Every change is audited (`ai_consent_recorded`, from,
to, who), and every blocked send is too (`llm_not_sent` with `ai_consent`).

**Keeping everything on your machine.** Point the OpenAI-compatible provider at a self-hosted model, so no
manuscript text leaves the machine. Leave `GEMINI_API_KEY` empty, and in `.env`:

```bash
OPENAI_API_KEY=local                              # any non-empty value; Ollama and vLLM ignore it
RG_OPENAI_BASE_URL=http://localhost:11434/v1      # Ollama (vLLM: http://localhost:8000/v1)
RG_OPENAI_MODEL=llama3.1
```

The screen then says "→ OpenAI-compatible at localhost".

## Send checklist: nothing is sent until everything is in place

Before invitations go out, the same checklist (`app/send_checklist.py`) is evaluated for the editor's selection:

| Item | Passes when |
|---|---|
| All vetted | every selected reviewer has a completed conflict check (no failed lookup) |
| No CONFLICT selected | — |
| No UNVERIFIED selected | even with an override: data missing or ambiguous is never sent |
| FLAG overrides justified | every selected FLAG has an editor override with a written reason |
| Workload re-checked now | `get_reviewer_load` at send time: nobody is now at or over the review limit |
| No duplicates | nobody selected is already invited for this manuscript |
| Count within policy | at least `min_per_manuscript` selected, and active invitations stay within `max_per_manuscript` |
| No open declaration cases | no selected reviewer has an open Declaration Reconciliation case |
| Topics confirmed | only when `topics.require_confirmation` is on: an editor confirmed the topics |

The approve screen shows the items with ✓ and ✗, a reason and a **Fix** link for each failing one. **Approve &
send** stays disabled until all pass. The guard is on the server: the approve/send endpoint re-runs the
checklist itself and answers **409** with the failing items, sending nothing, so calling the API directly can't
skip it. Each decision is audited (`send_checklist`, allowed or not, with the failing items). Exactly-once sending
is unchanged.

```yaml
invitations:
  min_per_manuscript: 1
  max_per_manuscript: 5
```

## Editor confirms the topics before the reviewer search

The AI (or the offline extractor) only suggests topics; a person confirms them before anything depends on them.
With `topics.require_confirmation: true` (the default) the workflow pauses right after the Topic Extractor, in a
`confirm_topics` step. It uses the engine's own pause, checkpoint and resume, like the approval gate; the run
status is `awaiting_topics`.

The live pipeline screen then shows the topics, keywords and the paper components used for expertise coverage. The
editor edits, adds or removes items and clicks **Confirm topics**.

The server checks the input:
- 1 to `max_topics` topics and keywords;
- up to 8 components;
- no empty or duplicate items;
- each item trimmed and at most 60 characters.

On resume the Candidate Finder uses the confirmed list; the search query is rebuilt if the topics changed. Both
versions are kept: the AI's original (`topics_original`) and the editor's final (`topics`), and the audit entry
`topics_confirmed` records what was added and removed. A paused run survives a restart and resumes at the same
pause without re-running the extractor.

```yaml
topics:
  require_confirmation: true
  max_topics: 10
```

With `require_confirmation: false` the run continues automatically, as before. The tests, `scripts.evaluate`,
`scripts.run_demo` and the demo-account probe run headless with `false`, so their results are unchanged.

## Possible-competitor warning

Someone working on the very same research question as the authors may be a direct competitor. These are exactly the
people an expertise ranker scores highest, because their work matches best. ReviewGuard therefore shows a neutral
badge, **Possible competitor**: "Recent work closely overlaps this manuscript: possible competitor. Editor to
judge." It appears on the candidate card and in the dossier, with each matching paper's title, year, DOI and
similarity.

- **When.** A candidate has at least `min_papers` papers from the last `window_years` years whose similarity to the
  manuscript is at least `min_similarity`. The similarity is the TF-IDF cosine the expertise search already uses to
  cite matched papers, computed by the authors-mcp tool `get_recent_similar_papers` in one call per vetting round.
- **A badge, not a verdict** (`as_verdict: false`, the default), like "Overloaded": the candidate is still ranked.
  With `as_verdict: true` the check is rule **R9**, a FLAG that the editor can override with a written reason. It
  then has its own row in the per-rule view. If the lookup fails, R9 makes the candidate UNVERIFIED rather than
  passing silently; as a badge, a failure only leaves the badge out.
- **Audited.** Every badge is written to the audit log (`competitor_badge`) with its papers.

```yaml
competitor_check:
  enabled: true
  window_years: 2
  min_similarity: 0.60
  min_papers: 2
  as_verdict: false   # false = badge only (default). true = also raise a FLAG.
```

Per-run overrides merge into this section key by key, e.g. `{"competitor_check": {"as_verdict": true}}` keeps the
journal's window and thresholds.

**On the realistic data** (all 60 manuscripts, 3-year policy, default thresholds): 0 of 270 shortlisted candidates (0 of 2,235 vetted) get the badge. Similarity of a whole manuscript to a single paper is low with TF-IDF: the best recent paper of a top-5 candidate scores 0.27 at the median and 0.66 at the 99th percentile, so `min_similarity: 0.60` with two papers is a strict test. Journals that want the warning to fire more often can lower `min_similarity` (each change should be checked on their own data).

## Research expertise coverage

A shortlist ranked by overall similarity tends to fill up with experts on the paper's dominant topic. A
manuscript applying retrieval-augmented generation to drought monitoring needs someone who knows RAG **and**
someone who knows drought monitoring. The Review page's **Research expertise coverage** section shows this
explicitly and proposes a panel that covers every part.

1. **Components.** The Topic Extractor also returns the manuscript's research components, typed as method,
   application, data, evaluation or topic. With an LLM it writes them; offline they come from the author keywords
   (first = method, others = application) plus technical 2-3 word phrases from the title and abstract, with
   generic phrasing ("strong baselines", "remains challenging") filtered out (`app/agents/topic_extractor.py`).
2. **Candidates per component.** The Candidate Finder also searches each component on its own
   (`component_candidates`, default 3 per component), because a whole-paper search misses the experts of minor
   components. These candidates go through the same Conflict Checker as everyone else.
3. **Scores with evidence.** authors-mcp `score_components` scores every candidate 0-100 per component from
   **their own papers of the last 10 years**. It takes the TF-IDF similarity of the component to each paper (the
   expertise index's vectoriser), the mean of the two best papers, relative to the top 1% of authors in the
   database: 100 means "as strong as the field's top 1%". Each score lists the papers it rests on. No LLM, no
   trained model. Levels come from policy: High from `expertise_high` (70), Medium from `expertise_medium` (40); a
   component counts as covered from Medium.
4. **Panel** (`app/expertise/panel.py`): greedy weighted set cover. Each step adds the reviewer with the largest
   gain, where reaching Medium or High on a component the panel lacks is worth far more than repeating what it
   already knows. A near-duplicate of a chosen reviewer therefore gains almost nothing, and workload breaks ties.
   The panel has `panel_size` reviewers (default 3). Each member gets a reason ("Panel's strongest on drought
   monitoring (High, 100); 0 active reviews"), and the section lists uncovered components with the best eligible
   and the best overall candidate for each.
5. **Conflicts decide eligibility, never expertise.** The verdicts are read from the Conflict Checker, never
   recomputed:
   - CONFLICT reviewers, and people not in the database, are never chosen and can't be added.
   - FLAG and UNVERIFIED reviewers are never chosen automatically. The editor may add them, and approval then
     needs the usual written override.
   - CLEAR reviewers at the review limit are chosen only when the editor adds them.
6. **Editor controls.** Change the panel size, add or remove reviewers from the matrix (recomputed by
   `POST /api/runs/{id}/panel` from the stored matrix), select a cell to see the publications behind a score, and
   **Use this panel for approval** to put the panel into the approval selection.

On the realistic data, MS-R040 ("Benchmarking RAG on drought monitoring") has three components: RAG, drought
monitoring and open-domain question answering. With `component_candidates: 0` (whole-paper search only) the pool
of 25 has no drought-monitoring expert: the panel covers 2 of 3, and drought monitoring stays uncovered. With the
default, the pool grows to 33 and the panel covers all three: a RAG expert (RAG 100, drought 0, QA 98), a
drought-monitoring expert (drought 100, RAG 0) and a question-answering expert (QA 100).

## Architecture

```
 Editor UI (app/static/: index.html, css/, js/ ES modules)
        │ REST + SSE
 Starlette API (app/api.py) ── JobManager (app/jobs.py): background runs, status, approval, resume
        │
 Graph runtime (app/graph/engine.py): checkpoint every node · interrupt before send · step/time limits
        │
 load_manuscript → extract_topics → resolve_authors → find_candidates → vet_candidates ─┐
                    (Agent 1, LLM)                     (Agent 2)          (Agent 3, ×N    │
                                                                           parallel)      │
               ┌──────────── widen (too few usable candidates, max 2 rounds) ◄────────────┤
               ▼                                                                          ▼
         find_candidates                                      rank_candidates (Agent 4, LLM reasons)
                                                                          │
                                                         ⏸ editor approval (interrupt)
                                                                          │
                                                         send_invitations (idempotent) → END
        │ MCP over stdio (app/mcp_client.py: discovery, timeouts, retries, rate limit)
 authors-mcp (9 tools)                                editorial-mcp (8 tools)
   search_experts  (TF-IDF + BM25, RRF)                 get_reviewer_load
   find_authors · find_name_variants · get_author        send_invitation  (UNIQUE idempotency key)
   get_coauthors · get_affiliations                      list_invitations
   get_linked_records (record linkage)                   record_reviewer_response (with declaration)
   score_components (expertise coverage)                 record_invitation_response (accepted / declined)
   get_recent_similar_papers (possible competitor)       list_reviewer_responses
                                                        list_reviewer_invitations · withdraw_invitation
        │
 SQLite: authors, works, authorships, institutions, affiliations, manuscripts, invitations, reviewer_responses,
         record_links, runs, checkpoints, conflict_reports, events (trace), llm_calls, tool_calls, audit_log,
         followup_notices, followup_snapshots
```

### Agents

| Agent | File | Uses LLM? | Output |
|---|---|---|---|
| Topic Extractor | `app/agents/topic_extractor.py` | Yes; offline fallback | `ManuscriptTopics` (bounded schema) |
| Candidate Finder | `app/agents/candidate_finder.py` | No | `Candidate[]`, including author-suggested reviewers |
| Conflict Checker | `app/agents/conflict_checker.py` + `app/conflict/rules.py` | **No** (rules are code) | `ConflictReport` per candidate |
| Invitation Ranker | `app/agents/invitation_ranker.py` | Yes, reasons only | `RankedInvitation[]` |

The conflict rules are deliberately plain code. They are predictable and unit-tested, and a prompt injection
in the manuscript can't change them (see `tests/test_workflow.py::test_prompt_injection_has_no_effect`).

### Conflict rules (`app/conflict/rules.py`)

| Rule | Check | Verdict |
|---|---|---|
| R1 | Co-authored with a manuscript author within N years | CONFLICT |
| R2 | Same current institution | CONFLICT |
| R3 | Shared an institution within N years (not both current) | FLAG |
| R4 | Shares ≥ k recent co-authors with a manuscript author | FLAG |
| R5 | Candidate is a manuscript author | CONFLICT |
| R6 | Not found / no affiliation / same-name twin without ORCID / lookup failed / manuscript author unresolved | UNVERIFIED |
| R7 | Author-suggested reviewer given with a free-mail or mismatched domain | FLAG |
| R8 | Active reviews ≥ limit | Shown as overloaded; not ranked |
| (R9) | Possible competitor: ≥ `min_papers` papers from the last `window_years` years with similarity ≥ `min_similarity` to the manuscript | A badge by default (still ranked); FLAG only with `competitor_check.as_verdict: true` |

The strictest verdict wins: CONFLICT > UNVERIFIED > FLAG > CLEAR. CONFLICT can never be invited. FLAG and
UNVERIFIED need an explicit, audited editor override.

## How the blueprint modules are covered

| Module | Where |
|---|---|
| 1. Agent and tool fundamentals | Four agents; Pydantic I/O in `app/schemas.py`; tool results validated before use |
| 2. MCP server and client | Two servers using the official MCP Python SDK 2.x (`MCPServer`, which replaces the old FastMCP class); stdio client with tool discovery; unavailable server handled (`app/mcp_client.py`) |
| 3. Multi-agent orchestration | Graph with shared state, conditional routing (`widen` vs `rank`), completion condition (`app/graph/`) |
| 4. State, memory, human control | Checkpoint after every node; approval interrupt; resume after crash (`RG_CRASH_BEFORE=<node>` to demo) |
| 5. Async and background | Runs as background tasks with statuses; parallel vetting with a semaphore; per-server concurrency cap and token-bucket rate limit |
| 6. Reliability | Step and time limits; retries with backoff only for transient errors; timeouts; LLM repair, provider fallback and circuit breaker; offline fallback when all providers fail; idempotent sends; stricter-wins resolution; safe re-vetting of failed lookups |
| 7. Logging, tokens, cost | `events` trace (also streamed over SSE); `llm_calls` and `tool_calls` tables; `/api/runs/{id}/report` gives tokens, cost, latency, retries and failures per agent and per tool |

### Failure handling, demonstrated by tests

| Failure | Behaviour | Test |
|---|---|---|
| Transient tool error | Retried with backoff | `test_mcp.py::test_transient_errors_are_retried_then_succeed` |
| Tool timeout | Bounded attempts, then error | `test_mcp.py::test_timeout_is_bounded` |
| Permanent error / not found | Not retried | `test_mcp.py::test_not_found_is_not_retried` |
| MCP server down | Marked unavailable, run continues or fails resumably | `test_mcp.py::test_server_down_is_reported_not_fatal`, `test_workflow.py::test_editorial_down_at_send_fails_then_resumes` |
| Candidate lookup fails | Candidate becomes UNVERIFIED, never CLEAR | `test_workflow.py::test_lookup_failures_become_unverified_not_clear` |
| Manuscript author lookup fails | Run stops safely and can be resumed | `test_workflow.py::test_manuscript_author_lookup_failure_stops_run_safely` |
| Crash mid-run | Resumes from the checkpoint without redoing work | `test_workflow.py::test_crash_and_resume_from_checkpoint` |
| Server stopped mid-run | On startup, runs left `running`/`pending` are marked failed and can be resumed | `test_ui_backend.py::test_runs_interrupted_by_a_restart_become_resumable` |
| Loop | Widening capped | `test_workflow.py::test_widen_loop_is_bounded` |
| Double approval or retry | One invitation only | `test_mcp.py::test_send_invitation_is_idempotent`, `test_workflow.py::test_second_run_same_manuscript_does_not_duplicate_invites` |
| Re-check lookup fails during reconciliation | Compared with the invitation-time report, never a softer result | `test_reconciliation_service.py::test_lookup_failure_on_recheck_falls_back_to_the_invitation_report` |
| Paper published after the run | Re-check finds it: undeclared CONFLICT, verdict change reported | `test_reconciliation_service.py::test_paper_published_after_the_run_is_caught_by_the_recheck` |
| Reviewer reply retried | First reply on file wins; invalid declarations rejected, not retried | `test_responses.py::test_record_response_is_validated_and_idempotent`, `test_responses.py::test_invalid_replies_are_rejected_without_retry` |
| LLM timeout, 429, malformed JSON, auth error | Retry, repair, fallback, breaker | `test_llm.py` |
| Prompt injection in manuscript | Detected and warned; no effect on verdicts | `test_workflow.py::test_prompt_injection_has_no_effect` |

Fault injection without code changes: `RG_FAULTS="get_coauthors=error:0.3,get_affiliations=slow:2"`
(see `mcp_servers/faults.py`).

## Dataset

The app runs on one dataset: `python -m data.generate_sample` builds it into `data/reviewguard.db` (the default
`RG_DB_PATH`) with its ground truth in `data/ground_truth.json`, both generated and git-ignored. Options:
`--seed` (default 42), `--authors` (default 5,000), `--db`. It runs three deterministic steps in about 7 s:

1. **The world and its noisy view** (`data/realistic.py`): 5,000 true people (5,136 records), 333 institutions,
   12 fields (ML, genomics, materials, quantum chemistry, epidemiology, economics of AI, HCI...), ~25,000 papers
   including 10 consortium papers, and 60 manuscripts (36 single-topic, 16 interdisciplinary, 8 niche).
2. **Record linkage** (`data/link_records.py`, see step 2 below): links records that are probably the same person.
3. **Scripted reviewer replies** (`data/realistic_replies.py`): the mock inbox's replies, planned from the true
   world. Truly conflicted reviewers declare the link half the time; others declare nothing or, now and then, a
   relationship publication data can't show (a former supervisor). About 8% decline.

`data/realistic.py` keeps a latent true world (mixed expertise vectors, careers with gaps and dual affiliations,
advisors, research groups, long-term collaborators with preferential attachment, consortium papers) and writes
only a noisy view to the database: name variants, split profiles, common-name collisions, missing affiliations
and end years, stale emails, off-by-one years and missing ORCIDs, every item logged. Its manuscripts are written
by people inside the population, so conflicts arise organically; authors are given by name only, ORCID or email;
suggested reviewers include legitimate ones, free-mail and look-alike domains, the authors' own co-authors and
people who do not exist; five abstracts carry prompt-injection variants.

**Tests use their own fixture.** `tests/fixtures/planted_data.py` builds a small database (538 authors,
8 manuscripts) with 37 hand-planted cases, each with one known verdict, so every rule is tested exactly. The app
and its documentation don't use it; `python -m scripts.evaluate --dataset planted` reports on it.

`data/oracle.py` does not import the app. It re-implements the written policy (R1-R5, R7 at 3 and 5 years) on
the **true** world, labels links that exist only through large-collaboration papers, and lists possible reasons
the system might not see each relationship. Retrieval relevance comes from the latent model (cosine of topic
mixes), not from title strings.

Results (`reports/evaluation_realistic.md`, 1,760 vetted candidates per policy):

| Policy | Exact | Unsafe miss (true conflict/flag shown CLEAR) | Safe but imprecise | Cautious (clear shown UNVERIFIED) | False alarm | Shortlist problematic (baseline) |
|---|---|---|---|---|---|---|
| 3 years | 78.9% | **8** (0.4%; 1.9% of true conflicts/flags) | 1.9% | 18.5% | 3 (0.2%) | 0/270 (74/300) |
| 5 years | 81.0% | **11** (0.6%; 1.8%) | 2.6% | 15.4% | 2 (0.1%) | 3/268 (96/300) |

Every unsafe miss has a recorded noise cause, almost always a **split profile** (the candidate, an author or a
shared co-author appears as two records, and the rules check record by record). Most of the caution comes from 6
manuscripts with an author the system could not identify, where it refuses to clear anyone. Retrieval nDCG@10 is
0.83 (BM25, hybrid) and 0.79 (TF-IDF). The report lists the misses with examples, false alarms, consortium-only
links, widening, injection detection (4 of 5) and runtime (about 13 s per manuscript; index build 7 s; search
0.12 s per query). The rules were not tuned to this data; improvements are a separate decision.

### Rule improvements, measured on three seeds

Each change was evaluated on seeds 42 (development) and 7 and 99 (held out) with
`python -m scripts.evaluate --dataset realistic --seeds 42,7,99 --parallel 8 --label ...`; per-seed tables are in
`reports/evaluation_realistic_steps.md`. Totals over the three seeds, 3-year window (5-year in brackets):

| After | Candidates | Unsafe miss | Downgraded | Safe but imprecise | Cautious | False alarm | Authors unresolved | Wrong-person author records |
|---|---|---|---|---|---|---|---|---|
| Baseline | 5,602 | 22 (37) | 3 (19) | 90 (147) | 1,440 (1,177) | 20 (17) | 30 | 14 |
| 1. Unidentified author also lifts FLAG to UNVERIFIED | 5,602 | 22 (37) | 0 (1) | 273 (490) | 1,442 (1,180) | 18 (14) | 30 | 14 |
| 5. Broader injection detection (4/5 -> 5/5 on every seed) | 5,602 | 22 (37) | 0 (1) | 273 (490) | 1,443 (1,181) | 18 (14) | 30 | 14 |
| 3. Confirmed name-form author matching (setting on) | 4,793 | 26 (40) | 0 (1) | 52 (110) | 352 (290) | 18 (15) | 2 | 14 |
| 2. Record linkage, `linked_record_verdict: UNVERIFIED` (default; step 3 off) | 5,602 | **7 (12)** | 0 (0) | 275 (496) | 1,445 (1,184) | 24 (20) | 30 | 18 |
| 2b. Record linkage, `linked_record_verdict: CONFLICT` | 5,602 | 7 (12) | 0 (0) | 270 (488) | 1,445 (1,184) | 24 (20) | 30 | 18 |

- **Step 1** removed the understated conflicts (a true CONFLICT shown as FLAG) at the cost of more UNVERIFIED.
- **Step 5** changes warnings only; one seed-7 search changed because detected text is stripped before topic
  extraction. Held-out attack wordings: 0/10 -> 6/10; 0 false positives on ~77,000 texts.
- **Step 3** identifies authors whose record shows another form of their name ("M. Okafor"), only when the match is
  unique and confirmed by co-authorship or email domain. Unidentified authors fall from 30 to 2 and caution from
  25.7% to 7.3% of candidates (fewer candidates, because runs no longer widen as often); it identified nobody
  wrongly. **But unsafe misses rose** from 0.39% to 0.54% (3 y) and 0.66% to 0.83% (5 y): +1 on seed 42, +3/+2 on
  seed 99, none on seed 7. The misses already existed (split profiles, an off-by-one year) and were hidden by
  the rule that clears nobody while an author is unidentified. This breaks the "no rise in unsafe misses"
  ground rule; record linkage (step 2, below) targets exactly these cases. **Step 3 is therefore opt-in**:
  policy `identify_authors_by_name_form` (Policy page: "Identify authors by another form of their name") is
  `false` by default, which gives the step-5 numbers. Evaluate it with
  `--policy identify_authors_by_name_form=true`.
- **Step 2, record linkage** (`app/linkage.py`, run with `python -m data.link_records`). The job links author
  records that are probably the same person: names that are compatible forms ("M. Okafor", "Okafor Maya",
  "Maya Okafor"); never two different ORCIDs or two records on the same paper. Evidence is co-authors shared
  through papers of at most 25 authors, plus a shared institution. **Same person** means 3 or more shared
  co-authors, or 2 plus a shared institution; **possible** means weaker evidence. Thresholds were set on seed
  42 only.
  - *Linkage quality, held out.* Same-person precision is 0.97 (seed 7) and 0.98 (seed 99), with recall 0.58
    and 0.59. Counting possible links too, recall is 0.92 and 0.93. On seed 42 the figures are 1.00, 0.60 and
    0.90. Builds in about 2 s for 5,000 people.
  - *How the rules use it.* `get_linked_records` returns the links with their evidence. The Conflict Checker
    also applies R1-R5 to the linked records of the candidate and of every manuscript author. R4 compares
    co-authors by cluster, so a bridge with two records counts once. A hit found only through a link reads
    "Likely conflict via linked record A05024: ...". It carries its own evidence plus the evidence for the
    link. With `linked_record_verdict: UNVERIFIED` (default) such a CONFLICT is shown as UNVERIFIED; with
    `CONFLICT` it keeps its verdict. A possible link never gives more than UNVERIFIED, and a FLAG stays a FLAG.
  - *Results.* Unsafe misses fell from 22 to 7 (3 y) and from 37 to 12 (5 y), on every seed: 8/10/4 became
    1/6/0. The remaining misses are not broken down by cause in these summary runs. Likely causes are splits
    the linkage missed (recall 0.59) and noise it cannot see, such as a wrong year.
    43 candidates (3 y) had a hit through a link; 35 of them truly had a conflict or flag.
  - *Costs.* False alarms rose from 18 to 24 (3 y) and from 14 to 20 (5 y). Author records belonging to someone
    else rose from 14 to 18. Both follow from wrong links: possible links are only 0.60-0.66 precise, and 5-10
    of them per seed join people who share a name.
    Caution barely moved (+3).
  - *The two settings* differ in only 5 (3 y) and 8 (5 y) verdicts, because most linked hits go through a
    possible link or a candidate who is UNVERIFIED for another reason anyway. UNVERIFIED stays the default:
    trusting a link can never hide a conflict, while a wrong link given CONFLICT would remove a good reviewer.
  - *Without the job* (any database where it has not run, including the test fixture) behaviour is unchanged.
  - The evaluation runs the job with `--link-records`.

## Rule checks on the planted test fixture (`reports/evaluation.md`)

`python -m scripts.evaluate --dataset planted`, on the test fixture (8 manuscripts, 538 authors, 1,789 papers,
37 planted cases). This proves the rules and plumbing do what they specify; its 100% is circular by design. The
dataset results above measure them honestly.

- **Conflict detection:** 232 candidates vetted per policy; every verdict matched ground truth at both
  3 and 5 years; **0 unsafe misses**.
- **Shortlist safety:** a keyword-only top-5 contained **25 of 40** problematic reviewers (3-year policy).
  ReviewGuard's shortlist contained **0 of 35**.
- **Parallel vetting:** with 50 ms per lookup, vetting 26 candidates took 5.74 s sequentially, 1.23 s at
  concurrency 5 and 1.00 s at 10 (timings vary from run to run and machine to machine).
- **Fault tolerance:** with 30% transient errors on two tools, 28 retries absorbed all but one failure. The one
  lookup that still failed made that candidate UNVERIFIED, never CLEAR: 1 verdict differed from ground truth,
  0 unsafe. (Which calls fail varies between runs; some runs absorb every failure.)
- **Retrieval:** nDCG@10 was TF-IDF 0.927, BM25 0.949 and hybrid 0.947. **The hybrid did not beat BM25 here.**
  It is kept as the default for robustness on real, noisier text, but this dataset doesn't show an
  improvement.

- **Declaration reconciliation** (section 6 of `scripts.evaluate`; 12 planted replies, 3- and 5-year windows):
  outcomes and statuses correct for 12 of 12 replies at both windows; end to end through the service 13/13 (3 y)
  and 11/11 (5 y; two reviewers are CONFLICT at 5 years and cannot be invited); papers published after the run
  caught 2/2 and 1/1; a failing re-check lookup softened 0 results; **0 undeclared links shown as consistent**.
  Of 5 declared co-authorships/institutions our data should show, it confirmed 2: 3 blind spots, as planted.

Read these honestly: 100% on planted cases shows the rules and plumbing do what they specify. It does not
show that real-world author data is clean.

## Design decisions to explain in a viva

- **Starlette instead of FastAPI.** FastAPI is built on Starlette. The routes, JSON contracts and Pydantic
  validation port with a decorator swap. Starlette was chosen because the build environment had no package
  installs.
- **In-house graph engine instead of LangGraph.** About 150 lines that show exactly how checkpointing,
  interrupts, routing and loop guards work. The API mirrors LangGraph (`add_node`, `add_edge`,
  `add_conditional_edges`, `interrupt_before`), so migrating is mechanical.
- **SQLite.** Zero setup. The schema maps 1:1 to PostgreSQL.
- **TF-IDF/BM25 rather than LLM matching.** A published reviewer-assignment benchmark found off-the-shelf LLMs
  underperform specialised similarity models. The LLM is used only where language helps: topic extraction and
  explanations.
- **Deterministic idempotency key** `sha256(manuscript_id:reviewer_id)`. A reviewer can't be invited twice for
  the same manuscript, even across runs.

## Limitations

- Conflicts outside publication data (advisor, friendship, competing grants, personal disputes) can't be
  detected by the rules. They surface only when a reviewer declares them; ReviewGuard records and compares those
  declarations, but cannot check them.
- Reviewer replies in the mock inbox are scripted. They test the reconciliation logic, not how honestly real reviewers
  declare. Coverage numbers become meaningful only with real replies over time.
- Name disambiguation is only as good as the source data. The same-name rule reduces the risk but doesn't
  remove it. Record linkage finds split records only when their names are compatible forms and they share
  co-authors or an institution; it compares records pairwise within name blocks, which is fine for thousands of
  records but needs a proper blocking index for millions.
- The evaluation data is synthetic. Real OpenAlex data can be imported into a separate database (see "Real data
  from OpenAlex"), but it has no ground truth, so results on it can't be scored.
- Model prices in `app/observability.py` are estimates. Check your provider's pricing.
- Invitations go to a mock outbox. No email is sent.

## Project layout

```
app/            api.py, jobs.py, reconciliation.py, config.py, db.py, schemas.py, text.py, llm.py, mcp_client.py,
                observability.py, linkage.py (record linkage), privacy.py (LLM data sharing),
                followups.py + clock.py (invitation follow-up), auth.py (sign-in, roles), portal.py (reviewer
                portal), declaration_service.py + declaration_checks.py (Declaration Reconciliation 2.0)
  expertise/    coverage.py (component x reviewer matrix), panel.py (complementary panel, set cover)
  agents/       topic_extractor, candidate_finder, conflict_checker, invitation_ranker
  conflict/     rules.py (R1-R8), reconcile.py, coverage.py, policy.py, declarations.py (comparison engine)
  graph/        engine.py (runtime), workflow.py (nodes and edges)
  static/       index.html, css/app.css, js/ (app.js router, api.js, util.js, views/)
mcp_servers/    authors_mcp/ (server + expertise index), editorial_mcp/, faults.py
eval/           simulate_declarations.py (Declaration Reconciliation 2.0 simulation on the latent truth)
data/           generate_sample.py (builds the dataset), seed_users.py (demo accounts), realistic.py, realistic_vocab.py, realistic_replies.py,
                oracle.py,
                link_records.py (record-linkage job), ingest_openalex.py (separate real-data DB), ground_truth.json
config/         policy.yaml
scripts/        run_demo.py, evaluate.py, ui_screenshots.py
tests/          fixtures/ (planted test data + ground truth), test_rules, test_llm, test_mcp, test_workflow, test_api, test_ui_backend, test_reconcile,
                test_responses, test_reconciliation_service, test_coverage, test_config, test_realistic,
                test_injection, test_name_variants, test_linkage, test_expertise_coverage, test_competitor,
                test_privacy, test_followups, test_auth, test_declaration_form, test_declaration_checks,
                test_declaration_clarify, test_declaration_editor, test_declaration_audit
reports/        evaluation.md / .json, evaluation_realistic.md / .json (+ _notes.md, the hand-written reading)
```
