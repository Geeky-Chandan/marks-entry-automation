import { api } from './client'
import type {
  AdminCourse, AdminExam, AdminOverview, AdminStudent, AiColumnMap, AiStatus,
  AppSettings, AuditLog, AutomationEvent, AutomationOverview, AutomationRun, Batch,
  BatchInsights, BatchRow, Branding, BatchSummary, DemoAccount, Exam, PortalProfile,
  PortalTestResult, ProcessingReport, ProfileInput, ProfileTestResult, RosterImportResult,
  RunFleetQuery, RunMetrics, RunMode, RunPage, ScanResult, ScanStatus, StreamToken, Student,
  StudentPage, User,
} from './types'

/* ------------------------------------------------------------- branding */
export async function fetchBranding() {
  const { data } = await api.get<Branding>('/branding')
  return data
}

/* ---------------------------------------------------------------- auth */
export async function login(email: string, password: string) {
  const { data } = await api.post<{ token: string; user: User }>('/auth/login', {
    email, password,
  })
  return data
}

export async function fetchMe() {
  const { data } = await api.get<User>('/auth/me')
  return data
}

export async function fetchDemoAccounts() {
  const { data } = await api.get<DemoAccount[]>('/auth/demo-accounts')
  return data
}

export async function changePassword(currentPassword: string, newPassword: string) {
  const { data } = await api.post<{ token: string; user: User }>('/auth/change-password', {
    current_password: currentPassword, new_password: newPassword,
  })
  return data
}

export async function updateProfile(name: string) {
  const { data } = await api.patch<User>('/auth/me', { name })
  return data
}

/* --------------------------------------------------------- exams/roster */
export async function fetchExams() {
  const { data } = await api.get<Exam[]>('/exams')
  return data
}

export async function fetchRoster(examId: number) {
  const { data } = await api.get<Student[]>(`/exams/${examId}/roster`)
  return data
}

/* -------------------------------------------------------------- batches */
export async function fetchBatches(params?: { status?: string; exam_id?: number }) {
  const { data } = await api.get<Batch[]>('/batches', { params })
  return data
}

export async function fetchBatch(batchId: number) {
  const { data } = await api.get<Batch>(`/batches/${batchId}`)
  return data
}

export interface CreateBatchInput {
  file: File
  examId: number
  columnMap: Record<string, number>
  sheetName?: string
  notes?: string
}

export async function createBatch(input: CreateBatchInput) {
  const form = new FormData()
  form.append('file', input.file)
  form.append('exam_id', String(input.examId))
  form.append('column_map', JSON.stringify(input.columnMap))
  form.append('sheet_name', input.sheetName ?? '')
  form.append('notes', input.notes ?? '')
  const { data } = await api.post<Batch>('/batches', form)
  return data
}

export async function deleteBatch(batchId: number) {
  await api.delete(`/batches/${batchId}`)
}

export async function validateBatch(batchId: number) {
  const { data } = await api.post<Batch>(`/batches/${batchId}/validate`)
  return data
}

export async function matchBatch(batchId: number) {
  const { data } = await api.post<Batch>(`/batches/${batchId}/match`)
  return data
}

export async function fetchRows(
  batchId: number,
  params?: { status?: string; validation?: string; search?: string },
) {
  const { data } = await api.get<BatchRow[]>(`/batches/${batchId}/rows`, { params })
  return data
}

export async function updateRow(
  batchId: number, rowId: number,
  payload: { marks?: string; name?: string; enrollment?: string },
) {
  const { data } = await api.patch<BatchRow>(`/batches/${batchId}/rows/${rowId}`, payload)
  return data
}

export async function resolveRow(
  batchId: number, rowId: number,
  payload: { action: 'accept' | 'assign' | 'skip' | 'absent' | 'unskip'; student_id?: number },
) {
  const { data } = await api.post<BatchRow>(
    `/batches/${batchId}/rows/${rowId}/resolve`, payload,
  )
  return data
}

