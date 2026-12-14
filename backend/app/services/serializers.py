"""Model -> API payload conversion used by every router."""
import json
import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..constants import BatchStatus, RowStatus, RunMode, RunStatus
from ..models import AutomationEvent, AutomationRun, BatchRow, Student, UploadBatch, User
from .scan import snippet_source

# Events that close one record of a run (docs/PORTAL_PROFILE_SPEC.md section 4).
# Their duration_ms is the per-row latency behind avg_row_ms / p95_row_ms.
ROW_OUTCOME_ACTIONS = ("row.fill", "row.already_done", "row.fail")

# Roles that may download any run's Playwright trace and video. Everyone else
# may download only the recordings of runs they started themselves.
ARTIFACT_ROLES = frozenset({"admin", "hod"})


def is_clean_dry_run(run: AutomationRun) -> bool:
    """A dry run that unlocks the live run: COMPLETED, clean and full-scope.

    Clean: no record failed or was missing from the portal sheet. Full-scope:
    a fresh run over the whole batch, not a resume or retry-failed follow-up,
    which covered only part of it. The same rule decides create_run's
    "Require dry run" gate, batch_to_dict's dry_run_passed and (in
    runner.pre_run_batch_status) whether a batch is DRY_RUN_PASSED.
    """
    return (run.mode == RunMode.DRY_RUN and run.status == RunStatus.COMPLETED
            and not run.failure_count and not run.skipped_count
            and run.resumed_from_run_id is None)


def has_clean_dry_run(runs: Iterable[AutomationRun]) -> bool:
    return any(is_clean_dry_run(r) for r in runs)


def artifact_access_problem(run: AutomationRun, user: User) -> Optional[str]:
    """Why `user` may not download `run`'s trace or video, or None.

    A trace holds every page of the portal the run saw (marks, names,
    enrollment numbers) plus its network log, so it goes only to exam-cell
    admins, heads of department and the person who started the run.
    """
    if user.role in ARTIFACT_ROLES or (run.triggered_by is not None
                                       and run.triggered_by == user.id):
        return None
    return (f"Only an exam-cell admin, a head of department or the person who started "
            f"run #{run.id} can download its trace and video.")


def _json_list(raw: str) -> List[Dict[str, Any]]:
    try:
        value = json.loads(raw or "[]")
        return value if isinstance(value, list) else []
    except json.JSONDecodeError:
        return []


def _json_dict(raw: str) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


def _json_object_or_none(raw: str) -> Optional[Dict[str, Any]]:
    """A JSON-object text column as a dict; '' (never written) becomes None."""
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def row_to_dict(row: BatchRow) -> Dict[str, Any]:
    student = row.student
    return {
        "id": row.id,
        "row_number": row.row_number,
        "raw_enrollment": row.raw_enrollment,
        "raw_name": row.raw_name,
        "raw_marks": row.raw_marks,
        "parsed_marks": row.parsed_marks,
        "is_absent": row.is_absent,
        "validation_status": row.validation_status,
        "issues": _json_list(row.issues),
        "matched_student_id": row.matched_student_id,
        "matched_enrollment": student.enrollment_no if student else None,
        "matched_name": student.name if student else None,
        "match_method": row.match_method,
        "match_score": row.match_score,
        "name_score": row.name_score,
        "candidates": _json_list(row.candidates),
        "recommendation": _json_dict(row.recommendation) or None,
        "ai_advice": _json_dict(row.recommendation).get("ai_advice"),
        "source_note": row.source_note or "",
        # Paper sheets read by OCR (null / false for spreadsheet uploads).
        "source_page": row.source_page,
        "source_confidence": row.source_confidence,
        "has_snippet": snippet_source(row) is not None,
        "final_status": row.final_status,
        "portal_confirmed": row.portal_confirmed,
        "portal_message": row.portal_message,
    }


def count_rows(batch: UploadBatch) -> Dict[str, int]:
    counts = {
        "total": 0, "ready": 0, "review": 0, "invalid": 0,
        "skipped": 0, "absent": 0, "submitted": 0, "failed": 0,
        "pending": 0, "warnings": 0, "errors": 0, "anomalies": 0,
    }
    for row in batch.rows:
        counts["total"] += 1
        key = row.final_status.lower()
        if key in counts:
            counts[key] += 1
        issues = _json_list(row.issues)
        if any(i.get("severity") == "error" for i in issues):
            counts["errors"] += 1
        elif issues:
            counts["warnings"] += 1
        if any(str(i.get("code", "")).startswith("ANOMALY") for i in issues):
            counts["anomalies"] += 1
    return counts


