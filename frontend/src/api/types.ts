export interface Branding {
  name: string
  short_name: string
  campus: string
  department: string
  logo: string
  logo_url: string
  academic_year: string
  website: string
  demo_mode: boolean
}

export interface DemoAccount {
  label: string
  email: string
  password: string
}

export interface User {
  id: number
  name: string
  email: string
  role: string
  department: string
  employee_code: string
  is_active: boolean
  must_change_password: boolean
  last_login_at: string | null
}

export type Role = 'faculty' | 'hod' | 'admin'

export const ROLE_LABELS: Record<string, string> = {
  faculty: 'Faculty',
  hod: 'Head of Department',
  admin: 'Exam cell admin',
}

export interface Course {
  id: number
  code: string
  name: string
  semester: number
  department: string
  credits: number
  faculty_id: number | null
  is_active: boolean
}

export interface Exam {
  id: number
  exam_type: string
  max_marks: number
  academic_year: string
  portal_code: string
  is_locked: boolean
  course: Course
  student_count: number
}

export interface Student {
  id: number
  enrollment_no: string
  name: string
  semester: number
  section: string
  programme: string
  batch_year: string
  email: string
  is_active: boolean
}

export interface Issue {
  code: string
  severity: 'error' | 'warning'
  message: string
  field: string
}

export interface MatchCandidate {
  student_id: number
  enrollment_no: string
  name: string
  score: number
  reason: string
}

export type RowStatus =
  | 'PENDING' | 'READY' | 'REVIEW' | 'INVALID'
  | 'SKIPPED' | 'ABSENT' | 'SUBMITTED' | 'FAILED'

export interface Recommendation {
  headline: string
  action: 'accept' | 'review' | 'manual' | 'resolved' | string
  student_id: number | null
  confidence: number
  name_confidence: number
  method: string
  signals: string[]
  cautions: string[]
  alternatives: MatchCandidate[]
  advisory: string
}

export interface BatchRow {
  id: number
  row_number: number
  raw_enrollment: string
  raw_name: string
  raw_marks: string
  parsed_marks: number | null
  is_absent: boolean
  validation_status: 'VALID' | 'WARNING' | 'ERROR'
  issues: Issue[]
  matched_student_id: number | null
  matched_enrollment: string | null
  matched_name: string | null
  match_method: string
  match_score: number
  name_score: number
  candidates: MatchCandidate[]
  recommendation: Recommendation | null
  /** Why a value read from a paper sheet is uncertain ('' when it was read clearly). */
  source_note: string
  /** Page (1-based) of the paper sheet the row was read from; null for spreadsheets. */
  source_page: number | null
  /** How sure the reader was of this row (0-1, or a percentage); null for spreadsheets. */
  source_confidence: number | null
  /** A picture of the row on the paper sheet can be fetched (scan snippet endpoint). */
  has_snippet: boolean
  ai_advice: AiAdvice | null
  final_status: RowStatus
  portal_confirmed: boolean
  portal_message: string
}

export type BatchStatus =
  | 'UPLOADED' | 'VALIDATED' | 'MATCHED' | 'APPROVED'
  | 'DRY_RUN_PASSED' | 'SUBMITTING' | 'COMPLETED'
  | 'PARTIALLY_FAILED' | 'REJECTED'

export interface BatchCounts {
  total: number
  ready: number
  review: number
  invalid: number
  skipped: number
  absent: number
  submitted: number
  failed: number
  pending: number
  warnings: number
  errors: number
  anomalies: number
}

export interface Batch {
  id: number
  exam_id: number
  status: BatchStatus
  original_filename: string
  file_hash: string
  file_size: number
  row_count: number
  notes: string
  column_map: Record<string, number>
  uploaded_by_name: string
  approved_by_name: string | null
  approved_at: string | null
  rejected_reason: string
  created_at: string
  updated_at: string
  course_code: string
  course_name: string
  exam_type: string
  max_marks: number
  counts: BatchCounts
  latest_run_id: number | null
  dry_run_passed: boolean
  source_type: BatchSourceType
  ai_insights: BatchInsights | null
}

/**
 * Where a batch's rows came from: an Excel/CSV upload ("sheet"), photos or
 * PDFs of a paper sheet read on the server ("ocr_scan"), or a scan read by
 * the optional Claude service in older batches ("ai_scan").
 */
export type BatchSourceType = 'sheet' | 'ocr_scan' | 'ai_scan'

export interface BatchSummary {
  batch: Batch
  ready: number
  review: number
  invalid: number
  skipped: number
  absent: number
  total: number
  roster_total: number
  missing_from_file: Student[]
  blocking_issues: string[]
  can_approve: boolean
}

/* ----------------------------------------------------------- automation */
export type RunMode = 'dry_run' | 'live' | 'extension'

export type RunStatus =
  | 'QUEUED' | 'RUNNING' | 'PAUSED'
  | 'COMPLETED' | 'FAILED' | 'CANCELLED' | 'PARTIAL' | 'INTERRUPTED'

