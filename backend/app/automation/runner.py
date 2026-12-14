"""Automation run worker: drives the portal for one run and records everything.

execute_run(run_id) is the worker entry point (called by the job queue in a
worker thread; it owns its database session). One run:

1. loads the active portal profile and the automation_* settings,
2. signs in, opens the sheet and walks its pages: on each page it enters the
   run's records that the page lists, verifies every value by reading it
   back, then saves the page and moves on ("Save & Next"),
3. previews (always), checks that the confirmation page lists nothing but
   approved marks and, for a live run without failed records, submits and
   reconciles the portal's recorded marks against what was sent.

Safety rules:

* run.checkpoint_index only counts records whose value is durable on the
  portal (their page was saved) or that needed no save, so a resume never
  skips a value that was typed but not saved. On cancel or circuit-open the
  current page is saved once before stopping.
* A record that cannot be entered is put back to the value the portal showed
  before; if even that fails, the run stops before anything else is saved.
* A page the portal rejects (validation message) fails the records it names
  and is saved again without them; it is never mistaken for a saved page.
* A live run with failed records stops at the confirmation page. Final Submit
  is clicked only when the confirmation page lists exactly the approved
  marks (this run's, and approved batches' for the same sheet).
* Cancel is honoured inside retry loops and right before preview and submit.
* A portal.submit event with meta {"stage": "click"} is committed before the
  click, so a failure after it is recorded as "outcome unknown" (and settled
  by reading the portal records back), never as "nothing submitted".

Resilience: navigations and row entries are retried with exponential backoff
on transient portal errors; an expired session is signed in again, the same
page reopened and any value typed on it but not yet saved typed again; a
circuit breaker stops the run after too many consecutive record failures so
the rest stay untouched for a resume. Rows already showing the right value
are verified and left alone, which makes runs idempotent. Getting back to the
sheet before a retry (sign in, reload) has a retry budget of its own, so a
portal that fails several requests in a row does not use up the attempts of
the step being retried; a Save & Next the portal accepted before its next
page failed to load is finished by loading that page, not by saving again.
Every sign-in after the first is logged as portal.relogin and counted.

Observability: every step is an automation_events row (action vocabulary in
docs/PORTAL_PROFILE_SPEC.md section 4) with duration and attempt; the run
carries retry/heal/relogin/page counts, row latency (avg, p95), a Playwright
trace and optionally a video, and a heartbeat the queue uses to detect dead
workers. Summary events (run.start, run.dry_stop, run.finish, ...) carry no
duration: the run's own duration_ms is on the run row.
"""
import json
import math
import os
import re
import socket
import threading
import time
import traceback
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from ..config import SCREENSHOT_DIR
from ..constants import AuditAction, BatchStatus, RowStatus, RunMode, RunStatus
from ..database import session_scope
from ..models import (AutomationEvent, AutomationRun, BatchRow, Course, Enrollment, Exam,
                      PortalProfile, Student, UploadBatch, User)
from ..services import ai as ai_service
from ..services import audit as audit_service
from ..services import settings_store
from ..services.serializers import submittable_rows
from . import profiles
from .errors import PortalError, PortalValidationError, SessionLostError, TransientPortalError
from .portal_driver import TRACE_MARKER, PortalDriver
from .resilience import CircuitBreaker, RetryPolicy, recovery_attempts

HEARTBEAT_SECONDS = 5.0
TRACE_FILENAME = "trace.zip"
VIDEO_FILENAME = "video.webm"
CHANNEL = "engine"
# Longest a run waits for one AI locator suggestion (the API call itself is
# bounded at ai.LOCATOR_TIMEOUT_SECONDS with no retries).
AI_HEAL_DEADLINE_SECONDS = 25.0
DEFAULT_KEEP_RUNS = 30
# Batches whose approved marks may legitimately sit on a sheet's confirmation
# page (as drafts or as already recorded marks).
CONFIRMABLE_BATCH_STATES = (BatchStatus.APPROVED, BatchStatus.DRY_RUN_PASSED,
                            BatchStatus.SUBMITTING, BatchStatus.PARTIALLY_FAILED,
                            BatchStatus.COMPLETED)
CLICK_STAGE = "click"
_RUN_DIR_RE = re.compile(r"run-(\d+)")

# Run outcomes of the page walk.
_DONE, _CANCELLED, _CIRCUIT_OPEN = "done", "cancelled", "circuit_open"


class VerificationMismatch(PortalError):
    """The value read back from the portal differs from the value typed."""


class FieldRestoreError(PortalError):
    """A failed record's field could not be put back to its previous value."""


class RunCancelled(Exception):
    """Cancel was requested; raised out of retry loops to stop the run."""


def worker_identity() -> str:
    """host:pid of this process, used as the prefix of worker ids."""
    return f"{socket.gethostname()[:40]}:{os.getpid()}"


def _run_dir(run_id: int) -> Path:
    path = SCREENSHOT_DIR / f"run-{run_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def same_mark(shown: str, expected: str) -> bool:
    """Whether a portal value equals the intended one ('15' == '15.0', 'ab' == 'AB')."""
    shown, expected = (shown or "").strip(), (expected or "").strip()
    if shown.upper() == expected.upper():
        return True
    try:
        return float(shown) == float(expected)
    except ValueError:
        return False


def marks_text(row: BatchRow, absent_value: str = "AB") -> str:
    """The text to type for a row: the portal's absent marker or the number."""
    if row.is_absent or row.final_status == RowStatus.ABSENT:
        return absent_value
    value = row.parsed_marks or 0.0
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _enrollment(row: BatchRow) -> str:
    return row.student.enrollment_no if row.student else row.raw_enrollment


def _percentile(values: List[int], pct: float) -> int:
    """Nearest-rank percentile."""
    if not values:
        return 0
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return int(ordered[rank - 1])


