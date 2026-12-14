# Resume notes: automation engine and Chrome extension

How to talk about this project in a CV, a short pitch, an interview and a live
demo. Plain English, and only real numbers.

**Where the numbers come from.** Every figure below comes from
[BENCHMARKS.md](BENCHMARKS.md) (one full benchmark run, "run 3") or from the
test suites' own PASS counts. Do not quote any other number, and do not round
them into bigger claims.

**One honest caveat to keep in mind.** The benchmark was measured before three
recovery fixes (a separate recovery budget, no second save of an accepted
page, every re-login counted). The fixes are covered by unit tests, but the
benchmark has not been re-run. So you can say "I found the cause and fixed
it", but there is no "after" figure to quote yet.

---

## 1. Numbers you can quote

| Claim | Number | Source |
|---|---|---|
| Wrong values found by an independent checker | **0 of 11,592** | BENCHMARKS.md section 1 |
| Faults the engine went through in that benchmark | 101 injected HTTP 503s, 65 expired sessions, 94 engine runs | section 1 |
| Locator heals (element ids changed on every page load) | 1,104 heals of 8 locators | section 1 |
| Live runs read back from the portal after submit | 22 runs, 2,772 of 2,772 records matched, 0 mismatched | section 1 |
| One class of 126 students, no faults | dry run 15.55 s median (494.8 rows/min); live run 5.88 s | section 1 |
| Hostile portal (dynamic ids, CSRF, 25-row pages, 5% 503s) | all 3 reps completed; dry 21.22 s, live 9.46 s | section 1 |
| Worker pool, 4 batches (504 rows) | 63.23 s with 1 worker, 29.19 s with 4 (2.17x) | section 7.7 |
| Crash recovery (backend process killed mid-run) | marked INTERRUPTED about 62 s after the kill; Resume: 0 wrong, 0 missing | section 7.8 |
| Queue wait (single-batch runs) | median 19 ms, max 219 ms | section 4.5 |
| Failures in the hardest added scenarios | 5 of 27 single-batch dry runs (0 of the brief's 14) | section 7.6 |
| Paper sheets read by offline OCR (7 sample sheets, 8 pages, 163 rows) | every row read; every written enrollment number exact; 0 marks on a wrong student; 12 rows held for a person's check (6 of them with no student bound) instead of being passed through | `docs/sample-data/paper/check_scan.py`, `backend/app/services/ocr/README.md` |
| Automated checks | **1,872** PASS checks in total; 318 of them are engine unit checks | test suites (README, "Tests and CI") |
| CI | 5-job GitHub Actions workflow: backend unit, paper sheets, frontend, extension, integration | `.github/workflows/ci.yml` |

The 1,872 total is the sum of every suite's count from the last full pass:
- engine unit 318, API guards 149, mock portal 89;
- names-or-enrollment 158, OCR engine 275, paper scan API 168;
- frontend unit 101, web UI 120;
- extension units 185, extension e2e 11, extension v2 27;
- end to end 54, recovery and reports 29, extension API 17, rules and reports 20, automation API 143;
- crash recovery 1 + 7.

**Do not claim:**
- that it ran on a real university portal (only the bundled mock portal);
- any benchmark figure for the engine after the recovery fixes (not measured);
- linear scaling (4 workers gave 2.17x, not 4x);
- anything about AI healing performance (AI was off in the benchmark, and the
  project does not need it).

---

## 2. CV bullets

Pick one or two. Each one stands on its own.

### One-liners

1. Built a **Playwright automation engine and a Chrome MV3 extension** that
   enter exam marks into a legacy portal with no API. In a chaos benchmark (101
   injected HTTP 503s, 65 expired sessions, element ids changing on every page
   load), an independent checker found **0 wrong values out of 11,592**.
2. Designed a **database-backed job queue** for browser automation, with
   atomic claims, priorities, scheduling, heartbeats and crash recovery.
   **4 workers cut a 504-row workload from 63.23 s to 29.19 s (2.17x)**, and
   runs killed mid-way resumed with 0 wrong and 0 missing marks.
3. Made browser automation **self-healing and fault-tolerant**: profile-driven
   locators with ordered fallbacks (**1,104 heals** across 94 benchmark runs),
   retries with exponential backoff and full jitter, a circuit breaker,
   automatic re-login, and read-back of every typed value.
4. Built an **offline-safe Chrome MV3 extension**. Its run state survives
   service-worker shutdowns and browser restarts, an **exactly-once event
   outbox** uses client event ids plus a unique database index, and a Teach mode
   learns a new portal's locators in one pass.
5. Wrote **1,872 automated checks** (318 engine unit checks against a
   fault-injecting fixture portal) and a **5-job GitHub Actions pipeline**
   covering the backend, paper-sheet OCR, web app and extension.
6. Added **offline paper-sheet reading** (free RapidOCR/PaddleOCR models on the
   CPU, no paid API) with roster matching by enrollment number or by name. On 7
   sample sheets (scans, a sideways phone photo, a PDF, two photos of one list),
   all **163 rows** were read with every written enrollment number exact,
   **0 marks landed on a wrong student**, and every doubtful row (initials, a
   name fitting two students, an illegible or out-of-range mark) was held for a
   person instead of guessed.

### STAR version (for a project section or a longer CV)

- **Situation:** Faculty retype internal assessment marks, one student at a
  time, into a university portal that has no API.
- **Task:** Automate the entry without ever entering a wrong mark, survive an
  unreliable portal, and keep a person in control of the final submit.
- **Action:**
  - Built a server-side Playwright engine with a database-backed job queue,
    self-healing locators, retry with backoff, a circuit breaker, automatic
    re-login, read-back verification and post-submit reconciliation.
  - Built a Chrome MV3 extension that uses the same portal profile.
  - Built a mock portal with a chaos mode and a benchmark with an independent
    correctness checker.
- **Result:**
  - 0 wrong values out of 11,592 checked, and 2,772 of 2,772 live records
    reconciled.
  - A class of 126 students entered and verified in 15.55 s (dry run median).
  - 5 runs failed in the hardest added scenarios. I traced them to recovery
    steps using up the retry budget and gave recovery its own budget, covered
    by unit tests.

### Short STAR (one bullet)

> Automated marks entry into a no-API university portal with a Playwright
> engine and a Chrome MV3 extension; under injected 503s, expiring sessions and
> changing element ids, 94 benchmark runs entered marks with 0 wrong values out
> of 11,592 and reconciled 2,772 of 2,772 submitted records.

---

## 3. 60-second pitch

> Teachers keep internal marks in Excel, and then someone retypes every mark,
> one student at a time, into the university's exam portal. That portal has no
> API, so the only way in is through a browser.
>
> I built two clients that drive it the way a person would. The first is a
> server-side engine on Playwright. Runs go into a job queue that lives in the
> database. Workers claim them atomically, send heartbeats, and a crashed run is
> detected and resumed from its last saved page. The engine finds every button
> and field through a portal profile with fallback locators, so when the portal
> changes its ids it heals instead of failing. It retries with backoff, signs
> in again when the session expires, reads back every value it types, and
> after the final submit it reads the portal's records page to prove what was
> stored.
>
> The second client is a Chrome extension that fills the sheet in the
> teacher's own browser, but leaves the final submit to the teacher.
>
> I tested both against a mock portal that injects errors, expires sessions and
> changes ids on every load. Across 94 benchmark runs, an independent checker
> found zero wrong marks out of 11,592.

---

## 4. Interview questions and answers

### Why Playwright?

- **The portal has no API.** It is server-rendered, with cookie sessions,
  CSRF tokens and form posts. Scripting it at the HTTP level means copying its
  forms and tokens by hand, and that breaks whenever the portal changes. A
  real browser does exactly what a person does, so it keeps working.
- **Playwright makes that reliable.** It waits for elements on its own. It
  finds elements by role, label and text, which is what makes fallbacks like
  `text=Save & Next` or `label=User ID` practical. It records a trace and a
  video for debugging.
- **It exposes network events.** I use the redirect chain of a form post to
  tell whether the portal accepted a save before the next page failed to load,
  so the page is never posted twice.
- **The trade-off:** I use the sync API in worker threads. The code is simple
  and linear, but all workers share one Python process, so 4 workers gave
  2.17x, not 4x.

### Why a database-backed queue instead of Celery?

- **Runs had to be rows anyway.** Each run is a row with status, scope,
  checkpoint and events, because the web app, the audit log and Resume all
  read it. Making the queue "the rows with status QUEUED" added no second
  source of truth and no broker to run.
- **Claims are safe.** A claim is one conditional `UPDATE ... WHERE
  status='QUEUED' AND worker_id=''` (it also checks that no other engine run is
  on the same portal sheet). Two dispatchers can never start the same run.
  Cancel uses the mirror-image update, so exactly one of "start" and "cancel"
  wins.
- **Heartbeats catch a dead browser.** Every 5 s the run stamps a heartbeat,
  and a sweep marks runs with a heartbeat older than 60 s as INTERRUPTED. A
  broker only knows a task was taken, not that the browser behind it is still
  alive.
- **It was fast enough.** The measured queue wait was a median of 19 ms and a
  maximum of 219 ms.
- **Trade-offs I would name:**
  - polling once a second;
  - a crash is detected 60 to 90 s after the last heartbeat;
  - tested only in one process on SQLite.

  At a larger scale I would move to PostgreSQL with `SKIP LOCKED`, or to a
  real broker.

### How does healing avoid clicking the wrong thing?

- **Fallbacks are written in advance.** Candidates are written or recorded
  ahead of time, in order. A fallback only wins if it actually matches, and
  every heal is logged and counted, so a stale first choice shows up on the
  profiles page.
- **Per-student fields are scoped.** They are templated with the enrollment
  number and must sit inside that student's row.
- **Nothing is trusted blindly.**
  - Every typed value is read back; a mismatch fails that record.
  - Every Save & Next must prove the page moved on (page indicator N+1).
  - The confirmation page must list only approved values before Final Submit.
- **Buttons are special.** Final Submit is never retried. The optional AI
  healer may never touch buttons, and its suggestion must match exactly one
  element inside the right row.
- **The extension can only press Save & Next.** It refuses anything that looks
  like, or posts the same request as, Save & Preview or Final Submit.
- **A systematic problem stops quickly.** If something is wrong across the
  board, the circuit breaker stops the run after 5 failures in a row instead
  of damaging the whole sheet.

### How do you get exactly-once events from an MV3 extension?

- **The problem.** Chrome can stop an MV3 service worker at any time, the
  network can fail, and retrying can send the same event twice.
- **Persist first.** Every event gets a `client_event_id` and is written to
  `chrome.storage.local` before any network call. For a student's final
  outcome, the id is fixed and stored on the row first, so even a crash
  between "decided" and "queued" re-queues the same id.
- **Send with retries.** The outbox sends batches of up to 50 and retries with
  exponential backoff and jitter (0.5 to 60 s). A `chrome.alarms` tick every
  30 s flushes it even after the worker was stopped.
- **Make the receiver idempotent.** The backend has a unique index on
  `(run_id, client_event_id)`, so a replayed event is ignored. At-least-once
  delivery plus an idempotent receiver gives exactly-once in effect.
- **Close safely.** The run cannot be closed while events are still
  undelivered. A 409 means the run was closed elsewhere, and other rejected
  events are kept and shown, never silently dropped.

### How did you test the chaos?

- **I built the chaos into the mock portal.** It can paginate, add latency,
  answer 503 on page loads and saves, expire a session after N requests,
  randomise every id and field name on each load, and require CSRF tokens. All
  of it is seeded, so a failure can be replayed exactly.
- **The benchmark is independent of the engine.** It starts a fresh stack and
  runs 13 scenarios, most of them 3 times with the repetitions interleaved. It
  checks every run with a separate HTTP reader that compares the portal's
  values with the spreadsheet. One scenario kills the backend process tree
  mid-run and then resumes.
- **What it found.** 0 wrong values, but 5 runs failed in the hardest added
  scenarios. From the portal's access log and the run events, the cause was
  recovery steps (reloading after a 503, signing in again) using up the retry
  budget.
- **What I changed.** I gave recovery its own budget, stopped re-saving a page
  the portal had already accepted, and made every re-login count. Unit tests
  replay those exact fault sequences on a fixture portal. The benchmark has
  not been re-run yet, so I do not quote an "after" number.

### What would you do next?

- Re-run the benchmark with the fixes and compare (the script has a
  `--compare` mode for exactly that).
- Detect a crashed run faster: mark runs of a dead worker process at start-up
  instead of waiting 60 to 90 s.
- Make the cross-channel sheet rule race-safe on PostgreSQL.
- Pilot it on a real portal with a recorded profile.

---

## 5. Five-minute live demo script

**Before the demo (10 minutes earlier):**
- Start the mock portal (9000), the backend (8000) and the web app on fresh
  databases (see the README's Quick start).
- Approve two batches of different exams (sample file
  `docs/sample-data/01_clean_full_class.xlsx`).
- Load the extension unpacked.
- Open three windows: the web app, the portal signed in as `examcell`, and a
  terminal.
- Keep the screenshots in `docs/images/` ready in case something will not load.

Chaos command (from the terminal):

```bash
curl -s -X POST -H 'X-Sync-Token: mock-portal-sync' -H 'Content-Type: application/json' \
     -d '{"page_size":25,"dynamic_ids":true,"csrf":true,"latency_ms":[20,120],
          "error_rate":0.08,"session_ttl_requests":12,"seed":7}' \
     http://localhost:9000/__dev/chaos
```

| Time | Show | Say |
|---|---|---|
| 0:00-0:30 | README architecture diagram | "The portal has no API. Two clients drive it like a person would, from one shared portal profile." |
| 0:30-1:00 | Run the chaos command; inspect the Save & Preview button in DevTools, reload, inspect again | "Now it pages, fails requests, expires sessions, and the ids change on every load: this button had one id a second ago and another now." |
| 1:00-2:15 | Web app: start a **dry run** of batch 1; stay on the run page | "The run is queued, a worker claims it, and the events stream in live. Here is a heal: the first locator failed, a fallback found the field. Here is a re-login nested under the step it interrupted. Every value is read back." |
| 2:15-2:45 | Step timeline (Slowest first), one record's screenshot, the trace download | "Where the time went, the evidence for each record, and a Playwright trace I can replay." |
| 2:45-3:30 | Start the **live run** | "It verifies the values already on the portal in place, clicks Final Submit exactly once, then reads the records page back. Reconciliation: every record matches." |
| 3:30-4:30 | Portal tab on batch 2's sheet; extension side panel; **Fill** (optionally turn errors off first with `-d '{"error_rate":0}'` so the fill is quick to watch) | "Same profile, in the teacher's own browser. Green means typed and read back. It saves page by page but never submits. I press Save & Preview and Final Submit myself, and it records the reference." |
| 4:30-5:00 | Automation console | "Both channels land in the same runs table with the same counters. In the benchmark: 0 wrong values out of 11,592, and 2,772 of 2,772 reconciled." |

**If asked about crashes:** the benchmark killed the backend mid-run. The run
was marked INTERRUPTED about 62 s later, and Resume finished it with 0 wrong
and 0 missing. Detection takes 60 to 90 s, so it is not part of a 5-minute
demo.

**After the demo:** reset chaos with
`curl -s -X POST -H 'X-Sync-Token: mock-portal-sync' http://localhost:9000/__dev/chaos/reset`.
