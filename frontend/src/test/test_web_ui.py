"""Browser tests of the web app's run, dashboard, verification and profile pages.

Run as a script (the checks are plain functions, not pytest tests):

    python frontend/src/test/test_web_ui.py        # MEV_HEADED=1 to watch

Builds the app with Vite into a temporary folder and loads it in Chromium at
http://app.test. Every request is answered through Playwright's request
interception: the built files are served from disk and /api/* by a small
in-memory fake of the backend, so no server or port is needed.

Covers what the pure unit tests (node src/test/run-tests.mjs) cannot:
- the live stream: short-lived stream token (never the session token in a
  URL), resume with `after`, reconnect with a fresh token after a drop,
  incremental event polling, no metrics polling while live;
- the event log follows new events inside its own box only (the page does
  not scroll) and stops following once the reader scrolls up;
- the step timeline is not scaled against run.finish;
- re-typed values after a re-login are not shown as "waiting";
- a run page started from another one starts clean (no carried-over
  screenshot) and a run scheduled for later holds no stream open;
- delete is refused for batches with submitted marks or an active run;
- the trace / video downloads are offered only to admins, HODs and the
  person who started the run (the API answers 403 to everyone else);
- the live button follows the "Require dry run" setting;
- an HOD's change to the active profile becomes an inactive copy, an admin's
  asks for confirmation, a test result does not outlive a spec change, and
  AI-found locators missing from the spec are shown.

Prints PASS/FAIL lines and exits non-zero on any failure.
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

# WEB_UI_FRONTEND builds another checkout (e.g. an older copy, to see these checks fail).
FRONTEND = Path(os.getenv("WEB_UI_FRONTEND") or Path(__file__).resolve().parents[2])
APP = "http://app.test"
HEADED = os.getenv("MEV_HEADED") == "1"
FAILURES = []

# 1x1 transparent PNG
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def ok(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""),
          flush=True)
    if not cond:
        FAILURES.append(label)


def iso(dt):
    return dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat()


NOW = datetime.now(timezone.utc)


# --------------------------------------------------------------- fixtures
def counts(**over):
    base = dict(total=10, ready=10, review=0, invalid=0, skipped=0, absent=0, submitted=0,
                failed=0, pending=0, warnings=0, errors=0, anomalies=0)
    base.update(over)
    return base


def batch(batch_id, status, **over):
    data = dict(
        id=batch_id, exam_id=1, status=status, original_filename=f"marks-{batch_id}.xlsx",
        file_hash="ab" * 32, file_size=2048, row_count=10, notes="", column_map={},
        uploaded_by_name="Faculty", approved_by_name="HOD", approved_at=iso(NOW),
        rejected_reason="", created_at=iso(NOW), updated_at=iso(NOW), course_code="CS101",
        course_name="Programming", exam_type="Internal 1", max_marks=25, counts=counts(),
        latest_run_id=None, dry_run_passed=False, source_type="sheet", ai_insights=None)
    data.update(over)
    return data


def run(run_id, batch_id, mode, status, **over):
    data = dict(
        id=run_id, batch_id=batch_id, mode=mode, status=status, total_rows=10, processed_rows=4,
        success_count=4, failure_count=0, skipped_count=0, portal_reference="",
        error_message="", started_at=iso(NOW - timedelta(minutes=2)), finished_at=None,
        triggered_by_name="Faculty", triggered_by_id=1, checkpoint_index=4,
        already_done_count=0,
        resumed_from_run_id=None, can_resume=False, can_retry=False, remaining_rows=6,
        channel="engine", profile_id=None, profile_name="", retry_count=0, heal_count=0,
        relogin_count=0, page_count=1, duration_ms=0, avg_row_ms=0, p95_row_ms=0,
        trace_file="", video_file="", reconciliation=None, priority=0, scheduled_for=None,
        worker_id="worker-1")
    data.update(over)
    return data


def event(seq, action, status="SUCCESS", row=None, duration=0, screenshot="", message=None,
          meta=None):
    return dict(id=10_000 + seq, sequence=seq, batch_row_id=row, action=action, status=status,
                message=message or f"{action} #{seq}", screenshot=screenshot,
                created_at=iso(NOW), duration_ms=duration, attempt=1, meta=meta)


def live_run_events():
    events = [event(1, "run.queued", "INFO"), event(2, "run.start", "INFO"),
              event(3, "browser.launch", duration=900), event(4, "portal.login", duration=1200),
              event(5, "portal.page", "INFO", duration=0)]
    seq = 6
    for row in range(100, 104):
        events.append(event(seq, "row.fill", row=row, duration=350, screenshot=f"{seq:03d}.png"))
        seq += 1
    # Session expiry: re-login, then the unsaved value of row 100 is typed again.
    events.append(event(seq, "portal.relogin", "WARNING", duration=1500)); seq += 1
    events.append(event(seq, "row.retry", "WARNING", row=100, duration=300,
                        message="100: entered 20 again after the portal session expired.",
                        meta={"attempt": 2, "error": "the portal session expired"})); seq += 1
    while seq <= 30:
        events.append(event(seq, "row.fill", row=200 + seq, duration=300))
        seq += 1
    return events


PROFILE_SPEC = {"schema": 1, "paths": {"login": "/login"},
                "elements": {"marks_input": ["#m-{enrollment}", "input[name=m]"],
                             "username_input": ["#user"]}}


def profile(profile_id, active, **over):
    data = dict(id=profile_id, name=f"Portal {profile_id}", origin="https://exam.example.edu",
                version=3, is_active=active, source="recorder", notes="",
                spec=copy.deepcopy(PROFILE_SPEC), heal_stats={}, created_at=iso(NOW),
                updated_at=iso(NOW))
    data.update(over)
    return data


# ------------------------------------------------------------- fake backend
class FakeApi:
    def __init__(self, dist: Path):
        self.dist = dist
        self.lock = threading.Lock()
        self.requests = []          # (method, path, query dict, body)
        self.unexpected = []
        self.pending_streams = []   # routes held open by the test
        self.hold_stream_after = None
        self.tokens = 0
        self.stream_script = {}     # run_id -> list of bodies (one per connection)
        self.settings = {"require_dry_run": "true"}
        self.batches = {}
        self.runs = {}
        self.events = {}
        # The sidebar asks for the active profile on every page.
        self.profiles = {1: profile(1, True, source="builtin")}
        self.metrics_calls = 0
        self.next_run_id = 7

    # -- helpers
    def log(self, method, path, query, body):
        with self.lock:
            self.requests.append((method, path, query, body))

    def calls(self, method, pattern):
        return [r for r in self.requests if r[0] == method and re.fullmatch(pattern, r[1])]

    # -- routing
    def handle(self, route):
        request = route.request
        url = urlparse(request.url)
        if url.hostname != "app.test":
            return route.abort()
        if not url.path.startswith("/api/"):
            return self.static(route, url.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = None
        if request.post_data:
            try:
                body = json.loads(request.post_data)
            except ValueError:
                body = request.post_data
        self.log(request.method, url.path, query, body)
        try:
            result = self.api(route, request.method, url.path, query, body)
        except Exception as exc:  # noqa: BLE001 - report, never hang the page
            self.unexpected.append(f"{request.method} {url.path}: {exc!r}")
            return route.fulfill(status=500, json={"detail": str(exc)})
        if result is None:
            return None  # the handler fulfilled (or held) the route itself
        status, payload = result
        if status == 404 and payload is None:
            self.unexpected.append(f"{request.method} {url.path}")
            return route.fulfill(status=404, json={"detail": "not mocked"})
        if isinstance(payload, bytes):
            return route.fulfill(status=status, body=payload, content_type="image/png")
        return route.fulfill(status=status, json=payload)

    def static(self, route, path):
        file = self.dist / (path.lstrip("/") or "index.html")
        if not file.is_file():
            return route.fulfill(status=404, body="")
        types = {".js": "text/javascript", ".css": "text/css", ".html": "text/html",
                 ".png": "image/png", ".svg": "image/svg+xml"}
        return route.fulfill(status=200, body=file.read_bytes(),
                             content_type=types.get(file.suffix, "application/octet-stream"))

    def api(self, route, method, path, query, body):
        m = re.fullmatch
        if method == "GET" and path == "/api/branding":
            return 200, dict(name="Test Institute", short_name="TI", campus="", department="CSE",
                             logo="/logo.png", logo_url="/logo.png", academic_year="2026-27",
                             website="", demo_mode=False)
        if method == "GET" and path == "/api/ai/status":
            return 200, dict(available=False, enabled=False, sdk_installed=False,
                             credentials=False, model="", reason="off")
        if method == "GET" and path == "/api/settings":
            return 200, {"values": dict(self.settings)}
        if method == "GET" and path == "/api/automation/overview":
            return 200, dict(workers=dict(max=2, busy=1, queued=0),
                             totals=dict(runs=3, rows_filled=20, success_rate=0.5, heals=0,
                                         retries=0, relogins=0),
                             last_24h=dict(runs=1, rows=10), by_status={}, recent=[])
        if method == "GET" and path == "/api/runs":
            wanted = set(filter(None, query.get("status", "").split(",")))
            items = [r for r in self.runs.values() if not wanted or r["status"] in wanted]
            return 200, {"items": items, "total": len(items)}
        if method == "GET" and path == "/api/batches":
            return 200, list(self.batches.values())
        if (hit := m(r"/api/batches/(\d+)", path)) and method == "GET":
            return 200, self.batches[int(hit[1])]
        if (hit := m(r"/api/batches/(\d+)/runs", path)):
            batch_id = int(hit[1])
            if method == "GET":
                return 200, [r for r in self.runs.values() if r["batch_id"] == batch_id]
            new = run(self.next_run_id, batch_id, body["mode"], "QUEUED", processed_rows=0,
                      success_count=0, scheduled_for=iso(NOW + timedelta(hours=1)))
            self.runs[new["id"]] = new
            self.events[new["id"]] = [event(1, "run.queued", "INFO")]
            self.next_run_id += 1
            return 201, new
        if (hit := m(r"/api/batches/(\d+)/summary", path)):
            return 200, dict(batch=self.batches[int(hit[1])], ready=10, review=0, invalid=0,
                             skipped=0, absent=0, total=10, roster_total=10,
                             missing_from_file=[], blocking_issues=[], can_approve=True)
        if m(r"/api/batches/(\d+)/rows", path):
            return 200, []
        if (hit := m(r"/api/runs/(\d+)", path)) and method == "GET":
            return 200, self.runs[int(hit[1])]
        if (hit := m(r"/api/runs/(\d+)/events", path)):
            after = int(query.get("after", "0"))
            return 200, [e for e in self.events[int(hit[1])] if e["sequence"] > after]
        if (hit := m(r"/api/runs/(\d+)/metrics", path)):
            self.metrics_calls += 1
            r = self.runs[int(hit[1])]
            return 200, dict(duration_ms=r["duration_ms"], avg_row_ms=0, p95_row_ms=0,
                             rows_per_minute=0, retries=0, heals=0, relogins=0, pages=1,
                             timeline=[])
        if (hit := m(r"/api/runs/(\d+)/stream-token", path)) and method == "POST":
            self.tokens += 1
            return 200, {"token": f"tok-{self.tokens}", "expires_in": 60}
        if (hit := m(r"/api/runs/(\d+)/stream", path)):
            return self.stream(route, int(hit[1]), query)
        if (hit := m(r"/api/runs/(\d+)/(trace|video)", path)) and method == "GET":
            return 200, b"PK\x03\x04 fake artifact"
        if (hit := m(r"/api/runs/(\d+)/artifacts/(.+)", path)):
            run_id, name = int(hit[1]), hit[2]
            known = {e["screenshot"] for e in self.events.get(run_id, []) if e["screenshot"]}
            return (200, PNG) if name in known else (404, {"detail": "Screenshot not found."})
        # profiles
        if method == "GET" and path == "/api/portal/profiles":
            return 200, list(self.profiles.values())
        if method == "GET" and path == "/api/portal/profiles/active":
            return 200, next(p for p in self.profiles.values() if p["is_active"])
        if method == "POST" and path == "/api/portal/profiles":
            new_id = max(self.profiles) + 1
            created = profile(new_id, False, name=body["name"], origin=body.get("origin", ""),
                              spec=body["spec"], notes=body.get("notes", ""),
                              source=body.get("source", "manual"), version=1)
            self.profiles[new_id] = created
            return 201, created
        if (hit := m(r"/api/portal/profiles/(\d+)", path)):
            current = self.profiles[int(hit[1])]
            if method == "GET":
                return 200, current
            if method == "PATCH":
                if "spec" in body or "origin" in body:
                    current["version"] += 1
                current.update(body)
                current["updated_at"] = iso(datetime.now(timezone.utc))
                return 200, current
        if (hit := m(r"/api/portal/profiles/(\d+)/test", path)) and method == "POST":
            first = self.profiles[int(hit[1])]["spec"]["elements"]["marks_input"][0]
            return 200, dict(ok=True, duration_ms=1500,
                             steps=[dict(name="Sign in", ok=True, detail="ok")],
                             elements={"marks_input": dict(ok=True, candidate=first, index=0,
                                                           note="")})
        return 404, None

    def stream(self, route, run_id, query):
        bodies = self.stream_script.get(run_id) or []
        if not bodies:
            return route.fulfill(status=200, body="retry: 100000\n\n",
                                 headers={"Content-Type": "text/event-stream"})
        body = bodies.pop(0)
        if body is None:            # hold this connection; the test fulfils it later
            self.pending_streams.append((route, run_id))
            return None
        return route.fulfill(status=200, body=body, headers={"Content-Type": "text/event-stream"})


def sse(kind, data, event_id=None):
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {kind}\ndata: {json.dumps(data)}\n\n"


# ------------------------------------------------------------------ helpers
def build(out: Path):
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    subprocess.run([npx, "vite", "build", "--outDir", str(out), "--emptyOutDir", "--logLevel",
                    "error"], cwd=FRONTEND, check=True, shell=os.name == "nt")


def new_page(browser, api, role, user_id=1):
    context = browser.new_context(viewport={"width": 1280, "height": 720})
    user = dict(id=user_id, name=role.title(), email=f"{role}@example.edu", role=role, department="CSE",
                employee_code="E1", is_active=True, must_change_password=False, last_login_at=None)
    auth = json.dumps({"state": {"token": "SESSION-TOKEN", "user": user}, "version": 0})
    context.add_init_script(f"localStorage.setItem('marks-entry-auth', {json.dumps(auth)})")
    context.route("**/*", api.handle)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    return context, page, errors


def wait_for(page, predicate, timeout_ms=8000, step_ms=100):
    waited = 0
    while waited < timeout_ms:
        if predicate():
            return True
        page.wait_for_timeout(step_ms)
        waited += step_ms
    return predicate()


# -------------------------------------------------------------------- tests
def check_live_run(browser, api):
    api.batches[1] = batch(1, "SUBMITTING")
    api.runs[5] = run(5, 1, "live", "RUNNING")
    api.events[5] = live_run_events()
    chunk1 = [event(s, "row.fill", row=300 + s, duration=320) for s in range(31, 41)]
    chunk2 = ([event(41, "portal.page", "INFO", duration=2500),
               event(42, "portal.preview", duration=800),
               event(43, "portal.submit", duration=700),
               event(44, "run.reconcile", duration=600),
               event(45, "run.finish", "INFO", duration=60_000)])
    finished = dict(api.runs[5], status="COMPLETED", processed_rows=10, success_count=10,
                    finished_at=iso(NOW), duration_ms=61_000)
    api.stream_script[5] = [
        "retry: 100000\n\n" + "".join(sse("log", e, e["sequence"]) for e in chunk1)
        + sse("run", api.runs[5]),
        None,  # second connection: held until the test releases it
    ]

    context, page, errors = new_page(browser, api, "faculty")
    page.goto(f"{APP}/#/batch/1/run/5")
    log = page.locator("[data-testid=event-log-list]")
    ok("live run: first chunk streamed into the log",
       wait_for(page, lambda: log.locator("text=row.fill #40").count() == 1))
    streams = api.calls("GET", r"/api/runs/5/stream")
    first = streams[0][2] if streams else {}
    ok("stream URL carries a stream token, not the session token",
       first.get("st") == "tok-1" and "token" not in first, str(first))
    ok("stream resumes after the events already loaded (no replay)", first.get("after") == "30",
       str(first))
    ok("session token never appears in a URL",
       not any("SESSION-TOKEN" in json.dumps(r[2]) for r in api.requests))
    at_bottom = page.evaluate(
        "el => el.scrollHeight - el.scrollTop - el.clientHeight", log.element_handle())
    ok("event log follows new events inside its own box", at_bottom <= 5, str(at_bottom))
    ok("page itself did not scroll to the log", page.evaluate("window.scrollY") == 0,
       str(page.evaluate("window.scrollY")))

    # The reader scrolls up; the dropped connection is re-established.
    page.evaluate("el => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')) }",
                  log.element_handle())
    ok("dropped stream is reopened", wait_for(page, lambda: len(api.pending_streams) == 1))
    second = api.calls("GET", r"/api/runs/5/stream")[-1][2]
    ok("reconnect uses a fresh token and resumes after the last event",
       second.get("st") == "tok-2" and second.get("after") == "40", str(second))
    ok("no metrics polling while the run is live", api.metrics_calls == 0, str(api.metrics_calls))

    api.runs[5] = finished
    api.events[5] = api.events[5] + chunk1 + chunk2
    route, _ = api.pending_streams.pop()
    route.fulfill(status=200, headers={"Content-Type": "text/event-stream"},
                  body="".join(sse("log", e, e["sequence"]) for e in chunk2)
                  + sse("run", finished) + sse("end", {"id": 5, "status": "COMPLETED"}))
    ok("run finishes from the stream", wait_for(page, lambda: page.get_by_role(
        "button", name="Back to verification").count() == 1
        and log.locator("text=run.finish #45").count() == 1))
    ok("reader who scrolled up is not pulled back down",
       page.evaluate("el => el.scrollTop", log.element_handle()) < 50)
    ok("page still not scrolled", page.evaluate("window.scrollY") == 0)
    ok("final metrics fetched once the run is over", wait_for(page, lambda: api.metrics_calls >= 1))
    event_calls = api.calls("GET", r"/api/runs/5/events")
    ok("only the first event load asks for the whole log",
       [c[2].get("after", "0") for c in event_calls][:1] == ["0"]
       and all(c[2].get("after", "0") != "0" for c in event_calls[1:]),
       str([c[2] for c in event_calls]))

    timeline = page.locator("text=timed steps").first.inner_text()
    ok("timeline is not scaled against run.finish", "slowest portal.page" in timeline, timeline)
    ok("timeline shows the run's own duration separately", "run took" in timeline, timeline)
    ok("re-typed value is not shown as waiting on a finished run",
       page.locator("text=Waiting for the next attempt").count() == 0)
    ok("re-typed value is attached to its record",
       page.locator("text=Typed again once after this result").count() == 1)
    ok("no page errors on the run page", not errors, "; ".join(errors))
    context.close()


def check_new_run_page_starts_clean(browser, api):
    api.batches[1] = batch(1, "DRY_RUN_PASSED", dry_run_passed=True)
    api.runs[6] = run(6, 1, "dry_run", "COMPLETED", processed_rows=10, success_count=10,
                      finished_at=iso(NOW), duration_ms=30_000)
    api.events[6] = [event(1, "run.start", "INFO"),
                     event(2, "portal.preview", duration=900, screenshot="900-confirmation.png"),
                     event(3, "run.finish", "INFO", duration=30_000)]
    context, page, errors = new_page(browser, api, "faculty")
    page.goto(f"{APP}/#/batch/1/run/6")
    page.locator("li", has_text="portal.preview #2").get_by_role("button", name="View").click()
    ok("screenshot opens on the dry run", wait_for(
        page, lambda: page.locator("img[alt='Portal screenshot 900-confirmation.png']").count() == 1))
    page.get_by_role("button", name="Run live submission").click()
    ok("navigated to the new live run", wait_for(page, lambda: "/run/7" in page.url))
    ok("new run page has no carried-over screenshot",
       wait_for(page, lambda: page.locator("text=No screenshot selected").count() == 1))
    page.wait_for_timeout(1500)
    ok("old screenshot is not requested from the new run",
       not api.calls("GET", r"/api/runs/7/artifacts/.*"))
    ok("a run scheduled for later holds no stream open",
       not api.calls("POST", r"/api/runs/7/stream-token")
       and page.locator("text=Scheduled").count() > 0)
    ok("no page errors when switching runs", not errors, "; ".join(errors))
    context.close()


def check_dashboard_delete_rules(browser, api):
    api.batches = {
        2: batch(2, "PARTIALLY_FAILED", counts=counts(submitted=8, failed=2)),
        3: batch(3, "APPROVED"),
        4: batch(4, "APPROVED"),
    }
    api.runs = {8: run(8, 3, "dry_run", "RUNNING")}
    context, page, errors = new_page(browser, api, "faculty")
    page.goto(f"{APP}/#/dashboard")
    button = lambda n: page.get_by_role("button", name=f"Delete batch {n}")  # noqa: E731
    ok("dashboard lists batches", wait_for(page, lambda: button(4).count() == 1))
    ok("idle batch can be deleted", wait_for(page, lambda: button(4).is_enabled()))
    ok("partially failed live batch cannot be deleted", button(2).is_disabled())
    ok("batch with a running dry run cannot be deleted", button(3).is_disabled())
    ok("no page errors on the dashboard", not errors, "; ".join(errors))
    context.close()


def check_artifact_downloads(browser, api):
    api.batches[1] = batch(1, "DRY_RUN_PASSED", dry_run_passed=True)
    api.runs[9] = run(9, 1, "dry_run", "COMPLETED", processed_rows=10, success_count=10,
                      finished_at=iso(NOW), duration_ms=30_000, trace_file="trace.zip",
                      video_file="run.webm", triggered_by_id=1,
                      triggered_by_name="Rohit Singh")
    api.events[9] = [event(1, "run.start", "INFO"), event(2, "run.finish", "INFO")]
    trace = lambda page: page.get_by_role("button", name="trace.zip")  # noqa: E731
    video = lambda page: page.get_by_role("button", name="Video (.webm)")  # noqa: E731
    for role, user_id, allowed in (("faculty", 1, True), ("faculty", 2, False),
                                   ("hod", 3, True), ("admin", 4, True)):
        who = f"{role} #{user_id}" + (" (started the run)" if user_id == 1 else "")
        context, page, errors = new_page(browser, api, role, user_id=user_id)
        page.goto(f"{APP}/#/batch/1/run/9")
        restricted = page.locator("[data-testid=artifacts-restricted]")
        ok(f"artifacts: page loaded for {who}",
           wait_for(page, lambda: trace(page).count() + restricted.count() == 1))
        if allowed:
            ok(f"artifacts: {who} is offered the trace and the video",
               trace(page).count() == 1 and video(page).count() == 1
               and restricted.count() == 0)
        else:
            text = restricted.inner_text() if restricted.count() else ""
            ok(f"artifacts: {who} is not offered the downloads, and is told why",
               trace(page).count() == 0 and video(page).count() == 0
               and "a trace and a video" in text and "(Rohit Singh)" in text, text)
        if user_id == 1:
            before = len(api.calls("GET", r"/api/runs/9/trace"))
            trace(page).click()
            ok("artifacts: the starter's click downloads the trace",
               wait_for(page, lambda: len(api.calls("GET", r"/api/runs/9/trace")) == before + 1))
        ok(f"artifacts: no page errors for {who}", not errors, "; ".join(errors))
        context.close()
    ok("artifacts: nobody without access requested a trace or video",
       len(api.calls("GET", r"/api/runs/9/(trace|video)")) == 1)


def check_require_dry_run_setting(browser, api):
    api.batches = {4: batch(4, "APPROVED")}
    api.runs = {}
    for setting, enabled in (("false", True), ("true", False)):
        api.settings["require_dry_run"] = setting
        context, page, errors = new_page(browser, api, "faculty")
        page.goto(f"{APP}/#/batch/4/verify")
        live = page.get_by_role("button", name="Run live submission")
        ok(f"live button with require_dry_run={setting}",
           wait_for(page, lambda: live.count() == 1 and live.is_enabled() == enabled))
        ok(f"no page errors on verification ({setting})", not errors, "; ".join(errors))
        context.close()


def check_profiles(browser, api):
    ai_candidate = "xpath=//td[@data-enr='{enrollment}']/input"
    api.profiles = {
        1: profile(1, True, heal_stats={"marks_input": {ai_candidate: 4}}),
        2: profile(2, False),
    }
    # HOD: a change to the active profile becomes an inactive copy.
    context, page, errors = new_page(browser, api, "hod")
    page.goto(f"{APP}/#/portal-profiles?id=1")
    ok("AI-found locator missing from the spec is shown",
       wait_for(page, lambda: page.locator(f"code:text-is(\"{ai_candidate}\")").count() == 1))
    page.get_by_role("button", name="Use first").click()
    save = page.get_by_role("button", name="Save as new inactive copy")
    ok("HOD editing the active profile is offered an inactive copy",
       wait_for(page, lambda: save.count() == 1))
    save.click()
    ok("the copy is created", wait_for(page, lambda: len(api.calls("POST", r"/api/portal/profiles")) == 1))
    created = api.calls("POST", r"/api/portal/profiles")[0][3]
    ok("the copy carries the edit and is a draft",
       created["spec"]["elements"]["marks_input"][0] == ai_candidate
       and created["name"].endswith("(draft)"), json.dumps(created)[:200])
    ok("the active profile itself is not changed",
       not api.calls("PATCH", r"/api/portal/profiles/1"))
    ok("no page errors for the HOD", not errors, "; ".join(errors))
    context.close()

    # Admin: a test result does not outlive a spec change.
    context, page, errors = new_page(browser, api, "admin")
    page.goto(f"{APP}/#/portal-profiles?id=2")
    page.get_by_role("button", name="Test on portal").click()
    ok("test result shown", wait_for(page, lambda: page.locator("text=Test passed").count() == 1))
    ticks = page.locator("[aria-label='matched in the last test']")
    ok("tested candidate ticked", ticks.count() == 1)
    spec = copy.deepcopy(api.profiles[2]["spec"])
    spec["elements"]["marks_input"].insert(0, "#untested")
    page.fill("#profile-spec", json.dumps(spec, indent=2))
    page.get_by_role("button", name="Save as version 4").click()
    ok("saved as a new version",
       wait_for(page, lambda: page.locator("text=The last test no longer applies").count() == 1))
    ok("stale test result is no longer shown as current",
       page.locator("text=Test passed").count() == 0 and ticks.count() == 0)

    # Admin: saving the active profile asks first.
    page.goto(f"{APP}/#/portal-profiles?id=1")
    ok("admin sees that the active profile drives the next run", wait_for(page, lambda: page.locator(
        "text=Saved changes to the origin or spec apply to the next engine run").count() == 1))
    spec = copy.deepcopy(api.profiles[1]["spec"])
    spec["elements"]["username_input"] = ["#login-user"]
    page.fill("#profile-spec", json.dumps(spec, indent=2))
    page.get_by_role("button", name=re.compile(r"Save as version")).click()
    ok("admin is asked before changing the active profile",
       wait_for(page, lambda: page.locator("text=Change the active profile?").count() == 1))
    page.get_by_role("button", name="Cancel").click()
    ok("cancel leaves the active profile unchanged",
       not api.calls("PATCH", r"/api/portal/profiles/1"))
    ok("no page errors for the admin", not errors, "; ".join(errors))
    context.close()


def main():
    out = Path(tempfile.mkdtemp(prefix="web-ui-"))
    try:
        build(out)
        api = FakeApi(out)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not HEADED)
            try:
                for check in (check_live_run, check_new_run_page_starts_clean,
                              check_artifact_downloads, check_dashboard_delete_rules,
                              check_require_dry_run_setting, check_profiles):
                    try:
                        check(browser, api)
                    except Exception as exc:  # noqa: BLE001 - one broken check must not hide the rest
                        ok(f"{check.__name__} ran to the end", False, repr(exc)[:300])
            finally:
                browser.close()
        ok("every API call the pages made is mocked", not api.unexpected, "; ".join(api.unexpected))
    finally:
        shutil.rmtree(out, ignore_errors=True)
    print(f"\n{'FAILED: ' + ', '.join(FAILURES) if FAILURES else 'All web UI checks passed.'}")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
