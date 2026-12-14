<a id="readme-top"></a>

<div align="center">

<p><img src="docs/media/banner.svg" alt="Marks Entry Automation: a paper mark sheet and a spreadsheet flow through a browser that types and reads back every mark, into a legacy exam portal that confirms them" width="100%"></p>

<p><b>A self-healing Playwright engine and a Chrome MV3 extension that enter approved exam marks into a legacy university portal with no API, reading back every value they type.</b></p>

<p>Marks arrive as a spreadsheet or as photos of a handwritten sheet read by offline OCR, and pass validation, roster matching and a human approval gate before anything is typed.</p>

<p>
<a href="https://github.com/Geeky-Chandan/marks-entry-automation/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Geeky-Chandan/marks-entry-automation/actions/workflows/ci.yml/badge.svg"></a>
<a href="backend/app/automation/"><img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white"></a>
<a href="docs/AUTOMATION_ENGINE.md"><img alt="Playwright" src="https://img.shields.io/badge/Playwright-2EAD33?style=flat-square&logo=data%3Aimage%2Fsvg%2Bxml%3Bbase64%2CPHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCI%2BPHBhdGggZmlsbD0iI2ZmZiIgZD0iTTcgNC42djE0LjhjMCAuOC45IDEuMyAxLjYuOWwxMS42LTcuNGMuNi0uNC42LTEuMyAwLTEuN0w4LjYgMy43QzcuOSAzLjMgNyAzLjggNyA0LjZ6Ii8%2BPC9zdmc%2B"></a>
<a href="docs/TECHNICAL_DOCUMENTATION.md"><img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white"></a>
<a href="docs/AUTOMATION_ENGINE.md#3-job-queue-heartbeats-and-crash-recovery"><img alt="SQLite" src="https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white"></a>
<br>
<a href="frontend/"><img alt="React 18" src="https://img.shields.io/badge/React-18-20232A?style=flat-square&logo=react&logoColor=61DAFB"></a>
<a href="frontend/"><img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white"></a>
<a href="extension/README.md"><img alt="Chrome Manifest V3" src="https://img.shields.io/badge/Chrome-Manifest%20V3-4285F4?style=flat-square&logo=googlechrome&logoColor=white"></a>
<a href="#paper-mark-sheets-read-offline"><img alt="OpenCV" src="https://img.shields.io/badge/OpenCV-5C3EE8?style=flat-square&logo=opencv&logoColor=white"></a>
<a href="#paper-mark-sheets-read-offline"><img alt="RapidOCR, offline" src="https://img.shields.io/badge/RapidOCR-offline-0F766E?style=flat-square&logo=onnx&logoColor=white"></a>
</p>

<p>
<!-- VIDEO_URL -->
<a href="docs/AUTOMATION_ENGINE.md"><b>Engine deep dive</b></a>
&nbsp;·&nbsp;
<a href="extension/README.md"><b>Chrome extension</b></a>
&nbsp;·&nbsp;
<a href="docs/BENCHMARKS.md"><b>Benchmarks</b></a>
&nbsp;·&nbsp;
<a href="#documentation"><b>Docs</b></a>
&nbsp;·&nbsp;
<a href="docs/RESUME_NOTES.md"><b>Resume notes</b></a>
</p>

<!-- DEMO_GIF -->
<a href="#demo-video"><img src="docs/media/demo.gif" alt="Paper sheet read offline, a dry run under chaos, the engine filling the portal, and a live submission read back" width="860"></a>

</div>

## Demo video

A 6-minute tour of every feature: the web app, paper sheets read offline, a dry run against the chaos portal, the Chrome extension, a live submission with read-back, and the university portal itself. <!-- VIDEO_URL -->

| Time | Chapter |
|---|---|
| 00:00 | Website tour |
| 00:23 | Master data |
| 00:33 | Spreadsheet upload |
| 01:09 | Paper sheets, read offline |
| 02:02 | Automation: dry run under chaos |
| 02:56 | Chrome extension |
| 03:53 | Live submission + reconciliation |
| 04:41 | Console, profiles, reports, audit |
| 05:15 | The university portal |

The recording is reproducible: [`scripts/demo/`](scripts/demo/) prepares the data, records every scene with Playwright and cuts the video with ffmpeg.

## Why

- 🏛️ **The portal has no API.** It is a legacy web app: sign in, open a sheet, one box per student, *Save & Next*, *Final Submit*.
- ⌨️ **Teachers re-type hundreds of marks by hand**, from a spreadsheet or a paper list, one student at a time.
- ⚠️ **One slip lands a mark on the wrong student**, and a value typed one row off looks just as valid as the right one.

