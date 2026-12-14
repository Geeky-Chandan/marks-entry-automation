"""Course, exam and roster lookups."""
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models import Course, Enrollment, Exam, Student, User
from ..schemas import ExamOut, StudentOut

router = APIRouter(prefix="/api", tags=["exams"])


@router.get("/exams", response_model=List[ExamOut])
def list_exams(include_locked: bool = False, db: Session = Depends(get_db),
               user: User = Depends(get_current_user)):
    """Exams open for mark entry: active course, not locked."""
    query = db.query(Exam).join(Course).filter(Course.is_active.is_(True))
    if not include_locked:
        query = query.filter(Exam.is_locked.is_(False))
    exams = query.order_by(Exam.id).all()
    payload = []
    for exam in exams:
        count = (db.query(Enrollment)
                 .filter(Enrollment.course_id == exam.course_id).count())
        item = ExamOut.model_validate(exam)
        item.student_count = count
        payload.append(item)
    return payload


@router.get("/exams/{exam_id}/roster", response_model=List[StudentOut])
def roster(exam_id: int, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, "Exam not found.")
    students = (
        db.query(Student)
        .join(Enrollment, Enrollment.student_id == Student.id)
        .filter(Enrollment.course_id == exam.course_id, Student.is_active.is_(True))
        .order_by(Student.enrollment_no)
        .all()
    )
    return [StudentOut.model_validate(s) for s in students]
