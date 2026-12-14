# Automation Engine Benchmarks

**AI-Assisted Automated Internal Examination Marks Entry & Verification System**
Performance and resilience of the Playwright portal-entry engine, measured against the bundled mock examination portal in chaos mode.

Measured on 2026-12-14. Every figure in this document comes from one full run of `backend/bench_automation.py`, called "run 3" below. Two earlier full runs on the same day appear only in the reproducibility check in section 8. No figure was rounded beyond what the script prints, and none was edited by hand. The result tables in section 6 are the script's own output, pasted unchanged.

> **Note: this dataset predates later engine fixes.** Run 3 measured the engine before three changes:
> - Recovery steps (reopening the sheet, signing in again) now have their own budget of `max(3, attempts)` tries.
> - A page the portal already accepted is not saved a second time when the page after it fails to load.
> - Every sign-in after the first is logged as a `portal.relogin` event.
>
> The 5 FAILED dry runs in S3B, S3BX, S8 and S8X (section 7.6) were caused by recovery steps using up the retry budget of the action they were recovering. That was fixed afterwards and is covered by these sections of `backend/test_engine_unit.py`: `retry_policy_recovery`, `driver_finishes_an_accepted_save`, `recovery_has_its_own_budget` and `every_sign_in_is_a_counted_relogin`. The benchmark has not been re-run since. Every figure below, including those failures and the re-login count (60 events for 65 expired sessions), describes the engine as it was when it was measured. Section 10 is kept as written: its observations 1, 2 and 4 led to these changes, and observation 3 (60 to 90 s to detect an interrupted run) still applies.

---

## Contents

