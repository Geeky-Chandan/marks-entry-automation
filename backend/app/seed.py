"""First-run data.

Two independent pieces:

* `ensure_bootstrap_admin` - guarantees at least one active administrator, from
  BOOTSTRAP_ADMIN_EMAIL / BOOTSTRAP_ADMIN_PASSWORD. Always runs.
* `seed_demo` - loads the sample roster, courses, exams and faculty accounts
  from branding.json. Runs only when SEED_DEMO_DATA is on (the development
  default). A real institution leaves it off and imports its roster through
  the admin screens (Master data -> Students -> Import).

Both are idempotent: existing records are never overwritten.
"""
import logging

from sqlalchemy.orm import Session

from .branding import (
    COURSES as BRAND_COURSES, EXAMS as BRAND_EXAMS, FACULTY as BRAND_FACULTY,
    INSTITUTION, STUDENTS as BRAND_STUDENTS, enrollment_for,
)
from .config import (
    BOOTSTRAP_ADMIN_EMAIL, BOOTSTRAP_ADMIN_NAME, BOOTSTRAP_ADMIN_PASSWORD, SEED_DEMO_DATA,
)
from .database import Base, SessionLocal, engine
from .models import Course, Enrollment, Exam, Student, User
from .security import hash_password
from .services.name_utils import normalize_name
from .services.settings_store import ensure_defaults

logger = logging.getLogger("marks-entry.seed")


def portal_code_for(course_code: str, exam_type: str) -> str:
    """Default portal sheet code, e.g. ARO373 + 'Internal Assessment 1' -> ARO373-IA1."""
    digits = "".join(ch for ch in exam_type if ch.isdigit())
    words = [w for w in exam_type.replace("-", " ").split() if w and not w.isdigit()]
    initials = "".join(w[0].upper() for w in words if w[0].isalpha())[:3] or "EX"
    return f"{course_code}-{initials}{digits}"


def ensure_bootstrap_admin(db: Session) -> None:
    if not BOOTSTRAP_ADMIN_EMAIL or not BOOTSTRAP_ADMIN_PASSWORD:
        return
    existing = db.query(User).filter(User.email == BOOTSTRAP_ADMIN_EMAIL).first()
    if existing is not None:
        return
    db.add(User(
        name=BOOTSTRAP_ADMIN_NAME, email=BOOTSTRAP_ADMIN_EMAIL,
        password_hash=hash_password(BOOTSTRAP_ADMIN_PASSWORD),
        role="admin", department=INSTITUTION.get("department", ""),
        employee_code="ADMIN", must_change_password=True,
    ))
    db.commit()
    logger.info("Created bootstrap administrator %s", BOOTSTRAP_ADMIN_EMAIL)


def seed_demo(db: Session) -> None:
    existing_emails = {u.email for u in db.query(User).all()}
    for entry in BRAND_FACULTY:
        if entry["email"] not in existing_emails:
            db.add(User(
                name=entry["name"], email=entry["email"],
                password_hash=hash_password(entry["password"]),
                role=entry["role"], department=entry.get("department", ""),
                employee_code=entry.get("employee_code", ""),
            ))
    db.commit()

    existing_courses = {c.code for c in db.query(Course).all()}
    for entry in BRAND_COURSES:
        if entry["code"] not in existing_courses:
            db.add(Course(code=entry["code"], name=entry["name"],
                          semester=entry.get("semester", 1),
                          department=INSTITUTION.get("department", "")))
    db.commit()

    courses = {c.code: c for c in db.query(Course).all()}

    existing_exams = {(e.course_id, e.exam_type) for e in db.query(Exam).all()}
    for entry in BRAND_EXAMS:
        course = courses.get(entry["course"])
        if course is None or (course.id, entry["exam_type"]) in existing_exams:
            continue
        suffix = "IA1" if entry["exam_type"].endswith("1") else "IA2"
        db.add(Exam(
            course_id=course.id, exam_type=entry["exam_type"],
            max_marks=entry["max_marks"],
            academic_year=INSTITUTION.get("academic_year", "2025-26"),
            portal_code=f"{course.code}-{suffix}",
        ))
    db.commit()

    existing_students = {s.enrollment_no for s in db.query(Student).all()}
    new_students = []
    for index, name in enumerate(BRAND_STUDENTS, start=1):
        enrollment_no = enrollment_for(index)
        if enrollment_no in existing_students:
            continue
        student = Student(
            enrollment_no=enrollment_no, name=name, normalized_name=normalize_name(name),
            semester=5, section="A" if index <= 20 else "B" if index <= 40 else "C",
        )
        db.add(student)
        new_students.append(student)
    db.commit()

    # Only enrol students created by this seed, so an admin removing a student
    # from a course is not silently undone on the next restart.
    if new_students:
        for course in courses.values():
            if course.code not in {c["code"] for c in BRAND_COURSES}:
                continue
            for student in new_students:
                db.add(Enrollment(student_id=student.id, course_id=course.id))
        db.commit()


def seed(db: Session, reset: bool = False) -> None:
    if reset:
        Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    if SEED_DEMO_DATA:
        seed_demo(db)
    ensure_bootstrap_admin(db)
    ensure_defaults(db)


def demo_accounts() -> list:
    """Sign-in shortcuts for the login screen. Empty unless demo data is on."""
    if not SEED_DEMO_DATA:
        return []
    labels = {"faculty": "Faculty", "hod": "Head of Department", "admin": "Exam cell admin"}
    seen_roles, accounts = set(), []
    for entry in BRAND_FACULTY:
        if entry["role"] in seen_roles:
            continue
        seen_roles.add(entry["role"])
        accounts.append({"label": labels.get(entry["role"], entry["role"]),
                         "email": entry["email"], "password": entry["password"]})
    return accounts


def run() -> None:
    db = SessionLocal()
    try:
        seed(db)
        print("Database ready.")
        for account in demo_accounts():
            print(f"  {account['label']}: {account['email']} / {account['password']}")
    finally:
        db.close()


if __name__ == "__main__":
    run()