export async function fetchSummary(batchId: number) {
  const { data } = await api.get<BatchSummary>(`/batches/${batchId}/summary`)
  return data
}

export async function approveBatch(batchId: number, confirmation: string) {
  const { data } = await api.post<Batch>(`/batches/${batchId}/approve`, { confirmation })
  return data
}

export async function rejectBatch(batchId: number, reason: string) {
  const { data } = await api.post<Batch>(`/batches/${batchId}/reject`, { reason })
  return data
}

export async function fetchReport(batchId: number) {
  const { data } = await api.get<ProcessingReport>(`/batches/${batchId}/report`)
  return data
}

/* ----------------------------------------------------------- automation */
export interface StartRunInput {
  mode: Exclude<RunMode, 'extension'>
  /** Higher runs first when several runs wait for a worker. */
  priority?: number
  /** ISO datetime; the queue does not start the run before this moment. */
  scheduledFor?: string
}

export async function startRun(batchId: number, input: StartRunInput) {
  const { data } = await api.post<AutomationRun>(`/batches/${batchId}/runs`, {
    mode: input.mode,
    priority: input.priority ?? 0,
    scheduled_for: input.scheduledFor || undefined,
  })
  return data
}

export async function fetchRuns(batchId: number) {
  const { data } = await api.get<AutomationRun[]>(`/batches/${batchId}/runs`)
  return data
}

/** Every run across all batches, newest first. */
export async function fetchRunFleet(params: RunFleetQuery) {
  const { data } = await api.get<RunPage>('/runs', {
    params: {
      status: params.status || undefined,
      channel: params.channel || undefined,
      limit: params.limit,
      offset: params.offset,
    },
  })
  return data
}

export async function fetchAutomationOverview() {
  const { data } = await api.get<AutomationOverview>('/automation/overview')
  return data
}

export async function fetchRun(runId: number) {
  const { data } = await api.get<AutomationRun>(`/runs/${runId}`)
  return data
}

export async function fetchEvents(runId: number, after = 0) {
  const { data } = await api.get<AutomationEvent[]>(`/runs/${runId}/events`, {
    params: { after },
  })
  return data
}

export async function fetchRunMetrics(runId: number) {
  const { data } = await api.get<RunMetrics>(`/runs/${runId}/metrics`)
  return data
}

/** Re-reads the portal records page; returns the run with the new `reconciliation`. */
export async function reconcileRun(runId: number) {
  const { data } = await api.post<AutomationRun>(`/runs/${runId}/reconcile`, undefined, {
    timeout: 180_000,
  })
  return data
}

export async function resumeRun(runId: number) {
  const { data } = await api.post<AutomationRun>(`/runs/${runId}/resume`)
  return data
}

export async function retryFailedRows(runId: number) {
  const { data } = await api.post<AutomationRun>(`/runs/${runId}/retry-failed`)
  return data
}

export async function cancelRun(runId: number) {
  const { data } = await api.post<AutomationRun>(`/runs/${runId}/cancel`)
  return data
}

/**
 * A short-lived, run-scoped credential for the event stream. EventSource
 * cannot send an Authorization header, so the stream URL carries this token
 * instead of the 12-hour session token (which would end up in proxy logs).
 */
export async function fetchStreamToken(runId: number) {
  const { data } = await api.post<StreamToken>(`/runs/${runId}/stream-token`)
  return data
}

/**
 * URL of the run's Server-Sent Events stream. `after` is the highest event
 * sequence already held, so the server sends only newer events.
 */
export function runStreamUrl(runId: number, streamToken: string, after = 0) {
  const query = new URLSearchParams({ st: streamToken })
  if (after > 0) query.set('after', String(after))
  return `/api/runs/${runId}/stream?${query.toString()}`
}