/** Statuses in which a run can still change; mirrors RunStatus.ACTIVE on the server. */
export const ACTIVE_RUN_STATUSES: readonly RunStatus[] = ['QUEUED', 'RUNNING', 'PAUSED']

export const RUN_STATUSES: readonly RunStatus[] = [
  'QUEUED', 'RUNNING', 'PAUSED', 'COMPLETED', 'PARTIAL', 'FAILED', 'CANCELLED', 'INTERRUPTED',
]

export function isRunActive(status: string | undefined): boolean {
  return ACTIVE_RUN_STATUSES.includes(status as RunStatus)
}

/** "engine" = server-side Playwright worker, "extension" = the Chrome extension. */
export type RunChannel = 'engine' | 'extension'

export interface ReconciliationMismatch {
  enrollment: string
  expected: string
  found: string
}

/**
 * Result of re-reading the portal records page after a live submit, exactly
 * as runner._reconcile stores it on `run.reconciliation`.
 */
export interface Reconciliation {
  checked: number
  matched: number
  mismatched: ReconciliationMismatch[]
  /** Enrollment numbers the records page did not list at all. */
  missing: string[]
  /** When the read-back ran (naive UTC ISO, like every API timestamp). */
  at: string
}

export interface AutomationRun {
  id: number
  batch_id: number
  mode: RunMode
  status: RunStatus
  total_rows: number
  processed_rows: number
  success_count: number
  failure_count: number
  skipped_count: number
  portal_reference: string
  error_message: string
  started_at: string
  finished_at: string | null
  triggered_by_name: string
  /** Who started the run; with admins and HODs, the only one who may download its trace / video. */
  triggered_by_id: number | null
  checkpoint_index: number
  already_done_count: number
  resumed_from_run_id: number | null
  can_resume: boolean
  can_retry: boolean
  remaining_rows: number
  // Engine telemetry (contract v2, section 3.2)
  channel: RunChannel
  profile_id: number | null
  profile_name: string
  retry_count: number
  heal_count: number
  relogin_count: number
  page_count: number
  duration_ms: number
  avg_row_ms: number
  p95_row_ms: number
  trace_file: string
  video_file: string
  reconciliation: Reconciliation | null
  priority: number
  scheduled_for: string | null
  worker_id: string
}

export interface AutomationEvent {
  id: number
  sequence: number
  batch_row_id: number | null
  action: string
  status: 'INFO' | 'SUCCESS' | 'WARNING' | 'FAILED'
  message: string
  screenshot: string
  created_at: string
  duration_ms: number
  attempt: number
  /** Action-specific detail, e.g. `{element, candidate, index}` on `locator.healed`. */
  meta: Record<string, unknown> | null
}

export interface RunPage {
  items: AutomationRun[]
  total: number
}

export interface RunFleetQuery {
  status?: string
  channel?: string
  limit?: number
  offset?: number
}

export interface AutomationOverview {
  workers: { max: number; busy: number; queued: number }
  totals: {
    runs: number
    rows_filled: number
    /** Share (0-1) of finished runs that completed; null before any run finished. */
    success_rate: number | null
    heals: number
    retries: number
    relogins: number
  }
  last_24h: { runs: number; rows: number }
  by_status: Partial<Record<RunStatus, number>>
  recent: AutomationRun[]
}

/** POST /runs/{id}/stream-token: a short-lived credential for the SSE URL. */
export interface StreamToken {
  token: string
  /** Seconds until the token stops being accepted. */
  expires_in: number
}

export interface RunTimelineStep {
  seq: number
  action: string
  duration_ms: number
  status: string
}

export interface RunMetrics {
  duration_ms: number
  avg_row_ms: number
  p95_row_ms: number
  rows_per_minute: number
  retries: number
  heals: number
  relogins: number
  pages: number
  timeline: RunTimelineStep[]
}

export interface AuditLog {
  id: number
  actor_name: string
  action: string
  entity_type: string
  entity_id: string
  summary: string
  before_state: Record<string, unknown>
  after_state: Record<string, unknown>
  created_at: string
}

export interface ProcessingReport {
  batch: Batch
  generated_at: string
  institution: string
  department: string
  faculty: string
  approver: string | null
  totals: BatchCounts
  runs: AutomationRun[]
  rows: BatchRow[]
  audit_summary: AuditLog[]
}

export interface AppSettings {
  values: Record<string, string>
}

/* --------------------------------------------------------------- admin */
export interface AdminOverview {
  users: number
  courses: number
  exams: number
  students: number
  inactive_students: number
  enrollments: number
  batches: number
}

export interface AdminCourse extends Course {
  student_count: number
  exam_count: number
  faculty_name: string | null
}

export interface AdminExam {
  id: number
  course_id: number
  exam_type: string
  max_marks: number
  academic_year: string
  portal_code: string
  is_locked: boolean
  course: Course
  student_count: number
  batch_count: number
}

export interface AdminStudent extends Student {
  course_codes: string[]
}

export interface StudentPage {
  items: AdminStudent[]
  total: number
  page: number
  page_size: number
}

