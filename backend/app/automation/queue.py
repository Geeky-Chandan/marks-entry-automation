"""Database-backed job queue and worker pool for engine runs (spec section 5).

Runs are rows in automation_runs; the queue is every engine run in status
QUEUED. A dispatcher thread wakes on notify() or once a second, reads the
`automation_max_workers` setting, and claims as many runs as there are free
workers: highest priority first, then oldest, skipping runs scheduled for
the future. A claim is a single conditional UPDATE (status still QUEUED and
no worker yet), so two dispatchers - threads or processes sharing the
database - can never start the same run twice.

Only one engine run works on a portal sheet at a time: two runs on the same
sheet (two batches of one exam) would post each other's rows blank and erase
each other's drafts. The claim itself checks, in the same UPDATE, that no
other engine run on that sheet is claimed or RUNNING; a run whose sheet is
busy simply waits in the queue.

While a run executes, runner.Heartbeat stamps heartbeat_at every few
seconds. recover_interrupted() marks runs whose worker died (heartbeat older
than a minute) as INTERRUPTED so they can be resumed from their checkpoint,
and puts a batch left SUBMITTING back into the state it had before the run.
It runs at start-up and then every RECOVERY_SECONDS from the dispatcher, so
a worker that dies while the process keeps running (or a dead process in a
multi-process deployment) does not leave its run active forever. A worker
thread whose run is still active when execute_run returns is settled the
same way at once.

Each thread uses its own database session, which keeps SQLite happy.
"""
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, aliased

from ..constants import AuditAction, BatchStatus, RowStatus, RunMode, RunStatus
from ..database import session_scope
from ..models import AutomationEvent, AutomationRun, Course, Exam, UploadBatch
from ..services import audit as audit_service
from ..services import settings_store
from . import runner

logger = logging.getLogger("marks-entry.automation.queue")

STALE_AFTER = timedelta(seconds=60)
POLL_SECONDS = 1.0
RECOVERY_SECONDS = 30.0
DEFAULT_MAX_WORKERS = 2
ENGINE_MODES = (RunMode.DRY_RUN, RunMode.LIVE)

_lock = threading.RLock()
_recovery_lock = threading.Lock()
_wake = threading.Event()
_stop = threading.Event()
_dispatcher: Optional[threading.Thread] = None
_workers: Dict[int, threading.Thread] = {}


# ------------------------------------------------------------------ public API
def start_workers() -> None:
    """Recover interrupted runs and start the dispatcher. Safe to call repeatedly."""
    global _dispatcher
    with _lock:
        if _dispatcher is not None and _dispatcher.is_alive():
            return
        db = session_scope()
        try:
            recovered = recover_interrupted(db)
            if recovered:
                logger.warning("Marked interrupted runs: %s", recovered)
        finally:
            db.close()
        _stop.clear()
        _dispatcher = threading.Thread(target=_dispatch_loop, name="automation-dispatcher",
                                       daemon=True)
        _dispatcher.start()


def stop_workers(timeout: float = 5.0) -> None:
    """Stop dispatching new runs. Runs already executing finish on their own."""
    global _dispatcher
    with _lock:
        thread = _dispatcher
        _dispatcher = None
    _stop.set()
    _wake.set()
    if thread is not None:
        thread.join(timeout=timeout)


def notify() -> None:
    """Wake the dispatcher now (a run was queued or a worker became free)."""
    _wake.set()


def is_running(run_id: int) -> bool:
    with _lock:
        thread = _workers.get(run_id)
    return bool(thread and thread.is_alive())


def stats() -> Dict[str, int]:
    """{'max': pool size, 'busy': runs executing here, 'queued': runs waiting}."""
    db = session_scope()
    try:
        maximum = _read_max_workers(db)
        queued = (db.query(AutomationRun)
                  .filter(AutomationRun.status == RunStatus.QUEUED,
                          AutomationRun.mode.in_(ENGINE_MODES)).count())
    finally:
        db.close()
    return {"max": maximum, "busy": _busy(), "queued": queued}


def recover_interrupted(db: Session) -> List[int]:
    """Mark engine runs whose worker died as INTERRUPTED. Returns their ids.

    A run counts as orphaned when it is RUNNING, or QUEUED but already claimed
    by a worker, and its heartbeat is missing or older than STALE_AFTER. Runs
    executing in this process are never touched; extension runs are driven
    by a browser, not a worker, and are ignored.
    """
    cutoff = datetime.utcnow() - STALE_AFTER
    with _recovery_lock:
        return _recover_stale(db, cutoff)


def _recover_stale(db: Session, cutoff: datetime) -> List[int]:
    candidates = (
        db.query(AutomationRun)
        .filter(AutomationRun.mode.in_(ENGINE_MODES))
        .filter(or_(AutomationRun.status == RunStatus.RUNNING,
                    (AutomationRun.status == RunStatus.QUEUED)
                    & (AutomationRun.worker_id != "")
                    & AutomationRun.worker_id.isnot(None)))
        .filter(or_(AutomationRun.heartbeat_at.is_(None),
                    AutomationRun.heartbeat_at < cutoff))
        .order_by(AutomationRun.id.asc())
        .all()
    )
    recovered: List[int] = []
    for run in candidates:
        if is_running(run.id):
            continue
        if _interrupt(db, run, stale_before=cutoff):
            recovered.append(run.id)
    return recovered


