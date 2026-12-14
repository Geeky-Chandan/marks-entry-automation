# Mock examination portal

A stand-in for a university's legacy marks-entry website. It is server-rendered
HTML with cookie sessions, table layouts, 2009-era CSS and **no API**: the only
way to put marks into it is to drive it the way a person would, through a
browser. The Playwright engine (`backend/app/automation/`) and the Chrome
extension (`extension/`) are built and tested against it.

By default it behaves exactly like v1: one entry page per sheet, stable element
ids, a two-step *Save & Preview* then *Final Submit* flow. **Chaos mode** turns
on the things that make real government portals hard to automate, so the
automation's retry, healing and re-login logic can be exercised and benchmarked
on demand.

The contract the clients rely on is section 2 of
[`docs/PORTAL_PROFILE_SPEC.md`](../docs/PORTAL_PROFILE_SPEC.md). How the
engine copes with each kind of chaos is in
[`docs/AUTOMATION_ENGINE.md`](../docs/AUTOMATION_ENGINE.md), and the measured
runs against it are in [`docs/BENCHMARKS.md`](../docs/BENCHMARKS.md).

## Running

```bash
pip install -r requirements.txt
uvicorn app:app --port 9000            # from this directory
```

Sign in as `examcell` / `portal123`.

| Environment variable | Default | Meaning |
|---|---|---|
| `PORTAL_DB` | `mock-portal/portal.db` | SQLite file |
| `PORTAL_CHAOS` | *(none)* | JSON chaos config applied at start-up, e.g. `{"page_size": 10, "error_rate": 0.05}`. Invalid JSON or fields stop the server with a clear error |
| `PORTAL_SYNC_TOKEN` | `mock-portal-sync` | Token for every `/__dev/*` endpoint (`X-Sync-Token` header) |
| `PORTAL_USERNAME`, `PORTAL_PASSWORD` | `examcell`, `portal123` | The portal account |

Courses, exams and students are seeded from `branding.json` at the project
root. The backend's `POST /api/portal/sync-mock` pushes the institution's own
courses and students through `POST /__dev/sync`.

## Pages

| Route | What it is | Stable hooks |
|---|---|---|
| `GET /login`, `POST /login` | Sign-in form | `#username #password #btn-login`, `.portal-error` on failure, `.portal-notice` after `?expired=1` |
| `GET /courses` | List of mark sheets | `#session-user` (on every signed-in page) |
| `GET /entry/{code}?page=N` | Marks entry grid | `#marks-table tr[data-enrollment]`, `input[name=marks_<enrollment>]`, `#btn-preview`, `#btn-save-next`, `#page-indicator`, `#portal-validation-error` |
| `POST /entry/{code}/save?page=N` | *Save & Next*: stores the page as drafts, 303 to page N+1 | |
| `POST /entry/{code}/preview[?page=N]` | *Save & Preview*: stores the page, shows every draft of the sheet | `#confirm-table`, `#btn-final-submit` |
| `POST /entry/{code}/submit` | *Final Submit*: commits and clears the drafts | `#submission-success`, `#reference-number` |
| `GET /records/{code}` | What the portal has on record | `#records-table tr[data-enrollment] td.marks` |

### Drafts

Like many real portals, unsubmitted entries survive between pages. Every
save or preview writes the posted page into `portal_drafts`; a blank field
removes its draft. An input shows its draft if there is one, otherwise the
recorded mark, and the *Recorded* column says `Draft saved` or `On record`.
Preview validates the page (marks between 0 and the sheet maximum, or `AB`)
and, if it is clean, confirms **all** drafts of the sheet. Final submit
commits the confirmed values to `portal_marks` and deletes the sheet's
drafts. A page with an invalid value is re-rendered with
`#portal-validation-error` (HTTP 400) and nothing from it is saved.

## Chaos mode

![Mock portal chaos mode](../docs/images/mock-portal-chaos.png)

