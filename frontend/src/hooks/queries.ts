import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import * as api from '../api/endpoints'
import { errorMessage } from '../api/client'
import { ACTIVE_RUN_STATUSES, isRunActive } from '../api/types'
import type { AutomationEvent, PortalProfile, ProfileInput, RunFleetQuery } from '../api/types'
import { pollNewEvents } from '../lib/runStream'
import { useUiStore } from '../stores/uiStore'

export const keys = {
  exams: ['exams'] as const,
  roster: (examId: number) => ['roster', examId] as const,
  batches: (params?: Record<string, unknown>) => ['batches', params ?? {}] as const,
  batch: (id: number) => ['batch', id] as const,
  summary: (id: number) => ['summary', id] as const,
  rows: (id: number, filters?: Record<string, unknown>) => ['rows', id, filters ?? {}] as const,
  runs: (id: number) => ['runs', id] as const,
  run: (id: number) => ['run', id] as const,
  events: (id: number) => ['events', id] as const,
  report: (id: number) => ['report', id] as const,
  audit: (params?: Record<string, unknown>) => ['audit', params ?? {}] as const,
  auditActions: ['audit-actions'] as const,
  settings: ['settings'] as const,
  branding: ['branding'] as const,
  demoAccounts: ['demo-accounts'] as const,
  adminOverview: ['admin', 'overview'] as const,
  users: ['admin', 'users'] as const,
  adminCourses: ['admin', 'courses'] as const,
  adminExams: ['admin', 'exams'] as const,
  students: (params?: Record<string, unknown>) => ['admin', 'students', params ?? {}] as const,
  aiStatus: ['ai-status'] as const,
  runFleet: (params: RunFleetQuery) => ['run-fleet', params] as const,
  automationOverview: ['automation-overview'] as const,
  metrics: (id: number) => ['metrics', id] as const,
  profiles: ['profiles'] as const,
  activeProfile: ['profiles', 'active'] as const,
  profile: (id: number) => ['profiles', 'detail', id] as const,
  scanStatus: ['scan-status'] as const,
  snippet: (batchId: number, rowId: number) => ['snippet', batchId, rowId] as const,
}

/** Refresh everything that depends on one batch after a mutation. */
function useBatchInvalidator() {
  const queryClient = useQueryClient()
  return (batchId: number) => {
    void queryClient.invalidateQueries({ queryKey: keys.batch(batchId) })
    void queryClient.invalidateQueries({ queryKey: keys.summary(batchId) })
    void queryClient.invalidateQueries({ queryKey: ['rows', batchId] })
    void queryClient.invalidateQueries({ queryKey: ['batches'] })
    void queryClient.invalidateQueries({ queryKey: keys.runs(batchId) })
    void queryClient.invalidateQueries({ queryKey: ['audit'] })
  }
}

export function useToast() {
  return useUiStore((state) => state.pushToast)
}

/* ------------------------------------------------------------- queries */
export function useExams() {
  return useQuery({ queryKey: keys.exams, queryFn: api.fetchExams, staleTime: 300_000 })
}

export function useRoster(examId?: number) {
  return useQuery({
    queryKey: keys.roster(examId ?? 0),
    queryFn: () => api.fetchRoster(examId as number),
    enabled: Boolean(examId),
    staleTime: 300_000,
  })
}

export function useBatches(params?: { status?: string; exam_id?: number }) {
  return useQuery({
    queryKey: keys.batches(params),
    queryFn: () => api.fetchBatches(params),
    refetchInterval: 15_000,
  })
}

export function useBatch(batchId?: number) {
  return useQuery({
    queryKey: keys.batch(batchId ?? 0),
    queryFn: () => api.fetchBatch(batchId as number),
    enabled: Boolean(batchId),
  })
}

export function useSummary(batchId?: number) {
  return useQuery({
    queryKey: keys.summary(batchId ?? 0),
    queryFn: () => api.fetchSummary(batchId as number),
    enabled: Boolean(batchId),
  })
}

