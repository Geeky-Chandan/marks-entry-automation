"""Endpoints used by the Chrome extension.

The extension is a second delivery path for the same governed pipeline. It does
not bypass anything: a batch must already be APPROVED before its marks can be
handed out, and every fill the extension performs is written to the same
automation_runs / automation_events / audit_logs tables as the server-side
Playwright engine. It drives the portal with the same portal profile
(docs/PORTAL_PROFILE_SPEC.md), and its recorder can propose new profiles.

A run can be closed from the web app while the extension is still filling.
Every later report on it is then refused with 409 and error_code RUN_CLOSED
(plus run_status), so the extension can tell "this run is over" apart from a
bad request and stop instead of dropping its reports silently.
"""
import json
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..automation import profiles
from ..automation.runner import marks_text
from ..constants import (
    AuditAction, BatchStatus, RowStatus, RunMode, RunStatus,
)
from ..database import get_db
from ..deps import get_current_user
from ..errors import envelope
from ..models import AutomationEvent, AutomationRun, PortalProfile, UploadBatch, User
from ..schemas import (
    AutomationRunOut, BatchOut, ExtensionEventBatch, ExtensionEventIn, ExtensionPause,
    ExtensionPayload, ExtensionRunCreate, ExtensionRunFinish, ProfileOut, RecordedProfileIn,
)
from ..services import audit as audit_service
from ..services import settings_store
from ..services.serializers import (
    ROW_OUTCOME_ACTIONS, batch_to_dict, row_latency, run_to_dict, submittable_rows,
)
from .automation import SheetBusy, commit_with_retry, insert_run, next_event_sequence
from .profiles import new_profile, summarize

router = APIRouter(prefix="/api/extension", tags=["extension"])

READY_STATES = {
    BatchStatus.APPROVED, BatchStatus.DRY_RUN_PASSED,
    BatchStatus.SUBMITTING, BatchStatus.PARTIALLY_FAILED,
}
EXTENSION_CHANNEL = "extension"

# Row events that do not settle the row: a retry is followed by the real
# outcome, a heal only reports which locator matched.
NON_OUTCOME_ROW_ACTIONS = ("row.retry", "locator.healed")
# Run counters derived from event actions (spec section 4 vocabulary).
RETRY_ACTIONS = ("row.retry", "portal.transient_error")
FINISH_STATUSES = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED,
                   RunStatus.PARTIAL)

# error_code of the 409 sent for any report on a run that is already closed.
RUN_CLOSED = "RUN_CLOSED"

# Recorder uploads a single account may make per hour (each one is stored
# and served to every user).
RECORDER_UPLOADS_PER_HOUR = 20


class RunClosed(Exception):
    """A report arrived for a run that is no longer active."""

    def __init__(self, run: AutomationRun):
        super().__init__(run.id)
        self.run_id, self.status = run.id, run.status

    def response(self) -> JSONResponse:
        return envelope(
            409,
            f"Run #{self.run_id} was closed ({self.status}) and accepts no more updates. "
            "Records it reported before stay recorded; start a new run to continue.",
            RUN_CLOSED, run_id=self.run_id, run_status=self.status,
        )


def _active_profile_out(db: Session) -> Dict:
    """The active profile as the extension should run it.

    Same ProfileOut shape as /api/portal/profiles, but `spec` is the effective
    spec the engine uses (gaps filled from the builtin, legacy
    `portal_selectors` overrides applied), so both channels resolve exactly
    the same locator candidates.
    """
    profile = profiles.get_active(db)
    payload = profiles.profile_to_dict(profile)
    payload["spec"] = profiles.effective_spec(db, profile)
    return payload


def _get_extension_run(db: Session, run_id: int) -> AutomationRun:
    run = db.get(AutomationRun, run_id)
    if run is None:
        raise HTTPException(404, "Run not found.")
    if run.mode != RunMode.EXTENSION:
        raise HTTPException(409, "That run is not a Chrome extension run.")
    return run


# --------------------------------------------------------------- handshake
@router.get("/ping")
def ping(request: Request, user: User = Depends(get_current_user),
         db: Session = Depends(get_db)):
    """Handshake: who is signed in, which portal and which profile are in use."""
    return {
        "success": True,
        "user": {"name": user.name, "role": user.role, "email": user.email},
        "portal_url": settings_store.get_setting(db, "portal_url",
                                                 "http://localhost:9000"),
        "profile": _active_profile_out(db),
        "server_version": request.app.version,
    }


