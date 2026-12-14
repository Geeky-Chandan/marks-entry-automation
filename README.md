# Marks Entry Automation

A server-side **Playwright automation engine** and a **Chrome extension
(Manifest V3)** that enter approved exam marks into a legacy examination
portal that has **no API**.

The portal can only be used the way a person uses it: sign in, open a mark
sheet, type one mark per student, *Save & Next* through the pages, *Save &
Preview*, *Final Submit*. Both clients do exactly that, driven by one shared
**portal profile**, and both prove what they did:
- every value is read back after it is typed;
- every page save is checked to have moved on;
- after a live submit, the engine reads the portal's own records page and
  compares it with the approved sheet.

Around the automation sits the pipeline that makes it safe to automate:
spreadsheet upload, validation, roster matching and a human approval gate.
Nothing reaches the portal before a person approves it.

The project started as a Smart India Hackathon 2026 problem statement
(internal assessment marks entry). It is tested against a bundled mock portal
with a **chaos mode**: injected HTTP 503s, expiring sessions, element ids that
change on every load, CSRF tokens, pagination and latency. It has not been run
against a real university portal.

---

## Contents

- [Demo flow](#demo-flow)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Key engineering features](#key-engineering-features)
- [Benchmark highlights](#benchmark-highlights)
- [Tests and CI](#tests-and-ci)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [Before automation: the verification pipeline](#before-automation-the-verification-pipeline)
- [Optional AI extras](#optional-ai-extras)
- [Master data and roles](#master-data-and-roles)
- [Documentation](#documentation)
- [Troubleshooting](#troubleshooting)

---

## Demo flow

1. **Upload** a class mark sheet (`.xlsx`, `.csv`). Validation and roster
   matching flag every problem, including the dangerous one: a correct roll
   number next to another student's name.
2. **Approve** the batch by typing `APPROVE`.
3. **Dry run.** The engine signs in, walks every page, types each mark and
   reads it back, and reaches the confirmation page. Then it stops without
   clicking Final Submit. Progress streams live to the run page.
4. **Live run.** It verifies the values already on the portal in place,
   clicks Final Submit once, and reconciles against the portal's records page.
5. **Or use the extension.** In the faculty member's own browser, the side
   panel fills the open sheet page by page. The person clicks Save & Preview
   and Final Submit, and the extension records the portal's reference.
6. **Turn on chaos.** Make the mock portal fail requests, expire sessions and
   change ids on every load. Then watch the retries, re-logins and locator
   heals in the run's event log.

---

## Screenshots

**Run page of a dry run against the chaos-mode portal.** It shows the counters
(retries, heals, re-logins, pages, per-row time), the step timeline sorted
slowest first (a re-login is shown nested under the step it interrupted), the
evidence screenshot of one record, and the Playwright trace download.

![Run page of a dry run under chaos](docs/images/run-page-dry-run.png)

**Chrome extension mid-fill.** The content script types into the live portal
sheet and reads each value back (green = matched). The side panel shows the
run's page, timing, heals and event log. The extension never clicks Save &
Preview or Final Submit.

![Extension side panel during a fill](docs/images/extension-side-panel-fill.png)

**Mock portal in chaos mode:** 15-row pages with ids that change on every load,
an injected HTTP 503, and an expired session.

![Mock portal chaos mode](docs/images/mock-portal-chaos.png)

| Automation console | Portal profiles |
|---|---|
| ![Automation console](docs/images/automation-console.png) | ![Portal profiles](docs/images/portal-profiles.png) |
| Worker pool, run totals, and every engine and extension run with retries, heals and re-logins. | The active profile: ordered locator candidates per element and how often each fallback healed. |

| Live run: read-back after Final Submit | Settings: automation engine |
|---|---|
| ![Live run progress and reconciliation](docs/images/run-page-live-reconciliation.png) | <img src="docs/images/settings-automation.png" alt="Automation engine settings" width="300"> |
| The live run verified every value in place, submitted, and the records page matched all of them. | Pool size, retry budget, backoff, circuit breaker, timeouts, trace/video and retention. |

---

## Architecture

```mermaid
flowchart LR
    subgraph web["Web app (React + TypeScript)"]
        UI["Upload, verify, approve<br/>Automation console, run page"]
    end
    subgraph backend["Backend (FastAPI + SQLAlchemy)"]
        API["REST API<br/>SSE run stream"]
        RUNS[("automation_runs<br/>= the job queue")]
        DISP["Dispatcher thread"]
        WORK["Worker threads (1-8)"]
        PROF[("Portal profile<br/>(JSON)")]
    end
    PW["Playwright + Chromium<br/>PortalDriver, LocatorResolver"]
    PORTAL[("Legacy exam portal<br/>(mock, chaos mode)")]
    subgraph ext["Chrome extension (MV3)"]
        PANEL["Side panel / popup"]
        SW["Service worker<br/>run controller, outbox"]
        CS["Content script<br/>(portal tab)"]
    end

    UI -- "HTTP JSON" --> API
    API -. "SSE: run, log, end" .-> UI
    API -- "INSERT a QUEUED run" --> RUNS
    DISP -- "claim: conditional UPDATE" --> RUNS
    DISP --> WORK
    WORK -- "heartbeat, events, checkpoint" --> RUNS
    PROF --> WORK
    WORK --> PW
    PW -- "sign in, type, read back,<br/>Save & Next, submit, read records" --> PORTAL
    PANEL <--> SW
    SW <--> CS
    CS -- "type, read back,<br/>Save & Next only" --> PORTAL
    SW -- "outbox: events with client_event_id" --> API
    PROF -- "GET /api/extension/profile" --> SW
```

- **One profile, two clients.** The portal profile (paths, ordered locator
  candidates per element, flow options) is data in the database. The engine
  and the extension read the same JSON and report heals in the same format.
  Supporting another portal means writing or recording a profile, not
  changing code.
- **Runs are rows.** A run, its scope, checkpoint, counters and every event
  live in `automation_runs` and `automation_events`. The web app, the audit
  log, resume and the queue all read the same rows. Extension runs land in
  the same tables.
- **The engine submits; the extension does not.** A live engine run clicks
  Final Submit after a dry run passed and the confirmation page checks out.
  The extension only types and saves drafts; a person submits.

The deep dive is [docs/AUTOMATION_ENGINE.md](docs/AUTOMATION_ENGINE.md), with
diagrams of the run lifecycle, the queue and recovery sequence, and the
retry/recovery flow.

---

## Key engineering features

| Feature | How it works |
|---|---|
| **Profile-driven self-healing locators** | Every element (marks field, Save & Next, ...) has an ordered list of candidates (`css`, `xpath=`, `text=`, `label=`, `placeholder=`) with escaped `{enrollment}` templating. The first candidate that matches wins. When a fallback wins, that is a heal: it is logged as `locator.healed` and counted on the profile. |
| **Retry with exponential backoff + jitter** | Transient failures (HTTP 5xx, timeouts, the portal's error page) are retried. The pause after attempt *n* is uniform in [0, min(8 s, base × 2^(n-1))] ("full jitter"). Defaults: 3 attempts, 400 ms base. |
| **Circuit breaker** | 5 consecutive record failures (configurable) stop the run. The current page is saved if it is intact, and the run ends FAILED with a resumable checkpoint instead of failing the whole sheet. |
| **Session-expiry re-login** | A page without the profile's session marker means the session is gone. The engine signs in again, reopens the same page and re-types the values the reload discarded (reading each one back first). This recovery has its own budget of `max(3, attempts)` tries, so it never uses up the step's retries. |
| **Pagination** | Walks the sheet with Save & Next and proves every move: the page indicator must read N+1, or the entry table must change. If the portal accepted a save but the next page failed to load, the engine loads the redirect target instead of posting the page again. |
| **Idempotent read-back + resume from checkpoint** | Each field is read before typing (`15` equals `15.0`). A value already there is verified, not retyped. The checkpoint only covers saved pages, and Resume queues a child run for the rest. |
| **DB-backed job queue** | Priorities, `scheduled_for`, one engine run per portal sheet, a pool of 1-8 workers. A worker claims a run with one conditional `UPDATE`. Heartbeats come every 5 s, and a sweep marks runs whose heartbeat is older than 60 s INTERRUPTED (resumable). No broker. |
| **Submit exactly once** | Before Final Submit, the confirmation page must list only approved values. A `portal.submit` marker is committed before the click, and the click is never retried. An error after the click is "outcome unknown", settled by reading the portal. |
| **Post-submit reconciliation** | After Final Submit the engine opens the portal's records page and compares every stored mark with the approved sheet. A difference marks the record FAILED and the run PARTIAL. A re-check can be run later. |
| **Playwright trace + video** | Each run can record `trace.zip` and `video.webm`. Tracing is paused during sign-in, so credentials never enter the trace. Downloads are limited to admins, heads of department and the person who started the run, and retention keeps the newest 30 runs. |
| **SSE live progress** | The run page streams `run` / `log` / `end` events. It uses a 120 s ticket bound to one run, never the login token in a URL, and resumes from `Last-Event-ID` after a drop. |
| **Extension Teach mode** | A person clicks the marks box, Save & Next, Save & Preview and the signed-in marker once. The recorder generates ranked candidates (rejecting ids that change between two loads) and uploads an inactive profile for an admin to test and activate. |
| **Offline-safe, exactly-once event outbox** | Every extension event gets a `client_event_id` and is written to `chrome.storage.local` before any network call. Batches of up to 50 are retried with backoff (0.5-60 s plus jitter). A unique index on `(run_id, client_event_id)` makes replays harmless. |
| **MV3 durability** | Chrome may stop the service worker at any time. The run state lives in `chrome.storage.local` (restricted to trusted contexts, so content scripts cannot read it), and phase changes are compare-and-set. Page loads and a 30 s `chrome.alarms` tick pick the run up again, and a browser restart restores it as paused. |

---

## Benchmark highlights

From [docs/BENCHMARKS.md](docs/BENCHMARKS.md): one full run ("run 3") of
`backend/bench_automation.py` against the chaos-mode mock portal. The machine
was a laptop (Intel i5-12450H, Python 3.14.2, Playwright 1.62.0, Chromium
151), with AI healing off.

| Measure | Result |
|---|---|
| Faults handled | 94 engine runs met 101 injected HTTP 503s and 65 expired sessions, and healed 8 locators 1104 times |
| Correctness | An independent checker compared 11592 portal values with the spreadsheet: **0 wrong** |
| Reconciliation | 22 live runs read back 2772 records: 2772 matched, 0 mismatched |
| Baseline, 126 students, no faults | Dry run 15.55 s median (494.8 rows/min); live run 5.88 s |
| Hostile portal (dynamic ids, CSRF, 25-row pages, 5% 503s, 20-120 ms latency, 60-request sessions) | All 3 reps completed: dry 21.22 s, live 9.46 s, 27-30 heals per dry run |
| Worker pool, 4 batches (504 rows) | 63.23 s with 1 worker, 40.68 s with 2 (1.55x), 29.19 s with 4 (2.17x) |
| Crash recovery (backend killed mid-run) | Marked INTERRUPTED 62.6 s and 62.0 s after the kill; Resume finished both runs with 0 wrong and 0 missing, and typed no value the portal already held |
| Cost of tracing | 35.1 s instead of 15.55 s, about 48 MB of trace |
| Queue wait | Median 19 ms, max 219 ms |
| Failures | 5 of 27 single-batch dry runs ended FAILED, all in the tightened extra scenarios (none in the brief's own 14). Each stopped cleanly with 0 wrong values; one Resume completed 4 of the 5 |

**The dataset predates later fixes and has not been re-run.** Those failures
came from recovery steps using up the retry budget. Recovery now has its own
budget, an accepted save is not posted twice, and every re-login is counted.
These fixes are covered by unit tests, but no new benchmark figure exists for
them (see the note at the top of BENCHMARKS.md).

---

## Tests and CI

Every suite prints one `PASS`/`FAIL` line per check.
[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs them on
`ubuntu-latest` in four jobs. A step fails on a non-zero exit, on any `FAIL`
line, or when no `PASS` line was printed
([`.github/scripts/run-suite.sh`](.github/scripts/run-suite.sh)).

| Suite | Checks | What it covers | CI job |
|---|---|---|---|
| `backend/test_engine_unit.py` | 318 | Retry/recovery budgets, circuit breaker, locator healing and escaping, AI-heal fences, pagination, accepted saves, re-login, queue claims, crash recovery; fixture portal with scripted faults | backend-unit |
| `backend/test_api_guards.py` | 149 | Run lifecycle rules, concurrent starts, `SHEET_BUSY`, stream tokens, trace/video access, secret masking | backend-unit |
| `mock-portal/test_mock_portal.py` | 89 | The chaos portal: paging, drafts, 503s, session expiry, dynamic ids, CSRF, seeds | backend-unit |
| `npx tsc --noEmit`, `npx vite build` | 0 errors, OK | Type-check and production build | frontend |
| `frontend/src/test/run-tests.mjs` | 58 | Web app logic in Node | frontend |
| `frontend/src/test/test_web_ui.py` | 63 | Run, dashboard, verification and profile pages in Chromium against a fake API | frontend |
| `node --check` + `extension/scripts/package.py` | 19 files, manifest 2.1.0 | Syntax of every extension script; manifest and store zip | extension |
| `extension/test_extension_units.py` | 185 | Locators, recorder, outbox, run controller, submit guard; in-test servers | extension |
| `backend/test_end_to_end.py` | 53 | Upload, validation, matching, approval, dry and live run | integration |
| `backend/test_recovery_and_reports.py` | 29 | Security, resume/retry, reports | integration |
| `backend/test_extension_api.py` | 17 | Extension backend contract | integration |
| `backend/test_rules_and_reports.py` | 20 | Configurable rules, unmatched report | integration |
| `extension/test_extension_e2e.py` | 11 | Real MV3 extension, popup flow | integration |
| `backend/test_automation_api.py` | 143 | Profiles, queue, priorities, scheduling, SSE, telemetry, reconciliation | integration |
| `extension/test_extension_v2.py` | 27 | Pagination, dynamic ids, session expiry, offline outbox, Teach mode | integration |
| `test_automation_api.py --interrupt-prepare` / `--interrupt-check` | 1 + 7 | Fake a dead worker, wait for the sweep, resume | integration |

The counts are from the last full pass on a fresh stack. That pass ended with
0 tracebacks, 0 ERROR lines and 0 HTTP 500s in both server logs, which the
integration job also checks.

Run the stack suites yourself (mock portal and backend running on **fresh**
databases; the suites share state on purpose, so keep this order):

```bash
python backend/test_end_to_end.py
python backend/test_recovery_and_reports.py
python backend/test_extension_api.py
python backend/test_rules_and_reports.py
python extension/test_extension_e2e.py
python backend/test_automation_api.py
python extension/test_extension_v2.py
```

The suites that need nothing running:

```bash
python backend/test_engine_unit.py
python backend/test_api_guards.py
python mock-portal/test_mock_portal.py
python extension/test_extension_units.py
```

---

## Quick start

Three processes plus the extension. Python 3.12 or newer (developed on 3.14,
CI runs 3.12), Node 20 or newer, and Chrome 116 or newer for the extension.

```bash
# 1. Mock examination portal - port 9000 (sign in as examcell / portal123)
cd mock-portal
pip install -r requirements.txt
uvicorn app:app --port 9000

# 2. Backend API and automation engine - port 8000
cd backend
pip install -r requirements.txt
python -m playwright install chromium
uvicorn app.main:app --port 8000

# 3. Web app - port 5173 (proxies /api to port 8000)
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173. In development the database is created and seeded
on first start, and the login screen lists one demo account per role (for
example `admin@demo.edu` / `admin123`).

**4. Chrome extension.** Open `chrome://extensions`, turn on Developer mode,
choose **Load unpacked** and select the `extension/` folder. Sign in to the
portal in a tab and open a mark sheet. Then click the extension's icon (or
open its side panel), sign in with a faculty account, pick an approved batch
and press **Fill this portal page**. Details:
[extension/README.md](extension/README.md).

**Single process.** `cd frontend && npm run build` produces `frontend/dist`.
When it exists, the backend serves the whole app on port 8000.

**Chaos mode.** Configure it at run time through the mock portal's dev
endpoint:

```bash
curl -s -X POST -H 'X-Sync-Token: mock-portal-sync' -H 'Content-Type: application/json' \
     -d '{"page_size":10,"latency_ms":[50,400],"error_rate":0.1,
          "session_ttl_requests":40,"dynamic_ids":true,"csrf":true,"seed":42}' \
     http://localhost:9000/__dev/chaos
```

Every option is described in [mock-portal/README.md](mock-portal/README.md).

---

## Configuration

Copy `backend/.env.example` to `backend/.env`. Real environment variables win
over the file.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `production` requires a real `SECRET_KEY`, turns demo data off and restricts CORS |
| `SECRET_KEY` | Signs login tokens; changing it signs everyone out |
| `DATABASE_URL` | SQLite by default; any SQLAlchemy URL |
| `ARTIFACTS_DIR` | Uploaded sheets, run screenshots, traces and videos |
| `SEED_DEMO_DATA` | Demo courses, students and accounts (default: on in development) |
| `BOOTSTRAP_ADMIN_EMAIL` / `_PASSWORD` | First admin for a real install |
| `FRONTEND_DIST` | Built web app for the single-process mode |
| `PORTAL_URL` / `PORTAL_USERNAME` / `PORTAL_PASSWORD` | Initial portal settings (afterwards edited in Settings) |
| `PORTAL_SYNC_TOKEN` | Shared with the mock portal for roster sync and `/__dev/*` |
| `ANTHROPIC_API_KEY`, `AI_MODEL`, `AI_ENABLED` | Optional AI extras only; leave empty to run without them |

**Automation engine settings** (web app, Settings → Automation engine; exam
cell admins only, every change audited):

| Setting | Default | Range |
|---|---|---|
| Concurrent runs (`automation_max_workers`) | 2 | 1-8 |
| Attempts per action, including the first (`automation_retry_attempts`) | 3 | 1-10 |
| Backoff base (`automation_backoff_ms`) | 400 ms | 0-30000 |
| Circuit breaker (`automation_circuit_breaker`) | 5 consecutive failures | 1-1000 |
| Action timeout (`automation_action_timeout_ms`) | 15000 ms | 1000-120000 |
| Typing delay (`automation_type_delay_ms`) | 0 ms per key | 0-500 |
| Keep recordings for (`automation_artifact_keep_runs`) | newest 30 runs | 1-10000 |
| Record a Playwright trace / video | on / off | |
| Read back after a live submit (`automation_reconcile`) | on | |
| Require a clean dry run before a live run (`require_dry_run`) | on | |
| Headless browser (`portal_headless`) | on | |

---

## Project layout

```
.
├── backend/                  FastAPI + SQLAlchemy + Playwright
│   ├── app/
│   │   ├── automation/       the engine
│   │   │   ├── queue.py          DB-backed job queue: dispatcher, workers, claims, heartbeats, recovery
│   │   │   ├── runner.py         one run: page walk, recovery, checkpoint, submit, reconcile, telemetry
│   │   │   ├── portal_driver.py  Playwright page object driven by the profile
│   │   │   ├── locators.py       ordered candidates, escaping, heal reporting, fenced AI healing
│   │   │   ├── resilience.py     RetryPolicy (full jitter, recovery budget), CircuitBreaker
│   │   │   ├── profiles.py       builtin profile, validation, heal statistics
│   │   │   ├── diagnostics.py    "Test on portal": resolve every element, type nothing
│   │   │   └── errors.py, selectors.py
│   │   ├── routers/          automation, extension, profiles, batches, exams, admin, audit, settings, portal, ai, auth
│   │   ├── services/         parser, validator, matcher, name_utils, serializers, audit, report, roster_import, ...
│   │   └── models.py, main.py, seed.py, migrations.py
│   ├── bench_automation.py   the benchmark (docs/BENCHMARKS.md)
│   └── test_*.py             backend suites
├── extension/                Chrome extension, Manifest V3
│   ├── background/           service worker: run-controller, run-store, outbox, recorder, profile-store, ...
│   ├── content/              content script (filler, submit guard), Teach mode overlay
│   ├── shared/               locator engine, profile, recorder core, UI controller
│   ├── sidepanel/, popup/, options/
│   ├── scripts/package.py    manifest check + store zip
│   └── test_extension_*.py
├── frontend/                 React + TypeScript + Vite + Tailwind + TanStack Query + Zustand
├── mock-portal/              legacy-style portal with chaos mode (FastAPI + Jinja2)
├── docs/                     engine deep dive, benchmarks, manuals, images, sample data
├── .github/                  CI workflow and helper scripts
└── branding.json             institution, courses and demo accounts for seeding
```

---

## Before automation: the verification pipeline

The automation only ever reads approved batches. Getting a batch approved:

| Stage | What happens |
|---|---|
| **Upload** | `.xlsx` / `.xlsm` / `.csv` / `.tsv`. The browser shows an instant preview with the header row and column mapping detected. The server stores the original with a SHA-256 hash and re-parses it as the source of truth. |
| **Validate** | Blank or non-numeric marks, negative marks, marks above the maximum, unusual fractions, duplicates, and statistical anomalies (z-score outliers, suspicious uniformity, implausible full-marks share). |
| **Match** | Tier 1 exact enrollment; tier 2 confusable characters (`O`/`0`, `I`/`1`, `S`/`5`); tier 3 RapidFuzz name similarity tuned for Indian names (word order, initials, `Kumar`/`Kr`, `Mohammed`/`Mohd`); tier 4 manual. |
| **Name guard** | Even an exact roll-number match is held for review when the name disagrees. This stops marks landing on the wrong student. |
| **Verify and approve** | Ready / review / invalid / skipped / absent breakdown and a roster coverage check, then an approval gate that needs the word `APPROVE`. |
| **Audit and report** | Every login, edit, match decision, approval, setting change and portal action is in the audit log (CSV export). A printable record per batch has the file hash, approver, portal reference and every record's outcome. |

The batch is a state machine (`UPLOADED → VALIDATED → MATCHED → APPROVED →
DRY_RUN_PASSED → SUBMITTING → COMPLETED | PARTIALLY_FAILED`). Every
state-changing endpoint checks the current state and answers `409` otherwise,
so an unapproved or double submission is refused by the API, not just hidden
in the UI.

---

## Optional AI extras

The project runs completely without AI, and no paid API key is needed for
anything above. With Claude API credentials configured on the server
(`ANTHROPIC_API_KEY`, or `ant auth login`), four helpers appear:
- column-map suggestions for unusual sheet layouts;
- a second opinion on a doubtful record;
- a plain-language briefing for the approver;
- reading a photographed paper mark sheet into a batch.

The engine can also ask the model for a locator when every candidate fails,
fenced to fields that are verified afterwards (never buttons). Without
credentials every AI control stays hidden, and the benchmark ran with AI off.
All AI output is a suggestion: validation, matching and human approval still
decide what reaches the portal.

---

## Master data and roles

Exam cell admins manage students (search, CSV roster import with a dry run,
export), courses, exams (portal code, maximum marks, lock), enrollments, staff
accounts and the institution's name, logo and academic year. Nothing about a
college is hard-coded; see [docs/CUSTOMISATION.md](docs/CUSTOMISATION.md).

| Role | Can |
|---|---|
| Faculty | Upload, review and approve their batches; run the automation; use the extension |
| Head of Department | Faculty rights, plus students, courses, exams, enrollments, and creating or editing inactive portal profiles |
| Exam cell admin | Everything, plus staff accounts, institution details, Settings, and testing, activating and deleting portal profiles |

---

## Documentation

| Document | For |
|---|---|
| [docs/AUTOMATION_ENGINE.md](docs/AUTOMATION_ENGINE.md) | Engine deep dive: lifecycle, queue and recovery, locator healing, retry/recovery, pagination, reconciliation, telemetry, trade-offs, limitations |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Method, scenarios and every measured figure |
| [extension/README.md](extension/README.md) | Extension architecture, run state machine, outbox, Teach mode, permissions |
| [docs/PORTAL_PROFILE_SPEC.md](docs/PORTAL_PROFILE_SPEC.md) | Profile format and the contract shared by both clients and the mock portal |
| [mock-portal/README.md](mock-portal/README.md) | The mock portal and its chaos mode |
| [docs/TECHNICAL_DOCUMENTATION.md](docs/TECHNICAL_DOCUMENTATION.md) | Whole-system technical reference and API |
| [docs/USER_MANUAL.md](docs/USER_MANUAL.md) | Every screen, setting and troubleshooting step |
| [docs/RESUME_NOTES.md](docs/RESUME_NOTES.md) | CV bullets, pitch, interview Q&A and a demo script |
| [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) | What the system does with student data |
| [docs/CUSTOMISATION.md](docs/CUSTOMISATION.md) | Rebranding for another college |
| [docs/sample-data/DATASET_INDEX.md](docs/sample-data/DATASET_INDEX.md) | What each sample file proves |

Interactive API documentation is at http://localhost:8000/docs.

---

## Troubleshooting

- **"Chromium could not be launched"**: run `python -m playwright install
  chromium` in the backend's environment. The error appears in the run's event
  log.
- **A run waits in QUEUED**: all workers are busy, it is scheduled for later,
  or another engine run holds the same portal sheet (runs on one sheet go one
  at a time).
- **Watching the browser**: turn off "Run the browser headless" in Settings.
  Chromium then opens visibly and slows down to a readable speed.
- **The extension says "No approved batches"**: approve a batch in the web app
  first. The extension cannot fill marks nobody approved.
- **Starting fresh**: stop the servers and delete `backend/marks.db` and
  `mock-portal/portal.db`. Both are recreated and seeded on the next start.

More in [docs/USER_MANUAL.md](docs/USER_MANUAL.md#13-troubleshooting).