/**
 * Screenshots contain student names and marks, so the endpoint requires a
 * bearer token. A plain <img src> cannot send one, so the image is fetched
 * through the authenticated client and handed to the browser as a blob URL.
 */
export async function fetchArtifact(runId: number, filename: string) {
  const { data } = await api.get<Blob>(`/runs/${runId}/artifacts/${filename}`, {
    responseType: 'blob',
  })
  return URL.createObjectURL(data)
}

/**
 * Download a protected file. Every export carries marks or portal details, so
 * it is fetched with the bearer token and saved from a blob URL rather than
 * opened as a plain link.
 */
export async function downloadFile(path: string, filename: string, timeout = 60_000) {
  const { data } = await api.get<Blob>(path, { responseType: 'blob', timeout })
  const url = URL.createObjectURL(data)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export async function downloadUnmatchedReport(batchId: number) {
  await downloadFile(`/batches/${batchId}/unmatched-report.csv`,
                     `unmatched-report-batch-${batchId}.csv`)
}

export async function downloadValidationReport(batchId: number) {
  await downloadFile(`/batches/${batchId}/validation-report.csv`,
                     `validation-report-batch-${batchId}.csv`)
}

/** Playwright trace of the run: open with `npx playwright show-trace` or trace.playwright.dev. */
export async function downloadTrace(runId: number) {
  await downloadFile(`/runs/${runId}/trace`, `run-${runId}-trace.zip`, 300_000)
}

export async function downloadVideo(runId: number) {
  await downloadFile(`/runs/${runId}/video`, `run-${runId}.webm`, 300_000)
}

/* ---------------------------------------------------------------- audit */
export async function fetchAudit(params?: Record<string, string | undefined>) {
  const { data } = await api.get<AuditLog[]>('/audit', { params })
  return data
}

export async function fetchAuditActions() {
  const { data } = await api.get<string[]>('/audit/actions')
  return data
}

export function auditExportUrl(params: Record<string, string | undefined>) {
  const query = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value) query.set(key, value)
  })
  return `/api/audit/export.csv?${query.toString()}`
}

/* ------------------------------------------------------------- settings */
export async function fetchSettings() {
  const { data } = await api.get<AppSettings>('/settings')
  return data
}

export async function saveSettings(values: Record<string, string>) {
  const { data } = await api.put<AppSettings>('/settings', { values })
  return data
}

/* ---------------------------------------------------------------- admin */
export async function fetchAdminOverview() {
  const { data } = await api.get<AdminOverview>('/admin/overview')
  return data
}

export async function fetchUsers() {
  const { data } = await api.get<User[]>('/admin/users')
  return data
}

export interface UserInput {
  name: string
  email: string
  role: string
  department?: string
  employee_code?: string
  password?: string
}

export async function createUser(input: UserInput) {
  const { data } = await api.post<{ user: User; temporary_password: string }>(
    '/admin/users', input,
  )
  return data
}

export async function updateUser(
  userId: number,
  patch: Partial<Pick<User, 'name' | 'role' | 'department' | 'employee_code' | 'is_active'>>,
) {
  const { data } = await api.patch<User>(`/admin/users/${userId}`, patch)
  return data
}

export async function resetUserPassword(userId: number) {
  const { data } = await api.post<{ temporary_password: string }>(
    `/admin/users/${userId}/reset-password`,
  )
  return data
}

export async function fetchAdminCourses() {
  const { data } = await api.get<AdminCourse[]>('/admin/courses')
  return data
}

export interface CourseInput {
  code: string
  name: string
  semester: number
  department?: string
  credits?: number
  faculty_id?: number | null
  is_active?: boolean
}

export async function createCourse(input: CourseInput) {
  const { data } = await api.post<AdminCourse>('/admin/courses', input)
  return data
}

export async function updateCourse(courseId: number, patch: Partial<CourseInput>) {
  const { data } = await api.patch<AdminCourse>(`/admin/courses/${courseId}`, patch)
  return data
}

