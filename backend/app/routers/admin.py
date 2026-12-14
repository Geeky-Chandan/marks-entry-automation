"""Master data administration: users, courses, exams, students, enrollments,
institution identity. Nothing in the system needs to be hard-coded; all of it
is managed here and audited.

Access:
  * users, institution identity          -> admin
  * courses, exams, students, enrollment -> admin or HOD
  * reads                                -> any signed-in user
"""
import csv
import io
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..constants import AuditAction
from ..database import get_db
from ..deps import ROLES, get_current_user, require_admin, require_manager
from ..models import BatchRow, Course, Enrollment, Exam, Student, UploadBatch, User
from ..schemas import CourseOut, StudentOut, UserOut
from ..security import generate_password, hash_password, password_problem
from ..seed import portal_code_for
from ..services import audit as audit_service
from ..services import institution, settings_store
from ..services.name_utils import normalize_name
from ..services.roster_import import clean_enrollment, parse_roster

router = APIRouter(prefix="/api/admin", tags=["admin"])

MAX_IMPORT_BYTES = 10 * 1024 * 1024


# ============================================================== overview
@router.get("/overview")
def overview(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return {
        "users": db.query(User).filter(User.is_active.is_(True)).count(),
        "courses": db.query(Course).filter(Course.is_active.is_(True)).count(),
        "exams": db.query(Exam).count(),
        "students": db.query(Student).filter(Student.is_active.is_(True)).count(),
        "inactive_students": db.query(Student).filter(Student.is_active.is_(False)).count(),
        "enrollments": db.query(Enrollment).count(),
        "batches": db.query(UploadBatch).count(),
    }


# ================================================================= users
class UserCreate(BaseModel):
    name: str
    email: str
    role: str = "faculty"
    department: str = ""
    employee_code: str = ""
    password: Optional[str] = None


class UserUpdate(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    department: Optional[str] = None
    employee_code: Optional[str] = None
    is_active: Optional[bool] = None


def _user_dict(user: User) -> dict:
    return UserOut.model_validate(user).model_dump()


@router.get("/users", response_model=List[UserOut])
def list_users(db: Session = Depends(get_db), user: User = Depends(require_manager)):
    return [UserOut.model_validate(u) for u in db.query(User).order_by(User.name).all()]


@router.post("/users", status_code=201)
def create_user(payload: UserCreate, db: Session = Depends(get_db),
                actor: User = Depends(require_admin)):
    email = payload.email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(400, "Enter a valid email address.")
    if payload.role not in ROLES:
        raise HTTPException(400, f"Role must be one of: {', '.join(ROLES)}.")
    if not payload.name.strip():
        raise HTTPException(400, "Enter the person's name.")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, f"An account for {email} already exists.")
    generated = not payload.password
    password = payload.password or generate_password()
    if not generated:
        problem = password_problem(password)
        if problem:
            raise HTTPException(400, problem)
    user = User(
        name=payload.name.strip(), email=email, role=payload.role,
        department=payload.department.strip() or settings_store.get_setting(db, "department_name"),
        employee_code=payload.employee_code.strip(),
        password_hash=hash_password(password), must_change_password=True,
    )
    db.add(user)
    db.flush()
    audit_service.record(db, actor, AuditAction.USER_CREATED, "user", user.id,
                         summary=f"Created {payload.role} account for {user.name} ({email}).",
                         after=_user_dict(user))
    db.commit()
    return {"user": UserOut.model_validate(user), "temporary_password": password}


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(user_id: int, payload: UserUpdate, db: Session = Depends(get_db),
                actor: User = Depends(require_admin)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found.")
    before = _user_dict(user)
    changes = payload.model_dump(exclude_unset=True)
    if "role" in changes and changes["role"] not in ROLES:
        raise HTTPException(400, f"Role must be one of: {', '.join(ROLES)}.")
    if user.id == actor.id and (changes.get("is_active") is False
                                or changes.get("role", "admin") != "admin"):
        raise HTTPException(400, "You cannot deactivate or demote your own account.")
    if user.role == "admin" and (changes.get("is_active") is False
                                 or changes.get("role", "admin") != "admin"):
        remaining = db.query(User).filter(User.role == "admin", User.is_active.is_(True),
                                          User.id != user.id).count()
        if remaining == 0:
            raise HTTPException(400, "At least one active administrator must remain.")
    for key, value in changes.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(user, key, value)
    if changes.get("is_active") is False:
        user.token_version = (user.token_version or 0) + 1  # sign them out
    audit_service.record(db, actor, AuditAction.USER_UPDATED, "user", user.id,
                         summary=f"Updated account {user.email}: {', '.join(sorted(changes))}.",
                         before=before, after=_user_dict(user))
    db.commit()
    return UserOut.model_validate(user)


@router.post("/users/{user_id}/reset-password")
def reset_password(user_id: int, db: Session = Depends(get_db),
                   actor: User = Depends(require_admin)):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(404, "User not found.")
    password = generate_password()
    user.password_hash = hash_password(password)
    user.must_change_password = True
    user.token_version = (user.token_version or 0) + 1
    audit_service.record(db, actor, AuditAction.USER_PASSWORD_RESET, "user", user.id,
                         summary=f"Reset the password for {user.email}.")
    db.commit()
    return {"temporary_password": password}


# =============================================================== courses
class CourseIn(BaseModel):
    code: str
    name: str
    semester: int = Field(default=1, ge=1, le=12)
    department: str = ""
    credits: int = Field(default=0, ge=0, le=40)
    faculty_id: Optional[int] = None
    is_active: bool = True


class CoursePatch(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    semester: Optional[int] = Field(default=None, ge=1, le=12)
    department: Optional[str] = None
    credits: Optional[int] = Field(default=None, ge=0, le=40)
    faculty_id: Optional[int] = None
    is_active: Optional[bool] = None


def _course_dict(db: Session, course: Course) -> dict:
    data = CourseOut.model_validate(course).model_dump()
    data["student_count"] = db.query(Enrollment).filter(Enrollment.course_id == course.id).count()
    data["exam_count"] = len(course.exams)
    data["faculty_name"] = course.faculty.name if course.faculty else None
    return data


@router.get("/courses")
def list_courses(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return [_course_dict(db, c) for c in db.query(Course).order_by(Course.code).all()]


@router.post("/courses", status_code=201)
def create_course(payload: CourseIn, db: Session = Depends(get_db),
                  actor: User = Depends(require_manager)):
    code = payload.code.strip().upper()
    if not code or not payload.name.strip():
        raise HTTPException(400, "Course code and name are required.")
    if db.query(Course).filter(Course.code == code).first():
        raise HTTPException(409, f"Course {code} already exists.")
    if payload.faculty_id and db.get(User, payload.faculty_id) is None:
        raise HTTPException(400, "The selected faculty member does not exist.")
    course = Course(
        code=code, name=payload.name.strip(), semester=payload.semester,
        department=payload.department.strip() or settings_store.get_setting(db, "department_name"),
        credits=payload.credits, faculty_id=payload.faculty_id, is_active=payload.is_active,
    )
    db.add(course)
    db.flush()
    audit_service.record(db, actor, AuditAction.COURSE_CREATED, "course", course.id,
                         summary=f"Created course {code} {course.name}.",
                         after=_course_dict(db, course))
    db.commit()
    return _course_dict(db, course)


@router.patch("/courses/{course_id}")
def update_course(course_id: int, payload: CoursePatch, db: Session = Depends(get_db),
                  actor: User = Depends(require_manager)):
    course = db.get(Course, course_id)
    if course is None:
        raise HTTPException(404, "Course not found.")
    before = _course_dict(db, course)
    changes = payload.model_dump(exclude_unset=True)
    if "code" in changes:
        changes["code"] = changes["code"].strip().upper()
        clash = db.query(Course).filter(Course.code == changes["code"],
                                        Course.id != course.id).first()
        if clash:
            raise HTTPException(409, f"Course {changes['code']} already exists.")
    for key, value in changes.items():
        setattr(course, key, value.strip() if isinstance(value, str) else value)
    audit_service.record(db, actor, AuditAction.COURSE_UPDATED, "course", course.id,
                         summary=f"Updated course {course.code}: {', '.join(sorted(changes))}.",
                         before=before, after=_course_dict(db, course))
    db.commit()
    return _course_dict(db, course)


@router.delete("/courses/{course_id}", status_code=204)
def delete_course(course_id: int, db: Session = Depends(get_db),
                  actor: User = Depends(require_manager)):
    course = db.get(Course, course_id)
    if course is None:
        raise HTTPException(404, "Course not found.")
    has_batches = (db.query(UploadBatch).join(Exam, UploadBatch.exam_id == Exam.id)
                   .filter(Exam.course_id == course.id).count())
    if has_batches:
        raise HTTPException(409, "This course has uploaded mark sheets, which are part of the "
                                 "audit trail. Deactivate it instead.")
    audit_service.record(db, actor, AuditAction.COURSE_DELETED, "course", course.id,
                         summary=f"Deleted course {course.code}.", before=_course_dict(db, course))
    db.delete(course)
    db.commit()


# ================================================================= exams
class ExamIn(BaseModel):
    course_id: int
    exam_type: str
    max_marks: int = Field(ge=1, le=1000)
    academic_year: str = ""
    portal_code: str = ""


class ExamPatch(BaseModel):
    exam_type: Optional[str] = None
    max_marks: Optional[int] = Field(default=None, ge=1, le=1000)
    academic_year: Optional[str] = None
    portal_code: Optional[str] = None
    is_locked: Optional[bool] = None


def _exam_dict(db: Session, exam: Exam) -> dict:
    return {
        "id": exam.id, "course_id": exam.course_id, "exam_type": exam.exam_type,
        "max_marks": exam.max_marks, "academic_year": exam.academic_year,
        "portal_code": exam.portal_code, "is_locked": bool(exam.is_locked),
        "course": CourseOut.model_validate(exam.course).model_dump(),
        "student_count": db.query(Enrollment).filter(Enrollment.course_id == exam.course_id).count(),
        "batch_count": db.query(UploadBatch).filter(UploadBatch.exam_id == exam.id).count(),
    }


@router.get("/exams")
def list_exams(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    exams = db.query(Exam).join(Course).order_by(Course.code, Exam.exam_type).all()
    return [_exam_dict(db, e) for e in exams]


@router.post("/exams", status_code=201)
def create_exam(payload: ExamIn, db: Session = Depends(get_db),
                actor: User = Depends(require_manager)):
    course = db.get(Course, payload.course_id)
    if course is None:
        raise HTTPException(404, "Course not found.")
    exam_type = payload.exam_type.strip()
    if not exam_type:
        raise HTTPException(400, "Name the examination, e.g. Internal Assessment 1.")
    if db.query(Exam).filter(Exam.course_id == course.id, Exam.exam_type == exam_type).first():
        raise HTTPException(409, f"{course.code} already has an exam named '{exam_type}'.")
    exam = Exam(
        course_id=course.id, exam_type=exam_type, max_marks=payload.max_marks,
        academic_year=payload.academic_year.strip() or settings_store.get_setting(db, "academic_year"),
        portal_code=payload.portal_code.strip() or portal_code_for(course.code, exam_type),
    )
    db.add(exam)
    db.flush()
    audit_service.record(db, actor, AuditAction.EXAM_CREATED, "exam", exam.id,
                         summary=f"Created exam {course.code} {exam_type} (max {exam.max_marks}).",
                         after=_exam_dict(db, exam))
    db.commit()
    return _exam_dict(db, exam)


@router.patch("/exams/{exam_id}")
def update_exam(exam_id: int, payload: ExamPatch, db: Session = Depends(get_db),
                actor: User = Depends(require_manager)):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, "Exam not found.")
    before = _exam_dict(db, exam)
    changes = payload.model_dump(exclude_unset=True)
    if "max_marks" in changes and before["batch_count"] and changes["max_marks"] != exam.max_marks:
        raise HTTPException(409, "Mark sheets have already been uploaded against this exam, so "
                                 "its maximum marks cannot change. Create a new exam instead.")
    for key, value in changes.items():
        setattr(exam, key, value.strip() if isinstance(value, str) else value)
    audit_service.record(db, actor, AuditAction.EXAM_UPDATED, "exam", exam.id,
                         summary=f"Updated exam {exam.course.code} {exam.exam_type}: "
                                 f"{', '.join(sorted(changes))}.",
                         before=before, after=_exam_dict(db, exam))
    db.commit()
    return _exam_dict(db, exam)


@router.delete("/exams/{exam_id}", status_code=204)
def delete_exam(exam_id: int, db: Session = Depends(get_db),
                actor: User = Depends(require_manager)):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, "Exam not found.")
    if db.query(UploadBatch).filter(UploadBatch.exam_id == exam.id).count():
        raise HTTPException(409, "Mark sheets have been uploaded against this exam. Lock it "
                                 "instead of deleting it.")
    audit_service.record(db, actor, AuditAction.EXAM_DELETED, "exam", exam.id,
                         summary=f"Deleted exam {exam.course.code} {exam.exam_type}.",
                         before=_exam_dict(db, exam))
    db.delete(exam)
    db.commit()


# ============================================================== students
class StudentIn(BaseModel):
    enrollment_no: str
    name: str
    semester: int = Field(default=1, ge=1, le=12)
    section: str = ""
    programme: str = ""
    batch_year: str = ""
    email: str = ""
    course_ids: List[int] = []


class StudentPatch(BaseModel):
    enrollment_no: Optional[str] = None
    name: Optional[str] = None
    semester: Optional[int] = Field(default=None, ge=1, le=12)
    section: Optional[str] = None
    programme: Optional[str] = None
    batch_year: Optional[str] = None
    email: Optional[str] = None
    is_active: Optional[bool] = None


def _student_dict(db: Session, student: Student) -> dict:
    data = StudentOut.model_validate(student).model_dump()
    data["course_codes"] = sorted(e.course.code for e in student.enrollments if e.course)
    return data


@router.get("/students")
def list_students(
    search: str = "",
    course_id: Optional[int] = None,
    status: str = Query(default="active", pattern="^(active|inactive|all)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = db.query(Student)
    if course_id:
        query = query.join(Enrollment, Enrollment.student_id == Student.id).filter(
            Enrollment.course_id == course_id)
    if status == "active":
        query = query.filter(Student.is_active.is_(True))
    elif status == "inactive":
        query = query.filter(Student.is_active.is_(False))
    term = search.strip()
    if term:
        like = f"%{term}%"
        query = query.filter(or_(Student.enrollment_no.ilike(like), Student.name.ilike(like),
                                 Student.section.ilike(like), Student.programme.ilike(like)))
    total = query.count()
    items = (query.order_by(Student.enrollment_no)
             .offset((page - 1) * page_size).limit(page_size).all())
    return {"items": [_student_dict(db, s) for s in items], "total": total,
            "page": page, "page_size": page_size}


def _apply_enrollments(db: Session, student: Student, course_ids: List[int]) -> int:
    existing = {e.course_id for e in student.enrollments}
    added = 0
    for cid in course_ids:
        if cid in existing or db.get(Course, cid) is None:
            continue
        db.add(Enrollment(student_id=student.id, course_id=cid))
        added += 1
    return added


@router.post("/students", status_code=201)
def create_student(payload: StudentIn, db: Session = Depends(get_db),
                   actor: User = Depends(require_manager)):
    enrollment = clean_enrollment(payload.enrollment_no)
    name = " ".join(payload.name.split())
    if not enrollment or not name:
        raise HTTPException(400, "Enrollment number and name are required.")
    if db.query(Student).filter(Student.enrollment_no == enrollment).first():
        raise HTTPException(409, f"A student with enrollment {enrollment} already exists.")
    student = Student(
        enrollment_no=enrollment, name=name, normalized_name=normalize_name(name),
        semester=payload.semester, section=payload.section.strip().upper()[:8],
        programme=payload.programme.strip(), batch_year=payload.batch_year.strip(),
        email=payload.email.strip().lower(),
    )
    db.add(student)
    db.flush()
    _apply_enrollments(db, student, payload.course_ids)
    db.flush()
    db.refresh(student)
    audit_service.record(db, actor, AuditAction.STUDENT_CREATED, "student", student.id,
                         summary=f"Added student {enrollment} {name}.",
                         after=_student_dict(db, student))
    db.commit()
    return _student_dict(db, student)


@router.patch("/students/{student_id}")
def update_student(student_id: int, payload: StudentPatch, db: Session = Depends(get_db),
                   actor: User = Depends(require_manager)):
    student = db.get(Student, student_id)
    if student is None:
        raise HTTPException(404, "Student not found.")
    before = _student_dict(db, student)
    changes = payload.model_dump(exclude_unset=True)
    if "enrollment_no" in changes:
        changes["enrollment_no"] = clean_enrollment(changes["enrollment_no"])
        clash = db.query(Student).filter(Student.enrollment_no == changes["enrollment_no"],
                                         Student.id != student.id).first()
        if clash:
            raise HTTPException(409, f"Enrollment {changes['enrollment_no']} belongs to "
                                     f"{clash.name}.")
    if "name" in changes:
        changes["name"] = " ".join(changes["name"].split())
        student.normalized_name = normalize_name(changes["name"])
    if "section" in changes:
        changes["section"] = changes["section"].strip().upper()[:8]
    for key, value in changes.items():
        setattr(student, key, value.strip() if isinstance(value, str) else value)
    audit_service.record(db, actor, AuditAction.STUDENT_UPDATED, "student", student.id,
                         summary=f"Updated student {student.enrollment_no}: "
                                 f"{', '.join(sorted(changes))}.",
                         before=before, after=_student_dict(db, student))
    db.commit()
    return _student_dict(db, student)


@router.delete("/students/{student_id}")
def delete_student(student_id: int, db: Session = Depends(get_db),
                   actor: User = Depends(require_manager)):
    """Delete a student, or deactivate one whose marks are already on record."""
    student = db.get(Student, student_id)
    if student is None:
        raise HTTPException(404, "Student not found.")
    referenced = db.query(BatchRow).filter(BatchRow.matched_student_id == student.id).count()
    before = _student_dict(db, student)
    if referenced:
        student.is_active = False
        outcome = "deactivated"
    else:
        db.delete(student)
        outcome = "deleted"
    audit_service.record(db, actor, AuditAction.STUDENT_DELETED, "student", student_id,
                         summary=f"{outcome.title()} student {before['enrollment_no']} "
                                 f"{before['name']}.", before=before)
    db.commit()
    return {"outcome": outcome}


@router.post("/students/import")
async def import_students(
    file: UploadFile = File(...),
    course_ids: str = Form(default=""),
    default_semester: int = Form(default=0),
    update_existing: bool = Form(default=True),
    deactivate_missing: bool = Form(default=False),
    dry_run: bool = Form(default=False),
    db: Session = Depends(get_db),
    actor: User = Depends(require_manager),
):
    """Upsert a roster from Excel/CSV. With dry_run=true nothing is written."""
    content = await file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(content) > MAX_IMPORT_BYTES:
        raise HTTPException(413, "Roster files are limited to 10 MB.")
    try:
        records, mapping, headers, errors = parse_roster(file.filename or "roster.xlsx", content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not records and errors:
        raise HTTPException(400, errors[0])

    target_courses = []
    for raw in [c for c in course_ids.split(",") if c.strip()]:
        course = db.get(Course, int(raw))
        if course is None:
            raise HTTPException(404, f"Course id {raw} not found.")
        target_courses.append(course)
    courses_by_code = {c.code: c for c in db.query(Course).all()}

    existing = {s.enrollment_no: s for s in db.query(Student).all()}
    created = updated = unchanged = enrolled = 0
    unknown_courses = set()
    touched_ids = set()

    for record in records:
        student = existing.get(record["enrollment_no"])
        semester = record["semester"] or default_semester or None
        if student is None:
            created += 1
            if not dry_run:
                student = Student(
                    enrollment_no=record["enrollment_no"], name=record["name"],
                    normalized_name=normalize_name(record["name"]),
                    semester=semester or 1, section=record["section"] or "A",
                    programme=record["programme"], batch_year=record["batch_year"],
                    email=record["email"],
                )
                db.add(student)
                db.flush()
                existing[student.enrollment_no] = student
        else:
            fields = {"name": record["name"], "section": record["section"],
                      "programme": record["programme"], "batch_year": record["batch_year"],
                      "email": record["email"], "semester": semester}
            diff = {k: v for k, v in fields.items() if v and getattr(student, k) != v}
            if not student.is_active:
                diff["is_active"] = True
            if diff and update_existing:
                updated += 1
                if not dry_run:
                    for key, value in diff.items():
                        setattr(student, key, value)
                    if "name" in diff:
                        student.normalized_name = normalize_name(student.name)
            else:
                unchanged += 1
        if student is not None:
            touched_ids.add(student.id)
        wanted = list(target_courses)
        for code in record["courses"]:
            if code in courses_by_code:
                wanted.append(courses_by_code[code])
            else:
                unknown_courses.add(code)
        if student is not None and not dry_run:
            enrolled += _apply_enrollments(db, student, [c.id for c in wanted])
        elif dry_run:
            enrolled += len(wanted)

    deactivated = 0
    if deactivate_missing:
        for student in existing.values():
            if student.id not in touched_ids and student.is_active and student.id is not None:
                deactivated += 1
                if not dry_run:
                    student.is_active = False

    if unknown_courses:
        errors.append("Unknown course codes ignored: " + ", ".join(sorted(unknown_courses)) + ".")

    result = {
        "dry_run": dry_run, "rows": len(records), "created": created, "updated": updated,
        "unchanged": unchanged, "enrolled": enrolled, "deactivated": deactivated,
        "errors": errors, "column_map": mapping, "headers": headers,
        "preview": records[:10],
    }
    if not dry_run:
        audit_service.record(
            db, actor, AuditAction.ROSTER_IMPORTED, "student", "bulk",
            summary=f"Imported roster '{file.filename}': {created} new, {updated} updated, "
                    f"{enrolled} enrollment(s), {deactivated} deactivated.",
            after={k: v for k, v in result.items() if k != "preview"},
        )
        db.commit()
    else:
        db.rollback()
    return result


@router.get("/students/template.csv")
def roster_template(user: User = Depends(get_current_user)):
    body = ("Enrollment No,Name,Semester,Section,Programme,Batch,Email,Courses\n"
            "00119051724,Aarav Sharma,5,A,B.Tech CSE,2022,aarav@example.edu,ARO373;ARI315\n")
    return StreamingResponse(io.StringIO(body), media_type="text/csv",
                             headers={"Content-Disposition":
                                      "attachment; filename=roster-template.csv"})


@router.get("/students/export.csv")
def export_students(course_id: Optional[int] = None, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    query = db.query(Student)
    if course_id:
        query = query.join(Enrollment, Enrollment.student_id == Student.id).filter(
            Enrollment.course_id == course_id)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Enrollment No", "Name", "Semester", "Section", "Programme", "Batch",
                     "Email", "Active", "Courses"])
    for s in query.order_by(Student.enrollment_no).all():
        writer.writerow([s.enrollment_no, s.name, s.semester, s.section, s.programme,
                         s.batch_year, s.email, "yes" if s.is_active else "no",
                         ";".join(sorted(e.course.code for e in s.enrollments if e.course))])
    buffer.seek(0)
    name = f"roster-course-{course_id}.csv" if course_id else "roster.csv"
    return StreamingResponse(buffer, media_type="text/csv",
                             headers={"Content-Disposition": f"attachment; filename={name}"})


# =========================================================== enrollments
class EnrollmentChange(BaseModel):
    student_ids: List[int] = []
    semester: Optional[int] = None
    section: Optional[str] = None


@router.post("/courses/{course_id}/enrollments")
def add_enrollments(course_id: int, payload: EnrollmentChange, db: Session = Depends(get_db),
                    actor: User = Depends(require_manager)):
    """Enrol listed students, or everyone active in a semester/section."""
    course = db.get(Course, course_id)
    if course is None:
        raise HTTPException(404, "Course not found.")
    ids = set(payload.student_ids)
    if payload.semester or payload.section:
        query = db.query(Student.id).filter(Student.is_active.is_(True))
        if payload.semester:
            query = query.filter(Student.semester == payload.semester)
        if payload.section:
            query = query.filter(Student.section == payload.section.strip().upper())
        ids.update(i for (i,) in query.all())
    existing = {sid for (sid,) in db.query(Enrollment.student_id)
                .filter(Enrollment.course_id == course_id).all()}
    added = 0
    for sid in ids - existing:
        if db.get(Student, sid) is None:
            continue
        db.add(Enrollment(student_id=sid, course_id=course_id))
        added += 1
    audit_service.record(db, actor, AuditAction.ENROLLMENT_CHANGED, "course", course.id,
                         summary=f"Enrolled {added} student(s) in {course.code}.",
                         after={"added": added})
    db.commit()
    return {"added": added,
            "total": db.query(Enrollment).filter(Enrollment.course_id == course_id).count()}


@router.post("/courses/{course_id}/enrollments/remove")
def remove_enrollments(course_id: int, payload: EnrollmentChange, db: Session = Depends(get_db),
                       actor: User = Depends(require_manager)):
    course = db.get(Course, course_id)
    if course is None:
        raise HTTPException(404, "Course not found.")
    removed = (db.query(Enrollment)
               .filter(Enrollment.course_id == course_id,
                       Enrollment.student_id.in_(payload.student_ids or [-1]))
               .delete(synchronize_session=False))
    audit_service.record(db, actor, AuditAction.ENROLLMENT_CHANGED, "course", course.id,
                         summary=f"Removed {removed} student(s) from {course.code}.",
                         after={"removed": removed, "student_ids": payload.student_ids})
    db.commit()
    return {"removed": removed,
            "total": db.query(Enrollment).filter(Enrollment.course_id == course_id).count()}


# ============================================================ institution
class InstitutionIn(BaseModel):
    name: str
    short_name: str = ""
    campus: str = ""
    department: str = ""
    academic_year: str = ""
    website: str = ""


@router.put("/institution")
def update_institution(payload: InstitutionIn, db: Session = Depends(get_db),
                       actor: User = Depends(require_admin)):
    if not payload.name.strip():
        raise HTTPException(400, "The institution name is required.")
    if payload.website.strip() and not payload.website.strip().startswith(("http://", "https://")):
        raise HTTPException(400, "The website must start with http:// or https://.")
    before = institution.public_branding(db)
    settings_store.update(db, {
        "institution_name": payload.name.strip(),
        "institution_short_name": payload.short_name.strip(),
        "institution_campus": payload.campus.strip(),
        "department_name": payload.department.strip(),
        "academic_year": payload.academic_year.strip(),
        "institution_website": payload.website.strip(),
    })
    after = institution.public_branding(db)
    audit_service.record(db, actor, AuditAction.BRANDING_UPDATED, "settings", "institution",
                         summary="Updated institution details.", before=before, after=after)
    db.commit()
    return after


@router.post("/institution/logo")
async def upload_logo(file: UploadFile = File(...), db: Session = Depends(get_db),
                      actor: User = Depends(require_admin)):
    content = await file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(413, "Logos are limited to 2 MB.")
    try:
        institution.save_logo(content, file.filename or "logo.png")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit_service.record(db, actor, AuditAction.BRANDING_UPDATED, "settings", "logo",
                         summary=f"Replaced the institution logo with '{file.filename}'.")
    db.commit()
    return institution.public_branding(db)
