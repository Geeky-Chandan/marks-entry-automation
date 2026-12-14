"""Automation API v2: portal profiles, job queue, live stream, telemetry, extension v2.

Needs the mock portal on 9000 and the backend on 8000. Works on a fresh
database and after the other suites on the same one: it builds its own small
batches (6-10 students) on exams 2 and 3 from the seeded roster, and it puts
back every setting and profile it changes.

    python backend/test_automation_api.py

The worker-crash recovery check edits the backend's SQLite file directly to
fake a run whose worker died:

    python backend/test_automation_api.py --interrupt-prepare --db path/to/marks.db
    # wait 30 s (a running server re-checks for dead workers periodically),
    # or restart the backend (start-up does the same check)
    python backend/test_automation_api.py --interrupt-check <run id printed above>

Every check prints PASS or FAIL; the process exits 1 if any check failed.
"""
import argparse
import csv
import io
import json
import math
import random
import sqlite3
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx

BASE_URL = "http://127.0.0.1:8000"
FACULTY = ("rohit.singh@ggsipu.ac.in", "faculty123")
ADMIN = ("admin@demo.edu", "admin123")
ACTIVE = ("QUEUED", "RUNNING", "PAUSED")

c = httpx.Client(base_url=BASE_URL, timeout=180)
results = {"pass": 0, "fail": 0}
# Shifts every mark so a repeated run of this suite against the same portal
# still types values instead of finding them all already entered.
MARK_SALT = random.randint(0, 40)


def ok(label, cond):
    results["pass" if cond else "fail"] += 1
    print(("PASS " if cond else "FAIL ") + label, flush=True)
    return cond


def login(email, password):
    token = c.post("/api/auth/login", json={"email": email, "password": password}).json()["token"]
    return token, {"Authorization": f"Bearer {token}"}


def make_batch(headers, exam_id, count, offset=0, base_mark=10):
    """Upload `count` roster students of an exam as a CSV, then validate,
    match and approve it. Returns (batch, {batch_row_id: enrollment})."""
    roster = c.get(f"/api/exams/{exam_id}/roster", headers=headers).json()
    students = roster[offset:offset + count]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Enrollment No", "Student Name", "Marks"])
    for i, student in enumerate(students):
        writer.writerow([student["enrollment_no"], student["name"],
                         (base_mark + MARK_SALT + i) % 41])
    name = f"api-test-{uuid.uuid4().hex[:8]}.csv"
    batch = c.post("/api/batches", headers=headers, data={"exam_id": str(exam_id)},
                   files={"file": (name, buffer.getvalue().encode(), "text/csv")}).json()
    bid = batch["id"]
    c.post(f"/api/batches/{bid}/validate", headers=headers)
    c.post(f"/api/batches/{bid}/match", headers=headers)
    for row in c.get(f"/api/batches/{bid}/rows", headers=headers).json():
        if row["final_status"] in ("REVIEW", "INVALID"):
            action = "accept" if row["final_status"] == "REVIEW" else "skip"
            c.post(f"/api/batches/{bid}/rows/{row['id']}/resolve", headers=headers,
                   json={"action": action})
    approved = c.post(f"/api/batches/{bid}/approve", headers=headers,
                      json={"confirmation": "APPROVE"}).json()
    rows = c.get(f"/api/batches/{bid}/rows", headers=headers).json()
    return approved, {r["id"]: r["matched_enrollment"] for r in rows
                      if r["final_status"] in ("READY", "ABSENT")}


def wait_for(headers, run_id, timeout=240):
    run = c.get(f"/api/runs/{run_id}", headers=headers).json()
    deadline = time.monotonic() + timeout
    while run["status"] in ACTIVE and time.monotonic() < deadline:
        time.sleep(0.5)
        run = c.get(f"/api/runs/{run_id}", headers=headers).json()
    return run


def events_of(headers, run_id):
    return c.get(f"/api/runs/{run_id}/events", headers=headers).json()


def first_event(events, action):
    return next((e for e in events if e["action"] == action), None)


def audit_has(headers, action, entity_id=None):
    params = {"action": action, "limit": 1000}
    if entity_id is not None:
        params["entity_id"] = str(entity_id)
    return bool(c.get("/api/audit", headers=headers, params=params).json())


def stream_token(headers, run_id):
    """A short-lived stream token for one run (POST /api/runs/{id}/stream-token)."""
    return c.post(f"/api/runs/{run_id}/stream-token", headers=headers).json()["token"]


def read_stream(st, run_id, timeout=240, headers=None, params=None, with_ids=False):
    """Collect (event, data) pairs - (event, data, id) with `with_ids` - from
    the SSE stream until `end`. `st` is a stream token (None: send none)."""
    received = []
    query = dict(params or {})
    if st:
        query["st"] = st
    with c.stream("GET", f"/api/runs/{run_id}/stream", params=query, headers=headers or {},
                  timeout=httpx.Timeout(10, read=30)) as response:
        status = response.status_code
        content_type = response.headers.get("content-type", "")
        name, event_id, first = None, None, None
        deadline = time.monotonic() + timeout
        for line in response.iter_lines():
            first = line if first is None else first
            if line.startswith("id:"):
                event_id = int(line[3:].strip())
            elif line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:") and name:
                data = json.loads(line[5:].strip())
                received.append((name, data, event_id) if with_ids else (name, data))
                if name == "end":
                    break
            elif not line:
                name, event_id = None, None
            if time.monotonic() > deadline:
                break
    if with_ids:
        return status, content_type, received, first or ""
    return status, content_type, received


