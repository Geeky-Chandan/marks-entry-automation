"""Database models for the marks entry and verification system."""
from datetime import datetime

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from .database import Base
from .constants import BatchStatus, RowStatus, RunStatus, ValidationStatus


def _now() -> datetime:
    return datetime.utcnow()


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    email = Column(String(160), unique=True, nullable=False, index=True)
    password_hash = Column(String(200), nullable=False)
    role = Column(String(32), nullable=False, default="faculty")
    department = Column(String(160), nullable=False, default="Computer Engineering")
    employee_code = Column(String(40), nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True)
    # Bumped on password change / deactivation; older tokens stop working.
    token_version = Column(Integer, nullable=False, default=0)
    must_change_password = Column(Boolean, nullable=False, default=False)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=_now, nullable=False)

    batches = relationship("UploadBatch", back_populates="uploader",
                           foreign_keys="UploadBatch.uploaded_by")


class Course(Base):
    __tablename__ = "courses"

    id = Column(Integer, primary_key=True)
    code = Column(String(24), unique=True, nullable=False, index=True)
    name = Column(String(160), nullable=False)
    semester = Column(Integer, nullable=False, default=5)
    department = Column(String(160), nullable=False, default="Computer Engineering")
    credits = Column(Integer, nullable=False, default=0)
    faculty_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=_now, nullable=False)

    faculty = relationship("User", foreign_keys=[faculty_id])
    exams = relationship("Exam", back_populates="course", cascade="all, delete-orphan")
    enrollments = relationship("Enrollment", back_populates="course",
                               cascade="all, delete-orphan")


class Student(Base):
    __tablename__ = "students"

    id = Column(Integer, primary_key=True)
    enrollment_no = Column(String(40), unique=True, nullable=False, index=True)
    name = Column(String(160), nullable=False)
    normalized_name = Column(String(160), nullable=False, default="")
    semester = Column(Integer, nullable=False, default=5)
    section = Column(String(8), nullable=False, default="A")
    programme = Column(String(120), nullable=False, default="")
    batch_year = Column(String(16), nullable=False, default="")
    email = Column(String(160), nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=_now, nullable=False)

    enrollments = relationship("Enrollment", back_populates="student",
                               cascade="all, delete-orphan")


class Enrollment(Base):
    __tablename__ = "enrollments"
    __table_args__ = (UniqueConstraint("student_id", "course_id", name="uq_student_course"),)

    id = Column(Integer, primary_key=True)
    student_id = Column(Integer, ForeignKey("students.id", ondelete="CASCADE"), nullable=False)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)

    student = relationship("Student", back_populates="enrollments")
    course = relationship("Course", back_populates="enrollments")


class Exam(Base):
    __tablename__ = "exams"

    id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.id", ondelete="CASCADE"), nullable=False)
    exam_type = Column(String(40), nullable=False, default="Internal Assessment 1")
    max_marks = Column(Integer, nullable=False, default=20)
    academic_year = Column(String(16), nullable=False, default="2025-26")
    portal_code = Column(String(40), nullable=False, default="")
    is_locked = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=_now, nullable=False)

    course = relationship("Course", back_populates="exams")
    batches = relationship("UploadBatch", back_populates="exam", cascade="all, delete-orphan")


class UploadBatch(Base):
    __tablename__ = "upload_batches"

    id = Column(Integer, primary_key=True)
    exam_id = Column(Integer, ForeignKey("exams.id", ondelete="CASCADE"), nullable=False)
    uploaded_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    original_filename = Column(String(255), nullable=False)
    stored_filename = Column(String(255), nullable=False, default="")
    file_hash = Column(String(80), nullable=False, default="")
    file_size = Column(Integer, nullable=False, default=0)
    row_count = Column(Integer, nullable=False, default=0)
    status = Column(String(32), nullable=False, default=BatchStatus.UPLOADED, index=True)
    column_map = Column(Text, nullable=False, default="{}")
    notes = Column(Text, nullable=False, default="")
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    rejected_reason = Column(Text, nullable=False, default="")
    # "sheet" for Excel/CSV uploads, "ocr_scan" for photos/PDFs of a paper
    # sheet read by the offline OCR engine, "ai_scan" for ones read by Claude.
    source_type = Column(String(16), nullable=False, default="sheet")
    ai_insights = Column(Text, nullable=False, default="")
    # Scans: JSON list of the stored, normalised page images (file names in
    # UPLOAD_DIR, page order). BatchRow.source_page / source_box point into them.
    source_pages = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime, default=_now, nullable=False)
    updated_at = Column(DateTime, default=_now, onupdate=_now, nullable=False)

    exam = relationship("Exam", back_populates="batches")
    uploader = relationship("User", foreign_keys=[uploaded_by], back_populates="batches")
    approver = relationship("User", foreign_keys=[approved_by])
    rows = relationship("BatchRow", back_populates="batch", cascade="all, delete-orphan")
    runs = relationship("AutomationRun", back_populates="batch", cascade="all, delete-orphan")