def _ms_since(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def _names(row_value_pairs, limit: int = 10) -> str:
    items = list(row_value_pairs)
    text = ", ".join(items[:limit])
    return text + (f" and {len(items) - limit} more" if len(items) > limit else "")


# -------------------------------------------------------------- batch state
def sheet_code(batch: UploadBatch) -> str:
    """The portal sheet a batch is entered on."""
    return batch.exam.portal_code or batch.exam.course.code


def sheet_code_expr():
    """SQL expression of sheet_code() over exams joined with courses."""
    return func.coalesce(func.nullif(Exam.portal_code, ""), Course.code)


def _other_active_run(db: Session, batch: UploadBatch, run_id: Optional[int]) -> bool:
    query = db.query(AutomationRun.id).filter(AutomationRun.batch_id == batch.id,
                                              AutomationRun.status.in_(RunStatus.ACTIVE))
    if run_id is not None:
        query = query.filter(AutomationRun.id != run_id)
    return query.first() is not None


def pre_run_batch_status(db: Session, batch: UploadBatch) -> str:
    """The state a batch had before a live run moved it to SUBMITTING.

    A live run starts from APPROVED, DRY_RUN_PASSED (a full, clean dry run
    exists) or PARTIALLY_FAILED (part of the batch is already on the portal).
    A resumed or retry-only dry run covered part of the batch, so it does not
    count as the clean dry run.
    """
    if any(row.final_status == RowStatus.SUBMITTED for row in batch.rows):
        return BatchStatus.PARTIALLY_FAILED
    clean_dry_run = (db.query(AutomationRun.id)
                     .filter(AutomationRun.batch_id == batch.id,
                             AutomationRun.mode == RunMode.DRY_RUN,
                             AutomationRun.status == RunStatus.COMPLETED,
                             AutomationRun.failure_count == 0,
                             AutomationRun.skipped_count == 0,
                             AutomationRun.resumed_from_run_id.is_(None))
                     .first())
    return BatchStatus.DRY_RUN_PASSED if clean_dry_run else BatchStatus.APPROVED


def settle_batch_status(db: Session, batch: UploadBatch) -> str:
    """A batch's state derived from all of its rows after marks reached the portal.

    COMPLETED only when every submittable row is SUBMITTED and confirmed by
    the portal, PARTIALLY_FAILED when some are, otherwise the pre-run state.
    """
    rows = submittable_rows(batch)
    if rows and all(r.final_status == RowStatus.SUBMITTED and r.portal_confirmed
                    for r in rows):
        return BatchStatus.COMPLETED
    if any(r.final_status == RowStatus.SUBMITTED for r in batch.rows):
        return BatchStatus.PARTIALLY_FAILED
    return pre_run_batch_status(db, batch)


def click_marker(db: Session, run_id: int) -> Optional[Dict[str, Any]]:
    """Meta of the run's "about to click Final Submit" event, or None."""
    raw = (db.query(AutomationEvent.meta)
           .filter(AutomationEvent.run_id == run_id,
                   AutomationEvent.action == "portal.submit",
                   AutomationEvent.meta.like(f'%"stage": "{CLICK_STAGE}"%'))
           .order_by(AutomationEvent.sequence.desc()).limit(1).scalar())
    if raw is None:
        return None
    try:
        meta = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return meta if isinstance(meta, dict) else {}


# ------------------------------------------------------- artifact retention
def _trace_is_clean(path: Path) -> bool:
    """Whether a trace.zip was written by the credential-free tracer."""
    try:
        with zipfile.ZipFile(path) as archive:
            return TRACE_MARKER in archive.namelist()
    except Exception:  # noqa: BLE001 - unreadable counts as not clean
        return False


def prune_artifacts(db: Session, keep: int) -> List[int]:
    """Delete trace.zip and video.webm outside the newest `keep` run folders.

    Screenshots and database rows are kept; run.trace_file/video_file of the
    pruned runs are cleared. Traces written before tracing became
    credential-free (no marker entry) are deleted whatever their age, since
    they may hold the portal password, and so are chunk files a crashed run
    left behind. Runs still active are never touched. Returns the ids of the
    runs whose files were removed.
    """
    keep = max(1, int(keep))
    root = SCREENSHOT_DIR
    if not root.is_dir():
        return []
    folders: List[Tuple[int, Path]] = []
    for path in root.iterdir():
        match = _RUN_DIR_RE.fullmatch(path.name)
        if match and path.is_dir():
            folders.append((int(match.group(1)), path))
    folders.sort(reverse=True)
    active = {run_id for (run_id,) in db.query(AutomationRun.id)
              .filter(AutomationRun.status.in_(RunStatus.ACTIVE)).all()}
    pruned: List[int] = []
    for position, (run_id, folder) in enumerate(folders):
        if run_id in active:
            continue
        old = position >= keep
        removed = False
        for name in (TRACE_FILENAME, VIDEO_FILENAME):
            path = folder / name
            if not path.is_file():
                continue
            if old or (name == TRACE_FILENAME and not _trace_is_clean(path)):
                try:
                    path.unlink()
                    removed = True
                except OSError:
                    pass
        for leftover in folder.glob("trace.part*.zip"):
            try:
                leftover.unlink()
            except OSError:
                pass
        if removed:
            pruned.append(run_id)
    if pruned:
        for run in db.query(AutomationRun).filter(AutomationRun.id.in_(pruned)).all():
            folder = SCREENSHOT_DIR / f"run-{run.id}"
            if run.trace_file and not (folder / run.trace_file).is_file():
                run.trace_file = ""
            if run.video_file and not (folder / run.video_file).is_file():
                run.video_file = ""
        db.commit()
    return pruned


# ------------------------------------------------------------------ settings
@dataclass
class EngineSettings:
    """The automation_* settings (and portal credentials) as typed values."""
    username: str
    password: str
    headless: bool
    retry_attempts: int
    backoff_ms: int
    circuit_breaker: int
    action_timeout_ms: int
    type_delay_ms: int
    trace: bool
    video: bool
    reconcile: bool
    ai_heal: bool
    keep_runs: int = DEFAULT_KEEP_RUNS

    @classmethod
    def from_values(cls, values: Dict[str, str]) -> "EngineSettings":
        def number(key: str, default: int) -> int:
            low, high = settings_store.NUMERIC_KEYS.get(key, (None, None))
            try:
                result = int(float(values.get(key, default)))
            except (TypeError, ValueError):
                return default
            if low is not None:
                result = max(int(low), min(int(high), result))
            return result

        def flag(key: str, default: bool) -> bool:
            raw = values.get(key)
            if raw is None:
                return default
            return str(raw).strip().lower() in {"1", "true", "yes", "on"}

        return cls(
            username=values.get("portal_username", ""),
            password=values.get("portal_password", ""),
            headless=flag("portal_headless", True),
            retry_attempts=number("automation_retry_attempts", 3),
            backoff_ms=number("automation_backoff_ms", 400),
            circuit_breaker=number("automation_circuit_breaker", 5),
            action_timeout_ms=number("automation_action_timeout_ms", 15000),
            type_delay_ms=number("automation_type_delay_ms", 0),
            trace=flag("automation_trace", True),
            video=flag("automation_video", False),
            reconcile=flag("automation_reconcile", True),
            ai_heal=flag("automation_ai_heal", True),
            keep_runs=number("automation_artifact_keep_runs", DEFAULT_KEEP_RUNS),
        )


# ------------------------------------------------------------------- logging
class RunLogger:
    """Appends automation_events rows for one run, continuing its sequence."""

    def __init__(self, db: Session, run: AutomationRun):
        self.db = db
        self.run = run
        last = (db.query(AutomationEvent.sequence)
                .filter(AutomationEvent.run_id == run.id)
                .order_by(AutomationEvent.sequence.desc()).limit(1).scalar())
        self.sequence = int(last or 0)

    def log(self, action: str, status: str = "INFO", message: str = "",
            row_id: Optional[int] = None, screenshot: str = "", duration_ms: int = 0,
            attempt: int = 1, meta: Optional[Dict[str, Any]] = None) -> AutomationEvent:
        self.sequence += 1
        event = AutomationEvent(
            run_id=self.run.id,
            batch_row_id=row_id,
            sequence=self.sequence,
            action=action,
            status=status,
            message=message,
            screenshot=screenshot,
            duration_ms=int(duration_ms),
            attempt=int(attempt),
            meta=json.dumps(meta, ensure_ascii=False, default=str) if meta else "",
        )
        self.db.add(event)
        self.db.commit()
        return event


class Heartbeat:
    """Background thread stamping run.heartbeat_at while the run is alive.

    Uses its own session so a long Playwright wait in the worker thread never
    delays the heartbeat; the queue treats a heartbeat older than a minute as
    a dead worker.
    """

    def __init__(self, run_id: int, interval: float = HEARTBEAT_SECONDS):
        self.run_id = run_id
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name=f"automation-heartbeat-{run_id}")

    def __enter__(self) -> "Heartbeat":
        self.beat()
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> bool:
        self._stop.set()
        self._thread.join(timeout=self.interval + 1)
        return False

    def beat(self) -> None:
        db = session_scope()
        try:
            db.execute(update(AutomationRun).where(AutomationRun.id == self.run_id)
                       .values(heartbeat_at=datetime.utcnow()))
            db.commit()
        except Exception:  # noqa: BLE001 - a missed beat is retried next interval
            db.rollback()
        finally:
            db.close()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.beat()


# --------------------------------------------------------------- reconcile
NOT_ON_RECORD = "Not found on the portal's recorded marks after submission."


def _reconcile(db: Session, run: AutomationRun, driver: PortalDriver, logger: RunLogger,
               expected: List[Tuple[BatchRow, str, str]], portal_code: str,
               open_records: Callable[[], None], actor=None) -> Optional[Dict[str, Any]]:
    """Read the portal's recorded marks back and compare them with what was sent.

    A record the portal shows with the sent value is confirmed (and a record
    an earlier read-back had flagged becomes SUBMITTED again). A missing or
    different record is flagged FAILED with a row.fail event (meta stage
    "reconcile") and counted in run.failure_count, so retry-failed can enter
    it again. Stores run.reconciliation, logs run.reconcile and audits
    RUN_RECONCILED. Returns the result, or None when the profile has no
    records page to read.
    """
    if not driver.paths.get("records") or not driver.spec["elements"].get("records_row"):
        logger.log("run.reconcile", "INFO",
                   "The portal profile has no records page, so the submission could not "
                   "be read back. Add paths.records and records_row/records_marks to the "
                   "profile to enable reconciliation.")
        return None

    started = time.monotonic()
    open_records()
    mismatched: List[Dict[str, str]] = []
    missing: List[str] = []
    matched = 0
    for row, enrollment, value in expected:
        found = driver.read_recorded(enrollment)
        if found is not None and same_mark(found, value):
            matched += 1
            if not row.portal_confirmed or row.final_status == RowStatus.FAILED:
                row.portal_message = "Confirmed on the portal's recorded marks."
            row.portal_confirmed = True
            row.final_status = RowStatus.SUBMITTED
            continue
        if found is None:
            missing.append(enrollment)
            problem = NOT_ON_RECORD
        else:
            mismatched.append({"enrollment": enrollment, "expected": value, "found": found})
            problem = f"Portal records show '{found}', expected '{value}'."
        row.portal_confirmed = False
        row.portal_message = problem
        if row.final_status != RowStatus.FAILED:
            row.final_status = RowStatus.FAILED
            run.failure_count = (run.failure_count or 0) + 1
        logger.log("row.fail", "FAILED", f"{enrollment}: {problem}", row_id=row.id,
                   meta={"stage": "reconcile", "expected": value, "found": found})

    result = {
        "checked": len(expected),
        "matched": matched,
        "mismatched": mismatched,
        "missing": missing,
        "at": datetime.utcnow().isoformat(),
    }
    run.reconciliation = json.dumps(result, ensure_ascii=False)
    clean = not mismatched and not missing
    logger.log(
        "run.reconcile", "SUCCESS" if clean else "WARNING",
        (f"Portal records confirm all {matched} submitted record(s) for {portal_code}."
         if clean else
         f"Portal records differ for {len(mismatched) + len(missing)} of {len(expected)} "
         f"record(s): {len(mismatched)} with a different value, {len(missing)} missing. "
         "They are marked FAILED so they can be entered again."),
        duration_ms=_ms_since(started),
        meta={"checked": len(expected), "matched": matched,
              "mismatched": len(mismatched), "missing": len(missing)},
    )
    audit_service.record(
        db, actor, AuditAction.RUN_RECONCILED, "automation_run", run.id,
        summary=(f"Reconciled run #{run.id} against the portal records: {matched} of "
                 f"{len(expected)} confirmed."),
        after=result,
    )
    db.commit()
    return result