def iso_in(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def set_settings(admin, values):
    return c.put("/api/settings", headers=admin, json={"values": values})


# =================================================================== suite
def test_profiles(faculty, admin):
    builtin = c.get("/api/portal/profiles/active", headers=faculty).json()
    ok("profiles: active profile served to any user",
       builtin["is_active"] and isinstance(builtin["spec"], dict)
       and isinstance(builtin["heal_stats"], dict))
    listing = c.get("/api/portal/profiles", headers=faculty).json()
    ok(f"profiles: list has exactly one active profile ({len(listing)} profiles)",
       sum(p["is_active"] for p in listing) == 1 and listing[0]["is_active"])
    original_active = builtin["id"]
    builtin_row = next((p for p in listing if p["source"] == "builtin"), None)
    ok("profiles: builtin profile present", builtin_row is not None)
    ok("profiles: unknown id is 404",
       c.get("/api/portal/profiles/999999", headers=faculty).status_code == 404)

    spec = json.loads(json.dumps(builtin_row["spec"]))
    name = f"API test profile {uuid.uuid4().hex[:6]}"
    body = {"name": name, "spec": spec, "notes": "created by test_automation_api"}
    ok("profiles: faculty cannot create",
       c.post("/api/portal/profiles", headers=faculty, json=body).status_code == 403)

    bad = json.loads(json.dumps(spec))
    bad["elements"]["marks_input"] = "input.marks"
    r = c.post("/api/portal/profiles", headers=admin, json={**body, "spec": bad})
    ok("profiles: non-list candidates rejected with the validator's message",
       r.status_code == 400 and "marks_input" in r.json()["message"])
    bad = json.loads(json.dumps(spec))
    bad["elements"]["entry_row"] = ["foo=bar"]
    r = c.post("/api/portal/profiles", headers=admin, json={**body, "spec": bad})
    ok("profiles: unknown locator prefix rejected",
       r.status_code == 400 and "prefix" in r.json()["message"])
    ok("profiles: 'builtin' source cannot be claimed",
       c.post("/api/portal/profiles", headers=admin,
              json={**body, "source": "builtin"}).status_code == 400)
    ok("profiles: origin must be http(s)",
       c.post("/api/portal/profiles", headers=admin,
              json={**body, "origin": "ftp://portal"}).status_code == 400)

    # A stale first candidate: the profile only works through its fallback.
    spec["elements"]["marks_input"] = (["input[name='m_{enrollment}']"]
                                       + spec["elements"]["marks_input"])
    r = c.post("/api/portal/profiles", headers=admin, json=body | {"spec": spec})
    created = r.json()
    pid = created.get("id")
    ok("profiles: admin creates a profile (201, inactive, version 1, manual)",
       r.status_code == 201 and not created["is_active"] and created["version"] == 1
       and created["source"] == "manual")
    ok("profiles: stored spec is returned as an object",
       created["spec"]["elements"]["marks_input"][0] == "input[name='m_{enrollment}']")
    ok("profiles: creation audited", audit_has(admin, "PROFILE_CREATED", pid))

    r = c.patch(f"/api/portal/profiles/{pid}", headers=admin, json={"notes": "edited"})
    ok("profiles: notes-only edit keeps the version",
       r.status_code == 200 and r.json()["notes"] == "edited" and r.json()["version"] == 1)
    spec["flow"]["max_pages"] = 20
    r = c.patch(f"/api/portal/profiles/{pid}", headers=admin, json={"spec": spec})
    ok("profiles: spec change bumps the version", r.json()["version"] == 2)
    r = c.patch(f"/api/portal/profiles/{pid}", headers=admin, json={"spec": spec})
    ok("profiles: identical spec is not a change", r.json()["version"] == 2)
    r = c.patch(f"/api/portal/profiles/{pid}", headers=admin,
                json={"spec": {"elements": {"marks_input": []}}})
    ok("profiles: invalid spec edit rejected",
       r.status_code == 400 and c.get(f"/api/portal/profiles/{pid}",
                                      headers=admin).json()["version"] == 2)
    ok("profiles: edits audited", audit_has(admin, "PROFILE_UPDATED", pid))

    r = c.get(f"/api/portal/profiles/{pid}/export", headers=faculty)
    exported = r.json() if r.status_code == 200 else {}
    ok("profiles: export is a JSON attachment",
       r.status_code == 200 and "attachment" in r.headers.get("content-disposition", "")
       and r.headers.get("content-disposition", "").endswith('-v2.json"'))
    ok("profiles: export carries the spec and the profile name",
       exported.get("name") == name and exported.get("flow", {}).get("max_pages") == 20
       and exported.get("elements") == spec["elements"])

    ok("profiles: faculty cannot activate",
       c.post(f"/api/portal/profiles/{pid}/activate", headers=faculty).status_code == 403)
    r = c.post(f"/api/portal/profiles/{pid}/activate", headers=admin)
    ok("profiles: admin activates", r.status_code == 200 and r.json()["is_active"])
    listing = c.get("/api/portal/profiles", headers=faculty).json()
    ok("profiles: activation deactivates every other profile",
       [p["id"] for p in listing if p["is_active"]] == [pid])
    ok("profiles: /active follows the activation",
       c.get("/api/portal/profiles/active", headers=faculty).json()["id"] == pid)
    ok("profiles: the extension sees the new active profile",
       c.get("/api/extension/profile", headers=faculty).json()["id"] == pid)
    ok("profiles: activation audited", audit_has(admin, "PROFILE_ACTIVATED", pid))
    ok("profiles: the active profile cannot be deleted",
       c.delete(f"/api/portal/profiles/{pid}", headers=admin).status_code == 409)

    ok("profiles: faculty cannot run the live test",
       c.post(f"/api/portal/profiles/{pid}/test", headers=faculty).status_code == 403)
    r = c.post(f"/api/portal/profiles/{pid}/test", headers=admin)
    report = r.json()
    marks = report.get("elements", {}).get("marks_input", {})
    ok(f"profiles: live test passes ({r.status_code}, ok={report.get('ok')})",
       r.status_code == 200 and report.get("ok") is True
       and all({"name", "ok", "detail"} <= set(s) for s in report["steps"]))
    ok("profiles: test reports the stale first candidate (fallback index 1)",
       marks.get("ok") is True and marks.get("index") == 1)
    ok("profiles: test lists elements it cannot check as null",
       report.get("elements", {}).get("final_submit", {}).get("ok") is None)

    r = c.post(f"/api/portal/profiles/{original_active}/activate", headers=admin)
    ok("profiles: previous profile re-activated", r.json()["id"] == original_active
       and r.json()["is_active"])
    if builtin_row["id"] != original_active:
        ok("profiles: builtin cannot be deleted",
           c.delete(f"/api/portal/profiles/{builtin_row['id']}", headers=admin).status_code == 409)
    else:
        c.post(f"/api/portal/profiles/{pid}/activate", headers=admin)
        ok("profiles: builtin cannot be deleted even when inactive",
           c.delete(f"/api/portal/profiles/{builtin_row['id']}",
                    headers=admin).status_code == 409)
        c.post(f"/api/portal/profiles/{original_active}/activate", headers=admin)
    ok("profiles: faculty cannot delete",
       c.delete(f"/api/portal/profiles/{pid}", headers=faculty).status_code == 403)
    ok("profiles: inactive profile deleted (204)",
       c.delete(f"/api/portal/profiles/{pid}", headers=admin).status_code == 204)
    ok("profiles: deleted profile is gone",
       c.get(f"/api/portal/profiles/{pid}", headers=admin).status_code == 404)
    ok("profiles: deletion audited", audit_has(admin, "PROFILE_DELETED", pid))


def test_recorder_upload(faculty, admin):
    ping = c.get("/api/extension/ping", headers=faculty).json()
    ok("extension: ping carries the active profile and the server version",
       ping.get("profile", {}).get("is_active") is True and bool(ping.get("server_version")))
    served = c.get("/api/extension/profile", headers=faculty).json()
    ok("extension: /profile serves a complete spec (required elements filled in)",
       all(k in served["spec"]["elements"] for k in ("marks_input", "entry_row",
                                                     "preview_submit", "final_submit")))

    recorded = {
        "schema": 2, "origin": "https://exams.example.edu",
        "paths": {"login": "/signin", "courses": "/home", "entry": "/marks/{portal_code}"},
        "elements": {"marks_input": ["input[data-roll='{enrollment}']"],
                     "username_input": ["label=Login ID"]},
    }
    r = c.post("/api/extension/profiles", headers=faculty,
               json={"name": "Recorded exams portal", "origin": recorded["origin"],
                     "spec": recorded, "notes": "recorded in a test"})
    profile = r.json()
    ok("extension: recorder upload creates an inactive 'recorder' profile",
       r.status_code == 201 and profile["source"] == "recorder" and not profile["is_active"]
       and profile["origin"] == "https://exams.example.edu")
    ok("extension: recorder upload audited",
       audit_has(admin, "PROFILE_RECORDED", profile.get("id")))
    r = c.post("/api/extension/profiles", headers=faculty,
               json={"name": "Broken", "spec": {"elements": {"marks_input": ["{student}"]}}})
    ok("extension: invalid recorded spec rejected (400)", r.status_code == 400)
    ok("extension: recorded profile does not become active",
       c.get("/api/portal/profiles/active", headers=faculty).json()["id"] != profile.get("id"))
    c.delete(f"/api/portal/profiles/{profile.get('id')}", headers=admin)


def test_dry_run_observability(faculty, token):
    batch, rows = make_batch(faculty, exam_id=2, count=8, offset=0)
    ok(f"setup: batch #{batch['id']} approved with {len(rows)} rows",
       batch["status"] == "APPROVED" and len(rows) == 8)
    r = c.post(f"/api/batches/{batch['id']}/runs", headers=faculty, json={"mode": "dry_run"})
    run = r.json()
    ok("queue: run is created QUEUED on the engine channel",
       r.status_code == 201 and run["status"] in ("QUEUED", "RUNNING")
       and run["channel"] == "engine" and run["priority"] == 0)

    r = c.post(f"/api/runs/{run['id']}/stream-token", headers=faculty)
    st = r.json().get("token") if r.status_code == 200 else None
    ok("stream-token: a signed-in user gets a 2-minute token for the run",
       r.status_code == 200 and st and r.json()["expires_in"] == 120)
    STREAM_EXPIRY["token"], STREAM_EXPIRY["run"] = st, run["id"]
    STREAM_EXPIRY["issued"] = time.monotonic()
    ok("stream-token: requires sign-in",
       c.post(f"/api/runs/{run['id']}/stream-token").status_code == 401)
    ok("stream-token: unknown run is 404",
       c.post("/api/runs/999999/stream-token", headers=faculty).status_code == 404)
    ok("stream: rejects a missing token",
       c.get(f"/api/runs/{run['id']}/stream").status_code == 401)
    ok("stream: rejects a forged token",
       c.get(f"/api/runs/{run['id']}/stream", params={"st": "x.y"}).status_code == 401)
    body, signature = st.rsplit(".", 1)
    ok("stream: rejects a token whose payload was altered",
       c.get(f"/api/runs/{run['id']}/stream",
             params={"st": f"{body}A.{signature}"}).status_code == 401)
    r = c.get(f"/api/runs/{run['id']}/stream", params={"token": token})
    ok("stream: the session token is no longer accepted in the URL (?token=)",
       r.status_code == 401 and "stream-token" in r.json()["message"])
    ok("stream: the session token is not a stream token either",
       c.get(f"/api/runs/{run['id']}/stream", params={"st": token}).status_code == 401)
    ok("stream: a stream token is not an API token",
       c.get(f"/api/runs/{run['id']}", headers={"Authorization": f"Bearer {st}"})
       .status_code == 401)
    ok("stream: unknown run is 404 (header-authenticated client)",
       c.get("/api/runs/999999/stream", headers=faculty).status_code == 404)
    status, content_type, received = read_stream(st, run["id"])
    names = [name for name, _ in received]
    logs = [data for name, data in received if name == "log"]
    runs = [data for name, data in received if name == "run"]
    ok("stream: answers with text/event-stream",
       status == 200 and content_type.startswith("text/event-stream"))
    ok(f"stream: delivers run and log events ({names.count('run')} run, {len(logs)} log)",
       runs and logs)
    ok("stream: log events arrive in sequence order without gaps",
       [e["sequence"] for e in logs] == list(range(1, len(logs) + 1)))
    ok("stream: queue and start are streamed",
       {"run.queued", "run.start", "run.finish"} <= {e["action"] for e in logs})
    ok("stream: ends with `end` once the run finished",
       names and names[-1] == "end" and runs[-1]["status"] == "COMPLETED")

    done = wait_for(faculty, run["id"])
    ok(f"dry run completed ({done['success_count']} ok)",
       done["status"] == "COMPLETED" and done["failure_count"] == 0)
    ok("telemetry: profile, worker and timings recorded",
       done["profile_name"] and done["profile_id"] and done["worker_id"]
       and done["duration_ms"] > 0 and done["avg_row_ms"] > 0
       and done["p95_row_ms"] >= done["avg_row_ms"] and done["page_count"] >= 1)
    events = events_of(faculty, run["id"])
    other_batch, _ = make_batch(faculty, exam_id=3, count=4, offset=100, base_mark=12)
    other = c.post(f"/api/batches/{other_batch['id']}/runs", headers=faculty,
                   json={"mode": "dry_run", "scheduled_for": iso_in(3600)}).json()
    ok("stream: a stream token only opens the run it was issued for",
       c.get(f"/api/runs/{other['id']}/stream", params={"st": st}).status_code == 401)
    c.post(f"/api/runs/{other['id']}/cancel", headers=faculty)

    fresh = stream_token(faculty, run["id"])
    status, _, resumed, first_line = read_stream(fresh, run["id"], with_ids=True,
                                                 headers={"Last-Event-ID": "3"})
    resumed_logs = [(data["sequence"], event_id) for name, data, event_id in resumed
                    if name == "log"]
    ok("stream: sends a retry hint first and an id: line (the sequence) per log event",
       first_line.startswith("retry:")
       and all(seq == event_id for seq, event_id in resumed_logs))
    ok(f"stream: Last-Event-ID resumes after that sequence ({len(resumed_logs)} resent)",
       status == 200 and resumed_logs and resumed_logs[0][0] == 4
       and [seq for seq, _ in resumed_logs] == [e["sequence"] for e in events][3:])
    _, _, after_five = read_stream(fresh, run["id"], params={"after": 5})
    ok("stream: ?after= skips history the client already holds",
       [d["sequence"] for n, d in after_five if n == "log"][:1] == [6])
    status, _, header_auth = read_stream(None, run["id"], headers=faculty)
    ok("stream: clients that can send a header still authenticate with it",
       status == 200 and header_auth and header_auth[-1][0] == "end")

    start = first_event(events, "run.start")
    ok("events: carry duration_ms, attempt and meta (object)",
       all({"duration_ms", "attempt", "meta"} <= set(e) for e in events)
       and isinstance(start["meta"], dict) and "profile_id" in start["meta"])
    page = first_event(events, "portal.page")
    ok("events: portal.page meta is {page, of}", page and page["meta"]["page"] == 1)
    ok("stream: streamed every stored event", len(logs) == len(events))

    metrics = c.get(f"/api/runs/{run['id']}/metrics", headers=faculty).json()
    ok("metrics: figures match the run",
       metrics["duration_ms"] == done["duration_ms"]
       and metrics["avg_row_ms"] == done["avg_row_ms"]
       and metrics["p95_row_ms"] == done["p95_row_ms"] and metrics["rows_per_minute"] > 0
       and metrics["pages"] == done["page_count"])
    ok("metrics: timeline covers every event",
       [s["seq"] for s in metrics["timeline"]] == [e["sequence"] for e in events]
       and all({"seq", "action", "duration_ms", "status"} <= set(s)
               for s in metrics["timeline"]))

    r = c.get(f"/api/runs/{run['id']}/trace", headers=faculty)
    ok(f"artifacts: trace.zip downloads ({len(r.content)} bytes)",
       r.status_code == 200 and r.content[:2] == b"PK"
       and "zip" in r.headers.get("content-type", ""))
    ok("artifacts: trace requires sign-in",
       c.get(f"/api/runs/{run['id']}/trace").status_code == 401)
    ok("artifacts: video is 404 when not recorded",
       c.get(f"/api/runs/{run['id']}/video", headers=faculty).status_code == 404)
    ok("reconcile: refused for a dry run (409)",
       c.post(f"/api/runs/{run['id']}/reconcile", headers=faculty).status_code == 409)
    return batch, rows, done


def test_fleet_and_overview(faculty, known_run):
    page = c.get("/api/runs", headers=faculty).json()
    ids = [r["id"] for r in page["items"]]
    ok(f"fleet: lists runs newest first ({page['total']} in total)",
       page["total"] >= 1 and ids == sorted(ids, reverse=True))
    filtered = c.get("/api/runs", headers=faculty,
                     params={"status": "COMPLETED", "channel": "engine", "limit": 200}).json()
    ok("fleet: status + channel filters",
       known_run["id"] in [r["id"] for r in filtered["items"]]
       and all(r["status"] == "COMPLETED" and r["channel"] == "engine"
               for r in filtered["items"]))
    multi = c.get("/api/runs", headers=faculty, params={"status": "COMPLETED,CANCELLED"}).json()
    ok("fleet: several statuses at once",
       all(r["status"] in ("COMPLETED", "CANCELLED") for r in multi["items"]))
    one = c.get("/api/runs", headers=faculty, params={"limit": 1, "offset": 1}).json()
    ok("fleet: limit/offset paginate",
       len(ids) >= 2 and len(one["items"]) == 1 and one["total"] == page["total"]
       and one["items"][0]["id"] == ids[1])
    ok("fleet: unknown status is 400",
       c.get("/api/runs", headers=faculty, params={"status": "DONE"}).status_code == 400)
    ok("fleet: unknown channel is 400",
       c.get("/api/runs", headers=faculty, params={"channel": "robot"}).status_code == 400)

    overview = c.get("/api/automation/overview", headers=faculty).json()
    ok("overview: worker pool reported",
       {"max", "busy", "queued"} <= set(overview["workers"]) and overview["workers"]["max"] >= 1)
    totals = overview["totals"]
    ok("overview: totals reported",
       totals["runs"] >= 1 and totals["rows_filled"] >= 1
       and 0 <= (totals["success_rate"] or 0) <= 1)
    ok("overview: by_status and last 24 h",
       overview["by_status"].get("COMPLETED", 0) >= 1 and overview["last_24h"]["runs"] >= 1)
    ok("overview: recent runs newest first",
       overview["recent"] and overview["recent"][0]["id"] == max(ids))


def test_queue(faculty, admin, dry_batch):
    previous = c.get("/api/settings", headers=admin).json()["values"]["automation_max_workers"]
    set_settings(admin, {"automation_max_workers": "1"})
    try:
        low_batch, _ = make_batch(faculty, exam_id=2, count=6, offset=20, base_mark=20)
        high_batch, _ = make_batch(faculty, exam_id=3, count=6, offset=40, base_mark=25)
        due = iso_in(5)
        low = c.post(f"/api/batches/{low_batch['id']}/runs", headers=faculty,
                     json={"mode": "dry_run", "priority": 0, "scheduled_for": due}).json()
        high = c.post(f"/api/batches/{high_batch['id']}/runs", headers=faculty,
                      json={"mode": "dry_run", "priority": 10, "scheduled_for": due}).json()
        ok("queue: priority and scheduled_for are stored",
           high["priority"] == 10 and high["scheduled_for"] and low["scheduled_for"])
        time.sleep(1.5)
        waiting = [c.get(f"/api/runs/{r['id']}", headers=faculty).json() for r in (low, high)]
        ok("queue: runs scheduled in the future stay QUEUED and unclaimed",
           all(r["status"] == "QUEUED" and not r["worker_id"] for r in waiting))
        ok("queue: overview counts them as queued",
           c.get("/api/automation/overview", headers=faculty).json()["workers"]["queued"] >= 2)
        low_done, high_done = wait_for(faculty, low["id"]), wait_for(faculty, high["id"])
        ok("queue: both runs completed",
           low_done["status"] == high_done["status"] == "COMPLETED")
        low_start = first_event(events_of(faculty, low["id"]), "run.start")["created_at"]
        high_start = first_event(events_of(faculty, high["id"]), "run.start")["created_at"]
        high_end = first_event(events_of(faculty, high["id"]), "run.finish")["created_at"]
        ok("queue: the higher priority run was claimed first",
           high_start < low_start)
        ok("queue: one worker means the second run waited for the first",
           high_end <= low_start)
    finally:
        set_settings(admin, {"automation_max_workers": previous})

    # A scheduled live run can be withdrawn before it starts.
    r = c.post(f"/api/batches/{dry_batch['id']}/runs", headers=faculty,
               json={"mode": "live", "scheduled_for": iso_in(3600)})
    live = r.json()
    ok("queue: live run scheduled an hour ahead", r.status_code == 201
       and live["status"] == "QUEUED")
    ok("queue: a queued live run locks the batch (SUBMITTING)",
       c.get(f"/api/batches/{dry_batch['id']}", headers=faculty).json()["status"] == "SUBMITTING")
    ok("queue: a second run on the same batch is refused while one is queued",
       c.post(f"/api/batches/{dry_batch['id']}/runs", headers=faculty,
              json={"mode": "dry_run"}).status_code == 409)
    time.sleep(2)
    r = c.post(f"/api/runs/{live['id']}/cancel", headers=faculty)
    ok("cancel: a queued run is cancelled at once",
       r.status_code == 200 and r.json()["status"] == "CANCELLED" and r.json()["finished_at"])
    ok("cancel: the batch goes back to DRY_RUN_PASSED",
       c.get(f"/api/batches/{dry_batch['id']}", headers=faculty).json()["status"]
       == "DRY_RUN_PASSED")
    ok("cancel: run.cancelled event and audit entry",
       first_event(events_of(faculty, live["id"]), "run.cancelled") is not None
       and audit_has(faculty, "AUTOMATION_RUN_CANCELLED", live["id"]))
    ok("cancel: a finished run cannot be cancelled again",
       c.post(f"/api/runs/{live['id']}/cancel", headers=faculty).status_code == 409)


def test_live_and_reconcile(faculty, batch):
    r = c.post(f"/api/batches/{batch['id']}/runs", headers=faculty, json={"mode": "live"})
    live = wait_for(faculty, r.json()["id"])
    ok(f"live run completed ({live['success_count']} submitted, ref {live['portal_reference']})",
       live["status"] == "COMPLETED" and live["portal_reference"])
    recon = live["reconciliation"] or {}
    ok("live run reconciled itself against the portal records",
       recon.get("checked") == live["success_count"] and recon.get("matched") == recon["checked"])
    r = c.post(f"/api/runs/{live['id']}/reconcile", headers=faculty)
    again = r.json()
    ok("reconcile: on demand re-read stores a fresh result",
       r.status_code == 200 and again["reconciliation"]["matched"] == live["success_count"]
       and again["reconciliation"]["at"] != recon.get("at"))
    ok("reconcile: audited", audit_has(faculty, "RUN_RECONCILED", live["id"]))


def test_extension_v2(faculty):
    batch, rows = make_batch(faculty, exam_id=3, count=10, offset=60, base_mark=5)
    row_ids = list(rows)
    r = c.post(f"/api/extension/batches/{batch['id']}/run", headers=faculty,
               json={"portal_url": "http://localhost:9000/entry/ARI305-IA1"})
    rid = r.json()["run_id"]
    run = c.get(f"/api/runs/{rid}", headers=faculty).json()
    active = c.get("/api/portal/profiles/active", headers=faculty).json()
    ok("extension: run opened on the extension channel with the active profile",
       r.status_code == 201 and run["channel"] == "extension"
       and run["profile_id"] == active["id"] and run["profile_name"] == active["name"])
    ok("extension: the engine refuses the batch while the extension runs",
       c.post(f"/api/batches/{batch['id']}/runs", headers=faculty,
              json={"mode": "dry_run"}).status_code == 409)

    def ev(i, action="row.fill", status="SUCCESS", duration=0, **extra):
        body = {"batch_row_id": row_ids[i], "action": action, "status": status,
                "message": f"{rows[row_ids[i]]} {action}", "duration_ms": duration,
                "client_event_id": str(uuid.uuid4())}
        body.update(extra)
        return body

    first = [ev(i, duration=100 * (i + 1)) for i in range(4)] + [
        {"action": "locator.healed", "status": "WARNING", "message": "healed",
         "client_event_id": str(uuid.uuid4()),
         "meta": {"element": "marks_input", "candidate": "#marks_x", "index": 1}},
        {"action": "portal.page", "status": "INFO", "message": "page 1",
         "client_event_id": str(uuid.uuid4()), "meta": {"page": 1, "of": 1}},
        {"action": "row.retry", "status": "WARNING", "message": "retrying", "attempt": 1,
         "client_event_id": str(uuid.uuid4()), "meta": {"attempt": 1, "error": "detached"}},
        ev(4, action="row.fail", status="FAILED", attempt=3),
    ]
    run = c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
                 json={"events": first}).json()
    ok("events: a batch of events is accepted and counted",
       (run["success_count"], run["failure_count"], run["processed_rows"],
        run["checkpoint_index"]) == (4, 1, 5, 5))
    ok("events: telemetry counters follow the actions (heal, retry, page)",
       (run["heal_count"], run["retry_count"], run["page_count"]) == (1, 1, 1))
    stored = len(events_of(faculty, rid))
    replay = c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
                    json={"events": first}).json()
    ok("events: replaying the same client_event_ids changes nothing",
       (replay["success_count"], replay["failure_count"], replay["processed_rows"])
       == (4, 1, 5) and len(events_of(faculty, rid)) == stored)
    single = c.post(f"/api/extension/runs/{rid}/events", headers=faculty, json=first[0]).json()
    ok("events: a single replayed event is ignored too",
       single["success_count"] == 4 and len(events_of(faculty, rid)) == stored)

    # The same outbox batch delivered several times at once (a retry racing
    # the first delivery): the unique (run, client_event_id) index settles it.
    racing = [{"action": "portal.page", "status": "INFO", "message": f"race {i}",
               "client_event_id": str(uuid.uuid4()), "meta": {"page": 1, "of": 1}}
              for i in range(3)]
    barrier = threading.Barrier(6)

    def deliver(_i):
        with httpx.Client(base_url=BASE_URL, timeout=120) as own:
            barrier.wait()
            return own.post(f"/api/extension/runs/{rid}/events", headers=faculty,
                            json={"events": racing}).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = list(pool.map(deliver, range(6)))
    after_race = events_of(faculty, rid)
    keys = {e["message"] for e in after_race if e["message"].startswith("race ")}
    ok(f"events: 6 simultaneous deliveries of one batch all succeed ({sorted(set(codes))})",
       set(codes) == {200})
    ok("events: ...and store each event exactly once",
       len(after_race) == stored + 3 and keys == {f"race {i}" for i in range(3)})
    ok("events: sequence numbers stay unique and gap-free",
       [e["sequence"] for e in after_race] == list(range(1, len(after_race) + 1)))
    stored = len(after_race)
    c.post(f"/api/extension/runs/{rid}/events", headers=faculty, json=ev(5, duration=500))
    fixed = c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
                   json=ev(4, duration=600, attempt=4)).json()
    ok("events: a record counts once, by its latest outcome",
       (fixed["success_count"], fixed["failure_count"], fixed["processed_rows"]) == (6, 0, 6))
    batch_rows = {r["id"]: r for r in c.get(f"/api/batches/{batch['id']}/rows",
                                            headers=faculty).json()}
    ok("events: a record filled after failing is no longer FAILED",
       batch_rows[row_ids[4]]["final_status"] == "READY")
    events = events_of(faculty, rid)
    healed = first_event(events, "locator.healed")
    fill = first_event(events, "row.fill")
    ok("events: meta stored as an object, duration and attempt kept",
       healed["meta"] == {"element": "marks_input", "candidate": "#marks_x", "index": 1}
       and fill["duration_ms"] == 100 and first_event(events, "row.fail")["attempt"] == 3)
    stranger = {"batch_row_id": 987654321, "action": "row.fill", "status": "SUCCESS"}
    ok("events: a record outside the run is rejected (400)",
       c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
              json=stranger).status_code == 400)
    ok("events: an unknown status is rejected (422)",
       c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
              json={"action": "row.fill", "status": "GREAT"}).status_code == 422)

    paused = c.post(f"/api/extension/runs/{rid}/pause", headers=faculty,
                    json={"reason": "Portal session expired - sign in again."}).json()
    ok("pause: run is PAUSED", paused["status"] == "PAUSED")
    ok("pause: run.paused event carries the reason",
       first_event(events_of(faculty, rid), "run.paused")["message"].startswith("Portal session"))
    ok("pause: pausing twice is harmless",
       c.post(f"/api/extension/runs/{rid}/pause", headers=faculty,
              json={"reason": "again"}).json()["status"] == "PAUSED")
    ok("pause: queued events still land while paused",
       c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
              json=ev(6, duration=700)).status_code == 200)
    ok("pause: a paused run still blocks other runs on the batch",
       c.post(f"/api/extension/batches/{batch['id']}/run", headers=faculty,
              json={}).status_code == 409)
    resumed = c.post(f"/api/extension/runs/{rid}/resume", headers=faculty, json={}).json()
    ok("resume: run is RUNNING again with a run.resumed event",
       resumed["status"] == "RUNNING"
       and first_event(events_of(faculty, rid), "run.resumed") is not None)
    ok("resume: resuming a running run is harmless",
       c.post(f"/api/extension/runs/{rid}/resume", headers=faculty).json()["status"] == "RUNNING")

    fin = c.post(f"/api/extension/runs/{rid}/finish", headers=faculty,
                 json={"status": "PARTIAL"}).json()
    durations = sorted([100, 200, 300, 400, 500, 600, 700])
    ok(f"finish: duration and row latency computed (avg {fin['avg_row_ms']}, "
       f"p95 {fin['p95_row_ms']})",
       fin["status"] == "PARTIAL" and fin["duration_ms"] > 0
       and fin["avg_row_ms"] == sum(durations) // len(durations)
       and fin["p95_row_ms"] == durations[math.ceil(0.95 * len(durations)) - 1])
    ok("finish: events after finish are refused",
       c.post(f"/api/extension/runs/{rid}/events", headers=faculty,
              json=ev(7)).status_code == 409)
    ok("finish: pause after finish is refused",
       c.post(f"/api/extension/runs/{rid}/pause", headers=faculty, json={}).status_code == 409)
    metrics = c.get(f"/api/runs/{rid}/metrics", headers=faculty).json()
    ok("metrics: extension run has duration, latency and timeline",
       metrics["duration_ms"] == fin["duration_ms"] and metrics["avg_row_ms"] == fin["avg_row_ms"]
       and len(metrics["timeline"]) == len(events_of(faculty, rid)))
    ok("extension: finished run is neither resumable nor retryable by the engine",
       not fin["can_resume"] and not fin["can_retry"])

    second = c.post(f"/api/extension/batches/{batch['id']}/run", headers=faculty, json={})
    sid = second.json()["run_id"]
    cancelled = c.post(f"/api/runs/{sid}/cancel", headers=faculty).json()
    ok("cancel: an extension run is closed at once from the web app",
       second.status_code == 201 and cancelled["status"] == "CANCELLED")
    late = c.post(f"/api/extension/runs/{sid}/events", headers=faculty, json=ev(0))
    ok("cancel: the extension's later reports are refused with RUN_CLOSED",
       late.status_code == 409 and late.json().get("error_code") == "RUN_CLOSED"
       and late.json().get("run_status") == "CANCELLED")
    closed = c.post(f"/api/extension/runs/{sid}/finish", headers=faculty,
                    json={"status": "COMPLETED", "portal_reference": "REF-LATE"})
    ok("cancel: 'Record as complete' cannot reopen a cancelled run",
       closed.status_code == 409
       and c.get(f"/api/runs/{sid}", headers=faculty).json()["status"] == "CANCELLED")
    ok("cancel: the extension's own cancel afterwards is a harmless repeat",
       c.post(f"/api/extension/runs/{sid}/finish", headers=faculty,
              json={"status": "CANCELLED"}).status_code == 200)
    page = c.get("/api/runs", headers=faculty, params={"channel": "extension"}).json()
    ok("fleet: channel=extension lists extension runs only",
       {rid, sid} <= {r["id"] for r in page["items"]}
       and all(r["channel"] == "extension" for r in page["items"]))