export function useRows(
  batchId?: number,
  filters?: { status?: string; validation?: string; search?: string },
) {
  return useQuery({
    queryKey: keys.rows(batchId ?? 0, filters),
    queryFn: () => api.fetchRows(batchId as number, filters),
    enabled: Boolean(batchId),
  })
}

export function useRuns(batchId?: number) {
  return useQuery({
    queryKey: keys.runs(batchId ?? 0),
    queryFn: () => api.fetchRuns(batchId as number),
    enabled: Boolean(batchId),
  })
}

/**
 * One run. While it is active the query polls every `pollMs` (1 s by default);
 * pass a longer interval when a live stream is already pushing updates.
 */
export function useRun(runId?: number, pollMs = 1000) {
  return useQuery({
    queryKey: keys.run(runId ?? 0),
    queryFn: () => api.fetchRun(runId as number),
    enabled: Boolean(runId),
    refetchInterval: (query) => (isRunActive(query.state.data?.status) ? pollMs : false),
  })
}

/**
 * The run's event log, kept in sequence order. Only the first load fetches
 * the whole log: every later fetch (poll, invalidation) asks for events
 * after the last cached sequence and merges them in. The merge goes into the
 * cache as it is when the response arrives, not as it was when the request
 * left, so events the live stream wrote meanwhile are never dropped.
 * `pollMs` is used only while the run is live.
 */
export function useRunEvents(runId?: number, live = false, pollMs = 1000) {
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: keys.events(runId ?? 0),
    queryFn: () => pollNewEvents(
      () => queryClient.getQueryData<AutomationEvent[]>(keys.events(runId as number)),
      (after) => api.fetchEvents(runId as number, after),
    ),
    enabled: Boolean(runId),
    refetchInterval: live ? pollMs : false,
  })
}

/**
 * Latency figures of a run. Fetched when `enabled` (the run page enables it
 * once the run has finished, when the figures are final); a live run derives
 * its timeline and pace from the streamed events and the run itself.
 */
export function useRunMetrics(runId?: number, enabled = true) {
  return useQuery({
    queryKey: keys.metrics(runId ?? 0),
    queryFn: () => api.fetchRunMetrics(runId as number),
    enabled: Boolean(runId) && enabled,
    retry: false,
  })
}

/** Runs that are queued, running or paused (any batch); refreshes every 15 s. */
export function useActiveRuns(enabled = true) {
  return useQuery({
    queryKey: keys.runFleet({ status: ACTIVE_RUN_STATUSES.join(','), limit: 200 }),
    queryFn: () => api.fetchRunFleet({ status: ACTIVE_RUN_STATUSES.join(','), limit: 200 }),
    enabled,
    refetchInterval: 15_000,
  })
}

/** All runs across batches for the automation console; refreshes every 3 s. */
export function useRunFleet(params: RunFleetQuery) {
  return useQuery({
    queryKey: keys.runFleet(params),
    queryFn: () => api.fetchRunFleet(params),
    refetchInterval: 3000,
    placeholderData: (previous) => previous,
  })
}

export function useAutomationOverview(refetchMs = 3000) {
  return useQuery({
    queryKey: keys.automationOverview,
    queryFn: api.fetchAutomationOverview,
    refetchInterval: refetchMs,
  })
}

export function useProfiles() {
  return useQuery({ queryKey: keys.profiles, queryFn: api.fetchProfiles })
}

export function useActiveProfile(enabled = true) {
  return useQuery({
    queryKey: keys.activeProfile,
    queryFn: api.fetchActiveProfile,
    enabled,
    staleTime: 60_000,
    retry: false,
  })
}

export function useProfile(profileId?: number | null) {
  return useQuery({
    queryKey: keys.profile(profileId ?? 0),
    queryFn: () => api.fetchProfile(profileId as number),
    enabled: Boolean(profileId),
    staleTime: 60_000,
    retry: false,
  })
}

export function useReport(batchId?: number) {
  return useQuery({
    queryKey: keys.report(batchId ?? 0),
    queryFn: () => api.fetchReport(batchId as number),
    enabled: Boolean(batchId),
  })
}

