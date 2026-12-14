"""AI-assisted endpoints. All of them are optional: the rule-based pipeline is
complete without them, and each returns 503 with a reason when AI is off.

POST /api/ai/scan is the exception: it is now an alias of POST /api/scan
(routers/scan.py), which reads paper sheets with the offline OCR engine and
needs no AI at all."""
import json
import statistics
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..constants import AuditAction, BatchStatus, RowStatus
from ..database import get_db
from ..deps import get_current_user
from ..models import BatchRow, Enrollment, Exam, Student, UploadBatch, User
from ..schemas import ScanResultOut
from ..services import ai as ai_service
from ..services import audit as audit_service
from ..services.serializers import count_rows, row_to_dict
from . import scan as scan_router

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
@router.post("/scan", status_code=201, response_model=ScanResultOut)
async def scan_sheet(
    file: UploadFile = File(...),
    exam_id: int = Form(...),
    notes: str = Form(default=""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Older clients' paper-sheet upload: POST /api/scan with a single file.

    Kept so existing clients keep working. It runs the very same code - the
    free offline OCR engine by default, so no AI key is needed - and returns
    the same payload. Values the reader was unsure of are held for review.
    """
    return await scan_router.scan_upload(db, user, exam_id, [file], notes)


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
