# Portal Profile & Automation Contract (v2)

This is the single contract shared by the server-side Playwright engine
(`backend/app/automation/`), the Chrome extension (`extension/`), the mock
portal (`mock-portal/`) and the web app (`frontend/`). If code disagrees with
this file, the code is wrong.

---

## 1. Portal profile

A **portal profile** describes how to drive one examination portal. It is stored
in the `portal_profiles` table (`spec` column, JSON) and exactly one profile is
active at a time. When no profile row exists, the engine seeds the **builtin**
profile below (source `builtin`) from `app/automation/profiles.py`.

```json
{
  "schema": 2,
  "name": "Bundled examination portal",
  "origin": "http://localhost:9000",
  "paths": {
    "login": "/login",
    "courses": "/courses",
    "entry": "/entry/{portal_code}",
    "records": "/records/{portal_code}"
  },
  "elements": {
    "username_input":   ["#username", "input[name='username']", "label=User ID"],
    "password_input":   ["#password", "input[type='password']", "label=Password"],
    "login_submit":     ["#btn-login", "text=Sign In", "button[type='submit']"],
    "login_error":      [".portal-error"],
    "session_marker":   ["#session-user", "xpath=//span[contains(normalize-space(.), 'Logged in as')]"],
    "entry_table":      ["#marks-table", "table.grid"],
    "entry_row":        ["tr[data-enrollment='{enrollment}']",
                         "xpath=//tr[td[normalize-space()='{enrollment}']]"],
    "marks_input":      ["input[name='marks_{enrollment}']",
                         "#marks_{enrollment}",
                         "tr[data-enrollment='{enrollment}'] input[type='text']",
                         "xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']"],
    "next_page":        ["#btn-save-next", "text=Save & Next"],
    "page_indicator":   ["#page-indicator"],
    "preview_submit":   ["#btn-preview", "text=Save & Preview"],
    "final_submit":     ["#btn-final-submit", "text=Final Submit"],
    "confirm_table":    ["#confirm-table"],
    "confirm_row":      ["#confirm-table tr[data-enrollment='{enrollment}']",
                         "#confirm-table tr:has(> td:text-is('{enrollment}'))"],
    "confirm_marks":    ["#confirm-table tr[data-enrollment='{enrollment}'] > td:last-child",
                         "#confirm-table tr:has(> td:text-is('{enrollment}')) > td:last-child"],
    "confirm_rows":     ["#confirm-table tr:has(> td)"],
    "success_banner":   ["#submission-success"],
    "reference_number": ["#reference-number"],
    "validation_error": ["#portal-validation-error"],
    "records_row":      ["#records-table tr[data-enrollment='{enrollment}']",
                         "xpath=//table[@id='records-table']//tr[td[normalize-space()='{enrollment}']]"],
    "records_marks":    ["#records-table tr[data-enrollment='{enrollment}'] td.marks",
                         "xpath=//table[@id='records-table']//tr[td[normalize-space()='{enrollment}']]/td[4]"],
    "error_page":       ["#portal-server-error", "text=Service Temporarily Unavailable"]
  },
  "flow": {
    "pagination": "auto",
    "absent_value": "AB",
    "max_pages": 50
  }
}
```

### 1.1 Element keys