export function useAudit(params: Record<string, string | undefined>) {
  return useQuery({ queryKey: keys.audit(params), queryFn: () => api.fetchAudit(params) })
}

export function useAuditActions() {
  return useQuery({
    queryKey: keys.auditActions,
    queryFn: api.fetchAuditActions,
    staleTime: 120_000,
  })
}

export function useBranding() {
  return useQuery({
    queryKey: keys.branding,
    queryFn: api.fetchBranding,
    staleTime: Infinity,
  })
}

export function useSettings() {
  return useQuery({ queryKey: keys.settings, queryFn: api.fetchSettings })
}

export function useDemoAccounts() {
  return useQuery({ queryKey: keys.demoAccounts, queryFn: api.fetchDemoAccounts, staleTime: Infinity })
}

export function useAdminOverview() {
  return useQuery({ queryKey: keys.adminOverview, queryFn: api.fetchAdminOverview })
}

export function useUsers(enabled = true) {
  return useQuery({ queryKey: keys.users, queryFn: api.fetchUsers, enabled })
}

export function useAdminCourses() {
  return useQuery({ queryKey: keys.adminCourses, queryFn: api.fetchAdminCourses })
}

export function useAdminExams() {
  return useQuery({ queryKey: keys.adminExams, queryFn: api.fetchAdminExams })
}

export function useStudents(params: api.StudentQuery) {
  return useQuery({
    queryKey: keys.students(params as Record<string, unknown>),
    queryFn: () => api.fetchStudents(params),
    placeholderData: (previous) => previous,
  })
}

export function useAiStatus() {
  return useQuery({ queryKey: keys.aiStatus, queryFn: api.fetchAiStatus, staleTime: 60_000 })
}

/** Limits and pace of the paper-sheet reader; the upload page falls back to defaults without it. */
export function useScanStatus() {
  return useQuery({
    queryKey: keys.scanStatus,
    queryFn: api.fetchScanStatus,
    staleTime: 300_000,
    retry: false,
  })
}

/**
 * The picture of one row on the paper sheet, as a Blob. Fetched only while
 * `enabled` (the row is on screen or opened). The crop never changes, so it
 * is not fetched again while shown and stays cached two minutes after; each
 * viewer makes, and revokes, its own object URL from it.
 */
export function useRowSnippet(batchId: number, rowId: number, enabled: boolean) {
  return useQuery({
    queryKey: keys.snippet(batchId, rowId),
    queryFn: () => api.fetchRowSnippet(batchId, rowId),
    enabled: enabled && batchId > 0 && rowId > 0,
    staleTime: Infinity,
    gcTime: 120_000,
    retry: false,
  })
}

/**
 * Mutation for master-data screens: refreshes every admin list, the exam
 * picker and the audit log, and reports success or the API's message.
 */
export function useAdminMutation<TInput, TResult>(
  fn: (input: TInput) => Promise<TResult>,
  success?: string | ((result: TResult) => string),
) {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: fn,
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ['admin'] })
      void queryClient.invalidateQueries({ queryKey: keys.exams })
      void queryClient.invalidateQueries({ queryKey: ['roster'] })
      void queryClient.invalidateQueries({ queryKey: ['audit'] })
      void queryClient.invalidateQueries({ queryKey: keys.branding })
      if (success) toast('success', typeof success === 'function' ? success(result) : success)
    },
    onError: (error) => toast('error', errorMessage(error)),
  })
}

/* ----------------------------------------------------------- mutations */
export function useCreateBatch() {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: api.createBatch,
    onSuccess: (batch) => {
      invalidate(batch.id)
      toast('success', `Uploaded ${batch.original_filename} with ${batch.row_count} rows.`)
    },
    onError: (error) => toast('error', errorMessage(error, 'Upload failed.')),
  })
}

/** Read a paper sheet into a new batch. Errors are shown by the upload page, not toasted. */
export function useScanSheet() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: api.scanSheet,
    onSuccess: (result) => {
      queryClient.setQueryData(keys.batch(result.batch.id), result.batch)
      void queryClient.invalidateQueries({ queryKey: ['batches'] })
      void queryClient.invalidateQueries({ queryKey: ['audit'] })
    },
  })
}

