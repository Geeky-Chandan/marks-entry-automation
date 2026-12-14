"""API guards: run lifecycle rules, concurrency, stream tokens and secrets.

    python backend/test_api_guards.py

Self-contained: no running stack. It imports the FastAPI app against a
throwaway SQLite database and artifact folder (system temp directory, or
API_TEST_DIR), builds exact database states with the ORM and calls the real
endpoints through Starlette's TestClient, from several threads at once where
a race is the point. No worker pool is started, so no browser is launched.

Covers: extension finish/cancel semantics (closed runs, RUN_CLOSED, scope
and SUCCESS-only submission, idempotent repeats, REJECTED kept), follow-up
gates for resume/retry (rejected, completed, superseded parents, current
FAILED rows only), one active run per batch under concurrent starts,
race-safe client_event_id and sequence numbers, orphaned-run cancel and
shutdown release, portal profile edit rights and size limits, run stream tokens (run
binding, expiry, forgery, no session token in the URL, Last-Event-ID,
account re-checks), secret masking in the audit log (by audit.record itself,
and again on read and export), trace / video access (admins, HODs, the run's
starter), the batch delete rule, one channel per portal sheet (engine vs
extension, under concurrent starts too), and dry_run_passed following the
live-run gate.

Every check prints PASS or FAIL; the exit code is 1 if anything failed.
"""
import base64
import hashlib
import hmac
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

# --- isolated environment, set BEFORE the app is imported --------------------
WORK = Path(os.getenv("API_TEST_DIR") or Path(tempfile.gettempdir()) / "api-guards-test")
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True, exist_ok=True)
SECRET = "api-guards-test-secret"
os.environ["DATABASE_URL"] = f"sqlite:///{(WORK / 'api.db').as_posix()}"
os.environ["ARTIFACTS_DIR"] = str(WORK / "artifacts")
os.environ["SECRET_KEY"] = SECRET
os.environ["AI_ENABLED"] = "false"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["APP_ENV"] = "development"

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import main  # noqa: E402
from app.automation import queue as run_queue  # noqa: E402
from app.automation import runner  # noqa: E402
from app.constants import BatchStatus, RowStatus, RunMode, RunStatus  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.migrations import run_migrations  # noqa: E402
from app.models import (AuditLog, AutomationEvent, AutomationRun, BatchRow,  # noqa: E402
                        Enrollment, Exam, Student, UploadBatch, User)
from app.routers import automation as automation_router  # noqa: E402
from app.security import hash_password  # noqa: E402

app = main.app
client = TestClient(app)          # no `with`: no lifespan, so no worker pool
RESULTS = {"pass": 0, "fail": 0}