So this project does the typing and checks its own work. Nothing reaches the portal before a person approves it, every value is read back after it is typed, and a live submit is reconciled against the portal's own records page.

## At a glance

<table>
<tr>
<td align="center" width="25%" valign="top">✅ <b>0 wrong</b><br><sub>of 11,592 portal values that an independent checker compared with the spreadsheet</sub></td>
<td align="center" width="25%" valign="top">💥 <b>101</b><br><sub>HTTP 503s injected by the chaos portal across 94 engine runs</sub></td>
<td align="center" width="25%" valign="top">⌛ <b>65</b><br><sub>portal sessions that expired in the middle of a run</sub></td>
<td align="center" width="25%" valign="top">🩹 <b>1,104</b><br><sub>locator heals while element ids changed on every page load</sub></td>
</tr>
<tr>
<td align="center" valign="top">🧾 <b>2,772 / 2,772</b><br><sub>records matched when live runs read the portal back after Final Submit</sub></td>
<td align="center" valign="top">⏱️ <b>15.55 s</b><br><sub>dry run of a 126-student class, every value typed and read back (median)</sub></td>
<td align="center" valign="top">🧵 <b>2.17×</b><br><sub>faster with 4 workers: 504 rows in 29.19 s instead of 63.23 s</sub></td>
<td align="center" valign="top">🔌 <b>0 wrong, 0 missing</b><br><sub>after the backend was killed mid-run and the run was resumed</sub></td>
</tr>
</table>

<sub>📏 One full run of <code>backend/bench_automation.py</code> against the bundled mock portal in chaos mode, on a laptop, with AI off. 5 of 27 dry runs, all in the tightened added scenarios, ended FAILED, cleanly and with 0 wrong values. The dataset predates later recovery fixes and has not been re-run: <a href="docs/BENCHMARKS.md">method, caveats and every figure</a>.</sub>

## What's inside

The automation engine and the Chrome extension are the core. Everything before them exists so that only approved, checked marks ever reach the portal.

### 🤖 Automation engine · Playwright

<table>
<tr>
<td width="33%" valign="top">🩹 <b>Self-healing locators</b><br>Every element has ordered candidates: CSS, XPath, text, label, placeholder. When a fallback matches, the heal is logged and counted on the portal profile.</td>
<td width="33%" valign="top">🔁 <b>Retry, backoff, circuit breaker</b><br>5xx, timeouts and error pages retry with exponential backoff and full jitter. By default, five record failures in a row stop the run with a resumable checkpoint.</td>
<td width="33%" valign="top">🔑 <b>Session-expiry re-login</b><br>A page without the session marker means the session is gone: sign in, reopen the same page, re-type what the reload discarded, on a separate recovery budget.</td>
</tr>
<tr>
<td valign="top">📑 <b>Pagination that proves each move</b><br><i>Save &amp; Next</i> must land on page N+1, or the table must change. A page the portal already accepted is never posted twice.</td>
<td valign="top">🔍 <b>Read-back and checkpoint resume</b><br>Each field is read before and after typing; a value already there is verified, not retyped. The checkpoint covers saved pages only, so Resume never skips a lost value.</td>
<td valign="top">🗄️ <b>Database-backed job queue</b><br>Runs are rows. One conditional <code>UPDATE</code> claims a run, workers send a heartbeat every 5 s, and a run silent for 60 s becomes INTERRUPTED and resumable. No broker.</td>
</tr>
<tr>
<td valign="top">🎯 <b>Submit once, then reconcile</b><br>A marker is committed before the single, never-retried <i>Final Submit</i> click. Then the portal's records page is read back and compared with the approved sheet.</td>
<td valign="top">🎬 <b>Playwright trace and video</b><br>Each run can record <code>trace.zip</code> and <code>video.webm</code>. Tracing pauses during sign-in, so credentials never enter the trace, and downloads are role-restricted.</td>
<td valign="top">📡 <b>Live progress over SSE</b><br>The run page streams run, log and end events through a 120 s ticket bound to one run, and resumes from <code>Last-Event-ID</code> after a dropped connection.</td>
</tr>
</table>

### 🧩 Chrome extension · Manifest V3