def batch_to_dict(batch: UploadBatch) -> Dict[str, Any]:
    exam = batch.exam
    course = exam.course if exam else None
    runs: List[AutomationRun] = sorted(batch.runs, key=lambda r: r.id)
    return {
        "id": batch.id,
        "exam_id": batch.exam_id,
        "status": batch.status,
        "original_filename": batch.original_filename,
        "file_hash": batch.file_hash,
        "file_size": batch.file_size,
        "row_count": batch.row_count,
        "notes": batch.notes,
        "column_map": _json_dict(batch.column_map),
        "uploaded_by_name": batch.uploader.name if batch.uploader else "",
        "approved_by_name": batch.approver.name if batch.approver else None,
        "approved_at": batch.approved_at,
        "rejected_reason": batch.rejected_reason,
        "created_at": batch.created_at,
        "updated_at": batch.updated_at,
        "course_code": course.code if course else "",
        "course_name": course.name if course else "",
        "exam_type": exam.exam_type if exam else "",
        "max_marks": exam.max_marks if exam else 0,
        "counts": count_rows(batch),
        "latest_run_id": runs[-1].id if runs else None,
        # The live-run gate's own rule (create_run), so the web never shows
        # "dry run passed" for a dry run the server would not accept.
        "dry_run_passed": has_clean_dry_run(runs),
        "source_type": batch.source_type or "sheet",
        "ai_insights": _json_dict(batch.ai_insights) if batch.ai_insights else None,
    }


def student_to_dict(student: Student) -> Dict[str, Any]:
    return {
        "id": student.id,
        "enrollment_no": student.enrollment_no,
        "name": student.name,
        "semester": student.semester,
        "section": student.section,
    }


def run_to_dict(run: AutomationRun) -> Dict[str, Any]:
    return {
        "id": run.id,
        "batch_id": run.batch_id,
        "mode": run.mode,
        "status": run.status,
        "total_rows": run.total_rows,
        "processed_rows": run.processed_rows,
        "success_count": run.success_count,
        "failure_count": run.failure_count,
        "skipped_count": run.skipped_count,
        "portal_reference": run.portal_reference,
        "error_message": run.error_message,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "triggered_by_name": run.user.name if run.user else "",
        # Lets the web hide the trace / video downloads the API would refuse
        # (artifact_access_problem).
        "triggered_by_id": run.triggered_by,
        "checkpoint_index": run.checkpoint_index,
        "already_done_count": run.already_done_count,
        "resumed_from_run_id": run.resumed_from_run_id,
        "can_resume": _can_resume(run),
        "can_retry": _can_retry(run),
        "remaining_rows": max(0, len(_json_list(run.scope_row_ids)) - run.checkpoint_index),
        "channel": run.channel or "engine",
        "profile_id": run.profile_id,
        "profile_name": run.profile_name or "",
        "retry_count": run.retry_count or 0,
        "heal_count": run.heal_count or 0,
        "relogin_count": run.relogin_count or 0,
        "page_count": run.page_count or 0,
        "duration_ms": run.duration_ms or 0,
        "avg_row_ms": run.avg_row_ms or 0,
        "p95_row_ms": run.p95_row_ms or 0,
        "trace_file": run.trace_file or "",
        "video_file": run.video_file or "",
        "reconciliation": _json_object_or_none(run.reconciliation),
        "priority": run.priority or 0,
        "scheduled_for": run.scheduled_for,
        "worker_id": run.worker_id or "",
    }


def event_to_dict(event: AutomationEvent) -> Dict[str, Any]:
    return {
        "id": event.id,
        "sequence": event.sequence,
        "batch_row_id": event.batch_row_id,
        "action": event.action,
        "status": event.status,
        "message": event.message,
        "screenshot": event.screenshot,
        "created_at": event.created_at,
        "duration_ms": event.duration_ms or 0,
        "attempt": event.attempt or 1,
        "meta": _json_object_or_none(event.meta),
    }


# Batch states in which the engine may queue a follow-up (resume or retry)
# run. SUBMITTING is included because a live run that failed leaves its batch
# SUBMITTING; the API separately refuses while another run is active. Never
# REJECTED (the marks were turned down), COMPLETED (already on the portal) or
# anything before approval.
FOLLOW_UP_BATCH_STATES = frozenset({
    BatchStatus.APPROVED, BatchStatus.DRY_RUN_PASSED,
    BatchStatus.PARTIALLY_FAILED, BatchStatus.SUBMITTING,
})
RESUMABLE_STATUSES = (RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.PARTIAL,
                      RunStatus.INTERRUPTED)