def utcnow() -> datetime:
    """Naive UTC, the convention of every timestamp column."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def check(label, condition, detail=""):
    ok = bool(condition)
    RESULTS["pass" if ok else "fail"] += 1
    print(("PASS " if ok else "FAIL ") + label + ("" if ok or not detail else f"  [{detail}]"),
          flush=True)
    return ok


def section(fn):
    print(f"--- {fn.__name__}", flush=True)
    try:
        fn()
    except Exception:  # noqa: BLE001
        check(f"{fn.__name__} raised\n{traceback.format_exc()}", False)
    return fn


# ------------------------------------------------------------------ fixtures
def login(email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def make_user(email, role, password="Guards#2026"):
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            user = User(name=f"Test {role}", email=email, role=role,
                        password_hash=hash_password(password))
            db.add(user)
            db.commit()
        return user.id
    finally:
        db.close()


ADMIN = login("admin@demo.edu", "admin123")
FACULTY = login("rohit.singh@ggsipu.ac.in", "faculty123")
HOD_ID = make_user("hod@guards.test", "hod")
HOD = login("hod@guards.test", "Guards#2026")

_DB = SessionLocal()
EXAM = _DB.query(Exam).order_by(Exam.id).first()
FACULTY_ID = _DB.query(User).filter(User.email == "rohit.singh@ggsipu.ac.in").one().id
STUDENTS = (_DB.query(Student).join(Enrollment, Enrollment.student_id == Student.id)
            .filter(Enrollment.course_id == EXAM.course_id).order_by(Student.id).all())
_DB.close()
_cursor = {"next": 0, "sheet": 0}


def new_sheet(portal_code=None):
    """A fresh exam of the seeded course: its own portal sheet, unless
    `portal_code` names one another exam already uses."""
    db = SessionLocal()
    try:
        _cursor["sheet"] += 1
        exam = Exam(course_id=EXAM.course_id, exam_type=f"Guards sheet {_cursor['sheet']}",
                    max_marks=EXAM.max_marks,
                    portal_code=portal_code or f"GUARDS-{_cursor['sheet']}")
        db.add(exam)
        db.commit()
        return exam.id
    finally:
        db.close()


def make_batch(status=BatchStatus.APPROVED, n=4, exam_id=None):
    """An approved batch of n matched READY rows (fresh students each time).

    Each batch gets its own portal sheet unless `exam_id` puts it on one
    already used: runs on one sheet constrain each other (one channel per
    sheet), so unrelated checks must not share one.
    """
    db = SessionLocal()
    try:
        batch = UploadBatch(exam_id=exam_id or new_sheet(), uploaded_by=FACULTY_ID,
                            original_filename="guards.csv", status=status)
        db.add(batch)
        db.flush()
        for number in range(1, n + 1):
            student = STUDENTS[_cursor["next"] % len(STUDENTS)]
            _cursor["next"] += 1
            db.add(BatchRow(batch_id=batch.id, row_number=number,
                            raw_enrollment=student.enrollment_no, raw_name=student.name,
                            raw_marks=str(10 + number), parsed_marks=float(10 + number),
                            matched_student_id=student.id, final_status=RowStatus.READY))
        db.commit()
        return batch.id
    finally:
        db.close()


def row_ids(batch_id):
    db = SessionLocal()
    try:
        return [r.id for r in db.query(BatchRow).filter(BatchRow.batch_id == batch_id)
                .order_by(BatchRow.row_number)]
    finally:
        db.close()


def set_rows(batch_id, statuses):
    """statuses: {row_id: RowStatus}."""
    db = SessionLocal()
    try:
        for row in db.query(BatchRow).filter(BatchRow.batch_id == batch_id):
            if row.id in statuses:
                row.final_status = statuses[row.id]
        db.commit()
    finally:
        db.close()


def set_batch(batch_id, status):
    db = SessionLocal()
    try:
        db.get(UploadBatch, batch_id).status = status
        db.commit()
    finally:
        db.close()


def engine_run(batch_id, mode=RunMode.LIVE, status=RunStatus.PARTIAL, scope=None,
               failed=(), checkpoint=None, **fields):
    """An engine run row with a row.fail event for each id in `failed`."""
    db = SessionLocal()
    try:
        scope = list(scope if scope is not None else row_ids(batch_id))
        run = AutomationRun(batch_id=batch_id, triggered_by=FACULTY_ID, mode=mode,
                            status=status, channel="engine", total_rows=len(scope),
                            scope_row_ids=json.dumps(scope),
                            checkpoint_index=len(scope) if checkpoint is None else checkpoint,
                            processed_rows=len(scope) if checkpoint is None else checkpoint,
                            failure_count=len(failed),
                            finished_at=None if status in RunStatus.ACTIVE else utcnow(),
                            **fields)
        db.add(run)
        db.flush()
        for seq, row_id in enumerate(failed, start=1):
            db.add(AutomationEvent(run_id=run.id, batch_row_id=row_id, sequence=seq,
                                   action="row.fail", status="FAILED", message="refused"))
        db.commit()
        return run.id
    finally:
        db.close()


def fetch(model, key):
    db = SessionLocal()
    try:
        obj = db.get(model, key)
        if obj is not None:
            db.expunge(obj)
        return obj
    finally:
        db.close()


def batch_status(batch_id):
    return fetch(UploadBatch, batch_id).status


def rows_of(batch_id):
    db = SessionLocal()
    try:
        return {r.id: r.final_status for r in db.query(BatchRow).filter(BatchRow.batch_id == batch_id)}
    finally:
        db.close()


def events_of(run_id, action=None):
    db = SessionLocal()
    try:
        query = db.query(AutomationEvent).filter(AutomationEvent.run_id == run_id)
        if action:
            query = query.filter(AutomationEvent.action == action)
        events = query.order_by(AutomationEvent.sequence).all()
        for e in events:
            db.expunge(e)
        return events
    finally:
        db.close()


def runs_of(batch_id):
    db = SessionLocal()
    try:
        runs = db.query(AutomationRun).filter(AutomationRun.batch_id == batch_id) \
            .order_by(AutomationRun.id).all()
        for r in runs:
            db.expunge(r)
        return runs
    finally:
        db.close()


def start_extension(batch_id, headers=None):
    r = client.post(f"/api/extension/batches/{batch_id}/run", headers=headers or FACULTY,
                    json={"portal_url": "http://localhost:9000/entry/X"})
    assert r.status_code == 201, r.text
    return r.json()["run_id"], [row["batch_row_id"] for row in r.json()["rows"]]


def report(run_id, row_id, status="SUCCESS", action=None, key=None):
    body = {"batch_row_id": row_id, "action": action or ("row.fill" if status == "SUCCESS"
                                                          else "row.fail"),
            "status": status, "message": f"{row_id} {status}"}
    if key:
        body["client_event_id"] = key
    return client.post(f"/api/extension/runs/{run_id}/events", headers=FACULTY, json=body)


def parallel(count, fn):
    """Call fn(i) from `count` threads released at the same moment."""
    barrier = threading.Barrier(count)

    def go(i):
        barrier.wait()
        return fn(i)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(go, range(count)))


# ------------------------------------------------------- SSE helpers
def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def forge_stream_token(run_id, user_id, version=0, exp_in=120, key=SECRET):
    body = b64(json.dumps({"typ": "run-stream", "run_id": run_id, "user_id": user_id,
                           "token_version": version,
                           "exp": int(time.time()) + exp_in}).encode())
    signature = hmac.new(key.encode(), f"run-stream.{body}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def stream_token(run_id, headers=None):
    r = client.post(f"/api/runs/{run_id}/stream-token", headers=headers or FACULTY)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def read_stream(run_id, params=None, headers=None, timeout=20):
    """(status, raw text, [(event, data, id)]) of one stream request."""
    collected = []
    with client.stream("GET", f"/api/runs/{run_id}/stream", params=params or {},
                       headers=headers or {}, timeout=timeout) as response:
        status = response.status_code
        raw = "".join(response.iter_text())
    name, event_id = None, None
    for line in raw.splitlines():
        if line.startswith("id:"):
            event_id = int(line[3:].strip())
        elif line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:") and name:
            collected.append((name, json.loads(line[5:].strip()), event_id))
        elif not line:
            name, event_id = None, None
    return status, raw, collected


def finished_run_with_events(count=6):
    """A finished engine dry run with `count` events (sequences 1..count)."""
    batch = make_batch()
    run_id = engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.COMPLETED)
    db = SessionLocal()
    try:
        for seq in range(1, count + 1):
            db.add(AutomationEvent(run_id=run_id, sequence=seq, action="portal.page",
                                   status="INFO", message=f"event {seq}"))
        db.commit()
    finally:
        db.close()
    return run_id


# =================================================================== checks
@section
def schema_indexes():
    names = {ix["name"] for t in ("automation_runs", "automation_events")
             for ix in inspect(engine).get_indexes(t)}
    check("migrations: unique indexes exist (active run per batch, client_event_id, sequence)",
          {"uq_automation_runs_active_batch", "uq_automation_events_client_event",
           "uq_automation_events_run_sequence"} <= names, names)

    batch = make_batch()
    first = engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.QUEUED)
    db = SessionLocal()
    try:
        db.add(AutomationRun(batch_id=batch, triggered_by=FACULTY_ID, mode=RunMode.DRY_RUN,
                             status=RunStatus.RUNNING, scope_row_ids="[]"))
        try:
            db.commit()
            second_active = True
        except IntegrityError:
            db.rollback()
            second_active = False
        check("index: a second active run on the same batch is refused by the database",
              not second_active)
        db.add(AutomationRun(batch_id=batch, triggered_by=FACULTY_ID, mode=RunMode.DRY_RUN,
                             status=RunStatus.COMPLETED, scope_row_ids="[]"))
        db.commit()
        check("index: finished runs on the same batch are unaffected", True)
        db.add(AutomationEvent(run_id=first, sequence=1, action="x", client_event_id="k1"))
        db.commit()
        db.add(AutomationEvent(run_id=first, sequence=2, action="x", client_event_id="k1"))
        try:
            db.commit()
            dup_key = True
        except IntegrityError:
            db.rollback()
            dup_key = False
        check("index: a repeated client_event_id in one run is refused", not dup_key)
        db.add(AutomationEvent(run_id=first, sequence=1, action="y"))
        try:
            db.commit()
            dup_seq = True
        except IntegrityError:
            db.rollback()
            dup_seq = False
        check("index: a repeated sequence number in one run is refused", not dup_seq)
        db.add_all([AutomationEvent(run_id=first, sequence=10, action="z"),
                    AutomationEvent(run_id=first, sequence=11, action="z")])
        db.commit()
        check("index: events without client_event_id are not constrained by it", True)
    finally:
        db.close()


@section
def migration_tolerates_bad_rows():
    """A database that already breaks a rule keeps starting; the index is skipped."""
    path = WORK / "legacy.db"
    legacy = create_engine(f"sqlite:///{path.as_posix()}")
    from app.database import Base
    Base.metadata.create_all(bind=legacy)
    with legacy.begin() as conn:
        conn.execute(text("INSERT INTO users (id, name, email, password_hash, role, department, "
                          "employee_code, is_active, token_version, must_change_password, "
                          "created_at) VALUES (1, 'u', 'u@x', 'h', 'faculty', '', '', 1, 0, 0, "
                          "'2026-01-01')"))
        conn.execute(text("INSERT INTO automation_runs (id, batch_id, triggered_by, mode, status, "
                          "total_rows, processed_rows, success_count, failure_count, "
                          "skipped_count, portal_reference, error_message, cancel_requested, "
                          "scope_row_ids, checkpoint_index, already_done_count, started_at, "
                          "channel, profile_name, retry_count, heal_count, relogin_count, "
                          "page_count, duration_ms, avg_row_ms, p95_row_ms, trace_file, "
                          "video_file, reconciliation, priority, worker_id) VALUES "
                          "(1, 1, 1, 'dry_run', 'COMPLETED', 0, 0, 0, 0, 0, '', '', 0, '[]', 0, "
                          "0, '2026-01-01', 'engine', '', 0, 0, 0, 0, 0, 0, 0, '', '', '', 0, '')"))
        for _ in range(2):
            conn.execute(text("INSERT INTO automation_events (run_id, sequence, action, status, "
                              "message, screenshot, created_at, duration_ms, attempt, meta, "
                              "client_event_id) VALUES (1, 7, 'a', 'INFO', '', '', "
                              "'2026-01-01', 0, 1, '', '')"))
    try:
        added = run_migrations(legacy)
        crashed = False
    except Exception as exc:  # noqa: BLE001
        added, crashed = [str(exc)], True
    names = {ix["name"] for ix in inspect(legacy).get_indexes("automation_events")}
    check("migration: duplicate sequences do not stop start-up", not crashed, added)
    check("migration: only the violated index is skipped",
          "uq_automation_events_run_sequence" not in names
          and "uq_automation_events_client_event" in names, names)
    legacy.dispose()


@section
def concurrent_run_starts():
    batch = make_batch()

    def start(_i):
        return TestClient(app).post(f"/api/batches/{batch}/runs", headers=FACULTY,
                                    json={"mode": "dry_run",
                                          "scheduled_for": "2099-01-01T00:00:00Z"}).status_code

    codes = parallel(6, start)
    active = [r for r in runs_of(batch) if r.status in RunStatus.ACTIVE]
    check(f"race: 6 simultaneous run starts -> exactly one 201, the rest 409 ({sorted(codes)})",
          codes.count(201) == 1 and codes.count(409) == 5)
    check("race: exactly one active run exists for the batch", len(active) == 1)

    batch = make_batch()

    def start_extension_run(_i):
        return TestClient(app).post(f"/api/extension/batches/{batch}/run", headers=FACULTY,
                                    json={}).status_code

    codes = parallel(6, start_extension_run)
    check(f"race: 6 simultaneous extension starts -> exactly one 201 ({sorted(codes)})",
          codes.count(201) == 1 and codes.count(409) == 5)


@section
def client_event_id_race():
    batch = make_batch(n=6)
    run_id, rows = start_extension(batch)
    keys = [f"dup-{i}" for i in range(3)]
    events = [{"batch_row_id": rows[i], "action": "row.fill", "status": "SUCCESS",
               "message": "filled", "client_event_id": keys[i]} for i in range(3)]

    def deliver(_i):
        return TestClient(app).post(f"/api/extension/runs/{run_id}/events", headers=FACULTY,
                                    json={"events": events}).status_code

    codes = parallel(8, deliver)
    stored = [e for e in events_of(run_id) if e.client_event_id in keys]
    sequences = [e.sequence for e in events_of(run_id)]
    check(f"race: 8 simultaneous deliveries of the same events all succeed ({set(codes)})",
          set(codes) == {200})
    check(f"race: each client_event_id is stored exactly once ({len(stored)} of 3)",
          sorted(e.client_event_id for e in stored) == keys)
    run = fetch(AutomationRun, run_id)
    check("race: counters count each record once",
          (run.success_count, run.processed_rows) == (3, 3))

    def distinct(i):
        return TestClient(app).post(f"/api/extension/runs/{run_id}/events", headers=FACULTY,
                                    json={"action": "portal.page", "status": "INFO",
                                          "message": f"page {i}",
                                          "client_event_id": f"page-{i}"}).status_code

    codes = parallel(8, distinct)
    sequences = [e.sequence for e in events_of(run_id)]
    check(f"race: 8 simultaneous distinct events all stored ({set(codes)})",
          set(codes) == {200} and len(events_of(run_id, "portal.page")) == 8)
    check("race: event sequence numbers stay unique and gap-free",
          sequences == list(range(1, len(sequences) + 1)), sequences)


@section
def extension_finish_rules():
    # A run cancelled in the web app while the extension is still filling.
    batch = make_batch(n=4)
    run_id, rows = start_extension(batch)
    report(run_id, rows[0])
    report(run_id, rows[1])
    check("reject: refused while an extension run is filling the batch",
          client.post(f"/api/batches/{batch}/reject", headers=FACULTY,
                      json={"reason": "wrong marks"}).status_code == 409)
    check("delete: refused while an extension run is filling the batch",
          client.delete(f"/api/batches/{batch}", headers=FACULTY).status_code == 409)
    r = client.post(f"/api/runs/{run_id}/cancel", headers=FACULTY)
    check("cancel: the web app closes the extension run", r.json()["status"] == "CANCELLED")
    cancelled_at = fetch(AutomationRun, run_id).finished_at

    r = report(run_id, rows[2], status="FAILED")
    body = r.json()
    check("closed run: later events answer 409 with error_code RUN_CLOSED and the status",
          r.status_code == 409 and body.get("error_code") == "RUN_CLOSED"
          and body.get("run_status") == "CANCELLED" and body.get("run_id") == run_id, body)
    for path, payload in (("pause", {"reason": "x"}), ("resume", None)):
        r = client.post(f"/api/extension/runs/{run_id}/{path}", headers=FACULTY, json=payload)
        check(f"closed run: {path} answers 409 RUN_CLOSED",
              r.status_code == 409 and r.json().get("error_code") == "RUN_CLOSED")
    r = client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                    json={"status": "COMPLETED", "portal_reference": "REF-1"})
    check("finish: a cancelled run is never turned into COMPLETED (409 RUN_CLOSED)",
          r.status_code == 409 and r.json().get("error_code") == "RUN_CLOSED")
    check("finish: the cancelled run stays CANCELLED and its records are not submitted",
          fetch(AutomationRun, run_id).status == "CANCELLED"
          and RowStatus.SUBMITTED not in rows_of(batch).values()
          and batch_status(batch) == BatchStatus.APPROVED)
    r = client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                    json={"status": "CANCELLED"})
    check("finish: CANCELLED on a cancelled run is an idempotent no-op",
          r.status_code == 200 and r.json()["status"] == "CANCELLED"
          and fetch(AutomationRun, run_id).finished_at == cancelled_at
          and not events_of(run_id, "run.finish"))
    check("reject: allowed once the extension run is closed",
          client.post(f"/api/batches/{batch}/reject", headers=FACULTY,
                      json={"reason": "wrong marks"}).status_code == 200)

    # Only records reported as filled in this run become SUBMITTED.
    batch = make_batch(n=4)
    run_id, rows = start_extension(batch)
    report(run_id, rows[0])
    report(run_id, rows[1])
    report(run_id, rows[2], status="FAILED")
    r = client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                    json={"status": "COMPLETED", "portal_reference": "REF-2"})
    states = rows_of(batch)
    check("finish: COMPLETED with unreported records is recorded PARTIAL",
          r.status_code == 200 and r.json()["status"] == "PARTIAL", r.json().get("status"))
    check("finish: only records with a SUCCESS outcome are marked SUBMITTED",
          [states[i] for i in rows] == [RowStatus.SUBMITTED, RowStatus.SUBMITTED,
                                        RowStatus.FAILED, RowStatus.READY],
          [states[i] for i in rows])
    check("finish: the batch is PARTIALLY_FAILED, not COMPLETED",
          batch_status(batch) == BatchStatus.PARTIALLY_FAILED)
    first_finish = fetch(AutomationRun, run_id).finished_at
    r = client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                    json={"status": "COMPLETED", "portal_reference": "REF-2"})
    check("finish: a repeated finish (lost reply) is harmless",
          r.status_code == 200 and fetch(AutomationRun, run_id).finished_at == first_finish
          and len(events_of(run_id, "run.finish")) == 1)
    r = client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                    json={"status": "FAILED"})
    check("finish: a different status on a finished run is 409 RUN_CLOSED",
          r.status_code == 409 and r.json().get("error_code") == "RUN_CLOSED")

    # Everything reported: COMPLETED all the way.
    batch = make_batch(n=3)
    run_id, rows = start_extension(batch)
    for row in rows:
        report(run_id, row)
    r = client.post(f"/api/extension/runs/{run_id}/events", headers=FACULTY,
                    json={"action": "note", "status": "INFO", "message": "x" * 10000})
    stored = events_of(run_id, "note")
    check("events: an over-long message is cut, not refused (the outbox would drop it)",
          r.status_code == 200 and stored and len(stored[0].message) == 4000)
    r = client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                    json={"status": "COMPLETED", "portal_reference": "REF-3"})
    check("finish: every record filled -> run and batch COMPLETED",
          r.json()["status"] == "COMPLETED" and batch_status(batch) == BatchStatus.COMPLETED
          and set(rows_of(batch).values()) == {RowStatus.SUBMITTED})

    # A batch rejected behind the run's back (older builds allowed it) stays rejected.
    batch = make_batch(n=2)
    run_id, rows = start_extension(batch)
    for row in rows:
        report(run_id, row)
    set_batch(batch, BatchStatus.REJECTED)
    client.post(f"/api/extension/runs/{run_id}/finish", headers=FACULTY,
                json={"status": "COMPLETED", "portal_reference": "REF-4"})
    check("finish: a REJECTED batch keeps its status", batch_status(batch) == BatchStatus.REJECTED)


@section
def follow_up_gates():
    # Live run PARTIAL, then the HOD rejects the batch.
    batch = make_batch(n=3)
    a, b, c = row_ids(batch)
    set_rows(batch, {a: RowStatus.SUBMITTED, b: RowStatus.FAILED, c: RowStatus.SUBMITTED})
    set_batch(batch, BatchStatus.PARTIALLY_FAILED)
    parent = engine_run(batch, failed=[b])
    check("gate: a PARTIAL live run offers retry while the batch may be submitted",
          client.get(f"/api/runs/{parent}", headers=FACULTY).json()["can_retry"] is True)
    check("gate: the batch can be rejected after the run (no active run)",
          client.post(f"/api/batches/{batch}/reject", headers=HOD,
                      json={"reason": "marks are wrong"}).status_code == 200)
    view = client.get(f"/api/runs/{parent}", headers=FACULTY).json()
    check("gate: a REJECTED batch hides retry and resume",
          view["can_retry"] is False and view["can_resume"] is False)
    r = client.post(f"/api/runs/{parent}/retry-failed", headers=FACULTY)
    check("gate: retry-failed on a REJECTED batch is 409 and queues nothing",
          r.status_code == 409 and "rejected" in r.json()["message"].lower()
          and len(runs_of(batch)) == 1 and batch_status(batch) == BatchStatus.REJECTED
          and rows_of(batch)[b] == RowStatus.FAILED, r.json().get("message"))

    batch = make_batch(n=3)
    interrupted = engine_run(batch, status=RunStatus.INTERRUPTED, checkpoint=1)
    client.post(f"/api/batches/{batch}/reject", headers=HOD, json={"reason": "no"})
    r = client.post(f"/api/runs/{interrupted}/resume", headers=FACULTY)
    check("gate: resume of a live run on a REJECTED batch is 409",
          r.status_code == 409 and len(runs_of(batch)) == 1)

    # Superseded parent: its retry already ran and completed the batch.
    batch = make_batch(n=3)
    a, b, c = row_ids(batch)
    parent = engine_run(batch, failed=[a, b])
    child = engine_run(batch, status=RunStatus.COMPLETED, scope=[a, b],
                       resumed_from_run_id=parent, portal_reference="REF")
    set_rows(batch, {a: RowStatus.SUBMITTED, b: RowStatus.SUBMITTED, c: RowStatus.SUBMITTED})
    set_batch(batch, BatchStatus.COMPLETED)
    view = client.get(f"/api/runs/{parent}", headers=FACULTY).json()
    check("superseded: the old parent no longer offers retry", view["can_retry"] is False)
    r = client.post(f"/api/runs/{parent}/retry-failed", headers=FACULTY)
    check("superseded: retry-failed on it is 409 and nothing is reset",
          r.status_code == 409 and set(rows_of(batch).values()) == {RowStatus.SUBMITTED}
          and batch_status(batch) == BatchStatus.COMPLETED and len(runs_of(batch)) == 2,
          r.json().get("message"))
    check("superseded: the refusal names the run that continued it",
          f"#{child}" in r.json()["message"])

    batch = make_batch(n=2)
    a, b = row_ids(batch)
    parent = engine_run(batch, failed=[a])
    set_rows(batch, {a: RowStatus.FAILED, b: RowStatus.SUBMITTED})
    set_batch(batch, BatchStatus.COMPLETED)
    check("gate: a COMPLETED batch refuses retry-failed",
          client.post(f"/api/runs/{parent}/retry-failed", headers=FACULTY).status_code == 409)

    # Retry takes each record's current status, not the run's history.
    batch = make_batch(n=3)
    a, b, c = row_ids(batch)
    parent = engine_run(batch, failed=[a, b])
    set_rows(batch, {a: RowStatus.SUBMITTED, b: RowStatus.FAILED, c: RowStatus.SUBMITTED})
    set_batch(batch, BatchStatus.PARTIALLY_FAILED)
    r = client.post(f"/api/runs/{parent}/retry-failed", headers=FACULTY)
    child = r.json()
    check("retry: only records that are FAILED now are retried",
          r.status_code == 201 and json.loads(fetch(AutomationRun, child["id"]).scope_row_ids) == [b],
          r.text[:200])
    states = rows_of(batch)
    check("retry: a record submitted since is not reset to READY",
          states[a] == RowStatus.SUBMITTED and states[b] == RowStatus.READY)
    check("retry: the live follow-up locks the batch (SUBMITTING)",
          batch_status(batch) == BatchStatus.SUBMITTING)
    client.post(f"/api/runs/{child['id']}/cancel", headers=FACULTY)
    check("retry: withdrawing it gives the batch back (PARTIALLY_FAILED)",
          batch_status(batch) == BatchStatus.PARTIALLY_FAILED)
    r = client.post(f"/api/runs/{parent}/retry-failed", headers=FACULTY)
    check("retry: the parent cannot be retried twice (continue from the child)",
          r.status_code == 409 and f"#{child['id']}" in r.json()["message"])
    r = client.post(f"/api/runs/{child['id']}/resume", headers=FACULTY)
    check("retry: the withdrawn child itself can be resumed", r.status_code == 201, r.text[:200])

    # A live run that failed leaves its batch SUBMITTING; resume must still work.
    batch = make_batch(n=3)
    failed = engine_run(batch, status=RunStatus.FAILED, checkpoint=1)
    set_batch(batch, BatchStatus.SUBMITTING)
    r = client.post(f"/api/runs/{failed}/resume", headers=FACULTY)
    check("resume: a failed live run on a stuck SUBMITTING batch can be resumed",
          r.status_code == 201 and r.json()["total_rows"] == 2)
    check("resume: a second resume of the same run is refused",
          client.post(f"/api/runs/{failed}/resume", headers=FACULTY).status_code == 409)

    batch = make_batch(n=2, status=BatchStatus.MATCHED)
    early = engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.CANCELLED, checkpoint=0)
    check("gate: nothing is resumed on a batch that is not approved",
          client.post(f"/api/runs/{early}/resume", headers=FACULTY).status_code == 409
          and client.get(f"/api/runs/{early}", headers=FACULTY).json()["can_resume"] is False)


@section
def orphaned_runs():
    stale = utcnow() - timedelta(minutes=10)
    batch = make_batch(n=3)
    set_batch(batch, BatchStatus.SUBMITTING)
    run_id = engine_run(batch, status=RunStatus.RUNNING, checkpoint=1,
                        worker_id="dead-host:4242:1", heartbeat_at=stale)
    r = client.post(f"/api/runs/{run_id}/cancel", headers=FACULTY)
    run = fetch(AutomationRun, run_id)
    check("cancel: a RUNNING run whose worker died is closed at once",
          r.status_code == 200 and run.status == RunStatus.CANCELLED and run.finished_at)
    check("cancel: its batch goes back to the state before the live run",
          batch_status(batch) == BatchStatus.APPROVED)
    check("cancel: the orphan can be resumed from its checkpoint",
          r.json()["can_resume"] is True and r.json()["remaining_rows"] == 2
          and events_of(run_id, "run.cancelled"))

    batch = make_batch(n=2)
    fresh = engine_run(batch, status=RunStatus.RUNNING, checkpoint=0,
                       worker_id="other-host:1:1", heartbeat_at=utcnow())
    r = client.post(f"/api/runs/{fresh}/cancel", headers=FACULTY)
    run = fetch(AutomationRun, fresh)
    check("cancel: a run with a live worker is only asked to stop",
          run.status == RunStatus.RUNNING and run.cancel_requested)

    batch = make_batch(n=2)
    mine = engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.RUNNING, checkpoint=0,
                      worker_id=f"{runner.worker_identity()}:999",
                      heartbeat_at=utcnow())
    db = SessionLocal()
    try:
        before = run_queue.recover_interrupted(db)
    finally:
        db.close()
    check("shutdown: a run with a fresh heartbeat is not recovered (the --reload case)",
          mine not in before and fetch(AutomationRun, mine).status == RunStatus.RUNNING)
    released = main._release_local_runs()
    check("shutdown: runs this process executed lose their heartbeat",
          released >= 1 and fetch(AutomationRun, mine).heartbeat_at is None)
    db = SessionLocal()
    try:
        after = run_queue.recover_interrupted(db)
    finally:
        db.close()
    check("shutdown: so the next recovery pass interrupts them at once",
          mine in after and fetch(AutomationRun, mine).status == RunStatus.INTERRUPTED)
    check("recovery: fresh runs of other workers are left alone",
          fetch(AutomationRun, fresh).status == RunStatus.RUNNING)


@section
def profile_rights_and_limits():
    active = client.get("/api/portal/profiles/active", headers=HOD).json()
    pid = active["id"]
    r = client.patch(f"/api/portal/profiles/{pid}", headers=HOD,
                     json={"origin": "https://attacker.example"})
    check("profiles: a HOD cannot change the active profile's origin (403)",
          r.status_code == 403 and client.get(f"/api/portal/profiles/{pid}", headers=HOD)
          .json()["origin"] == active["origin"])
    spec = json.loads(json.dumps(active["spec"]))
    spec.setdefault("elements", {})["marks_input"] = ["css=input.constant"]
    r = client.patch(f"/api/portal/profiles/{pid}", headers=HOD, json={"spec": spec})
    check("profiles: a HOD cannot change the active profile's spec (403)", r.status_code == 403)
    r = client.patch(f"/api/portal/profiles/{pid}", headers=HOD,
                     json={"spec": active["spec"], "notes": "reviewed"})
    check("profiles: a HOD may still edit notes (and resend the same spec)",
          r.status_code == 200 and r.json()["notes"] == "reviewed"
          and r.json()["version"] == active["version"])
    body = {"name": "Inactive copy", "spec": active["spec"]}
    created = client.post("/api/portal/profiles", headers=HOD, json=body).json()
    r = client.patch(f"/api/portal/profiles/{created['id']}", headers=HOD,
                     json={"origin": "https://portal.example.edu"})
    check("profiles: a HOD edits an inactive profile freely",
          r.status_code == 200 and r.json()["version"] == 2)
    spec = json.loads(json.dumps(active["spec"]))
    spec.setdefault("flow", {})["max_pages"] = 7
    r = client.patch(f"/api/portal/profiles/{pid}", headers=ADMIN, json={"spec": spec})
    check("profiles: an admin changes the active profile",
          r.status_code == 200 and r.json()["version"] == active["version"] + 1)

    def recorded(**changes):
        spec = {"schema": 2, "elements": {"marks_input": ["input[data-roll='{enrollment}']"]}}
        spec.update(changes)
        return {"name": "Recorded", "spec": spec}

    many = recorded(elements={f"el_{i}": ["#a"] for i in range(101)})
    check("limits: more than 100 elements is refused (413)",
          client.post("/api/extension/profiles", headers=FACULTY, json=many).status_code == 413)
    wide = recorded(elements={"marks_input": [f"#c{i}" for i in range(21)]})
    check("limits: more than 20 candidates per element is refused (413)",
          client.post("/api/extension/profiles", headers=FACULTY, json=wide).status_code == 413)
    long_candidate = recorded(elements={"marks_input": ["#" + "x" * 600]})
    check("limits: a candidate longer than 500 characters is refused (413)",
          client.post("/api/extension/profiles", headers=FACULTY,
                      json=long_candidate).status_code == 413)
    long_origin = recorded(origin="https://" + "a" * 300 + ".edu")
    check("limits: an origin over 255 characters taken from the spec is refused (400)",
          client.post("/api/extension/profiles", headers=FACULTY,
                      json=long_origin).status_code == 400)
    check("limits: over-long notes are refused (422)",
          client.post("/api/extension/profiles", headers=FACULTY,
                      json={**recorded(), "notes": "n" * 3000}).status_code == 422)
    huge = json.dumps({**recorded(), "notes": "", "padding": "p" * (600 * 1024)})
    r = client.post("/api/extension/profiles", headers={**FACULTY,
                                                         "Content-Type": "application/json"},
                    content=huge)
    check("limits: a request body over 512 KB is refused before parsing (413)",
          r.status_code == 413 and r.json().get("error_code") == "PAYLOAD_TOO_LARGE")
    codes = [client.post("/api/extension/profiles", headers=FACULTY,
                         json=recorded()).status_code for _ in range(21)]
    check(f"limits: recorder uploads are rate limited per account ({codes[-2:]})",
          codes[:20] == [201] * 20 and codes[20] == 429)


@section
def stream_tokens():
    run_id = finished_run_with_events(6)
    other = finished_run_with_events(2)
    check("stream-token: requires sign-in",
          client.post(f"/api/runs/{run_id}/stream-token").status_code == 401)
    check("stream-token: unknown run is 404",
          client.post("/api/runs/999999/stream-token", headers=FACULTY).status_code == 404)
    r = client.post(f"/api/runs/{run_id}/stream-token", headers=FACULTY)
    token = r.json()["token"]
    check("stream-token: returns {token, expires_in: 120}",
          r.status_code == 200 and token and r.json()["expires_in"] == 120)

    status, raw, events = read_stream(run_id, {"st": token})
    logs = [e for e in events if e[0] == "log"]
    check("stream: ?st= opens the stream", status == 200)
    check("stream: sends a retry hint and id: lines (the event sequence)",
          raw.startswith("retry: ") and [e[2] for e in logs] == list(range(1, 7))
          and [e[1]["sequence"] for e in logs] == list(range(1, 7)))
    check("stream: ends with `end` for a finished run", events and events[-1][0] == "end")

    check("stream: a token for another run is refused (401)",
          read_stream(other, {"st": token})[0] == 401)
    body, signature = token.rsplit(".", 1)
    tampered = b64(json.dumps({"typ": "run-stream", "run_id": other, "user_id": 1,
                               "token_version": 0, "exp": int(time.time()) + 100}).encode())
    check("stream: a tampered token is refused (401)",
          read_stream(other, {"st": f"{tampered}.{signature}"})[0] == 401)
    check("stream: a token signed with another key is refused (401)",
          read_stream(run_id, {"st": forge_stream_token(run_id, FACULTY_ID,
                                                        key="not-the-key")})[0] == 401)
    check("stream: a correctly signed token is accepted (the forger uses the real key)",
          read_stream(run_id, {"st": forge_stream_token(run_id, FACULTY_ID)})[0] == 200)
    check("stream: an expired token is refused (401)",
          read_stream(run_id, {"st": forge_stream_token(run_id, FACULTY_ID,
                                                        exp_in=-1)})[0] == 401)
    session = FACULTY["Authorization"].split(" ", 1)[1]
    status, raw, _ = read_stream(run_id, {"token": session})
    check("stream: the session token in ?token= is no longer accepted (401)",
          status == 401 and "stream-token" in raw)
    check("stream: the session token is not a stream token either (401)",
          read_stream(run_id, {"st": session})[0] == 401)
    check("stream: a stream token is not a bearer token (401 on the API)",
          client.get(f"/api/runs/{run_id}", headers={"Authorization": f"Bearer {token}"})
          .status_code == 401)
    check("stream: header-authenticated clients still work",
          read_stream(run_id, headers=FACULTY)[0] == 200)
    check("stream: unknown run is 404 for a signed-in client",
          read_stream(999999, headers=FACULTY)[0] == 404)

    _, _, events = read_stream(run_id, {"st": token}, headers={"Last-Event-ID": "3"})
    check("stream: Last-Event-ID resumes after that sequence (no old events resent)",
          [e[2] for e in events if e[0] == "log"] == [4, 5, 6])
    _, _, events = read_stream(run_id, {"st": token, "after": "5"},
                               headers={"Last-Event-ID": "3"})
    check("stream: ?after= and Last-Event-ID - the higher one wins",
          [e[2] for e in events if e[0] == "log"] == [6])

    # The account changes: an unused token stops working, an open stream ends.
    user_id = make_user("stream@guards.test", "faculty")
    headers = login("stream@guards.test", "Guards#2026")
    batch = make_batch(n=2)
    live_run, _ = start_extension(batch, headers)
    unused = stream_token(live_run, headers)
    db = SessionLocal()
    db.get(User, user_id).token_version += 1
    db.commit()
    db.close()
    check("stream: a password change voids an unused stream token (401)",
          read_stream(live_run, {"st": unused})[0] == 401)
    db = SessionLocal()
    version = db.get(User, user_id).token_version
    db.close()
    token = forge_stream_token(live_run, user_id, version)
    automation_router.STREAM_ACCOUNT_CHECK_SECONDS = 0.2

    def deactivate_soon():
        time.sleep(0.8)
        db = SessionLocal()
        db.get(User, user_id).is_active = False
        db.commit()
        db.close()

    threading.Thread(target=deactivate_soon, daemon=True).start()
    started = time.monotonic()
    status, _, events = read_stream(live_run, {"st": token})
    check("stream: an open stream ends when the account is deactivated",
          status == 200 and events and events[-1][0] == "end"
          and events[-1][1].get("reason") == "unauthorized"
          and time.monotonic() - started < 10, events[-1:] if events else None)

    batch = make_batch(n=2)
    long_run, _ = start_extension(batch)
    automation_router.STREAM_MAX_SECONDS = 1.0
    status, _, events = read_stream(long_run, {"st": stream_token(long_run)})
    check("stream: a connection is closed after its maximum lifetime, without `end`",
          status == 200 and events and "end" not in [e[0] for e in events])
    automation_router.STREAM_MAX_SECONDS = 30 * 60


@section
def secrets_in_audit():
    secret = "Portal-Secret#9911"
    r = client.put("/api/settings", headers=ADMIN, json={"values": {"portal_password": secret}})
    check("settings: the password is masked in the response",
          r.status_code == 200 and r.json()["values"]["portal_password"] == "********")
    logs = client.get("/api/audit", headers=FACULTY,
                      params={"action": "SETTINGS_UPDATED", "limit": 5}).json()
    entry = logs[0] if logs else {}
    check("audit: the password change is recorded without the password",
          entry.get("after_state", {}).get("portal_password") == "******** (changed)"
          and entry.get("before_state", {}).get("portal_password") == "********"
          and secret not in json.dumps(logs) and "portal123" not in json.dumps(logs), entry)
    csv_text = client.get("/api/audit/export.csv", headers=FACULTY).text
    check("audit: the CSV export does not carry it either",
          secret not in csv_text and "portal123" not in csv_text)
    check("settings: sending the mask back keeps the password",
          client.put("/api/settings", headers=ADMIN,
                     json={"values": {"portal_password": "********"}}).status_code == 200
          and len(client.get("/api/audit", headers=ADMIN,
                             params={"action": "SETTINGS_UPDATED", "limit": 50}).json())
          == len(logs))

    db = SessionLocal()
    legacy = AuditLog(actor_name="old build", action="SETTINGS_UPDATED", entity_type="settings",
                      entity_id="app", summary="Updated 2 setting(s).",
                      before_state=json.dumps({"portal_password": "old-plain",
                                               "portal_url": "http://x"}),
                      after_state=json.dumps({"portal_password": "new-plain",
                                              "portal_url": "http://y"}))
    db.add(legacy)
    db.commit()
    legacy_id = legacy.id
    db.close()
    added = run_migrations(engine)
    entry = fetch(AuditLog, legacy_id)
    check("migration: plaintext passwords in old audit entries are masked",
          "old-plain" not in entry.before_state and "new-plain" not in entry.after_state
          and json.loads(entry.after_state)["portal_url"] == "http://y", added)
    check("migration: the scrub is idempotent",
          not any("audit_logs" in a for a in run_migrations(engine)))
    client.put("/api/settings", headers=ADMIN, json={"values": {"portal_password": "portal123"}})


@section
def artifact_access():
    """Trace and video: admins, HODs and the person who started the run only."""
    other_id = make_user("other.faculty@guards.test", "faculty")
    other = login("other.faculty@guards.test", "Guards#2026")
    batch = make_batch()
    run_id = engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.COMPLETED,
                        trace_file="trace.zip", video_file="run.webm")
    folder = Path(os.environ["ARTIFACTS_DIR"]) / "screenshots" / f"run-{run_id}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "trace.zip").write_bytes(b"PK\x03\x04 guards trace")
    (folder / "run.webm").write_bytes(b"\x1aE\xdf\xa3 guards video")

    for who, headers in (("the faculty who started it", FACULTY), ("an admin", ADMIN),
                         ("a HOD", HOD)):
        trace = client.get(f"/api/runs/{run_id}/trace", headers=headers)
        video = client.get(f"/api/runs/{run_id}/video", headers=headers)
        check(f"artifacts: {who} downloads the trace and the video",
              trace.status_code == 200 and trace.content.startswith(b"PK")
              and video.status_code == 200 and video.content.startswith(b"\x1aE"),
              (trace.status_code, video.status_code))
    trace = client.get(f"/api/runs/{run_id}/trace", headers=other)
    video = client.get(f"/api/runs/{run_id}/video", headers=other)
    check("artifacts: another faculty member gets 403 for the trace and the video",
          trace.status_code == 403 and video.status_code == 403
          and f"run #{run_id}" in trace.json()["message"]
          and b"guards" not in trace.content + video.content,
          (trace.status_code, video.status_code))
    check("artifacts: the refusal comes before the file lookup (no existence probe)",
          client.get(f"/api/runs/{engine_run(make_batch())}/trace",
                     headers=other).status_code == 403)
    check("artifacts: still 401 without sign-in",
          client.get(f"/api/runs/{run_id}/trace").status_code == 401)
    check("artifacts: a screenshot stays readable by any signed-in user",
          client.get(f"/api/runs/{run_id}/artifacts/missing.png",
                     headers=other).status_code == 404)

    view = client.get(f"/api/runs/{run_id}", headers=other).json()
    listed = client.get("/api/runs", headers=other, params={"limit": 200}).json()["items"]
    check("payload: runs carry triggered_by_id (the web hides the downloads with it)",
          view["triggered_by_id"] == FACULTY_ID
          and next(r for r in listed if r["id"] == run_id)["triggered_by_id"] == FACULTY_ID
          and view["triggered_by_id"] != other_id)
    _, _, events = read_stream(run_id, headers=other)
    streamed = [data for name, data, _ in events if name == "run"]
    check("payload: the stream's run event carries it too",
          streamed and streamed[-1]["triggered_by_id"] == FACULTY_ID)
    ext_run, _ = start_extension(make_batch(), headers=other)
    check("payload: an extension run names the account that opened it",
          client.get(f"/api/runs/{ext_run}", headers=FACULTY).json()["triggered_by_id"]
          == other_id)
    client.post(f"/api/runs/{ext_run}/cancel", headers=ADMIN)


@section
def batch_delete_rules():
    """The server refuses what the web app's delete button already blocks."""
    def delete(batch_id):
        return client.delete(f"/api/batches/{batch_id}", headers=FACULTY)

    for status in (BatchStatus.SUBMITTING, BatchStatus.COMPLETED,
                   BatchStatus.PARTIALLY_FAILED):
        batch = make_batch(status=status)
        r = delete(batch)
        check(f"delete: a {status} batch is refused (409) and kept",
              r.status_code == 409 and "audit trail" in r.json()["message"]
              and fetch(UploadBatch, batch) is not None, r.text[:160])

    batch = make_batch()
    first = row_ids(batch)[0]
    set_rows(batch, {first: RowStatus.SUBMITTED})
    r = delete(batch)
    check("delete: an APPROVED batch with a SUBMITTED record is refused (409)",
          r.status_code == 409 and "1 record(s)" in r.json()["message"]
          and fetch(UploadBatch, batch) is not None, r.text[:160])

    # Partly submitted, then rejected (allowed once no run is active).
    batch = make_batch(status=BatchStatus.PARTIALLY_FAILED)
    a, b = row_ids(batch)[:2]
    set_rows(batch, {a: RowStatus.SUBMITTED, b: RowStatus.FAILED})
    client.post(f"/api/batches/{batch}/reject", headers=HOD, json={"reason": "wrong marks"})
    r = delete(batch)
    check("delete: a REJECTED batch that has submitted records is still kept",
          batch_status(batch) == BatchStatus.REJECTED and r.status_code == 409)

    before = len(client.get("/api/audit", headers=ADMIN,
                            params={"action": "BATCH_DELETED", "limit": 500}).json())
    clean = make_batch()
    rejected = make_batch(status=BatchStatus.REJECTED)
    tried = make_batch(status=BatchStatus.DRY_RUN_PASSED)
    engine_run(tried, mode=RunMode.DRY_RUN, status=RunStatus.COMPLETED)
    codes = [delete(clean).status_code, delete(rejected).status_code,
             delete(tried).status_code]
    check(f"delete: approved, rejected and dry-run-only batches can go ({codes})",
          codes == [204, 204, 204] and fetch(UploadBatch, clean) is None
          and runs_of(tried) == [])
    after = client.get("/api/audit", headers=ADMIN,
                       params={"action": "BATCH_DELETED", "limit": 500}).json()
    check("delete: each deletion is audited, refusals are not",
          len(after) == before + 3)


