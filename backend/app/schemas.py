"""Pydantic request/response models."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class LoginRequest(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    id: int
    name: str
    email: str
    role: str
    department: str
    employee_code: str
    is_active: bool = True
    must_change_password: bool = False
    last_login_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class LoginResponse(BaseModel):
    token: str
    user: UserOut


class CourseOut(BaseModel):
    id: int
    code: str
    name: str
    semester: int
    department: str
    credits: int = 0
    faculty_id: Optional[int] = None
    is_active: bool = True

    class Config:
        from_attributes = True


class ExamOut(BaseModel):
    id: int
    exam_type: str
    max_marks: int
    academic_year: str
    portal_code: str
    is_locked: bool = False
    course: CourseOut
    student_count: int = 0

    class Config:
        from_attributes = True


class StudentOut(BaseModel):
    id: int
    enrollment_no: str
    name: str
    semester: int
    section: str
    programme: str = ""
    batch_year: str = ""
    email: str = ""
    is_active: bool = True

    class Config:
        from_attributes = True


class Issue(BaseModel):
    code: str
    severity: str
    message: str
    field: str = ""


class Recommendation(BaseModel):
    headline: str = ""
    action: str = ""
    student_id: Optional[int] = None
    confidence: float = 0.0
    name_confidence: float = 0.0
    method: str = ""
    signals: List[str] = []
    cautions: List[str] = []
    alternatives: List[Dict[str, Any]] = []
    advisory: str = ""


class MatchCandidate(BaseModel):
    student_id: int
    enrollment_no: str
    name: str
    score: float
    reason: str


class BatchRowOut(BaseModel):
    id: int
    row_number: int
    raw_enrollment: str
    raw_name: str
    raw_marks: str
    parsed_marks: Optional[float]
    is_absent: bool
    validation_status: str
    issues: List[Issue] = []
    matched_student_id: Optional[int]
    matched_enrollment: Optional[str] = None
    matched_name: Optional[str] = None
    match_method: str
    match_score: float
    name_score: float
    candidates: List[MatchCandidate] = []
    recommendation: Optional[Recommendation] = None
    source_note: str = ""
    # Rows read from a paper sheet by OCR: the page they were read from
    # (1-based), the reader's confidence (0-1) and whether
    # GET /api/scan/batches/{id}/rows/{row_id}/snippet has a picture of the
    # row. Null / false for spreadsheet uploads.
    source_page: Optional[int] = None
    source_confidence: Optional[float] = None
    has_snippet: bool = False
    ai_advice: Optional[Dict[str, Any]] = None
    final_status: str
    portal_confirmed: bool
    portal_message: str


class BatchOut(BaseModel):
    id: int
    exam_id: int
    status: str
    original_filename: str
    file_hash: str
    file_size: int
    row_count: int
    notes: str
    column_map: Dict[str, Any] = {}
    uploaded_by_name: str = ""
    approved_by_name: Optional[str] = None
    approved_at: Optional[datetime] = None
    rejected_reason: str = ""
    created_at: datetime
    updated_at: datetime
    course_code: str = ""
    course_name: str = ""
    exam_type: str = ""
    max_marks: int = 0
    counts: Dict[str, int] = {}
    latest_run_id: Optional[int] = None
    dry_run_passed: bool = False
    source_type: str = "sheet"
    ai_insights: Optional[Dict[str, Any]] = None


class ScanStatusOut(BaseModel):
    """GET /api/scan/status."""
    available: bool
    engine: str                   # "ocr" | "claude": what a one-file upload uses now
    max_files: int
    max_file_mb: int
    accepted: List[str]           # file extensions, lower case with the dot
    seconds_per_page: float       # typical reading time of one page on this server


class ScanResultOut(BaseModel):
    """POST /api/scan (and POST /api/ai/scan): the batch made from a paper sheet."""
    batch: BatchOut
    uncertain: int                # rows read with low certainty, held for review
    warnings: List[str] = []
    sheet_title: str = ""
    pages: int                    # pages read across every file
    seconds: float                # time spent reading
    engine: str                   # "ocr" | "claude"


class BatchSummary(BaseModel):
    batch: BatchOut
    ready: int
    review: int
    invalid: int
    skipped: int
    absent: int
    total: int
    roster_total: int
    missing_from_file: List[StudentOut] = []
    blocking_issues: List[str] = []
    can_approve: bool


class RowUpdate(BaseModel):
    marks: Optional[str] = None
    name: Optional[str] = None
    enrollment: Optional[str] = None


class RowResolve(BaseModel):
    action: str = Field(description="accept | assign | skip | absent | unskip")
    student_id: Optional[int] = None


class ApproveRequest(BaseModel):
    confirmation: str


class RejectRequest(BaseModel):
    reason: str


EVENT_STATUSES = ("INFO", "SUCCESS", "WARNING", "FAILED")


class RunCreate(BaseModel):
    mode: str = "dry_run"
    # Job queue (docs/PORTAL_PROFILE_SPEC.md section 5): when every worker is
    # busy, higher priority runs are claimed first.
    priority: int = Field(0, ge=-100, le=100)
    # The queue does not start the run before this moment. Stored as naive
    # UTC like every other timestamp; a value without a zone is read as UTC.
    scheduled_for: Optional[datetime] = None

    @field_validator("scheduled_for")
    @classmethod
    def _to_naive_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


class ExtensionRunCreate(BaseModel):
    portal_url: str = ""


# Longest event message kept. Longer ones are cut, not refused: a refusal
# would make the extension's outbox drop the whole batch of events.
EVENT_MESSAGE_MAX = 4000


class ExtensionEventIn(BaseModel):
    batch_row_id: Optional[int] = None
    action: str = Field(min_length=1, max_length=80)
    status: str = "INFO"
    message: str = ""
    # Idempotency key from the extension's offline queue: a repeated id for
    # the same run is ignored, so replaying the queue never double-counts.
    client_event_id: str = Field("", max_length=64)
    duration_ms: int = Field(0, ge=0)
    attempt: int = Field(1, ge=1)
    meta: Optional[Dict[str, Any]] = None

    @field_validator("status")
    @classmethod
    def _known_status(cls, value: str) -> str:
        status = (value or "INFO").strip().upper()
        if status not in EVENT_STATUSES:
            raise ValueError(f"must be one of {', '.join(EVENT_STATUSES)}")
        return status

    @field_validator("message")
    @classmethod
    def _bounded_message(cls, value: str) -> str:
        value = value or ""
        return value if len(value) <= EVENT_MESSAGE_MAX else value[:EVENT_MESSAGE_MAX - 1] + "…"


class ExtensionEventBatch(BaseModel):
    """Several events in one request (the extension flushes its outbox this way)."""
    events: List[ExtensionEventIn] = Field(min_length=1, max_length=500)


class ExtensionPause(BaseModel):
    reason: str = Field("", max_length=500)


class ExtensionRunFinish(BaseModel):
    status: str = "COMPLETED"
    portal_reference: str = Field("", max_length=80)
    error_message: str = Field("", max_length=2000)


class ExtensionRowOut(BaseModel):
    batch_row_id: int
    enrollment_no: str
    student_name: str
    value: str
    is_absent: bool


class ExtensionPayload(BaseModel):
    batch_id: int
    portal_code: str
    course_code: str
    exam_type: str
    max_marks: int
    run_id: int
    rows: List[ExtensionRowOut]


class AutomationEventOut(BaseModel):
    id: int
    sequence: int
    batch_row_id: Optional[int]
    action: str
    status: str
    message: str
    screenshot: str
    created_at: datetime
    duration_ms: int = 0
    attempt: int = 1
    meta: Optional[Dict[str, Any]] = None


class AutomationRunOut(BaseModel):
    id: int
    batch_id: int
    mode: str
    status: str
    total_rows: int
    processed_rows: int
    success_count: int
    failure_count: int
    skipped_count: int
    portal_reference: str
    error_message: str
    started_at: datetime
    finished_at: Optional[datetime]
    triggered_by_name: str = ""
    # Who started the run: admins, HODs and this user may download its trace / video.
    triggered_by_id: Optional[int] = None
    checkpoint_index: int = 0
    already_done_count: int = 0
    resumed_from_run_id: Optional[int] = None
    can_resume: bool = False
    can_retry: bool = False
    remaining_rows: int = 0
    # Engine telemetry (automation v2)
    channel: str = "engine"
    profile_id: Optional[int] = None
    profile_name: str = ""
    retry_count: int = 0
    heal_count: int = 0
    relogin_count: int = 0
    page_count: int = 0
    duration_ms: int = 0
    avg_row_ms: int = 0
    p95_row_ms: int = 0
    trace_file: str = ""
    video_file: str = ""
    reconciliation: Optional[Dict[str, Any]] = None
    priority: int = 0
    scheduled_for: Optional[datetime] = None
    worker_id: str = ""


class RunPage(BaseModel):
    items: List[AutomationRunOut]
    total: int


class StreamTokenOut(BaseModel):
    """A short-lived credential for GET /api/runs/{id}/stream?st=..."""
    token: str
    expires_in: int     # seconds


class WorkerPoolOut(BaseModel):
    max: int
    busy: int
    queued: int


class OverviewTotals(BaseModel):
    runs: int
    rows_filled: int
    # Share (0-1) of finished runs that completed; null before any finished.
    success_rate: Optional[float]
    heals: int
    retries: int
    relogins: int


class OverviewWindow(BaseModel):
    runs: int
    rows: int


class AutomationOverviewOut(BaseModel):
    workers: WorkerPoolOut
    totals: OverviewTotals
    last_24h: OverviewWindow
    by_status: Dict[str, int]
    recent: List[AutomationRunOut]


class TimelineStep(BaseModel):
    seq: int
    action: str
    duration_ms: int
    status: str


class RunMetricsOut(BaseModel):
    duration_ms: int
    avg_row_ms: int
    p95_row_ms: int
    rows_per_minute: float
    retries: int
    heals: int
    relogins: int
    pages: int
    timeline: List[TimelineStep]


# ------------------------------------------------------------ portal profiles
class ProfileOut(BaseModel):
    id: int
    name: str
    origin: str
    version: int
    is_active: bool
    source: str
    notes: str
    spec: Dict[str, Any]
    heal_stats: Dict[str, Any]
    created_at: Optional[datetime]
    updated_at: Optional[datetime]


PROFILE_NOTES_MAX = 2000


class ProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    origin: str = Field("", max_length=255)
    spec: Dict[str, Any]
    notes: str = Field("", max_length=PROFILE_NOTES_MAX)
    source: str = "manual"


class ProfileUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    origin: Optional[str] = Field(None, max_length=255)
    spec: Optional[Dict[str, Any]] = None
    notes: Optional[str] = Field(None, max_length=PROFILE_NOTES_MAX)


class RecordedProfileIn(BaseModel):
    """A profile captured by the extension's recorder."""
    name: str = Field(min_length=1, max_length=120)
    origin: str = Field("", max_length=255)
    spec: Dict[str, Any]
    notes: str = Field("", max_length=PROFILE_NOTES_MAX)


class ProfileTestStep(BaseModel):
    name: str
    ok: bool
    detail: str


class ProfileTestElement(BaseModel):
    # None: not checkable without changing the portal (e.g. the success page).
    ok: Optional[bool]
    candidate: Optional[str]
    index: Optional[int]
    note: str = ""


class ProfileTestOut(BaseModel):
    ok: bool
    steps: List[ProfileTestStep]
    elements: Dict[str, ProfileTestElement]
    duration_ms: int


class AuditLogOut(BaseModel):
    id: int
    actor_name: str
    action: str
    entity_type: str
    entity_id: str
    summary: str
    before_state: Dict[str, Any] = {}
    after_state: Dict[str, Any] = {}
    created_at: datetime


class SettingsOut(BaseModel):
    values: Dict[str, str]


class SettingsUpdate(BaseModel):
    values: Dict[str, str]


class ReportOut(BaseModel):
    batch: BatchOut
    generated_at: datetime
    institution: str
    department: str
    faculty: str
    approver: Optional[str]
    totals: Dict[str, int]
    runs: List[AutomationRunOut]
    rows: List[BatchRowOut]
    audit_summary: List[AuditLogOut]
