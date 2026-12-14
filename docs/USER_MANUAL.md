# User Manual

**AI-Assisted Automated Internal Examination Marks Entry & Verification System**
Version 1.1 · Smart India Hackathon 2026

---

## Contents

1. [What the system does](#1-what-the-system-does)
2. [Before you start](#2-before-you-start)
3. [Installation](#3-installation)
4. [Starting and stopping the system](#4-starting-and-stopping-the-system)
5. [Accounts](#5-accounts)
6. [The demo dataset](#6-the-demo-dataset)
7. [Screen-by-screen guide](#7-screen-by-screen-guide)
8. [The Chrome extension](#8-the-chrome-extension)
9. [Recovery: resume and retry](#9-recovery-resume-and-retry)
10. [Reports](#10-reports)
11. [Settings reference](#11-settings-reference)
12. [Running the tests](#12-running-the-tests)
13. [Troubleshooting](#13-troubleshooting)
14. [Validation rule reference](#14-validation-rule-reference)
15. [Rebranding for your college](#15-rebranding-for-your-college)
16. [Glossary](#16-glossary)

---

## 1. What the system does

Faculty keep internal assessment marks in an Excel sheet. Those marks have to be
retyped, one student at a time, into a university examination portal that has no
API. It takes about three hours per subject, and typing is where marks land on
the wrong student.

This system reads the sheet, finds every problem in it, matches each row to the
correct student, waits for a human to approve, and then enters the marks itself —
either through a server-side browser engine or through a Chrome extension running
in the faculty member's own browser.

**The rule that governs everything:** no mark reaches the portal that a person has
not explicitly approved.

### The pipeline

```
Upload  →  Validate  →  Match  →  Verify  →  Approve  →  Dry run  →  Live run  →  Report
                                              ▲
                                    a human must act here
```

---

## 2. Before you start

You need these installed:

| Software | Version | Check with |
|---|---|---|
| Python | 3.10 or newer | `python --version` |
| Node.js | 18 or newer | `node --version` |
| Google Chrome | any recent | only for the extension |

If either command says "not recognized", install it and **close and reopen your
terminal** afterwards so the PATH updates.

> **Python 3.13 or 3.14 users:** some packages have no prebuilt wheel for your
> version yet. Open `backend/requirements.txt` and `mock-portal/requirements.txt`
> and delete every `==version` so only the package names remain. See
> [Troubleshooting](#13-troubleshooting).

---

## 3. Installation

Open a terminal in the project folder.

### Windows

```
cd /d D:\sih-marks-entry

pip install -r backend\requirements.txt
pip install -r mock-portal\requirements.txt
python -m playwright install chromium

cd frontend
npm install
cd ..

python docs\sample-data\generate_samples.py
```

### macOS / Linux

```bash
cd ~/sih-marks-entry
./setup.sh
```

`playwright install chromium` downloads about 150 MB and `npm install` takes a
few minutes. Warnings during `npm install` are normal. **Do not run
`npm audit fix --force`** — it upgrades packages to breaking versions.

You only do this once.

---

## 4. Starting and stopping the system

Three services must run at the same time, each in its own terminal window. All
three must stay open.

### Terminal 1 — Mock examination portal (port 9000)

```
cd /d D:\sih-marks-entry\mock-portal
python -m uvicorn app:app --port 9000
```

Wait for: `Uvicorn running on http://127.0.0.1:9000`

### Terminal 2 — Backend API (port 8000)

```
cd /d D:\sih-marks-entry\backend
python -m uvicorn app.main:app --port 8000
```

Wait for: `Uvicorn running on http://127.0.0.1:8000`

The database is created and seeded on first start.

### Terminal 3 — Frontend (port 5173)

```
cd /d D:\sih-marks-entry\frontend
npm run dev
```

Wait for: `Local: http://localhost:5173/`

### Then open

| What | Address |
|---|---|
| The application | http://localhost:5173 |
| API documentation | http://localhost:8000/docs |
| Examination portal | http://localhost:9000 |

**To stop:** press `Ctrl+C` in each terminal.

**To start completely fresh:** stop everything, delete `backend/marks.db` and
`mock-portal/portal.db`, then start again. Both are recreated and reseeded.

On macOS/Linux, `./start-all.sh` launches all three at once.

---

## 5. Accounts

### Application

| Role | Email | Password |
|---|---|---|
| Faculty | `faculty@demo.edu` | `faculty123` |
| Head of Department | `hod@demo.edu` | `hod123` |
| Exam cell admin | `admin@demo.edu` | `admin123` |

The login screen has a one-click button for each, so nobody has to type a
password during a presentation.

### Examination portal

| User ID | Password |
|---|---|
| `examcell` | `portal123` |

---

## 6. The demo dataset

### Seeded institutional data

| Item | Value |
|---|---|
| Students | 60 (`00113302722` – `06013302722`), sections A/B/C |
| Courses | CIC-301, CIC-303, CIC-305, CIC-307, CIC-309 |
| Examinations | 6, with maximum marks of 20, 20, 20, 30, 50 and 25 |
| Faculty accounts | 3 |

The differing maximum marks are deliberate: they prove the range rule comes from
the selected examination, not from a constant in the code.

### The ten sample files

All in `docs/sample-data/`. Regenerate any time with
`python docs/sample-data/generate_samples.py` — they are deterministic, so the
numbers below will always match what you see on screen.

| File | Upload against | What it proves | Result |
|---|---|---|---|
| `01_clean_60_students.xlsx` | CIC-301 IA1 | Happy path baseline | 60 rows, **0 errors, 60 ready** |
| `02_messy_showcase.xlsx` | CIC-301 IA1 | Every defect type — **use this one for the demo** | 62 rows, **5 errors, 7 warnings, 3 anomalies, 5 review** |
| `03_alternate_headers.csv` | CIC-301 IA1 | Header auto-detection (`S.No`, `En. No`, `IA-1 Score`) | 60 rows, **0 errors** |
| `04_title_banner_shuffled_columns.xlsx` | CIC-303 IA1 | 5 rows of letterhead, columns out of order | 60 rows, **0 errors** |
| `05_absentees_mixed_notation.xlsx` | CIC-305 IA1 | 9 ways of writing "absent" | 60 rows, **12 absent, 48 ready** |
| `06_statistical_anomalies.xlsx` | CIC-309 IA1 | Format-valid but statistically suspicious | 60 rows, **55 anomaly flags, 0 errors** |
| `07_name_spelling_variants.xlsx` | CIC-307 IA1 | 20 spelling variants, zero false flags | 60 rows, **60 ready** |
| `08_partial_class_38_of_60.xlsx` | CIC-301 IA2 | Roster coverage warning | 38 rows, **22 students missing** |
| `09_wrong_course_students.xlsx` | CIC-303 IA1 | Off-roster records held back | 32 rows, **12 review** |
| `10_fifty_mark_paper.xlsx` | CIC-307 IA1 | Range rule follows the exam; half marks accepted | 60 rows, **1 error** (55 on a 50-mark paper) |

### What is planted in `02_messy_showcase.xlsx`

Twenty deliberate defects. Quote these row numbers directly.

| Row | In the file | What the system does |
|---|---|---|
| 5 | `OO113302722` / "Akash Sharma" | Folds `O`→`0`, `Z`→`2`; resolves to `00113302722`. Name agrees 100% after treating *Akash* and *Aakash* as one name |
| 7 | `003I3302722` | Folds `I`→`1`; resolves to `00313302722` |
| 8 | 24 marks, max 20 | `MARKS_ABOVE_MAX` — blocked |
| 10 | −5 marks | `MARKS_NEGATIVE` — blocked |
| 12 | blank marks | `MARKS_MISSING` — blocked |
| 14 | "fifteen" | `MARKS_FORMAT` — blocked |
| 16 | `AB` | Recorded as absent, carried through |
| 18 | "I. Ghosh" | Initial expanded to Ishita Ghosh, 90% |
| 20 | no enrollment number | `ENROLLMENT_MISSING` warning; matched by name (`NAME_EXACT`) to Paras Bhatia and ready |
| **22** | `01813302722` / **"Tanvi Bhardwaj"** | **Roll number is perfect, student is not.** Name agreement 54% → held for review |
| 24 | 16.25 | `MARKS_PRECISION` warning, allowed |
| 26 | 2 out of 20 | `ANOMALY_OUTLIER` — 3.8σ below the class mean |
| 29 | ` 025-13302722 ` / "Mohd Arif Khan" | Whitespace, lowercase and hyphen normalised; *Mohd* = *Mohammed* |
| 33 | "Deshmukh Anjali" | Surname-first order handled |
| 35 | "Absent" spelled out | Recorded as absent |
| 38 | "18 marks" | Trailing text stripped, parsed as 18 |
| **65** | duplicate of `00313302722` | **Rows 7 and 65 both resolve to the same student.** Both flagged `MATCH_DUPLICATE_STUDENT` |
| 66 | `MEC09902722` / Suresh Patil | Not on this course roster — never auto-matched |

The four cases in bold are the ones that win the argument. Rows 22 and 65 are
errors that a human reviewer would almost certainly sign off on.

---

## 7. Screen-by-screen guide

### 7.1 Landing page — `http://localhost:5173`

The pitch page. Click **Faculty sign in**.

### 7.2 Login

Click any demo account row to fill the fields, then **Sign in**.

### 7.3 Dashboard

Four counters across the top, a **Upload marks** action, and the history of every
batch you have processed. Each row has **Resume** (or **Report** once complete)
and a delete button for drafts.

Search by filename, course or faculty; filter by status.

### 7.4 Upload marks — step 1

1. Drag the file onto the drop zone, or click **Browse files**.
2. The file is parsed **in your browser** so the preview appears instantly.
3. Check the **Column mapping** panel. Green "Detected automatically" means the
   system found the column itself. Change any dropdown that is wrong.
4. Pick the **Course and assessment** on the right.
5. Optionally add a note for the audit trail.
6. Click **Upload and validate**.

The original file is stored on the server with a SHA-256 hash and re-parsed
there. The browser copy is only for the preview — the server never trusts it.

**Names only, or enrollment numbers only.** A sheet needs a marks column plus
an enrollment number column, a student name column, or both. If one of the two
is missing, leave its dropdown empty. The banner only asks for what is really
needed ("marks" or "enrollment or name"). How such rows are matched is described
under [Name-only and enrollment-only sheets](#name-only-and-enrollment-only-sheets)
below.

#### Paper mark sheet: photo, scan or PDF

If the marks are only on paper, you do not need to type them into Excel first.
At the top of the upload page, under **What are you uploading?**, choose **Paper
sheet** ("Photo, scan or PDF — read on this server, offline"). The sheet is read
by a free OCR engine that runs on the server itself. No AI service or API key
is involved, and the picture never leaves the server.

1. **Add the pages.** Drop the files on the drop zone or click **Choose files**.
   It accepts JPG, PNG, WEBP, BMP, TIFF or PDF, up to 10 files of up to 20 MB
   each and 10 pages in total. Each file shows a thumbnail (or a PDF icon with
   its page count) and its size.
2. **Put them in page order.** A class list photographed in two or three parts
   is one sheet: add every photo, then use the up/down arrows under
   **Files in reading order** so page 1 comes first. All files become **one
   batch**. If two photos overlap (the last rows of page 1 appear again at the
   top of page 2), the repeated rows are read once and a note says so.
3. Pick the **Course and assessment**, add a note if you like, and click
   **Read the sheet**. A timer shows how long the reading has taken against the
   usual time. Allow from about 6 seconds to half a minute per page on a laptop,
   depending on the page and how busy the server is. The page waits up to 5 minutes.
4. You land on **Validation** with a summary such as *"Read 25 rows from 2 pages;
   3 need checking against the paper."*, the sheet's title as read, and any notes
   from the reader.

**Photographing tips** (the same tips appear on the page):

- Lay the sheet **flat, in good light**, with no shadow or fold across the marks.
- Keep the **whole table in the frame**, header row included (S.No /
  Enrollment No. / Name / Marks). The header tells the reader which column is
  which.
- Hold the phone roughly square to the page. A tilted or sideways photo is
  straightened automatically, and so is a phone photo stored sideways, but a
  strongly angled shot loses detail.
- **One photo per page.** For a long list, take several photos that overlap by a
  row or two rather than one tiny photo.
- A scanner PDF works best. Screenshots and forwarded messaging-app photos also
  work, because small pictures are enlarged before reading.

**What the reader never does: guess.** A value is marked *clear* only when the
text is unambiguous and the engine is confident. Anything else is flagged
*uncertain* (a plausible value was read) or *illegible* (nothing trustworthy;
the marks cell is left empty so no number is ever invented). Struck-out
corrections (`23` crossed out, `28` written beside it) are read as the
correction but flagged. `AB` is read as absent. A mark above the maximum is
reported as written, so validation can stop it.

##### Reviewing flagged rows with the handwriting shown

Every row read from paper keeps a picture of that line of the sheet.

- On **Validation**, the **Uncertain reading (N)** filter lists the rows the
  reader was unsure of. Their issue reads `READING_UNCERTAIN`, with the raw
  reading in the message.
- Uncertain rows open with their picture **already showing**. Other rows have a
  **Sheet** button to show it. Click the picture to enlarge it; **Esc** closes
  only the enlarged picture.
- **Fix** opens the record. The picture of the row (**On the sheet · page N**,
  with the reading confidence) sits above the values as read: **Enrollment as
  read**, **Name as read**, **Marks as read**. Compare them, correct anything
  wrong, and **Save changes**. Use **Skip this record** if the line cannot be
  read even by you.
- Uncertain rows are **always held for review** in Matching, and **Accept all
  above 92%** leaves them out on purpose: someone has to look at each one.

##### Name-only and enrollment-only sheets

Teachers often write only names, or only enrollment numbers. Both are accepted,
from a spreadsheet or from paper:

- **Enrollment numbers only:** each row is matched by its number, exactly as
  before. A missing name gives a `NAME_MISSING` warning only.
- **Names only:** each row is matched by name. A missing enrollment number is a
  warning (`ENROLLMENT_MISSING`), not an error. The method column then says
  **Name (exact)** for a row accepted automatically.
- A name is accepted **without a person only when it is exactly one roster
  student's name** and nothing else is in doubt. "Exactly" ignores case,
  spacing, dots, hyphens, word order and titles, and reads *Kr*/*Kr.* as
  *Kumar*/*Kumari* and *Md*/*Mohd* as *Mohammad*. It also requires that no other
  student has that name or a longer name containing it, that no other row
  already took the student, and that the row was read clearly.
- **Everything else is held for review** with suggestions. That covers initials
  ("R. Khanna" suggests Rishabh Khanna), part of a name ("Vaibhav" when Vaibhav
  Singh is also enrolled), misspellings, unknown names, and a name that fits two
  students ("Harshit R." lists both Harshit Rana and Harshit Rawat with no
  single suggestion). A name-only guess never shows more than 90%, so **Accept
  all above 92%** never sweeps it up.
- Where no single student is suggested, the row has **no Accept button**: open
  **Review** and pick the student yourself, or skip the record.
- A row with neither a name nor an enrollment number is an error
  (`IDENTITY_MISSING`). Two rows with the same name and no number give
  `DUPLICATE_NAME`. If two rows end up on the same student, both are held and
  approval stays blocked until one is skipped.

### 7.5 Validation results — step 2

Four counters: total, errors, warnings, anomaly flags.

Filter chips: **All / Errors / Warnings / Anomalies / Clean**. Search box on the
right.

- **Fix** on any row opens the record. Correct the value and **Save changes**;
  the counters update immediately.
- If a record cannot be repaired (no enrollment number and no name, duplicate),
  open it and use **Skip this record**. It stays in the audit trail but is excluded from
  submission.
- **Download validation report** produces a CSV of every issue.
- **Continue to matching** is disabled while any error remains. That is
  deliberate.

### 7.6 Matching results — step 3

Four counters: auto-matched, review required, unmatched, skipped.

Three sections:

- **Needs review** — a plausible student was found but confidence is not high
  enough to decide alone.
- **Unmatched** — nothing on the roster resembles the record.
- **Auto-matched** — collapsed by default; click **Show** to expand.

For each row: **Review** opens the full record, **Accept** takes the suggestion,
**Skip** excludes it. **Accept all above 92%** handles the confident ones in one
click.

Inside a record you get the **Recommendation panel**:

- the headline — which student and why
- confidence bars for the match and for the name
- **Why this was suggested** — the signals in plain language
- **Why it is not automatic** — the cautions
- **Other students considered** — alternatives, each assignable
- a locked note stating that this is advice, not an action

Below it, **All candidates** and a roster dropdown for manual assignment.

**Continue to verification** unlocks when nothing is left in review or unmatched.

### 7.7 Verification dashboard — step 4

Five counters: ready, absent, review, invalid, skipped.

- **Before you approve** lists anything blocking.
- **On the roster but not in the file** — a warning, not a blocker.
- **Final mark sheet** — the exact values that will be typed, with four filters:
  free-text search, enrollment number, status, and match confidence
  (exact only / fuzzy / faculty decision / below 95% / name agreement below 80%).
- **File integrity** — filename, SHA-256, who uploaded it, when.

Click **Approve batch**, type `APPROVE`, confirm.

Approval is irreversible. It locks every record against editing and unlocks the
automation. Your name and the timestamp go into the audit log.

### 7.8 Automation run — step 5

Start with **Start dry run**. **Queue options** (optional) set a priority
(Normal, High, Urgent) and a start time. With the defaults, the run starts as
soon as a worker is free.

The run is queued; a free worker picks it up within about a second. Runs for
the same portal sheet go one at a time. Everything updates live; there is
nothing to refresh.

The banner is unmissable: amber for dry run, green for live.

- **Progress** — status, entered / failed / skipped counts, the portal
  reference, and a bar.
- **Telemetry chips** — retries, locator heals, re-logins, pages, time per
  record (average and p95), duration. A heal means the portal had changed and
  a fallback locator still found the element. A re-login means the portal
  session expired and the engine signed in again.
- **Step timeline** — every timed step on one scale. **Slowest first** shows
  where the time went; a re-login appears nested under the step it
  interrupted.
- **Event log** — every action in order, filterable by outcome. Click **View** on
  any row to see the screenshot taken at that moment.
- **Portal screenshot** — the evidence panel.
- **Trace and video** — download the Playwright trace (open it with
  `npx playwright show-trace <file>` or at trace.playwright.dev) and the video,
  if recorded. Only exam-cell admins, heads of department and the person who
  started the run can download them.

![Run page of a dry run](images/run-page-dry-run.png)

A dry run signs in, types every mark and reads it back, saves page by page,
reaches the portal's confirmation page and **deliberately does not click Final
Submit**. Nothing is committed; the values stay on the portal as drafts.

When the dry run passes cleanly, **Run live submission** unlocks. The live run
finds the values already on the portal and only verifies them. It checks the
confirmation page and clicks Final Submit once. The portal returns an
acknowledgement reference, which is stored against the batch. Then the
**Reconciliation** card shows the portal's own records page compared with the
approved sheet: checked, matched, mismatched, missing. **Re-check portal**
reads it again later.

![Live run with reconciliation](images/run-page-live-reconciliation.png)

**When the portal misbehaves**, the engine handles it on its own:
- a server error or timeout is retried with a growing, randomised pause;
- an expired session is signed in again, and the values that were not yet
  saved are typed again;
- after 5 failures in a row the run stops cleanly, and can be resumed
  (section 9).

### 7.9 Audit logs

Every action ever taken. Filter by search text, action, entity, actor, and date
range. Click any entry to expand the before/after JSON. **Export CSV** applies
your current filters.

### 7.10 Settings

See [section 11](#11-settings-reference).

### 7.11 Report

The printable record: institution header, course, source file and hash, who
uploaded and who approved, portal reference, per-record outcome, every
automation run, and a chronological audit summary.

**Print or save as PDF** uses your browser's print dialog.

### 7.12 Automation console

**Automation** in the sidebar. It has:
- the worker pool (how many runs are busy, and how many are waiting);
- totals across all runs: runs, rows filled, success rate, locator heals,
  retries, re-logins, queued;
- runs by status;
- the **Run fleet**: every engine and extension run, newest first, filterable
  by status and channel. Click a run to open its run page.

![Automation console](images/automation-console.png)

### 7.13 Portal profiles

**Portal profiles** in the sidebar. A portal profile tells the engine and the
extension where each field and button is on the portal. Each element has an
ordered list of locator candidates, and the first that matches wins. The
**Heals** column counts how often a fallback was needed. A high count means
the first candidate has gone stale.

- **Test on portal** (admin) signs in, opens the first sheet and reports which
  candidate matched each element. It types nothing.
- **Duplicate** makes an editable copy; **Export** downloads the JSON.
  **Import** loads a profile file.
- **Activate** (admin) makes a profile the one every new run uses. Exactly one
  is active. A head of department can create and edit inactive profiles; a
  head of department's edit to the active profile is saved as an inactive
  copy, and an admin's asks for confirmation first.
- Profiles recorded with the extension's **Teach mode** arrive here inactive,
  for an admin to test and activate.

![Portal profiles](images/portal-profiles.png)

---

## 8. The Chrome extension

An alternative to the server-side engine. It runs inside the faculty member's
own browser session, so no portal credentials ever sit on the server.

### Install

1. Open `chrome://extensions`
2. Turn on **Developer mode** (top right)
3. Click **Load unpacked**
4. Select the `extension` folder

### Use

1. Sign in to the portal at `http://localhost:9000` and open the mark sheet.
2. Click the extension icon, or open its **side panel** (the full view with
   the event log and Teach mode).
3. Sign in with the same faculty account (there is a demo button).
4. **Portal tab** confirms which sheet is open, how many students the page
   lists, and which page of how many.
5. Pick an approved batch. Only approved batches appear.
6. Click **Fill this portal page**.
7. Watch the fields fill (green = typed and read back) and the overlay count
   up. On a sheet with several pages, the extension saves each page with
   **Save & Next** and carries on, until every student is filled. The side
   panel shows the page, time per record, locator heals, retries and
   re-logins.
8. **You** click **Save & Preview**, review, then **Final Submit**.
9. Click **Read from page** to pull in the acknowledgement reference.
10. Click **Record this run as complete**.

![Extension side panel during a fill](images/extension-side-panel-fill.png)

**If the portal session expires** mid-fill, the run pauses and Chrome shows a
notification. Sign in to the portal again; the extension takes the tab back
to the sheet and carries on by itself (auto-resume, on by default in
Options). **Pause** and **Cancel run** are always available.

**If the network drops**, nothing is lost. Every update is queued inside the
browser and sent when the backend is reachable again. The **Event outbox**
card shows what is waiting, and **Send now** retries at once. A run cannot be
recorded as complete until every update has been delivered.

**Teach mode** (side panel) records a profile for a new portal. Press **Start
recording** on the portal's mark sheet, then click the elements the overlay
asks for: a marks box, Save & Next, Save & Preview, and the signed-in user.
Save & Next can be skipped on a single-page sheet. While recording, clicks do
nothing on the portal. Name the profile and press **Upload for admin review**.
It arrives inactive on the Portal profiles page for an admin to test and
activate.

### What it will not do

- It will not fill a batch nobody has approved.
- It will not click Save & Preview or Final Submit. Its only click is Save &
  Next, and a guard refuses anything that looks like a submit button.
- It will not fill a sheet that does not match the batch.
- It will not start while another run (engine or extension) is using the same
  portal sheet. The message names the run that holds the sheet; wait for it to
  finish, or cancel it in the web app.
- The popup, the side panel's page scripts and the portal page never see your
  token; only the background service worker holds it.

Every field it fills is reported to the backend and lands in the same audit
tables as the server-side engine.

---

## 9. Recovery: resume and retry

If a run is cancelled or fails partway, open it and look for the **Recovery**
card.

**Resume from record N** creates a follow-up run covering only what is left. If
a run stopped after record 7 of 28, the resumed run has 21 records — it does not
start the batch again.

**Retry N failed records** re-runs only the records that failed, leaving
successful ones alone.

Before typing anything, the engine reads each field back. If the portal already
holds the correct value, the record is verified and skipped rather than retyped.
That means a resume is safe to run more than once.

The resume point only counts **saved** pages. Values typed on a page that was
never saved are lost if the browser dies, so a resume enters them again.

**If the backend stops in the middle of a run** (a crash, a restart, the
machine sleeping), the run is marked **INTERRUPTED** about a minute after its
last sign of life (at most about 90 seconds). An interrupted run is resumed
like any other. If Final Submit had already been clicked, its records are
marked submitted but unconfirmed. Use **Re-check portal** to confirm them
against the portal's records page.

Extension runs cannot be resumed by the server engine — doing so would submit
without a person present. Re-open the extension instead.

---

## 10. Reports

| Report | Where | Contains |
|---|---|---|
| **Validation report** (CSV) | Validation page or Report page | One row per issue: sheet row, enrollment, name, marks, match, severity, issue type, field, description; plus a summary block and the file hash |
| **Processing report** | Report page | Full record: provenance, approver, portal reference, per-record outcome, all runs, audit summary |
| **Audit export** (CSV) | Audit logs page | Every logged action with before/after state, honouring your current filters |

---

## 11. Settings reference

| Setting | Default | What it does |
|---|---|---|
| Accept automatically at or above | 92 | Records scoring this or higher are bound to a student without asking |
| Send for review at or above | 72 | Below this, a record is treated as unmatched rather than suggested |
| Flag a name mismatch below | 62 | Even on an exact roll-number match, a lower name similarity is held for review. **This is the setting that catches marks landing on the wrong student** |
| Require a clean dry run before the live run | On | Strongly recommended. Turning it off is itself audited |
| Maximum rows per batch | 500 | Upload size guard |
| Portal URL / User ID / Password | localhost:9000 | Where the automation points |
| Run the browser headless | On | **Turn this OFF during a live demo** so the audience can watch Chromium type |
| Institution name / Department | — | Printed on the report header |

**Automation engine** card (exam cell admins):

| Setting | Default | What it does |
|---|---|---|
| Concurrent runs | 2 (1-8) | Size of the worker pool. Each worker drives its own Chromium |
| Attempts per action | 3 (1-10) | Tries for one step, including the first. Getting back to the sheet after an error has its own budget (at least 3 tries) and does not use these up |
| Backoff base | 400 ms (0-30000) | The pause before retry *n* is random, up to base × 2^(n-1), at most 8 s |
| Circuit breaker | 5 failures (1-1000) | Consecutive record failures that stop the run cleanly instead of failing every record |
| Action timeout | 15000 ms (1000-120000) | How long one click, fill or page load may take |
| Typing delay | 0 ms per key (0-500) | 0 sets each value at once; a few ms types like a person |
| Keep recordings for | newest 30 runs | Older runs lose their trace and video; screenshots and history stay |
| Record a Playwright trace | On | Every action with DOM snapshots and network, for replay. A trace makes a 126-record dry run slower and larger (benchmark: 35.1 s instead of 15.55 s, about 48 MB) |
| Record video | Off | A `.webm` of the browser per run |
| Read back after a live submit | On | Compares the portal's records page with the approved sheet |
| Ask the AI when every locator fails | On | Optional; does nothing unless AI credentials are configured, which the system does not need |

![Automation engine settings](images/settings-automation.png)

Every change is written to the audit log.

---

## 12. Running the tests

With the portal and backend running against a **fresh** database, in order:

```bash
python backend/test_end_to_end.py             # 54 checks
python backend/test_recovery_and_reports.py   # 29 checks
python backend/test_extension_api.py          # 17 checks
python backend/test_rules_and_reports.py      # 20 checks
python extension/test_extension_e2e.py        # 11 checks, opens a real Chrome
python backend/test_automation_api.py         # 143 checks: profiles, queue, stream, reconciliation
python extension/test_extension_v2.py         # 27 checks: pages, dynamic ids, session expiry, outbox
```

These need nothing running (each uses a throwaway database):

```bash
python backend/test_engine_unit.py            # 318 checks: the automation engine
python backend/test_api_guards.py             # 149 checks
python backend/test_name_or_enrollment.py     # 158 checks: names-only / enrollment-only sheets
python backend/test_ocr_engine.py             # 275 checks: the offline OCR engine on the paper samples
python backend/test_paper_scan.py             # 168 checks: the paper-sheet upload API with real OCR
python mock-portal/test_mock_portal.py        # 89 checks
python extension/test_extension_units.py      # 185 checks
```

To score the paper-sheet reader against a running backend:

```bash
python docs/sample-data/paper/check_scan.py --base http://127.0.0.1:8000
```

It uploads the 7 sample sheets in `docs/sample-data/paper/` and must end with
`RESULT: no wrong matches and nothing unsafe let through`.

Every line should read `PASS`. The same suites run in CI
(`.github/workflows/ci.yml`); the README lists all of them.

Showing these scroll past is more convincing to an evaluator than any slide.

> If you re-run without wiping `mock-portal/portal.db`, expect fewer screenshots
> on the dry run. Records already carrying the right value are verified and
> skipped rather than retyped — that is the resume mechanism working correctly.

---

## 13. Troubleshooting

**`error: metadata-generation-failed` / `rapidfuzz` fails to build**
You are on Python 3.13+ and there is no prebuilt wheel for the pinned version.
Open `backend/requirements.txt`, delete everything, and paste:

```
fastapi
uvicorn[standard]
sqlalchemy
pydantic
python-multipart
openpyxl
rapidfuzz
playwright
jinja2
httpx
rapidocr
onnxruntime
opencv-python-headless
PyMuPDF
Pillow
numpy
```

Do the same for `mock-portal/requirements.txt`:

```
fastapi
uvicorn[standard]
jinja2
python-multipart
itsdangerous
```

Save, then install again. Verify with `type backend\requirements.txt` — there
should be no `==` anywhere.

**`localhost refused to connect`**
A service is not running. Check all three terminals show their "running" line.
`.sh` scripts do not work on Windows; start each service manually.

**`'python' is not recognized`**
Python is not on PATH. Try `py` instead, or reinstall with **Add Python to
PATH** ticked, then reopen the terminal.

**`ModuleNotFoundError: No module named 'app'`**
You are in the wrong folder. Terminal 2 must be inside `backend`.

**`Address already in use`**
An old process is holding the port. Close all terminals, or restart the machine.

**"Chromium could not be launched"**
Run `python -m playwright install chromium`.

**The automation fills nothing**
Check the portal URL in Settings and that the portal is running on port 9000.
**Portal profiles → Test on portal** shows which element, if any, can no
longer be found.

**A run stays QUEUED**
Every worker is busy, the run was scheduled for later, or another engine run
is using the same portal sheet (runs on one sheet go one at a time). The
Automation console shows the worker pool and the queue.

**A run is INTERRUPTED**
The backend stopped while the run was going. Open the run and press **Resume
from record N** (section 9).

**A run FAILED with "the portal could not be brought back to the sheet"**
The portal kept failing while the engine was recovering from an error. Wait
until the portal responds again, then **Resume**; nothing already saved is
typed again.

**"Only an exam-cell admin, a head of department or the person who started
run #N can download its trace and video"**
Traces show every portal page with marks and names, so they are restricted.
Ask one of those people.

**Extension says "No approved batches"**
Approve a batch in the web app first. This is deliberate.

**Extension says "Not a portal page"**
The mark sheet must be open in a tab on `localhost:9000`.

**Extension refuses to start because another run is using the sheet**
Two batches of one exam share a portal sheet, and only one run may work on a
sheet at a time. Wait for the named run to finish, or cancel it in the web
app.

**Extension offers "Close run #N" for a run started in the web app**
That run belongs to the server engine; the extension cannot close it (the
backend refuses). Cancel it from its run page in the web app instead.

**Paper sheet: "Paper sheets cannot be read right now" (HTTP 503)**
The OCR packages are missing on the server. Run
`pip install -r backend/requirements.txt` and restart the backend. The models
(about 32 MB) come inside the `rapidocr` package, so nothing is downloaded at
run time.

**Paper sheet: "The reader is busy with other sheets" (HTTP 429)**
Sheets are read one at a time (Settings key `ocr_max_concurrent`, 1–4). At most
8 uploads wait in line, each for up to 150 s. Try again in a minute.

**Paper sheet: "No mark table could be found"**
The header row or the table edges are out of the frame, or the photo is blurred
or dark. Retake it flat, in good light, with the header row visible.

**Paper sheet: reading is slower than the estimate**
The first sheet after a restart also loads the models, and a busy CPU slows OCR
a lot. The upload page keeps waiting (up to 5 minutes) and says so.

**Old database, new columns**
`app/migrations.py` adds missing columns on startup, so an older `marks.db`
keeps working. To start clean, delete both `.db` files.

---

## 14. Validation rule reference

### Blocking errors — the batch cannot be approved

| Code | Meaning |
|---|---|
| `IDENTITY_MISSING` | Neither an enrollment number nor a name on the row |
| `ENROLLMENT_FORMAT` | Not a valid enrollment format after normalisation |
| `DUPLICATE_ROW` | Same enrollment number appears twice in the file |
| `MARKS_MISSING` | Marks cell is blank and the student is not marked absent |
| `MARKS_FORMAT` | Marks are not a number |
| `MARKS_NEGATIVE` | Marks below zero |
| `MARKS_ABOVE_MAX` | Marks above the examination's maximum |
| `MATCH_NOT_FOUND` | No roster student resembles the record |

### Warnings — allowed, but surfaced

| Code | Meaning |
|---|---|
| `ENROLLMENT_MISSING` | Enrollment number blank next to a name; the row is matched by name (only reported when the sheet has an enrollment column) |
| `NAME_MISSING` | Name blank; matching relies on the enrollment number alone |
| `DUPLICATE_NAME` | Two rows without an enrollment number carry the same name |
| `READING_UNCERTAIN` | Read from a paper sheet with low certainty; always held for review (stored as `AI_UNCERTAIN` for older batches' sake) |
| `NAME_TOO_SHORT` | Name too short to verify |
| `MARKS_PRECISION` | Unusual fraction (not a whole or half number) |
| `MATCH_FUZZY` | Matched at less than an exact enrollment match |
| `MATCH_NAME_MISMATCH` | Enrollment matches but the name does not |
| `MATCH_AMBIGUOUS` | More than one student could be meant |
| `MATCH_DUPLICATE_STUDENT` | Two or more rows resolve to the same student |
| `MATCH_NAME_UNCONFIRMED` | Name-only row: a likely student (initials, part of a name, a misspelling), to confirm |
| `MATCH_NAME_AMBIGUOUS` | Name-only row: the name fits more than one student |
| `MATCH_NAME_UNKNOWN` | Name-only row: nobody on the roster has a name like it |
| `ANOMALY_OUTLIER` | 2.6+ standard deviations from the class mean |
| `ANOMALY_UNIFORM` | 85%+ of the class carries the identical mark |
| `ANOMALY_FULL_MARKS` | 40%+ of the class scored full marks |

### Matching tiers

1. **Exact** — enrollment matches after normalisation. For a row with no
   enrollment number: **Name (exact)** (`NAME_EXACT`), the name is exactly one
   roster student's name and nothing else is in doubt (see
   [Name-only and enrollment-only sheets](#name-only-and-enrollment-only-sheets))
2. **Confusable characters** — `O`/`0`, `I`/`1`, `L`/`1`, `S`/`5`, `B`/`8`, `Z`/`2`
3. **Near enrollment** — small edit distance
4. **Name similarity** — length-weighted token matching, tolerant of word order,
   initials, and Indian transliteration variants (*Aakash*/*Akash*,
   *Mohammed*/*Mohd*, *Kumar*/*Kr*, *Lakshmi*/*Laxmi*)
5. **Manual** — a person decides

---

## 15. Rebranding for your college

Everything about the institution lives in one file at the project root:
**`branding.json`**. It drives the backend, the mock portal, the web app and
the sample-data generator.

```json
{
  "institution": { "name": "...", "short_name": "...", "department": "..." },
  "enrollment":  { "format": "{index:03d}13302722" },
  "faculty":     [ { "name": "...", "email": "...", "password": "..." } ],
  "courses":     [ { "code": "CIC-301", "name": "...", "semester": 5 } ],
  "exams":       [ { "course": "CIC-301", "exam_type": "...", "max_marks": 20 } ],
  "students":    [ "Name One", "Name Two" ]
}
```

After editing: delete `backend/marks.db` and `mock-portal/portal.db`, run
`python docs/sample-data/generate_samples.py`, and restart the services.

For the logo, replace `frontend/public/logo.png` and
`mock-portal/static/logo.png`.

Full details, including every field and what it appears on, are in
`docs/CUSTOMISATION.md`.

---

## 16. Glossary

| Term | Meaning |
|---|---|
| **Batch** | One uploaded file, from upload through to submission |
| **Record / row** | One student's line in that file |
| **Roster** | The students officially enrolled in a course |
| **Dry run** | A full rehearsal that fills every field but never submits |
| **Live run** | The same sequence, submitted |
| **Checkpoint** | How far a run got, so a resume can continue from there |
| **Confidence** | 0–100 score for how sure the match is |
| **Name agreement** | Separate 0–100 score comparing the two names |
| **Anomaly** | A value that is valid in format but statistically suspicious |
| **Audit log** | Immutable record of every action, with before/after state |
| **Portal reference** | The acknowledgement number the portal returns on submission |