<table>
<tr>
<td width="33%" valign="top">🧩 <b>Side-panel filler</b><br>Fills the open sheet page by page in the teacher's own browser, from the same portal profile. It saves drafts but never clicks <i>Save &amp; Preview</i> or <i>Final Submit</i>: the teacher does.</td>
<td width="33%" valign="top">📮 <b>Offline, exactly-once outbox</b><br>Every event gets a <code>client_event_id</code> and is stored before any network call; a unique index makes replays harmless. Runs survive service-worker shutdowns and browser restarts.</td>
<td width="33%" valign="top">🎓 <b>Teach mode recorder</b><br>Click the marks box and three page elements once. The recorder ranks locator candidates, rejects ids that change between two loads, and uploads an inactive profile for an admin to test.</td>
</tr>
</table>

### 📋 Before automation · from paper or spreadsheet to an approved batch

<table>
<tr>
<td width="33%" valign="top">📸 <b>Paper sheets, read offline</b><br>Photos, scans or PDFs, several photos per sheet. OpenCV flattens each page and RapidOCR reads it on the CPU. Unclear values are held for review beside the handwriting.</td>
<td width="33%" valign="top">🔗 <b>Match by name or enrollment</b><br>Exact or look-alike roll numbers (<code>O</code>/<code>0</code>, <code>I</code>/<code>1</code>) and name matching tuned for Indian names. A right roll number next to someone else's name is held for review.</td>
<td width="33%" valign="top">🛂 <b>Validation and approval gate</b><br>Out-of-range, non-numeric, duplicate and statistically odd marks are flagged. Nothing is automated until someone types <code>APPROVE</code>, and the API refuses out-of-order steps.</td>
</tr>
<tr>
<td valign="top">👥 <b>Roles and audit log</b><br>Faculty, head of department and exam-cell admin. Every login, edit, match decision, approval, setting change and portal action is audited, with CSV export.</td>
<td valign="top">🌪️ <b>Chaos-mode mock portal</b><br>A legacy-style portal that injects 503s, latency, expiring sessions, CSRF tokens and element ids that change on every load, all from a seed.</td>
<td valign="top">🧬 <b>One profile, two clients</b><br>Paths, ordered locators and flow options are JSON in the database. The engine and the extension read the same profile, so a new portal is a data change, not a code change.</td>
</tr>
</table>

## How it works

1. **Upload** a spreadsheet (`.xlsx`, `.csv`) or photos of a paper sheet. Validation and roster matching flag every problem, including a correct roll number next to another student's name.
2. **Approve.** Check what was held for review, then type `APPROVE`.
3. **Dry run.** The engine signs in, walks every page, types each mark and reads it back, checks the confirmation page, and stops without clicking *Final Submit*. Progress streams live to the run page.
4. **Live run.** It verifies the drafts in place, clicks *Final Submit* once and reconciles against the portal's records page.
5. **Or use the extension.** In the teacher's own browser, the side panel fills the open sheet page by page. The teacher submits, and the extension records the portal's reference.

```mermaid
flowchart TB
    sheet["Spreadsheet<br/>.xlsx or .csv"]
    photo["Paper sheet<br/>photos or a PDF"]
    ocr["Offline OCR<br/>OpenCV + RapidOCR"]
    check["API: validate, then<br/>match enrollment or name"]
    approve{{"Web app: review,<br/>then type APPROVE"}}
    queue[("Job queue<br/>rows in SQLite")]
    workers["Workers, 1 to 8<br/>Playwright + Chromium"]
    ext["Chrome extension<br/>teacher's own browser"]
    portal[("Legacy exam portal<br/>no API")]

    photo --> ocr
    ocr --> check
    sheet --> check
    check --> approve
    approve -- "dry run, live run" --> queue
    queue --> workers
    approve -- "approved batch" --> ext
    workers -- "type, read back,<br/>submit once, reconcile" --> portal
    ext -- "type, read back,<br/>Save & Next only" --> portal

    classDef gate fill:#22c55e1f,stroke:#16a34a,stroke-width:2px
    classDef target fill:#f59e0b1f,stroke:#d97706,stroke-width:2px
    classDef paper fill:#14b8a61f,stroke:#0d9488
    class approve gate
    class portal target
    class photo,ocr paper
```

Both clients log every step as events in the same runs table, so the web app's run page and automation console follow engine and extension runs alike, live over SSE.

### A run, step by step

```mermaid
sequenceDiagram
    autonumber
    actor T as Teacher
    participant A as Web app + API
    participant W as Worker + Playwright
    participant P as Exam portal
    T->>A: Approve, start a dry run
    A->>W: Claim the run (one UPDATE)
    A-->>T: Live progress (SSE)
    W->>P: Sign in (trace paused)
    loop Every page
        W->>P: Type a mark, read it back
        W->>P: Save and Next, expect N+1
    end
    W->>P: Preview, check every value
    Note over W,P: The dry run stops here
    T->>A: Start the live run
    W->>P: Verify drafts in place
    W->>A: Commit the submit marker
    W->>P: Final Submit, once
    W->>P: Read the records page back
    W->>A: Reconciliation result
```