class BatchRow(Base):
    __tablename__ = "batch_rows"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("upload_batches.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    row_number = Column(Integer, nullable=False, default=0)

    raw_enrollment = Column(String(80), nullable=False, default="")
    raw_name = Column(String(200), nullable=False, default="")
    raw_marks = Column(String(80), nullable=False, default="")
    # Set when the row was read from a paper sheet and a value was uncertain;
    # the row is then held for review.
    source_note = Column(Text, nullable=False, default="")
    # Rows read from a paper sheet by OCR: the page (1-based) of the upload, the
    # row's box on that normalised page image (JSON [x0, y0, x1, y1], pixels)
    # and the reader's confidence (0-1). Null for spreadsheet uploads.
    source_page = Column(Integer, nullable=True)
    source_box = Column(Text, nullable=True)
    source_confidence = Column(Float, nullable=True)

    parsed_marks = Column(Float, nullable=True)
    is_absent = Column(Boolean, nullable=False, default=False)

    validation_status = Column(String(16), nullable=False, default=ValidationStatus.VALID)
    issues = Column(Text, nullable=False, default="[]")

    matched_student_id = Column(Integer, ForeignKey("students.id"), nullable=True)
    match_method = Column(String(24), nullable=False, default="NONE")
    match_score = Column(Float, nullable=False, default=0.0)
    name_score = Column(Float, nullable=False, default=0.0)
    candidates = Column(Text, nullable=False, default="[]")
    recommendation = Column(Text, nullable=False, default="{}")

    final_status = Column(String(16), nullable=False, default=RowStatus.PENDING, index=True)
    resolved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    resolved_at = Column(DateTime, nullable=True)

    portal_confirmed = Column(Boolean, nullable=False, default=False)
    portal_message = Column(Text, nullable=False, default="")

    created_at = Column(DateTime, default=_now, nullable=False)
    updated_at = Column(DateTime, default=_now, onupdate=_now, nullable=False)

    batch = relationship("UploadBatch", back_populates="rows")
    student = relationship("Student", foreign_keys=[matched_student_id])
    resolver = relationship("User", foreign_keys=[resolved_by])


class AutomationRun(Base):
    __tablename__ = "automation_runs"

    id = Column(Integer, primary_key=True)
    batch_id = Column(Integer, ForeignKey("upload_batches.id", ondelete="CASCADE"),
                      nullable=False, index=True)
    triggered_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    mode = Column(String(16), nullable=False, default="dry_run")
    status = Column(String(16), nullable=False, default=RunStatus.QUEUED)
    total_rows = Column(Integer, nullable=False, default=0)
    processed_rows = Column(Integer, nullable=False, default=0)
    success_count = Column(Integer, nullable=False, default=0)
    failure_count = Column(Integer, nullable=False, default=0)
    skipped_count = Column(Integer, nullable=False, default=0)
    portal_reference = Column(String(80), nullable=False, default="")
    error_message = Column(Text, nullable=False, default="")
    cancel_requested = Column(Boolean, nullable=False, default=False)

    # Recovery checkpoint. checkpoint_index counts rows of scope_row_ids that
    # have been dealt with, so a resumed run can pick up exactly where this one
    # stopped instead of restarting the batch.
    scope_row_ids = Column(Text, nullable=False, default="[]")
    checkpoint_index = Column(Integer, nullable=False, default=0)
    last_row_id = Column(Integer, nullable=True)
    resumed_from_run_id = Column(Integer, ForeignKey("automation_runs.id"), nullable=True)
    already_done_count = Column(Integer, nullable=False, default=0)
    started_at = Column(DateTime, default=_now, nullable=False)
    finished_at = Column(DateTime, nullable=True)

    # --- engine telemetry (automation v2) ---------------------------------
    # "engine" = server-side Playwright worker, "extension" = Chrome extension.
    channel = Column(String(16), nullable=False, default="engine")
    profile_id = Column(Integer, ForeignKey("portal_profiles.id"), nullable=True)
    profile_name = Column(String(120), nullable=False, default="")
    retry_count = Column(Integer, nullable=False, default=0)      # action retries
    heal_count = Column(Integer, nullable=False, default=0)       # fallback locator used
    relogin_count = Column(Integer, nullable=False, default=0)    # session recovered
    page_count = Column(Integer, nullable=False, default=0)       # portal pages walked
    duration_ms = Column(Integer, nullable=False, default=0)
    avg_row_ms = Column(Integer, nullable=False, default=0)
    p95_row_ms = Column(Integer, nullable=False, default=0)
    trace_file = Column(String(255), nullable=False, default="")  # Playwright trace.zip
    video_file = Column(String(255), nullable=False, default="")
    # JSON: {"checked": n, "matched": n, "mismatched": [{enrollment, expected, found}], ...}
    reconciliation = Column(Text, nullable=False, default="")
    # Job queue
    priority = Column(Integer, nullable=False, default=0)          # higher runs first
    scheduled_for = Column(DateTime, nullable=True)                 # not before this time
    worker_id = Column(String(64), nullable=False, default="")
    heartbeat_at = Column(DateTime, nullable=True)

    batch = relationship("UploadBatch", back_populates="runs")
    user = relationship("User")
    events = relationship("AutomationEvent", back_populates="run",
                          cascade="all, delete-orphan")


class AutomationEvent(Base):
    __tablename__ = "automation_events"

    id = Column(Integer, primary_key=True)
    run_id = Column(Integer, ForeignKey("automation_runs.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    batch_row_id = Column(Integer, ForeignKey("batch_rows.id"), nullable=True)
    sequence = Column(Integer, nullable=False, default=0)
    action = Column(String(80), nullable=False, default="")
    status = Column(String(16), nullable=False, default="INFO")
    message = Column(Text, nullable=False, default="")
    screenshot = Column(String(255), nullable=False, default="")
    created_at = Column(DateTime, default=_now, nullable=False)
    # --- automation v2 ---
    duration_ms = Column(Integer, nullable=False, default=0)
    attempt = Column(Integer, nullable=False, default=1)
    meta = Column(Text, nullable=False, default="")          # JSON, e.g. heal details
    # Idempotency key sent by the extension's offline queue; unique per run.
    client_event_id = Column(String(64), nullable=False, default="")

    run = relationship("AutomationRun", back_populates="events")


class PortalProfile(Base):
    """A portal's automation profile: paths, locator candidates and flow.

    The spec is JSON following docs/PORTAL_PROFILE_SPEC.md. The same profile
    drives the server-side Playwright engine and the Chrome extension, and the
    extension's recorder can create one by watching a person click.
    """
    __tablename__ = "portal_profiles"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    origin = Column(String(255), nullable=False, default="")
    spec = Column(Text, nullable=False, default="{}")
    version = Column(Integer, nullable=False, default=1)
    is_active = Column(Boolean, nullable=False, default=False)
    source = Column(String(16), nullable=False, default="manual")  # builtin|recorder|manual|import
    notes = Column(Text, nullable=False, default="")
    # JSON: {"element_key": {"candidate": hits, ...}} - which locators worked
    heal_stats = Column(Text, nullable=False, default="{}")
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=_now, nullable=False)
    updated_at = Column(DateTime, default=_now, onupdate=_now, nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    actor_name = Column(String(120), nullable=False, default="system")
    action = Column(String(64), nullable=False, index=True)
    entity_type = Column(String(48), nullable=False, default="")
    entity_id = Column(String(48), nullable=False, default="")
    summary = Column(Text, nullable=False, default="")
    before_state = Column(Text, nullable=False, default="{}")
    after_state = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, default=_now, nullable=False, index=True)

    actor = relationship("User")


class AppSetting(Base):
    __tablename__ = "app_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime, default=_now, onupdate=_now, nullable=False)