1. [Summary](#1-summary)
2. [Machine and software](#2-machine-and-software)
3. [How to reproduce](#3-how-to-reproduce)
4. [Methodology](#4-methodology)
5. [Scenarios](#5-scenarios)
6. [Results (run 3)](#6-results-run-3)
7. [What the numbers mean](#7-what-the-numbers-mean)
8. [Reproducibility across three full runs](#8-reproducibility-across-three-full-runs)
9. [Caveats](#9-caveats)
10. [Observations for the engine](#10-observations-for-the-engine)

---

## 1. Summary

- **Faults handled, with no wrong marks.** Run 3 put 94 engine runs through the portal. The portal injected 101 HTTP 503 errors and expired 65 sessions. The engine healed 8 locators 1104 times while the portal changed element ids on every page load. An independent oracle compared 11592 portal values with the spreadsheet and found **0 wrong**. The 22 live runs reconciled 2772 records: 2772 matched and 0 mismatched.
- **Baseline (S1, 126 students, one page, no faults).** The dry run took 15.55 s (median), or 494.8 rows/min. The live run (verify each value in place, Final Submit, reconcile) took 5.88 s.
- **Hostile portal from the brief (S5).** Dynamic ids, CSRF tokens, 25-row pages, 5% 503s, 20-120 ms latency and a 60-request session limit. All 3 reps completed: dry 21.22 s, live 9.46 s, 27-30 locator heals per dry run.
- **Tightened hostile portal (S8).** 10-row pages, 10% 503s and a session that expires every 8 requests. Each of the 2 completed reps absorbed 3-4 injected 503s, 5 expired sessions and 91-94 heals. They took 30.33 s and 32.45 s, and both live runs reconciled 126 of 126.
- **Failures.** 5 of the 27 single-batch dry runs ended FAILED, all in the tightened extra scenarios. None of the 14 dry runs in the brief's own scenarios failed. Each time, back-to-back 503s used up the retry budget for one navigation (section 7.6). Every one stopped cleanly with 0 wrong values on the portal and could be resumed. One Resume completed 4 of the 5. The fifth failed again the same way.
- **Tracing.** With Playwright tracing on, the baseline dry run took 35.1 s instead of 15.55 s and wrote about 48 MB of trace (47885411-48519811 bytes).
- **Worker pool.** With 4 batches (504 rows) queued at once, the makespan was 63.23 s with 1 worker, 40.68 s with 2 and 29.19 s with 4. That is a speed-up of 1.55 with 2 workers and 2.17 with 4.
- **Crash recovery.** The bench killed the backend mid dry run and restarted it in under 2 s. The run was marked INTERRUPTED 62.6 s and 62.0 s after the kill. Resume finished both runs with 0 wrong and 0 missing, and it typed no value the portal already held. The only rows redone were the unsaved current page: 14 rows on a 25-row page, and all 65 typed rows on a single-page sheet (the portal keeps those only on Save & Preview).

## 2. Machine and software

| Item | Value |
|---|---|
| CPU | 12th Gen Intel(R) Core(TM) i5-12450H, 8 cores, 12 logical processors |
| RAM | 15.6 GB visible to Windows |
| Storage | NVMe SSD (Intel SSDPEKNU512GZ) |
| OS | Windows 11 Home Single Language, version 10.0.26300 |
| Python | CPython 3.14.2, 64-bit, standard build (GIL enabled) |
| Playwright for Python | 1.62.0 |
| Browser | Chromium 151.0.7922.34 (Playwright's build), headless |
| Backend | FastAPI 0.141.1, uvicorn 0.52.4, SQLAlchemy 2.0.52, SQLite |
| Bench HTTP client | httpx 0.28.1 |
| AI provider | none configured; AI healing switched off for every run |

The machine is a laptop. Its power plan and thermal state were not controlled (see section 9). Nothing else was benchmarked at the same time.

**Run 3:** started 2026-12-13 23:58:19 UTC (2026-12-14 05:28:19, UTC+05:30) and finished 2026-12-14 00:24:52 UTC. It took 26 min 33 s.

## 3. How to reproduce

**Before you start:**
- Install the backend requirements and Playwright's Chromium (`python -m playwright install chromium`).
- Make sure nothing is listening on ports 8000 or 9000.
- Optional: `pip install psutil` to record machine load (see "Machine-load monitor" below). It is not in `backend/requirements.txt`.

The exact command for run 3, from the repository root in Git Bash:

```
python backend/bench_automation.py --workdir "C:/Users/ASUS/AppData/Local/Temp/claude/s/632108306967/scratchpad/bench/run3" --out "C:/Users/ASUS/AppData/Local/Temp/claude/s/632108306967/scratchpad/bench/results.json" > "C:/Users/ASUS/AppData/Local/Temp/claude/s/632108306967/scratchpad/bench/run3/bench_stdout.log" 2>&1
```

In general form:

```
python backend/bench_automation.py --workdir <empty scratch dir> --out <scratch dir>/results.json
```

**What the script does:**
- It starts its own mock portal (port 9000) and backend (port 8000) as child processes.
- `PORTAL_DB`, `DATABASE_URL` and `ARTIFACTS_DIR` all point inside `--workdir`, so the repository databases (`backend/marks.db`, `mock-portal/portal.db`) are never touched.
- It stops both servers by PID when it finishes, including after an error.
- Repeated scenarios are interleaved (S1 S1T S3 ..., then S1 S1T S3 ... again), so a drift in machine state hits every scenario alike.
- It prints the result tables and writes everything to `--out`: per-run raw data, the summary, the tables, and a scan of both server logs.

**Options of the current script** (`python backend/bench_automation.py --help`):

| Option | What it does |
|---|---|
| `--workdir DIR` | Scratch directory for both databases, artifacts and server logs. Required unless `--render` is given. |
| `--out FILE` | Results JSON. Default: `<workdir>/results.json`. |
| `--only S1,S5` | Runs a subset. Keys: `S1 S1T S2 S3 S3B S3BX S4 S4B S5 S8 S8X` (single-batch), `S6` (worker pool), `S7` (crash recovery). Default: all. |
| `--reps N` | Repetitions of each repeated scenario and of S6 (default 3). S2, S4, S4B and S7 always run once. |
| `--external` | Uses a stack that is already running on 8000/9000 instead of starting one. S7 is then skipped, because it has to kill and restart the backend. |
| `--render RESULTS_JSON` | Measures nothing: reprints the tables of an earlier results file and exits. |
| `--write` | With `--render`: stores the re-rendered summary and tables (and the comparison, if any) back into that file. The raw run data is left alone. |
| `--compare BEFORE_JSON` | With `--render`: also prints before/after tables against an earlier results file made with the same scenarios and seeds. They cover the dry runs of S3B, S3BX, S8 and S8X (status, records processed, injected 503s, expired sessions, portal requests, retries, re-login events against `relogin_count`, wall time, live-run reconciliation, whether a Resume was needed). |

**Machine-load monitor.** While the bench runs, a background thread samples CPU every 2 s (`LOAD_INTERVAL_S`). Each sample splits the CPU time into two parts, as a percentage of all logical CPUs:
- the bench's own process tree: the script, the backend, the portal, the Playwright driver and Chromium;
- everything else on the machine ("foreign").

Every 30 s it also notes which outside processes used the most CPU. Each run record stores the foreign load of its own time window, and the tables gain a "Machine load during the runs" section, so a slow timing can be checked against background load. It needs `psutil`; without it the bench runs as before and reports the load as not measured. Run 3 was measured before the monitor existed, so its results carry no load data.

**Comparing a future re-run with run 3** (not done yet; see the note at the top):

```
python backend/bench_automation.py --workdir <empty scratch dir> --out <scratch dir>/after.json
python backend/bench_automation.py --render <scratch dir>/after.json --compare <run 3 results.json>
```

The run 3 tables in section 6 were re-rendered with `--render ... --write` after one change: medians now keep two decimals instead of one. No measurement was repeated or altered.

## 4. Methodology

### 4.1 Stack and data

- **Fresh stack per invocation.** The backend and the portal each start with a new, empty SQLite database, on 127.0.0.1 only. The bench uses the backend's seeded demo accounts (faculty, admin) and the portal's exam-cell login.
- **Public API only.** The bench never reaches into a database or the engine's internals while measuring.
- **Input.** `docs/sample-data/01_clean_full_class.xlsx`, 126 students, uploaded unmodified as the faculty user. Each batch then goes through validate, match, resolve and approve: the same flow as `backend/test_end_to_end.py`.
- **A fresh portal sheet for every batch.** The bench creates a new exam as admin (course ARO373, max marks 40, portal code `BENCH-<scenario>-R<rep>`) and pushes it to the portal with `POST /api/portal/sync-mock`. Every dry run therefore starts from an empty sheet and types all 126 values.
- **Live runs measure verification, not typing.** A live run follows a COMPLETED dry run on the same sheet, as the backend's `require_dry_run` rule demands. The dry run leaves every value on the portal as a draft. The live run reads each one back and verifies it in place, without typing, then clicks Final Submit and reconciles against the portal's records page.

### 4.2 Engine settings

Every scenario starts from these settings, applied with `PUT /api/settings` as admin:

| Setting | Value |
|---|---|
| `automation_trace` / `automation_video` | false / false |
| `automation_ai_heal` | false (every heal is a profile fallback; no page content leaves the machine) |
| `automation_reconcile` | true |
| `automation_retry_attempts` | 3 (includes the first try) |
| `automation_backoff_ms` | 400 |
| `automation_circuit_breaker` | 5 |
| `automation_action_timeout_ms` | 15000 |
| `automation_type_delay_ms` | 0 |
| `automation_max_workers` | 2 |
| `require_dry_run` | true |

Three scenarios change one setting: S1T turns tracing on, S3BX and S8X raise the retry attempts to 5, and S6 sets the worker count.

### 4.3 Faults (mock portal chaos mode)

**Setting the faults.** Before each run, the bench sets chaos with `POST /__dev/chaos` (header `X-Sync-Token`), resets the portal's counters, runs, reads the counters (`GET /__dev/stats`), then resets chaos. The counters therefore belong to that run alone, and the oracle reads the portal with chaos off.

**What each setting does:**
- `latency_ms [min, max]`: a random delay on every portal request except the dev and static endpoints.
- `error_rate`: the chance that an entry-page load, a page save or the Save & Preview post gets an HTTP 503. Sign-in requests never fail.
- `session_ttl_requests`: the session expires after this many authenticated requests.
- `page_size`: rows per page. The portal keeps a page's values only when that page is saved, or on Save & Preview for the last page.
- `dynamic_ids`: field ids and names change on every page load, so the profile's primary selectors stop matching.
- `csrf`: every form post needs a fresh token.

**Seeds.**
- Rep 1 uses seed 20261214, rep 2 uses 20261215 and rep 3 uses 20261216. One-off scenarios use 20261214.
- A Resume of a FAILED run uses that run's seed + 1000. Reusing the same seed would replay the same faults from the first request.
- Latency and 503 rolls come from one seeded generator. The same seed and the same engine behaviour give the same fault sequence: in runs 2 and 3, the same five runs failed at the same record with the same fault counts.

### 4.4 Repetition and statistics

**Order of runs.**
- S1, S1T, S3 and S5 from the brief, plus the extra S3B, S3BX, S8 and S8X, run 3 times each.
- These reps are interleaved: rep 1 of every repeated scenario, then rep 2, then rep 3. Slow drift in the machine then spreads across scenarios instead of landing on one.
- Then come S2, S4 and S4B once each, then S6 (3 reps per worker count, interleaved), then S7.

**How values are reported.**
- Timing figures are medians over completed runs only, because a FAILED run's short duration would flatter the median.
- Counter columns show one value when all runs agree, otherwise every run's value in order (for example `0, 26, 0`).

**Failed dry runs.** When a dry run FAILED, the live run is skipped, since the backend refuses it. The bench then presses Resume once (`POST /api/runs/{id}/resume`) with the rescue seed and records what the resumed run did.

### 4.5 Metric definitions

| Metric | Meaning |
|---|---|
| Wall s | Measured by the bench, from the request that queues the run until its 0.25 s poll sees a final status. Includes the queue wait (median 19 ms, at most 219 ms, across the single-batch runs of run 3) and up to 0.25 s of polling. |
| Rows/min | The engine's own figure: processed rows x 60000 / run duration in ms. The run duration covers browser launch and sign-in. |
| Avg / p95 row ms | The engine's per-record latency: find the row, type the mark and read it back (dry), or only read it back (live). The per-record evidence screenshot is taken afterwards and is not included. |
| Record cycle ms | Median gap between consecutive record events, so everything spent per record, including the screenshot and the event write. |
| Run start to first record | Launching Chromium, signing in and opening the sheet. |
| Retries | The run's retry count: retried navigations after a 503 or a lost session, plus values typed again after a recovery reloaded the page. A reload discards the page's unsaved values. |
| Heals | Locator heal events: the profile's primary selector did not match and a fallback did. Counted at most once per element per page load. |
| Re-logins | The engine's "session expired, signed in again" events. A sign-in that happens inside a retried navigation does not produce this event, so the figure can be lower than "Sessions expired" (it is in runs #42, #43 and #44). |
| OK/Failed/Skipped | The run's success, failure and skipped counts. |
| Injected 503s, Sessions expired | The portal's own counters for that run. |
| Reconciled matched / mismatched | The engine's check, after Final Submit, of the portal's records page against the batch. |
| Wrong marks (oracle) | The bench's own check, independent of the engine (see below). |
| Makespan (S6) | From the moment the first of the 4 runs was queued to the moment the last one finished, using the server's timestamps. |

**The oracle.** After every run, the bench signs in to the portal over plain HTTP (httpx, no browser). It parses every draft value from the entry pages after a dry run, or every recorded mark from the records page after a live run, and compares them with the spreadsheet.
- "wrong" means a value is present but different. It is summed over every run, failed ones included.
- "missing" means there is no value. A FAILED run stopped part-way and is expected to leave values missing, so "missing" is summed over completed runs only; failed runs report it in their own table.

**Crash accounting (S7) and resumes.** Before pressing Resume, the bench reads what the portal holds.
- "Typed before crash/stop": values the stopped run had typed, from its events.
- "Durable on portal": of those, the values the portal really holds.
- "Lost in browser": typed but never saved, so gone when the browser died.
- "Re-typed although on portal": values the resumed run typed again although the portal already held them correctly. This is the measure of wasted or risky re-entry.

## 5. Scenarios

| Key | Origin | Portal chaos | Engine settings | Runs |
|---|---|---|---|---|
| S1 | brief | none | base | 3 |
| S1T | brief (tracing overhead) | none | tracing on | 3 |
| S2 | brief | 25 rows per page | base | 1 |
| S3 | brief | latency 50-250 ms, error rate 0.10 | base | 3 |
| S4 | brief | session expires after 40 requests | base | 1 |
| S5 | brief | dynamic ids, CSRF, 25 rows per page, error rate 0.05, latency 20-120 ms, session expires after 60 requests | base | 3 |
| S6 | brief | none; 4 batches queued at once | max workers 1, 2 and 4 | 3 per worker count |
| S7 | brief | none; backend killed during a dry run, after record 63 | base | 1 with 25-row pages, 1 with one page |
| S3B | added | 10 rows per page, latency 50-250 ms, error rate 0.10 | base | 3 |
| S3BX | added | as S3B | retry attempts 5 | 3 |
| S4B | added | 10 rows per page, session expires after 8 requests | base | 1 |
| S8 | added | dynamic ids, CSRF, 10 rows per page, error rate 0.10, latency 20-120 ms, session expires after 8 requests | base | 3 |
| S8X | added | as S8 | retry attempts 5 | 3 |

**Why scenarios were added.** The portal counts requests (for session expiry) and rolls for 503s on page loads and form posts, not on keystrokes. A 126-row dry run on one page makes only 5 portal requests in all: the sign-in pages, the course list, the entry page and Save & Preview. With 25-row pages it makes 15-17. With the brief's parameters, this means:

- **S4 and S5:** the 40-request and 60-request session limits never expire a session. The tables show 0 expired sessions in every S4 and S5 run.
- **S3:** the 10% error rate gets only 2 chances per run (the entry-page load and the preview post). It injected no 503s in any of the 3 reps.
- **S5:** the 5% rate gets 12 chances per run and injected one 503 across 3 reps.

The brief's scenarios are kept exactly as specified and reported as measured. The added scenarios make every fault actually happen:
- S3B, S4B and S8 use 10-row pages: 13 page loads, 12 page saves and 1 preview per run.
- S4B and S8 also use an 8-request session limit.
- S3BX and S8X repeat S3B and S8 with the same seeds and a retry budget of 5, to test whether a larger budget alone prevents the FAILED runs.

## 6. Results (run 3)

### Dry runs (cold sheet: every value typed and read back)

| Scenario | Runs | Status | Wall s (median, range; completed runs) | Rows/min (median) | Avg row ms | p95 row ms | Retries | Heals | Re-logins | Pages | OK/Failed/Skipped | Injected 503s | Sessions expired | Wrong marks (oracle) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 | 3 | COMPLETED | 15.55 (12.75-15.6) | 494.8 | 34 | 54 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 0 wrong, 0 missing |
| S1T | 3 | COMPLETED | 35.1 (34.75-35.73) | 216.6 | 130 | 146 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 0 wrong, 0 missing |
| S3 | 3 | COMPLETED | 16.33 (14.54-16.88) | 463.8 | 35 | 58 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 0 wrong, 0 missing |
| S5 | 3 | COMPLETED | 21.22 (19.11-22.94) | 359.9 | 53 | 67 | 0, 26, 0 | 27, 30, 27 | 0 | 6 | 126/0/0 | 0, 1, 0 | 0 | 0 wrong, 0 missing |
| S8 | 3 (2 completed) | COMPLETED, COMPLETED, FAILED | 31.39 (30.33-32.45) | 241.9 | 43.0 | 64.0 | 35, 54, 13 | 91, 94, 33 | 5, 5, 2 | 13, 13, 3 | 126/0/0, 126/0/0, 30/0/0 | 3, 4, 4 | 5, 5, 2 | 0 wrong, 0 missing |
| S8X | 3 (2 completed) | COMPLETED, COMPLETED, FAILED | 31.47 (30.09-32.85) | 241.95 | 44.5 | 65.5 | 35, 54, 79 | 91, 94, 98 | 5 | 13, 13, 11 | 126/0/0, 126/0/0, 110/0/0 | 3, 4, 10 | 5, 5, 6 | 0 wrong, 0 missing |
| S3B | 3 (1 completed) | FAILED, FAILED, COMPLETED | 25.73 (25.73) | 295.2 | 31 | 50 | 2, 19, 14 | 0 | 0 | 1, 13, 13 | 10/0/0, 126/0/0, 126/0/0 | 3, 4, 4 | 0 | 0 wrong, 0 missing |
| S3BX | 3 (2 completed) | FAILED, COMPLETED, COMPLETED | 25.23 (25-25.47) | 301.3 | 31.0 | 46.5 | 4, 26, 14 | 0 | 0 | 1, 13, 13 | 10/0/0, 126/0/0, 126/0/0 | 5, 4, 4 | 0 | 0 wrong, 0 missing |
| S2 | 1 | COMPLETED | 15.62 (15.62) | 490.2 | 31 | 55 | 0 | 0 | 0 | 6 | 126/0/0 | 0 | 0 | 0 wrong, 0 missing |
| S4 | 1 | COMPLETED | 15.88 (15.88) | 482.9 | 37 | 57 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 0 wrong, 0 missing |
| S4B | 1 | COMPLETED | 21.98 (21.98) | 348.1 | 34 | 55 | 36 | 0 | 4 | 13 | 126/0/0 | 0 | 4 | 0 wrong, 0 missing |

### Live runs (after the dry run: verify, Final Submit, reconcile)

| Scenario | Runs | Status | Wall s (median, range; completed runs) | Rows/min (median) | Avg row ms | p95 row ms | Retries | Heals | Re-logins | Pages | OK/Failed/Skipped | Injected 503s | Sessions expired | Reconciled matched / mismatched | Wrong marks (oracle) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 | 3 | COMPLETED | 5.88 (5.62-5.93) | 1340.4 | 2 | 3 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S1T | 3 | COMPLETED | 15.13 (14.33-15.13) | 504.5 | 15 | 20 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S3 | 3 | COMPLETED | 6.64 (6.39-7.42) | 1144.8 | 2 | 4 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S5 | 3 | COMPLETED | 9.46 (8.96-9.73) | 822.8 | 6 | 10 | 0, 1, 0 | 27, 29, 27 | 0 | 6 | 126/0/0 | 0, 1, 0 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S8 | 2 | COMPLETED | 21.09 (19.93-22.24) | 363.25 | 6.0 | 10.0 | 3, 4 | 84, 89 | 5, 6 | 13 | 126/0/0 | 3, 4 | 5, 6 | 126 / 0 | 0 wrong, 0 missing |
| S8X | 2 | COMPLETED | 20.69 (19.86-21.52) | 369.9 | 6.0 | 11.0 | 3, 4 | 84, 89 | 5, 6 | 13 | 126/0/0 | 3, 4 | 5, 6 | 126 / 0 | 0 wrong, 0 missing |
| S3B | 1 | COMPLETED | 17.84 (17.84) | 424.8 | 2 | 3 | 4 | 0 | 0 | 13 | 126/0/0 | 4 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S3BX | 2 | COMPLETED | 17.59 (16.82-18.37) | 432.15 | 2.0 | 3.5 | 4 | 0 | 0 | 13 | 126/0/0 | 4 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S2 | 1 | COMPLETED | 6.9 (6.9) | 1111.1 | 2 | 3 | 0 | 0 | 0 | 6 | 126/0/0 | 0 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S4 | 1 | COMPLETED | 6.14 (6.14) | 1259.8 | 3 | 4 | 0 | 0 | 0 | 1 | 126/0/0 | 0 | 0 | 126 / 0 | 0 wrong, 0 missing |
| S4B | 1 | COMPLETED | 12.03 (12.03) | 631.9 | 2 | 4 | 0 | 0 | 4 | 13 | 126/0/0 | 0 | 4 | 126 / 0 | 0 wrong, 0 missing |

### Runs that did not complete, and what Resume did with them

| Scenario | Rep (seed) | Run | Status | Stopped after record | Cause | Injected 503s / expired sessions | Wrong values on portal | Resumed run | Resume: verified in place / typed | Re-typed although on portal | Final wrong / missing (oracle) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| S8 | 3 (20261216) | #41 | FAILED | 30 | The portal answered with a temporary error (HTTP 503): Service Temporarily Unavailable (step: save the page and open the next one) | 4 / 2 | 0 | #42 FAILED | 10 / 0 | 0 | 0 / 96 |
| S8X | 3 (20261216) | #43 | FAILED | 110 | The portal answered with a temporary error (HTTP 503): Service Temporarily Unavailable (step: save the page and open the next one) | 10 / 6 | 0 | #44 COMPLETED | 10 / 16 | 0 | 0 / 0 |
| S3B | 1 (20261214) | #13 | FAILED | 10 | The portal answered with a temporary error (HTTP 503): Service Temporarily Unavailable (step: save the page and open the next one) | 3 / 0 | 0 | #14 COMPLETED | 10 / 116 | 0 | 0 / 0 |
| S3B | 2 (20261215) | #29 | FAILED | 126 | The portal answered with a temporary error (HTTP 503): Service Temporarily Unavailable (step: open the confirmation page) | 4 / 0 | 0 | #30 COMPLETED | 0 / 6 | 0 | 0 / 0 |
| S3BX | 1 (20261214) | #15 | FAILED | 10 | The portal answered with a temporary error (HTTP 503): Service Temporarily Unavailable (step: save the page and open the next one) | 5 / 0 | 0 | #16 COMPLETED | 10 / 116 | 0 | 0 / 0 |

### Dry runs: where the time goes (medians of completed runs)

| Scenario | Type + read back, ms/record | Whole record cycle, ms (incl. screenshot and event commit) | Run start to first record, ms (browser launch, sign-in, open sheet) | Portal requests per run | Trace size, bytes |
|---|---|---|---|---|---|
| S1 | 34 | 83.7 | 1977 | 5 | - |
| S1T | 130 | 202.0 | 3004 | 5 | 47885411, 48182251, 48519811 |
| S3 | 35 | 86.3 | 2381 | 5 | - |
| S5 | 53 | 110.2 | 2294 | 15, 17, 15 | - |
| S8 | 43.0 | 88.85 | 2167.0 | 67, 69, 29 | - |
| S8X | 44.5 | 94.8 | 2123.5 | 67, 69, 79 | - |
| S3B | 31 | 70.4 | 2500 | 8, 34, 38 | - |
| S3BX | 31.0 | 68.15 | 2344.5 | 14, 36, 38 | - |
| S2 | 31 | 72.1 | 2049 | 15 | - |
| S4 | 37 | 88.4 | 1985 | 5 | - |
| S4B | 34 | 75.0 | 2027 | 53 | - |

### Worker pool: 4 batches (504 rows) queued at once, dry runs, no chaos (medians)

| Workers | Reps | Makespan s (median, range) | Rows/min (aggregate) | Speed-up vs 1 worker | Per-run duration s | Per-run type + read back ms/record | Per-run record cycle ms | Runs completed | Wrong marks |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 3 | 63.23 (56.02-64.83) | 478.2 | 1.0 | 15.5 | 35.0 | 83.75 | 12/12 | 0 wrong, 0 missing |
| 2 | 3 | 40.68 (40.27-40.72) | 743.4 | 1.55 | 20.28 | 51.0 | 115.45 | 12/12 | 0 wrong, 0 missing |
| 4 | 3 | 29.19 (28.71-29.6) | 1036.0 | 2.17 | 29.11 | 78.0 | 169.65 | 12/12 | 0 wrong, 0 missing |

### Crash recovery: backend process tree killed mid dry run, restarted, run resumed

| Rows per page | Killed at row (checkpoint) | Backend restart s | INTERRUPTED after kill s | Resume scope | Typed before crash | Durable on portal | Lost in browser, re-entered | Re-typed although on portal | Resumed run | Final wrong / missing (oracle) |
|---|---|---|---|---|---|---|---|---|---|---|
| 25 | 63 (50) | 1.93 | 62.6 (INTERRUPTED) | 76 | 64 | 50 | 14 | 0 | COMPLETED | 0 / 0 |
| one page | 64 (0) | 1.84 | 62.0 (INTERRUPTED) | 126 | 65 | 0 | 65 | 0 | COMPLETED | 0 / 0 |

**Log health.** The bench scanned both server logs of run 3. Backend: 0 tracebacks, 0 ERROR lines, 0 HTTP 500 responses. Portal: 0 tracebacks, 0 ERROR lines, 0 HTTP 500 responses.

## 7. What the numbers mean

### 7.1 Faults handled, and correctness

Run 3 made 94 engine runs: 27 dry runs, 22 live runs, 5 resumes of FAILED runs, 36 worker-pool runs, and 2 crashed runs with their 2 resumes.

**Faults the portal produced:**
- **101** injected HTTP 503 errors.
- **65** expired sessions.
- Element ids that changed on every page load, in S5, S8, S8X and their resumes.

**How the engine handled them:**
- It retried 95 navigations.
- It typed again 443 values that a recovery reload had wiped from the browser.
- It signed in again after a session expiry 60 times, counting recorded re-login events. A few more sign-ins happened inside retried navigations (section 4.5).
- It healed locators **1104** times, always with the portal profile's own fallbacks, since AI healing was off. These are the 8 healed locators:

| Locator | Fallback that matched | Heals |
|---|---|---|
| `entry_table` | `table.grid` | 258 |
| `next_page` | `text=Save & Next` | 235 |
| `marks_input` | `xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']` | 205 |
| `entry_row` | `xpath=//tr[td[normalize-space()='{enrollment}']]` | 158 |
| `username_input` | `label=User ID` | 75 |
| `password_input` | `input[type='password']` | 75 |
| `login_submit` | `text=Sign In` | 75 |
| `preview_submit` | `text=Save & Preview` | 23 |

**Correctness.**
- The independent oracle ran 92 checks of 126 values each, comparing 11592 portal values with the spreadsheet, and found **0 wrong**.
- The 22 live runs reconciled 2772 records against the portal's records page: 2772 matched and 0 mismatched.
- This includes the runs that FAILED. When the engine gave up, it never left a wrong value behind, only values it had not yet reached.

### 7.2 Speed without faults (S1)

**Dry run.** A dry run of 126 students on one page takes 15.55 s (median), or 494.8 rows/min by the engine's count.
- About 2 s of it (1977 ms median) is launching Chromium, signing in and opening the sheet.
- After that, each record takes an 83.7 ms cycle.
- Of each cycle, 34 ms (p95 54 ms) is finding the row, typing the mark and reading it back. The rest covers the evidence screenshot and the event write, which are not measured separately.

**Live run.** The live run that follows takes 5.88 s: it verifies each value in place, clicks Final Submit and reconciles. It types nothing, because the dry run left every value as a draft, so its per-record time is 2 ms (p95 3 ms).

### 7.3 Cost of tracing (S1T against S1)

With Playwright tracing on:
- The dry run takes 35.1 s instead of 15.55 s (216.6 against 494.8 rows/min).
- Per-record type and read-back takes 130 ms instead of 34 ms.
- Start to first record takes 3004 ms instead of 1977 ms.
- Each dry run writes a trace of 47885411-48519811 bytes.
- The live run takes 15.13 s instead of 5.88 s.

That is why the throughput scenarios run with tracing off: tracing is for debugging a run, not for every run.

### 7.4 Pagination, latency and session limits as the brief set them (S2, S3, S4)

- **S2 (25-row pages, 5 saves):** 15.62 s, against 15.55 s on one page.
- **S3 (50-250 ms latency, 10% error rate):** 16.33 s (median). It injected no 503s (section 5).
- **S4 (session limit 40):** 15.88 s, with no session expiring.

At this size, pagination and a slower portal cost little. These three scenarios do not exercise recovery; S3B and S4B do.

### 7.5 Hostile portal (S5, S8, S4B)

**S5, the brief's hostile mix.** All 3 reps completed:
- 21.22 s dry (median) and 9.46 s live.
- 27-30 heals per dry run.
- One injected 503, in rep 2. One retry recovered it, and the engine typed again the 25 values that the reload had wiped ("0, 26, 0" retries).
- No session expired.

**S8, tightened to 10-row pages, 10% 503s and an 8-request session limit.** Its 2 completed reps:
- Dry runs took 30.33 s and 32.45 s.
- Each absorbed 3 and 4 injected 503s, 5 expired sessions and 91 and 94 heals.
- The live runs took 19.93 s and 22.24 s and met another 3-4 503s and 5-6 expiries. Each reconciled 126 of 126.

Rep 3 failed (section 7.6).

**S4B, session expiry alone every 8 requests.** 4 expired sessions and 4 re-logins. The engine typed again 36 values that the re-login reloads had wiped. It completed in 21.98 s.

### 7.6 Failed runs and their cause

**Which runs failed.** 5 of the 27 single-batch dry runs in run 3 ended FAILED: S3B reps 1 and 2, S3BX rep 1, S8 rep 3 and S8X rep 3.
- All 5 are in the added scenarios with 10-row pages. None of the brief's S1-S5 runs failed.
- Run 2 had the same five failures, at the same records with the same fault counts, because the faults are seeded.
- Run 1, which had no S3BX or S8X, failed S3B rep 1 and S8 rep 3 the same way.

**The cause, from the portal access log and the run events.** In every case, one navigation met an error on each of its attempts. The navigation was either "save the page and open the next one" or "open the confirmation page". The budget is 3 attempts including the first; S3BX and S8X allow 5. Each attempt is expensive for two reasons:

- **Recovery reopens the sheet.** After a 503 on the next page, the engine reopens the sheet. That load can itself get a 503, and when it works it lands on the page that was just saved. The engine then saves that page again and requests the next page again, so each attempt gives the portal 2 to 3 chances to fail.
- **Sign-ins use up attempts.** When a session expires during a retry, the sign-in happens inside that attempt.

**Run by run:**
- **S3B rep 1** (seed 20261214, run #13): page 1 saved. Then the load of page 2 and both reopen attempts got a 503. FAILED after record 10.
- **S3BX rep 1** (same seed, 5 attempts, run #15): the reopen succeeded twice. Each time the engine re-saved page 1 and got a 503 on page 2 again: five 503s in 11 page requests. FAILED after the same record 10. The larger budget only delayed the failure.
- **S3B rep 2** (seed 20261215, run #29): all 126 values were typed and pages 1-12 saved. The Save & Preview post got a 503, and the first reload of page 13 got a 503. After a successful reload, the second preview post got a 503 too.
- **S8 rep 3** (seed 20261216, run #41): page 3 was saved, but the load of page 4 got a 503. The second attempt re-saved page 3, found the session expired, and signed in again inside that attempt. The third attempt's re-save of page 3 got a 503. FAILED after record 30.
- **S8X rep 3** (same seed, 5 attempts, run #43): got to record 110. On page 11, four 503s and a session expiry used up all 5 attempts. The run met 10 injected 503s and 6 expired sessions in total.

**What the failures left behind, and what Resume did.**
- Every failure ended with status FAILED, a resumable checkpoint and 0 wrong values on the portal.
- The bench pressed Resume once for each, with a new seed. 4 of the 5 resumed runs completed, with every value correct and none missing.
- The fifth, #42 resuming S8 rep 3, verified page 3 in place. On the next save it used up its budget the same way: a 503, a sign-in inside the retry, then another 503. It left 30 correct values, 96 missing and 0 wrong. An operator would press Resume again; the bench presses it only once.
- No resumed run typed a value that the portal already held: 0 in every row of the "re-typed although on portal" column.

**Did a larger retry budget help?** Partly.
- With 5 attempts, S3B rep 2's failure did not happen: S3BX rep 2 completed with the same seed.
- S8X rep 3 got to record 110 where S8 rep 3 stopped at 30.
- S3BX rep 1 still failed at the same record.

So a bigger budget helps but does not remove the failure mode; section 10 suggests what would.

### 7.7 Worker pool (S6)

Four approved batches (504 rows) were queued at once as dry runs, with no faults.

| Workers | Makespan (median) | Speed-up | How the runs were scheduled |
|---|---|---|---|
| 1 | 63.23 s | 1.0 | one after another |
| 2 | 40.68 s | 1.55 | in pairs; the second pair started 20.0-20.63 s after the first run was queued, as soon as the first pair finished |
| 4 | 29.19 s | 2.17 | all four had started within 0.12 s of the first run being queued |

All 36 runs completed with every value correct.

**Why scaling is well short of linear.** Each run slows down when more run beside it:
- Per-run duration grows from 15.5 s to 20.28 s to 29.11 s.
- Per-record type and read-back grows from 35 ms to 51 ms to 78 ms.

The workers share one backend process (one Python interpreter with the GIL), one SQLite database for events and checkpoints, and the laptop's 8 cores. Each worker also runs its own Chromium and Playwright driver. The bench did not profile which of these dominates.

**Variation between reps.** The first 1-worker rep was faster than the other two: 56.02 s against 64.83 s and 63.23 s. Every run in it was quicker (13.2-14.6 s against 14.4-16.8 s), so the difference comes from the machine's state rather than the engine, which is why medians are reported. Runs 1 and 2 gave speed-ups of 1.62 / 2.23 and 1.61 / 2.23.

### 7.8 Crash recovery (S7)

**The crash.** The bench watched a dry run until it had processed 63 records. It then killed the whole backend process tree with `taskkill /T /F`: uvicorn, the engine threads, the Playwright driver and Chromium. The engine typed one more value before the kill landed. The bench then started the backend again; it was back in 1.93 s and 1.84 s.

**Detection.**
- After the restart, the run still read RUNNING, because nothing had closed it.
- The recovery sweep marked it INTERRUPTED 62.6 s and 62.0 s after the kill.
- The sweep treats a run as dead once its heartbeat is older than 60 s (`STALE_AFTER`). It runs at start-up and then every 30 s (`RECOVERY_SECONDS`).
- The start-up sweep came too early, when the heartbeat was only about 2 s old, so a later sweep caught the run.
- The worst case is therefore about 90 s after the last heartbeat.
- The INTERRUPTED event records the previous status, the worker id, the last heartbeat and that Final Submit had not been clicked.

**Resume, 25 rows per page.**
- The checkpoint was 50: pages 1 and 2 were saved.
- The killed run had typed 64 values. 50 were on the portal. The other 14 were on page 3 in the browser, never saved, and were lost with the browser.
- The resumed run started at the checkpoint (resume scope 76) and re-entered the 14 lost values and the 62 never typed.
- It completed in 11.73 s with 0 wrong and 0 missing.

**Resume, one page.**
- On a single-page sheet, the portal keeps values only when Save & Preview is pressed, so none of the 65 typed values survived (checkpoint 0).
- The resumed run typed all 126 and completed in 15.8 s with 0 wrong and 0 missing.

**Rows redone.** In both cases the resumed run typed again 0 values that the portal already held. The brief expected about 0 rows redone, thanks to the idempotent read-back. That holds for everything the portal had stored. What a crash does cost is the unsaved current page: up to one page of typing, or everything typed so far on a single-page sheet.

## 8. Reproducibility across three full runs

Runs 1 and 2 were made the same day with earlier versions of the same script, on fresh stacks:
- Run 1 had no S3BX or S8X.
- Both resumed FAILED runs with the failed run's own seed, which replays the same faults, so their resume figures are not comparable.

The figures below come from re-summarising each run's results file with the current script.

| Figure | Run 1 (23:10 UTC) | Run 2 (23:32 UTC) | Run 3, reported (23:58 UTC) |
|---|---|---|---|
| S1 dry wall s (median) | 14.53 | 14.28 | 15.55 |
| S1 dry rows/min (median) | 521.3 | 530.9 | 494.8 |
| S1 live wall s (median) | 5.87 | 5.87 | 5.88 |
| S1T dry wall s (median) | 35.58 | 36.21 | 35.1 |
| S5 dry wall s (median) | 20.5 | 21.65 | 21.22 |
| S8 dry wall s (median of completed reps) | 30.3 | 30.81 | 31.39 |
| S8 dry statuses | COMPLETED, COMPLETED, FAILED | COMPLETED, COMPLETED, FAILED | COMPLETED, COMPLETED, FAILED |
| FAILED dry runs | S3B rep 1, S8 rep 3 | S3B reps 1-2, S3BX rep 1, S8 rep 3, S8X rep 3 | S3B reps 1-2, S3BX rep 1, S8 rep 3, S8X rep 3 |
| S6 makespan s, 1 / 2 / 4 workers | 64.36 / 39.68 / 28.86 | 64.51 / 40.01 / 28.98 | 63.23 / 40.68 / 29.19 |
| S6 speed-up, 2 / 4 workers | 1.62 / 2.23 | 1.61 / 2.23 | 1.55 / 2.17 |
| S7 INTERRUPTED after kill s, 25-row / one page | 62.0 / 61.9 | 62.0 / 62.0 | 62.6 / 62.0 |
| S7 lost in browser, 25-row / one page | 14 / 64 | 14 / 65 | 14 / 65 |
| S7 re-typed although on portal | 0 / 0 | 0 / 0 | 0 / 0 |
| Wrong marks (oracle), all runs | 0 | 0 | 0 |
| Tracebacks / ERROR lines / HTTP 500 in both logs | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |

Fault-driven outcomes were identical across runs, because the faults are seeded. Of the timings above, the S1 dry median moved the most between runs: from 14.28 s to 15.55 s.

## 9. Caveats

- **Localhost mock, not a real portal.** There is no network delay beyond the injected latency, and no load from other users. The figures describe the engine and the backend. On a real university portal, its own response times will dominate.
- **One laptop.** Power plan and thermal state were not controlled. Interleaved reps and medians reduce the effect but do not remove it (section 8).
- **Few repetitions.** There are 3 reps per repeated scenario. S2, S4, S4B and each S7 variant ran once, so treat them as single observations.
- **Seeded faults.** They make failures reproducible, but 3 reps cover only 3 fault sequences per scenario. "2 of 3 S3B runs failed" is what happened with those seeds, not a failure probability.
- **AI healing off.** The heals measured are the profile's fallbacks only.
- **Row latency leaves out the screenshot.** The engine's figure excludes the per-record evidence screenshot; the record cycle column shows the full per-record time.
- **One process.** The worker pool runs in one backend process; more processes or machines were not tested.

## 10. Observations for the engine

This work did not change any engine code. These observations come from the event logs and the portal access log of the failed runs.

1. **Recovery steps share the retry budget.** An attempt can be spent on reopening the sheet or signing in again, and both can succeed, yet the next 503 still ends the run. That is how #41, #42 and #43 failed. Recovery could get its own allowance, or an attempt whose recovery succeeded could stop counting against the budget. Either would likely prevent most of these failures; this is a hypothesis that was not measured here.
2. **A failed load after a successful save repeats the save.** When the save goes through but the next page gets a 503, the engine reopens the sheet, lands on the saved page, saves it again and requests the next page again. Since the save already went through, retrying just the next page load would cost one request per attempt instead of two or three. In S3B rep 1 and S3BX rep 1, the next-page load failed on every attempt.
3. **Detecting an interrupted run takes 60 to 90 s** after the last heartbeat (`STALE_AFTER` plus the sweep interval). The worker id records host, process and thread. At start-up the backend could mark as interrupted, straight away, any run whose worker process no longer exists on this host. A shorter `STALE_AFTER` would also work, with more risk of declaring a slow run dead.
4. **"Re-logins" undercounts session recoveries.** Sign-ins inside a retried navigation do not produce a `portal.relogin` event: run 3 recorded 60 such events against 65 expired sessions.