STREAM_EXPIRY = {"token": None, "run": None, "issued": 0.0}


def test_stream_token_expiry():
    """The token issued at the start of the suite is two minutes old by now."""
    if not STREAM_EXPIRY["token"]:
        ok("stream: expiry check has a token to check", False)
        return
    wait = 125 - (time.monotonic() - STREAM_EXPIRY["issued"])
    if wait > 0:
        print(f"   waiting {wait:.0f} s for the first stream token to expire", flush=True)
        time.sleep(wait)
    r = c.get(f"/api/runs/{STREAM_EXPIRY['run']}/stream", params={"st": STREAM_EXPIRY["token"]})
    ok("stream: an expired stream token is refused (401)", r.status_code == 401)


def test_follow_up_gates(faculty, admin):
    """resume / retry-failed never reopen a rejected batch or a superseded run."""
    previous = c.get("/api/settings", headers=admin).json()["values"]["require_dry_run"]
    set_settings(admin, {"require_dry_run": "false"})
    try:
        batch, _ = make_batch(faculty, exam_id=2, count=4, offset=30, base_mark=14)
        live = c.post(f"/api/batches/{batch['id']}/runs", headers=faculty,
                      json={"mode": "live", "scheduled_for": iso_in(3600)}).json()
        ok("gates: reject is refused while a live run is queued",
           c.post(f"/api/batches/{batch['id']}/reject", headers=faculty,
                  json={"reason": "late correction"}).status_code == 409)
        cancelled = c.post(f"/api/runs/{live['id']}/cancel", headers=faculty).json()
        ok("gates: a withdrawn live run is resumable while the batch is approved",
           cancelled["status"] == "CANCELLED" and cancelled["can_resume"] is True)
        r = c.post(f"/api/batches/{batch['id']}/reject", headers=faculty,
                   json={"reason": "late correction"})
        ok("gates: the batch is rejected", r.status_code == 200
           and r.json()["status"] == "REJECTED")
        view = c.get(f"/api/runs/{live['id']}", headers=faculty).json()
        ok("gates: a rejected batch takes resume away", view["can_resume"] is False)
        r = c.post(f"/api/runs/{live['id']}/resume", headers=faculty)
        ok("gates: resuming a live run of a rejected batch is 409",
           r.status_code == 409 and "rejected" in r.json()["message"].lower())
        ok("gates: nothing was queued and the batch stays REJECTED",
           len(c.get(f"/api/batches/{batch['id']}/runs", headers=faculty).json()) == 1
           and c.get(f"/api/batches/{batch['id']}", headers=faculty).json()["status"]
           == "REJECTED")

        batch, _ = make_batch(faculty, exam_id=3, count=4, offset=110, base_mark=16)
        parent = c.post(f"/api/batches/{batch['id']}/runs", headers=faculty,
                        json={"mode": "dry_run", "scheduled_for": iso_in(3600)}).json()
        c.post(f"/api/runs/{parent['id']}/cancel", headers=faculty)
        child = c.post(f"/api/runs/{parent['id']}/resume", headers=faculty).json()
        done = wait_for(faculty, child["id"])
        ok(f"gates: the resumed run finished ({done['status']})",
           done["status"] in ("COMPLETED", "PARTIAL", "FAILED"))
        again = c.post(f"/api/runs/{parent['id']}/resume", headers=faculty)
        ok("gates: a run that was already resumed cannot be resumed again",
           again.status_code == 409 and f"#{child['id']}" in again.json()["message"]
           and c.get(f"/api/runs/{parent['id']}", headers=faculty).json()["can_resume"]
           is False)
    finally:
        set_settings(admin, {"require_dry_run": previous})