# ----------------------------------------------------- confirmation check
@dataclass
class ConfirmationCheck:
    """What the confirmation page lists compared with the approved marks."""
    total: int = 0                                    # entry rows on the page
    listed: Dict[str, str] = field(default_factory=dict)   # known enrollment -> shown
    commit: List[Tuple[BatchRow, str]] = field(default_factory=list)  # rows a submit commits
    problems: List[str] = field(default_factory=list)
    unknown: int = 0
    on_record: List[str] = field(default_factory=list)  # listed with the value on record

    @property
    def ok(self) -> bool:
        return not self.problems

    def meta(self, batch_id: int) -> Dict[str, Any]:
        own = sum(1 for row, _ in self.commit if row.batch_id == batch_id)
        return {"listed": self.total, "approved": len(self.commit), "own": own,
                "other_batches": len(self.commit) - own, "on_record": len(self.on_record),
                "unknown": self.unknown, "problems": self.problems[:20]}


# ------------------------------------------------------------------- engine
class RunExecution:
    """State and steps of one engine run. Use execute_run(); this is its body."""

    def __init__(self, db: Session, run: AutomationRun):
        self.db = db
        self.run = run
        self.batch: UploadBatch = run.batch
        self.logger = RunLogger(db, run)
        self.directory = _run_dir(run.id)
        self.dry_run = run.mode == RunMode.DRY_RUN
        self.started = time.monotonic()
        try:
            from playwright.sync_api import Error as PlaywrightError
        except ImportError:  # the driver reports the missing package on start()
            PlaywrightError = PortalError
        self._row_retryable = (TransientPortalError, VerificationMismatch, PlaywrightError)

        # Filled in by prepare().
        self.settings: Optional[EngineSettings] = None
        self.profile: Optional[PortalProfile] = None
        self.spec: Dict[str, Any] = {}
        self.base_url = ""
        self.portal_code = ""
        self.absent_value = "AB"
        self.max_pages = 50
        self.policy = RetryPolicy(1, 0)
        self.recovery = RetryPolicy(1, 0)   # getting back to the sheet before a retry
        self.breaker = CircuitBreaker(1)

        self.driver: Optional[PortalDriver] = None
        self.rows: List[BatchRow] = []
        self.order: List[int] = []          # scope in processing order
        self.processed = 0                  # == run.processed_rows
        self.unsaved: List[Tuple[BatchRow, str, str]] = []  # typed on this page, not saved
        self._originals: Dict[int, str] = {}  # row id -> value shown before typing
        self.filled_ids: Set[int] = set()   # typed and verified in this run
        self.verified_ids: Set[int] = set()  # already right on the portal
        self.failed_ids: Set[int] = set()   # failed in this run
        self.skipped_ids: Set[int] = set()
        self.row_durations: List[int] = []
        self.heals: Dict[str, Dict[str, int]] = {}
        # element -> candidate -> {candidate, at, run_id}: AI-found locators used
        self.ai_used: Dict[str, Dict[str, Dict[str, Any]]] = {}
        # A field could not be restored: never post this page again.
        self._page_dirty = False
        # Final Submit was clicked (the click marker is committed).
        self.clicked = False
        self._submit_recorded = False
        self.touched_batch_ids: Set[int] = set()
        # Said on the next portal.page event: the previous page was saved
        # before its next page failed to load, and was not saved again.
        self._page_note = ""
        # Terminal status, published by finish() once telemetry, artifacts and
        # reconciliation are stored, so a poller never sees a half-finished run.
        self.outcome: Optional[str] = None

    # -- setup -------------------------------------------------------------
    def prepare(self) -> None:
        """Load settings and profile, fix the scope and mark the run RUNNING."""
        run, batch, db = self.run, self.batch, self.db
        values = settings_store.get_all(db)
        self.settings = EngineSettings.from_values(values)
        self.profile = profiles.get_active(db)
        self.spec = profiles.effective_spec(db, self.profile)
        self.base_url = profiles.portal_base_url(self.profile, values)
        self.portal_code = sheet_code(batch)
        self.absent_value = str(self.spec["flow"].get("absent_value") or "AB")
        self.max_pages = int(self.spec["flow"].get("max_pages") or 50)
        self.policy = RetryPolicy(self.settings.retry_attempts, self.settings.backoff_ms)
        self.recovery = RetryPolicy(recovery_attempts(self.settings.retry_attempts),
                                    self.settings.backoff_ms)
        self.breaker = CircuitBreaker(self.settings.circuit_breaker)

        # The scope was fixed when the run was created (a full run, a resume, or
        # a retry of failed records only), so a resumed run never widens its work.
        scope_ids = json.loads(run.scope_row_ids or "[]")
        if scope_ids:
            by_id = {r.id: r for r in batch.rows}
            self.rows = [by_id[i] for i in scope_ids if i in by_id]
        else:
            self.rows = submittable_rows(batch)
        self.order = [r.id for r in self.rows]
        run.scope_row_ids = json.dumps(self.order)

        run.status = RunStatus.RUNNING
        run.channel = CHANNEL
        run.profile_id = self.profile.id
        run.profile_name = self.profile.name
        run.worker_id = run.worker_id or f"{worker_identity()}:{run.id}"
        run.heartbeat_at = datetime.utcnow()
        run.total_rows = len(self.rows)
        for counter in ("processed_rows", "checkpoint_index", "success_count",
                        "failure_count", "skipped_count", "already_done_count",
                        "retry_count", "heal_count", "relogin_count", "page_count"):
            setattr(run, counter, 0)
        self.db.commit()

        resumed_note = (f" Resuming from run #{run.resumed_from_run_id}."
                        if run.resumed_from_run_id else "")
        self.logger.log(
            "run.start", "INFO",
            f"{'Dry run' if self.dry_run else 'Live run'} started for batch #{batch.id} "
            f"({len(self.rows)} record(s)) against {self.base_url} using profile "
            f"'{self.profile.name}'.{resumed_note}",
            meta={"profile_id": self.profile.id, "profile_version": self.profile.version,
                  "retry_attempts": self.settings.retry_attempts,
                  "recovery_attempts": self.recovery.attempts,
                  "circuit_breaker": self.settings.circuit_breaker},
        )

    def _ai_healer(self) -> Optional[Callable[[str, str, Dict[str, str]], List[str]]]:
        """Claude-backed locator suggestions, or None when AI is off/unavailable.

        Each suggestion is one bounded API call made on a helper thread with
        its own database session; the run waits at most
        AI_HEAL_DEADLINE_SECONDS and never asks once cancel was requested.
        The resolver decides which elements may be healed at all.
        """
        if not self.settings.ai_heal:
            return None
        try:
            if not ai_service.status(self.db)["available"]:
                return None
        except Exception:  # noqa: BLE001 - AI is optional
            return None
        run_id = self.run.id
        asked: set = set()   # one AI attempt per element per run, whatever asks

        def heal(key: str, html: str, variables: Dict[str, str]) -> List[str]:
            if self._cancel_requested():
                raise PortalError("the run is being cancelled")
            if key in asked:
                raise PortalError("the AI was already asked for this element in this run")
            asked.add(key)
            description = profiles.ELEMENT_DESCRIPTIONS.get(key, key.replace("_", " "))
            enrollment = str((variables or {}).get("enrollment") or "")
            answer: Dict[str, Any] = {"candidates": []}

            def ask() -> None:
                db = session_scope()
                try:
                    answer["candidates"] = ai_service.suggest_locator(
                        db, key, description, html, enrollment=enrollment) or []
                except Exception as exc:  # noqa: BLE001 - reported by the resolver
                    answer["error"] = exc
                finally:
                    db.close()

            worker = threading.Thread(target=ask, daemon=True,
                                      name=f"automation-ai-heal-{run_id}-{key}")
            worker.start()
            worker.join(AI_HEAL_DEADLINE_SECONDS)
            if worker.is_alive():
                raise PortalError(f"no answer within {AI_HEAL_DEADLINE_SECONDS:g} s")
            if "error" in answer:
                raise answer["error"]
            return answer["candidates"]
        return heal

    # -- callbacks -----------------------------------------------------------
    def _on_heal(self, key: str, candidate: str, index: int, source: str) -> None:
        self.run.heal_count += 1
        bucket = self.heals.setdefault(key, {})
        bucket[candidate] = bucket.get(candidate, 0) + 1
        if source == "ai":
            # Provenance for the profile page (heal_stats._ai_suggestions). The
            # first report comes right after the AI proposed the candidate.
            self.ai_used.setdefault(key, {}).setdefault(candidate, {
                "candidate": candidate, "run_id": self.run.id,
                "at": datetime.utcnow().isoformat(timespec="seconds")})
        origin = "suggested by AI" if source == "ai" else f"fallback #{index + 1}"
        self.logger.log(
            "locator.healed", "WARNING",
            f"'{key}' was found with {origin}: {candidate}",
            meta={"element": key, "candidate": candidate, "index": index, "source": source},
        )

    def _cancel_requested(self) -> bool:
        """Read the cancel flag from the database (a fresh session, never a cache)."""
        db = session_scope()
        try:
            return bool(db.query(AutomationRun.cancel_requested)
                        .filter(AutomationRun.id == self.run.id).scalar())
        finally:
            db.close()

    def _check_cancel(self) -> None:
        if self._cancel_requested():
            raise RunCancelled()

    # -- resilient navigation ----------------------------------------------
    def _navigate(self, label: str, action: Callable[[], Any], recover: bool = True,
                  cancellable: bool = True) -> Any:
        """Run a navigation step with retries and session recovery.

        The step gets automation_retry_attempts attempts. Before each retry
        the portal is brought back to the sheet (see _recover); that recovery
        has a budget of its own and never uses up the step's attempts. When
        the recovery finds that the failed attempt had done its work (a Save &
        Next the portal accepted), the step is complete and returns None. A
        cancel request stops the retries (RunCancelled).
        """
        def on_retry(next_attempt: int, exc: BaseException, delay_ms: int) -> None:
            if cancellable and self._cancel_requested():
                raise RunCancelled()
            if isinstance(exc, TransientPortalError):
                self.run.retry_count += 1
                self.logger.log(
                    "portal.transient_error", "WARNING",
                    f"{label.capitalize()}: {exc} Retrying in {delay_ms} ms "
                    f"(attempt {next_attempt} of {self.policy.attempts}).",
                    attempt=next_attempt,
                    meta={"attempt": next_attempt, "error": str(exc), "step": label,
                          "delay_ms": delay_ms},
                )

        def recover_before(cause: BaseException, next_attempt: int) -> bool:
            return self._recover(label, cause, next_attempt, cancellable)

        return self.policy.call(action, retry_on=(TransientPortalError, SessionLostError),
                                on_retry=on_retry, recover=recover_before if recover else None)

    def _recover(self, label: str, cause: BaseException, attempt: int,
                 cancellable: bool = True) -> bool:
        """Bring the portal back to the sheet so a failed step can run again.

        Signs in again when the session was lost. Then, if the step was a Save
        & Next the portal accepted before its next page failed to load, loads
        that next page: the step is done (returns True) and the page is not
        saved twice. Otherwise reopens the page the run was on and types again
        the values the reload discarded (returns False).

        Its own budget (self.recovery) covers a reload or sign-in that meets
        another 503 or an expired session, so those never use up the step's
        attempts. When that budget runs out the step fails with the last error.
        """
        driver = self.driver
        state = {"signed_out": isinstance(cause, SessionLostError)}

        def restore() -> bool:
            if state["signed_out"]:
                self._sign_in_again(label, attempt)
                state["signed_out"] = False
            if driver.has_accepted_save:
                saved_page = driver.page_number
                if driver.complete_interrupted_save():
                    self._page_note = (f"The portal had saved page {saved_page} before this "
                                       "page failed to load, so it was not saved again.")
                    return True
            driver.reopen_current_page()
            return False

        def on_retry(next_try: int, exc: BaseException, delay_ms: int) -> None:
            if cancellable and self._cancel_requested():
                raise RunCancelled()
            if isinstance(exc, SessionLostError):
                state["signed_out"] = True   # signing in again is part of the next try
                return
            self.run.retry_count += 1
            self.logger.log(
                "portal.transient_error", "WARNING",
                f"{label.capitalize()}: getting back to the sheet failed: {exc} Trying again "
                f"in {delay_ms} ms (recovery try {next_try} of {self.recovery.attempts}; "
                "the step itself keeps its attempts).",
                attempt=attempt,
                meta={"attempt": attempt, "error": str(exc), "step": label,
                      "delay_ms": delay_ms, "recovery_try": next_try},
            )

        try:
            done = self.recovery.call(restore, retry_on=(TransientPortalError, SessionLostError),
                                      on_retry=on_retry)
        except (TransientPortalError, SessionLostError) as exc:
            raise exc.__class__(
                f"{label.capitalize()}: the portal could not be brought back to the sheet in "
                f"{self.recovery.attempts} tries. {exc}") from exc
        if done:
            return True
        reason = ("the portal session expired" if isinstance(cause, SessionLostError)
                  else "a temporary portal error")
        self._redo_unsaved(reason, attempt)
        return False

    def _sign_in_again(self, label: str, attempt: int) -> None:
        """Sign in after the portal dropped the session.

        Counted and logged as soon as the sign-in succeeds, so it is never
        lost when what follows (reloading the sheet) fails and is retried.
        """
        driver = self.driver
        started = time.monotonic()
        driver.login(self.settings.username, self.settings.password)
        self.run.relogin_count += 1
        where = (f" Returning to page {driver.page_number} of the sheet."
                 if driver.portal_code else "")
        self.logger.log("portal.relogin", "WARNING",
                        f"The portal session expired. Signed in again.{where}",
                        duration_ms=_ms_since(started), attempt=attempt,
                        meta={"page": driver.page_number, "unsaved": len(self.unsaved),
                              "step": label})

    def _redo_unsaved(self, reason: str, attempt: int) -> None:
        """Type again the values entered on this page that the portal did not keep."""
        for row, enrollment, value in self.unsaved:
            started = time.monotonic()
            if same_mark(self.driver.read_marks(enrollment), value):
                continue  # the portal saved it before failing
            self.driver.fill_marks(enrollment, value)
            shown = self.driver.read_marks(enrollment)
            if not same_mark(shown, value):
                raise VerificationMismatch(
                    f"Portal shows '{shown}' after typing '{value}' for {enrollment}.")
            self.run.retry_count += 1
            self.logger.log("row.retry", "WARNING",
                            f"{enrollment}: entered {value} again after {reason}.",
                            row_id=row.id, duration_ms=_ms_since(started), attempt=attempt,
                            meta={"attempt": attempt, "error": reason})

    # -- saving pages ------------------------------------------------------
    def _saved(self) -> None:
        """The page was posted: everything processed so far is durable."""
        self.unsaved.clear()
        self._originals.clear()
        self.run.checkpoint_index = self.processed
        self.db.commit()

    def _save_page(self, label: str, action: Callable[[], Any]) -> None:
        """Post the page (Save & Next or Save & Preview) with retries.

        When the portal rejects the page and its message names records typed
        on it, those records fail, their fields get their previous value back
        and the page is posted once more. Any other rejection ends the run.
        """
        try:
            self._navigate(label, action)
        except PortalValidationError as exc:
            named = [entry for entry in self.unsaved
                     if re.search(rf"(?<![A-Za-z0-9]){re.escape(entry[1])}(?![A-Za-z0-9])",
                                  exc.message)]
            if not named:
                raise
            for row, enrollment, value in named:
                self._fail_rejected(row, enrollment, value, exc.message)
            self._redo_unsaved("the portal rejected other values on the page", 2)
            self._navigate(label, action)
        self._saved()

    def _fail_rejected(self, row: BatchRow, enrollment: str, value: str, message: str) -> None:
        """A typed value the portal refused when the page was posted."""
        self.unsaved = [entry for entry in self.unsaved if entry[0].id != row.id]
        self._restore_field(enrollment, self._originals.pop(row.id, ""))
        self.filled_ids.discard(row.id)
        self.failed_ids.add(row.id)
        row.portal_confirmed = False
        row.portal_message = f"The portal rejected {value}: {message}"
        row.final_status = RowStatus.FAILED
        self.run.success_count = max(0, self.run.success_count - 1)
        self.run.failure_count += 1
        self.logger.log("row.fail", "FAILED", f"{enrollment}: the portal rejected {value}: "
                        f"{message}", row_id=row.id,
                        meta={"stage": "validation", "error": message})

    def _restore_field(self, enrollment: str, original: Optional[str]) -> None:
        """Put a field back to the value the portal showed before it was typed into."""
        original = (original or "").strip()
        try:
            self.driver.fill_marks(enrollment, original)
            shown = (self.driver.read_marks(enrollment) or "").strip()
        except Exception as exc:  # noqa: BLE001
            self._page_dirty = True
            raise FieldRestoreError(
                f"{enrollment}: the field could not be put back to "
                f"'{original or '(blank)'}' after a failed entry ({exc}). The run stopped "
                "before saving the page so the wrong value is not kept.") from exc
        if shown != original and not (original and same_mark(shown, original)):
            self._page_dirty = True
            raise FieldRestoreError(
                f"{enrollment}: the field shows '{shown}' and could not be put back to "
                f"'{original or '(blank)'}' after a failed entry. The run stopped before "
                "saving the page so the wrong value is not kept.")

    def _save_progress(self, reason: str) -> None:
        """Best effort: post the current page once so its typed values are kept.

        Used when a run stops early (cancel, circuit breaker). Only posts when
        every unsaved value is still in its field; otherwise the checkpoint
        stays before them and a resume enters them again.
        """
        if not self.unsaved or self._page_dirty or self.driver is None:
            return
        driver = self.driver
        count = len(self.unsaved)
        page = driver.page_number
        started = time.monotonic()
        try:
            for _row, enrollment, value in self.unsaved:
                if not same_mark(driver.read_marks(enrollment), value):
                    raise PortalError(f"{enrollment} no longer shows {value}")
            if driver.has_next_page():
                driver.save_and_next()
            else:
                driver.submit_for_preview()
        except Exception as exc:  # noqa: BLE001 - stopping anyway
            self.logger.log("portal.page", "WARNING",
                            f"Could not save the {count} value(s) typed on page {page} before "
                            f"stopping ({reason}): {exc} A resume enters them again.",
                            meta={"page": page, "saved": 0, "reason": reason})
            return
        self._saved()
        self.logger.log("portal.page", "INFO",
                        f"Saved the {count} value(s) typed on page {page} as portal drafts "
                        f"before stopping ({reason}).",
                        duration_ms=_ms_since(started),
                        meta={"page": page, "saved": count, "reason": reason})

    # -- the run -------------------------------------------------------------
    def drive(self) -> None:
        try:
            self._drive()
        except RunCancelled:
            self._stop_cancelled()

    def _stop_cancelled(self) -> None:
        self._save_progress("the run was cancelled")
        self.outcome = RunStatus.CANCELLED
        self.logger.log("run.cancelled", "WARNING", "Run cancelled by the faculty member.",
                        meta={"checkpoint": self.run.checkpoint_index,
                              "processed": self.processed})

    def _drive(self) -> None:
        run, settings = self.run, self.settings
        self.driver = PortalDriver(
            self.base_url, headless=settings.headless,
            slow_mo=0 if settings.headless else 120, spec=self.spec,
            action_timeout_ms=settings.action_timeout_ms,
            type_delay_ms=settings.type_delay_ms,
            trace_path=self.directory / TRACE_FILENAME if settings.trace else None,
            video_dir=self.directory if settings.video else None,
            on_heal=self._on_heal, ai_healer=self._ai_healer(),
        )
        driver = self.driver

        started = time.monotonic()
        driver.start()
        self.logger.log("browser.launch", "SUCCESS",
                        f"Chromium launched in {'headless' if settings.headless else 'headed'} "
                        f"mode{' with tracing' if settings.trace else ''}.",
                        duration_ms=_ms_since(started))

        started = time.monotonic()
        self._navigate("sign in", lambda: driver.login(settings.username, settings.password),
                       recover=False)
        shot = driver.screenshot(self.directory / "001-login.png")
        self.logger.log("portal.login", "SUCCESS",
                        f"Signed in to the examination portal as '{settings.username}'.",
                        screenshot=shot, duration_ms=_ms_since(started))

        portal_code = self.portal_code
        started = time.monotonic()
        self._navigate("open the marks sheet", lambda: driver.open_entry_page(portal_code))
        shot = driver.screenshot(self.directory / "002-entry-page.png")
        self.logger.log("portal.open_entry", "SUCCESS",
                        f"Opened the marks entry sheet for {portal_code}.",
                        screenshot=shot, duration_ms=_ms_since(started))

        outcome = self._walk_pages()
        if outcome == _CANCELLED:
            raise RunCancelled()
        if outcome == _CIRCUIT_OPEN:
            self._save_progress("the circuit breaker opened")
            remaining = len(self.order) - self.processed
            self.outcome = RunStatus.FAILED
            run.error_message = (
                f"Stopped after {self.breaker.consecutive_failures} consecutive record "
                f"failures (circuit breaker). The remaining {remaining} record(s) were not "
                "touched; fix the cause and resume the run.")
            self.logger.log("run.circuit_open", "FAILED", run.error_message,
                            meta={"consecutive_failures": self.breaker.consecutive_failures,
                                  "threshold": self.breaker.threshold,
                                  "remaining": remaining})
            return
        if self.rows and run.skipped_count == len(self.rows):
            raise PortalError(
                f"None of the {len(self.rows)} record(s) is listed on the portal sheet "
                f"{portal_code}. Check the sheet code and the profile's entry_row locator.")

        self._check_cancel()
        started = time.monotonic()
        self._save_page("open the confirmation page", driver.submit_for_preview)
        shot = driver.screenshot(self.directory / "900-confirmation.png")
        check = self._check_confirmation()
        stop_reason = self._stop_reason(check)
        self.logger.log("portal.preview", "FAILED" if not check.ok else
                        ("WARNING" if stop_reason else "SUCCESS"),
                        self._preview_message(check, stop_reason),
                        screenshot=shot, duration_ms=_ms_since(started),
                        meta=check.meta(self.batch.id))

        if not check.ok:
            self.outcome = RunStatus.FAILED
            run.error_message = (
                ("Final Submit was not clicked: " if not self.dry_run else "")
                + "the portal's confirmation page does not match the approved marks: "
                + "; ".join(check.problems[:10]) + ".")
            return
        if self.dry_run:
            self.logger.log(
                "run.dry_stop", "SUCCESS",
                "Dry run complete. Final Submit was deliberately not clicked, so nothing "
                "was committed; the values are kept on the portal as drafts only.",
            )
            self.outcome = (RunStatus.COMPLETED
                            if run.failure_count == 0 and run.skipped_count == 0
                            else RunStatus.PARTIAL)
            return
        if stop_reason:
            self.outcome = RunStatus.PARTIAL
            run.error_message = stop_reason
            return

        self._check_cancel()
        self._final_submit(check)

    def _stop_reason(self, check: ConfirmationCheck) -> str:
        """Why a live run must not click Final Submit although the page is right."""
        if self.dry_run or not check.ok or not self.run.failure_count:
            return ""
        return (f"Final Submit was not clicked because {self.run.failure_count} record(s) "
                "failed. Fix them and retry the failed records; the other values are saved "
                "on the portal as drafts.")

    def _preview_message(self, check: ConfirmationCheck, stop_reason: str) -> str:
        if not check.ok:
            return ("The confirmation page does not match the approved marks, so Final "
                    "Submit is not allowed: " + "; ".join(check.problems[:10]) + ".")
        own = sum(1 for row, _ in check.commit if row.batch_id == self.batch.id)
        others = len(check.commit) - own
        text = (f"Portal confirmation page reached. It lists {check.total} record(s), all "
                f"with approved marks ({own} of this batch"
                + (f", {others} of other approved batches for this sheet" if others else "")
                + (f", {len(check.on_record)} unchanged from the portal's own records"
                   if check.on_record else "")
                + ").")
        return text + (f" {stop_reason}" if stop_reason else "")

    def _sheet_batches(self) -> List[UploadBatch]:
        """Other batches for the same portal sheet whose marks may be listed."""
        return (self.db.query(UploadBatch)
                .join(Exam, UploadBatch.exam_id == Exam.id)
                .join(Course, Exam.course_id == Course.id)
                .filter(UploadBatch.id != self.batch.id,
                        UploadBatch.status.in_(CONFIRMABLE_BATCH_STATES),
                        sheet_code_expr() == self.portal_code)
                .all())

    def _sheet_roster(self) -> List[str]:
        """Enrollment numbers of the students registered for the batch's course."""
        exam = self.batch.exam
        if exam is None:
            return []
        return [number for (number,) in
                self.db.query(Student.enrollment_no)
                .join(Enrollment, Enrollment.student_id == Student.id)
                .filter(Enrollment.course_id == exam.course_id).all()]

    def _check_confirmation(self) -> ConfirmationCheck:
        """Compare the confirmation page with the marks that may be committed.

        The page lists every draft of the sheet, not just this run's. Each
        record typed in this run must be listed with its value. Any other
        listed record must carry the approved value of this batch or of
        another approved batch for the same sheet, or the value the portal
        already has on record (saving a page re-saves the recorded marks
        shown in it; committing them again changes nothing). Anything else
        (unapproved drafts, a different value, records nobody knows) is a
        problem and Final Submit must not be clicked.
        """
        driver, absent = self.driver, self.absent_value
        check = ConfirmationCheck()
        own: Dict[str, Tuple[BatchRow, str]] = {
            _enrollment(r): (r, marks_text(r, absent)) for r in submittable_rows(self.batch)}
        required: Dict[str, Tuple[BatchRow, str]] = {}
        for row in self.rows:
            if row.id in self.filled_ids:
                required[_enrollment(row)] = (row, marks_text(row, absent))
        own.update(required)
        failed = {_enrollment(r) for r in self.rows if r.id in self.failed_ids}
        approved: Dict[str, List[Tuple[BatchRow, str]]] = {}
        for batch in self._sheet_batches():
            for row in submittable_rows(batch):
                approved.setdefault(_enrollment(row), []).append(
                    (row, marks_text(row, absent)))

        check.total = driver.confirmation_count()
        unexplained: Dict[str, str] = {}
        candidates = set(own) | set(approved) | failed | set(self._sheet_roster())
        for enrollment in sorted(candidates):
            shown = driver.read_confirmed(enrollment)
            if shown is None:
                if enrollment in required:
                    check.problems.append(
                        f"{enrollment} is missing (entered {required[enrollment][1]})")
                continue
            check.listed[enrollment] = shown
            if enrollment in failed:
                continue  # failed in this run: a live run stops before submitting
            if enrollment in own:
                row, value = own[enrollment]
                if same_mark(shown, value):
                    check.commit.append((row, value))
                else:
                    check.problems.append(f"{enrollment} shows '{shown}' instead of '{value}'")
                continue
            matches = [(row, value) for row, value in approved.get(enrollment, [])
                       if same_mark(shown, value)]
            if matches:
                check.commit.extend(matches)
            else:
                unexplained[enrollment] = shown
        if unexplained:
            # Read in a second tab: the confirmation page must stay open.
            try:
                recorded = driver.read_records_aside(self.portal_code, sorted(unexplained))
            except Exception:  # noqa: BLE001 - unreadable records explain nothing
                recorded = {}
            for enrollment, shown in sorted(unexplained.items()):
                on_record = recorded.get(enrollment)
                if on_record is not None and shown and same_mark(shown, on_record):
                    check.on_record.append(enrollment)
                else:
                    check.problems.append(
                        f"{enrollment} shows '{shown}', which no approved batch for this "
                        "sheet holds" + (f" (on record: '{on_record}')" if on_record else ""))
        check.unknown = max(0, check.total - len(check.listed))
        if check.unknown:
            check.problems.append(
                f"{check.unknown} listed record(s) belong to no approved batch for this sheet "
                "(drafts saved outside this system or by a rejected batch; clear them on the "
                "portal)")
        if check.total == 0:
            check.problems.append("the confirmation page lists no records, or the profile's "
                                  "confirm_rows locator matched nothing")
        return check

    def _final_submit(self, check: ConfirmationCheck) -> None:
        """Click Final Submit (once) and record what the portal committed."""
        run, driver = self.run, self.driver
        own_rows = [row for row, _ in check.commit if row.batch_id == self.batch.id]
        other_rows = [row for row, _ in check.commit if row.batch_id != self.batch.id]
        # The marker is committed before the click: whatever happens next,
        # this run is never mistaken for one that submitted nothing.
        self.logger.log("portal.submit", "INFO",
                        f"Clicking Final Submit for the {check.total} record(s) on the "
                        "confirmation page.",
                        meta={"stage": CLICK_STAGE, "row_ids": [r.id for r in own_rows],
                              "other_row_ids": [r.id for r in other_rows]})
        self.clicked = True
        started = time.monotonic()
        try:
            reference = driver.final_submit()
        except Exception as exc:  # noqa: BLE001 - the outcome is unknown, not a failure
            self._outcome_unknown(own_rows, exc)
            return

        shot = ""
        try:
            shot = driver.screenshot(self.directory / "901-success.png")
        except Exception:  # noqa: BLE001 - evidence is best effort after a submit
            pass
        run.portal_reference = reference
        note = f" (ref {reference})" if reference else ""
        listed = set(check.listed)
        for row, _value in check.commit:
            row.final_status = RowStatus.SUBMITTED
            row.portal_confirmed = True
            row.portal_message = (f"Submitted to portal{note}." if row.batch_id == self.batch.id
                                  else f"Submitted to portal{note} with run #{run.id} of "
                                       f"batch #{self.batch.id}.")
        for row in self.rows:
            if row.id in self.verified_ids and _enrollment(row) not in listed \
                    and row.final_status != RowStatus.SUBMITTED:
                # Read on the entry page with the right value but not a draft:
                # the portal already holds it on record.
                row.final_status = RowStatus.SUBMITTED
                row.portal_confirmed = True
                row.portal_message = "Already recorded on the portal."
        self.touched_batch_ids = {row.batch_id for row in other_rows}
        others = len(other_rows)
        self.logger.log(
            "portal.submit", "SUCCESS",
            f"Marks submitted. Portal reference {reference or 'n/a'}."
            + (f" The sheet also committed {others} approved record(s) of other batches "
               "that were saved on it as drafts." if others else ""),
            screenshot=shot, duration_ms=_ms_since(started),
            meta={"stage": "done", "reference": reference, "submitted": len(own_rows),
                  "other_batches": sorted(self.touched_batch_ids)})
        self._submit_recorded = True
        self.outcome = (RunStatus.COMPLETED
                        if run.failure_count == 0 and run.skipped_count == 0
                        else RunStatus.PARTIAL)

        if self.settings.reconcile:
            expected = [row for row in self.rows if row.final_status == RowStatus.SUBMITTED]
            result = self._reconcile_after_submit(expected)
            if result and (result["mismatched"] or result["missing"]):
                self.outcome = RunStatus.PARTIAL

    def _outcome_unknown(self, rows: List[BatchRow], exc: BaseException) -> None:
        """Final Submit was clicked but the portal did not confirm it."""
        run = self.run
        message = (f"Final Submit was clicked but the portal did not confirm it ({exc}). "
                   "Whether the marks were committed is read back from the portal records.")
        for row in rows:
            row.final_status = RowStatus.SUBMITTED
            row.portal_confirmed = False
            row.portal_message = ("Final Submit was clicked but its outcome is unknown; "
                                  "reconcile the run to confirm this record.")
        run.error_message = message
        self.logger.log("portal.submit", "FAILED", message,
                        meta={"stage": "unknown", "error": str(exc), "rows": len(rows)})
        self._submit_recorded = True
        self.outcome = RunStatus.PARTIAL
        # Settle it now, whatever the automation_reconcile setting says.
        result = self._reconcile_after_submit(rows)
        if result is not None and not result["mismatched"] and not result["missing"] \
                and result["checked"] == len(rows) and rows \
                and run.failure_count == 0 and run.skipped_count == 0:
            self.outcome = RunStatus.COMPLETED
            run.error_message = ""

    def _reconcile_after_submit(self, rows: List[BatchRow]) -> Optional[Dict[str, Any]]:
        expected = [(row, _enrollment(row), marks_text(row, self.absent_value))
                    for row in rows]
        if not expected:
            return None
        portal_code = self.portal_code
        try:
            return _reconcile(
                self.db, self.run, self.driver, self.logger, expected, portal_code,
                lambda: self._navigate("open the recorded marks",
                                       lambda: self.driver.open_records(portal_code),
                                       cancellable=False),
                actor=self.run.user)
        except Exception as exc:  # noqa: BLE001 - see below
            # The submission itself is recorded; a failed read-back is reported,
            # not turned into a failed run. reconcile_run() can try again later.
            self.db.rollback()
            self.logger.log("run.reconcile", "WARNING",
                            f"Could not read the portal records back: {exc}")
            return None

    def _walk_pages(self) -> str:
        """Enter every scope row on the pages that list it. Returns the outcome."""
        driver = self.driver
        remaining: List[BatchRow] = list(self.rows)
        pages = 0
        save_ms = 0  # time spent saving the previous page and loading this one
        page_limited = False
        while True:
            if self._cancel_requested():
                return _CANCELLED
            page_no, total = driver.page_info()
            pages += 1
            self.run.page_count = pages
            shot = ""
            if pages > 1:
                shot = driver.screenshot(self.directory / f"page-{page_no:02d}.png",
                                         full_page=False)
            note, self._page_note = self._page_note, ""
            self.logger.log("portal.page", "INFO",
                            f"On page {page_no}" + (f" of {total}" if total else "")
                            + " of the sheet." + (f" {note}" if note else ""),
                            screenshot=shot, duration_ms=save_ms,
                            meta={"page": page_no, "of": total,
                                  **({"resumed_after_error": True} if note else {})})

            present = [row for row in remaining if driver.has_row(_enrollment(row))]
            self._schedule(present)
            for row in present:
                if self._cancel_requested():
                    return _CANCELLED
                self._process_row(row)
                remaining.remove(row)
                if self.breaker.is_open:
                    return _CIRCUIT_OPEN

            if not remaining or not driver.has_next_page():
                break
            if pages >= self.max_pages:
                page_limited = True
                self.logger.log("portal.page", "WARNING",
                                f"Stopped walking the sheet at the profile's limit of "
                                f"{self.max_pages} page(s) (flow.max_pages); "
                                f"{len(remaining)} record(s) were not reached.",
                                meta={"page": page_no, "of": total, "limit": self.max_pages})
                break
            started = time.monotonic()
            self._save_page("save the page and open the next one", driver.save_and_next)
            save_ms = _ms_since(started)

        for row in remaining:
            if self._cancel_requested():
                return _CANCELLED
            if page_limited:
                self._fail_unreached(row)
            else:
                self._skip_row(row)
        return _DONE

    def _schedule(self, present: List[BatchRow]) -> None:
        """Move the rows found on this page right after the processed prefix.

        run.scope_row_ids is kept in processing order so checkpoint_index always
        marks a prefix of finished work and a resume takes exactly the rest.
        """
        ids = [r.id for r in present]
        found = set(ids)
        tail = [i for i in self.order[self.processed:] if i not in found]
        order = self.order[:self.processed] + ids + tail
        if order != self.order:
            self.order = order
            self.run.scope_row_ids = json.dumps(order)
            self.db.commit()

    def _advance(self, row: BatchRow) -> None:
        """One more row processed. The checkpoint moves only while nothing typed
        on this page is waiting for a save (see _saved)."""
        self.processed += 1
        self.run.processed_rows = self.processed
        if not self.unsaved:
            self.run.checkpoint_index = self.processed
        self.run.last_row_id = row.id
        self.db.commit()

    def _skip_row(self, row: BatchRow) -> None:
        enrollment = _enrollment(row)
        row.portal_message = "Not present on the portal sheet."
        row.portal_confirmed = False
        self.run.skipped_count += 1
        self.skipped_ids.add(row.id)
        self.logger.log("row.skip", "WARNING",
                        f"{enrollment} is not listed on the portal sheet. Skipped.",
                        row_id=row.id)
        self._advance(row)

    def _fail_unreached(self, row: BatchRow) -> None:
        enrollment = _enrollment(row)
        message = (f"Not reached: the sheet was walked only up to the profile's limit of "
                   f"{self.max_pages} page(s) (flow.max_pages).")
        row.portal_message = message
        row.portal_confirmed = False
        row.final_status = RowStatus.FAILED
        self.run.failure_count += 1
        self.failed_ids.add(row.id)
        self.logger.log("row.fail", "FAILED", f"{enrollment}: {message}", row_id=row.id,
                        meta={"stage": "page_limit", "limit": self.max_pages})
        self._advance(row)

    def _process_row(self, row: BatchRow) -> None:
        driver, run = self.driver, self.run
        enrollment = _enrollment(row)
        value = marks_text(row, self.absent_value)
        started = time.monotonic()
        state: Dict[str, Any] = {"attempt": 1, "typed": False}

        def enter() -> str:
            shown = driver.read_marks(enrollment)
            state.setdefault("original", shown)
            if same_mark(shown, value) and not state["typed"]:
                return "already"
            state["typed"] = True
            driver.fill_marks(enrollment, value)
            shown = driver.read_marks(enrollment)
            if not same_mark(shown, value):
                raise VerificationMismatch(f"Portal shows '{shown}' after typing '{value}'.")
            return "filled"

        def on_retry(next_attempt: int, exc: BaseException, _delay_ms: int) -> None:
            if self._cancel_requested():
                raise RunCancelled()
            state["attempt"] = next_attempt
            run.retry_count += 1
            self.logger.log("row.retry", "WARNING",
                            f"{enrollment}: {exc} Trying again "
                            f"(attempt {next_attempt} of {self.policy.attempts}).",
                            row_id=row.id, attempt=next_attempt,
                            meta={"attempt": next_attempt, "error": str(exc)})

        try:
            outcome = self.policy.call(enter, retry_on=self._row_retryable, on_retry=on_retry)
        except RunCancelled:
            if state["typed"]:
                try:
                    self._restore_field(enrollment, state.get("original"))
                except FieldRestoreError:
                    pass  # _page_dirty is set: the page will not be saved
            raise
        except (PortalError,) + self._row_retryable as exc:
            if state["typed"]:
                # Never leave a wrong or partial value behind to be saved.
                self._restore_field(enrollment, state.get("original"))
            duration = _ms_since(started)
            row.portal_confirmed = False
            row.portal_message = str(exc)
            row.final_status = RowStatus.FAILED
            run.failure_count += 1
            self.failed_ids.add(row.id)
            self.breaker.record_failure()
            self.row_durations.append(duration)
            self.logger.log("row.fail", "FAILED", f"{enrollment}: {exc}", row_id=row.id,
                            duration_ms=duration, attempt=state["attempt"])
            self._advance(row)
            return

        self.breaker.record_success()
        run.success_count += 1
        if row.final_status == RowStatus.FAILED:
            # Failed in an earlier run, entered correctly now.
            row.final_status = RowStatus.ABSENT if row.is_absent else RowStatus.READY
        if outcome == "already":
            # Already correct on the portal - this is what makes a resume
            # continue rather than redo. Idempotent and verified, not assumed.
            self.verified_ids.add(row.id)
            row.portal_message = f"Already {value} on the portal. Left untouched."
            run.already_done_count += 1
            duration = _ms_since(started)
            self.row_durations.append(duration)
            self.logger.log("row.already_done", "SUCCESS",
                            f"{enrollment} already reads {value} on the portal. Skipped.",
                            row_id=row.id, duration_ms=duration, attempt=state["attempt"])
        else:
            self.filled_ids.add(row.id)
            self.unsaved.append((row, enrollment, value))
            self._originals[row.id] = state.get("original") or ""
            # Latency covers typing and verification, not the evidence screenshot.
            duration = _ms_since(started)
            self.row_durations.append(duration)
            shot = driver.screenshot(
                self.directory / f"{self.processed + 3:03d}-{enrollment}.png", full_page=False)
            row.portal_message = (f"Filled {value} (not submitted - dry run)." if self.dry_run
                                  else f"Filled {value}.")
            name = row.student.name if row.student else ""
            self.logger.log("row.fill", "SUCCESS", f"{enrollment} ({name}) set to {value}.",
                            row_id=row.id, screenshot=shot, duration_ms=duration,
                            attempt=state["attempt"])
        self._advance(row)

    # -- teardown ------------------------------------------------------------
    def _settle_batches(self) -> None:
        """Set the batch state from what this run did (and the batch's rows)."""
        run, batch, db = self.run, self.batch, self.db
        if self.dry_run:
            covered = {r.id for r in submittable_rows(batch)} <= set(self.order)
            if run.status == RunStatus.COMPLETED and covered \
                    and batch.status == BatchStatus.APPROVED:
                batch.status = BatchStatus.DRY_RUN_PASSED
            return
        if self.clicked:
            for target in [batch] + [db.get(UploadBatch, i) for i in
                                     sorted(self.touched_batch_ids)]:
                if target is None or target.status in (BatchStatus.REJECTED,):
                    continue
                if target.id != batch.id and _other_active_run(db, target, None):
                    continue
                target.status = settle_batch_status(db, target)
                target.updated_at = datetime.utcnow()
            return
        if batch.status == BatchStatus.SUBMITTING and not _other_active_run(db, batch, run.id):
            batch.status = pre_run_batch_status(db, batch)

    def finish(self) -> None:
        """Close the browser, store telemetry and artifacts, audit, publish the status.

        The terminal status, the batch state, the audit entry and the
        run.finish event are committed together, so anyone polling the run
        sees all of them at once.
        """
        run, batch, db = self.run, self.batch, self.db
        if self.driver is not None:
            self.driver.stop()
            if self.driver.trace_saved:
                run.trace_file = self.driver.trace_saved.name
            if self.driver.video_saved:
                run.video_file = self.driver.video_saved.name
        if self.row_durations:
            run.avg_row_ms = int(sum(self.row_durations) / len(self.row_durations))
            run.p95_row_ms = _percentile(self.row_durations, 95)
        db.commit()
        try:
            profiles.record_heals(
                db, run.profile_id, self.heals,
                ai_suggestions={key: list(used.values()) for key, used in self.ai_used.items()})
        except Exception:  # noqa: BLE001 - statistics must not change the outcome
            db.rollback()

        batch_before = batch.status
        run.status = self.outcome or RunStatus.FAILED
        run.duration_ms = _ms_since(self.started)
        run.finished_at = datetime.utcnow()
        self._settle_batches()
        batch.updated_at = datetime.utcnow()
        audit_service.record(
            db, run.user, AuditAction.RUN_FINISHED, "automation_run", run.id,
            summary=(
                f"{'Dry run' if self.dry_run else 'Live run'} #{run.id} for batch "
                f"#{batch.id} finished with status {run.status} "
                f"({run.success_count} ok, {run.failure_count} failed, "
                f"{run.skipped_count} skipped)."
            ),
            before={"batch_status": batch_before},
            after={
                "status": run.status, "success": run.success_count,
                "failed": run.failure_count, "skipped": run.skipped_count,
                "batch_status": batch.status, "reference": run.portal_reference,
                "retries": run.retry_count, "heals": run.heal_count,
                "relogins": run.relogin_count, "pages": run.page_count,
                "duration_ms": run.duration_ms,
                "final_submit_clicked": self.clicked,
            },
        )
        # A summary event: the run's duration lives on the run row, not here,
        # so the step timeline is not stretched by one whole-run bar.
        self.logger.log("run.finish", "INFO", f"Run finished with status {run.status}.",
                        meta={"retries": run.retry_count, "heals": run.heal_count,
                              "relogins": run.relogin_count, "pages": run.page_count,
                              "avg_row_ms": run.avg_row_ms, "p95_row_ms": run.p95_row_ms,
                              "run_duration_ms": run.duration_ms,
                              "batch_status": batch.status})
        try:
            keep = self.settings.keep_runs if self.settings else DEFAULT_KEEP_RUNS
            prune_artifacts(db, keep)
        except Exception:  # noqa: BLE001 - housekeeping never changes the outcome
            db.rollback()

    def fail(self, exc: BaseException) -> None:
        self.db.rollback()
        self.outcome = RunStatus.FAILED
        if self.clicked and not self._submit_recorded:
            # Final Submit was clicked: this is never a plain "failed" run.
            try:
                rows = [r for r in self.rows if r.id in self.filled_ids | self.verified_ids]
                self._outcome_unknown(rows, exc)
                return
            except Exception:  # noqa: BLE001 - fall through to a plain error
                self.db.rollback()
                self.outcome = RunStatus.PARTIAL
        if isinstance(exc, PortalError):
            self.run.error_message = str(exc)
            self.logger.log("run.error", "FAILED", str(exc))
        else:
            self.run.error_message = f"{exc.__class__.__name__}: {exc}"
            self.logger.log("run.error", "FAILED",
                            f"{self.run.error_message}\n{traceback.format_exc(limit=3)}")


