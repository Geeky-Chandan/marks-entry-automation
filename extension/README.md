# Marks Entry Assistant: Chrome extension (Manifest V3)

The second delivery path for the governed marks pipeline. It fills marks from
an **approved** batch into the university examination portal from inside the
faculty member's own browser session. It saves drafts page by page with
"Save & Next"; it **never** presses "Save & Preview" or "Final Submit". The
person does that.

It works with any portal that has a portal profile (`docs/PORTAL_PROFILE_SPEC.md`).
Nothing about a particular portal is hardcoded: every element is found
through the active profile's ordered locator candidates, and Teach mode lets
a person record a profile for a new portal by clicking through it once.

Chrome 116 or newer (`minimum_chrome_version`). Tested in Chromium through
Playwright; other Chromium-based browsers are untested.

![The side panel during a fill on the mock portal in chaos mode](../docs/images/extension-side-panel-fill.png)

*Mid-fill on the mock portal in chaos mode (15-row pages, ids that change on
every load, CSRF). Left: the portal tab. Each value is typed and read back;
green fields matched, and the overlay shows progress. Right: the side panel,
with the run's page, per-row time, locator heals, retries and re-logins, and
the event log.*

<img src="../docs/images/extension-after-submit.png" alt="Side panel after the person submitted" width="320" align="right">

After the sheet is filled, the person presses Save & Preview and Final
Submit on the portal. **Read from page** then picks up the portal's
reference, and **Record this run as complete** closes the run. That is only
allowed once every queued event has been delivered; the outbox card shows
"All updates delivered".

The run appears in the web app's automation console with the same counters as
an engine run.

<br clear="right">

## Install

```
chrome://extensions  ->  Developer mode  ->  Load unpacked  ->  select this folder
```

The backend runs on `http://localhost:8000` and the bundled portal on
`http://localhost:9000` by default. Change the backend address in the popup
("Backend address") or on the Options page. For any other portal, grant its
origin on the Options page (Chrome asks once).

## Architecture

```mermaid
flowchart LR
  subgraph Extension pages
    P[Popup<br/>compact launcher]
    S[Side panel<br/>full UI + Teach mode]
    O[Options]
  end
  UI[shared/ui.js<br/>one controller for both]
  P --- UI
  S --- UI
  subgraph Service worker
    R[service-worker.js<br/>message router]
    RC[run-controller.js<br/>state machine]
    RS[(run-store.js<br/>storage.local, restricted)]
    OB[(outbox.js<br/>storage.local)]
    PS[profile-store.js]
    REC[recorder.js]
  end
  UI -- runtime messages --> R
  O -- runtime messages --> R
  R --> RC & REC & PS
  RC --> RS
  RC --> OB
  OB -- "POST /runs/{id}/events {events:[...]}" --> B[(FastAPI backend)]
  PS -- "GET /ping, /profile" --> B
  R -- RUN_UPDATE / RECORDER_UPDATE --> UI
  RC -- tabs.sendMessage + profile --> C[content/content.js<br/>+ shared/locators.js]
  REC -- inject --> T[content/recorder.js<br/>+ shared/recorder-core.js]
  C --> Portal[(Examination portal)]
  T --> Portal
  T -- RECORDER_CAPTURE --> R
```

Only the service worker holds the auth token and talks to the backend. The
pages render; the content script reads and types; neither sees a credential.
Content scripts run inside portal pages, which may be compromised, so:

- `chrome.storage.local` is restricted to trusted contexts
  (`setAccessLevel TRUSTED_CONTEXTS`, set on every worker start): a content
  script cannot read the token, the run or the outbox. Where a Chrome build
  cannot restrict it, the token is kept in `chrome.storage.session` instead.
- The worker accepts requests only from this extension, and all but the
  Teach mode reports only from its own pages (popup, side panel, options:
  `sender.url` under `chrome-extension://<id>/`). Teach mode reports are
  accepted only from the tab being recorded, while it records.
- The token is stored with the backend address that issued it and is never
  sent anywhere else; changing the backend address signs the extension out,
  and is refused while a run is open (its events belong to that backend).

