"""Automation runs: queue, control, observe (spec sections 3.2 and 5).

Engine runs are rows in automation_runs. Creating, resuming or retrying a run
only queues it (status QUEUED, optional priority and start time) and wakes
the worker pool in app/automation/queue.py, which claims due runs and drives
the portal with Playwright. Everything a run does is an automation_events
row; this module serves those as JSON, as a live Server-Sent Events stream
and as metrics, together with the Playwright trace and video of the run.

Concurrency: "one active run per batch" and "one event per sequence number
of a run" are enforced by unique indexes (app/migrations.py) as well as by
the checks here, so two requests racing past a check get a 409 (or a retry
on fresh state) instead of two live runs or a duplicated event.

One portal sheet, one channel: two batches of one exam are entered on the
same portal sheet. Engine runs on a sheet wait for each other in the queue
(queue._claim); a Chrome extension run cannot wait in that queue, so
insert_run refuses (409) to open an extension run beside any active run on
its sheet, or an engine run beside an active extension run there.
"""
import asyncio
import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import AsyncIterator, Callable, Dict, List, Optional, Tuple, TypeVar

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from ..automation import profiles
from ..automation import queue as run_queue
from ..automation import runner
from ..automation.errors import PortalError
from ..config import SCREENSHOT_DIR
from ..constants import AuditAction, BatchStatus, RowStatus, RunMode, RunStatus
from ..database import SessionLocal, get_db
from ..deps import account_problem, get_current_user
from ..errors import envelope
from ..models import (
    AutomationEvent, AutomationRun, Course, Exam, PortalProfile, UploadBatch, User,
)
from ..schemas import (
    AutomationEventOut, AutomationOverviewOut, AutomationRunOut, RunCreate,
    RunMetricsOut, RunPage, StreamTokenOut,
)
from ..security import STREAM_TOKEN_TTL_SECONDS, create_stream_token, decode_stream_token
from ..services import audit as audit_service, settings_store
from ..services.serializers import (
    ROW_OUTCOME_ACTIONS, artifact_access_problem, event_to_dict, follow_up_problem,
    has_clean_dry_run, retry_candidates, row_latency, run_to_dict, submittable_rows,
)

router = APIRouter(prefix="/api", tags=["automation"])

LIVE_ALLOWED_STATES = {BatchStatus.APPROVED, BatchStatus.DRY_RUN_PASSED,
                       BatchStatus.PARTIALLY_FAILED}
ENGINE_CHANNEL = "engine"
CHANNELS = ("engine", "extension")
KNOWN_STATUSES = RunStatus.ACTIVE + RunStatus.FINISHED
RECENT_RUNS = 10             # runs listed by the overview

STREAM_POLL_SECONDS = 0.5
STREAM_HEARTBEAT_SECONDS = 15.0
STREAM_BATCH = 500           # most events sent per poll
STREAM_RETRY_MS = 3000       # EventSource reconnect delay after a dropped connection
# An open stream re-checks the account (still active, same password) this
# often, so a deactivated user stops receiving marks within seconds.
STREAM_ACCOUNT_CHECK_SECONDS = 20.0
# A stream is closed after this long (without `end`); the client reconnects
# with a fresh stream token, which needs a still-valid session.
STREAM_MAX_SECONDS = 30 * 60

COMMIT_ATTEMPTS = 3          # a unique-index conflict is retried on fresh state
SHEET_BUSY = "SHEET_BUSY"    # error_code of a 409 for a portal sheet another run holds
CONCURRENT_RUN_MESSAGE = ("Another run was started for this batch at the same moment. "
                          "Refresh the page to see it.")

T = TypeVar("T")


# ------------------------------------------------------------------ helpers
def _get_run(db: Session, run_id: int) -> AutomationRun:
    run = db.get(AutomationRun, run_id)
    if run is None:
        raise HTTPException(404, "Run not found.")
    return run


def _ensure_batch_idle(db: Session, batch: UploadBatch) -> None:
    """409 when the batch already has a queued, running or paused run."""
    active = (db.query(AutomationRun)
              .filter(AutomationRun.batch_id == batch.id,
                      AutomationRun.status.in_(RunStatus.ACTIVE))
              .first())
    if active:
        raise HTTPException(409, f"Run #{active.id} is already in progress for this batch.")


def insert_run(db: Session, run: AutomationRun) -> AutomationRun:
    """Add a new (active) run, or 409 if another run is in its way.

    The SELECT in _ensure_batch_idle cannot stop two concurrent requests from
    both passing it; the partial unique index uq_automation_runs_active_batch
    can, and its violation surfaces here.

    The portal-sheet rule (see sheet_conflict) is checked after the insert,
    inside the same write transaction: on SQLite that transaction holds the
    database's write lock, so of two requests racing to open runs on one
    sheet the second waits for the first to commit and then sees its run.
    """
    db.add(run)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, CONCURRENT_RUN_MESSAGE) from None
    blocker = sheet_conflict(db, run)
    if blocker is not None:
        busy = SheetBusy(blocker)
        db.rollback()
        raise busy
    return run