export function useValidateBatch() {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: api.validateBatch,
    onSuccess: (batch) => invalidate(batch.id),
    onError: (error) => toast('error', errorMessage(error, 'Validation failed.')),
  })
}

export function useMatchBatch() {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: api.matchBatch,
    onSuccess: (batch) => invalidate(batch.id),
    onError: (error) => toast('error', errorMessage(error, 'Matching failed.')),
  })
}

export function useUpdateRow(batchId: number) {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (input: {
      rowId: number
      payload: { marks?: string; name?: string; enrollment?: string }
    }) => api.updateRow(batchId, input.rowId, input.payload),
    onSuccess: () => {
      invalidate(batchId)
      toast('success', 'Record updated.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not update that record.')),
  })
}

export function useResolveRow(batchId: number) {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (input: {
      rowId: number
      action: 'accept' | 'assign' | 'skip' | 'absent' | 'unskip'
      studentId?: number
    }) => api.resolveRow(batchId, input.rowId, {
      action: input.action, student_id: input.studentId,
    }),
    onSuccess: () => invalidate(batchId),
    onError: (error) => toast('error', errorMessage(error, 'Could not resolve that record.')),
  })
}

export function useApproveBatch(batchId: number) {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (confirmation: string) => api.approveBatch(batchId, confirmation),
    onSuccess: () => {
      invalidate(batchId)
      toast('success', 'Batch approved and locked for submission.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Approval failed.')),
  })
}

export function useRejectBatch(batchId: number) {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (reason: string) => api.rejectBatch(batchId, reason),
    onSuccess: () => {
      invalidate(batchId)
      toast('info', 'Batch rejected.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not reject the batch.')),
  })
}

export function useDeleteBatch() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.deleteBatch,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['batches'] })
      toast('info', 'Batch deleted.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not delete that batch.')),
  })
}

export function useStartRun(batchId: number) {
  const invalidate = useBatchInvalidator()
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: (input: api.StartRunInput) => api.startRun(batchId, input),
    onSuccess: () => {
      invalidate(batchId)
      void queryClient.invalidateQueries({ queryKey: keys.automationOverview })
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not start the run.')),
  })
}

export function useResumeRun() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.resumeRun,
    onSuccess: (run) => {
      void queryClient.invalidateQueries({ queryKey: keys.runs(run.batch_id) })
      void queryClient.invalidateQueries({ queryKey: keys.batch(run.batch_id) })
      toast('info', `Resumed as run #${run.id} — ${run.total_rows} record(s) left.`)
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not resume that run.')),
  })
}

export function useRetryFailed() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.retryFailedRows,
    onSuccess: (run) => {
      void queryClient.invalidateQueries({ queryKey: keys.runs(run.batch_id) })
      void queryClient.invalidateQueries({ queryKey: keys.batch(run.batch_id) })
      void queryClient.invalidateQueries({ queryKey: ['rows', run.batch_id] })
      toast('info', `Retrying ${run.total_rows} failed record(s) as run #${run.id}.`)
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not retry those records.')),
  })
}

export function useUnmatchedReport() {
  const toast = useToast()
  return useMutation({
    mutationFn: api.downloadUnmatchedReport,
    onSuccess: () => toast('success', 'Unmatched-record report downloaded.'),
    onError: (error) =>
      toast('error', errorMessage(error, 'Could not build the unmatched report.')),
  })
}

export function useValidationReport() {
  const toast = useToast()
  return useMutation({
    mutationFn: api.downloadValidationReport,
    onSuccess: () => toast('success', 'Validation report downloaded.'),
    onError: (error) =>
      toast('error', errorMessage(error, 'Could not build the validation report.')),
  })
}

export function useCancelRun() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.cancelRun,
    onSuccess: (run) => {
      void queryClient.invalidateQueries({ queryKey: keys.run(run.id) })
      toast('info', 'Cancellation requested. The run stops after the current record.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not cancel the run.')),
  })
}

