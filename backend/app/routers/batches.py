"""Upload batch lifecycle: create, validate, match, review, approve."""
import csv
import io
import json
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..config import UPLOAD_DIR
from ..constants import (
    AuditAction, BatchStatus, MatchMethod, RowStatus, RunMode, RunStatus, ValidationStatus,
)
from ..database import get_db
from ..deps import get_current_user
from ..models import AutomationRun, BatchRow, Enrollment, Exam, Student, UploadBatch, User
from ..schemas import (
    ApproveRequest, BatchOut, BatchRowOut, BatchSummary, RejectRequest,
    ReportOut, RowResolve, RowUpdate,
)
from ..services import audit as audit_service
from ..services import ai as ai_service
from ..services import parser, report as report_service, settings_store
from ..services.matcher import duplicate_binding_problems, match_batch, name_similarity
from ..services.name_utils import normalize_enrollment
from ..services.serializers import (
    batch_to_dict, blocking_issues, count_rows, row_to_dict, student_to_dict,
)
from ..services.validator import Rules, parse_marks_cell, validate_batch

router = APIRouter(prefix="/api/batches", tags=["batches"])

EDITABLE_STATES = {BatchStatus.UPLOADED, BatchStatus.VALIDATED, BatchStatus.MATCHED}
# Batch states whose marks may already be on the portal: never deleted.
KEEP_ON_DELETE = frozenset({BatchStatus.SUBMITTING, BatchStatus.COMPLETED,
                            BatchStatus.PARTIALLY_FAILED})


def _get_batch(db: Session, batch_id: int) -> UploadBatch:
    batch = db.get(UploadBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "Batch not found.")
    return batch


def _ensure_no_active_run(db: Session, batch: UploadBatch, action: str,
                          modes: tuple = RunMode.ALL) -> None:
    """409 while a run of one of `modes` is queued, running or paused on the batch.

    A Chrome extension run does not move its batch to SUBMITTING (the person
    may still close it without submitting), so the batch status alone does
    not tell whether marks are on their way to the portal.
    """
    active = (db.query(AutomationRun)
              .filter(AutomationRun.batch_id == batch.id,
                      AutomationRun.status.in_(RunStatus.ACTIVE),
                      AutomationRun.mode.in_(modes))
              .order_by(AutomationRun.id.asc()).first())
    if active is not None:
        via = "the Chrome extension" if active.mode == RunMode.EXTENSION else "the engine"
        raise HTTPException(409, f"Run #{active.id} ({via}) is {active.status.lower()} on "
                                 f"this batch. Cancel it before you {action} the batch.")


def _require_state(batch: UploadBatch, allowed: set, action: str):
    if batch.status not in allowed:
        raise HTTPException(
            409,
            f"Cannot {action} a batch in state {batch.status}. "
            f"Expected one of: {', '.join(sorted(allowed))}.",
        )