def main_suite():
    token, faculty = login(*FACULTY)
    _, admin = login(*ADMIN)
    test_profiles(faculty, admin)
    test_recorder_upload(faculty, admin)
    batch, _, dry = test_dry_run_observability(faculty, token)
    test_queue(faculty, admin, batch)
    test_fleet_and_overview(faculty, dry)
    test_live_and_reconcile(faculty, batch)
    test_extension_v2(faculty)
    test_follow_up_gates(faculty, admin)
    overview = c.get("/api/automation/overview", headers=faculty).json()
    ok("overview: heals and retries reported by the extension are counted",
       overview["totals"]["heals"] >= 1 and overview["totals"]["retries"] >= 1)
    test_stream_token_expiry()


# ---------------------------------------------------- worker-crash recovery
def interrupt_prepare(db_path):
    """Queue a dry run far in the future, then rewrite it as a RUNNING run
    whose worker stopped sending heartbeats ten minutes ago."""
    _, faculty = login(*FACULTY)
    batch, rows = make_batch(faculty, exam_id=2, count=6, offset=90, base_mark=30)
    run = c.post(f"/api/batches/{batch['id']}/runs", headers=faculty,
                 json={"mode": "dry_run", "scheduled_for": iso_in(86400)}).json()
    stale = (datetime.now(timezone.utc).replace(tzinfo=None)
             - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S.%f")
    with sqlite3.connect(db_path, timeout=30) as conn:
        changed = conn.execute(
            "UPDATE automation_runs SET status='RUNNING', scheduled_for=NULL, "
            "worker_id=?, heartbeat_at=?, checkpoint_index=2, processed_rows=2, "
            "success_count=2 WHERE id=? AND status='QUEUED' AND worker_id=''",
            (f"crashed-host:4242:{run['id']}", stale, run["id"])).rowcount
    current = c.get(f"/api/runs/{run['id']}", headers=faculty).json()
    ok(f"interrupt: run #{run['id']} now looks RUNNING with a dead worker",
       changed == 1 and current["status"] == "RUNNING" and current["checkpoint_index"] == 2)
    print(f"INTERRUPT_RUN={run['id']}", flush=True)


def interrupt_check(run_id):
    _, faculty = login(*FACULTY)
    run = c.get(f"/api/runs/{run_id}", headers=faculty).json()
    ok(f"interrupt: recovery marked run #{run_id} INTERRUPTED",
       run["status"] == "INTERRUPTED" and run["finished_at"] and run["error_message"])
    ok("interrupt: an interrupted run is resumable", run["can_resume"] is True)
    event = first_event(events_of(faculty, run_id), "run.interrupted")
    ok("interrupt: run.interrupted event says what it was",
       event is not None and event["meta"]["previous_status"] == "RUNNING")
    ok("interrupt: audited", audit_has(faculty, "RUN_INTERRUPTED", run_id))
    r = c.post(f"/api/runs/{run_id}/resume", headers=faculty)
    child = r.json()
    ok("interrupt: resume continues from the checkpoint",
       r.status_code == 201 and child["resumed_from_run_id"] == run_id
       and child["total_rows"] == run["total_rows"] - 2)
    done = wait_for(faculty, child["id"])
    ok(f"interrupt: resumed run completed ({done['success_count']} records)",
       done["status"] == "COMPLETED" and done["success_count"] == child["total_rows"])
    ok("interrupt: the interrupted run stays INTERRUPTED",
       c.get(f"/api/runs/{run_id}", headers=faculty).json()["status"] == "INTERRUPTED")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--interrupt-prepare", action="store_true")
    parser.add_argument("--db", help="backend SQLite file (for --interrupt-prepare)")
    parser.add_argument("--interrupt-check", type=int, metavar="RUN_ID")
    args = parser.parse_args()
    if args.interrupt_prepare:
        if not args.db:
            parser.error("--interrupt-prepare needs --db")
        interrupt_prepare(args.db)
    elif args.interrupt_check:
        interrupt_check(args.interrupt_check)
    else:
        main_suite()
    print(f"AUTOMATION API: {results['pass']} passed, {results['fail']} failed", flush=True)
    sys.exit(1 if results["fail"] else 0)