The deep dive, with the run lifecycle, the queue and recovery sequence and the retry flow, is [docs/AUTOMATION_ENGINE.md](docs/AUTOMATION_ENGINE.md).

## Paper mark sheets, read offline

Many teachers still keep marks on paper. Photograph the sheet, or scan it to PDF, and upload it like a spreadsheet:

- **Several photos per sheet.** Up to 10 files of JPG, PNG, WebP, BMP, TIFF or PDF, 20 MB each. A class list split across two photos is read in order, and rows repeated where the photos overlap are kept once.
- **Flattened, then read on the CPU.** OpenCV finds the sheet, flattens it, turns it upright and deskews it, phone photos stored sideways included. PyMuPDF rasterises PDFs, and RapidOCR (PaddleOCR models on ONNX Runtime) reads the text. No API key, and nothing leaves the machine.
- **Never guessed.** Anything unclear is marked uncertain or illegible, with the raw reading kept; an illegible mark is left empty. Every marks cell is read a second time on its own, and a disagreement is flagged. A struck-out value merged with its correction is recognised and flagged too.
- **Held for review, with the handwriting beside it.** Each held row shows the strip of the photo it came from, so a person checks it against the paper before anything is approved.
- **Matched by enrollment number or by name**, so names-only and enrollment-only sheets work. Then come the same validation and `APPROVE` gate as for any spreadsheet.

<!-- PAPER_ACCURACY -->

**Measured on the sample sheets** with `docs/sample-data/paper/check_scan.py` against a running server (8 pages, 163 rows):

| Sheet | Rows read | Marks right | Right student | Flagged for a person |
|---|---:|---:|---:|---:|
| 03 enrollment only, tilted phone photo (8.3 MB, stored sideways) | 30/30 | 30/30 | 30/30 | 0 |
| 04 one class list in two photos (one batch) | 40/40 | 40/40 | 40/40 | 1 |
| 05 messy: struck-out value, AB, 17.5, scrawl, 45 > 40, blank, duplicate | 13/13 | 13/13 | 9 placed, rest held by design | 2 |
| 06 printed register, pen marks, PDF | 20/20 | 20/20 | 20/20 | 1 |
| 07 phone screenshot, names only | 15/15 | 15/15 | 15/15 | 0 |

The clean scan (01) and the names-only sheet (02) are scored the same way by `backend/test_ocr_engine.py`. Across every sheet: **0 marks put on a wrong student, and nothing unsafe let through.** Reading takes about 6 to 30 s per page on a laptop CPU.

The seven sample sheets (a clean scan, names only, a sideways phone photo, one list in two photos, a messy sheet with corrections, a printed register as PDF, a phone screenshot) and their ground truth are in [docs/sample-data/paper/](docs/sample-data/paper/).

## Screenshots

<!-- SCREENSHOTS_START -->