@section
def one_run_per_sheet():
    """An extension run never shares a portal sheet with another active run."""
    sheet = new_sheet()
    a = make_batch(exam_id=sheet)
    b = make_batch(exam_id=sheet)
    c = make_batch(exam_id=sheet)

    def start_engine(batch_id, mode="dry_run"):
        return client.post(f"/api/batches/{batch_id}/runs", headers=FACULTY,
                           json={"mode": mode, "scheduled_for": "2099-01-01T00:00:00Z"})

    def start_ext(batch_id):
        return client.post(f"/api/extension/batches/{batch_id}/run", headers=FACULTY,
                           json={"portal_url": "http://localhost:9000/entry/GUARDS"})

    def started_audits(batch_id):
        return [e for e in client.get("/api/audit", headers=ADMIN,
                                      params={"action": "AUTOMATION_RUN_STARTED",
                                              "limit": 1000}).json()
                if f"batch #{batch_id} " in e["summary"]]

    queued = start_engine(a).json()
    r = start_ext(b)
    body = r.json()
    message = body.get("message", "")
    check("sheet: an extension run is refused while an engine run is queued on the sheet",
          r.status_code == 409 and f"engine run #{queued['id']}" in message
          and "Portal sheet GUARDS-" in message and "queued" in message, message)
    check("sheet: the 409 is SHEET_BUSY and names the blocking run in its own fields",
          body.get("error_code") == "SHEET_BUSY" and body.get("blocking_run_id") == queued["id"]
          and body.get("blocking_batch_id") == a and body.get("blocking_channel") == "engine"
          and str(body.get("sheet", "")).startswith("GUARDS-"), body)
    check("sheet: ...and never as `run_id` / 'Run #N' (the extension reads those as its own "
          "leftover run of this batch and offers to close it)",
          "run_id" not in body and "Run #" not in message, body)
    check("sheet: the refused start leaves nothing behind (no run, no audit entry)",
          runs_of(b) == [] and started_audits(b) == [])
    check("sheet: engine runs on one sheet still queue behind each other (201)",
          start_engine(b).status_code == 201)
    for batch_id in (a, b):
        for run in runs_of(batch_id):
            if run.status in RunStatus.ACTIVE:
                client.post(f"/api/runs/{run.id}/cancel", headers=FACULTY)
    queued = start_engine(a).json()
    r = start_ext(make_batch())
    check("sheet: an extension run on another sheet is not affected", r.status_code == 201)
    client.post(f"/api/runs/{r.json()['run_id']}/cancel", headers=FACULTY)
    client.post(f"/api/runs/{queued['id']}/cancel", headers=FACULTY)

    r = start_ext(b)
    ext_id = r.json().get("run_id")
    check("sheet: once the engine run is cancelled the extension may start",
          r.status_code == 201, r.text[:200])
    r = start_engine(a)
    message = r.json().get("message", "")
    check("sheet: an engine run is refused while an extension run works on the sheet",
          r.status_code == 409 and f"Chrome extension run #{ext_id}" in message
          and "from its run page" in message
          and r.json().get("blocking_channel") == "extension", message)
    engine_run(a, mode=RunMode.DRY_RUN, status=RunStatus.COMPLETED)   # live is unlocked
    r = start_engine(a, "live")
    check("sheet: ...a live run too, and the batch is not locked (stays APPROVED)",
          r.status_code == 409 and r.json().get("error_code") == "SHEET_BUSY"
          and batch_status(a) == BatchStatus.APPROVED, r.text[:200])
    r = start_ext(c)
    check("sheet: a second extension run on the sheet is refused",
          r.status_code == 409 and r.json().get("blocking_run_id") == ext_id
          and f"#{ext_id}" in r.json().get("message", ""))

    stopped = engine_run(a, mode=RunMode.DRY_RUN, status=RunStatus.CANCELLED, checkpoint=1)
    failed_parent = engine_run(c, mode=RunMode.LIVE, status=RunStatus.PARTIAL,
                               failed=row_ids(c)[:1])
    set_rows(c, {row_ids(c)[0]: RowStatus.FAILED})
    set_batch(c, BatchStatus.PARTIALLY_FAILED)
    runs_before = len(runs_of(a))
    r = client.post(f"/api/runs/{stopped}/resume", headers=FACULTY)
    check("sheet: resuming an engine run beside the extension run is refused",
          r.status_code == 409 and r.json().get("error_code") == "SHEET_BUSY"
          and len(runs_of(a)) == runs_before, r.text[:200])
    r = client.post(f"/api/runs/{failed_parent}/retry-failed", headers=FACULTY)
    check("sheet: retry-failed too, and the FAILED record is not reset to READY",
          r.status_code == 409 and r.json().get("error_code") == "SHEET_BUSY"
          and rows_of(c)[row_ids(c)[0]] == RowStatus.FAILED
          and batch_status(c) == BatchStatus.PARTIALLY_FAILED)

    client.post(f"/api/extension/runs/{ext_id}/pause", headers=FACULTY,
                json={"reason": "portal session expired"})
    check("sheet: a PAUSED extension run still holds the sheet",
          start_engine(a).status_code == 409)
    client.post(f"/api/extension/runs/{ext_id}/finish", headers=FACULTY,
                json={"status": "CANCELLED"})
    r = start_engine(a)
    check("sheet: once the extension run is closed the engine may start",
          r.status_code == 201, r.text[:200])
    client.post(f"/api/runs/{r.json()['id']}/cancel", headers=FACULTY)

    # The sheet is the portal code, not the exam row: two exams sharing a
    # portal_code are one sheet.
    shared = f"SHARED-{int(time.time())}"
    x = make_batch(exam_id=new_sheet(shared))
    y = make_batch(exam_id=new_sheet(shared))
    first, _ = start_extension(x)
    check("sheet: two exams with the same portal code share the sheet",
          start_ext(y).status_code == 409)
    client.post(f"/api/runs/{first}/cancel", headers=FACULTY)

    # Races: the rule holds when the starts arrive at the same moment.
    sheet = new_sheet()
    batches = [make_batch(exam_id=sheet, n=2) for _ in range(6)]

    def race_ext(i):
        return TestClient(app).post(f"/api/extension/batches/{batches[i]}/run",
                                    headers=FACULTY, json={}).status_code

    codes = parallel(6, race_ext)
    active = [r for batch_id in batches for r in runs_of(batch_id)
              if r.status in RunStatus.ACTIVE]
    check(f"race: 6 simultaneous extension starts on one sheet -> one 201 ({sorted(codes)})",
          codes.count(201) == 1 and codes.count(409) == 5 and len(active) == 1)
    client.post(f"/api/runs/{active[0].id}/cancel", headers=FACULTY)

    sheet = new_sheet()
    batches = [make_batch(exam_id=sheet, n=2) for _ in range(6)]

    def race_mixed(i):
        own = TestClient(app)
        if i == 0:
            return "ext", own.post(f"/api/extension/batches/{batches[i]}/run",
                                   headers=FACULTY, json={}).status_code
        return "engine", own.post(f"/api/batches/{batches[i]}/runs", headers=FACULTY,
                                  json={"mode": "dry_run",
                                        "scheduled_for": "2099-01-01T00:00:00Z"}).status_code

    results = parallel(6, race_mixed)
    active = [r for batch_id in batches for r in runs_of(batch_id)
              if r.status in RunStatus.ACTIVE]
    modes = sorted(r.mode for r in active)
    check(f"race: extension vs engine starts on one sheet never both win ({results})",
          active and (modes == [RunMode.EXTENSION]
                      or RunMode.EXTENSION not in modes))
    for run in active:
        client.post(f"/api/runs/{run.id}/cancel", headers=FACULTY)