def execute_run(run_id: int) -> None:
    """Worker entry point: perform one engine run. Owns its database session."""
    db = session_scope()
    try:
        run = db.get(AutomationRun, run_id)
        if run is None or run.mode == RunMode.EXTENSION \
                or run.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
            # Extension runs are performed by the browser extension, never by a
            # Playwright worker; finished or interrupted runs are not restarted.
            return
        execution = RunExecution(db, run)
        with Heartbeat(run_id):
            try:
                execution.prepare()
                execution.drive()
            except Exception as exc:  # noqa: BLE001 - surfaced to the UI, never swallowed
                execution.fail(exc)
            finally:
                execution.finish()
    finally:
        db.close()


def _reconcile_flagged_ids(db: Session, run_id: int) -> Set[int]:
    """Rows an earlier read-back of this run flagged (row.fail, stage reconcile)."""
    return {row_id for (row_id,) in db.query(AutomationEvent.batch_row_id)
            .filter(AutomationEvent.run_id == run_id,
                    AutomationEvent.action == "row.fail",
                    AutomationEvent.batch_row_id.isnot(None),
                    AutomationEvent.meta.like('%"stage": "reconcile"%')).all()}


def reconcile_run(run_id: int, user_id: Optional[int] = None) -> Dict[str, Any]:
    """Re-read the portal's recorded marks for a finished live run.

    Opens its own browser and session, compares the records page with the
    run's submitted rows (and rows an earlier read-back flagged), stores
    run.reconciliation and returns it. Mismatches flag rows FAILED and turn a
    COMPLETED run PARTIAL; the batch state is derived again from its rows.
    Raises PortalError when the run cannot be reconciled or the portal fails.
    """
    db = session_scope()
    driver: Optional[PortalDriver] = None
    try:
        run = db.get(AutomationRun, run_id)
        if run is None:
            raise PortalError(f"Run #{run_id} does not exist.")
        if run.mode != RunMode.LIVE:
            raise PortalError(f"Run #{run.id} was not a live engine run, so nothing was "
                              "submitted that could be reconciled.")
        if run.status in RunStatus.ACTIVE:
            raise PortalError(f"Run #{run.id} is still in progress.")
        scope = set(json.loads(run.scope_row_ids or "[]"))
        flagged = _reconcile_flagged_ids(db, run.id)
        rows = [r for r in run.batch.rows
                if r.id in scope and (r.final_status == RowStatus.SUBMITTED
                                      or (r.final_status == RowStatus.FAILED
                                          and r.id in flagged))]
        if not rows:
            raise PortalError(f"Run #{run.id} has no submitted records to reconcile.")

        values = settings_store.get_all(db)
        settings = EngineSettings.from_values(values)
        profile = (db.get(PortalProfile, run.profile_id) if run.profile_id else None) \
            or profiles.get_active(db)
        spec = profiles.effective_spec(db, profile)
        absent_value = str(spec["flow"].get("absent_value") or "AB")
        heals: Dict[str, Dict[str, int]] = {}

        def on_heal(key: str, candidate: str, _index: int, _source: str) -> None:
            heals.setdefault(key, {}).setdefault(candidate, 0)
            heals[key][candidate] += 1

        policy = RetryPolicy(settings.retry_attempts, settings.backoff_ms)
        driver = PortalDriver(profiles.portal_base_url(profile, values), headless=True,
                              spec=spec, action_timeout_ms=settings.action_timeout_ms,
                              on_heal=on_heal)
        driver.start()
        policy.call(lambda: driver.login(settings.username, settings.password))
        portal_code = sheet_code(run.batch)
        expected = [(row, _enrollment(row), marks_text(row, absent_value)) for row in rows]
        actor = db.get(User, user_id) if user_id else None
        result = _reconcile(db, run, driver, RunLogger(db, run), expected, portal_code,
                            lambda: policy.call(lambda: driver.open_records(portal_code)),
                            actor=actor)
        if result is None:
            raise PortalError("The portal profile has no records page to reconcile against.")
        if (result["mismatched"] or result["missing"]) and run.status == RunStatus.COMPLETED:
            run.status = RunStatus.PARTIAL
        batch = run.batch
        if batch.status in (BatchStatus.COMPLETED, BatchStatus.PARTIALLY_FAILED) \
                and not _other_active_run(db, batch, None):
            batch.status = settle_batch_status(db, batch)
            batch.updated_at = datetime.utcnow()
        db.commit()
        profiles.record_heals(db, profile.id, heals)
        return result
    finally:
        if driver is not None:
            driver.stop()
        db.close()


# -- backward compatibility ---------------------------------------------------
def start_run_thread(run_id: int) -> None:
    """Hand a QUEUED run to the worker pool (kept for existing callers)."""
    from . import queue
    queue.start_workers()
    queue.notify()


def is_running(run_id: int) -> bool:
    """Whether a worker of this process is executing the run."""
    from . import queue
    return queue.is_running(run_id)