<table>
<tr>
<td width="50%" valign="top"><img src="docs/images/paper-sheet-two-photos.png" alt="Two phone photos of a handwritten list read into one batch" width="100%"><br><b>Paper sheet, two phone photos, one batch.</b><br><sub>40 rows read offline; the one unsure name is held with its handwriting shown.</sub></td>
<td width="50%" valign="top"><img src="docs/images/paper-sheet-handwriting-review.png" alt="Messy sheet with the handwriting shown next to each value read" width="100%"><br><b>Messy sheet, checked against the paper.</b><br><sub>Struck-out values, AB, half marks and scrawls are flagged, never guessed.</sub></td>
</tr>
<tr>
<td valign="top"><img src="docs/images/spreadsheet-validation.png" alt="Validation of an uploaded spreadsheet" width="100%"><br><b>Spreadsheet validation.</b><br><sub>Blanks, bad formats, duplicates, unusual fractions and statistical outliers, row by row.</sub></td>
<td valign="top"><img src="docs/images/university-portal-records.png" alt="The portal's acknowledgement after the engine submitted" width="100%"><br><b>The university portal after submission.</b><br><sub>126 entries recorded with an acknowledgement reference, then read back by the engine.</sub></td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/images/run-page-dry-run.png" alt="Run page of a dry run against the chaos-mode portal" width="100%"><br><b>Run page, dry run under chaos.</b><br><sub>Retries, heals, re-logins, pages and per-row time; the step timeline slowest first, with a re-login nested under the step it interrupted; evidence per record and the Playwright trace.</sub></td>
<td width="50%" valign="top"><img src="docs/images/extension-side-panel-fill.png" alt="Chrome extension side panel during a fill" width="100%"><br><b>Chrome extension mid-fill.</b><br><sub>The content script types into the live sheet and reads each value back (green means matched). The side panel shows the page, timing, heals and the event log.</sub></td>
</tr>
<tr>
<td valign="top"><img src="docs/images/mock-portal-chaos.png" alt="Mock portal in chaos mode" width="100%"><br><b>Mock portal in chaos mode.</b><br><sub>15-row pages with ids that change on every load, an injected HTTP 503 and an expired session.</sub></td>
<td valign="top"><img src="docs/images/automation-console.png" alt="Automation console" width="100%"><br><b>Automation console.</b><br><sub>Worker pool, run totals, and every engine and extension run with its retries, heals and re-logins.</sub></td>
</tr>
<tr>
<td valign="top"><img src="docs/images/portal-profiles.png" alt="Portal profiles page" width="100%"><br><b>Portal profiles.</b><br><sub>The active profile: ordered locator candidates per element, and how often each fallback healed.</sub></td>
<td valign="top"><img src="docs/images/run-page-live-reconciliation.png" alt="Live run progress and reconciliation" width="100%"><br><b>Live run, read back after Final Submit.</b><br><sub>Every value verified in place, submitted once, and matched against the portal's records page.</sub></td>
</tr>
<tr>
<td align="center" valign="top"><img src="docs/images/settings-automation.png" alt="Automation engine settings" width="260"><br><b>Engine settings.</b><br><sub>Pool size, retry budget, backoff, circuit breaker, timeouts, trace and video, retention.</sub></td>
<td align="center" valign="top"><img src="docs/images/extension-after-submit.png" alt="Extension side panel after the teacher submitted" width="190"><br><b>After the teacher submits.</b><br><sub>The extension reads the portal's reference and closes the run once every event is delivered.</sub></td>
</tr>
</table>

<!-- SCREENSHOTS_END -->

## Tech stack

| Part | Built with |
|---|---|
| Automation engine | Python 3.12+, Playwright (sync API) and Chromium in worker threads |
| Backend API | FastAPI, SQLAlchemy 2, SQLite in WAL mode, Server-Sent Events, RapidFuzz, openpyxl |
| Paper-sheet OCR | RapidOCR (PaddleOCR models on ONNX Runtime), OpenCV, PyMuPDF, Pillow, NumPy |
| Web app | React 18, TypeScript, Vite, Tailwind CSS, TanStack Query, Zustand, SheetJS |
| Chrome extension | Manifest V3 in plain JavaScript, no build step: service worker, side panel, content scripts, `chrome.storage`, `chrome.alarms` |
| Mock portal | FastAPI and Jinja2, with a seeded chaos mode |
| CI | GitHub Actions, five jobs: backend unit, paper sheets (OCR), frontend, extension, integration |

## Quick start

<details>
<summary><b>Run it locally</b>: mock portal, backend, web app and the extension</summary>
<br>

**You need** Python 3.12 or newer (developed on 3.14, CI runs 3.12), Node 20 or newer, and Chrome 116 or newer for the extension.

**1. Install once.** On Linux, macOS or Git Bash, `./setup.sh` installs the Python and Node dependencies and Playwright's Chromium. On Windows without Bash:

```bat
pip install -r backend\requirements.txt -r mock-portal\requirements.txt
python -m playwright install chromium
cd frontend && npm ci
```