| File | Responsibility |
|---|---|
| `manifest.json` | MV3 declaration: permissions, side panel, options page, keyboard command |
| `background/service-worker.js` | Entry point: message router, browser event listeners, alarms, keyboard command |
| `background/run-controller.js` | The run engine: pagination, convergent filling, pause/resume, finish/cancel |
| `background/run-store.js` | Durable run state in (restricted) `chrome.storage.local`, compare-and-set phase changes, restore after a browser restart, UI snapshot |
| `background/outbox.js` | Offline-safe event queue per backend, batching, exponential backoff, idempotent replay, run-closed detection |
| `background/portal-tabs.js` | Finds the portal tab, injects and calls the content script with the profile |
| `background/profile-store.js` | Caches the active portal profile (from `/ping` and `/profile`), builtin fallback |
| `background/recorder.js` | Teach mode: recording state, profile build, upload |
| `background/api.js`, `settings.js`, `notify.js` | Backend client, settings + session, badge/notifications/broadcast |
| `shared/locators.js` | Locator engine (spec 1.2): CSS, `xpath=`, `text=`, `label=`, `placeholder=`, templating, heal reports |
| `shared/profile.js` | Builtin profile, normalization (missing required keys fall back), URL helpers |
| `shared/recorder-core.js` | Pure candidate generation and profile building for Teach mode |
| `shared/ui.js`, `shared/ui.css` | The UI controller and look shared by popup and side panel |
| `content/content.js` | Profile-driven filler: inspect, scan, type + verify, Save & Next, guard |
| `content/recorder.js` | Teach mode overlay; intercepts clicks while recording |
| `content/overlay.css` | Progress overlay and Teach mode styling inside the portal page |
| `popup/`, `sidepanel/`, `options/` | The three extension pages |
| `scripts/package.py` | Validates the manifest, optional version bump, builds the store zip |

The shared files under `shared/` are classic scripts that attach one
namespace to `globalThis` (`MarksLocators`, `MarksProfile`,
`MarksRecorderCore`). That lets the same file be a content script, a
`<script>` in a test page, and a side-effect `import` in the module service
worker.

## Message contract

Every request to the service worker is `{type, payload}` and every reply is
`{success: true, data}` or `{success: false, error, code, details}`. `code`
lets the UI offer a fix:

| Code | Meaning | UI |
|---|---|---|
| `SHEET_UNVERIFIED` | Neither the tab's address nor the profile's `sheet_code` element names the sheet | asks the person to confirm, then repeats the request with `confirmSheet: true` |
| `RUN_OPEN_ELSEWHERE` | The backend still has a run of this batch open that this browser does not know (`details.runId`), e.g. after a reinstall | offers "Close run #N" (`FINISH_RUN` with `CANCELLED`) |

**Popup / side panel / options -> service worker**

| Type | Payload | Data |
|---|---|---|
| `SIGN_IN` | `{email, password, apiBase?}` | `{user}` |
| `SIGN_OUT`, `STATUS`, `DEMO_ACCOUNTS` | - | session, ping (user, portal URL, profile summary, outbox stats) |
| `GET_SETTINGS`, `SAVE_SETTINGS`, `SET_API_BASE` | `{apiBase?, typingDelayMs?, autoResume?}` | settings |
| `PORTAL_ACCESS` | - | `{origin, granted}` |
| `PROFILE`, `REFRESH_PROFILE` | - | active profile summary (and spec) |
| `LIST_BATCHES`, `SELECT_BATCH` | `{batchId}` | approved batches; remembers the choice for the shortcut |
| `INSPECT_TAB` | `{tabId?}` | `{ready, kind, portalCode, sheetText, rowCount, page, reason, needsPermission}` |
| `FILL_TAB` | `{batchId, tabId?, confirmSheet?}` | `{runId, total, portalCode}`; the run continues in the background |
| `RUN_STATE` | - | `{run}` snapshot including the log |
| `PAUSE_RUN`, `RESUME_RUN`, `CANCEL_RUN` | `RESUME_RUN {confirmSheet?}` | snapshot / finished run |
| `FINISH_RUN` | `{runId, status, portalReference}` | `{run}` (flushes the outbox first; a run already closed in the web app is never re-closed, only `CANCELLED` is accepted for it) |
| `READ_REFERENCE` | `{tabId?}` | `{reference, submitted, onConfirmPage}` |
| `OUTBOX_STATS`, `OUTBOX_FLUSH` | - | `{pending, otherBackend, nextAttemptAt, lastError, delivered, dropped, rejected}` |
| `RECORDER_START`, `RECORDER_STOP`, `RECORDER_STATE` | `{tabId?}` | recording |
| `RECORDER_BUILD` | `{name}` | `{spec}` |
| `UPLOAD_PROFILE` | `{name, notes, spec}` | created ProfileOut (inactive, `source: "recorder"`) |

