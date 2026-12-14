# Technical Documentation

**AI-Assisted Automated Internal Examination Marks Entry & Verification System**
Version 1.3 · GGSIPU EDC · Smart India Hackathon 2026

---

## Contents

1. [System overview](#1-system-overview)
2. [Architecture](#2-architecture)
3. [Technology stack](#3-technology-stack)
4. [Repository map](#4-repository-map)
5. [Backend](#5-backend)
6. [Database schema](#6-database-schema)
7. [API reference](#7-api-reference)
8. [Validation engine](#8-validation-engine)
9. [Matching engine — the AI layer](#9-matching-engine--the-ai-layer)
10. [Automation engine](#10-automation-engine)
11. [Chrome extension](#11-chrome-extension)
12. [Frontend](#12-frontend)
13. [Mock examination portal](#13-mock-examination-portal)
14. [Security model](#14-security-model)
15. [Testing](#15-testing)
16. [Known limitations](#16-known-limitations)
17. [Codebase statistics](#17-codebase-statistics)
18. [Paper mark sheets: the offline OCR reader](#18-paper-mark-sheets-the-offline-ocr-reader)

---

## 1. System overview

### The problem

Internal assessment marks exist in an Excel sheet. The university examination
portal has no API. A faculty member therefore retypes sixty marks, one at a
time, for every subject, every assessment, every semester — roughly three hours
per subject. Typing is also where marks land on the wrong student.

### What the system does

It reads the sheet as it is, finds every defect in it, binds each row to the
correct student, presents everything to a human for approval, and only then
enters the marks into the portal by driving a real browser.

### The governing rule

> No mark reaches the portal that a person has not explicitly approved.

This is not a policy statement — it is enforced structurally by a state machine
(section 5.3). There is no code path from "uploaded file" to "submitted marks"
that does not pass through a typed confirmation.

### Pipeline

```
Upload → Validate → Match → Verify → Approve → Dry run → Live run → Report
                                        ▲
                              human action required
```

---

## 2. Architecture

Three independent processes:

```
┌──────────────────────────┐
│  React SPA  (port 5173)  │   SheetJS preview, review UI
└────────────┬─────────────┘
             │ HTTP + bearer token
             ▼
┌──────────────────────────┐        ┌──────────────────────────────┐
│  FastAPI    (port 8000)  │───────▶│  SQLite marks.db             │
│  REST API + SSE stream   │        │  automation_runs = job queue │
└────────────┬─────────────┘        └──────────────────────────────┘
             │ dispatcher claims QUEUED runs (conditional UPDATE),
             │ a pool of 1-8 worker threads runs them, heartbeats every 5 s
             ▼
┌──────────────────────────┐
│  Playwright + Chromium   │   one browser per run, driven by the active
└────────────┬─────────────┘   portal profile (ordered locator candidates)
             │ browser automation
             ▼
┌──────────────────────────┐        ┌───────────────────┐
│  Mock portal (port 9000) │───────▶│  SQLite portal.db │
│  optional chaos mode     │        └───────────────────┘
└──────────────────────────┘
             ▲
             │ browser automation (second path; same profile)
┌────────────┴─────────────┐
│  Chrome extension (MV3)  │──── events through an offline-safe outbox ───▶ FastAPI
└──────────────────────────┘
```

The engine is described in depth in [AUTOMATION_ENGINE.md](AUTOMATION_ENGINE.md)
and measured in [BENCHMARKS.md](BENCHMARKS.md); the extension in
[../extension/README.md](../extension/README.md).

### Three decisions worth defending

**The mock portal is a separate application on a separate port.** It is
server-rendered, session-based, and has no JSON API. The automation can only
reach it the way a human would — through a browser. If it exposed an API, the
automation would be theatre.

**Matching runs on the server, not in the browser.** The roster lives in SQLite
and every match decision must be written to the audit log with a reproducible
score. Letting the client decide who gets which marks would undermine the
governance story the whole project rests on.

**There are two delivery paths, one pipeline.** Server-side Playwright suits
unattended bulk entry. The Chrome extension suits institutions that will not
share portal credentials — it runs inside the faculty member's own session.
Both read from the same approved batch and write to the same audit tables.

---

## 3. Technology stack

| Layer | Choice | Why this one |
|---|---|---|
| Frontend | React 18 + TypeScript | Strict typing catches API contract drift at build time |
| Build | Vite 5 | Fast rebuilds; the dev server proxies `/api` so there is no CORS setup |
| Styling | TailwindCSS 3 | Design tokens in `tailwind.config.js`, no separate stylesheet to drift |
| Server state | TanStack Query 5 | Caching, polling and invalidation without hand-written reducers |
| Client state | Zustand 5 | Two small stores; Redux would be overhead here |
| Spreadsheet (client) | SheetJS | Instant preview before anything is uploaded |
| Backend | FastAPI | Pydantic validation and automatic OpenAPI docs |
| ORM | SQLAlchemy 2 | Explicit models; the schema is readable in one file |
| Database | SQLite | Zero configuration, and the whole state is one portable file |
| Spreadsheet (server) | openpyxl | Canonical re-parse; the client's copy is never trusted |
| Fuzzy matching | RapidFuzz | C++ backed, fast enough to score 60 rows against a roster instantly |
| Automation | Playwright | Reliable auto-waiting; the only realistic way to drive a legacy portal |
| Extension | Manifest V3 | Current Chrome standard; service worker replaces background pages |

---

## 4. Repository map

```
sih-marks-entry/
├── branding.json              ← institution, courses, faculty, students, roll format
│
├── backend/                   FastAPI application
│   ├── app/
│   │   ├── main.py            app factory, CORS, routers, static serving
│   │   ├── branding.py        reads branding.json
│   │   ├── config.py          paths, secrets, default settings
│   │   ├── constants.py       every enum: statuses, modes, audit actions
│   │   ├── database.py        engine, session factory, declarative base
│   │   ├── migrations.py      additive column migrations for SQLite
│   │   ├── models.py          12 SQLAlchemy models
│   │   ├── schemas.py         Pydantic request/response models
│   │   ├── security.py        password hashing, HMAC tokens
│   │   ├── deps.py            get_current_user dependency
│   │   ├── errors.py          global exception handlers
│   │   ├── seed.py            demo data loader
│   │   ├── routers/           auth · exams · batches · automation · profiles · portal
│   │   │                      extension · admin · ai · audit · settings · scan
│   │   ├── services/          parser · validator · matcher · name_utils
│   │   │                      audit · report · serializers · settings_store
│   │   │                      scan (paper-sheet upload) · ocr/ (offline OCR engine)
│   │   └── automation/        queue · runner · portal_driver · locators · resilience
│   │                          profiles · diagnostics · errors · selectors (v1 overrides)
│   ├── artifacts/             uploaded files, run screenshots, reports
│   ├── test_*.py              backend test suites (section 15)
│   └── bench_automation.py    the benchmark (docs/BENCHMARKS.md)
│
├── frontend/                  React application
│   └── src/
│       ├── api/               axios client, endpoint functions, TypeScript types
│       ├── stores/            authStore, uiStore
│       ├── hooks/queries.ts   every TanStack Query hook
│       ├── lib/               SheetJS parsing, header detection, formatting
│       ├── components/        ui · layout · upload · review · automation · profiles
│       │                      settings · admin
│       └── pages/             14 route components
│
├── extension/                 Chrome extension (Manifest V3)
│   ├── manifest.json
│   ├── background/            service worker: router, run-controller, run-store,
│   │                          outbox, portal-tabs, profile-store, recorder
│   ├── content/               profile-driven filler + submit guard, Teach mode overlay
│   ├── shared/                locator engine, profile, recorder core, UI controller
│   ├── sidepanel/ popup/ options/
│   ├── scripts/package.py     manifest check + store zip
│   └── test_extension_units.py · test_extension_e2e.py · test_extension_v2.py
│
├── mock-portal/               Deliberately legacy examination portal
│   ├── app.py                 FastAPI + Jinja2, session cookies, no API
│   ├── templates/             8 server-rendered pages
│   └── static/legacy.css
│
└── docs/
    ├── USER_MANUAL.md         end-user manual
    ├── AUTOMATION_ENGINE.md   engine design, failure handling, telemetry
    ├── BENCHMARKS.md          measured runs against the chaos portal
    ├── PORTAL_PROFILE_SPEC.md portal profile format and portal contract
    ├── RESUME_NOTES.md        project summary for a CV or interview
    ├── images/                screenshots used by the docs
    ├── CUSTOMISATION.md       rebranding guide
    ├── demo-script.md         rehearsed presentation
    ├── DEPLOYMENT.md          tunnel and server deployment
    └── sample-data/           10 demo files + generator; paper/ = 7 paper-sheet
                               samples, expected.json and check_scan.py
```

---

## 5. Backend

### 5.1 Layering

```
Router      HTTP concerns only: parse request, check auth, assert state, return
   ↓
Service     All business logic. Callable from routers, scripts and tests alike
   ↓
Model       Persistence
```

Routers contain no business logic. This matters because the validator and
matcher are called from three places: the API, the seed script, and the tests.

### 5.2 Service responsibilities

| Module | Responsibility |
|---|---|
| `parser.py` | Read xlsx/csv, skip title banners, detect the header row, map columns |
| `validator.py` | 13 rules across structural, field, cross-record and statistical categories |
| `matcher.py` | 5-tier student matching and the recommendation engine |
| `name_utils.py` | Indian-name normalisation, enrollment folding, initials expansion |
| `audit.py` | The single choke point for audit writes |
| `serializers.py` | Model → API payload conversion, count aggregation |
| `report.py` | Processing report assembly |
| `settings_store.py` | Typed access to the `app_settings` key-value table |

### 5.3 The batch state machine

This is the spine of the entire system.

```
UPLOADED ──▶ VALIDATED ──▶ MATCHED ──▶ APPROVED ──▶ DRY_RUN_PASSED ──▶ SUBMITTING
                                                                            │
                                                        ┌───────────────────┴──────────┐
                                                        ▼                              ▼
                                                   COMPLETED                   PARTIALLY_FAILED

   REJECTED  ◀── (from any pre-approval state)
```

Every state-changing endpoint asserts the current state and returns **409
Conflict** on an illegal transition. Consequences:

- Double submission is impossible, not merely unlikely.
- Marks cannot be edited after approval — `PATCH` on a row returns 409.
- The live run cannot start before a clean dry run (configurable, and turning
  it off is itself audited).

### 5.4 Error envelope

`errors.py` registers five handlers. Every error leaving the API has one shape:

```json
{
  "success": false,
  "message": "Batch #3 is in state COMPLETED.",
  "error_code": "STATE_CONFLICT",
  "detail": "Batch #3 is in state COMPLETED."
}
```

`detail` is retained so any client written against FastAPI's default envelope
keeps working. Unhandled exceptions get a UUID incident id, logged server-side,
never leaking a stack trace to the client.

### 5.5 Migrations

`create_all()` creates missing *tables* but never missing *columns*. An older
`marks.db` would therefore break after a schema change. `migrations.py` runs on
every startup and adds any absent column with `ALTER TABLE`. Safe to run
repeatedly.

---

## 6. Database schema

Eleven tables.

### Reference data

| Table | Columns | Purpose |
|---|---|---|
| `users` | 8 | Faculty, HOD, admin accounts |
| `courses` | 6 | Subjects |
| `students` | 8 | The roster, with `normalized_name` precomputed |
| `enrollments` | 3 | Student ↔ course, unique constraint on the pair |
| `exams` | 7 | A course + assessment + `max_marks` + `portal_code` |

### Working data

**`upload_batches`** — 19 columns. One uploaded file through its whole life.

Notable: `file_hash` (SHA-256 of the original; for a paper sheet, over every
original in upload order), `status` (the state machine), `column_map` (JSON of
resolved columns), `approved_by` / `approved_at`, `source_type` (`sheet`,
`ocr_scan` for a paper sheet read by the offline OCR engine, `ai_scan` for the
optional Claude reader) and `source_pages` (JSON list of the stored, flattened
page images of a paper sheet, in page order; `"[]"` otherwise).

**`batch_rows`** — 27 columns. The heart of the system. One row of the sheet,
carried from raw text to portal confirmation.

| Group | Columns |
|---|---|
| Raw input | `raw_enrollment`, `raw_name`, `raw_marks` |
| Paper source | `source_note` (why the reading needs checking, or empty), `source_page` (1-based page), `source_box` (JSON `[x0, y0, x1, y1]` in that page image's pixels), `source_confidence` (0–1) |
| Parsed | `parsed_marks`, `is_absent` |
| Validation | `validation_status`, `issues` (JSON array) |
| Matching | `matched_student_id`, `match_method`, `match_score`, `name_score`, `candidates` (JSON), `recommendation` (JSON) |
| Resolution | `final_status`, `resolved_by`, `resolved_at` |
| Portal | `portal_confirmed`, `portal_message` |

Keeping raw and parsed values side by side is deliberate: the audit trail must
show what the sheet said, not only what the system concluded.

### Automation and audit

**`automation_runs`** — one row per run, engine or extension; the rows in
status `QUEUED` are the job queue. Main groups of columns:
- mode and channel: `dry_run`, `live` or `extension`; `engine` or
  `extension`;
- recovery: `scope_row_ids` (JSON list of rows this run owns, in processing
  order), `checkpoint_index`, `resumed_from_run_id`;
- queue: `priority`, `scheduled_for`, `worker_id`, `heartbeat_at`,
  `cancel_requested`;
- counters: `success_count`, `failure_count`, `skipped_count`,
  `already_done_count`, `retry_count`, `heal_count`, `relogin_count`,
  `page_count`;
- timing: `duration_ms`, `avg_row_ms`, `p95_row_ms`;
- the profile used (`profile_id`, `profile_name`), `trace_file`,
  `video_file`, `reconciliation` (JSON) and `portal_reference`.

A partial unique index allows one queued, running or paused run per batch.

**`automation_events`** — every step of a run: `sequence` (unique per run),
`action`, `status`, `message`, optional `screenshot`, `duration_ms`,
`attempt`, `meta` (JSON) and `batch_row_id`. Extension events also carry
`client_event_id`; a unique index on `(run_id, client_event_id)` makes a
replayed event a no-op. The vocabulary is in
[AUTOMATION_ENGINE.md, section 9](AUTOMATION_ENGINE.md#9-telemetry-events-and-artifacts).

**`portal_profiles`** — portal profiles: `spec` (JSON), `origin`, `version`,
`source` (`builtin`, `manual`, `recorder` or `import`), `heal_stats`;
exactly one is active.

**`audit_logs`** — 10 columns. `before_state` and `after_state` as JSON,
`created_at` indexed.

**`app_settings`** — key-value, 3 columns. Runtime configuration.

---

## 7. API reference

Interactive documentation of every endpoint is at
`http://localhost:8000/docs`. (This section lists the main ones; the
automation, profile and extension routes are complete.)

### Public

```
GET    /api/health                              service status
GET    /api/branding                            institution details for login screens
```

### Authentication

```
POST   /api/auth/login                          → { token, user }
GET    /api/auth/me
```

### Reference data

```
GET    /api/exams                               all exams with student counts
GET    /api/exams/{id}/roster                   students on that course
```

### Batch lifecycle

```
GET    /api/batches                             ?status= &exam_id= &limit=
POST   /api/batches                             multipart: file + exam_id + column_map
GET    /api/batches/{id}
DELETE /api/batches/{id}
POST   /api/batches/{id}/validate               → VALIDATED
POST   /api/batches/{id}/match                  → MATCHED
GET    /api/batches/{id}/rows                   ?status= &validation= &search=
PATCH  /api/batches/{id}/rows/{rowId}           edit marks/name/enrollment
POST   /api/batches/{id}/rows/{rowId}/resolve   accept | assign | skip | absent | unskip
GET    /api/batches/{id}/summary                counts, blockers, roster coverage
POST   /api/batches/{id}/approve                requires confirmation === "APPROVE"
POST   /api/batches/{id}/reject                 requires a reason
GET    /api/batches/{id}/report                 processing report
GET    /api/batches/{id}/validation-report.csv  one row per issue
GET    /api/batches/{id}/unmatched-report.csv   only records needing a decision
```

### Paper mark sheets

```
POST   /api/scan                                multipart: files (1-10, repeated field) + exam_id + notes
GET    /api/scan/status                         engine, limits, typical seconds per page
GET    /api/scan/batches/{id}/rows/{rowId}/snippet   PNG of the row cut from its page
POST   /api/ai/scan                             older alias: one `file` field, same code path
```

Details in [section 18](#18-paper-mark-sheets-the-offline-ocr-reader).

### Automation

```
POST   /api/batches/{id}/runs                   { mode: dry_run | live, priority, scheduled_for } → QUEUED
GET    /api/batches/{id}/runs
GET    /api/runs                                the run fleet: ?status= &channel= &limit= &offset=
GET    /api/automation/overview                 worker pool (max, busy, queued) and totals
GET    /api/runs/{runId}
GET    /api/runs/{runId}/events                 ?after= for incremental fetch
GET    /api/runs/{runId}/metrics                timing, counters, step timeline
POST   /api/runs/{runId}/stream-token           120 s ticket for this run's stream
GET    /api/runs/{runId}/stream                 Server-Sent Events: ?st= &after=, Last-Event-ID
POST   /api/runs/{runId}/cancel
POST   /api/runs/{runId}/resume                 child run from the checkpoint
POST   /api/runs/{runId}/retry-failed           child run over the failed records only
POST   /api/runs/{runId}/reconcile              read the portal's records page again
GET    /api/runs/{runId}/artifacts/{file}.png   screenshot, any signed-in user
GET    /api/runs/{runId}/trace                  trace.zip: admins, HODs and the run's starter
GET    /api/runs/{runId}/video                  video.webm: same rule as the trace
```

Starting a run answers `409` with `error_code: SHEET_BUSY` (and
`blocking_run_id`, `blocking_batch_id`, `blocking_channel`, `sheet`) when a
Chrome extension run holds the same portal sheet.

### Portal profiles

```
GET    /api/portal/profiles                     list
GET    /api/portal/profiles/active
GET    /api/portal/profiles/{id}
POST   /api/portal/profiles                     create (HOD, admin; inactive)
PATCH  /api/portal/profiles/{id}                edit
POST   /api/portal/profiles/{id}/activate       admin
POST   /api/portal/profiles/{id}/test           admin: sign in, resolve every element, type nothing
GET    /api/portal/profiles/{id}/export
DELETE /api/portal/profiles/{id}                admin
POST   /api/portal/test                         test the portal connection from Settings
POST   /api/portal/sync-mock                    push courses and students to the mock portal
```

### Chrome extension

```
GET    /api/extension/ping                      handshake: user, portal URL, profile summary
GET    /api/extension/profile                   the active portal profile
POST   /api/extension/profiles                  Teach mode upload (inactive, source "recorder")
GET    /api/extension/batches                   approved batches only
POST   /api/extension/batches/{id}/run          opens a run, returns the marks (409 SHEET_BUSY if the sheet is in use)
POST   /api/extension/runs/{id}/events          { events: [...] } batch from the outbox, de-duplicated by client_event_id
POST   /api/extension/runs/{id}/pause           portal session expired, or the person paused
POST   /api/extension/runs/{id}/resume
POST   /api/extension/runs/{id}/finish          closes the run: COMPLETED, PARTIAL, FAILED or CANCELLED
```

### Audit and settings

```
GET    /api/audit                               ?actor= &action= &entity_type= &search= &date_from= &date_to=
GET    /api/audit/actions                       distinct action types
GET    /api/audit/export.csv                    honours the same filters
GET    /api/settings
PUT    /api/settings
```

All endpoints except `/api/health` and `/api/branding` require
`Authorization: Bearer <token>`.

---

## 8. Validation engine

`backend/app/services/validator.py` — 13 rules in four categories.

**Every rule is configurable at runtime.** A `Rules` object is built from the
`app_settings` table at the start of each validation run, so an examination cell
can retune the validator per examination without a code change. Configurable:
the enrollment regex, minimum name length, which notations mean absent, whether
absence is permitted at all, whether half marks or arbitrary decimals are
allowed, whether anomaly detection runs, the outlier z-score, the uniformity and
full-marks share thresholds, and the minimum sample size for statistics. An
invalid regex falls back to the default rather than failing the upload.

### Blocking errors

The batch cannot be approved while any remain.

| Code | Trigger |
|---|---|
| `IDENTITY_MISSING` | Neither an enrollment number nor a name on the row (a cell holding only a dash counts as blank) |
| `ENROLLMENT_FORMAT` | Fails `^[A-Z0-9]{6,20}$` after normalisation |
| `DUPLICATE_ROW` | Same normalised enrollment appears twice in the file |
| `MARKS_MISSING` | Marks blank and not marked absent |
| `MARKS_FORMAT` | Not parseable as a number |
| `MARKS_NEGATIVE` | Below zero |
| `MARKS_ABOVE_MAX` | Above the examination's `max_marks` |
| `ABSENT_NOT_ALLOWED` | An absence notation was used while absence is switched off |

### Warnings

Allowed, but surfaced.

| Code | Trigger |
|---|---|
| `ENROLLMENT_MISSING` | Enrollment blank next to a name; the row is matched by name. Reported only when the sheet has an enrollment column (for a paper sheet: when any row has a value in it) |
| `NAME_MISSING` | Name blank; matching falls back to the enrollment number. Same "column present" rule |
| `DUPLICATE_NAME` | The later of two rows with no enrollment number and the same name (short forms count as the same name) |
| `AI_UNCERTAIN` | The row has a `source_note`: it was read from a paper sheet with low certainty. The web app shows it as `READING_UNCERTAIN`; the matcher always holds the row for review |
| `NAME_TOO_SHORT` | Under 3 characters |
| `MARKS_PRECISION` | Fraction is not `.0` or `.5` |

### Statistical anomalies

Format-valid values that are statistically implausible. Only run when at least
five numeric values exist.

| Code | Trigger |
|---|---|
| `ANOMALY_OUTLIER` | ≥ 2.6 standard deviations from the class mean |
| `ANOMALY_UNIFORM` | ≥ 85% of the class carries the identical mark |
| `ANOMALY_FULL_MARKS` | ≥ 40% of the class scored the maximum |

This category is what distinguishes the system from a spreadsheet formula.
Nothing is *wrong* with a cell reading `2` out of `20` — it is flagged because
it is 3.8σ below the mean, which is what a transcription error looks like.

### Marks parsing

`parse_marks_cell()` handles the shapes a real sheet contains:

| Input | Result |
|---|---|
| `18` | 18.0 |
| `16.5` | 16.5 |
| `16,5` | 16.5 (comma decimal) |
| `18 marks` | 18.0 (trailing text stripped) |
| `AB`, `ab`, `A`, `Absent`, `abs`, `-`, `--`, `NA`, `N/A`, `NIL` | absent |
| `fifteen` | format error |
| *(blank)* | missing |

---

## 9. Matching engine — the AI layer

`backend/app/services/matcher.py` — where the "AI-assisted" claim lives.

### 9.1 Five tiers

**Tier 1 — exact enrollment.** After normalisation (uppercase, strip everything
non-alphanumeric). `" giet21-cs025 "` and `02513302722` are the same string
here. Confidence 100.

**Tier 2 — confusable characters.** Folds the characters people actually
mistype: `O→0`, `I→1`, `L→1`, `S→5`, `B→8`, `Z→2`. If exactly one roster
student folds to the same value, that is the match. Confidence 96.

This is what recovers `OO113302722` → `00113302722`.

**Tier 3 — near enrollment.** RapidFuzz `ratio` ≥ 80 against every roster
enrollment, producing ranked candidates.

**Tier 4 — name similarity.** RapidFuzz `token_set_ratio` for recall, then
every candidate rescored with the custom function in 9.2.

**Tier 5 — manual.** A person picks from the roster. Recorded as
`match_method = MANUAL`, and re-running matching never overturns it.

### 9.2 Name similarity

The naive approach fails on the case that matters most. `token_set_ratio`
scored *Tanvi Bhardwaj* against *Tanvi Joshi* at **73%** — above the 62%
threshold — so marks would have been submitted against the wrong student.

The replacement is length-weighted bidirectional token matching:

```
for each token in name A:
    best = highest ratio against any token in name B
    accumulate best × len(token)
score(A→B) = accumulated / total token length
final = (score(A→B) + score(B→A)) / 2
```

Weighting by token length means a shared short first name cannot carry an
otherwise different name over the threshold.

Verified results:

| Sheet | Roster | Score | Outcome |
|---|---|---|---|
| Tanvi Bhardwaj | Tanvi Joshi | **54** | flagged |
| Akash Sharma | Aakash Sharma | 100 | accepted |
| Sharma Aakash | Aakash Sharma | 100 | accepted (order-independent) |
| Rahul Kr Singh | Rahul Kumar Singh | 100 | accepted |
| Mohd Arif Khan | Mohammed Arif Khan | 100 | accepted |
| I. Ghosh | Ishita Ghosh | 90 | accepted (initials expansion) |
| Suresh Patil | Fatima Sheikh | 52 | rejected |

### 9.3 Indian-name normalisation

`name_utils.py` handles:

- **Titles stripped** — Mr, Mrs, Ms, Miss, Shri, Smt, Dr, Prof, Kum
- **20 transliteration groups** — Aakash/Akash, Siddharth/Sidharth/Siddhartha,
  Lakshmi/Laxmi, Mohammed/Mohammad/Muhammad/Mohd, Kumar/Kr, Shweta/Sweta,
  Deepak/Dipak, Pratik/Prateek, Gaurav/Gourav, and others
- **Initials expansion** — `I. Ghosh` matches `Ishita Ghosh` when the surname
  agrees and the initial matches
- **Accent folding** and punctuation removal

### 9.4 Matching issue codes

| Code | Meaning |
|---|---|
| `MATCH_FUZZY` | Matched below an exact enrollment match |
| `MATCH_NAME_MISMATCH` | Enrollment matches exactly but the name does not |
| `MATCH_AMBIGUOUS` | Top two candidates within 6 points of each other |
| `MATCH_DUPLICATE_STUDENT` | Two or more rows resolve to the same student |

`MATCH_NAME_MISMATCH` is the most important rule in the system. A roll number
can be perfectly correct and still belong to a different student.

`MATCH_DUPLICATE_STUDENT` exists because `DUPLICATE_ROW` compares raw text
only. One enrollment typed correctly and another typed with a confusable
character both resolve to the same student — submitting both would silently
overwrite a mark.

### 9.4a Rows without an enrollment number (`NAME_EXACT`)

A sheet needs a marks column plus an enrollment column, a name column, or
both (`parser.columns_usable`). Rows that have an enrollment number keep tiers
1–5 and are matched first, so a name-only row can never take a student whose
number is written elsewhere on the sheet. Rows without one are matched by name:

| Outcome | When | Status |
|---|---|---|
| `NAME_EXACT`, confidence 100 | The written name is exactly one roster student's name (`name_utils.exact_name_keys`: case, spacing, dots, hyphens, word order and titles ignored; *Kr*/*Kr.* = Kumar/Kumari; *Md*/*Mohd* = the Mohammad family), no other roster student has that name or a longer name containing it, no other row already took the student, the name is not too short or written twice, and the row was read clearly | `READY` |
| `MATCH_NAME_UNCONFIRMED` | A likely student: initials (`R. Khanna` → Rishabh Khanna), part of a longer name (`Vaibhav` when Vaibhav Singh is enrolled; confidence 80), a misspelling | `REVIEW` |
| `MATCH_NAME_AMBIGUOUS` | The name fits two or more students (`Harshit R.` → Rana and Rawat); no single suggestion | `REVIEW` |
| `MATCH_NAME_UNKNOWN` / `MATCH_NOT_FOUND` | Nobody on the roster has a similar name / no candidate at all (error) | `REVIEW` / `INVALID` |

A name-only guess never shows a confidence above 90 (`NAME_GUESS_CEILING`), so
**Accept all above 92%** cannot sweep it up; the real similarity stays in
`name_score`. `POST .../resolve` with `accept` on a row that has no bound
student, no single suggestion and no enrollment number returns **409** rather
than binding the first candidate, and the web app hides its Accept button
(`lib/rows.ts canQuickAccept`). After matching, every set of rows bound to the
same student is held (absent rows included), and the summary and approve both
block while two rows to be submitted share a student.

The automation always submits `row.student.enrollment_no` of the bound
student, so a row matched by name enters the right enrollment number on the
portal.

### 9.5 Confidence thresholds

| Setting | Default | Effect |
|---|---|---|
| `auto_accept_threshold` | 92 | At or above, bound without asking |
| `review_threshold` | 72 | Below, treated as unmatched rather than suggested |
| `name_mismatch_threshold` | 62 | Name agreement below this is held for review |

Editable in Settings; every change is audited.

### 9.6 Recommendation engine

Each row gets a `recommendation` object rendered by
`RecommendationPanel.tsx`:

```json
{
  "headline": "Enter these marks against 00113302722 — Aakash Sharma",
  "action": "review",
  "confidence": 96.0,
  "name_confidence": 100.0,
  "method": "FUZZY_ENROLLMENT",
  "signals": ["'OO113302722' is not on the roster, but it resolves to
               00113302722 once characters that are routinely mistyped
               (O/0, I/1, S/5, B/8, Z/2) are folded together."],
  "cautions": [],
  "alternatives": [],
  "advisory": "This is a suggestion. Marks are only submitted after a
               person approves the batch."
}
```

`signals` explains why it fired; `cautions` explains why it is not automatic.
Both are generated from the actual comparison, not templated.

**On the AI claim, honestly:** this is deterministic algorithmic intelligence —
fuzzy string matching, statistical outlier detection, heuristic header
inference. No neural model is called. Every decision is reproducible and
explainable, which matters more than novelty when the output is someone's
grade. Presenting it as such is more defensible than implying an LLM is
involved.

---

## 10. Automation engine

This section is a summary. The full design, with diagrams, is
[AUTOMATION_ENGINE.md](AUTOMATION_ENGINE.md); measured figures are in
[BENCHMARKS.md](BENCHMARKS.md).

### 10.1 Structure

| File (`backend/app/automation/`) | Responsibility |
|---|---|
| `queue.py` | Database-backed job queue: dispatcher, worker threads, atomic claims, one engine run per portal sheet, stale-heartbeat recovery |
| `runner.py` | One run: page walk, row processing, recovery, checkpoint, confirmation-page check, Final Submit, reconciliation, telemetry, artifact retention |
| `portal_driver.py` | Playwright page object driven by the portal profile; remembers a Save & Next the portal accepted so the page is never posted twice |
| `locators.py` | Ordered locator candidates (`css`, `xpath=`, `text=`, `label=`, `placeholder=`), per-language escaping of `{enrollment}`, heal reporting, fenced optional AI healing |
| `resilience.py` | `RetryPolicy` (exponential backoff, full jitter, recovery step between attempts), `recovery_attempts()`, `CircuitBreaker` |
| `profiles.py` | Builtin profile, spec validation and normalisation, heal statistics |
| `diagnostics.py` | "Test on portal": sign in, open the first sheet, resolve every element, type nothing |
| `errors.py`, `selectors.py` | Failure types that tell the worker how to recover; v1 selector overrides |

Supporting a different portal is a data change: write or record (extension
Teach mode) a portal profile, test it on the Portal profiles page, activate
it.

### 10.2 Queue, threads and live progress

A run starts as a `QUEUED` row with a `priority` and an optional
`scheduled_for`. The dispatcher thread wakes when a run is queued or a worker
finishes (or once a second). It claims due runs with one conditional `UPDATE`
each, up to `automation_max_workers` (1-8, read on every pass). A second engine
run on a busy portal sheet waits in the queue.

Each run executes in its own thread with its own database session, because
Playwright's sync API cannot run inside the asyncio loop. A heartbeat thread
stamps the run every 5 s. A sweep at start-up and every 30 s marks runs whose
heartbeat is older than 60 s as `INTERRUPTED`. They are resumable, and if
Final Submit had been clicked, their rows are flagged for reconciliation.

The run page follows a run over **Server-Sent Events**. It gets a 120 s
stream ticket bound to that run (never the login token in a URL), receives
`run`, `log` and `end` events, and resumes from `Last-Event-ID` after a drop.
SSE rather than WebSockets: the data flows one way, reconnection is built in,
and it passes through ordinary HTTP proxies.

### 10.3 Dry run and live run

**Dry run.** The engine signs in, walks every page, types each value and reads
it back. It saves pages with Save & Next and opens the confirmation page,
where every listed value must be an approved one. Then it stops, without
clicking Final Submit. The values stay on the portal as drafts. A clean dry
run is required before the live run by default (`require_dry_run`).

**Live run.** The same walk finds the drafts and only verifies them. After a
clean confirmation page, a `portal.submit` marker is committed, then Final
Submit is clicked once and never retried. With `automation_reconcile` on, the
engine then opens the portal's records page and compares every submitted
value (a `run.reconcile` event). A mismatch makes the record `FAILED` and the run
`PARTIAL`. An error after the click is "outcome unknown" and is settled by the
reconciliation, not assumed.

### 10.4 Failure handling

| Failure | What the engine does |
|---|---|
| HTTP 5xx, timeout, the portal's error page | Retry the step: up to `automation_retry_attempts` (default 3, including the first), with a pause drawn uniformly from [0, min(8 s, base × 2^(n-1))] |
| Between attempts | A recovery brings the portal back to the sheet, with its own budget of `max(3, attempts)` tries, so reloads never use up the step's attempts |
| Save accepted, next page failed | Load the page the portal redirected to; the page is not posted again |
| Session expired | Sign in again (logged and counted as `portal.relogin` at once), reopen the same page, re-type the unsaved values after reading each back |
| The portal rejects values on save | Fail the named records, restore their fields, post the page again |
| 5 consecutive record failures | Circuit breaker: save the page if intact, end `FAILED` with a resumable checkpoint |

The separate recovery budget, the accepted-save handling and the re-login
counting were added after the benchmark (see the note at the top of
BENCHMARKS.md).

### 10.5 Recovery and idempotency

Each run records `scope_row_ids` (the rows it owns, in processing order) and a
`checkpoint_index`. The checkpoint only moves over **saved** work: a value
typed on a page that has not been saved yet is not durable, so a crash can cost
the current page but never skips a record.

**Resume** creates a child run covering `scope[checkpoint_index:]`.
**Retry failed** creates a child run scoped to failed records only.

**Idempotency.** Before typing, the driver reads the field. If the portal
already holds the correct value (`15` equals `15.0`), the record is logged as
`row.already_done` and left alone. A resume is therefore safe to run more than
once.

Extension runs cannot be resumed by the server engine: the runner would treat
the run as live and submit with nobody present. The API returns 409 with an
explanation.

### 10.6 Artifacts

Each run gets `ARTIFACTS_DIR/screenshots/run-{id}/`:

```
001-login.png
002-entry-page.png
NNN-{enrollment}.png     one per typed record (viewport)
page-NN.png              each page after the first
900-confirmation.png
901-success.png          live runs only
trace.zip                Playwright trace (automation_trace, on by default)
video.webm               (automation_video, off by default)
```

Screenshots are served to any signed-in user through an authenticated
endpoint. `trace.zip` and `video.webm` go only to exam-cell admins, heads of
department and the person who started the run. Tracing is paused during
sign-in, so the portal password never enters a trace. After every run,
retention keeps trace and video only in the newest
`automation_artifact_keep_runs` (30) run folders.

---

## 11. Chrome extension

This section is a summary; the full description (message contract, run state
machine, permissions, Teach mode) is [../extension/README.md](../extension/README.md).

### 11.1 Message architecture

```
Side panel / popup / options ──runtime messages──▶ Service worker ──fetch──▶ FastAPI
        ▲                                            │  run-controller, run-store,
        │  RUN_UPDATE / RECORDER_UPDATE (broadcast)  │  outbox, profile-store, recorder
        └────────────────────────────────────────────┤
                                                     ▼ chrome.tabs.sendMessage (+ profile)
                                          Content script ──▶ Portal DOM
```

Every request is `{type, payload}` and every reply is `{success: true, data}`
or `{success: false, error, code, details}`. The worker sends the content
script `CS_PING`, `INSPECT_PAGE`, `SCAN_ROWS`, `FILL_ROW`, `CLICK_NEXT`,
`HIGHLIGHT_SUBMIT`, `READ_REFERENCE` and `SHOW_STATUS`, always with the active portal
profile attached. The content script finds every element through the
profile's ordered candidates (`shared/locators.js`, the same syntax as the
engine) and reports heals.

### 11.2 Run state and durability

The extension pages through the sheet itself, pressing Save & Next, and
leaves Save & Preview and Final Submit to the person.
- **Phases.** A run moves `filling → navigating → filling → … → filled →
  finished`, or into `paused`. Every phase change is compare-and-set, so Pause
  and Cancel always win.
- **Row states.** Each row moves `pending → typed → saved` (or `failed`).
  Rows count as saved only on positive evidence that Save & Next stored them.
- **Durability.** The run state lives in `chrome.storage.local`, so a stopped
  service worker or a browser restart does not lose it. Page loads
  (`tabs.onUpdated`) and a 30 s `chrome.alarms` tick continue it.
- **Session expiry.** The run pauses and resumes on its own after the person
  signs in again.

### 11.3 Offline-safe outbox

Every event gets a `client_event_id` and is written to `chrome.storage.local`
before any network call. Batches of up to 50 events are sent with
exponential backoff and jitter (0.5 to 60 s). The backend's unique index on
`(run_id, client_event_id)` ignores replays. A run cannot be finished while
its events are undelivered.

### 11.4 Security properties

- Only the service worker holds the token. `chrome.storage.local` is restricted
  to trusted contexts (`setAccessLevel TRUSTED_CONTEXTS`), so a content
  script cannot read the token, the run or the outbox. The worker accepts
  requests only from the extension's own pages, and Teach mode reports only
  from the tab being recorded.
- `GET /api/extension/batches` returns approved batches only; an unapproved
  batch is refused with 409.
- The content script's only click is Save & Next, through a guard. It refuses
  any element that is, contains or posts the same request as Save & Preview
  or Final Submit, that reads like a commit, or that sits on the last page.
  It has **no code path that clicks Final Submit**.
- The tab must show the batch's sheet (by URL or the profile's `sheet_code`
  element) before anything is typed.
- A run cannot open while another run holds the same portal sheet (`409
  SHEET_BUSY`).
- Every record lands in the same `automation_events` and `audit_logs` tables
  as the server engine.

### 11.5 Portal tab resolution

`resolvePortalTab()` searches for a tab on the portal host rather than using
the active tab. It prefers a portal tab in the last focused window (the active
one first), then a portal tab in any window. The active tab can be the
extension's own page, an early bug that this fixes.

---

## 12. Frontend

### 12.1 Routing

`HashRouter`, so a refresh mid-demo never 404s. Two layouts: public (Landing,
Login) and `AppShell` for everything else, behind `<RequireAuth>`.

**Wizard state lives in the URL**, not in a variable:

```
/batch/:id/validation
/batch/:id/matching
/batch/:id/verify
/batch/:id/run/:runId
/batch/:id/report
```

A refresh mid-flow resumes exactly where you were.

### 12.2 State management

| Layer | Tool | Holds |
|---|---|---|
| Server state | TanStack Query | batches, rows, runs, audit, settings, branding |
| Global client | Zustand | auth token + user; table density |
| Wizard | URL params | batch id, run id, step |
| Ephemeral | `useState` | column mapping and preview before upload |

Two rules enforced throughout:

1. Nothing the backend owns is duplicated in Zustand. Row statuses and counts
   come from Query only.
2. The run poll uses a conditional `refetchInterval` that returns `false` on a
   terminal status. Forgetting the stop condition is the classic bug here.

### 12.3 Component inventory

**43 components** in eight folders; the main ones:

| Folder | Components |
|---|---|
| `ui/` | Button, Card, Feedback (Spinner, EmptyState, Banner, ProgressBar, Toaster, StatTile), Field (Input, Select, Textarea, Toggle), Modal, StatusPill |
| `layout/` | AppShell, Sidebar, Topbar, WizardSteps |
| `upload/` | Dropzone, ColumnMapper, PreviewTable |
| `review/` | ConfidenceBar, IssueList, MatchCandidates, RecommendationPanel, RowDetailModal |
| `automation/` | RunProgress (with ModeBanner), RunTelemetry, StepTimeline, EventLog (with ScreenshotViewer), ReconciliationPanel, RunArtifacts, RunLaunchOptions, FleetTable, AutomationHealth, EnginePanels |
| `profiles/`, `settings/` | ElementsTable, ProfileTestPanel, SpecEditor; AutomationEngineCard, PortalCard, AiCard |

**14 pages:** Landing, Login, Dashboard, Upload, Validation, Matching,
Verification, AutomationRun, AutomationConsole, PortalProfiles, MasterData,
AuditLogs, Settings, Report.

### 12.4 Client-side parsing

`lib/parseWorkbook.ts` uses SheetJS to give an instant preview.
`lib/headerMap.ts` detects the header row and proposes a column mapping.

The normalisation function is **intentionally identical** to `_norm_header` in
the backend parser — both strip punctuation so `En. No`, `En.No.`, `Roll-No`
and `ENROLLMENT_NO` all compare equal. If one is changed, the other must be.

The server never trusts the client's parse. It re-reads the stored file.

### 12.5 Design system

Tokens in `tailwind.config.js`: ink (sidebar navy), paper (warm background),
seal (deep green primary), brass (accent), plus semantic ok/warn/bad/info.
Typography is IBM Plex Sans with IBM Plex Mono for enrollment numbers and
scores — monospace makes column-scanning roll numbers genuinely easier.

Status colours are consistent everywhere through one `StatusPill` component.

---

## 13. Mock examination portal

A deliberately dated, server-rendered application. Times New Roman-era styling,
table layouts, session cookies, a visible session-expiry notice.

**Portal routes:** `/login` (GET/POST), `/courses`, `/entry/{sheet}` (with
`?page=N`), `/entry/{sheet}/save`, `/entry/{sheet}/preview`,
`/entry/{sheet}/submit`, `/records/{sheet}`, `/logout`. The `/__dev/*`
endpoints (sync, chaos, stats) need the `X-Sync-Token` header.

**Two-step submission** — Save & Preview, then Final Submit. This gives the dry
run a natural stopping point and mirrors how real portals guard submission.

**Server-side validation** — marks outside `0..max_marks` are rejected with an
error banner, so the automation has something real to handle.

Its roster and sheets come from the same `branding.json`, but it stores marks
in its own `portal.db` — it is a separate system, as it would be in reality.

**Drafts and pagination.** Save & Next (`POST /entry/{sheet}/save?page=N`)
stores a page as drafts and redirects to page N+1. Save & Preview stores the
page it is on and lists every draft of the sheet for confirmation. Final
Submit commits them and clears the drafts.

**Chaos mode** (`POST /__dev/chaos` with the `X-Sync-Token` header, or
`PORTAL_CHAOS` at start-up) makes it behave like a hostile legacy portal, all
from a seed so a failure can be replayed:
- pages of N rows;
- latency;
- an HTTP 503 rate on entry pages, saves and previews (never on Final Submit);
- sessions that expire after N requests;
- random element ids and field names on every render;
- CSRF tokens.

`GET /__dev/stats` counts requests, injected errors, expired sessions, saves,
previews and submits.
Every option is in [../mock-portal/README.md](../mock-portal/README.md).
`mock-portal/test_mock_portal.py` covers it with 89 checks.

![Mock portal chaos mode](images/mock-portal-chaos.png)

---

## 14. Security model

### Implemented

| Control | Implementation |
|---|---|
| Authentication | HMAC-SHA256 signed token, 12-hour TTL |
| Authorisation | `get_current_user` dependency on every data route |
| Artifact protection | Screenshots require a token; anonymous access returns 401. Playwright traces and videos only for exam-cell admins, heads of department and the run's starter (403 otherwise); tracing is paused during the portal sign-in |
| Live stream | SSE with a 120 s ticket bound to one run; the session token is refused in the query string |
| Path traversal | Filename reduced to basename, `.png` only, resolved-parent check |
| Input validation | Pydantic schemas plus the domain validator |
| State enforcement | 409 on every illegal transition |
| Audit trail | Before/after state on every mutation |
| Secret masking | Portal password returned as `********` |
| Extension isolation | Token confined to the service worker; `chrome.storage.local` restricted to trusted contexts; messages accepted only from the extension's own pages |
| Error hygiene | No stack traces to clients; incident ids logged server-side |

### Known gaps — demo-grade, not production-grade

| Gap | Where | Fix before public deployment |
|---|---|---|
| Passwords are plain SHA-256 | `security.py` | bcrypt or argon2 |
| `SECRET_KEY` has a hardcoded fallback | `config.py` | Require an environment variable |
| Portal password stored plaintext | `app_settings` | Encrypt at rest |
| Any signed-in user reads all audit logs | `routers/audit.py` | Role-based filtering |
| Demo credentials in the repository | `branding.json`, README | Change them |

These are stated plainly rather than hidden. The system runs on localhost for a
demo; each would be a genuine finding in a production review.

---

## 15. Testing

**1,872 automated checks in the last full pass, all passing.** Every suite
prints one `PASS`/`FAIL` line per check. `.github/workflows/ci.yml` runs them
all on `ubuntu-latest` in five jobs: backend-unit, paper-sheets, frontend,
extension and integration.

**Nothing running** (throwaway databases, fixture servers):

| Suite | Checks | Covers |
|---|---|---|
| `backend/test_engine_unit.py` | 318 | Retry and recovery budgets, circuit breaker, locator resolution, escaping and healing, AI-heal fences, pagination, accepted saves, re-login, validation rejections, checkpoints, queue claims and crash recovery. Uses a fixture portal on 127.0.0.1:8202 with scripted faults |
| `backend/test_api_guards.py` | 149 | Run lifecycle rules, concurrent starts, `SHEET_BUSY`, stream tokens, trace/video access, secret masking, delete rules |
| `backend/test_name_or_enrollment.py` | 158 | Names-only and enrollment-only sheets: column rule, `IDENTITY_MISSING` / `DUPLICATE_NAME`, `NAME_EXACT` and every hold case, the 409 on a blind accept, approval blocked on a shared student; "perfect reading" of paper samples 02, 03 and 07 |
| `backend/test_ocr_engine.py` | 275 | The offline OCR engine: field and layout rules on synthetic input, rotation, PDF input, error messages, and row-by-row accuracy on the 7 paper samples plus a WhatsApp-compressed copy |
| `backend/test_paper_scan.py` | 168 | `POST /api/scan`, status and snippet endpoints in-process with real OCR: limits, page order of a two-photo sheet, stored pages, snippets, the `/api/ai/scan` alias, migration of an old database |
| `mock-portal/test_mock_portal.py` | 89 | The chaos portal itself |
| `frontend/src/test/run-tests.mjs` | 101 | Web app logic in Node, including the paper-sheet helpers and the column rule |
| `frontend/src/test/test_web_ui.py` | 120 | Run, dashboard, verification, profile, paper upload, row-snippet and matching pages in Chromium against a fake API |
| `extension/test_extension_units.py` | 185 | Locators, recorder, outbox, run controller, submit guard; in-test servers on 8401-8403 (each configurable; `MEV_TEST_BACKEND2_PORT=0` picks any free port) |

**Against a running stack** (backend on 8000, mock portal on 9000, fresh
databases; run in this order, they share state deliberately):

| Suite | Checks | Covers |
|---|---|---|
| `backend/test_end_to_end.py` | 54 | Auth, parsing, every validation rule, every matching tier, state guards, approval gate, dry run, live run, report, audit, settings |
| `backend/test_recovery_and_reports.py` | 29 | Artifact security, error envelope, validation report CSV, recommendations, checkpoint, resume, retry |
| `backend/test_extension_api.py` | 17 | Extension contract, approval guards, event recording, Playwright/extension separation |
| `backend/test_rules_and_reports.py` | 20 | Unmatched-record report, and every configurable validation rule flipped and measured |
| `extension/test_extension_e2e.py` | 11 | Real Chromium: service worker, popup, sign-in, tab detection, portal fill, no-submit guarantee, reference capture |
| `backend/test_automation_api.py` | 143 | Profiles, queue, priorities, scheduling, SSE stream, telemetry, reconciliation, extension v2 endpoints |
| `extension/test_extension_v2.py` | 27 | Pagination, dynamic ids, session expiry, offline outbox, Teach mode. Waits follow the run's progress, not a fixed clock, so a slow machine does not fail it |
| `test_automation_api.py --interrupt-prepare` / `--interrupt-check` | 1 + 7 | A run with a dead worker is marked `INTERRUPTED` by the sweep and resumes |

Also part of CI: `npx tsc --noEmit` (0 errors), `npx vite build`, `node
--check` on the 19 extension scripts, and `extension/scripts/package.py`
(manifest 2.1.0). The integration job fails if either server log has a
traceback, an ERROR line or an HTTP 500.

Paper sheets end to end: `python docs/sample-data/paper/check_scan.py --base
http://127.0.0.1:8000` uploads the 7 samples to a running backend and scores
them against `expected.json` (section 18).

The benchmark (`backend/bench_automation.py`) is separate: it starts its own
stack and is described in [BENCHMARKS.md](BENCHMARKS.md).

### Bugs found by these tests

Worth citing, because they were found by testing rather than by reading:

1. **Name similarity over-rewarded shared tokens.** `token_set_ratio` scored
   *Tanvi Bhardwaj* / *Tanvi Joshi* at 73%, above the threshold — the exact
   failure the project exists to prevent.
2. **Skip persistence broke.** Re-validating reset rows the faculty had
   deliberately skipped.
3. **Manual decisions were overturned.** Re-running matching re-derived rows a
   human had already resolved.
4. **Playwright hijacked extension runs.** `retry-failed` on an extension run
   spawned a Playwright thread which, not being `dry_run`, took the *live* path
   and submitted with nobody present.
5. **Duplicate students went undetected.** Two rows reaching the same student by
   different routes would silently overwrite one another.
6. **Header detection missed punctuation.** `"En. No"` was not recognised.
7. **Artifact endpoint had no authentication.** Student names and marks were
   served to anyone who could reach the port.

---

## 16. Known limitations

Stated honestly, because evaluators ask.

| Limitation | Detail |
|---|---|
| **No rollback** | Recovery is complete (checkpoint, resume, retry, idempotent skip) but a submitted mark cannot be un-submitted |
| **Matching uses the database roster** | Not the students rendered on the portal page. In practice the same list; not literally portal-driven |
| **Mock portal only** | The engine and the extension are driven by portal profiles, so another portal is a profile, not code. But only the bundled mock portal (with its chaos mode) has been driven |
| **One process** | The worker pool runs up to 8 runs at once inside one backend process; 4 workers gave a 2.17x speed-up in the benchmark, not 4x. Several backend processes are untested |
| **Crash detection takes 60-90 s** | A run whose worker died is marked `INTERRUPTED` once its heartbeat is 60 s old, by a sweep every 30 s |
| **Benchmark predates the recovery fixes** | BENCHMARKS.md was measured before the separate recovery budget, accepted-save handling and re-login counting, and has not been re-run |
| **SQLite** | One file, no connection pooling under load. Right for a demo, wrong for a campus-wide rollout. The cross-channel one-run-per-sheet check relies on SQLite's write lock and is not fully race-safe on PostgreSQL |
| **Whole file in memory** | Upload reads the file fully rather than streaming; capped at 500 rows |
| **Paper sheets** | OCR is CPU-bound: 5–8 s per page on an idle laptop, several times that under load. Only single-table sheets with one marks column have been tested. Cursive or faint handwriting comes back flagged for a person rather than read |
| **Extension is Chrome-only** | MV3. Firefox needs a manifest variant. A busy sheet (`SHEET_BUSY`) is shown as a plain error, without a link to the blocking run |

---

## 17. Codebase statistics

| Area | Files | Lines |
|---|---|---|
| Backend | 34 | 4,159 |
| Frontend | 45 | 5,681 |
| Extension | 12 | 1,192 |
| Mock portal | 13 | 684 |
| Documentation | 19 | — |
| **Total source** | **~104** | **~11,700** |

**Largest modules:** `routers/batches.py` (522), `services/matcher.py` (446),
`pages/Verification.tsx` (475), `pages/Matching.tsx` (356).

**Database:** 11 tables, 113 columns.
**API:** 39 endpoints across 7 routers plus 2 app-level routes.
**Components:** 20 React components, 11 pages.
**Tests:** 126 checks across 5 suites.

---

## 18. Paper mark sheets: the offline OCR reader

Faculty often have the marks only on paper. A photo, scan or PDF of the sheet
can be uploaded instead of a spreadsheet. A free OCR engine reads it **on the
server, offline** (no API key, no network). The batch it creates then goes
through exactly the same validation, matching and human approval as a
spreadsheet.

### 18.1 API

| Endpoint | Contract |
|---|---|
| `POST /api/scan` | multipart: `files` (1–10, repeated field, in page order), `exam_id`, `notes` (optional). **201** → `{batch, uncertain, warnings[], sheet_title, pages, seconds, engine: "ocr" \| "claude"}`. `batch` has the same shape as the other batch endpoints |
| `GET /api/scan/status` | `{available, engine, max_files: 10, max_file_mb: 20, accepted: [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".pdf"], seconds_per_page}`; `seconds_per_page` is a running average of real reads |
| `GET /api/scan/batches/{id}/rows/{rowId}/snippet` | `image/png`: the row cut from its stored, flattened page, about 12 px of padding, at most 1,000 px wide, `Cache-Control: private`. Any signed-in user. **404** when the row has no stored box or its page is gone |
| `POST /api/ai/scan` | Older alias: one `file` field, same code path |

Errors: **400** with the reader's message written for the teacher
(unsupported, empty, over 20 MB, more than 10 files or pages, no mark table),
**404** unknown exam, **409** locked exam (checked again after reading),
**422** no rows read, **429** the reading queue is full (at most 8 waiting,
150 s each), **503** OCR packages missing, **413** request over 201 MB. The web
app waits up to 5 minutes.

Every row in every batch response carries `source_page` (1-based, or null),
`source_confidence` (0–1, or null) and `has_snippet`. OCR batches have
`source_type = "ocr_scan"`, store their page images in
`upload_batches.source_pages`, hash every original in order into `file_hash`,
and are audited as `AI_SHEET_SCANNED` ("Offline OCR read N rows ...").

**Engine choice.** The setting `scan_engine` is `ocr` (default) or `claude`.
The optional Claude reader is used only when an administrator selects it
**and** credentials are configured, and only for a single photo or PDF.
Otherwise, or if a Claude call fails, OCR reads the sheet and a warning says
why. No key is ever required. `ocr_max_concurrent` (1–4, default 1) sizes the
process-wide reading gate. The router reads the sheet in a worker thread
without holding a database connection.

### 18.2 The OCR pipeline in brief

`backend/app/services/ocr/` (details in its
[README](../backend/app/services/ocr/README.md)):

1. **loading**: file type from the magic bytes, EXIF rotation applied, PDF
   rasterised at about 200 dpi (PyMuPDF).
2. **normalise**: the sheet is found and warped flat, resized to 2,200 px,
   turned upright and deskewed (OpenCV). Ruled lines are erased.
3. **recognizer**: RapidOCR, which runs the PaddleOCR PP-OCRv6 detection and
   recognition models on onnxruntime, CPU only.
4. **layout**: the header line fixes the columns, rows are anchored on the most
   reliable column, and boxes attach to the nearest (slope-corrected) row
   line.
5. **fields**: each cell is cleaned without guessing. A value is `clear` only at
   confidence ≥ 0.80 and unambiguous. Otherwise it is `uncertain`, or
   `illegible` with an empty value.
6. **api**: each marks cell is read again on its own, and a disagreement is
   flagged. Pages are joined in order, and rows repeated where photos overlap
   are kept once.

A row that is not `clear` gets a `source_note`. The validator turns that into
the warning `AI_UNCERTAIN` (shown as `READING_UNCERTAIN`), and the matcher
always holds the row for review. Rows read from paper then follow the name or
enrollment matching rules of 9.4a.

### 18.3 Accuracy on the sample sheets

`docs/sample-data/paper/check_scan.py` on a fresh stack, through the real
upload, validation and matching:

| Sample | Rows | Marks | Enrollment exact | Right student |
|---|---|---|---|---|
| 01 scan, enrollment + name + marks | 25/25 | 25/25 | 25/25 | 25/25 |
| 02 scan, names only | 20/20 | 20/20 | – | 18/20, 2 held for review |
| 03 sideways phone photo, enrollment only | 30/30 | 30/30 | 30/30 | 30/30 |
| 04 one list in two photos, one batch | 40/40 | 40/40 | 40/40 | 40/40 |
| 05 messy photo | 13/13 | 13/13 | 13/13 | 9/13: the other 4 (illegible, over max, blank, duplicate) are held unbound; the corrected 28 is on the right student but held |
| 06 printed register PDF | 20/20 | 20/20 | 20/20 | 20/20 |
| 07 phone screenshot, names only | 15/15 | 15/15 | – | 15/15 |

0 wrong students and nothing unsafe let through. Reading took 23–35 s per page
in that run on a 12-thread laptop under load (214 s for 8 pages), and 5–8 s
per page when the machine was idle.