**2. Start everything.** `start-all.bat` on Windows (three windows) or `./start-all.sh` on Linux and macOS (Ctrl+C stops all three). That is the mock portal on port 9000, the backend on 8000 (interactive API docs at http://localhost:8000/docs) and the web app on 5173.

**3. Sign in** at http://localhost:5173 with a demo account. The login screen lists the first two:

| Account | Sign in with | Password |
|---|---|---|
| Faculty | `rohit.singh@ggsipu.ac.in` | `faculty123` |
| Exam cell admin | `admin@demo.edu` | `admin123` |
| Mock portal, http://localhost:9000 | `examcell` | `portal123` |

**4. Load the extension.** Open `chrome://extensions`, turn on Developer mode, choose **Load unpacked** and select the `extension/` folder. Sign in to the portal in a tab and open a mark sheet. Then open the extension's side panel, sign in as faculty, pick an approved batch and press **Fill this portal page**. Details: [extension/README.md](extension/README.md).

**Chaos mode.** Make the portal hostile at run time:

```bash
curl -s -X POST -H 'X-Sync-Token: mock-portal-sync' -H 'Content-Type: application/json' \
     -d '{"page_size":10,"latency_ms":[50,400],"error_rate":0.1,
          "session_ttl_requests":40,"dynamic_ids":true,"csrf":true,"seed":42}' \
     http://localhost:9000/__dev/chaos
```

`POST /__dev/chaos/reset` with the same header turns it off. Every option is in [mock-portal/README.md](mock-portal/README.md).

**Single process.** `cd frontend && npm run build` writes `frontend/dist`. When it exists, the backend serves the whole app on port 8000.

</details>

## Project structure

<details>
<summary><b>Where things live</b></summary>
<br>

```
.
├── backend/                  FastAPI + SQLAlchemy + Playwright
│   ├── app/
│   │   ├── automation/       the engine
│   │   │   ├── queue.py          DB-backed job queue: dispatcher, workers, claims, heartbeats, recovery
│   │   │   ├── runner.py         one run: page walk, recovery, checkpoint, submit, reconcile, telemetry
│   │   │   ├── portal_driver.py  Playwright page object driven by the profile
│   │   │   ├── locators.py       ordered candidates, escaping, heal reporting
│   │   │   ├── resilience.py     RetryPolicy (full jitter, recovery budget), CircuitBreaker
│   │   │   ├── profiles.py       builtin profile, validation, heal statistics
│   │   │   └── diagnostics.py    "Test on portal": resolve every element, type nothing
│   │   ├── services/
│   │   │   ├── ocr/              offline sheet reader: loading, normalise, recognizer, layout, fields
│   │   │   └── ...               parser, validator, matcher, name_utils, serializers, audit, report
│   │   ├── routers/          REST API: batches, automation, extension, profiles, exams, admin, audit, ...
│   │   └── models.py, main.py, seed.py, migrations.py
│   ├── bench_automation.py   the benchmark behind docs/BENCHMARKS.md
│   └── test_*.py             backend suites
├── extension/                Chrome extension, Manifest V3, plain JavaScript
│   ├── background/           service worker: run controller, run store, outbox, recorder, profile store
│   ├── content/              content script (filler, submit guard), Teach mode overlay
│   ├── shared/               locator engine, profile, recorder core, UI controller
│   └── sidepanel/, popup/, options/, scripts/package.py
├── frontend/                 React + TypeScript + Vite + Tailwind: 14 pages
├── mock-portal/              legacy-style exam portal with a chaos mode (FastAPI + Jinja2)
├── docs/                     deep dives, benchmarks, manuals, screenshots, media
│   └── sample-data/          sample spreadsheets, and paper/ with photographed sheets and ground truth
├── .github/                  CI workflow and helper scripts
├── branding.json             institution, courses, roster and demo accounts used for seeding
└── setup.sh, start-all.sh, start-all.bat
```

</details>

## Tests and CI

Every suite prints one `PASS` or `FAIL` line per check. [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs them on `ubuntu-latest` in five jobs, and a step fails on a non-zero exit, on any `FAIL` line, or when no `PASS` line was printed ([`run-suite.sh`](.github/scripts/run-suite.sh)).

<!-- TEST_COUNTS_START -->

| Suite | Checks | What it covers | CI job |
|---|---:|---|---|
| `backend/test_engine_unit.py` | 318 | Retry and recovery budgets, circuit breaker, locator healing and escaping, pagination, accepted saves, re-login, queue claims, crash recovery, on a fixture portal with scripted faults | backend-unit |
| `backend/test_api_guards.py` | 149 | Run lifecycle rules, concurrent starts, `SHEET_BUSY`, stream tokens, trace and video access, secret masking | backend-unit |
| `backend/test_name_or_enrollment.py` | 158 | Names-only and enrollment-only sheets, short forms (Kr., Mohd.), initials, ambiguous names, two rows on one student | backend-unit |
| `mock-portal/test_mock_portal.py` | 89 | The chaos portal: paging, drafts, 503s, session expiry, dynamic ids, CSRF, seeds | backend-unit |
| `backend/test_ocr_engine.py` | 275 | Offline OCR: marks, enrollment and name clean-up, layout, rotation, PDFs, error messages, every sample sheet scored against its ground truth | paper-sheets |
| `backend/test_paper_scan.py` | 168 | `POST /api/scan`: multi-photo sheets, handwriting snippets, limits, errors, the old alias | paper-sheets |
| `npx tsc --noEmit`, `npx vite build` | 0 errors | Type-check and production build | frontend |
| `frontend/src/test/run-tests.mjs` | 101 | Web app logic in Node | frontend |
| `frontend/src/test/test_web_ui.py` | 120 | Upload (spreadsheet and paper), run, dashboard, verification and profile pages in Chromium against a fake API | frontend |
| `node --check`, `extension/scripts/package.py` | 19 files | Syntax of every extension script; manifest 2.1.0 and the store zip | extension |
| `extension/test_extension_units.py` | 185 | Locators, recorder, outbox, run controller, submit guard, with in-test servers | extension |
| `backend/test_end_to_end.py` | 54 | Upload, validation, matching, approval, dry and live run | integration |
| `backend/test_recovery_and_reports.py` | 29 | Security, resume and retry, reports | integration |
| `backend/test_extension_api.py` | 17 | Extension backend contract | integration |
| `backend/test_rules_and_reports.py` | 20 | Configurable rules, unmatched report | integration |
| `extension/test_extension_e2e.py` | 11 | The real MV3 extension, popup flow | integration |
| `backend/test_automation_api.py` | 143 | Profiles, queue, priorities, scheduling, SSE, telemetry, reconciliation | integration |
| `extension/test_extension_v2.py` | 27 | Pagination, dynamic ids, session expiry, offline outbox, Teach mode | integration |
| `test_automation_api.py --interrupt-prepare` / `--interrupt-check` | 1 + 7 | Fake a dead worker, wait for the recovery sweep, resume | integration |

**1,872 checks in all**, every one of them run by the 5-job GitHub Actions workflow on each push. The last full local pass on a fresh stack ended with 0 tracebacks, 0 ERROR lines and 0 HTTP 500s in both server logs (the integration job checks that too).

<!-- TEST_COUNTS_END -->

<details>
<summary><b>Run the suites yourself</b></summary>
<br>

Nothing needs to be running for these:

```bash
python backend/test_engine_unit.py
python backend/test_api_guards.py
python mock-portal/test_mock_portal.py
python backend/test_ocr_engine.py
python extension/test_extension_units.py
```

These need the mock portal (9000) and the backend (8000) on **fresh** databases. They share state on purpose, so keep this order:

```bash
python backend/test_end_to_end.py
python backend/test_recovery_and_reports.py
python backend/test_extension_api.py
python backend/test_rules_and_reports.py
python extension/test_extension_e2e.py
python backend/test_automation_api.py
python extension/test_extension_v2.py
```

</details>

## Documentation

| Document | What is in it |
|---|---|
| [docs/AUTOMATION_ENGINE.md](docs/AUTOMATION_ENGINE.md) | Engine deep dive: lifecycle, queue and crash recovery, locator healing, retry and recovery, pagination, reconciliation, telemetry, trade-offs, limitations |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Method, machine, 13 scenarios and every measured figure |
| [extension/README.md](extension/README.md) | Extension architecture, run state machine, outbox, Teach mode, permissions, safety properties |
| [docs/PORTAL_PROFILE_SPEC.md](docs/PORTAL_PROFILE_SPEC.md) | The profile format: the contract shared by the engine, the extension and the mock portal |
| [mock-portal/README.md](mock-portal/README.md) | The mock portal and every chaos option |
| [docs/TECHNICAL_DOCUMENTATION.md](docs/TECHNICAL_DOCUMENTATION.md) | Whole-system technical reference and API |
| [docs/USER_MANUAL.md](docs/USER_MANUAL.md) | Every screen, setting and troubleshooting step |
| [docs/RESUME_NOTES.md](docs/RESUME_NOTES.md) | CV bullets, a 60-second pitch, interview questions and a demo script |
| [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md) | What the system does with student data |
| [docs/CUSTOMISATION.md](docs/CUSTOMISATION.md) | Rebranding for another college |
| [docs/sample-data/DATASET_INDEX.md](docs/sample-data/DATASET_INDEX.md) | What each sample spreadsheet proves |
| [docs/sample-data/paper/README.md](docs/sample-data/paper/README.md) | The seven paper-sheet samples and how to score a scan |

## Limitations

These are real, and most were found by the benchmark or by review.

- **Tested against the bundled mock portal only.** No real university portal has been driven. Supporting one means recording or writing a portal profile, then testing and activating it.
- **The benchmark predates the recovery fixes.** Its 5 failed dry runs, all in the tightened added scenarios, ran out of one step's retry budget: back-to-back 503s, while reopening the sheet and signing in again spent attempts from the same budget. Recovery now has its own budget and an accepted save is never posted twice, both covered by unit tests, but there is no new benchmark figure yet.
- **A crashed run is detected 60 to 90 s** after its last heartbeat: a 60 s stale cut-off plus a 30 s sweep.
- **One process on SQLite.** The worker pool scales sub-linearly (2.17× with 4 workers). Several backend processes and PostgreSQL are untested, and the cross-channel "one run per sheet" rule is not fully race-safe on PostgreSQL.
- **A crash loses the unsaved page**: up to one page of typing, or all of it on a single-page sheet. Nothing can roll back a *Final Submit*; reconciliation detects a difference, it cannot undo it.
- **Final Submit commits the whole sheet**, including approved drafts of other batches on the same sheet. The confirmation check allows only approved values.
- **The extension is Chrome only** (MV3 side panel), and it shows a busy sheet as a plain error message.
- **Paper sheets are slow, and still need a person.** OCR runs on the CPU, so a phone photo can take tens of seconds on a busy laptop. Messy handwriting means more rows held for review; that is by design, since nothing unclear is guessed.

## Reference

<details>
<summary><b>Configuration</b></summary>
<br>

Copy `backend/.env.example` to `backend/.env`. Real environment variables win over the file.

| Variable | Purpose |
|---|---|
| `APP_ENV` | `production` requires a real `SECRET_KEY`, turns demo data off and restricts CORS |
| `SECRET_KEY` | Signs login tokens; changing it signs everyone out |
| `DATABASE_URL` | SQLite by default; any SQLAlchemy URL |
| `ARTIFACTS_DIR` | Uploaded sheets, run screenshots, traces and videos |
| `SEED_DEMO_DATA` | Demo courses, students and accounts (default: on in development) |
| `BOOTSTRAP_ADMIN_EMAIL` / `_PASSWORD` | First admin for a real install |
| `FRONTEND_DIST` | Built web app for the single-process mode |
| `PORTAL_URL` / `PORTAL_USERNAME` / `PORTAL_PASSWORD` | Initial portal settings, afterwards edited in Settings |
| `PORTAL_SYNC_TOKEN` | Shared with the mock portal for roster sync and `/__dev/*` |
| `ANTHROPIC_API_KEY`, `AI_MODEL`, `AI_ENABLED` | Optional extras only (below); leave them empty |

**Automation engine settings** are in the web app under Settings, Automation engine. Only exam cell admins can change them, and every change is audited.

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

</details>

<details>
<summary><b>Roles</b></summary>
<br>

| Role | Can |
|---|---|
| Faculty | Upload, review and approve their batches; run the automation; use the extension |
| Head of Department | Faculty rights, plus students, courses, exams, enrollments, and creating or editing inactive portal profiles |
| Exam cell admin | Everything, plus staff accounts, institution details, Settings, and testing, activating and deleting portal profiles |

Exam cell admins also manage the master data: students (search, CSV roster import with a dry run, export), courses, exams (portal code, maximum marks, lock) and the institution's name, logo and academic year. Nothing about a college is hard-coded; see [docs/CUSTOMISATION.md](docs/CUSTOMISATION.md).

</details>

<details>
<summary><b>Optional AI extras, off by default</b></summary>
<br>

Nothing in this project needs an API key, and the benchmark ran with AI off. If Claude API credentials are configured on the server, a few optional helpers appear: column-map suggestions for unusual sheet layouts, a second opinion on a doubtful record, a plain-language briefing for the approver, and a fallback locator suggestion for fields (never buttons) that is verified like any other value. Without credentials every AI control stays hidden. Any suggestion still goes through validation, matching and human approval.

</details>

<details>
<summary><b>Troubleshooting</b></summary>
<br>

- **"Chromium could not be launched"**: run `python -m playwright install chromium` in the backend's environment. The error appears in the run's event log.
- **A run waits in QUEUED**: all workers are busy, it is scheduled for later, or another engine run holds the same portal sheet (runs on one sheet go one at a time).
- **Watching the browser**: turn off "Run the browser headless" in Settings. Chromium then opens visibly and slows down to a readable speed.
- **The extension says "No approved batches"**: approve a batch in the web app first. The extension cannot fill marks nobody approved.
- **Starting fresh**: stop the servers and delete `backend/marks.db` and `mock-portal/portal.db`. Both are recreated and seeded on the next start.

More in [docs/USER_MANUAL.md](docs/USER_MANUAL.md#13-troubleshooting).

</details>

<br>

<div align="center">

<sub>Built by <a href="https://github.com/Geeky-Chandan"><b>Geeky-Chandan</b></a> for Smart India Hackathon 2026</sub>

<sub><a href="#readme-top">Back to top</a></sub>

</div>