**Service worker -> content script** (`chrome.tabs.sendMessage`, the active
profile attached to every request)

| Type | Reply |
|---|---|
| `CS_PING` | `{ok, docId}` (docId identifies the page load) |
| `INSPECT_PAGE {waitMs, portalCode}` | `{kind: entry/login/confirm/success/error/other, docId, signedIn, page:{page,of}, hasNext, nextRefused, sheetText, navigationType, rowCount, validationError, heals}` |
| `SCAN_ROWS {rows, portalCode}` | which students have a field on this page, what it holds, and whether this extension typed it into this page (`typedHere`, not saved yet) |
| `FILL_ROW {enrollment, value, typingDelayMs}` | `{ok, readBack, durationMs, heals, message}` |
| `CLICK_NEXT {portalCode}` | `{ok}` or `{ok:false, refused:true, message}` (the guard) |
| `HIGHLIGHT_SUBMIT`, `READ_REFERENCE`, `SHOW_STATUS` | - |
| `RECORDER_BEGIN {steps, profile}`, `RECORDER_END` | Teach mode overlay |

**Content script -> service worker** (Teach mode, accepted only from the tab
being recorded): `RECORDER_CAPTURE`, `RECORDER_SKIP`, `RECORDER_FINISHED`,
`RECORDER_STOPPED`. Every other type sent from a web page context is refused.

**Service worker -> pages** (broadcast): `RUN_UPDATE {run, entry}` after every
state change (one log line in `entry`), `RECORDER_UPDATE {recording}`.

## Run state machine

```mermaid
stateDiagram-v2
  [*] --> filling: FILL_TAB (POST /batches/{id}/run)
  filling --> navigating: rows on this page typed, more pending, Save & Next clicked
  navigating --> filling: tabs.onUpdated "complete", new page
  filling --> paused: session expired / tab left the sheet / Pause / portal rejected the page / sheet not verified
  navigating --> paused: sign-in page / page never loaded (3 retries)
  paused --> filling: signed in again on the sheet (auto) or Resume
  filling --> filled: nothing pending (last page: missing students fail)
  filled --> finished: person submits, records the reference (FINISH_RUN)
  filling --> finished: Cancel, or closed in the web app
  navigating --> finished: closed in the web app
  paused --> finished: Cancel, or closed in the web app
  filled --> finished: Cancel, or closed in the web app
```

Phase changes are compare-and-set (`run-store.transition`): the loop moves
`filling -> navigating -> filling -> filled` only while the run is still in
the phase it expects, so Pause and Cancel always win. Nothing is typed,
clicked or opened for a run that was paused, cancelled or replaced
meanwhile.

Each student row moves `pending -> typed -> saved` (or `failed`). `typed`
remembers the page load (`docId`) it was typed into. Rows become `saved`
(drafts) only on positive evidence that Save & Next stored them: the next page
arrived in the same tab by a normal navigation (not a reload or Back), without
a validation error, and it is page N+1 by the page indicator (without page
numbers: it no longer shows the rows just typed). Anything else (a network
error page, the person reopening the sheet, another tab, a rejected save, an
expired session, a reload) sends the rows back to `pending`, and the sheet is
walked again from page 1. Rows that already show the right value on a freshly
loaded page count as saved without being retyped, so a re-walk is fast and
nothing is typed twice.