class SheetBusy(HTTPException):
    """409: another run holds the portal sheet (see sheet_conflict).

    Raised by insert_run. Routes answer with .response(), which adds
    error_code SHEET_BUSY and the blocking run (blocking_run_id, never
    `run_id`: to the extension, a 409 naming `run_id` means "your own run of
    this batch is still open"); uncaught, it is still a plain 409 with the
    same message. The message names the run as "run #N", not "Run #N", for
    the same reason (the extension also reads a run id from "Run #N").
    """

    def __init__(self, blocker: AutomationRun):
        self.blocking_run_id = blocker.id
        self.blocking_batch_id = blocker.batch_id
        self.blocking_channel = (RunMode.EXTENSION if blocker.mode == RunMode.EXTENSION
                                 else ENGINE_CHANNEL)
        self.sheet = runner.sheet_code(blocker.batch)
        status = {RunStatus.QUEUED: "queued", RunStatus.PAUSED: "paused"}.get(
            blocker.status, "running")
        if blocker.mode == RunMode.EXTENSION:
            who = "Chrome extension run"
            advice = ("If the extension is no longer filling it, close that run from its run "
                      "page in the web app.")
        else:
            who = "engine run"
            advice = "Wait for it to finish, or cancel it first."
        super().__init__(409, (
            f"Portal sheet {self.sheet} is busy: {who} #{blocker.id} (batch "
            f"#{blocker.batch_id}) is {status} on it. Two runs on one portal sheet would "
            f"overwrite each other's entries, so only one may work on it at a time. {advice}"))

    def response(self) -> JSONResponse:
        return envelope(409, self.detail, SHEET_BUSY, sheet=self.sheet,
                        blocking_run_id=self.blocking_run_id,
                        blocking_batch_id=self.blocking_batch_id,
                        blocking_channel=self.blocking_channel)


def sheet_conflict(db: Session, run: AutomationRun) -> Optional[AutomationRun]:
    """An active run of another batch on `run`'s portal sheet that `run` may
    not work beside, or None.

    Two runs on one portal sheet (two batches of the same exam) save each
    other's drafts away. Engine runs there queue behind each other (the
    queue claims one per sheet), so an engine run only conflicts with an
    active Chrome extension run. An extension run cannot be queued: it
    conflicts with any queued, running or paused run on the sheet. Runs of
    the same batch are the unique index's business (one active per batch).
    """
    batch = run.batch if run.batch is not None else db.get(UploadBatch, run.batch_id)
    if batch is None or batch.exam is None:
        return None
    query = (db.query(AutomationRun)
             .join(UploadBatch, AutomationRun.batch_id == UploadBatch.id)
             .join(Exam, UploadBatch.exam_id == Exam.id)
             .join(Course, Exam.course_id == Course.id)
             .filter(AutomationRun.id != run.id,
                     AutomationRun.batch_id != run.batch_id,
                     AutomationRun.status.in_(RunStatus.ACTIVE),
                     runner.sheet_code_expr() == runner.sheet_code(batch)))
    if run.mode != RunMode.EXTENSION:
        query = query.filter(AutomationRun.mode == RunMode.EXTENSION)
    return query.order_by(AutomationRun.id.asc()).first()


def lock_run(db: Session, run_id: int) -> None:
    """Hold the run's row for the rest of this transaction (on SQLite: the
    database write lock), so this request is the run's only writer until it
    commits or rolls back.

    Event sequence numbers are MAX(sequence)+1. Read without a write lock,
    two concurrent requests pick the same number and one of them fails the
    unique index; with many writers at once (an outbox flushing while the
    web app cancels) a request could lose every retry. Read after this, the
    maximum is final. A no-op UPDATE takes the lock on every database (SQLite
    ignores SELECT ... FOR UPDATE).
    """
    db.execute(update(AutomationRun).where(AutomationRun.id == run_id)
               .values(id=AutomationRun.id)
               .execution_options(synchronize_session=False))


def commit_with_retry(db: Session, work: Callable[[], T],
                      attempts: int = COMMIT_ATTEMPTS,
                      lock_run_id: Optional[int] = None) -> T:
    """Run `work()` and commit; on a unique-index conflict start over.

    With `lock_run_id`, every attempt first takes that run's lock (lock_run)
    and `work` then reads the run, so writers to one run take turns and
    always see each other's committed events: sequence numbers and
    client_event_id duplicates are settled by the lock, not by failing.
    The unique indexes stay the backstop: a writer that does not take the
    lock (the engine's own event logger) can still collide, and then the
    loser rolls back and runs `work` again on fresh state, where the
    duplicate is skipped or the next free sequence number is used. `work`
    must therefore read everything it needs from the session itself.
    """
    for attempt in range(1, attempts + 1):
        try:
            if lock_run_id is not None:
                lock_run(db, lock_run_id)
            result = work()
            db.commit()
            return result
        except IntegrityError:
            db.rollback()
            if attempt == attempts:
                raise HTTPException(409, "The run was updated by another request at the "
                                         "same moment. Try again.") from None
        except BaseException:
            db.rollback()       # release the run's lock at once, not when the request ends
            raise
    raise AssertionError("unreachable")


def _ensure_engine_run(run: AutomationRun) -> None:
    """The Playwright engine must never take over work a browser extension started.

    It would treat the run as a live run and submit without the faculty member
    touching the portal.
    """
    if run.mode == RunMode.EXTENSION:
        raise HTTPException(
            409,
            f"Run #{run.id} was performed by the Chrome extension. Re-open the "
            "extension on the portal tab to fill those records again; the "
            "server-side engine will not take over an extension run.",
        )