| Key | Required | Meaning |
|---|---|---|
| `username_input`, `password_input`, `login_submit` | yes | Sign-in form |
| `login_error` | no | Present after a rejected sign-in |
| `session_marker` | yes | Present on every page while signed in. Its absence on an entry page means the session expired |
| `entry_table` | yes | Present on a marks entry page |
| `entry_row` | yes | The row for one enrollment (template) |
| `marks_input` | yes | The marks field for one enrollment (template) |
| `next_page` | no | Saves the current page and goes to the next one. Absent on the last page or on a single-page sheet |
| `page_indicator` | no | Text like `Page 2 of 3` |
| `preview_submit` | yes | Saves the (last) page and shows the confirmation page |
| `final_submit` | yes | Commits the sheet. **The extension never clicks this.** |
| `confirm_table`, `success_banner`, `reference_number`, `validation_error` | mixed | Outcome detection |
| `confirm_row`, `confirm_marks` | no | Row / marks cell of one enrollment on the confirmation page (template). The engine reads every value here before Final Submit and does not click it if a value is missing or differs from the approved marks (or the portal's own record) |
| `confirm_rows` | no | Every entry row of the confirmation table (not the header), to find rows no batch accounts for |
| `records_row`, `records_marks` | no | Read-back for post-submit reconciliation |
| `error_page` | no | Transient server error page; triggers retry with backoff |
| `sheet_code` | no | Extension only: an element whose text names the open sheet (matched as a whole word). Used to verify the sheet when the address does not carry the portal code |

Unknown keys are kept and ignored. A missing required key falls back to the
builtin candidates. When a profile has no `confirm_row` / `confirm_marks` /
`confirm_rows`, they are derived from its `confirm_table` (one row per entry,
marks in the last cell).

`paths.entry` may carry the portal code in the path (`/entry/{portal_code}`)
or in the query string (`/marks/entry.aspx?sheet={portal_code}`). The
extension checks the open sheet by that address first, then by `sheet_code`;
a sheet it cannot verify needs the person's confirmation before filling.

### 1.2 Locator candidate syntax

Each element is an **ordered list** of candidates. The first candidate that
resolves wins. Using any candidate other than the first is a **heal** and is
reported (event `locator.healed`, counted in `run.heal_count`, and added to the
profile's `heal_stats`).

| Form | Meaning | Engine (Playwright) | Extension (DOM) |
|---|---|---|---|
| `#id`, `tr[x='y'] input`, ... | CSS (default) | `page.locator(css)` | `querySelector` |
| `xpath=//...` | XPath 1.0 | `page.locator("xpath=...")` | `document.evaluate` |
| `text=Save & Next` | Clickable element (button, link, `input[type=submit|button]`) whose visible text or value equals the text, case-insensitive, whitespace-collapsed | `get_by_role(button/link, name=..., exact=False)` then `input[value=...]` | scan `button,a,input[type=submit],input[type=button]` |
| `label=User ID` | Form control associated with a `<label>` with that text | `get_by_label(...)` | `label` -> `for` / nested control |
| `placeholder=...` | Input with that placeholder | `get_by_placeholder(...)` | `[placeholder=...]` |

Templates: `{enrollment}` and `{portal_code}` are substituted before
resolution. Values are escaped for CSS (`'` -> `\'`) and XPath (`concat()` when
the value has a quote). A candidate resolves if it matches **at least one
attached element**; the first match is used.

### 1.3 Legacy overrides

The old `portal_selectors` setting (`{"MARKS_INPUT": "input[name='m_{enrollment}']"}`)
still works: each entry is prepended to the matching element's candidate list
(`MARKS_INPUT` -> `marks_input`, `PREVIEW_SUBMIT` -> `preview_submit`, ...).

---

## 2. Mock portal behaviour (port 9000)

Default behaviour is unchanged from v1 (one page, stable ids) so old tests
pass. Everything else is switched on through **chaos mode**.

### 2.1 Pagination

`GET /entry/{code}?page=N` (1-based). With `page_size > 0`, each page shows that
many rows and:

- `#page-indicator` reads `Page N of M`.
- The form posts to `/entry/{code}/save?page=N` when `#btn-save-next`
  ("Save & Next") is clicked. The server stores the page's values as **drafts**
  and redirects to `?page=N+1`. `#btn-save-next` is absent on the last page.
- `#btn-preview` ("Save & Preview") is on **every** page. It saves the current
  page's drafts, then renders the confirmation page with **all** drafts of the
  sheet (`#confirm-table`), not just this page.
- An input shows its draft if one exists, otherwise its recorded mark.
- With `page_size == 0` everything is on one page and the v1 form works as before
  (preview posts all rows; drafts are still stored).

### 2.2 Chaos mode

`GET /__dev/chaos` returns the config. `POST /__dev/chaos` (header
`X-Sync-Token: <PORTAL_SYNC_TOKEN>`) merges a JSON body into it.
`POST /__dev/chaos/reset` restores defaults. Also settable at start-up via env
`PORTAL_CHAOS` (JSON).

| Field | Default | Effect |
|---|---|---|
| `page_size` | `0` | Rows per entry page (0 = all) |
| `latency_ms` | `[0, 0]` | Random delay per request, min/max ms |
| `error_rate` | `0.0` | Probability a GET entry / POST save / POST preview returns **HTTP 503** with `#portal-server-error` |
| `session_ttl_requests` | `0` | After this many authenticated requests the session expires and the next request redirects to `/login?expired=1` (0 = never) |
| `dynamic_ids` | `false` | On the **login and entry pages only**, buttons, inputs and the entry table get random ids/names per page load (`#btn-preview-k3j9`, `name="f_<hash>"`; the server maps them back on POST), and entry `tr` rows lose `data-enrollment`. Visible text and `value`s, the enrollment cell text, `<label>`s, CSS classes, `#session-user`, and every id on the confirm/success/records pages stay. The builtin profile's fallback candidates must still work |
| `csrf` | `false` | Forms carry a hidden `csrf_token`; a POST without the session's token gets 403 |
| `seed` | `null` | Seed for the random generator (reproducible benchmarks) |

`GET /__dev/stats` returns counters `{requests, errors_injected, sessions_expired, saves, previews, submits}`; `POST /__dev/stats/reset` zeroes them. Both are guarded by the same token.

`GET /records/{code}`: each row is `tr[data-enrollment]` with `td.marks`.

---

## 3. Backend API (new in v2)

All routes return the standard envelope on error. `admin` = exam cell admin,
`manager` = admin or HOD.

### 3.1 Portal profiles — `app/routers/profiles.py`, prefix `/api/portal/profiles`

| Method & path | Who | Body / result |
|---|---|---|
| `GET /` | any | `[ProfileOut]` |
| `GET /active` | any | `ProfileOut` (seeds builtin if none) |
| `GET /{id}` | any | `ProfileOut` |
| `POST /` | manager | `{name, origin?, spec, notes?, source?}` -> `ProfileOut` (201). `spec` validated |
| `PATCH /{id}` | manager | partial; a spec change bumps `version` |
| `POST /{id}/activate` | admin | -> `ProfileOut` |
| `DELETE /{id}` | admin | 204; 409 if active or builtin |
| `POST /{id}/test` | admin | Playwright: sign in, open the first exam's sheet, resolve every element, report per-element which candidate matched -> `{ok, steps:[{name, ok, detail}], elements:{key:{ok, candidate, index}}}` |
| `GET /{id}/export` | any | JSON download of the spec |

`ProfileOut = {id, name, origin, version, is_active, source, notes, spec (object), heal_stats (object), created_at, updated_at}`.

### 3.2 Runs — fleet, live stream, telemetry

| Method & path | Result |
|---|---|
| `GET /api/runs?status=&channel=&limit=&offset=` | `{items:[AutomationRunOut], total}` across all batches, newest first |
| `GET /api/automation/overview` | `{workers:{max, busy, queued}, totals:{runs, rows_filled, success_rate, heals, retries, relogins}, last_24h:{runs, rows}, by_status:{...}, recent:[AutomationRunOut]}` |
| `POST /api/runs/{id}/stream-token` | `{token, expires_in: 120}`: a short-lived ticket that opens only this run's stream |
| `GET /api/runs/{id}/stream?st=&after=` | **Server-Sent Events**. `event: run` (AutomationRunOut JSON) on change, `event: log` (AutomationEventOut, `id:` = its sequence) per new event, `event: end` when finished (`reason: "unauthorized"` if the account lost access). `st` is the stream token, because `EventSource` cannot set headers; an `Authorization` header also works, and the session token in `?token=` is refused (401). Resumes after the higher of `Last-Event-ID` and `after`. Sends `retry: 3000`, a heartbeat comment every 15 s, and closes after 30 minutes so the client reconnects with a fresh token |
| `GET /api/runs/{id}/metrics` | `{duration_ms, avg_row_ms, p95_row_ms, rows_per_minute, retries, heals, relogins, pages, timeline:[{seq, action, duration_ms, status}]}` |
| `GET /api/runs/{id}/trace` | `trace.zip` (open with `npx playwright show-trace` or trace.playwright.dev) |
| `GET /api/runs/{id}/video` | `.webm` when recorded |
| `POST /api/runs/{id}/reconcile` | Re-reads the portal records page and stores `run.reconciliation` |
| `POST /api/batches/{id}/runs` | body gains optional `priority:int`, `scheduled_for:ISO datetime` |

`AutomationRunOut` gains: `channel, profile_id, profile_name, retry_count, heal_count, relogin_count, page_count, duration_ms, avg_row_ms, p95_row_ms, trace_file, video_file, reconciliation (object|null), priority, scheduled_for, worker_id`.
`AutomationEventOut` gains: `duration_ms, attempt, meta (object|null)`.

### 3.3 Extension endpoints (`/api/extension`)

| Method & path | Change |
|---|---|
| `GET /ping` | adds `profile: ProfileOut` (active), `server_version` |
| `GET /profile` | active profile |
| `POST /profiles` | recorder upload `{name, origin, spec, notes}` -> creates an **inactive** profile with `source="recorder"` (any signed-in user); admins activate it in the web app |
| `POST /runs/{id}/events` | accepts a single event **or** `{"events":[...]}`. Each event may carry `client_event_id`; a repeated id for the same run is ignored (offline queue replays are idempotent). Events may carry `duration_ms`, `attempt`, `meta` |
| `POST /runs/{id}/pause` | `{reason}` (at most 500 characters) -> run `PAUSED` (e.g. portal session expired). The extension sends the first 480 and puts the full text in a `run.pause_detail` event |
| `POST /runs/{id}/resume` | run back to `RUNNING` |
| `POST /runs/{id}/finish` | `{status, portal_reference, error_message}`. Repeating the finish a run already has answers 200 and changes nothing |

Once a run is closed (finished here, or cancelled in the web app), `events`,
`pause`, `resume` and a different `finish` answer **409** with
`error_code: "RUN_CLOSED"`, `run_id` and `run_status`; the extension then stops
filling. Starting a second run on a batch that has one open answers 409.

---

## 4. Event actions

Engine and extension use the same vocabulary (`automation_events.action`):

`run.start`, `run.queued`, `browser.launch`, `portal.login`, `portal.relogin`,
`portal.open_entry`, `portal.page` (meta `{page, of}`), `row.fill`,
`row.already_done`, `row.skip`, `row.fail`, `row.retry` (meta `{attempt, error}`),
`locator.healed` (meta `{element, candidate, index}`), `portal.transient_error`,
`portal.preview`, `portal.submit`, `run.dry_stop`, `run.circuit_open`,
`run.cancelled`, `run.paused`, `run.pause_detail` (WARNING; the full pause
reason when it is longer than 480 characters), `run.resumed`, `run.reconcile`,
`run.error`, `run.finish`, `run.interrupted`.

Meta carried by some actions:

- `portal.preview`: `{listed, approved, own, other_batches, on_record, unknown, problems}`,
  the confirmation-page check before Final Submit.
- `portal.submit`: `stage` is `click` (committed before Final Submit is
  clicked), `done` (with `reference`) or `unknown` (the outcome is settled by
  reading the portal's records back).
- `row.fail`: `stage` is `validation` (the portal rejected the value),
  `page_limit` (cut off by `flow.max_pages`) or `reconcile` (the read-back
  differs).
- `run.start`, `run.finish` and `run.dry_stop` are summaries: their
  `duration_ms` is 0, and `run.finish` carries the run's own time as
  `meta.run_duration_ms`. `run.reconcile` times only its own read-back.

---

## 5. Job queue

Runs are rows in `automation_runs`; the queue is the set with status `QUEUED`.
A worker pool (`app/automation/queue.py`, size = setting
`automation_max_workers`) claims the highest `priority`, oldest run whose
`scheduled_for` is null or past, sets `worker_id` and `heartbeat_at`, and
updates `heartbeat_at` every few seconds while running. Only one engine run per
portal sheet is claimed at a time. On start-up and every 30 s after, runs left
`RUNNING` by a dead process (stale heartbeat) become `INTERRUPTED` and can be
resumed from their checkpoint with the existing `/runs/{id}/resume`.