def follow_up_problem(run: AutomationRun) -> Optional[str]:
    """Why the engine may not resume or retry `run` right now, or None.

    One rule for the resume / retry-failed endpoints and for the can_resume /
    can_retry flags, so the UI never offers a button the API would refuse.
    """
    if run.mode == RunMode.EXTENSION:
        return (f"Run #{run.id} was performed by the Chrome extension. Re-open the "
                "extension on the portal tab to fill those records again; the "
                "server-side engine will not take over an extension run.")
    if run.status in RunStatus.ACTIVE:
        return f"Run #{run.id} is still in progress."
    batch = run.batch
    if batch is None:
        return f"The batch of run #{run.id} no longer exists."
    runs = list(batch.runs)
    child = min((r.id for r in runs if r.resumed_from_run_id == run.id), default=None)
    if child is not None:
        return (f"Run #{run.id} was already continued by run #{child}. Resume or retry "
                f"run #{child} (or the latest run after it) instead.")
    if batch.status == BatchStatus.REJECTED:
        return (f"Batch #{batch.id} was rejected, so none of its marks may be sent to the "
                "portal. Upload a corrected sheet instead.")
    if batch.status == BatchStatus.COMPLETED:
        return (f"Batch #{batch.id} is already completed on the portal. There is nothing "
                "left to submit.")
    if batch.status not in FOLLOW_UP_BATCH_STATES:
        return (f"Batch #{batch.id} is in state {batch.status}. Approve it before running "
                "the automation engine.")
    active = min((r.id for r in runs if r.id != run.id and r.status in RunStatus.ACTIVE),
                 default=None)
    if active is not None:
        return f"Run #{active} is already in progress for this batch."
    return None


def retry_candidates(run: AutomationRun) -> List[BatchRow]:
    """Records a retry-failed of `run` would queue: those the batch marks FAILED now.

    Read from each record's current status, never from the run's historical
    row.fail events: a record a later run submitted must not be reset.
    """
    if run.batch is None:
        return []
    return sorted((r for r in run.batch.rows
                   if r.final_status == RowStatus.FAILED and r.matched_student_id),
                  key=lambda r: r.row_number)


def _can_resume(run: AutomationRun) -> bool:
    """A stopped engine run with work left in its scope that nothing has
    continued yet, on a batch that may still be submitted.

    Extension runs are never resumed by the server-side engine (the API
    refuses), so they are not offered as resumable either.
    """
    if run.mode == RunMode.EXTENSION or run.status not in RESUMABLE_STATUSES:
        return False
    if run.checkpoint_index >= len(_json_list(run.scope_row_ids)):
        return False
    return follow_up_problem(run) is None


def _can_retry(run: AutomationRun) -> bool:
    if run.mode == RunMode.EXTENSION or run.status in RunStatus.ACTIVE:
        return False
    if not run.failure_count:
        return False
    return follow_up_problem(run) is None and bool(retry_candidates(run))


def row_latency(durations: Iterable[int]) -> Tuple[int, int]:
    """(average, nearest-rank p95) of per-row durations in ms; (0, 0) when empty."""
    values = sorted(int(d) for d in durations if d and d > 0)
    if not values:
        return 0, 0
    rank = max(1, math.ceil(0.95 * len(values)))
    return int(sum(values) / len(values)), values[rank - 1]


def submittable_rows(batch: UploadBatch) -> List[BatchRow]:
    """Rows that the automation engine is allowed to type into the portal."""
    allowed = {RowStatus.READY, RowStatus.ABSENT, RowStatus.SUBMITTED, RowStatus.FAILED}
    return sorted(
        [r for r in batch.rows if r.final_status in allowed and r.matched_student_id],
        key=lambda r: r.row_number,
    )


def blocking_issues(batch: UploadBatch) -> List[str]:
    counts = count_rows(batch)
    problems: List[str] = []
    if counts["invalid"]:
        problems.append(
            f"{counts['invalid']} record(s) still have blocking errors. Fix them on the "
            "validation step or skip them."
        )
    if counts["review"]:
        problems.append(
            f"{counts['review']} record(s) are waiting for a matching decision."
        )
    if counts["pending"]:
        problems.append(
            f"{counts['pending']} record(s) have not been matched yet. Run matching."
        )
    if counts["ready"] + counts["absent"] == 0:
        problems.append("No records are ready to submit.")
    if batch.status not in (BatchStatus.MATCHED, BatchStatus.VALIDATED):
        if batch.status == BatchStatus.UPLOADED:
            problems.append("Run validation before approving this batch.")
    return problems