def next_event_sequence(db: Session, run_id: int) -> int:
    """The sequence number for the run's next event (flush pending events first)."""
    last = (db.query(func.max(AutomationEvent.sequence))
            .filter(AutomationEvent.run_id == run_id).scalar())
    return int(last or 0) + 1


def _log(db: Session, run: AutomationRun, action: str, status: str, message: str,
         meta: Optional[dict] = None) -> None:
    db.add(AutomationEvent(
        run_id=run.id, sequence=next_event_sequence(db, run.id), action=action, status=status,
        message=message, meta=json.dumps(meta, default=str) if meta else "",
    ))
    db.flush()


def _elapsed_ms(start: Optional[datetime], end: Optional[datetime]) -> int:
    if not start or not end:
        return 0
    return max(0, int((end - start).total_seconds() * 1000))


def _log_queued(db: Session, run: AutomationRun) -> None:
    detail = ""
    if run.priority:
        detail += f" with priority {run.priority}"
    if run.scheduled_for and run.scheduled_for > datetime.utcnow():
        detail += f", not before {run.scheduled_for:%Y-%m-%d %H:%M} UTC"
    _log(db, run, "run.queued", "INFO", f"Queued for an automation worker{detail}.",
         meta={"priority": run.priority, "scheduled_for": run.scheduled_for})


def _batch_state_before_live_run(db: Session, batch: UploadBatch) -> str:
    """The state a batch had before a live run moved it to SUBMITTING.

    One definition, shared with the runner and the queue's recovery of runs
    whose worker died: PARTIALLY_FAILED when part of the batch is already on
    the portal, DRY_RUN_PASSED when a full clean dry run exists, APPROVED
    otherwise.
    """
    return runner.pre_run_batch_status(db, batch)


def _run_file(run: AutomationRun, filename: str, missing: str) -> Path:
    """A file inside the run's own artifact directory, or 404."""
    name = Path(filename or "").name
    directory = (SCREENSHOT_DIR / f"run-{run.id}").resolve()
    path = (directory / name).resolve() if name else directory
    if not name or directory not in path.parents or not path.is_file():
        raise HTTPException(404, missing)
    return path


