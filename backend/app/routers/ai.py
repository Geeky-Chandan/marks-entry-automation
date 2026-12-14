"""AI-assisted endpoints. All of them are optional: the rule-based pipeline is
complete without them, and each returns 503 with a reason when AI is off."""
import json
import statistics
import uuid
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import UPLOAD_DIR
from ..constants import AuditAction, BatchStatus, RowStatus
from ..database import get_db
from ..deps import get_current_user
from ..models import BatchRow, Enrollment, Exam, Student, UploadBatch, User
from ..services import ai as ai_service
from ..services import audit as audit_service
from ..services import parser, settings_store
from ..services.serializers import batch_to_dict, count_rows, row_to_dict

router = APIRouter(prefix="/api/ai", tags=["ai"])


def _guard(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ai_service.AIUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ai_service.AIError as exc:
        raise HTTPException(502, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _exam_label(exam: Exam) -> str:
    return f"{exam.course.code} {exam.course.name} - {exam.exam_type}"


def _roster(db: Session, course_id: int) -> List[Student]:
    return (db.query(Student).join(Enrollment, Enrollment.student_id == Student.id)
            .filter(Enrollment.course_id == course_id, Student.is_active.is_(True))
            .order_by(Student.enrollment_no).all())


@router.get("/status")
def ai_status(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return ai_service.status(db)


# ---------------------------------------------------------- column mapping
class ColumnMapRequest(BaseModel):
    rows: List[List[str]]
    exam_id: Optional[int] = None


@router.post("/column-map")
def column_map(payload: ColumnMapRequest, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    exam = db.get(Exam, payload.exam_id) if payload.exam_id else None
    if not payload.rows:
        raise HTTPException(400, "Send the first rows of the sheet.")
    return _guard(ai_service.suggest_column_map, db, payload.rows,
                  _exam_label(exam) if exam else "", exam.max_marks if exam else None)


# --------------------------------------------------------------- scanning
@router.post("/scan", status_code=201)
async def scan_sheet(
    file: UploadFile = File(...),
    exam_id: int = Form(...),
    notes: str = Form(default=""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Read a photo or PDF of a mark sheet and create a batch from it.

    The batch then goes through exactly the same validation, matching and
    approval as an uploaded spreadsheet. Values the AI was unsure of are
    flagged AI_UNCERTAIN and always held for human review.
    """
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, "Exam not found.")
    if exam.is_locked:
        raise HTTPException(409, "This exam is locked for mark entry.")
    content = await file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")
    filename = file.filename or "scan.jpg"
    roster_hint = [{"enrollment_no": s.enrollment_no, "name": s.name}
                   for s in _roster(db, exam.course_id)]
    result = _guard(ai_service.extract_sheet, db, filename, content, _exam_label(exam),
                    exam.max_marks, roster_hint)
    rows = [r for r in result["rows"] if r["enrollment"] or r["name"] or r["marks"]]
    if not rows:
        raise HTTPException(422, "No student rows could be read from that document. "
                                 + " ".join(result.get("warnings", [])))
    max_rows = int(settings_store.get_float_setting(db, "max_rows_per_batch", 500))
    if len(rows) > max_rows:
        raise HTTPException(400, f"The document has {len(rows)} rows; the limit is {max_rows}.")

    stored_name = f"{uuid.uuid4().hex}-{filename.replace('/', '_')}"
    (UPLOAD_DIR / stored_name).write_bytes(content)
    batch = UploadBatch(
        exam_id=exam.id, uploaded_by=user.id, original_filename=filename,
        stored_filename=stored_name, file_hash=parser.file_digest(content),
        file_size=len(content), row_count=len(rows), status=BatchStatus.UPLOADED,
        column_map=json.dumps({"source": "ai_scan"}), source_type="ai_scan",
        notes=(notes + "\n" if notes else "") + "Read by AI from a scanned sheet"
              + (f" titled '{result['sheet_title']}'" if result.get("sheet_title") else "") + ".",
    )
    db.add(batch)
    db.flush()
    uncertain = 0
    for index, r in enumerate(rows, start=1):
        note = ""
        if r["legibility"] != "clear":
            uncertain += 1
            note = (r["note"] or f"value marked {r['legibility']}.").strip()
            if not note.endswith("."):
                note += "."
        db.add(BatchRow(batch_id=batch.id, row_number=index,
                        raw_enrollment=r["enrollment"].strip(), raw_name=r["name"].strip(),
                        raw_marks=r["marks"].strip(), source_note=note,
                        final_status=RowStatus.PENDING))
    audit_service.record(
        db, user, AuditAction.AI_SCAN, "batch", batch.id,
        summary=f"AI read {len(rows)} rows ({uncertain} uncertain) from '{filename}' into "
                f"batch #{batch.id} for {exam.course.code} {exam.exam_type}.",
        after={"rows": len(rows), "uncertain": uncertain, "warnings": result.get("warnings", []),
               "sha256": batch.file_hash, "model": ai_service.status(db)["model"]},
    )
    db.commit()
    db.refresh(batch)
    return {"batch": batch_to_dict(batch), "uncertain": uncertain,
            "warnings": result.get("warnings", []), "sheet_title": result.get("sheet_title", "")}


# ------------------------------------------------------------ row advice
@router.post("/batches/{batch_id}/rows/{row_id}/advice")
def row_advice(batch_id: int, row_id: int, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    batch = db.get(UploadBatch, batch_id)
    row = db.get(BatchRow, row_id)
    if batch is None or row is None or row.batch_id != batch.id:
        raise HTTPException(404, "Row not found in this batch.")
    data = row_to_dict(row)
    candidates = list(data.get("candidates") or [])
    known = {c["student_id"] for c in candidates}
    if row.student and row.student.id not in known:
        candidates.insert(0, {"student_id": row.student.id,
                              "enrollment_no": row.student.enrollment_no,
                              "name": row.student.name, "score": row.match_score,
                              "reason": "current match"})
    if not candidates:
        raise HTTPException(400, "This row has no roster candidates to weigh. Correct the "
                                 "enrollment number first.")
    data["current_match"] = ({"student_id": row.student.id,
                              "enrollment_no": row.student.enrollment_no,
                              "name": row.student.name, "method": row.match_method,
                              "score": row.match_score, "name_score": row.name_score}
                             if row.student else None)
    advice = _guard(ai_service.advise_row, db, data, candidates[:6], _exam_label(batch.exam),
                    batch.exam.max_marks, data.get("issues") or [])
    advice["generated_at"] = datetime.utcnow().isoformat() + "Z"
    advice["model"] = ai_service.status(db)["model"]
    recommendation = json.loads(row.recommendation or "{}")
    recommendation["ai_advice"] = advice
    row.recommendation = json.dumps(recommendation)
    audit_service.record(db, user, AuditAction.AI_ADVICE, "batch_row", row.id,
                         summary=f"AI advised '{advice['action']}' for row {row.row_number} "
                                 f"of batch #{batch.id} ({advice['confidence']:.0f}%).",
                         after=advice)
    db.commit()
    return row_to_dict(row)


# --------------------------------------------------------- batch insights
def _batch_facts(db: Session, batch: UploadBatch) -> dict:
    rows = sorted(batch.rows, key=lambda r: r.row_number)
    marks = [r.parsed_marks for r in rows if r.parsed_marks is not None and not r.is_absent]
    roster = _roster(db, batch.exam.course_id)
    matched = {r.matched_student_id for r in rows if r.matched_student_id}
    flagged = []
    for r in rows:
        issues = json.loads(r.issues or "[]")
        if issues or r.final_status in (RowStatus.REVIEW, RowStatus.INVALID):
            flagged.append({"row": r.row_number, "status": r.final_status,
                            "enrollment": r.raw_enrollment, "name": r.raw_name,
                            "marks": r.raw_marks,
                            "issues": [i["message"] for i in issues][:3]})
    stats = {}
    if marks:
        stats = {"count": len(marks), "mean": round(statistics.fmean(marks), 2),
                 "median": statistics.median(marks), "min": min(marks), "max": max(marks),
                 "stdev": round(statistics.pstdev(marks), 2),
                 "full_marks": sum(1 for m in marks if m >= batch.exam.max_marks),
                 "zero": sum(1 for m in marks if m == 0)}
    return {
        "exam": _exam_label(batch.exam), "max_marks": batch.exam.max_marks,
        "status": batch.status, "source": batch.source_type, "file": batch.original_filename,
        "counts": count_rows(batch), "marks_statistics": stats,
        "roster_size": len(roster),
        "roster_students_missing_from_file": [f"{s.enrollment_no} {s.name}" for s in roster
                                              if s.id not in matched][:40],
        "flagged_rows": flagged[:80],
        "flagged_rows_total": len(flagged),
    }


@router.post("/batches/{batch_id}/insights")
def insights(batch_id: int, db: Session = Depends(get_db),
             user: User = Depends(get_current_user)):
    batch = db.get(UploadBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "Batch not found.")
    if batch.status == BatchStatus.UPLOADED:
        raise HTTPException(409, "Validate and match the batch before asking for insights.")
    result = _guard(ai_service.batch_insights, db, _batch_facts(db, batch))
    result["generated_at"] = datetime.utcnow().isoformat() + "Z"
    result["model"] = ai_service.status(db)["model"]
    batch.ai_insights = json.dumps(result)
    audit_service.record(db, user, AuditAction.AI_INSIGHTS, "batch", batch.id,
                         summary=f"Generated AI briefing for batch #{batch.id}: "
                                 f"{result['headline']}", after=result)
    db.commit()
    return result