The engine is event driven: it never waits inside the service worker for a
page load. It records `navigation` (with a deadline) in the run state, clicks,
and returns; `chrome.tabs.onUpdated` (status `complete`) drives the next step.
A navigation that has not produced a readable page by its deadline (the
browser's own error page, a load that hangs; 30 s) counts as failed: a
`portal.transient_error` is reported and the sheet is opened again from
page 1 with backoff, at most 3 times, then the run pauses. If Chrome stops the
service worker mid-run, the next event (tab update, a panel opening, the
30-second alarm) restarts it, and `wakeUp()` continues from storage.

The run lives in `chrome.storage.local`, so it also survives a browser
restart or an extension update. A marker in `chrome.storage.session` tells
those apart from a worker restart: without it, tab ids and pages are gone, so
the run is restored as paused (kind `restart`, typed rows back to pending),
the pause is reported to the backend, and the person resumes on the sheet.

Every student gets exactly one terminal event (`row.fill`, `row.already_done`
or `row.fail`), queued when the row settles: saved by Save & Next, found
already saved, given up, or typed on the last page when the sheet is filled.
Typing alone reports nothing, so a run paused or abandoned mid-page never
claims rows the portal does not have. The event's `client_event_id` is fixed
and stored on the row before it is queued, so a crash between "decided" and
"queued" re-queues the same id, and the backend de-duplicates it.

### Sheet identity

The tab must show the batch's sheet. The extension checks it by the URL
(`paths.entry`, with `{portal_code}` in the path or in the query string,
e.g. `/marks/entry.aspx?sheet={portal_code}`) or, when the URL does not name
the sheet, by the profile's optional `sheet_code` element (text that must
contain the code as a whole word). A different sheet is refused. A sheet that
cannot be verified needs the person's confirmation (`SHEET_UNVERIFIED`); after
that, only pages the run reached by its own navigation in the same tab are
trusted. A reload, a manual navigation or another tab pauses the run (kind
`sheet`) until the person confirms again. Teach mode refuses to build a
profile for another portal whose entry address does not carry the sheet
code.

### Pagination

Fill the rows present on this page, then press `next_page` (Save & Next).
Save & Next saves drafts; it does not submit. Wait for the tab to finish
loading, re-inject the content script if needed, and continue. Stop when
nothing is pending or there is no `next_page` the guard allows; nothing is
pressed on the last page by the page indicator. A page that is not the last
but offers no allowed `next_page` pauses the run with the guard's reason. A
run that starts on page 3 first goes back to page 1. `flow.max_pages` bounds
the walk.

### Session expiry

When the tab shows the sign-in form (or the sheet without `session_marker`),
the run pauses: `POST /api/extension/runs/{id}/pause {reason}`, a
notification "Portal session expired - sign in again; filling resumes
automatically", and badge `||`. After the person signs in, the portal usually
lands on another page; the extension takes the tab back to the sheet (at most
twice per pause, 15 s apart; a portal that keeps redirecting elsewhere, such
as a password-change or notice page, is then left to the person) and, with
auto-resume on (Options), resumes once the tab shows this run's sheet: a
`portal.relogin` event, `POST /runs/{id}/resume`, and filling continues.
Signing in from a different tab works too: a tab where a sign-in page was
seen, or that shows the sheet, is adopted.

### Closed in the web app

A run cancelled (or otherwise closed) in the web app stops the extension. It
notices from a `409` on any run endpoint, from a finished status in their
replies, and by reading `GET /api/runs/{id}` on each new page, before each
Save & Next, every 10 s while typing, on Resume and while waiting. The run
then moves to `finished` (`closedRemotely`), nothing more is typed or saved,
and it is never re-closed as `COMPLETED`. Starting a batch whose run is
still open on the server (not in this browser) reports `RUN_OPEN_ELSEWHERE`
with the run id, so it can be closed.

### Offline-safe outbox

Every event carries a `client_event_id`: the caller's (row outcomes fix
theirs when the outcome is decided) or `crypto.randomUUID()`. It is appended
to a queue in `chrome.storage.local` before any network call; an id already
queued is not queued twice. Each item remembers the backend address it was
queued for and is sent only there. Consecutive events of one run go out as
one `POST /runs/{id}/events {events:[...]}`; pause and resume travel through
the same queue so they stay ordered after the events that led to them.
Network errors, 5xx and 429 retry with exponential backoff and jitter (0.5 s
to 60 s); a 401 waits for the next sign-in; a 409 means the run was closed
elsewhere (see above); other 4xx are set aside as rejected, counted and shown
in the side panel (last rejection and reason), never silently lost. Pause
reasons are clipped to what the backend accepts (500 characters); a longer
reason (a long portal validation message) also goes in full as a
`run.pause_detail` event. A `chrome.alarms` tick every 30 s flushes even after
the worker was stopped, and `FINISH_RUN` refuses to close a run whose events
have not all been delivered.