@router.get("/profile", response_model=ProfileOut)
def active_profile(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The active portal profile (see _active_profile_out)."""
    return _active_profile_out(db)


@router.post("/profiles", response_model=ProfileOut, status_code=201)
def upload_recorded_profile(payload: RecordedProfileIn, db: Session = Depends(get_db),
                            user: User = Depends(get_current_user)):
    """Store a profile captured by the recorder.

    Any signed-in user may record a portal, but the profile is created
    inactive: an admin tests and activates it in the web app before any run
    uses it. Size limits apply (see routers/profiles.py), and an account may
    upload at most RECORDER_UPLOADS_PER_HOUR recordings an hour.
    """
    recent = (db.query(func.count(PortalProfile.id))
              .filter(PortalProfile.created_by == user.id,
                      PortalProfile.source == "recorder",
                      PortalProfile.created_at >= datetime.utcnow() - timedelta(hours=1))
              .scalar())
    if recent >= RECORDER_UPLOADS_PER_HOUR:
        raise HTTPException(429, f"You have uploaded {recent} recordings in the last hour. "
                                 "Ask an admin to review them before recording more.")
    profile = new_profile(db, user, name=payload.name, origin=payload.origin,
                          spec=payload.spec, notes=payload.notes, source="recorder")
    audit_service.record(
        db, user, AuditAction.PROFILE_RECORDED, "portal_profile", profile.id,
        summary=(f"{user.name} recorded portal profile '{profile.name}' (#{profile.id}) "
                 f"for {profile.origin or 'an unnamed portal'} with the Chrome extension."),
        after={**summarize(profile),
               "elements": sorted((payload.spec.get("elements") or {}).keys())},
    )
    db.commit()
    db.refresh(profile)
    return profiles.profile_to_dict(profile)


@router.get("/batches", response_model=List[BatchOut])
def approved_batches(db: Session = Depends(get_db),
                     user: User = Depends(get_current_user)):
    """Only approved batches are offered. Nothing unapproved leaves the server."""
    batches = (db.query(UploadBatch)
               .filter(UploadBatch.status.in_(tuple(READY_STATES)))
               .order_by(UploadBatch.updated_at.desc())
               .limit(50).all())
    return [batch_to_dict(b) for b in batches]


# --------------------------------------------------------------------- runs
@router.post("/batches/{batch_id}/run", response_model=ExtensionPayload,
             status_code=201)
def start_extension_run(batch_id: int, payload: ExtensionRunCreate,
                        db: Session = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Open a run and hand back the marks the content script should type.

    409 while the batch has an open run, and 409 with error_code SHEET_BUSY
    (plus blocking_run_id, blocking_batch_id, blocking_channel, sheet) while
    any run of another batch is queued, running or paused on the same portal
    sheet: the extension cannot wait in the engine's queue, and two runs on
    one sheet would overwrite each other's entries.
    """
    batch = db.get(UploadBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "Batch not found.")
    if batch.status not in READY_STATES:
        raise HTTPException(
            409,
            f"Batch #{batch.id} is in state {batch.status}. It must be approved in "
            "the web app before the extension can fill it.",
        )

    active = (db.query(AutomationRun)
              .filter(AutomationRun.batch_id == batch.id,
                      AutomationRun.status.in_(RunStatus.ACTIVE))
              .first())
    if active:
        raise HTTPException(409, f"Run #{active.id} is already in progress.")

    rows = submittable_rows(batch)
    if not rows:
        raise HTTPException(400, "This batch has no records ready to submit.")

    profile = profiles.get_active(db)
    absent_value = str(profiles.effective_spec(db, profile)["flow"].get("absent_value") or "AB")
    try:
        # One run per portal sheet: refused (409 SHEET_BUSY) while any other
        # run is queued, running or paused on this batch's sheet.
        run = insert_run(db, AutomationRun(
            batch_id=batch.id,
            triggered_by=user.id,
            mode=RunMode.EXTENSION,
            status=RunStatus.RUNNING,
            channel=EXTENSION_CHANNEL,
            profile_id=profile.id,
            profile_name=profile.name,
            total_rows=len(rows),
            scope_row_ids=json.dumps([r.id for r in rows]),
        ))
    except SheetBusy as busy:
        return busy.response()

    db.add(AutomationEvent(
        run_id=run.id, sequence=1, action="run.start", status="INFO",
        message=f"Chrome extension run started for batch #{batch.id} "
                f"({len(rows)} record(s)) by {user.name} using profile '{profile.name}'.",
        meta=json.dumps({"profile_id": profile.id, "profile_version": profile.version,
                         "portal_url": payload.portal_url}),
    ))

    audit_service.record(
        db, user, AuditAction.RUN_STARTED, "automation_run", run.id,
        summary=f"{user.name} started a Chrome extension run (#{run.id}) for "
                f"batch #{batch.id} with {len(rows)} record(s).",
        after={"mode": RunMode.EXTENSION, "rows": len(rows),
               "portal_url": payload.portal_url, "profile_id": profile.id},
    )
    db.commit()
    db.refresh(run)

    return {
        "batch_id": batch.id,
        "portal_code": batch.exam.portal_code or batch.exam.course.code,
        "course_code": batch.exam.course.code,
        "exam_type": batch.exam.exam_type,
        "max_marks": batch.exam.max_marks,
        "run_id": run.id,
        "rows": [
            {
                "batch_row_id": row.id,
                "enrollment_no": row.student.enrollment_no if row.student
                                 else row.raw_enrollment,
                "student_name": row.student.name if row.student else row.raw_name,
                "value": marks_text(row, absent_value),
                "is_absent": bool(row.is_absent),
            }
            for row in rows
        ],
    }


@router.post("/runs/{run_id}/events", response_model=AutomationRunOut)
def post_events(run_id: int, payload: Union[ExtensionEventBatch, ExtensionEventIn],
                db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    """Record what the content script did: one event, or `{"events": [...]}`.

    Events carrying a client_event_id already stored for this run are
    skipped, so the extension can replay its offline queue safely. Two
    deliveries racing each other (a replay while the first is still waiting
    for the database) are settled by the unique index on (run_id,
    client_event_id): the loser starts over and finds the events stored. The
    run's counters are then recomputed from the stored events, which keeps
    them consistent however often or in whatever grouping events arrive.
    """
    incoming = payload.events if isinstance(payload, ExtensionEventBatch) else [payload]

    def work() -> AutomationRun:
        run = _get_extension_run(db, run_id)
        if run.status not in RunStatus.ACTIVE:
            raise RunClosed(run)
        scope = set(json.loads(run.scope_row_ids or "[]"))
        strangers = sorted({e.batch_row_id for e in incoming
                            if e.batch_row_id and e.batch_row_id not in scope})
        if strangers:
            raise HTTPException(400, f"Record(s) {', '.join(map(str, strangers))} are not "
                                     f"part of run #{run.id}.")

        keys = {e.client_event_id for e in incoming if e.client_event_id}
        seen = set()
        if keys:
            seen = {key for (key,) in db.query(AutomationEvent.client_event_id)
                    .filter(AutomationEvent.run_id == run.id,
                            AutomationEvent.client_event_id.in_(keys))}
        rows = {r.id: r for r in run.batch.rows}
        sequence = next_event_sequence(db, run.id)
        stored = 0
        for event in incoming:
            if event.client_event_id:
                if event.client_event_id in seen:
                    continue
                seen.add(event.client_event_id)
            meta = json.dumps(event.meta, ensure_ascii=False, default=str) \
                if event.meta is not None else ""
            db.add(AutomationEvent(
                run_id=run.id,
                batch_row_id=event.batch_row_id,
                sequence=sequence,
                action=event.action,
                status=event.status,
                message=event.message,
                duration_ms=event.duration_ms,
                attempt=event.attempt,
                meta=meta,
                client_event_id=event.client_event_id,
            ))
            sequence += 1
            stored += 1
            row = rows.get(event.batch_row_id) if event.batch_row_id else None
            if row is not None and event.action not in NON_OUTCOME_ROW_ACTIONS:
                _apply_row_outcome(row, event)
        if stored:
            db.flush()
            _recount(db, run)
        return run

    try:
        run = commit_with_retry(db, work, lock_run_id=run_id)
    except RunClosed as closed:
        return closed.response()
    db.refresh(run)
    return run_to_dict(run)


def _apply_row_outcome(row, event: ExtensionEventIn) -> None:
    """Reflect a reported outcome on the batch row itself."""
    if event.status == "SUCCESS":
        if row.final_status == RowStatus.FAILED:
            # Filled after an earlier failure: the record is ready again.
            row.final_status = RowStatus.ABSENT if row.is_absent else RowStatus.READY
        row.portal_message = event.message or "Filled by the Chrome extension."
    elif event.status == "FAILED":
        row.final_status = RowStatus.FAILED
        row.portal_message = event.message


def _latest_outcomes(db: Session, run: AutomationRun) -> Dict[int, Tuple[str, str]]:
    """{batch_row_id: (action, status)} of each record's latest outcome event
    in this run, ordered by when that outcome was reported."""
    outcomes: Dict[int, Tuple[str, str]] = {}
    for row_id, action, status in (
            db.query(AutomationEvent.batch_row_id, AutomationEvent.action,
                     AutomationEvent.status)
            .filter(AutomationEvent.run_id == run.id,
                    AutomationEvent.batch_row_id.isnot(None),
                    AutomationEvent.action.notin_(NON_OUTCOME_ROW_ACTIONS))
            .order_by(AutomationEvent.sequence.asc())):
        outcomes.pop(row_id, None)       # re-insert so the newest row ends up last
        outcomes[row_id] = (action, status)
    return outcomes


def _recount(db: Session, run: AutomationRun) -> None:
    """Derive the run's progress and telemetry counters from its events.

    A record counts once, by its latest outcome event; telemetry counters
    count the actions of spec section 4 (retries, heals, relogins, pages).
    """
    outcomes = _latest_outcomes(db, run)
    states = list(outcomes.values())
    run.processed_rows = len(outcomes)
    run.checkpoint_index = len(outcomes)
    run.last_row_id = next(reversed(outcomes)) if outcomes else None
    run.success_count = sum(1 for _, status in states if status == "SUCCESS")
    run.failure_count = sum(1 for _, status in states if status == "FAILED")
    run.skipped_count = sum(1 for _, status in states if status == "WARNING")
    run.already_done_count = sum(1 for action, status in states
                                 if action == "row.already_done" and status == "SUCCESS")

    actions: Dict[str, int] = dict(
        db.query(AutomationEvent.action, func.count(AutomationEvent.id))
        .filter(AutomationEvent.run_id == run.id)
        .group_by(AutomationEvent.action).all())
    run.retry_count = sum(actions.get(a, 0) for a in RETRY_ACTIONS)
    run.heal_count = actions.get("locator.healed", 0)
    run.relogin_count = actions.get("portal.relogin", 0)
    run.page_count = actions.get("portal.page", 0)


@router.post("/runs/{run_id}/pause", response_model=AutomationRunOut)
def pause_run(run_id: int, payload: ExtensionPause, db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    """The extension stopped filling and is waiting for a person (e.g. the
    portal session expired). Pausing a paused run changes nothing."""
    reason = payload.reason.strip() or "Paused from the extension."

    def work() -> AutomationRun:
        run = _get_extension_run(db, run_id)
        if run.status == RunStatus.PAUSED:
            return run
        if run.status not in RunStatus.ACTIVE:
            raise RunClosed(run)
        run.status = RunStatus.PAUSED
        db.add(AutomationEvent(run_id=run.id, sequence=next_event_sequence(db, run.id),
                               action="run.paused", status="WARNING", message=reason,
                               meta=json.dumps({"reason": reason})))
        return run

    try:
        run = commit_with_retry(db, work, lock_run_id=run_id)
    except RunClosed as closed:
        return closed.response()
    db.refresh(run)
    return run_to_dict(run)


@router.post("/runs/{run_id}/resume", response_model=AutomationRunOut)
def resume_run(run_id: int, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    """Filling continues. Resuming a running run changes nothing."""
    def work() -> AutomationRun:
        run = _get_extension_run(db, run_id)
        if run.status == RunStatus.RUNNING:
            return run
        if run.status != RunStatus.PAUSED:
            raise RunClosed(run)
        run.status = RunStatus.RUNNING
        db.add(AutomationEvent(run_id=run.id, sequence=next_event_sequence(db, run.id),
                               action="run.resumed", status="INFO",
                               message=f"Filling resumed by {user.name}."))
        return run

    try:
        run = commit_with_retry(db, work, lock_run_id=run_id)
    except RunClosed as closed:
        return closed.response()
    db.refresh(run)
    return run_to_dict(run)


@router.post("/runs/{run_id}/finish", response_model=AutomationRunOut)
def finish_run(run_id: int, payload: ExtensionRunFinish,
               db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    """Close the run and, on a confirmed submission, mark the records submitted.

    * Only an active run can be finished. Finishing a run that is already in
      the requested state returns it unchanged (a repeated request is
      harmless); any other finished run answers 409 RUN_CLOSED. In particular
      a run cancelled from the web app is never turned into COMPLETED.
    * With a portal reference (COMPLETED or PARTIAL), only records of this
      run's scope whose latest outcome in this run is SUCCESS become
      SUBMITTED. Records the extension never reported as filled are left as
      they are, and the run is recorded PARTIAL (batch PARTIALLY_FAILED) so
      they can be filled again.
    * A REJECTED batch keeps its status.
    """
    status = payload.status.strip().upper()
    if status not in FINISH_STATUSES:
        raise HTTPException(400, f"Unknown run status '{payload.status}'.")
    reference = payload.portal_reference.strip()

    def work() -> AutomationRun:
        run = _get_extension_run(db, run_id)
        if run.status not in RunStatus.ACTIVE:
            if _closed_as_requested(db, run, status):
                return run          # a repeated request (e.g. its reply was lost)
            raise RunClosed(run)
        _recount(db, run)
        final_status, submitted = _settle_submission(db, run, status, reference)

        run.status = final_status
        run.portal_reference = reference
        run.error_message = payload.error_message
        run.finished_at = datetime.utcnow()
        run.duration_ms = max(0, int((run.finished_at - run.started_at).total_seconds() * 1000))
        run.avg_row_ms, run.p95_row_ms = row_latency(
            duration for (duration,) in db.query(AutomationEvent.duration_ms)
            .filter(AutomationEvent.run_id == run.id,
                    AutomationEvent.action.in_(ROW_OUTCOME_ACTIONS)))
        batch = run.batch
        batch.updated_at = datetime.utcnow()

        scope_size = len(json.loads(run.scope_row_ids or "[]"))
        note = ""
        if submitted is not None:
            note = f" {submitted} of {scope_size} record(s) recorded as submitted."
        if final_status != status:
            note += (f" Requested {status}, recorded {final_status}: not every record was "
                     "reported as filled.")
        db.add(AutomationEvent(
            run_id=run.id, sequence=next_event_sequence(db, run.id), action="run.finish",
            status="SUCCESS" if final_status == RunStatus.COMPLETED else "FAILED",
            message=f"Extension run finished with status {final_status}."
                    + (f" Portal reference {reference}." if reference else "") + note,
            duration_ms=run.duration_ms,
            meta=json.dumps({"avg_row_ms": run.avg_row_ms, "p95_row_ms": run.p95_row_ms,
                             "retries": run.retry_count, "heals": run.heal_count,
                             "pages": run.page_count, "requested_status": status,
                             "submitted": submitted}),
        ))
        audit_service.record(
            db, user, AuditAction.RUN_FINISHED, "automation_run", run.id,
            summary=f"Chrome extension run #{run.id} for batch #{batch.id} finished "
                    f"with status {final_status} ({run.success_count} ok, "
                    f"{run.failure_count} failed).{note}",
            after={"status": final_status, "requested_status": status,
                   "reference": reference, "submitted": submitted,
                   "batch_status": batch.status, "duration_ms": run.duration_ms},
        )
        return run

    try:
        run = commit_with_retry(db, work, lock_run_id=run_id)
    except RunClosed as closed:
        return closed.response()
    db.refresh(run)
    return run_to_dict(run)


def _closed_as_requested(db: Session, run: AutomationRun, status: str) -> bool:
    """Whether a finished run was already closed by a finish asking for `status`
    (the recorded status may differ: COMPLETED is recorded PARTIAL when not
    every record was reported as filled)."""
    if run.status == status:
        return True
    last_finish = (db.query(AutomationEvent.meta)
                   .filter(AutomationEvent.run_id == run.id,
                           AutomationEvent.action == "run.finish")
                   .order_by(AutomationEvent.sequence.desc()).first())
    if last_finish is None:
        return False
    try:
        meta = json.loads(last_finish[0] or "{}")
    except ValueError:
        return False
    return isinstance(meta, dict) and meta.get("requested_status") == status


def _settle_submission(db: Session, run: AutomationRun, status: str,
                       reference: str) -> Tuple[str, Optional[int]]:
    """Apply a confirmed portal submission to the batch.

    Returns (status to record, number of records marked SUBMITTED or None
    when nothing was submitted). Only a COMPLETED or PARTIAL finish with a
    portal reference is a submission.
    """
    if status not in (RunStatus.COMPLETED, RunStatus.PARTIAL) or not reference:
        return status, None
    outcomes = _latest_outcomes(db, run)
    scope: List[int] = json.loads(run.scope_row_ids or "[]")
    batch = run.batch
    rows = {r.id: r for r in batch.rows}
    submitted = 0
    for row_id in scope:
        row = rows.get(row_id)
        if row is None or outcomes.get(row_id, ("", ""))[1] != "SUCCESS":
            continue
        row.final_status = RowStatus.SUBMITTED
        row.portal_confirmed = True
        row.portal_message = f"Submitted via Chrome extension (ref {reference})."
        submitted += 1
    complete = bool(scope) and all(
        rows[i].final_status == RowStatus.SUBMITTED for i in scope if i in rows)
    if batch.status != BatchStatus.REJECTED:
        batch.status = BatchStatus.COMPLETED if complete else BatchStatus.PARTIALLY_FAILED
    return (RunStatus.COMPLETED if complete else RunStatus.PARTIAL), submitted