export async function deleteCourse(courseId: number) {
  await api.delete(`/admin/courses/${courseId}`)
}

export async function fetchAdminExams() {
  const { data } = await api.get<AdminExam[]>('/admin/exams')
  return data
}

export interface ExamInput {
  course_id: number
  exam_type: string
  max_marks: number
  academic_year?: string
  portal_code?: string
  is_locked?: boolean
}

export async function createExam(input: ExamInput) {
  const { data } = await api.post<AdminExam>('/admin/exams', input)
  return data
}

export async function updateExam(examId: number, patch: Partial<ExamInput>) {
  const { data } = await api.patch<AdminExam>(`/admin/exams/${examId}`, patch)
  return data
}

export async function deleteExam(examId: number) {
  await api.delete(`/admin/exams/${examId}`)
}

export interface StudentQuery {
  search?: string
  course_id?: number
  status?: 'active' | 'inactive' | 'all'
  page?: number
  page_size?: number
}

export async function fetchStudents(params: StudentQuery) {
  const { data } = await api.get<StudentPage>('/admin/students', { params })
  return data
}

export interface StudentInput {
  enrollment_no: string
  name: string
  semester: number
  section?: string
  programme?: string
  batch_year?: string
  email?: string
  course_ids?: number[]
  is_active?: boolean
}

export async function createStudent(input: StudentInput) {
  const { data } = await api.post<AdminStudent>('/admin/students', input)
  return data
}

export async function updateStudent(studentId: number, patch: Partial<StudentInput>) {
  const { data } = await api.patch<AdminStudent>(`/admin/students/${studentId}`, patch)
  return data
}

export async function deleteStudent(studentId: number) {
  const { data } = await api.delete<{ outcome: 'deleted' | 'deactivated' }>(
    `/admin/students/${studentId}`,
  )
  return data
}

export interface RosterImportInput {
  file: File
  courseIds: number[]
  defaultSemester?: number
  updateExisting?: boolean
  deactivateMissing?: boolean
  dryRun: boolean
}

export async function importRoster(input: RosterImportInput) {
  const form = new FormData()
  form.append('file', input.file)
  form.append('course_ids', input.courseIds.join(','))
  form.append('default_semester', String(input.defaultSemester ?? 0))
  form.append('update_existing', String(input.updateExisting ?? true))
  form.append('deactivate_missing', String(input.deactivateMissing ?? false))
  form.append('dry_run', String(input.dryRun))
  const { data } = await api.post<RosterImportResult>('/admin/students/import', form)
  return data
}

export async function enrollStudents(
  courseId: number,
  payload: { student_ids?: number[]; semester?: number; section?: string },
) {
  const { data } = await api.post<{ added: number; total: number }>(
    `/admin/courses/${courseId}/enrollments`, payload,
  )
  return data
}

export async function unenrollStudents(courseId: number, studentIds: number[]) {
  const { data } = await api.post<{ removed: number; total: number }>(
    `/admin/courses/${courseId}/enrollments/remove`, { student_ids: studentIds },
  )
  return data
}

export interface InstitutionInput {
  name: string
  short_name: string
  campus: string
  department: string
  academic_year: string
  website?: string
}

export async function updateInstitution(input: InstitutionInput) {
  const { data } = await api.put<Branding>('/admin/institution', input)
  return data
}

export async function uploadLogo(file: File) {
  const form = new FormData()
  form.append('file', file)
  const { data } = await api.post<Branding>('/admin/institution/logo', form)
  return data
}

/* ------------------------------------------------------------------- AI */
export async function fetchAiStatus() {
  const { data } = await api.get<AiStatus>('/ai/status')
  return data
}

export async function aiColumnMap(rows: string[][], examId?: number) {
  const { data } = await api.post<AiColumnMap>('/ai/column-map', {
    rows: rows.slice(0, 15).map((row) => row.slice(0, 25).map((cell) => String(cell ?? ''))),
    exam_id: examId,
  })
  return data
}