## Locators, profiles and healing

The content script asks `shared/locators.js` for an element key
(`marks_input`, `next_page`, ...) with `{enrollment, portal_code}` values.
Candidates are tried in order; the first that matches at least one element
wins. When a later candidate wins, that is a heal: it is reported as a
`locator.healed` event (meta `{element, candidate, index}`, once per element
per page load), counted in the side panel, and listed in the `row.fill` event
meta. Templates are escaped per context: `\'` in CSS strings, CSS escapes in
identifiers, `concat()` for XPath literals that contain both quote kinds.

The profile arrives from the backend with every `/ping` (popup or side panel
opened) and from `/profile`. It is cached in `chrome.storage.local`; without
it the builtin profile is used. Required keys missing from a server profile
fall back to the builtin candidates. Optional keys the extension understands
beyond the builtin set: `sheet_code` (an element whose text names the sheet,
see Sheet identity).

## Teach mode (recorder)

1. In the side panel, press **Start recording** while the portal's mark sheet
   is the active tab. The service worker injects `shared/locators.js`,
   `shared/recorder-core.js` and `content/recorder.js`.
2. An overlay asks for four clicks: a student's marks box; Save & Next
   (optional, Skip on single-page sheets); Save & Preview; the element showing
   the signed-in user. While recording, every click is intercepted in the
   capture phase and cancelled, so nothing is saved, previewed or submitted.
3. For each click `recorder-core.js` generates ranked candidates: a stable
   `#id` (ids that look generated, such as long digit or hex runs or
   `btn-preview-k3j9`, are rejected; when recording starts the page is also
   fetched a second time, and an id or name that differs between the two
   loads is rejected even if it looks like a word); `[name]`; `data-*` attributes (also as a
   row scope `tr[data-enrollment='{enrollment}'] input`); `aria-label`;
   `label=`; `text=` for buttons and links; and a structural XPath anchored on
   the enrollment cell (`//tr[td[normalize-space()='{enrollment}']]//input`).
   Last come class, text-anchored and id-anchored XPath fallbacks. The
   enrollment number and the sheet code are templated out of attribute values
   and the URL path. Every candidate is checked against the live page, and a
   per-student candidate must also find the right box for other students.
   The marks-box click also teaches `entry_row` and `entry_table`.
4. The side panel shows the generated profile JSON. Recorded candidates come
   first and the active profile's candidates stay behind them as fallbacks.
   Name it, edit it if needed, and **Upload**:
   `POST /api/extension/profiles` creates an **inactive** profile with
   `source: "recorder"`. An exam cell admin tests and activates it in the web
   app.

## Options, shortcut, badge, notifications

- **Options page:** backend address; typing delay (0 sets each mark at once,
  30-80 ms types like a person: focus, then keydown/input/keyup per character,
  change, blur, then a read-back check); auto-resume after sign-in; grant
  access to the portal origin.
- **Keyboard command** `Alt+Shift+M` (change it at
  `chrome://extensions/shortcuts`) fills the current page with the batch last
  chosen, or resumes a paused run.
- **Badge:** fill percentage while filling, `||` paused, `OK` filled, `!` filled
  with failures.
- **Notifications:** sheet filled, session expired, run paused, resumed.

## Permissions

| Permission | Why |
|---|---|
| `storage` | Token, settings, cached profile, outbox and run state (`local`, restricted to the extension's own pages and worker); recording state and the browser-session marker (`session`) |
| `scripting` | Inject the filler into portals that are not the bundled dev portal, and the Teach mode overlay on demand |
| `tabs` | Read tab URLs to find the portal tab, follow `onUpdated` page loads during pagination, navigate back to the sheet after sign-in |
| `activeTab` | Temporary access to the current tab when the person invokes the extension (toolbar, shortcut) |
| `sidePanel` | The full UI lives in the side panel |
| `alarms` | Periodic outbox flush and run watchdog that survive service-worker shutdowns |
| `notifications` | Tell the person the sheet is filled or that the portal session expired |
| host `localhost:8000`, `localhost:9000` | The default backend and the bundled portal |
| optional host `http(s)://*/*` | Requested per origin, only when the person grants their real portal on the Options page |

## Safety properties

- The content script's only click is `next_page`. `CLICK_NEXT` (and
  `INSPECT_PAGE`'s `hasNext`) refuses (`refused: true`) when the element: is,
  contains or sits inside anything the profile calls `preview_submit` or
  `final_submit`; sends the same request as one of them (method, resolved
  form action and name=value, or link target); does not read like the
  profile's pinned `text=` label for `next_page` (a wizard whose "next"
  button reads "Submit" on the last page); reads like a commit (submit,
  preview, final, confirm, lock, freeze, declare) unless that very label is
  pinned; or is pressed on the last page by the page indicator. A wrong
  profile cannot make it submit. Teach mode cancels every click.