# ------------------------------------------------------------- queue a run
@router.post("/batches/{batch_id}/runs", response_model=AutomationRunOut, status_code=201)
def create_run(batch_id: int, payload: RunCreate, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    """Queue a dry or live engine run for an approved batch."""
    batch = db.get(UploadBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "Batch not found.")

    mode = payload.mode.strip().lower()
    if mode not in (RunMode.DRY_RUN, RunMode.LIVE):
        raise HTTPException(400, "Mode must be 'dry_run' or 'live'.")

    if batch.status not in LIVE_ALLOWED_STATES:
        raise HTTPException(
            409,
            f"Batch #{batch.id} is in state {batch.status}. Approve it before running "
            "the automation engine.",
        )
    _ensure_batch_idle(db, batch)

    if mode == RunMode.LIVE and settings_store.get_bool_setting(db, "require_dry_run", True) \
            and not has_clean_dry_run(batch.runs):
        # serializers.is_clean_dry_run: COMPLETED, no failed or skipped
        # record, over the whole batch (not a resume or retry follow-up).
        # batch.dry_run_passed reports the same rule to the web.
        raise HTTPException(
            409,
            "A clean dry run is required before the live run: one that completed over "
            "the whole batch with no failed or skipped record (a resumed or retried "
            "dry run covers only part of it). Run the dry run first, or turn off "
            "'Require dry run' in Settings.",
        )

    rows = submittable_rows(batch)
    if not rows:
        raise HTTPException(400, "This batch has no records ready to submit.")

    try:
        run = insert_run(db, AutomationRun(
            batch_id=batch.id,
            triggered_by=user.id,
            mode=mode,
            status=RunStatus.QUEUED,
            channel=ENGINE_CHANNEL,
            priority=payload.priority,
            scheduled_for=payload.scheduled_for,
            total_rows=len(rows),
            scope_row_ids=json.dumps([r.id for r in rows]),
        ))
    except SheetBusy as busy:
        return busy.response()
    _log_queued(db, run)

    if mode == RunMode.LIVE:
        batch.status = BatchStatus.SUBMITTING

    audit_service.record(
        db, user, AuditAction.RUN_STARTED, "automation_run", run.id,
        summary=f"{user.name} started a {'dry run' if mode == RunMode.DRY_RUN else 'live run'}"
                f" (#{run.id}) for batch #{batch.id} with {len(rows)} record(s).",
        after={"mode": mode, "rows": len(rows), "batch_status": batch.status,
               "priority": run.priority, "scheduled_for": run.scheduled_for},
    )
    db.commit()
    db.refresh(run)

    run_queue.notify()
    return run_to_dict(run)


def _ensure_follow_up_allowed(parent: AutomationRun) -> None:
    """409 unless the engine may resume or retry `parent` now.

    See serializers.follow_up_problem: not an extension run, not superseded
    by a follow-up already, no other active run, and the batch still in a
    state that may be submitted (never REJECTED or COMPLETED). The same rule
    drives can_resume / can_retry.
    """
    problem = follow_up_problem(parent)
    if problem:
        raise HTTPException(409, problem)


def _spawn_child_run(
    db: Session, user: User, parent: AutomationRun, row_ids: List[int],
    action: str, summary: str,
) -> AutomationRun:
    """Queue a follow-up run that covers only the given rows."""
    batch = parent.batch
    if not row_ids:
        raise HTTPException(400, "There is nothing left to process for that run.")
    _ensure_follow_up_allowed(parent)

    child = insert_run(db, AutomationRun(
        batch_id=batch.id,
        triggered_by=user.id,
        mode=parent.mode,
        status=RunStatus.QUEUED,
        channel=ENGINE_CHANNEL,
        priority=parent.priority or 0,
        total_rows=len(row_ids),
        scope_row_ids=json.dumps(row_ids),
        resumed_from_run_id=parent.id,
    ))
    # A live follow-up locks the batch exactly like a fresh live run does
    # (the gate above allows only approved, partially failed or stuck states).
    if parent.mode == RunMode.LIVE:
        batch.status = BatchStatus.SUBMITTING
        batch.updated_at = datetime.utcnow()
    _log_queued(db, child)

    audit_service.record(
        db, user, action, "automation_run", child.id,
        summary=summary,
        before={"parent_run": parent.id, "parent_status": parent.status,
                "checkpoint_index": parent.checkpoint_index},
        after={"run": child.id, "rows": len(row_ids), "mode": parent.mode},
    )
    db.commit()
    db.refresh(child)
    run_queue.notify()
    return child


@router.post("/runs/{run_id}/resume", response_model=AutomationRunOut, status_code=201)
def resume_run(run_id: int, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    """Continue a stopped or interrupted run from its checkpoint."""
    parent = _get_run(db, run_id)
    if parent.status in RunStatus.ACTIVE:
        raise HTTPException(409, f"Run #{parent.id} is still in progress.")
    _ensure_engine_run(parent)
    if parent.status == RunStatus.COMPLETED and parent.failure_count == 0:
        raise HTTPException(409, f"Run #{parent.id} finished cleanly. There is "
                                 "nothing to resume.")
    _ensure_batch_idle(db, parent.batch)
    _ensure_follow_up_allowed(parent)

    scope = json.loads(parent.scope_row_ids or "[]")
    remaining = scope[parent.checkpoint_index:]
    if not remaining:
        raise HTTPException(409, "That run reached the end of its scope. Use "
                                 "retry-failed if some records failed.")

    try:
        return run_to_dict(_spawn_child_run(
            db, user, parent, remaining, AuditAction.RUN_RESUMED,
            summary=f"{user.name} resumed run #{parent.id} ({parent.status}) for batch "
                    f"#{parent.batch_id} from record {parent.checkpoint_index + 1} of "
                    f"{len(scope)} ({len(remaining)} remaining).",
        ))
    except SheetBusy as busy:
        return busy.response()


@router.post("/runs/{run_id}/retry-failed", response_model=AutomationRunOut,
             status_code=201)
def retry_failed(run_id: int, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    """Re-run only the records that failed, leaving successful ones alone.

    "Failed" is each record's current status, not the run's history: a record
    that failed here but was submitted by a later run is never reset.
    """
    parent = _get_run(db, run_id)
    if parent.status in RunStatus.ACTIVE:
        raise HTTPException(409, f"Run #{parent.id} is still in progress.")
    _ensure_engine_run(parent)
    _ensure_batch_idle(db, parent.batch)
    _ensure_follow_up_allowed(parent)

    failed = retry_candidates(parent) if parent.failure_count else []
    if not failed:
        raise HTTPException(409, f"Run #{parent.id} has no failed records to retry.")
    failed_ids = [row.id for row in failed]
    for row in failed:
        row.final_status = RowStatus.READY if not row.is_absent else RowStatus.ABSENT
        row.portal_message = ""

    try:
        return run_to_dict(_spawn_child_run(
            db, user, parent, failed_ids, AuditAction.RUN_RETRIED,
            summary=f"{user.name} retried {len(failed_ids)} failed record(s) from "
                    f"run #{parent.id} on batch #{parent.batch_id}.",
        ))
    except SheetBusy as busy:
        return busy.response()


@router.post("/runs/{run_id}/cancel", response_model=AutomationRunOut)
def cancel_run(run_id: int, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    """Stop a run.

    A queued run no worker has claimed is withdrawn at once (CANCELLED, and a
    live run's batch goes back to the state it had). A running engine run is
    asked to stop; the worker finishes the current record and stops at the
    next checkpoint, so it can be resumed. An extension run has no server
    worker to ask, so it is closed immediately.
    """
    def work() -> AutomationRun:
        run = _get_run(db, run_id)
        previous = run.status
        if previous not in RunStatus.ACTIVE:
            raise HTTPException(409, f"Run #{run.id} has already finished ({run.status}).")

        if run.mode == RunMode.EXTENSION:
            run.status = RunStatus.CANCELLED
            run.finished_at = datetime.utcnow()
            run.duration_ms = _elapsed_ms(run.started_at, run.finished_at)
            _record_cancelled(db, run, user, previous,
                              "Closed from the web app. Records the extension reported "
                              "before this stay recorded; the extension's later reports "
                              "are refused.")
        elif previous == RunStatus.QUEUED and _withdraw_from_queue(db, run):
            _release_batch(db, run)
            _record_cancelled(db, run, user, previous,
                              "Withdrawn from the queue before a worker started it. "
                              "Nothing was entered on the portal.")
        elif _close_if_orphaned(db, run):
            _release_batch(db, run)
            _record_cancelled(
                db, run, user, previous,
                "Its worker had stopped responding (no heartbeat for over "
                f"{int(run_queue.STALE_AFTER.total_seconds())} s, e.g. the server was "
                "restarted), so the run was closed directly. Resume it to continue from "
                f"record {run.checkpoint_index + 1}.")
        else:
            run.cancel_requested = True
            audit_service.record(
                db, user, AuditAction.RUN_CANCELLED, "automation_run", run.id,
                summary=f"{user.name} requested cancellation of run #{run.id} "
                        f"for batch #{run.batch_id}.",
            )
        return run

    run = commit_with_retry(db, work, lock_run_id=run_id)
    db.refresh(run)
    return run_to_dict(run)


def _release_batch(db: Session, run: AutomationRun) -> None:
    """Give a batch locked by a live run that this request closed back the
    state it had before the run (unless another run is still active on it)."""
    batch = run.batch
    if run.mode != RunMode.LIVE or batch.status != BatchStatus.SUBMITTING:
        return
    other = (db.query(AutomationRun.id)
             .filter(AutomationRun.batch_id == batch.id, AutomationRun.id != run.id,
                     AutomationRun.status.in_(RunStatus.ACTIVE))
             .first())
    if other is None:
        batch.status = _batch_state_before_live_run(db, batch)
        batch.updated_at = datetime.utcnow()


def _close_if_orphaned(db: Session, run: AutomationRun) -> bool:
    """Atomically cancel an engine run whose worker is gone.

    A run claimed by a worker that died (crash, restart, `--reload`) keeps
    status RUNNING until the queue's periodic recovery notices the stale
    heartbeat. Asking such a run to stop would wait for a worker that will
    never read the flag, so it is closed here instead. A run executing in
    this process, or one whose heartbeat is fresh, is never touched.
    """
    if run.mode == RunMode.EXTENSION or not run.worker_id or run_queue.is_running(run.id):
        return False
    cutoff = datetime.utcnow() - run_queue.STALE_AFTER
    result = db.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run.id,
               AutomationRun.status == run.status,
               AutomationRun.worker_id == run.worker_id,
               or_(AutomationRun.heartbeat_at.is_(None), AutomationRun.heartbeat_at < cutoff))
        .values(status=RunStatus.CANCELLED, cancel_requested=True,
                finished_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return False
    db.refresh(run)
    run.duration_ms = _elapsed_ms(run.started_at, run.finished_at)
    return True


def _withdraw_from_queue(db: Session, run: AutomationRun) -> bool:
    """Atomically cancel a QUEUED run that no worker has claimed yet.

    Mirrors the queue's claim (status QUEUED and no worker_id), so exactly one
    of "worker starts it" and "cancel withdraws it" wins.
    """
    result = db.execute(
        update(AutomationRun)
        .where(AutomationRun.id == run.id,
               AutomationRun.status == RunStatus.QUEUED,
               or_(AutomationRun.worker_id == "", AutomationRun.worker_id.is_(None)))
        .values(status=RunStatus.CANCELLED, cancel_requested=True,
                finished_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return False
    db.refresh(run)
    return True


def _record_cancelled(db: Session, run: AutomationRun, user: User, previous: str,
                      note: str) -> None:
    """Event and audit entry for a run this request closed as CANCELLED."""
    run.cancel_requested = True
    _log(db, run, "run.cancelled", "WARNING", f"Run cancelled by {user.name}. {note}")
    audit_service.record(
        db, user, AuditAction.RUN_CANCELLED, "automation_run", run.id,
        summary=f"{user.name} cancelled run #{run.id} for batch #{run.batch_id}. {note}",
        before={"status": previous},
        after={"status": run.status, "batch_status": run.batch.status},
    )


# ------------------------------------------------------------- read a run
@router.get("/batches/{batch_id}/runs", response_model=List[AutomationRunOut])
def list_runs(batch_id: int, db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    runs = (db.query(AutomationRun)
            .options(joinedload(AutomationRun.user))
            .filter(AutomationRun.batch_id == batch_id)
            .order_by(AutomationRun.id.desc()).all())
    return [run_to_dict(r) for r in runs]


@router.get("/runs", response_model=RunPage)
def list_all_runs(status: str = Query("", description="One status or a comma-separated list"),
                  channel: str = Query("", description="engine or extension"),
                  limit: int = Query(50, ge=1, le=200),
                  offset: int = Query(0, ge=0),
                  db: Session = Depends(get_db),
                  user: User = Depends(get_current_user)):
    """The run fleet across every batch, newest first."""
    query = db.query(AutomationRun)
    statuses = [s.strip().upper() for s in status.split(",") if s.strip()]
    unknown = [s for s in statuses if s not in KNOWN_STATUSES]
    if unknown:
        raise HTTPException(400, f"Unknown run status {', '.join(unknown)}. Use one of: "
                                 f"{', '.join(KNOWN_STATUSES)}.")
    if statuses:
        query = query.filter(AutomationRun.status.in_(statuses))
    channel = channel.strip().lower()
    if channel:
        if channel not in CHANNELS:
            raise HTTPException(400, f"Channel must be one of: {', '.join(CHANNELS)}.")
        query = query.filter(AutomationRun.channel == channel)
    total = query.count()
    runs = (query.options(joinedload(AutomationRun.user))
            .order_by(AutomationRun.id.desc()).offset(offset).limit(limit).all())
    return {"items": [run_to_dict(r) for r in runs], "total": total}


@router.get("/automation/overview", response_model=AutomationOverviewOut)
def automation_overview(db: Session = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Worker pool, fleet totals and the latest runs for the automation console.

    rows_filled counts records the automation typed into the portal (records
    it only verified as already correct are not counted). success_rate is the
    share (0-1) of finished runs that completed, null before any finished.
    """
    typed = func.coalesce(func.sum(AutomationRun.success_count
                                   - AutomationRun.already_done_count), 0)
    runs, rows_filled, heals, retries, relogins = db.query(
        func.count(AutomationRun.id), typed,
        func.coalesce(func.sum(AutomationRun.heal_count), 0),
        func.coalesce(func.sum(AutomationRun.retry_count), 0),
        func.coalesce(func.sum(AutomationRun.relogin_count), 0),
    ).one()
    by_status: Dict[str, int] = dict(
        db.query(AutomationRun.status, func.count(AutomationRun.id))
        .group_by(AutomationRun.status).all())
    finished = sum(by_status.get(s, 0) for s in RunStatus.FINISHED)
    since = datetime.utcnow() - timedelta(hours=24)
    day_runs, day_rows = (db.query(func.count(AutomationRun.id), typed)
                          .filter(AutomationRun.started_at >= since).one())
    recent = (db.query(AutomationRun).options(joinedload(AutomationRun.user))
              .order_by(AutomationRun.id.desc()).limit(RECENT_RUNS).all())
    return {
        "workers": run_queue.stats(),
        "totals": {
            "runs": runs, "rows_filled": max(0, int(rows_filled)),
            "success_rate": (round(by_status.get(RunStatus.COMPLETED, 0) / finished, 4)
                             if finished else None),
            "heals": int(heals), "retries": int(retries), "relogins": int(relogins),
        },
        "last_24h": {"runs": day_runs, "rows": max(0, int(day_rows))},
        "by_status": by_status,
        "recent": [run_to_dict(r) for r in recent],
    }


@router.get("/runs/{run_id}", response_model=AutomationRunOut)
def get_run(run_id: int, db: Session = Depends(get_db),
            user: User = Depends(get_current_user)):
    db.expire_all()
    return run_to_dict(_get_run(db, run_id))


@router.get("/runs/{run_id}/events", response_model=List[AutomationEventOut])
def get_events(run_id: int, after: int = 0, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    db.expire_all()
    events = (db.query(AutomationEvent)
              .filter(AutomationEvent.run_id == run_id, AutomationEvent.sequence > after)
              .order_by(AutomationEvent.sequence.asc()).all())
    return [event_to_dict(e) for e in events]


@router.get("/runs/{run_id}/metrics", response_model=RunMetricsOut)
def run_metrics(run_id: int, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    """Latency and resilience figures of one run, plus its step timeline.

    While a run is live (or for runs recorded before telemetry existed) the
    duration and row latency are derived from the clock and the events.
    """
    db.expire_all()
    run = _get_run(db, run_id)
    events = (db.query(AutomationEvent.sequence, AutomationEvent.action,
                       AutomationEvent.duration_ms, AutomationEvent.status)
              .filter(AutomationEvent.run_id == run.id)
              .order_by(AutomationEvent.sequence.asc()).all())

    duration = run.duration_ms or 0
    executed = run.mode == RunMode.EXTENSION or bool(run.worker_id)
    if not duration and executed and run.status != RunStatus.QUEUED:
        duration = _elapsed_ms(run.started_at, run.finished_at or datetime.utcnow())
    avg_ms, p95_ms = run.avg_row_ms or 0, run.p95_row_ms or 0
    if not avg_ms:
        avg_ms, p95_ms = row_latency(e.duration_ms for e in events
                                     if e.action in ROW_OUTCOME_ACTIONS)
    return {
        "duration_ms": duration,
        "avg_row_ms": avg_ms,
        "p95_row_ms": p95_ms,
        "rows_per_minute": round(run.processed_rows * 60000 / duration, 1) if duration else 0.0,
        "retries": run.retry_count or 0,
        "heals": run.heal_count or 0,
        "relogins": run.relogin_count or 0,
        "pages": run.page_count or 0,
        "timeline": [{"seq": e.sequence, "action": e.action,
                      "duration_ms": e.duration_ms or 0, "status": e.status}
                     for e in events],
    }


# ------------------------------------------------------- live event stream
@router.post("/runs/{run_id}/stream-token", response_model=StreamTokenOut)
def stream_token(run_id: int, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    """A two-minute ticket to open this run's event stream.

    EventSource cannot send an Authorization header, so the stream takes its
    credential from the URL. Putting the 12-hour session token there would
    leave a working API token in every proxy and browser history entry; this
    ticket opens only the stream of this one run, only for a short while, and
    stops working when the account is deactivated or its password changes.
    Anyone who may read the run may stream it.
    """
    run = _get_run(db, run_id)
    return {"token": create_stream_token(run.id, user.id, user.token_version or 0),
            "expires_in": STREAM_TOKEN_TTL_SECONDS}


@router.get("/runs/{run_id}/stream")
async def stream_run(run_id: int, request: Request,
                     st: str = Query("", description="Run stream token from POST "
                                                     "/api/runs/{run_id}/stream-token"),
                     after: int = Query(0, ge=0, description="Skip events up to this sequence"),
                     authorization: str = Header(default="")):
    """Server-Sent Events for one run.

    Authenticate with `?st=` (a stream token for this run) or, for clients
    that can send headers, `Authorization: Bearer`. The session token is not
    accepted in the query string.

    `event: run` carries the AutomationRunOut whenever it changes, `event:
    log` each new AutomationEventOut. A log event's `id:` is its sequence, so
    a reconnect resumes after the last one seen, from the `Last-Event-ID`
    header or `?after=` (whichever is higher); nothing older is sent again.
    `retry:` tells EventSource how long to wait before reconnecting, a comment
    line every 15 s keeps idle connections open through proxies, and `event:
    end` closes the stream once the run has finished (or the account lost
    access). A connection is also closed after 30 minutes without `end`, and
    the client reconnects with a fresh token.
    """
    if not st and "token" in request.query_params:
        raise HTTPException(401, "The session token is not accepted in the stream URL. "
                                 "Request a stream token with POST /api/runs/"
                                 f"{run_id}/stream-token and pass it as ?st=.")
    user_id, token_version = await run_in_threadpool(
        _authorize_stream, run_id, st, authorization)
    last_event_id = request.headers.get("last-event-id", "").strip()
    if last_event_id.isdigit():
        after = max(after, int(last_event_id))
    return StreamingResponse(
        _run_events(request, run_id, after, user_id, token_version),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _authorize_stream(run_id: int, stream_token: str, authorization: str) -> Tuple[int, int]:
    """(user id, token version) allowed to stream `run_id`, else 401 / 404.

    A stream token must be signed, unexpired, issued for this very run, and
    its account must still be active with the same token version. Without
    one, the Authorization header is checked like on every other route.
    """
    db = SessionLocal()
    try:
        if stream_token:
            payload = decode_stream_token(stream_token)
            if payload is None:
                raise HTTPException(401, "This stream token is invalid or has expired. "
                                         "Request a new one.")
            if payload["run_id"] != run_id:
                raise HTTPException(401, "This stream token was issued for another run.")
            user = db.get(User, payload["user_id"])
            problem = account_problem(user, payload["token_version"])
            if problem:
                raise HTTPException(401, problem)
        else:
            user = get_current_user(authorization=authorization, db=db)
        _get_run(db, run_id)
        return user.id, int(user.token_version or 0)
    finally:
        db.close()


def _sse(event: str, data: str, event_id: Optional[int] = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {data}\n\n"


def _stream_snapshot(run_id: int, after: int, user_id: int, token_version: int,
                     check_account: bool) -> Optional[Tuple[str, List[Tuple[int, str]], bool, bool]]:
    """(run JSON, [(sequence, event JSON)], finished, allowed) or None if the run is gone.

    The run is read before its events: the engine commits a terminal status
    together with its last events, so once a finished run is seen every event
    is already visible to the second query. `allowed` is False when the
    account was deactivated or its password changed (checked when asked).
    """
    db = SessionLocal()
    try:
        if check_account and account_problem(db.get(User, user_id), token_version):
            return "", [], False, False
        run = db.get(AutomationRun, run_id)
        if run is None:
            return None
        run_json = AutomationRunOut.model_validate(run_to_dict(run)).model_dump_json()
        events = (db.query(AutomationEvent)
                  .filter(AutomationEvent.run_id == run_id, AutomationEvent.sequence > after)
                  .order_by(AutomationEvent.sequence.asc()).limit(STREAM_BATCH).all())
        payload = [(e.sequence,
                    AutomationEventOut.model_validate(event_to_dict(e)).model_dump_json())
                   for e in events]
        finished = run.status not in RunStatus.ACTIVE and len(events) < STREAM_BATCH
        return run_json, payload, finished, True
    finally:
        db.close()


async def _run_events(request: Request, run_id: int, after: int, user_id: int,
                      token_version: int) -> AsyncIterator[str]:
    last_sequence = after
    last_run_json = ""
    opened = last_write = last_check = time.monotonic()
    yield f"retry: {STREAM_RETRY_MS}\n\n"
    while not await request.is_disconnected():
        now = time.monotonic()
        if now - opened >= STREAM_MAX_SECONDS:
            return          # no `end`: the client reconnects with a fresh token
        check_account = now - last_check >= STREAM_ACCOUNT_CHECK_SECONDS
        if check_account:
            last_check = now
        snapshot = await run_in_threadpool(_stream_snapshot, run_id, last_sequence,
                                           user_id, token_version, check_account)
        if snapshot is None:
            yield _sse("end", json.dumps({"id": run_id, "status": None}))
            return
        run_json, events, finished, allowed = snapshot
        if not allowed:
            yield _sse("end", json.dumps({"id": run_id, "status": None,
                                          "reason": "unauthorized"}))
            return
        chunks = []
        for sequence, event_json in events:
            chunks.append(_sse("log", event_json, event_id=sequence))
            last_sequence = sequence
        if run_json != last_run_json:
            chunks.append(_sse("run", run_json))
            last_run_json = run_json
        if finished:
            status = json.loads(run_json)["status"]
            chunks.append(_sse("end", json.dumps({"id": run_id, "status": status})))
        if chunks:
            yield "".join(chunks)
            last_write = time.monotonic()
        elif time.monotonic() - last_write >= STREAM_HEARTBEAT_SECONDS:
            yield ": heartbeat\n\n"
            last_write = time.monotonic()
        if finished:
            return
        await asyncio.sleep(STREAM_POLL_SECONDS)


# -------------------------------------------------------------- artifacts
@router.get("/runs/{run_id}/artifacts/{filename}")
def get_artifact(
    run_id: int,
    filename: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Serve a run screenshot.

    These images contain student names, enrollment numbers and marks, so the
    endpoint requires a signed-in user like every other data route. The filename
    is reduced to a bare basename first so no path component can escape the
    run's own artifact directory.
    """
    safe_name = Path(filename).name
    if not safe_name or safe_name.startswith(".") or not safe_name.endswith(".png"):
        raise HTTPException(400, "That is not a valid artifact name.")
    run = _get_run(db, run_id)
    path = _run_file(run, safe_name, "Screenshot not found.")
    return FileResponse(
        str(path),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=300"},
    )


def _ensure_artifact_access(run: AutomationRun, user: User) -> None:
    """403 unless `user` may download the run's trace and video
    (serializers.artifact_access_problem: admins, HODs, the run's starter)."""
    problem = artifact_access_problem(run, user)
    if problem:
        raise HTTPException(403, problem)


@router.get("/runs/{run_id}/trace")
def get_trace(run_id: int, db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    """The run's Playwright trace (open with `npx playwright show-trace` or
    trace.playwright.dev).

    A trace replays every portal page the run saw, with its network log, so
    only admins, HODs and the person who started the run may download it.
    """
    run = _get_run(db, run_id)
    _ensure_artifact_access(run, user)
    path = _run_file(run, run.trace_file, "This run has no Playwright trace. Tracing is "
                                          "switched on under Settings -> Automation engine.")
    return FileResponse(str(path), media_type="application/zip",
                        filename=f"run-{run.id}-trace.zip",
                        headers={"Cache-Control": "private, no-store"})


@router.get("/runs/{run_id}/video")
def get_video(run_id: int, db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    """The run's screen recording; same access rule as the trace."""
    run = _get_run(db, run_id)
    _ensure_artifact_access(run, user)
    path = _run_file(run, run.video_file, "This run has no video. Video recording is "
                                          "switched on under Settings -> Automation engine.")
    return FileResponse(str(path), media_type="video/webm",
                        filename=f"run-{run.id}.webm",
                        headers={"Cache-Control": "private, no-store"})


# ------------------------------------------------------------- reconcile
_reconciling: set = set()
_reconciling_lock = threading.Lock()


@router.post("/runs/{run_id}/reconcile", response_model=AutomationRunOut)
async def reconcile_run(run_id: int, db: Session = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Read the portal's recorded marks back and compare them with the submission.

    Opens a browser (Playwright sync API), so it runs in the threadpool. One
    reconcile per run at a time: two would log interleaved events.
    """
    with _reconciling_lock:
        if run_id in _reconciling:
            raise HTTPException(409, f"Run #{run_id} is already being reconciled. Wait for "
                                     "that check to finish.")
        _reconciling.add(run_id)
    try:
        return await run_in_threadpool(_reconcile, db, user, run_id)
    finally:
        with _reconciling_lock:
            _reconciling.discard(run_id)


def _reconcile(db: Session, user: User, run_id: int) -> dict:
    run = _get_run(db, run_id)
    if run.mode != RunMode.LIVE:
        raise HTTPException(409, f"Run #{run.id} is a {run.mode.replace('_', ' ')} run. Only "
                                 "a live engine run submits anything to reconcile.")
    if run.status in RunStatus.ACTIVE:
        raise HTTPException(409, f"Run #{run.id} is still in progress.")
    scope = set(json.loads(run.scope_row_ids or "[]"))
    if not any(r.id in scope and r.final_status == RowStatus.SUBMITTED
               for r in run.batch.rows):
        raise HTTPException(409, f"Run #{run.id} has no submitted records to reconcile.")
    profile = (db.get(PortalProfile, run.profile_id) if run.profile_id else None) \
        or profiles.get_active(db)
    spec = profiles.effective_spec(db, profile)
    if not spec["paths"].get("records") or not spec["elements"].get("records_row"):
        raise HTTPException(409, f"Portal profile '{profile.name}' has no records page "
                                 "(paths.records and records_row), so there is nothing "
                                 "to read back.")
    try:
        runner.reconcile_run(run.id, user.id)
    except PortalError as exc:
        raise HTTPException(502, f"The portal records could not be read: {exc}") from exc
    except IntegrityError:
        # Another server process reconciled the same run at the same moment.
        raise HTTPException(409, f"Run #{run.id} was being reconciled elsewhere at the "
                                 "same time. Try again.") from None
    db.expire_all()
    return run_to_dict(_get_run(db, run_id))