@section
def dry_run_passed_rule():
    """batch.dry_run_passed says exactly whether create_run accepts a live run."""
    def case(label, expected, dry=None, fail_first=False):
        batch = make_batch(status=BatchStatus.APPROVED)
        if dry is not None:
            engine_run(batch, mode=RunMode.DRY_RUN,
                       failed=row_ids(batch)[:1] if fail_first else (), **dry)
        flag = client.get(f"/api/batches/{batch}", headers=FACULTY).json()["dry_run_passed"]
        r = client.post(f"/api/batches/{batch}/runs", headers=FACULTY,
                        json={"mode": "live", "scheduled_for": "2099-01-01T00:00:00Z"})
        check(f"dry_run_passed: {label} -> {expected}, and the live gate agrees",
              flag is expected and (r.status_code == 201) is expected,
              (flag, r.status_code, r.json().get("message", "")[:80]))
        if r.status_code == 201:
            client.post(f"/api/runs/{r.json()['id']}/cancel", headers=FACULTY)

    case("no dry run", False)
    case("a COMPLETED clean dry run", True, {"status": RunStatus.COMPLETED})
    case("a PARTIAL dry run without failures", False,
         {"status": RunStatus.PARTIAL, "skipped_count": 1})
    case("a COMPLETED dry run with a skipped record (older builds)", False,
         {"status": RunStatus.COMPLETED, "skipped_count": 1})
    case("a COMPLETED dry run with a failure", False, {"status": RunStatus.COMPLETED},
         fail_first=True)
    case("a FAILED dry run", False, {"status": RunStatus.FAILED, "checkpoint": 1})

    batch = make_batch(status=BatchStatus.APPROVED)
    parent = engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.CANCELLED, checkpoint=2)
    engine_run(batch, mode=RunMode.DRY_RUN, status=RunStatus.COMPLETED,
               scope=row_ids(batch)[2:], resumed_from_run_id=parent)
    flag = client.get(f"/api/batches/{batch}", headers=FACULTY).json()["dry_run_passed"]
    r = client.post(f"/api/batches/{batch}/runs", headers=FACULTY,
                    json={"mode": "live", "scheduled_for": "2099-01-01T00:00:00Z"})
    check("dry_run_passed: a COMPLETED resumed dry run (part of the batch) -> False, "
          "and the live gate agrees",
          flag is False and r.status_code == 409
          and "whole batch" in r.json().get("message", ""),
          (flag, r.status_code))
    listed = {b["id"]: b for b in client.get(
        "/api/batches", headers=FACULTY,
        params={"exam_id": fetch(UploadBatch, batch).exam_id}).json()}
    check("dry_run_passed: the batch list uses the same rule",
          batch in listed and listed[batch]["dry_run_passed"] is False)


