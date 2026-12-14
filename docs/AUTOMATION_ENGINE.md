# Automation engine: design and internals

This is the deep dive behind the server-side Playwright engine in
`backend/app/automation/`. It explains how a run moves through its states, how
the job queue hands runs to workers and recovers them when a worker dies, how
elements are found and healed, and what the engine does when the portal fails.
The last two sections list the design trade-offs and the known limitations.

Related documents:

- [`PORTAL_PROFILE_SPEC.md`](PORTAL_PROFILE_SPEC.md) is the contract shared by
  the engine, the Chrome extension, the mock portal and the web app: profile
  format, locator syntax, API routes and the event vocabulary.
- [`BENCHMARKS.md`](BENCHMARKS.md) has every measured figure quoted here, with
  the method and the machine. It was measured before the three recovery fixes
  described in section 5 (separate recovery budget, no second save of an
  accepted page, every re-login counted) and has not been re-run since.
- [`../extension/README.md`](../extension/README.md) covers the second client,
  the Chrome extension, which uses the same profiles and the same event tables.
- [`RESUME_NOTES.md`](RESUME_NOTES.md) is the short version: what to say about
  this engine in a CV, a pitch or an interview.

---

## Contents

1. [Modules](#1-modules)
2. [Run lifecycle](#2-run-lifecycle)
3. [Job queue, heartbeats and crash recovery](#3-job-queue-heartbeats-and-crash-recovery)
4. [Portal profiles and locator resolution](#4-portal-profiles-and-locator-resolution)
5. [Failure handling: retry, circuit breaker, re-login](#5-failure-handling-retry-circuit-breaker-re-login)
6. [Walking a paginated sheet](#6-walking-a-paginated-sheet)
7. [Idempotency, checkpoints and resume](#7-idempotency-checkpoints-and-resume)
8. [Before and after Final Submit](#8-before-and-after-final-submit)
9. [Telemetry, events and artifacts](#9-telemetry-events-and-artifacts)
10. [Live progress over Server-Sent Events](#10-live-progress-over-server-sent-events)
11. [Settings](#11-settings)
12. [Design decisions and trade-offs](#12-design-decisions-and-trade-offs)
13. [Known limitations](#13-known-limitations)
14. [How it is tested](#14-how-it-is-tested)

---

## 1. Modules

| File | Responsibility |
|---|---|
| `profiles.py` | The builtin portal profile, spec validation and normalisation (missing required elements fall back to the builtin candidates), legacy selector overrides, heal statistics per profile |
| `locators.py` | `LocatorResolver`: renders a candidate (CSS, `xpath=`, `text=`, `label=`, `placeholder=`) with escaped template values, tries candidates in order, reports heals, and fences the optional AI healer |
| `errors.py` | `PortalError` and the subclasses that tell the worker how to recover: `TransientPortalError`, `SessionLostError`, `PortalValidationError`, `LocatorNotFound` |
| `resilience.py` | `RetryPolicy` (exponential backoff with full jitter, plus an optional `recover` step that runs between attempts), `recovery_attempts()` (the separate recovery budget) and `CircuitBreaker` |
| `portal_driver.py` | `PortalDriver`: a Playwright page object driven by the profile. Signs in, opens a sheet page, types and reads marks, saves pages, previews, submits, reads the records page. It remembers a Save & Next the portal accepted (`AcceptedSave`) so the page is never posted twice. It classifies failures; it does not decide what to do about them |
| `runner.py` | `RunExecution`: one run from start to finish. Page walk, row processing, recovery, checkpointing, the pre-submit check, Final Submit, reconciliation, telemetry, artifact retention |
| `queue.py` | The database-backed job queue: dispatcher thread, worker threads, atomic claims, one run per portal sheet, stale-heartbeat recovery |
| `diagnostics.py` | `test_profile()`: signs in, opens the first sheet and resolves every element of a profile, reporting which candidate matched. Types nothing |
| `selectors.py` | The v1 selector table, kept so the old `portal_selectors` setting still works as an override |

The driver is synchronous (Playwright's sync API) and lives in one worker
thread per run. Each thread opens its own SQLAlchemy session.

---

## 2. Run lifecycle

A run is a row in `automation_runs`. Engine runs have mode `dry_run` or
`live`; extension runs have mode `extension` and are driven by the browser
extension, never by a worker.

```mermaid
stateDiagram-v2
    [*] --> QUEUED: POST /api/batches/{id}/runs, resume or retry-failed
    QUEUED --> CANCELLED: cancel before any worker claims it
    QUEUED --> CLAIMED: dispatcher claim (conditional UPDATE)
    CLAIMED --> RUNNING: worker prepare()
    CLAIMED --> INTERRUPTED: worker died before prepare()
    RUNNING --> COMPLETED: every record verified (live - submitted and reconciled)
    RUNNING --> PARTIAL: some records failed or were skipped
    RUNNING --> FAILED: run error, circuit breaker, or confirmation page mismatch
    RUNNING --> CANCELLED: cancel request honoured at the next check
    RUNNING --> INTERRUPTED: heartbeat older than 60 s
    COMPLETED --> [*]
    PARTIAL --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
    INTERRUPTED --> [*]

    state "QUEUED, claimed (worker_id set)" as CLAIMED
```

- **Claimed** is not a separate status. The run stays `QUEUED` but has a
  `worker_id` and a `heartbeat_at`, which is enough for recovery to treat it as
  owned by a worker.
- **Follow-up runs.** Resume and Retry failed never restart a finished run.
  They queue a new run whose `resumed_from_run_id` points at the parent and
  whose scope is only what is left (section 7).
- **PARTIAL** on a live run means Final Submit was not clicked because records
  failed, or it was clicked and reconciliation found a difference.
- **Extension runs** start as `RUNNING`, can go `RUNNING <-> PAUSED` (portal
  session expired, person paused), and are closed by the extension's
  `/finish` call or by Cancel in the web app. Recovery ignores them.

The batch has its own state machine (`APPROVED -> DRY_RUN_PASSED -> SUBMITTING
-> COMPLETED | PARTIALLY_FAILED`). A live run moves its batch to `SUBMITTING`
when it is queued; when the run ends, the batch state is derived from the
rows, never assumed (`settle_batch_status` in `runner.py`).

### What one run does

```mermaid
flowchart TD
    A[prepare: load settings and active profile, fix scope, RUNNING] --> B[launch Chromium]
    B --> C[sign in - trace paused]
    C --> D[open the sheet, page 1]
    D --> E{rows of the scope on this page}
    E -->|each row| F["read the field: if it already holds the mark, skip it; otherwise type it and read it back"]
    F --> E
    E -->|page done| G{rows left and a next page?}
    G -->|yes| H[Save & Next, prove the page advanced, checkpoint]
    H --> E
    G -->|no| I[Save & Preview]
    I --> J[check the confirmation page against approved marks]
    J -->|dry run| K[stop - Final Submit is never clicked]
    J -->|live, all clean| L[commit click marker, click Final Submit once]
    L --> M[reconcile: read the records page back]
    J -->|problems or failed rows| N[stop before Final Submit]
```

---

## 3. Job queue, heartbeats and crash recovery

`queue.py` is a small job queue built on the `automation_runs` table itself.
There is no broker: the queue is "engine runs in status `QUEUED`".

```mermaid
sequenceDiagram
    autonumber
    participant API as API route
    participant DB as automation_runs
    participant D as Dispatcher thread
    participant W as Worker thread
    participant H as Heartbeat thread

    API->>DB: INSERT run (QUEUED, priority, scheduled_for)
    Note right of DB: partial unique index - one QUEUED/RUNNING/PAUSED run per batch
    API->>D: notify()
    D->>DB: due runs: QUEUED, unclaimed, scheduled_for null or past, ORDER BY priority DESC, id ASC
    D->>DB: UPDATE SET worker_id, heartbeat_at WHERE id = ? AND status = 'QUEUED' AND worker_id = '' AND no other engine run on this sheet is claimed or RUNNING
    alt one row changed
        D->>W: start thread: runner.execute_run(id)
        W->>DB: status RUNNING
        W->>H: start
        loop every 5 s
            H->>DB: heartbeat_at = now
        end
        W->>DB: events, checkpoint, counters (as it goes)
        W->>DB: terminal status + run.finish event + audit (one commit)
        W->>D: notify() - a worker is free
    else no row changed
        Note over D: another dispatcher won, or the sheet is busy - try the next run
    end
    Note over D,DB: at start-up, then every 30 s
    D->>DB: RUNNING or claimed runs with heartbeat older than 60 s
    D->>DB: UPDATE SET status = INTERRUPTED WHERE status unchanged AND heartbeat still stale
    D->>DB: run.interrupted event (previous status, worker id, last heartbeat) + RUN_INTERRUPTED audit
```

**Dispatching.** The dispatcher thread wakes on `notify()` (a run was queued
or a worker finished) or once a second. It reads `automation_max_workers` from
the settings on every pass, so the pool size changes without a restart. It
then claims as many due runs as there are free workers.

**The claim is one conditional `UPDATE`.** It sets `worker_id` and
`heartbeat_at` only if the run is still `QUEUED`, still unclaimed, and no other
engine run on the same portal sheet is claimed or running. If the row count is
not 1, someone else won or the sheet is busy, and the dispatcher moves on.
Because the check and the write are one statement, two dispatchers (threads or
processes sharing the database) cannot start the same run, and Cancel on a
queued run uses the mirror-image `UPDATE`, so exactly one of "worker starts it"
and "cancel withdraws it" wins.

**One run per sheet, across both channels.** Two batches of one exam share a
portal sheet. Two runs saving pages of the same sheet at the same time would
post each other's rows blank and erase each other's drafts. Three rules keep
one writer per sheet:

- **Engine beside engine:** the claim refuses a second engine run on a busy
  sheet (the `_sheet_busy_clause` inside the claim's `UPDATE`). The run is not
  rejected; it simply waits in the queue.
- **Engine beside extension:** starting an engine run while a Chrome extension
  run of another batch is queued, running or paused on the same sheet is
  refused with `409` and `error_code: SHEET_BUSY`.
- **Extension beside anything:** an extension run cannot wait in a queue, so
  it is refused with `409 SHEET_BUSY` while any other run of the sheet is
  queued, running or paused.

The `SHEET_BUSY` body names the blocker (`blocking_run_id`,
`blocking_batch_id`, `blocking_channel`, `sheet`). Two runs of the same batch
are prevented by the partial unique index instead. On SQLite the database
write lock serialises the check and the insert. On PostgreSQL two requests
could both pass the check before either commits, so the cross-channel rule
is not fully race-safe there (section 13).

**Priorities and scheduling.** `POST /api/batches/{id}/runs` accepts
`priority` (higher first) and `scheduled_for` (not claimed before that time).
Follow-up runs inherit the parent's priority.

**Heartbeats.** `runner.Heartbeat` is a separate thread with its own session
that stamps `heartbeat_at` every 5 s while the run executes, so a long
Playwright wait never delays it.

**Recovery.** `recover_interrupted()` runs when the workers start and every
30 s from the dispatcher. A run counts as orphaned when it is `RUNNING`, or
`QUEUED` but claimed, and its heartbeat is missing or older than 60 s
(`STALE_AFTER`). Runs executing in this process are skipped. For each orphan:

1. A conditional `UPDATE` moves it to `INTERRUPTED` only if its status and
   stale heartbeat are unchanged, so two recovery passes cannot both act.
2. If it was a live run and its "about to click Final Submit" marker exists,
   the rows it was submitting are marked `SUBMITTED` but unconfirmed, with a
   message to reconcile. Otherwise a batch left in `SUBMITTING` goes back to
   the state it had before the run.
3. A `run.interrupted` event records the previous status, the worker id, the
   last heartbeat and whether Final Submit had been clicked, and the audit log
   gets `RUN_INTERRUPTED`.

An interrupted run is resumable from its checkpoint like any other stopped
run. A worker thread whose run is somehow still active when `execute_run`
returns is settled the same way at once (`_settle_orphan`).

**Measured.** In the benchmark's crash test the whole backend process tree was
killed during a dry run and restarted. The run was marked `INTERRUPTED` 62.6 s
and 62.0 s after the kill, and Resume completed both runs with 0 wrong and 0
missing values ([BENCHMARKS.md, section 7.8](BENCHMARKS.md#78-crash-recovery-s7)).

---

## 4. Portal profiles and locator resolution

### Profiles

A portal profile is JSON stored in `portal_profiles`; exactly one is active.
It holds URL path templates (`login`, `courses`, `entry`, `records`), an
**ordered list of locator candidates for each element** (`marks_input`,
`next_page`, `preview_submit`, ...), and flow options (`max_pages`,
`absent_value`, `page_param`). The full format is in
[`PORTAL_PROFILE_SPEC.md`](PORTAL_PROFILE_SPEC.md#1-portal-profile).

Supporting another portal is a data change: write or record a profile, test
it from the Portal profiles page (`POST /api/portal/profiles/{id}/test` runs
`diagnostics.test_profile`, which signs in, opens a sheet and reports which
candidate matched each element), and activate it.

### Resolution

`LocatorResolver.resolve(key, **variables)`:

1. **Render.** Substitute `{enrollment}` and `{portal_code}` into each
   candidate, escaped for the candidate's language: CSS string escapes inside
   quotes, CSS identifier escapes after `#` and `.`, and `concat()` for XPath
   literals that contain both quote kinds. A quote in a value cannot end the
   selector early or inject into it.
2. **Try in order.** Turn each candidate into a Playwright locator
   (`page.locator`, `get_by_role(button|link)` for `text=`, `get_by_label`,
   `get_by_placeholder`) and take the first one that matches at least one
   element. Keep polling for up to 1.5 s (`ELEMENT_WAIT_MS`) for elements a
   page renders late. A candidate that is not valid on this page is noted and
   skipped.
3. **Heal.** If the winning candidate is not the first one, that is a heal:
   the page changed but a fallback still works. It is reported once per
   element per page load (the resolver clears its "reported" set on every
   main-frame navigation), so a 126-row page does not log 126 heal events.
   Each heal becomes a `locator.healed` event with
   `{element, candidate, index, source}`, increments `run.heal_count`, and is
   merged into the profile's `heal_stats` when the run ends. The Portal
   profiles page shows those counts, so a profile whose first candidate has
   gone stale is visible.
4. **Fail clearly.** If nothing matches, `LocatorNotFound` lists every
   rendered candidate that was tried.

Probes (`exists()`, `count()`) never wait and never ask the AI healer.

### Optional AI healing, and how it avoids the wrong element

This is an optional extra. Without AI credentials it is off, and nothing
else in the engine depends on it: the profile's own fallbacks do the
healing. When credentials for the Claude API are configured and
`automation_ai_heal` is on, the resolver can ask the model for new candidates
after every candidate has failed. This is the part most likely to do damage,
so it is fenced in:

- **Only fields that are verified afterwards** may be healed by AI:
  `username_input`, `password_input`, `marks_input`, `records_marks`
  (`AI_HEALABLE_ELEMENTS`). Buttons (`login_submit`, `next_page`,
  `preview_submit`, `final_submit`) and the confirmation-page elements never
  are, because a wrong click could save or commit marks.
- **A suggestion must match exactly one element.** For a per-record element it
  must use `{enrollment}` and the element it finds must sit inside that
  record's row (`marks_input` inside `entry_row`, checked with
  `row.contains(el)` in the page). This is re-checked for every new record,
  so "the first input on the page" can never pass for every row.
- **Asked at most once per element per run**, and not at all for a
  per-record element the profile already finds for other records (then the
  element is missing for this record only, not broken).
- **Bounded.** One API call with a 20 s timeout and no retries; the run waits
  at most 25 s and never asks once Cancel was requested.
- **Still verified.** A marks field found by AI is typed into and read back
  like any other; a mismatch fails the record.

Accepted suggestions are reported with source `ai`. In the benchmark AI
healing was switched off, so all 1104 heals there came from the profiles' own
fallbacks.

---

## 5. Failure handling: retry, circuit breaker, re-login

The driver turns what it sees into one of four exceptions, and the worker
reacts to the type:

| Exception | Raised when | Worker reaction |
|---|---|---|
| `TransientPortalError` | HTTP >= 500 on a navigation, the profile's `error_page` element, a navigation timeout, `net::ERR_*` | retry with backoff; before the next attempt a recovery brings the portal back to the sheet |
| `SessionLostError` | the page lacks `session_marker` (signed out or expired) | retry; the recovery signs in again first |
| `PortalValidationError` | the portal re-rendered the page with its `validation_error` message | fail the records the message names, restore their fields, post the page again |
| `PortalError` | anything else unexpected (no entry table, sign-in rejected, page did not advance) | no retry; ends the step or the run |

### Retry with exponential backoff and full jitter

`RetryPolicy(attempts, base_ms, max_ms=8000)`. `attempts` counts every try,
including the first (default 3). After failed attempt *n* the pause is drawn
uniformly from `[0, min(max_ms, base_ms * 2^(n-1))]` ms (default base 400 ms).
Full jitter spreads the retries of concurrent workers instead of hitting a
struggling portal in lock-step.

Two kinds of step use it:

- **Navigations** (`RunExecution._navigate`): sign in, open the sheet, Save &
  Next, Save & Preview, open the records page. They retry on
  `TransientPortalError` and `SessionLostError`. Each retry logs
  `portal.transient_error` with `{attempt, error, step, delay_ms}` and counts
  in `run.retry_count`. Before each retry a recovery runs (next subsection).
  A Cancel request stops the retries.
- **Row entry** (`_process_row`): read, type, read back. It retries on
  `TransientPortalError`, `VerificationMismatch` (the field shows something
  other than what was typed) and Playwright errors, logging `row.retry`.

**Final Submit is never retried.** A repeated final submit is not known to be
idempotent on every portal (section 8).

### Recovery before a retry, on its own budget

A failed navigation leaves the browser somewhere unhelpful: on a 503 page, on
the sign-in page, or on the sheet with typed values that a reload will
discard. So `RetryPolicy.call` takes a `recover` callback that runs after the
pause and before the next attempt. In the engine that callback is
`RunExecution._recover`:

1. If the session was lost, sign in again (see "Session expiry and re-login"
   below).
2. If the failed step was a Save & Next that the portal had already accepted,
   load the page the portal redirected to and finish the step there (next
   subsection). The step is then done and is not run again.
3. Otherwise reopen the page the run was on and type again the values the
   reload discarded (`_redo_unsaved`).

The recovery is not an attempt of the step. It has its own `RetryPolicy` with
`recovery_attempts(attempts) = max(3, attempts)` tries. With the default
setting a step therefore gets 3 attempts, and each recovery between them gets
3 tries.
- A recovery try that meets another 503 logs `portal.transient_error` with an
  extra `recovery_try` field.
- A recovery try that finds the session expired again signs in again on its
  next try.
- When the recovery budget runs out, the step fails with "the portal could not
  be brought back to the sheet in N tries".

Both budgets are bounded, so a step makes at most
`attempts × (1 + recovery_attempts)` portal requests and a run always ends.

```mermaid
flowchart TD
    A["Attempt n of the step"] -->|ok| OK["Step done"]
    A -->|"503, timeout or expired session"| B{"Attempts left?"}
    B -->|no| F["Step fails with the last error"]
    B -->|yes| C["Log portal.transient_error, pause with full jitter"]
    C --> D["Recovery: own budget of max(3, attempts) tries"]
    D --> E{"Session lost?"}
    E -->|yes| G["Sign in again, log portal.relogin"]
    E -->|no| H{"Save & Next accepted before the failure?"}
    G --> H
    H -->|yes| I["Load the page the portal redirected to"]
    I -->|"it is page N+1"| OK2["Step done, page not posted again"]
    I -->|"anything else"| J
    H -->|no| J["Reopen the current page, re-type unsaved values as row.retry"]
    J --> A2["Attempt n+1"]
```

**Why it is built this way.** In the benchmark run, recovery still happened
inside the step's attempts. Reopening the sheet after a 503 could meet another
503, and a sign-in could use up an attempt. Under the tightened chaos
scenarios, that is how 5 of 27 single-batch dry runs ended FAILED (S3B, S3BX,
S8, S8X; [BENCHMARKS.md, 7.6](BENCHMARKS.md#76-failed-runs-and-their-cause)).
The separate budget, the accepted-save completion and the re-login counting
were added afterwards. They are covered by these sections of
`backend/test_engine_unit.py`, which script those fault sequences on the
fixture portal:
- `retry_policy_recovery`
- `driver_finishes_an_accepted_save`
- `recovery_has_its_own_budget`
- `every_sign_in_is_a_counted_relogin`

The benchmark has not been re-run since.

### A page the portal already accepted is not posted again

Save & Next is a form POST that the portal answers with a redirect to the next
page. If the POST was accepted but loading the next page failed (a 503, a
timeout, an expired session), the page is already saved. Posting it again
costs two or three portal requests per attempt and gives a struggling portal
more chances to fail. That was observation 2 of the benchmark.

The driver tells the two cases apart from the browser's own network events:

1. **Track the redirect.** Playwright reports every hop of a redirect chain as
   a request with `redirected_from`, before any of them is answered.
   `PortalDriver._on_request` remembers the first redirect target of a POST in
   the main frame. So the target is known even when loading it later fails.
2. **Record an accepted save.** When `save_and_next()` fails with a transient
   or session error and that target is an entry page of the sheet that is
   open, the driver stores an `AcceptedSave`: the target URL, the saved page
   number, the page count and a fingerprint of the entry table.
3. **Finish it during recovery.** `complete_interrupted_save()` loads that URL
   (after signing in, if needed). It accepts the result only if it proves to
   be the next page: the page indicator reads N+1, or, without an indicator,
   the entry table changed. A validation message or any other page falls back
   to the normal path: reopen the page and save again.

The `portal.page` event of the new page then carries
`resumed_after_error: true` and says that the previous page was not saved
again.

### Circuit breaker

`CircuitBreaker(threshold)` counts consecutive record failures; any success
resets it. At the threshold (default 5) the page walk stops with
`run.circuit_open`. The worker then tries once to save the page it is on (only
if every unsaved value is still in its field), so the work done is kept, and
the run ends `FAILED` with the remaining records untouched and a checkpoint to
resume from. The point is to stop a systematic problem (a stale profile, a
portal that rejects every value) after a handful of records instead of
damaging the whole sheet.

### Session expiry and re-login

When a navigation finds the session gone (no `session_marker` on the page),
the recovery signs in again before anything else. `_sign_in_again` calls
`driver.login()`. As soon as the sign-in succeeds, it adds 1 to
`run.relogin_count` and logs `portal.relogin` with `{page, unsaved, step}`.
Because the count happens right away, a re-login is never lost when the
reload after it fails and is retried. Every sign-in after the first is
counted. (In the benchmark data, which predates this, 60 `portal.relogin`
events were logged for 65 expired sessions.)

Then the page the run was on is reopened (same sheet, same page number), and
`_redo_unsaved()` goes through every value typed on that page but not yet
saved. The reload has discarded them, so each one is:
1. read back first, and skipped if the portal already shows it;
2. typed again and verified;
3. logged as `row.retry` with the reason.

The same "reopen and re-type unsaved values" path runs after a transient
error, because reopening the page also discards what was typed on it.

An example from a dry run against the mock portal in chaos mode, with a
session limited to 12 requests: the session expired while the engine was
opening the confirmation page from page 6, with one value typed but not yet
saved. The run logged `portal.relogin` with
`{"page": 6, "unsaved": 1, "step": "open the confirmation page"}`, then one
`row.retry` with `{"attempt": 2, "error": "the portal session expired"}`. It
completed with all 126 records entered. The step timeline on the run page
shows the re-login nested under the step it interrupted, here Save & Preview
([screenshot](images/run-page-dry-run.png)).

**Credentials never reach the trace.** `login()` pauses Playwright tracing
before it opens the sign-in page and starts a new trace chunk only after the
session exists. A full `tracing.stop()` is used rather than `stop_chunk()`,
because Playwright copies the whole network log into every chunk and the
posted login form would otherwise appear in the next one. The chunks are
merged into one `trace.zip` at the end, with a marker entry; traces without
the marker (written before this design) are deleted by the retention job.

### A rejected page

If Save & Next or Save & Preview comes back with the portal's validation
message, the worker looks for the enrollment numbers of this page's unsaved
records in the message. Each one named is failed (`row.fail` with stage
`validation`), its field is put back to the value the portal showed before,
and the page is posted again without it. If the message names none of them,
the run stops. A rejected page is never mistaken for a saved one.

**Restoring a field can fail too.** If a failed record's field cannot be put
back to its previous value, the page is marked dirty and the run stops before
anything else is saved, so a wrong value is never posted.

---

## 6. Walking a paginated sheet

`RunExecution._walk_pages()`:

1. Read the page indicator (`Page 2 of 6`, or the driver's own count when
   the portal shows none) and log `portal.page` with `{page, of}`.
2. Find which of the remaining scope rows this page lists (`entry_row`; until
   `entry_row` has matched once, the marks field itself also counts, so a
   drifted row locator does not make every record look absent).
3. **Reschedule** the scope so these rows come right after the rows already
   processed (`_schedule`). `scope_row_ids` is kept in processing order, which
   is what makes `checkpoint_index` a prefix of finished work.
4. Process each row (section 7). Stop early on Cancel or an open circuit.
5. If rows remain and the profile finds `next_page`, save with **Save &
   Next** and **prove the page advanced**: with an indicator the new page
   must be exactly the old one plus 1; without one, the entry table's text
   must have changed. Otherwise the save raises instead of being trusted.
6. After the last page, rows the sheet never listed are `row.skip`
   ("not present on the portal sheet"). If the walk hit `flow.max_pages`
   first, the rows not reached fail with stage `page_limit` instead.

If every record of the scope is missing from the sheet, the run fails with a
message pointing at the sheet code and the `entry_row` locator.

---

## 7. Idempotency, checkpoints and resume

### Read before write

For every record the worker reads the field first. If the portal already
shows the intended value (`same_mark`: `15` equals `15.0`, `ab` equals `AB`),
the record is logged `row.already_done` and left alone. Otherwise it types,
reads back and compares. A value is never assumed to be there because it was
typed.

This is what makes a run safe to repeat. A live run after a dry run types
nothing, because the dry run left every value on the portal as a draft; the
live run only verifies (S1 in the benchmark: 2 ms per record, 5.88 s for 126
records).

### The checkpoint counts only durable work

`run.checkpoint_index` is the length of the prefix of `scope_row_ids` that is
finished **and durable**. A typed value is not durable until its page is
saved, so while anything typed on the current page is unsaved, the checkpoint
does not move. When the page is saved, it jumps to the number of records
processed. A resume can therefore never skip a value that was typed but lost.

### Resume and retry

- **Resume** (`POST /api/runs/{id}/resume`) queues a child run whose scope is
  `scope_row_ids[checkpoint_index:]`. Records before the checkpoint are not
  revisited. Records after it that the portal already holds are verified in
  place by the read-before-write rule, not typed again.
- **Retry failed** (`POST /api/runs/{id}/retry-failed`) queues a child run
  scoped to the records whose current status is `FAILED`.
- Both are refused for extension runs (the engine would submit with nobody
  present), for runs already continued by a follow-up, while another run on
  the batch is active, and for batches that are rejected or already
  completed. The same rule (`follow_up_problem`) sets the `can_resume` and
  `can_retry` flags, so the web app never offers a button the API would
  refuse.

**Measured.** After a crash at record 63 of a 25-row-per-page dry run, the
checkpoint was 50 (two saved pages). The resumed run re-entered the 14 values
lost with the browser and the 62 never typed, typed again 0 values the portal
already held, and completed with 0 wrong and 0 missing
([BENCHMARKS.md, section 7.8](BENCHMARKS.md#78-crash-recovery-s7)).

### Cancel

Cancel sets `cancel_requested`. The worker reads the flag from a fresh session
between records, inside retry loops, and right before preview and before
Final Submit. On cancel it puts back a field it was in the middle of typing,
saves the current page once if every unsaved value is still in place, and
ends `CANCELLED` with a resumable checkpoint. A queued run nobody has claimed
is withdrawn at once; a run whose worker is already dead (stale heartbeat) is
closed directly instead of waiting for a worker that will never read the flag.

---

## 8. Before and after Final Submit

### The confirmation-page check

Every run, dry or live, ends with Save & Preview. The worker then reads the
confirmation page and compares it with what may be committed
(`_check_confirmation`):

- every record this run typed must be listed with its value;
- any other listed record must carry the approved value of this batch, of
  another approved batch for the same sheet, or the value the portal already
  has on record (read from the records page in a second tab, so the
  confirmation page stays open);
- the count of listed rows (`confirm_rows`) must be fully explained.

Anything else (an unapproved draft, a different value, a row nobody knows) is
a problem. The `portal.preview` event carries
`{listed, approved, own, other_batches, on_record, unknown, problems}`.

- **Dry run:** stops here. Final Submit is never clicked; the values stay on
  the portal as drafts. `run.dry_stop` is logged.
- **Live run with problems:** `FAILED`, Final Submit not clicked.
- **Live run with failed records:** `PARTIAL`, Final Submit not clicked, so a
  sheet is never committed with holes in it.
- **Live run, all clean:** submit.

### Submitting exactly once

1. A `portal.submit` event with `meta.stage = "click"` and the row ids is
   **committed before the click**. Whatever happens next (the browser dies,
   the process is killed) the run can never be mistaken for one that
   submitted nothing; recovery sees the marker.
2. Final Submit is clicked once. It is not retried.
3. If the portal confirms, the reference number is stored, the rows become
   `SUBMITTED` and confirmed, and `portal.submit` with `stage = "done"` is
   logged.
4. If the click raised or no success banner appeared, the outcome is
   **unknown**, not failed: the rows are marked `SUBMITTED` but unconfirmed,
   `portal.submit` with `stage = "unknown"` is logged, and reconciliation runs
   at once to settle it from the portal's own records.

### Reconciliation

With `automation_reconcile` on (default), the worker opens the portal's
records page after submitting and reads every submitted record back:

- same value: confirmed (`portal_confirmed = true`);
- missing, or a different value: the row is marked `FAILED` with the expected
  and found values (`row.fail`, stage `reconcile`), the run becomes `PARTIAL`,
  and Retry failed can enter it again.

The result is stored as `run.reconciliation`
`{checked, matched, mismatched[], missing[], at}`, logged as `run.reconcile`,
and audited. `POST /api/runs/{id}/reconcile` re-reads the portal later with a
fresh browser, for example after someone changed marks on the portal by hand.

In the benchmark, 22 live runs reconciled 2772 records: 2772 matched and 0
mismatched.

---

## 9. Telemetry, events and artifacts

### Run fields

| Field | Meaning |
|---|---|
| `status`, `mode`, `channel` | lifecycle (section 2); `engine` or `extension` |
| `total_rows`, `processed_rows`, `checkpoint_index`, `scope_row_ids` | progress and resume point |
| `success_count`, `failure_count`, `skipped_count`, `already_done_count` | outcomes |
| `retry_count`, `heal_count`, `relogin_count`, `page_count` | resilience counters |
| `duration_ms`, `avg_row_ms`, `p95_row_ms` | timing. Row latency covers find, type and read back (dry) or read back only (verified rows); the evidence screenshot is excluded. p95 is nearest-rank |
| `worker_id`, `heartbeat_at` | queue ownership (`host:pid:run_id`) |
| `priority`, `scheduled_for` | queue order |
| `profile_id`, `profile_name` | the profile the run used |
| `trace_file`, `video_file` | artifacts, when recorded |
| `reconciliation` | read-back result (section 8) |
| `portal_reference` | the portal's acknowledgement number |
| `resumed_from_run_id` | parent of a follow-up run |

`GET /api/runs/{id}/metrics` returns `{duration_ms, avg_row_ms, p95_row_ms,
rows_per_minute, retries, heals, relogins, pages, timeline[]}`, where
`rows_per_minute = processed_rows * 60000 / duration_ms` and the timeline has
one entry per event (`seq, action, duration_ms, status`). The web app's run
page draws its step timeline from the events it already streams and uses this
`timeline` only as a fallback. `GET /api/automation/overview` aggregates the
worker pool (`max, busy, queued`) and totals across runs for the console.

### Events

Every step is an `automation_events` row: `sequence` (unique per run),
`action`, `status` (`INFO`, `SUCCESS`, `WARNING`, `FAILED`), `message`,
optional `screenshot`, `duration_ms`, `attempt`, `meta` (JSON), and
`batch_row_id` for record events. Sequence numbers are unique per run by a
database index, so stream cursors (`sequence > n`) can never skip an event.

The vocabulary (shared with the extension):

| Group | Actions |
|---|---|
| Run | `run.queued`, `run.start`, `run.dry_stop`, `run.circuit_open`, `run.cancelled`, `run.error`, `run.reconcile`, `run.finish`, `run.interrupted`; extension only: `run.paused`, `run.pause_detail`, `run.resumed` |
| Browser and portal | `browser.launch`, `portal.login`, `portal.relogin`, `portal.open_entry`, `portal.page`, `portal.transient_error`, `portal.preview`, `portal.submit` |
| Records | `row.fill`, `row.already_done`, `row.skip`, `row.fail`, `row.retry` |
| Locators | `locator.healed` |

The `meta` of each event, as the engine writes it:

| Event | `meta` |
|---|---|
| `run.queued` | `{priority, scheduled_for}` |
| `run.start` | engine: `{profile_id, profile_version, retry_attempts, recovery_attempts, circuit_breaker}`; extension: `{profile_id, profile_version, portal_url}` |
| `portal.page` | `{page, of}`; plus `resumed_after_error: true` when the previous page's save was finished without posting it again; plus `limit` on the warning logged at `flow.max_pages` |
| `locator.healed` | `{element, candidate, index, source}`; `source` is `profile` or `ai` (the extension sends the first three) |
| `portal.transient_error` | `{attempt, error, step, delay_ms}`; plus `recovery_try` when the failure happened while getting back to the sheet |
| `portal.relogin` | `{page, unsaved, step}` |
| `row.retry` | `{attempt, error}` |
| `row.fail` | `{stage: "validation", error}`, `{stage: "page_limit", limit}` or `{stage: "reconcile", expected, found}` |
| `run.circuit_open` | `{consecutive_failures, threshold, remaining}` |
| `portal.preview` | `{listed, approved, own, other_batches, on_record, unknown, problems}` |
| `portal.submit` | `{stage: "click", row_ids, other_row_ids}`, committed before the click; then `{stage: "done", reference, submitted, other_batches}` or `{stage: "unknown", error, rows}` |
| `run.reconcile` | `{checked, matched, mismatched, missing}` (counts; the lists are on `run.reconciliation`) |
| `run.interrupted` | `{previous_status, worker_id, last_heartbeat, final_submit_clicked}` |
| `run.finish` | `{retries, heals, relogins, pages, avg_row_ms, p95_row_ms, run_duration_ms, batch_status}` |

`run.retry_count` counts `portal.transient_error` (step retries and recovery
tries) plus `row.retry`. Summary events (`run.start`, `run.dry_stop`,
`run.finish`) have `duration_ms = 0` so they do not stretch the step
timeline.

One real dry run against the chaos-mode mock portal produced 175 events. The
settings were 126 records, 25 rows per page, dynamic ids, CSRF, 20-120 ms
latency, a 12-request session and an 8% 503 rate (which did not fire in this
run). In order of first appearance:

```
run.queued          INFO     x1
run.start           INFO     x1
browser.launch      SUCCESS  x1
locator.healed      WARNING  x33   {"element": "username_input", "candidate": "label=User ID", "index": 2, "source": "profile"}
portal.login        SUCCESS  x1
portal.open_entry   SUCCESS  x1
portal.page         INFO     x6    {"page": 1, "of": 6}
row.fill            SUCCESS  x126
portal.relogin      WARNING  x1    {"page": 6, "unsaved": 1, "step": "open the confirmation page"}
row.retry           WARNING  x1    {"attempt": 2, "error": "the portal session expired"}
portal.preview      SUCCESS  x1    {"listed": 126, "approved": 126, "own": 126, "other_batches": 0, "on_record": 0, "unknown": 0, "problems": []}
run.dry_stop        SUCCESS  x1
run.finish          INFO     x1    {"retries": 1, "heals": 33, "relogins": 1, "pages": 6, ...}
```

### Artifacts

Each run gets a folder `ARTIFACTS_DIR/screenshots/run-<id>/`:

| File | When |
|---|---|
| `001-login.png`, `002-entry-page.png` | every run |
| `NNN-<enrollment>.png` | every record that was typed (viewport only) |
| `page-NN.png` | each page after the first |
| `900-confirmation.png` | the confirmation page |
| `901-success.png` | live runs, after Final Submit |
| `trace.zip` | `automation_trace` on: Playwright trace (open with `npx playwright show-trace` or trace.playwright.dev) |
| `video.webm` | `automation_video` on |

All are served only through authenticated endpoints:
- **Screenshots** (`GET /api/runs/{id}/artifacts/{file}.png`) need a
  signed-in user. The name is reduced to a bare `.png` basename, so no path can
  escape the run's folder.
- **`trace.zip` and `video.webm`** (`/trace`, `/video`) go only to exam-cell
  admins, heads of department and the person who started the run
  (`serializers.artifact_access_problem`; anyone else gets 403). A trace
  replays every portal page the run saw, with marks, names and the network
  log.

Retention (`prune_artifacts`, after every run) keeps `trace.zip` and
`video.webm` only in the newest `automation_artifact_keep_runs` run folders
(default 30). Screenshots and database rows are kept.

**Cost of tracing, measured.** With tracing on, the 126-record baseline dry
run took 35.1 s instead of 15.55 s and wrote about 48 MB of trace
([BENCHMARKS.md, section 7.3](BENCHMARKS.md#73-cost-of-tracing-s1t-against-s1)).
Tracing is on by default because it is the best debugging aid; turn it off
for bulk runs.

---

## 10. Live progress over Server-Sent Events

The run page follows a run with `EventSource`, which cannot send an
`Authorization` header. Putting the 12-hour session token in a URL would leave
a working API token in proxy logs and browser history, so:

1. The page asks `POST /api/runs/{id}/stream-token` for a ticket that opens
   **only this run's stream**, for 120 s, and stops working if the account is
   deactivated or its password changes.
2. It opens `GET /api/runs/{id}/stream?st=<ticket>`. The session token in
   `?token=` is refused with 401.
3. The server polls the database every 0.5 s and sends `event: run` when the
   run changed, `event: log` for each new event (with `id:` = its sequence),
   and `event: end` when the run is finished. It sends `retry: 3000`, a
   heartbeat comment every 15 s, re-checks the account every 20 s (ending
   with `reason: "unauthorized"` if access was lost), and closes after 30
   minutes so the client reconnects with a fresh ticket.
4. On reconnect, the stream resumes after the higher of `Last-Event-ID` and
   `?after=`, so no event is sent twice.

The run row is read before its events, and the engine commits a terminal
status together with its last events, so once a client sees a finished run
it has every event.

---

## 11. Settings

Exam cell admins change these on the Settings page (Automation engine card);
every change is audited. Ranges are enforced by the backend.

| Setting | Default | Range | Effect |
|---|---|---|---|
| `automation_max_workers` | 2 | 1-8 | concurrent engine runs (read on every dispatcher pass) |
| `automation_retry_attempts` | 3 | 1-10 | tries per step, including the first |
| `automation_backoff_ms` | 400 | 0-30000 | backoff base |
| `automation_circuit_breaker` | 5 | 1-1000 | consecutive record failures that stop a run |
| `automation_action_timeout_ms` | 15000 | 1000-120000 | Playwright action and navigation timeout |
| `automation_type_delay_ms` | 0 | 0-500 | per-keystroke delay; 0 sets the value at once |
| `automation_trace` | on | | Playwright trace per run |
| `automation_video` | off | | video per run |
| `automation_reconcile` | on | | read the records page back after a live submit |
| `automation_ai_heal` | on | | optional: ask the configured AI model when every candidate fails. Does nothing unless AI credentials are set, which the project does not need |
| `automation_artifact_keep_runs` | 30 | 1-10000 | newest run folders that keep trace and video |
| `portal_headless` | on | | headless Chromium; off shows the browser and slows actions to 120 ms |
| `require_dry_run` | on | | a live run needs a completed dry run with no failures |

---

## 12. Design decisions and trade-offs

**Playwright, through its sync API, in worker threads.** Playwright
auto-waits for elements, has first-class locators by role, label and text
(which is what makes `text=` and `label=` fallbacks practical), and records
traces and video. The sync API keeps a run's code linear and readable, but it
cannot run inside FastAPI's event loop, so each run gets a thread. The cost:
every worker shares one Python process. With 4 batches queued, the makespan
fell from 63.23 s (1 worker) to 40.68 s (2) and 29.19 s (4), a speed-up of
2.17 with 4 workers, and per-run time grew as workers were added
([BENCHMARKS.md, 7.7](BENCHMARKS.md#77-worker-pool-s6)).

**A database-backed queue instead of Celery or RQ.** Runs already had to be
durable rows with status, scope, checkpoint and events, because the web app,
the audit trail and resume all read them. Making the queue "the `QUEUED` rows"
added no new state to keep consistent and no broker to deploy and monitor.
Atomic conditional `UPDATE`s give safe claims, and heartbeats give crash
detection that a broker's acknowledgement would not (a broker knows a task
was taken, not that the browser behind it is still alive). The trade-offs: up
to 1 s dispatch latency (measured queue wait: median 19 ms, at most 219 ms,
because `notify()` usually wakes the dispatcher at once), polling instead of
push, and it has only been run in one process on SQLite.

**The profile is data, shared by both clients.** The engine and the
extension read the same JSON, use the same candidate syntax and report heals
in the same event format. A recorded profile from the extension's Teach mode
runs on the engine after an admin tests and activates it.

**Verify everything; never trust typing.** Every value is read back after
typing, every page save is checked to have advanced, and the confirmation
page is checked before Final Submit. This costs a few milliseconds per record
and is what lets resume, retry and live-after-dry runs be idempotent.

**The checkpoint is conservative.** It only moves over saved work. A crash
can cost the current unsaved page (14 rows in the benchmark's 25-row case),
but can never skip a record.

**Final Submit is special.** It is never retried, never reachable by AI
healing, preceded by a committed marker, and an error after the click is
"outcome unknown" settled by reading the portal, not "failed".

**Live progress by SSE, not WebSockets.** The data flows one way, SSE
reconnects and resumes on its own (`Last-Event-ID`), and it goes through
ordinary HTTP proxies. The cost is one short database poll per open stream
every 0.5 s.

**Circuit breaker on records, retry budget per step, recovery budget per
retry.** Retries handle a portal that is briefly unwell; the breaker handles
a profile or portal that is wrong. Without the breaker a stale `marks_input`
locator would fail every record of a 126-row sheet, each after its full retry
budget. Recovery (sign in again, reopen the sheet, finish an accepted save)
has its own budget, so a portal that fails several requests in a row cannot
use up a step's attempts on reloads. The cost is more requests per step in the
worst case. It is still bounded: `attempts × (1 + max(3, attempts))`.

**One writer per portal sheet, whichever client it is.** Engine runs on one
sheet queue behind each other; a Chrome extension run cannot queue, so it is
refused while the sheet is in use, and an engine run is refused while an
extension run holds the sheet. Both refusals are a `409 SHEET_BUSY` that names
the blocking run, so the web app and the extension can say who has the sheet
instead of failing later with erased drafts.

---

## 13. Known limitations

These are real. Most were found by the benchmark or the integration review.

- **Tested against the bundled mock portal only.** The mock imitates a
  legacy portal (server-rendered pages, sessions, drafts, a two-step submit)
  and injects faults on demand, but no real university portal has been
  driven. The benchmark figures describe the engine on localhost.
- **The benchmark predates the recovery fixes and was not re-run.** Its 5
  FAILED dry runs (S3B, S3BX, S8, S8X) came from recovery using up a step's
  attempts, which section 5 now prevents. The fixes are proven by scripted
  unit tests on the fixture portal, not yet by a new chaos benchmark. Until a
  re-run with `--compare` exists, the benchmark's failure figures describe
  the old engine and no "after" figure should be quoted.
- **Interrupted runs are detected 60-90 s after the last heartbeat**
  (60 s stale cut-off plus a 30 s sweep). The start-up sweep cannot catch a
  run killed moments before the restart, because its heartbeat is still
  fresh. This is unchanged since the benchmark (observation 3).
- **One process, SQLite.** The worker pool scales sub-linearly in one
  process. The queue has not been tested with several backend processes or on
  PostgreSQL. The claims are single conditional `UPDATE`s and should be safe
  there, but the cross-channel sheet rule (section 3) is a check followed by
  an insert. That pair is serialised by SQLite's write lock and is not fully
  race-safe on PostgreSQL.
- **A crash loses the unsaved page.** Up to one page of typing, or all typing
  on a single-page sheet (the portal keeps values only on save).
- **No rollback after Final Submit.** Reconciliation detects differences; it
  cannot undo a commit.
- **Final Submit commits the whole sheet.** Approved drafts of other batches
  on the same sheet are committed with it. The confirmation check allows only
  approved values, and those batches are updated too, but it is a property of
  the portal model worth knowing.
- **The extension's handling of a busy sheet is plain.** It shows a
  `SHEET_BUSY` refusal as an ordinary error message, without a link to the
  blocking run. On a per-batch 409 that names an engine run, it offers
  "Close run #N", which the backend refuses because that run is not an
  extension run. Nothing is written in either case; it is a confusing
  message, not a data risk.
- **The clean-dry-run rule exists twice.** `serializers.is_clean_dry_run`
  (which gates the live run) and `runner.pre_run_batch_status` (which
  restores a batch's state) each encode "a completed, full dry run with no
  failed or skipped records". A change to one must be made to the other.
- **AI healing is not benchmarked.** It is covered by unit tests with a stub;
  no benchmark run used a model, and the project runs without one.

---

## 14. How it is tested

| Suite | Checks | Needs |
|---|---|---|
| `backend/test_engine_unit.py` | 318 | nothing running: a throwaway database (`ENGINE_TEST_DIR`) and a fixture portal on 127.0.0.1:8202 with scripted faults (paginated pages, drafts, validation, 503 pages, expired sessions, dynamic ids, accepted saves whose next page fails) |
| `backend/test_api_guards.py` | 149 | nothing running: the FastAPI app in-process (`API_TEST_DIR`); run lifecycle rules, concurrent starts, `SHEET_BUSY`, stream tokens, trace/video access, secret masking |
| `mock-portal/test_mock_portal.py` | 89 | nothing running (`PORTAL_TEST_DIR`): the chaos portal itself |
| `backend/test_automation_api.py` | 143 | backend on 8000 + mock portal on 9000: profiles, queue, priorities, scheduling, stream, telemetry, reconciliation, extension v2 endpoints |
| `backend/test_automation_api.py --interrupt-prepare` / `--interrupt-check` | 1 + 7 | the same stack: fakes a dead worker in the database (heartbeat 10 minutes old), waits for the sweep, then checks the INTERRUPTED run and its resume |
| `extension/test_extension_units.py`, `test_extension_e2e.py`, `test_extension_v2.py` | 185, 11, 27 | the Chrome extension: units with in-test servers; e2e and v2 against the running stack |
| `backend/bench_automation.py` | benchmark | starts its own stack; see [BENCHMARKS.md](BENCHMARKS.md) |

The counts are from the last integration pass, which ran every suite on a
fresh stack in the same order as `.github/workflows/ci.yml`. It also covered
the other backend
suites (`test_end_to_end.py` 53, `test_recovery_and_reports.py` 29,
`test_extension_api.py` 17, `test_rules_and_reports.py` 20) and the web app.
The server logs of that pass had 0 tracebacks, 0 ERROR lines and 0 HTTP 500
responses.

How chaos is tested: the mock portal's chaos mode (`POST /__dev/chaos`) sets
pagination, latency, a 503 rate, a session lifetime in requests, random ids
and names on every page load, and CSRF tokens, all from a seed so a failing
run can be replayed. The engine unit suite uses its own fixture portal for
exact, scripted faults (a 503 on the third save, a session that dies on page
2, a field that refuses a value), and the benchmark checks every run with an
independent HTTP reader that compares the portal's values with the
spreadsheet without going through the engine.