export async function aiRowAdvice(batchId: number, rowId: number) {
  const { data } = await api.post<BatchRow>(
    `/ai/batches/${batchId}/rows/${rowId}/advice`, undefined, { timeout: 120_000 },
  )
  return data
}

export async function aiBatchInsights(batchId: number) {
  const { data } = await api.post<BatchInsights>(
    `/ai/batches/${batchId}/insights`, undefined, { timeout: 180_000 },
  )
  return data
}

/* --------------------------------------------------------- paper sheets */
/** How long the page waits for a paper sheet to be read (the server's own limit). */
export const SCAN_TIMEOUT_MS = 300_000

export async function fetchScanStatus() {
  const { data } = await api.get<ScanStatus>('/scan/status')
  return data
}

/**
 * Photos, scans or PDFs of one paper mark sheet, in page order, read on the
 * server into a new batch. Every file goes under the repeated `files` field.
 */
export async function scanSheet(input: { files: File[]; examId: number; notes?: string }) {
  const form = new FormData()
  input.files.forEach((file) => form.append('files', file, file.name))
  form.append('exam_id', String(input.examId))
  form.append('notes', input.notes ?? '')
  const { data } = await api.post<ScanResult>('/scan', form, { timeout: SCAN_TIMEOUT_MS })
  return data
}

/**
 * The row cut out of the flattened page it was read from (PNG). It shows a
 * student's handwriting and marks, so like the run screenshots it needs the
 * bearer token and comes back as a Blob for an object URL.
 */
export async function fetchRowSnippet(batchId: number, rowId: number) {
  const { data } = await api.get<Blob>(
    `/scan/batches/${batchId}/rows/${rowId}/snippet`, { responseType: 'blob' },
  )
  return data
}

/* --------------------------------------------------------------- portal */
export async function testPortal() {
  const { data } = await api.post<PortalTestResult>('/portal/test', undefined, {
    timeout: 120_000,
  })
  return data
}

export async function syncMockPortal() {
  const { data } = await api.post<{ sheets: number; students: number }>('/portal/sync-mock')
  return data
}

/* ------------------------------------------------------ portal profiles */
export async function fetchProfiles() {
  const { data } = await api.get<PortalProfile[]>('/portal/profiles')
  return data
}

export async function fetchActiveProfile() {
  const { data } = await api.get<PortalProfile>('/portal/profiles/active')
  return data
}

export async function fetchProfile(profileId: number) {
  const { data } = await api.get<PortalProfile>(`/portal/profiles/${profileId}`)
  return data
}

export async function createProfile(input: ProfileInput) {
  const { data } = await api.post<PortalProfile>('/portal/profiles', input)
  return data
}

/** Partial update; the server bumps `version` when the spec changes. */
export async function updatePortalProfile(profileId: number, patch: Partial<ProfileInput>) {
  const { data } = await api.patch<PortalProfile>(`/portal/profiles/${profileId}`, patch)
  return data
}

export async function activateProfile(profileId: number) {
  const { data } = await api.post<PortalProfile>(`/portal/profiles/${profileId}/activate`)
  return data
}

export async function deleteProfile(profileId: number) {
  await api.delete(`/portal/profiles/${profileId}`)
}

/** Signs in with Playwright and resolves every element of the profile on a real sheet. */
export async function testProfile(profileId: number) {
  const { data } = await api.post<ProfileTestResult>(
    `/portal/profiles/${profileId}/test`, undefined, { timeout: 180_000 },
  )
  return data
}

export async function exportProfile(profile: Pick<PortalProfile, 'id' | 'name' | 'version'>) {
  const slug = profile.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')
  await downloadFile(`/portal/profiles/${profile.id}/export`,
                     `${slug || 'portal-profile'}-v${profile.version}.json`)
}