@section
def audit_masks_secrets_itself():
    """services/audit.py masks secrets whatever the caller passes."""
    from app.services import audit as audit_service
    db = SessionLocal()
    try:
        entry = audit_service.record(
            db, None, "GUARDS_SECRET_TEST", "settings", "x", summary="secret test",
            before={"portal_password": "old-raw-1", "portal_url": "http://before",
                    "nested": {"password": "nested-raw-2"}, "empty": {"password": ""}},
            after={"portal_password": "new-raw-3", "portal_url": "http://after",
                   "users": [{"temporary_password": "list-raw-4", "name": "kept"}]})
        db.commit()
        before, after = json.loads(entry.before_state), json.loads(entry.after_state)
        stored = entry.before_state + entry.after_state
        check("audit.record: raw secrets never reach the database",
              not any(s in stored for s in ("old-raw-1", "nested-raw-2", "new-raw-3",
                                            "list-raw-4")), stored)
        check("audit.record: before is masked, a changed after reads '(changed)'",
              before["portal_password"] == "********"
              and after["portal_password"] == "******** (changed)"
              and before["nested"]["password"] == "********"
              and after["users"][0]["temporary_password"] == "********")
        check("audit.record: other values and empty secrets are kept as they were",
              before["portal_url"] == "http://before" and after["portal_url"] == "http://after"
              and after["users"][0]["name"] == "kept" and before["empty"]["password"] == "")
        same = audit_service.record(db, None, "GUARDS_SECRET_TEST", "settings", "y",
                                    before={"portal_password": "same-raw"},
                                    after={"portal_password": "same-raw"})
        premasked = audit_service.record(db, None, "GUARDS_SECRET_TEST", "settings", "z",
                                         before={"portal_password": "********"},
                                         after={"portal_password": "******** (changed)"})
        db.commit()
        check("audit.record: an unchanged secret is masked without '(changed)'",
              json.loads(same.after_state)["portal_password"] == "********")
        check("audit.record: values a caller already masked are kept",
              json.loads(premasked.before_state)["portal_password"] == "********"
              and json.loads(premasked.after_state)["portal_password"]
              == "******** (changed)")

        # Written around audit.record (an older build, a manual fix): masked on read.
        legacy = AuditLog(actor_name="by hand", action="GUARDS_LEGACY", entity_type="x",
                          entity_id="1", summary="hand-written",
                          before_state=json.dumps({"portal_password": "hand-raw-5"}),
                          after_state=json.dumps({"account": {"password": "hand-raw-6"},
                                                  "portal_url": "http://kept"}))
        db.add(legacy)
        db.commit()
    finally:
        db.close()
    logs = client.get("/api/audit", headers=FACULTY, params={"action": "GUARDS_LEGACY"}).json()
    check("audit: entries are masked again when read (API)",
          logs and "hand-raw" not in json.dumps(logs)
          and logs[0]["after_state"]["portal_url"] == "http://kept"
          and logs[0]["after_state"]["account"]["password"] == "********")
    csv_text = client.get("/api/audit/export.csv", headers=FACULTY).text
    check("audit: ...and in the CSV export",
          "hand-raw" not in csv_text and "-raw-" not in csv_text and "http://kept" in csv_text)
    r = client.put("/api/settings", headers=ADMIN,
                   json={"values": {"portal_password": "Rotated#4455"}})
    entry = client.get("/api/audit", headers=ADMIN,
                       params={"action": "SETTINGS_UPDATED", "limit": 1}).json()[0]
    check("settings: a password change goes through the same masking",
          r.status_code == 200 and "Rotated#4455" not in json.dumps(entry)
          and entry["after_state"]["portal_password"] == "******** (changed)")
    client.put("/api/settings", headers=ADMIN, json={"values": {"portal_password": "portal123"}})


if __name__ == "__main__":
    print(f"API GUARDS: {RESULTS['pass']} passed, {RESULTS['fail']} failed", flush=True)
    sys.exit(1 if RESULTS["fail"] else 0)