export function useAiRowAdvice(batchId: number) {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (rowId: number) => api.aiRowAdvice(batchId, rowId),
    onSuccess: () => invalidate(batchId),
    onError: (error) => toast('error', errorMessage(error, 'The AI could not review that record.')),
  })
}

export function useAiBatchInsights(batchId: number) {
  const invalidate = useBatchInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: () => api.aiBatchInsights(batchId),
    onSuccess: () => invalidate(batchId),
    onError: (error) => toast('error', errorMessage(error, 'The AI briefing failed.')),
  })
}

export function useSaveSettings() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.saveSettings,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: keys.settings })
      void queryClient.invalidateQueries({ queryKey: ['audit'] })
      void queryClient.invalidateQueries({ queryKey: keys.aiStatus })
      toast('success', 'Settings saved.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not save settings.')),
  })
}

/* ------------------------------------------------------ automation v2 */
export function useReconcileRun() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.reconcileRun,
    onSuccess: (run) => {
      // The response is the run with its new reconciliation.
      queryClient.setQueryData(keys.run(run.id), run)
      void queryClient.invalidateQueries({ queryKey: keys.events(run.id) })
      void queryClient.invalidateQueries({ queryKey: ['rows', run.batch_id] })
      toast('success', 'Portal records re-checked.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not re-check the portal.')),
  })
}

export function useRunDownload(kind: 'trace' | 'video') {
  const toast = useToast()
  return useMutation({
    mutationFn: kind === 'trace' ? api.downloadTrace : api.downloadVideo,
    onError: (error) => toast('error', errorMessage(
      error, kind === 'trace' ? 'Could not download the trace.' : 'Could not download the video.',
    )),
  })
}

/* ------------------------------------------------------ portal profiles */
function useProfileInvalidator() {
  const queryClient = useQueryClient()
  return () => {
    void queryClient.invalidateQueries({ queryKey: keys.profiles })
    void queryClient.invalidateQueries({ queryKey: ['audit'] })
  }
}

/**
 * Create a profile. Errors are not toasted: the spec editor shows the
 * server's validation message next to the JSON instead.
 */
export function useCreateProfile() {
  const invalidate = useProfileInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (input: ProfileInput) => api.createProfile(input),
    onSuccess: (profile) => {
      invalidate()
      toast('success', `Profile "${profile.name}" created (inactive until activated).`)
    },
  })
}

/** Patch a profile; errors are surfaced by the caller, as for create. */
export function useUpdateProfile() {
  const invalidate = useProfileInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: (input: { id: number; patch: Partial<ProfileInput> }) =>
      api.updatePortalProfile(input.id, input.patch),
    onSuccess: (profile) => {
      invalidate()
      toast('success', `Saved "${profile.name}" as version ${profile.version}.`)
    },
  })
}

export function useActivateProfile() {
  const invalidate = useProfileInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: api.activateProfile,
    onSuccess: (profile: PortalProfile) => {
      invalidate()
      toast('success', `"${profile.name}" is now the active portal profile.`)
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not activate that profile.')),
  })
}

export function useDeleteProfile() {
  const invalidate = useProfileInvalidator()
  const toast = useToast()
  return useMutation({
    mutationFn: api.deleteProfile,
    onSuccess: () => {
      invalidate()
      toast('info', 'Profile deleted.')
    },
    onError: (error) => toast('error', errorMessage(error, 'Could not delete that profile.')),
  })
}

export function useTestProfile() {
  const queryClient = useQueryClient()
  const toast = useToast()
  return useMutation({
    mutationFn: api.testProfile,
    // A test run records locator hits, so heal statistics may have moved.
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: keys.profiles }),
    onError: (error) => toast('error', errorMessage(error, 'The profile test could not run.')),
  })
}

export function useExportProfile() {
  const toast = useToast()
  return useMutation({
    mutationFn: api.exportProfile,
    onError: (error) => toast('error', errorMessage(error, 'Could not export that profile.')),
  })
}