@router.get("", response_model=List[BatchOut])
def list_batches(
    status: Optional[str] = None,
    exam_id: Optional[int] = None,
    limit: int = Query(default=50, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = db.query(UploadBatch)
    if status:
        query = query.filter(UploadBatch.status == status)
    if exam_id:
        query = query.filter(UploadBatch.exam_id == exam_id)
    batches = query.order_by(UploadBatch.updated_at.desc()).limit(limit).all()
    return [batch_to_dict(b) for b in batches]


@router.post("", response_model=BatchOut, status_code=201)
async def create_batch(
    file: UploadFile = File(...),
    exam_id: int = Form(...),
    column_map: str = Form(default="{}"),
    sheet_name: str = Form(default=""),
    notes: str = Form(default=""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, "Exam not found.")
    if exam.is_locked:
        raise HTTPException(409, f"{exam.course.code} {exam.exam_type} is locked for mark "
                                 "entry. Ask the exam cell to unlock it.")

    content = await file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")

    max_rows = int(settings_store.get_float_setting(db, "max_rows_per_batch", 500))

    try:
        mapping = json.loads(column_map or "{}")
    except json.JSONDecodeError:
        mapping = {}

    try:
        records, resolved_map, headers = parser.extract_records(
            file.filename or "upload.xlsx", content, mapping, sheet_name,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if not records:
        raise HTTPException(400, "No data rows were found in that file.")
    if len(records) > max_rows:
        raise HTTPException(400, f"This file has {len(records)} rows. "
                                 f"The current limit is {max_rows}.")
    # A marks column plus an enrollment column, a name column, or both.
    problem = parser.column_problem(resolved_map, headers)
    ai_note = ""
    if problem and settings_store.get_bool_setting(db, "ai_auto_column_mapping", True):
        # The keyword heuristics could not place a column. Ask the AI to read the
        # header row instead; the faculty still sees and confirms the result.
        try:
            raw_rows = parser.read_table(file.filename or "upload.xlsx", content, sheet_name)
            suggestion = ai_service.suggest_column_map(
                db, raw_rows, f"{exam.course.code} {exam.exam_type}", exam.max_marks)
            if parser.columns_usable(suggestion["column_map"]):
                records, resolved_map, headers = parser.extract_records(
                    file.filename or "upload.xlsx", content, suggestion["column_map"],
                    sheet_name, header_row=suggestion["header_row_index"])
                problem = parser.column_problem(resolved_map, headers)
                ai_note = (f"Columns identified by AI ({suggestion['confidence']:.0f}% "
                           f"confidence). {suggestion['notes']}").strip()
        except (ai_service.AIUnavailable, ai_service.AIError, ValueError):
            pass
    if problem:
        raise HTTPException(400, problem)

    digest = parser.file_digest(content)
    stored_name = f"{uuid.uuid4().hex}-{(file.filename or 'upload').replace('/', '_')}"
    (UPLOAD_DIR / stored_name).write_bytes(content)

    batch = UploadBatch(
        exam_id=exam_id,
        uploaded_by=user.id,
        original_filename=file.filename or "upload.xlsx",
        stored_filename=stored_name,
        file_hash=digest,
        file_size=len(content),
        row_count=len(records),
        status=BatchStatus.UPLOADED,
        column_map=json.dumps(resolved_map),
        notes="\n".join(n for n in (notes, ai_note) if n),
    )
    db.add(batch)
    db.flush()

    for record in records:
        db.add(BatchRow(
            batch_id=batch.id,
            row_number=record["row_number"],
            raw_enrollment=record["enrollment"],
            raw_name=record["name"],
            raw_marks=record["marks"],
            final_status=RowStatus.PENDING,
        ))
    db.flush()

    audit_service.record(
        db, user, AuditAction.BATCH_CREATED, "batch", batch.id,
        summary=f"Uploaded '{batch.original_filename}' with {len(records)} rows "
                f"to batch #{batch.id} for {exam.course.code} {exam.exam_type}.",
        after={"filename": batch.original_filename, "sha256": digest,
               "rows": len(records), "column_map": resolved_map},
    )
    db.commit()
    db.refresh(batch)
    return batch_to_dict(batch)


@router.get("/{batch_id}", response_model=BatchOut)
def get_batch(batch_id: int, db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    return batch_to_dict(_get_batch(db, batch_id))


def delete_problem(batch: UploadBatch) -> Optional[str]:
    """Why the batch must be kept, or None when it may be deleted.

    Deleting cascades to its rows and runs, which are the only per-student
    record of what reached the portal (the audit entry keeps batch totals
    only). So a batch whose marks may be on the portal is kept: SUBMITTING
    (a live run is or was entering it), COMPLETED, PARTIALLY_FAILED, or any
    batch with a SUBMITTED record (an extension run submits without moving
    the batch to SUBMITTING first). The web app's batchDeleteBlock
    (frontend/src/lib/batches.ts) mirrors this rule.
    """
    if batch.status in KEEP_ON_DELETE:
        return (f"Batch #{batch.id} is {batch.status.replace('_', ' ').lower()}: its marks "
                "were sent to the portal, so it is part of the audit trail and cannot be "
                "deleted.")
    submitted = sum(1 for row in batch.rows if row.final_status == RowStatus.SUBMITTED)
    if submitted:
        return (f"{submitted} record(s) of batch #{batch.id} are submitted on the portal, so "
                "it is part of the audit trail and cannot be deleted.")
    return None


@router.delete("/{batch_id}", status_code=204)
def delete_batch(batch_id: int, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    problem = delete_problem(batch)
    if problem:
        raise HTTPException(409, problem)
    _ensure_no_active_run(db, batch, "delete")
    audit_service.record(
        db, user, AuditAction.BATCH_DELETED, "batch", batch.id,
        summary=f"Deleted batch #{batch.id} ('{batch.original_filename}').",
        before=batch_to_dict(batch),
    )
    db.delete(batch)
    db.commit()
    return None


@router.post("/{batch_id}/validate", response_model=BatchOut)
def run_validation(batch_id: int, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    _require_state(batch, EDITABLE_STATES, "validate")
    before = count_rows(batch)
    counts = validate_batch(db, batch)
    batch.status = BatchStatus.VALIDATED
    batch.updated_at = datetime.utcnow()
    audit_service.record(
        db, user, AuditAction.BATCH_VALIDATED, "batch", batch.id,
        summary=f"Validated batch #{batch.id}: {counts['error']} error(s), "
                f"{counts['warning']} warning(s), {counts['anomalies']} anomaly flag(s).",
        before=before, after=counts,
    )
    db.commit()
    db.refresh(batch)
    return batch_to_dict(batch)


@router.post("/{batch_id}/match", response_model=BatchOut)
def run_matching(batch_id: int, db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    _require_state(batch, {BatchStatus.VALIDATED, BatchStatus.MATCHED}, "match")
    before = count_rows(batch)
    counts = match_batch(db, batch)
    batch.status = BatchStatus.MATCHED
    batch.updated_at = datetime.utcnow()
    audit_service.record(
        db, user, AuditAction.BATCH_MATCHED, "batch", batch.id,
        summary=f"Matched batch #{batch.id}: {counts['matched']} auto-matched, "
                f"{counts['review']} need review, {counts['unmatched']} unmatched.",
        before=before, after=counts,
    )
    db.commit()
    db.refresh(batch)
    return batch_to_dict(batch)


@router.get("/{batch_id}/rows", response_model=List[BatchRowOut])
def list_rows(
    batch_id: int,
    status: Optional[str] = None,
    validation: Optional[str] = None,
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    batch = _get_batch(db, batch_id)
    rows = sorted(batch.rows, key=lambda r: r.row_number)
    if status:
        wanted = {s.strip().upper() for s in status.split(",") if s.strip()}
        rows = [r for r in rows if r.final_status in wanted]
    if validation:
        wanted = {s.strip().upper() for s in validation.split(",") if s.strip()}
        rows = [r for r in rows if r.validation_status in wanted]
    if search:
        needle = search.lower()
        rows = [r for r in rows if needle in (r.raw_enrollment or "").lower()
                or needle in (r.raw_name or "").lower()]
    return [row_to_dict(r) for r in rows]


@router.patch("/{batch_id}/rows/{row_id}", response_model=BatchRowOut)
def update_row(batch_id: int, row_id: int, payload: RowUpdate,
               db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    _require_state(batch, EDITABLE_STATES, "edit rows in")
    row = db.get(BatchRow, row_id)
    if row is None or row.batch_id != batch.id:
        raise HTTPException(404, "Row not found in this batch.")

    before = row_to_dict(row)
    if payload.enrollment is not None:
        row.raw_enrollment = payload.enrollment.strip()
    if payload.name is not None:
        row.raw_name = payload.name.strip()
    if payload.marks is not None:
        if payload.marks.strip() != (row.raw_marks or "").strip() or row.source_note:
            row.source_note = ""  # a person has now checked the value
        row.raw_marks = payload.marks.strip()
        value, is_absent, _error = parse_marks_cell(row.raw_marks, Rules(db))
        row.parsed_marks, row.is_absent = value, is_absent
    row.resolved_by = user.id
    row.resolved_at = datetime.utcnow()

    validate_batch(db, batch)
    if batch.status == BatchStatus.MATCHED:
        match_batch(db, batch)
    batch.updated_at = datetime.utcnow()

    audit_service.record(
        db, user, AuditAction.ROW_EDITED, "batch_row", row.id,
        summary=f"Edited row {row.row_number} of batch #{batch.id} "
                f"({row.raw_enrollment or row.raw_name or 'no enrollment or name'}).",
        before=before, after=row_to_dict(row),
    )
    db.commit()
    db.refresh(row)
    return row_to_dict(row)


@router.post("/{batch_id}/rows/{row_id}/resolve", response_model=BatchRowOut)
def resolve_row(batch_id: int, row_id: int, payload: RowResolve,
                db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    _require_state(batch, EDITABLE_STATES, "resolve rows in")
    row = db.get(BatchRow, row_id)
    if row is None or row.batch_id != batch.id:
        raise HTTPException(404, "Row not found in this batch.")

    before = row_to_dict(row)
    action = payload.action.strip().lower()
    issues = json.loads(row.issues or "[]")

    if action == "accept":
        candidates = json.loads(row.candidates or "[]")
        try:
            recommendation = json.loads(row.recommendation or "{}")
        except json.JSONDecodeError:
            recommendation = {}
        if not isinstance(recommendation, dict):
            recommendation = {}
        student_id = row.matched_student_id or recommendation.get("student_id")
        if student_id is None and candidates and not normalize_enrollment(row.raw_enrollment):
            # A row matched by name alone, with no single suggestion (a name that
            # fits two students, none closely, or a record that is not valid
            # yet): the first candidate would be a blind pick.
            headline = recommendation.get("headline") or "No single student fits this row"
            raise HTTPException(409, f"{headline}. There is no single suggestion to accept: "
                                     "choose the student yourself, or skip the record.")
        if student_id is None and candidates:
            student_id = candidates[0]["student_id"]
        if student_id is None:
            raise HTTPException(400, "This row has no suggestion to accept.")
        _assign_student(db, row, student_id, issues)
    elif action == "assign":
        if payload.student_id is None:
            raise HTTPException(400, "Select a student to assign.")
        _assign_student(db, row, payload.student_id, issues)
    elif action == "skip":
        row.final_status = RowStatus.SKIPPED
        row.matched_student_id = row.matched_student_id
    elif action == "absent":
        row.final_status = RowStatus.ABSENT
        row.is_absent = True
        row.parsed_marks = None
        row.raw_marks = "AB"
        issues = [i for i in issues if i["code"] not in
                  ("MARKS_MISSING", "MARKS_FORMAT", "MARKS_NEGATIVE", "MARKS_ABOVE_MAX")]
    elif action == "unskip":
        row.final_status = RowStatus.READY if row.matched_student_id else RowStatus.REVIEW
    else:
        raise HTTPException(400, f"Unknown action '{payload.action}'.")

    row.issues = json.dumps(issues)
    row.resolved_by = user.id
    row.resolved_at = datetime.utcnow()
    batch.updated_at = datetime.utcnow()

    audit_service.record(
        db, user, AuditAction.ROW_RESOLVED, "batch_row", row.id,
        summary=f"Resolved row {row.row_number} of batch #{batch.id} with action "
                f"'{action}'.",
        before=before, after=row_to_dict(row),
    )
    db.commit()
    db.refresh(row)
    return row_to_dict(row)


def _assign_student(db: Session, row: BatchRow, student_id: int, issues: list):
    student = db.get(Student, student_id)
    if student is None:
        raise HTTPException(404, "Student not found.")
    row.matched_student_id = student.id
    row.match_method = MatchMethod.MANUAL
    row.match_score = 100.0
    row.name_score = name_similarity(row.raw_name, student.name)
    issues[:] = [i for i in issues if not i["code"].startswith("MATCH_")]
    if row.validation_status == ValidationStatus.ERROR:
        row.final_status = RowStatus.INVALID
    elif row.is_absent:
        row.final_status = RowStatus.ABSENT
    else:
        row.final_status = RowStatus.READY


@router.get("/{batch_id}/summary", response_model=BatchSummary)
def summary(batch_id: int, db: Session = Depends(get_db),
            user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    counts = count_rows(batch)
    roster = (
        db.query(Student)
        .join(Enrollment, Enrollment.student_id == Student.id)
        .filter(Enrollment.course_id == batch.exam.course_id)
        .order_by(Student.enrollment_no)
        .all()
    )
    matched_ids = {r.matched_student_id for r in batch.rows if r.matched_student_id}
    missing = [s for s in roster if s.id not in matched_ids]
    # Two records bound to one student would overwrite each other on the portal.
    problems = blocking_issues(batch) + duplicate_binding_problems(batch)
    if missing:
        problems.append(
            f"{len(missing)} student(s) on the roster do not appear in this file."
        )
    hard_blockers = [p for p in problems if "do not appear" not in p]
    return {
        "batch": batch_to_dict(batch),
        "ready": counts["ready"],
        "review": counts["review"],
        "invalid": counts["invalid"],
        "skipped": counts["skipped"],
        "absent": counts["absent"],
        "total": counts["total"],
        "roster_total": len(roster),
        "missing_from_file": [student_to_dict(s) for s in missing],
        "blocking_issues": problems,
        "can_approve": not hard_blockers and batch.status == BatchStatus.MATCHED,
    }


@router.post("/{batch_id}/approve", response_model=BatchOut)
def approve(batch_id: int, payload: ApproveRequest, db: Session = Depends(get_db),
            user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    _require_state(batch, {BatchStatus.MATCHED}, "approve")
    if payload.confirmation.strip().upper() != "APPROVE":
        raise HTTPException(400, "Type APPROVE to confirm this batch.")
    problems = [p for p in blocking_issues(batch) if "do not appear" not in p]
    problems += duplicate_binding_problems(batch)
    if problems:
        raise HTTPException(409, "Resolve every blocking issue first: " + " ".join(problems))

    before = {"status": batch.status}
    batch.status = BatchStatus.APPROVED
    batch.approved_by = user.id
    batch.approved_at = datetime.utcnow()
    batch.updated_at = datetime.utcnow()
    counts = count_rows(batch)
    audit_service.record(
        db, user, AuditAction.BATCH_APPROVED, "batch", batch.id,
        summary=f"{user.name} approved batch #{batch.id} for submission "
                f"({counts['ready']} ready, {counts['absent']} absent).",
        before=before,
        after={"status": batch.status, "approved_at": batch.approved_at, "counts": counts},
    )
    db.commit()
    db.refresh(batch)
    return batch_to_dict(batch)


@router.post("/{batch_id}/reject", response_model=BatchOut)
def reject(batch_id: int, payload: RejectRequest, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    if batch.status in (BatchStatus.SUBMITTING, BatchStatus.COMPLETED):
        raise HTTPException(409, "This batch has already reached the portal.")
    # Marks may be on their way to the portal: refuse until that run is closed.
    _ensure_no_active_run(db, batch, "reject", modes=(RunMode.LIVE, RunMode.EXTENSION))
    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(400, "Give a reason so the rejection is traceable.")
    before = {"status": batch.status}
    batch.status = BatchStatus.REJECTED
    batch.rejected_reason = reason
    batch.updated_at = datetime.utcnow()
    audit_service.record(
        db, user, AuditAction.BATCH_REJECTED, "batch", batch.id,
        summary=f"{user.name} rejected batch #{batch.id}: {reason}",
        before=before, after={"status": batch.status, "reason": reason},
    )
    db.commit()
    db.refresh(batch)
    return batch_to_dict(batch)


@router.get("/{batch_id}/validation-report.csv")
def validation_report_csv(batch_id: int, db: Session = Depends(get_db),
                          user: User = Depends(get_current_user)):
    """Every validation and matching issue in the batch, one row per issue.

    Rows with no issues are included with a blank issue type so the exam cell
    receives a complete picture of the sheet rather than only its problems.
    """
    batch = _get_batch(db, batch_id)
    rows = sorted(batch.rows, key=lambda r: r.row_number)

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "batch_id", "file", "course", "examination", "max_marks",
        "sheet_row", "enrollment_in_file", "name_in_file", "marks_in_file",
        "parsed_marks", "matched_enrollment", "matched_student",
        "match_method", "match_confidence", "name_confidence",
        "validation_status", "record_status",
        "issue_severity", "issue_type", "issue_field", "issue_description",
    ])

    exam_label = batch.exam.exam_type if batch.exam else ""
    max_marks = batch.exam.max_marks if batch.exam else ""
    batch_view = batch_to_dict(batch)

    def base(row: BatchRow):
        return [
            batch.id, batch.original_filename,
            f"{batch_view['course_code']} - {batch_view['course_name']}",
            exam_label, max_marks,
            row.row_number, row.raw_enrollment, row.raw_name, row.raw_marks,
            "" if row.parsed_marks is None else f"{row.parsed_marks:g}",
            row.student.enrollment_no if row.student else "",
            row.student.name if row.student else "",
            row.match_method, f"{row.match_score:.0f}", f"{row.name_score:.0f}",
            row.validation_status, row.final_status,
        ]

    total_issues = 0
    for row in rows:
        issues = json.loads(row.issues or "[]")
        if not issues:
            writer.writerow(base(row) + ["", "", "", "No issues found."])
            continue
        for issue in issues:
            total_issues += 1
            writer.writerow(base(row) + [
                issue.get("severity", ""), issue.get("code", ""),
                issue.get("field", ""), issue.get("message", ""),
            ])

    counts = count_rows(batch)
    writer.writerow([])
    writer.writerow(["SUMMARY"])
    writer.writerow(["records", counts["total"]])
    writer.writerow(["records with errors", counts["errors"]])
    writer.writerow(["records with warnings", counts["warnings"]])
    writer.writerow(["anomaly flags", counts["anomalies"]])
    writer.writerow(["issues listed", total_issues])
    writer.writerow(["ready", counts["ready"]])
    writer.writerow(["review required", counts["review"]])
    writer.writerow(["invalid", counts["invalid"]])
    writer.writerow(["skipped", counts["skipped"]])
    writer.writerow(["absent", counts["absent"]])
    writer.writerow(["source file sha256", batch.file_hash])
    writer.writerow(["generated at (utc)", datetime.utcnow().isoformat(timespec="seconds")])
    writer.writerow(["generated by", user.name])

    buffer.seek(0)
    filename = (f"validation-report-batch-{batch.id}-"
                f"{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}.csv")
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{batch_id}/unmatched-report.csv")
def unmatched_report_csv(batch_id: int, db: Session = Depends(get_db),
                         user: User = Depends(get_current_user)):
    """Every record that could not be bound to a student without a human.

    Deliberately narrower than the validation report: only unmatched, ambiguous
    and review-required rows, each with the reason and the candidates that were
    considered. This is the sheet an examination cell hands back to a faculty
    member and says "these need your decision".
    """
    batch = _get_batch(db, batch_id)
    rows = sorted(batch.rows, key=lambda r: r.row_number)

    unresolved = [
        r for r in rows
        if r.final_status in (RowStatus.REVIEW, RowStatus.INVALID, RowStatus.PENDING)
        or (r.final_status == RowStatus.SKIPPED and not r.matched_student_id)
        or any(str(i.get("code", "")).startswith("MATCH_")
               for i in json.loads(r.issues or "[]"))
    ]

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([
        "batch_id", "file", "course", "examination",
        "sheet_row", "enrollment_in_file", "name_in_file", "marks_in_file",
        "status", "reason_code", "reason",
        "best_match_enrollment", "best_match_name", "match_confidence",
        "name_confidence", "other_candidates", "action_needed",
    ])

    view = batch_to_dict(batch)
    course = f"{view['course_code']} - {view['course_name']}"
    exam_label = batch.exam.exam_type if batch.exam else ""

    ACTION = {
        RowStatus.REVIEW: "Confirm the suggested student, choose another, or skip",
        RowStatus.INVALID: "Correct the record in the sheet, or skip it",
        RowStatus.PENDING: "Run matching for this batch",
        RowStatus.SKIPPED: "Excluded by the faculty member",
    }

    for row in unresolved:
        issues = json.loads(row.issues or "[]")
        match_issues = [i for i in issues
                        if str(i.get("code", "")).startswith("MATCH_")]
        blocking = [i for i in issues if i.get("severity") == "error"]
        chosen = match_issues[0] if match_issues else (
            blocking[0] if blocking else {"code": "", "message": ""})

        candidates = json.loads(row.candidates or "[]")
        others = " | ".join(
            f"{c['enrollment_no']} {c['name']} ({c['score']:.0f}%)"
            for c in candidates[1:4]
        )
        best = candidates[0] if candidates else None

        writer.writerow([
            batch.id, batch.original_filename, course, exam_label,
            row.row_number, row.raw_enrollment, row.raw_name, row.raw_marks,
            row.final_status,
            chosen.get("code", ""), chosen.get("message", ""),
            row.student.enrollment_no if row.student
            else (best["enrollment_no"] if best else ""),
            row.student.name if row.student else (best["name"] if best else ""),
            f"{row.match_score:.0f}", f"{row.name_score:.0f}",
            others,
            ACTION.get(row.final_status, "Review this record"),
        ])

    counts = count_rows(batch)
    writer.writerow([])
    writer.writerow(["SUMMARY"])
    writer.writerow(["records in file", counts["total"]])
    writer.writerow(["needing a decision", len(unresolved)])
    writer.writerow(["review required", counts["review"]])
    writer.writerow(["invalid", counts["invalid"]])
    writer.writerow(["not matched yet", counts["pending"]])
    writer.writerow(["skipped by faculty", counts["skipped"]])
    writer.writerow(["ready to submit", counts["ready"]])
    writer.writerow(["source file sha256", batch.file_hash])
    writer.writerow(["generated at (utc)",
                     datetime.utcnow().isoformat(timespec="seconds")])
    writer.writerow(["generated by", user.name])

    buffer.seek(0)
    filename = (f"unmatched-report-batch-{batch.id}-"
                f"{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}.csv")
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{batch_id}/report", response_model=ReportOut)
def report(batch_id: int, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    batch = _get_batch(db, batch_id)
    return report_service.build_report(db, batch)