# ----------------------------------------------------------------- internals
def _busy() -> int:
    with _lock:
        return sum(1 for thread in _workers.values() if thread.is_alive())


def _read_max_workers(db: Session) -> int:
    low, high = settings_store.NUMERIC_KEYS.get("automation_max_workers", (1, 8))
    try:
        value = int(float(settings_store.get_setting(db, "automation_max_workers",
                                                     str(DEFAULT_MAX_WORKERS))))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_WORKERS
    return max(int(low), min(int(high), value))


# Shared with the runner (one definition of "the state before the live run").
_pre_run_batch_status = runner.pre_run_batch_status

UNKNOWN_SUBMIT_MESSAGE = ("Final Submit was clicked before the worker stopped, so whether "
                          "the portal committed this record is unknown. Reconcile the run "
                          "to confirm it.")


def _interrupt(db: Session, run: AutomationRun, stale_before: Optional[datetime] = None,
               reason: str = "") -> bool:
    """Mark a run whose worker is gone INTERRUPTED. Returns False if it changed meanwhile.

    The status change is a conditional UPDATE, so two recovery passes (two
    threads or processes) never interrupt the same run twice. A live run that
    had already clicked Final Submit (its click marker exists) gets the rows
    it was submitting marked SUBMITTED but unconfirmed, and its batch is
    derived from its rows, never sent back to DRY_RUN_PASSED.
    """
    previous = run.status
    last_beat = run.heartbeat_at
    message = reason or (
        "The automation worker stopped unexpectedly (server restart or crash) after "
        f"{run.checkpoint_index} of {run.total_rows} record(s). Resume the run to continue "
        "from its checkpoint.")
    conditions = [AutomationRun.id == run.id, AutomationRun.status == previous]
    if stale_before is not None:
        conditions.append(or_(AutomationRun.heartbeat_at.is_(None),
                              AutomationRun.heartbeat_at < stale_before))
    changed = db.execute(
        update(AutomationRun).where(*conditions)
        .values(status=RunStatus.INTERRUPTED, finished_at=datetime.utcnow(),
                error_message=message)
        .execution_options(synchronize_session=False)
    ).rowcount
    if changed != 1:
        db.rollback()
        return False
    db.expire(run)

    batch = run.batch
    batch_before = batch.status if batch else None
    marker = runner.click_marker(db, run.id) if run.mode == RunMode.LIVE else None
    if marker is not None and batch is not None:
        ids = set(marker.get("row_ids") or [])
        for row in batch.rows:
            if row.id in ids and row.final_status != RowStatus.SUBMITTED:
                row.final_status = RowStatus.SUBMITTED
                row.portal_confirmed = False
                row.portal_message = UNKNOWN_SUBMIT_MESSAGE
    if batch is not None and batch.status == BatchStatus.SUBMITTING:
        other_active = (db.query(AutomationRun)
                        .filter(AutomationRun.batch_id == batch.id,
                                AutomationRun.id != run.id,
                                AutomationRun.status.in_(RunStatus.ACTIVE))
                        .first())
        if other_active is None:
            batch.status = (runner.settle_batch_status(db, batch) if marker is not None
                            else runner.pre_run_batch_status(db, batch))

    last = (db.query(AutomationEvent.sequence)
            .filter(AutomationEvent.run_id == run.id)
            .order_by(AutomationEvent.sequence.desc()).limit(1).scalar())
    db.add(AutomationEvent(
        run_id=run.id, sequence=int(last or 0) + 1, action="run.interrupted",
        status="FAILED", message=run.error_message,
        meta=json.dumps({"previous_status": previous, "worker_id": run.worker_id or "",
                         "last_heartbeat": last_beat.isoformat() if last_beat else None,
                         "final_submit_clicked": marker is not None}),
    ))
    audit_service.record(
        db, None, AuditAction.RUN_INTERRUPTED, "automation_run", run.id,
        summary=(f"Run #{run.id} for batch #{run.batch_id} was interrupted: its worker "
                 f"stopped (last heartbeat {last_beat.isoformat() if last_beat else 'never'})."),
        before={"status": previous, "batch_status": batch_before},
        after={"status": run.status, "batch_status": batch.status if batch else None,
               "checkpoint_index": run.checkpoint_index},
    )
    db.commit()
    return True


def _sheet_busy_clause(run_id: int, sheet: str):
    """SQL: another engine run on `sheet` is claimed (QUEUED with a worker) or RUNNING."""
    other = aliased(AutomationRun)
    busy = (select(other.id)
            .join(UploadBatch, other.batch_id == UploadBatch.id)
            .join(Exam, UploadBatch.exam_id == Exam.id)
            .join(Course, Exam.course_id == Course.id)
            .where(other.id != run_id,
                   other.mode.in_(ENGINE_MODES),
                   or_(other.status == RunStatus.RUNNING,
                       and_(other.status == RunStatus.QUEUED, other.worker_id != "",
                            other.worker_id.isnot(None))),
                   runner.sheet_code_expr() == sheet))
    return busy.exists()