export interface RosterImportResult {
  dry_run: boolean
  rows: number
  created: number
  updated: number
  unchanged: number
  enrolled: number
  deactivated: number
  errors: string[]
  column_map: Record<string, number>
  headers: string[]
  preview: {
    row_number: number
    enrollment_no: string
    name: string
    semester: number | null
    section: string
    programme: string
    batch_year: string
    email: string
    courses: string[]
  }[]
}

/* ------------------------------------------------------------------ AI */
export interface AiStatus {
  available: boolean
  enabled: boolean
  sdk_installed: boolean
  credentials: boolean
  model: string
  reason: string
}

export interface AiAdvice {
  action: 'accept' | 'assign' | 'skip' | 'absent' | 'review'
  student_id: number | null
  confidence: number
  reasoning: string
  marks_comment: string
  generated_at: string
  model: string
}

export interface BatchInsights {
  headline: string
  summary: string
  risks: string[]
  statistics_comment: string
  recommended_actions: string[]
  ready_for_approval: boolean
  generated_at: string
  model: string
}

export interface AiColumnMap {
  header_row_index: number
  column_map: Record<string, number>
  confidence: number
  notes: string
}

/* ------------------------------------------------------- paper sheets */
/** "ocr": the offline reader on this server; "claude": the optional Claude service. */
export type ScanEngine = 'ocr' | 'claude'

/** POST /api/scan (and its alias POST /api/ai/scan): the batch made from the paper sheet. */
export interface ScanResult {
  batch: Batch
  /** Rows read with low certainty; they are held for review against the paper. */
  uncertain: number
  warnings: string[]
  sheet_title: string
  /** Pages read across every file. */
  pages: number
  /** Time the server spent reading. */
  seconds: number
  engine: ScanEngine
}

/** GET /api/scan/status. */
export interface ScanStatus {
  available: boolean
  engine: ScanEngine
  max_files: number
  max_file_mb: number
  /** Accepted file extensions, lower case with the dot (".jpg"). */
  accepted: string[]
  /** Typical reading time of one page on this server. */
  seconds_per_page: number
}

/* -------------------------------------------------------------- portal */
export interface PortalTestResult {
  ok: boolean
  steps: { step: string; ok: boolean; detail: string }[]
  sheet_codes: string[]
  coverage: { exam_id: number; label: string; portal_code: string; found: boolean }[]
  elapsed_ms: number
  /** Element check of the active profile (same shape as a profile test). */
  elements: Record<string, ProfileTestElement>
  profile: { id: number; name: string; version: number }
}

/* ------------------------------------------------------ portal profiles */
export type ProfileSource = 'builtin' | 'recorder' | 'manual' | 'import'

/** The JSON document of docs/PORTAL_PROFILE_SPEC.md section 1. */
export interface PortalProfileSpec {
  schema: number
  name?: string
  origin?: string
  paths: Record<string, string>
  /** Element key -> ordered locator candidates; the first that resolves wins. */
  elements: Record<string, string[]>
  flow?: {
    pagination?: string
    absent_value?: string
    max_pages?: number
    [key: string]: unknown
  }
  [key: string]: unknown
}

/** One locator Claude proposed after every candidate of an element failed. */
export interface AiLocatorSuggestion {
  candidate: string
  /** When it was proposed (UTC ISO). */
  at?: string
  /** The run that asked for it. */
  run_id?: number
}

/**
 * `{element_key: {candidate: hits}}`, as runner._on_heal and
 * profiles.record_heals write it: how often each locator candidate was used
 * as a heal, at most once per element per page load. A first candidate
 * resolving normally is not counted. A locator Claude found after every
 * candidate failed is counted the same way under its element, so it appears
 * as a hit on a candidate the spec does not list.
 *
 * `_ai_suggestions` (`{element_key: AiLocatorSuggestion[]}`) is the reserved
 * place for AI proposals with their provenance; the backend does not write
 * it yet, and the UI shows it when present. Other keys starting with `_` are
 * reserved too. Read it through lib/profiles.ts (`unlistedCandidates`,
 * `aiSuggestions`, `healTotal`), which tolerate older shapes.
 */
export type HealStats = Record<string, unknown>

export interface PortalProfile {
  id: number
  name: string
  origin: string
  version: number
  is_active: boolean
  source: ProfileSource
  notes: string
  spec: PortalProfileSpec
  heal_stats: HealStats
  created_at: string | null
  updated_at: string | null
}

export interface ProfileInput {
  name: string
  origin?: string
  spec: PortalProfileSpec
  notes?: string
  source?: ProfileSource
}

export interface ProfileTestElement {
  /** `null` when the element was not checked (e.g. only shown later in the flow). */
  ok: boolean | null
  /**
   * The candidate that resolved, as written in the spec the engine ran with.
   * That is the profile's own list with any legacy `portal_selectors`
   * overrides prepended, so `index` can be offset from the profile's list.
   */
  candidate: string | null
  index: number | null
  note: string
}

export interface ProfileTestResult {
  ok: boolean
  steps: { name: string; ok: boolean; detail: string }[]
  elements: Record<string, ProfileTestElement>
  duration_ms: number
}