*15-row pages whose element ids and field names change on every load, an
injected HTTP 503 (`error_rate`), and a session that has expired
(`session_ttl_requests`).*

| Field | Default | Effect |
|---|---|---|
| `page_size` | `0` | Rows per entry page (`0` = everything on one page, v1 layout). With paging, each page shows `Page N of M` in `#page-indicator` and a *Save & Next* button except on the last page |
| `latency_ms` | `[0, 0]` | Random delay per request, `[min, max]` in ms (a single number means a fixed delay). Not applied to `/__dev/*` or `/static/*` |
| `error_rate` | `0.0` | Probability that `GET /entry`, `POST save` or `POST preview` answers **HTTP 503** with `#portal-server-error` "Service Temporarily Unavailable". Final submit is never failed, it is not idempotent |
| `session_ttl_requests` | `0` | A session dies after this many signed-in requests; the next one is redirected to `/login?expired=1` (`.portal-notice`, not `.portal-error`). `0` = never |
| `dynamic_ids` | `false` | On the login and entry pages, inputs, buttons and the entry table get random ids (`btn-preview-k3j9`) and inputs random names (`f_<token>`) on every render; entry rows lose `data-enrollment`. The server remembers each session's names and maps them back on POST. Visible text, `value`s, `<label>`s, CSS classes, the enrollment cell and `#session-user` stay, as do all ids on the confirm, success and records pages |
| `csrf` | `false` | Every signed-in form carries a hidden `csrf_token`; save, preview and submit without the session's token get **403** |
| `seed` | `null` | Seeds the random generator behind latency, errors and dynamic ids, so a benchmark run is reproducible. Setting it (even to the same value) restarts the sequence |

`GET /__dev/stats` reports `{requests, errors_injected, sessions_expired,
saves, previews, submits}`; `requests` counts every portal request except
`/__dev/*` and `/static/*`, the others count successful operations.

### Examples

```bash
TOKEN='X-Sync-Token: mock-portal-sync'

# Current config (the token is required for reads too)
curl -s -H "$TOKEN" http://localhost:9000/__dev/chaos

# A hostile portal: 10 rows per page, 50-400 ms latency, 10% 503s,
# sessions that last 40 requests, random ids, CSRF, reproducible
curl -s -X POST -H "$TOKEN" -H 'Content-Type: application/json' \
     -d '{"page_size":10,"latency_ms":[50,400],"error_rate":0.1,
          "session_ttl_requests":40,"dynamic_ids":true,"csrf":true,"seed":42}' \
     http://localhost:9000/__dev/chaos

# Change one thing; the rest of the config is kept
curl -s -X POST -H "$TOKEN" -H 'Content-Type: application/json' \
     -d '{"error_rate":0}' http://localhost:9000/__dev/chaos

# Counters, and zero them before a benchmark
curl -s -H "$TOKEN" http://localhost:9000/__dev/stats
curl -s -X POST -H "$TOKEN" http://localhost:9000/__dev/stats/reset

# Back to the v1 portal
curl -s -X POST -H "$TOKEN" http://localhost:9000/__dev/chaos/reset

# Start already in chaos mode
PORTAL_CHAOS='{"page_size":10,"error_rate":0.05,"seed":7}' uvicorn app:app --port 9000
```

A missing token gives **401**, a wrong one **403**, an unknown field or an
out-of-range value **400**.

## Tests

```bash
python mock-portal/test_mock_portal.py
```

Runs in-process with FastAPI's `TestClient` on a throwaway database
(`PORTAL_TEST_DIR` picks the directory) and prints one `PASS`/`FAIL` line per
check: the v1 flow end to end, pagination and drafts across pages, validation,
injected 503s, seed reproducibility, session expiry, a dynamic-ids round trip
(names parsed out of the HTML and posted back), CSRF, latency, reset, stats and
the token guard. Exits non-zero on any failure. The last full run had 89
checks, all passing; CI runs the suite in its `backend-unit` job.