def _claim(db: Session, run_id: int, sheet: Optional[str] = None) -> Optional[str]:
    """Atomically take a QUEUED run for this process. Returns the worker id.

    With `sheet`, the claim also fails while another engine run on that
    portal sheet is claimed or running (checked in the same UPDATE).
    """
    worker_id = f"{runner.worker_identity()}:{run_id}"[:64]
    conditions = [AutomationRun.id == run_id,
                  AutomationRun.status == RunStatus.QUEUED,
                  or_(AutomationRun.worker_id == "", AutomationRun.worker_id.is_(None))]
    if sheet:
        conditions.append(~_sheet_busy_clause(run_id, sheet))
    result = db.execute(
        update(AutomationRun)
        .where(*conditions)
        .values(worker_id=worker_id, heartbeat_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return worker_id if result.rowcount == 1 else None


def _dispatch_once() -> int:
    """Claim and start as many due runs as there are free workers."""
    db = session_scope()
    started = 0
    try:
        free = _read_max_workers(db) - _busy()
        if free <= 0:
            return 0
        now = datetime.utcnow()
        # Every due run, in claim order: runs whose sheet is busy are passed
        # over, so the free workers go to the next runs on other sheets.
        due = (db.query(AutomationRun.id, runner.sheet_code_expr())
               .join(UploadBatch, AutomationRun.batch_id == UploadBatch.id)
               .join(Exam, UploadBatch.exam_id == Exam.id)
               .join(Course, Exam.course_id == Course.id)
               .filter(AutomationRun.status == RunStatus.QUEUED,
                       AutomationRun.mode.in_(ENGINE_MODES),
                       or_(AutomationRun.worker_id == "", AutomationRun.worker_id.is_(None)),
                       or_(AutomationRun.scheduled_for.is_(None),
                           AutomationRun.scheduled_for <= now))
               .order_by(AutomationRun.priority.desc(), AutomationRun.id.asc())
               .limit(free + 200).all())
        passed: set = set()
        for run_id, sheet in due:
            if _stop.is_set() or started >= free:
                break
            if sheet in passed:
                continue  # an earlier run on this sheet goes first
            passed.add(sheet)
            if _claim(db, run_id, sheet) is None:
                continue  # the sheet is busy, or another dispatcher won the race
            thread = threading.Thread(target=_work, args=(run_id,),
                                      name=f"automation-run-{run_id}", daemon=True)
            with _lock:
                _workers[run_id] = thread
            thread.start()
            started += 1
    finally:
        db.close()
    return started


def _settle_orphan(run_id: int) -> bool:
    """After execute_run returned: interrupt the run if it is somehow still active.

    Covers failures before the run's own error handling (e.g. the database
    failing while the run is loaded) or inside it (finish() raising), which
    would otherwise leave a claimed QUEUED or RUNNING run behind.
    """
    db = session_scope()
    try:
        run = db.get(AutomationRun, run_id)
        if run is None or run.mode not in ENGINE_MODES:
            return False
        own = (run.worker_id or "").startswith(f"{runner.worker_identity()}:")
        if run.status == RunStatus.RUNNING or (run.status == RunStatus.QUEUED and own):
            return _interrupt(db, run, reason=(
                "The automation worker failed before it could record the run's outcome, "
                f"after {run.checkpoint_index} of {run.total_rows} record(s). Resume the run "
                "to continue from its checkpoint."))
        return False
    finally:
        db.close()


def _work(run_id: int) -> None:
    try:
        runner.execute_run(run_id)
    except Exception:  # noqa: BLE001 - keep the pool alive whatever a run does
        logger.exception("Automation run %s crashed", run_id)
    finally:
        try:
            if _settle_orphan(run_id):
                logger.warning("Automation run %s ended without an outcome; marked "
                               "INTERRUPTED", run_id)
        except Exception:  # noqa: BLE001 - periodic recovery picks it up later
            logger.exception("Could not settle automation run %s", run_id)
        with _lock:
            _workers.pop(run_id, None)
        notify()


def _recover_once() -> List[int]:
    db = session_scope()
    try:
        recovered = recover_interrupted(db)
    finally:
        db.close()
    if recovered:
        logger.warning("Marked interrupted runs: %s", recovered)
    return recovered


def _dispatch_loop() -> None:
    last_recovery = time.monotonic()
    while not _stop.is_set():
        _wake.wait(POLL_SECONDS)
        _wake.clear()
        if _stop.is_set():
            break
        if time.monotonic() - last_recovery >= RECOVERY_SECONDS:
            last_recovery = time.monotonic()
            try:
                _recover_once()
            except Exception:  # noqa: BLE001 - retried at the next interval
                logger.exception("Automation recovery pass failed")
        try:
            _dispatch_once()
        except Exception:  # noqa: BLE001 - a DB hiccup must not kill the dispatcher
            logger.exception("Automation dispatcher pass failed")