- Web pages cannot drive the worker or read its storage (see Architecture).
- `GET /api/extension/batches` returns approved batches only; an unapproved
  batch is refused with 409.
- Every fill lands in the same `automation_events` / `audit_logs` tables as the
  server-side engine, and the run is closed only after its events are
  delivered.
- The server-side engine refuses to resume or retry an extension run, because
  that would submit without a person present.

## Test

| Suite | Checks (last full pass) | Needs |
|---|---|---|
| `node --check` on every script | 19 files | Node |
| `scripts/package.py` | manifest 2.1.0 | Python |
| `test_extension_units.py` | 185 | nothing running (in-test servers on 8401-8403) |
| `test_extension_e2e.py` | 11 | backend on 8000 + mock portal on 9000; always opens a visible browser (`xvfb-run -a` on a headless box) |
| `test_extension_v2.py` | 27 | backend on 8000 + mock portal on 9000 |

All of them run in CI (`.github/workflows/ci.yml`, jobs `extension` and
`integration`).

```bash
# syntax of every script. The service worker and the pages are ES modules in
# .js files; Node 20 only parses a module as one under an .mjs name (Node 22+
# detects it), so module files are checked through an .mjs copy.
find extension -name '*.js' -not -path '*/.chrome-profile/*' -not -path '*/dist/*' | while read -r f; do
  if grep -qE '^[[:space:]]*(import|export)[[:space:]{*]' "$f"; then
    cp "$f" /tmp/syntax-check.mjs && node --check /tmp/syntax-check.mjs || echo "syntax error: $f"
  else
    node --check "$f" || echo "syntax error: $f"
  fi
done

# no servers needed: locators, recorder core, content script, background
# modules, extension smoke, and the engine against an in-test portal (8402)
# and backends (8401, 8403), including one scenario per review finding
# EXT-01..EXT-14 (pause races, save evidence, the submit guard, sheet
# identity, runs closed in the web app, navigation timeouts, re-login
# redirects, storage and sender restrictions, browser restart, long pause
# reasons, backend switching, portal.relogin)
python extension/test_extension_units.py

# real backend (8000) + mock portal (9000)
python extension/test_extension_e2e.py      # the original popup flow, 11 checks
python extension/test_extension_v2.py       # pagination, dynamic ids, session expiry, outbox, Teach mode
```

`MEV_HEADED=1` shows the browser. `test_extension_units.py` reaches its
in-test portal as `http://localhost:9000` through a Chromium host-resolver
rule, so it does not touch a mock portal that may be running.

## Package

```bash
python extension/scripts/package.py --check          # validate manifest and referenced files
python extension/scripts/package.py                  # write dist/marks-assistant-<version>.zip
python extension/scripts/package.py --bump patch     # bump version first, then write the zip
```

## Known limitations

- **A busy sheet is shown as a plain error.** The backend refuses a run while
  another run holds the same portal sheet: `409` with `error_code:
  SHEET_BUSY` and the blocking run in `blocking_run_id`. The extension shows
  only the message. It does not name or link the blocking run, and it does not
  wait for the sheet to become free.
- **"Close run #N" is offered for runs it cannot close.** When a batch already
  has an active run, the per-batch 409 names it ("Run #N is already in
  progress"). The extension treats every such run as its own leftover
  (`RUN_OPEN_ELSEWHERE`) and offers **Close run #N**. If run #N is a
  server-side engine run, the backend refuses that with "That run is not a
  Chrome extension run." Nothing is changed; the message is just confusing.
  Engine runs are cancelled from the web app.
- **Chrome only.** MV3 with `chrome.sidePanel`; no Firefox or Safari build.
- **Tested against the bundled mock portal only.** A real portal needs a
  recorded or hand-written profile, tested and activated by an admin.
