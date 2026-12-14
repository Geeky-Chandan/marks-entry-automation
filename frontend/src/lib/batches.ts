import { isRunActive } from '../api/types'
import type { AppSettings, AutomationRun, Batch, BatchStatus } from '../api/types'

/** A boolean setting as the backend reads it (settings_store.get_bool_setting). */
export function settingEnabled(
  settings: AppSettings | undefined, key: string, fallback: boolean,
): boolean {
  const raw = settings?.values?.[key]
  if (raw === undefined || raw === null || raw === '') return fallback
  return ['1', 'true', 'yes', 'on'].includes(String(raw).trim().toLowerCase())
}

/** Statuses in which marks may already be on the portal (Final Submit was clicked). */
const SUBMITTED_STATUSES: readonly BatchStatus[] = ['SUBMITTING', 'COMPLETED', 'PARTIALLY_FAILED']

/**
 * Why a batch cannot be deleted, or null when it can. Deleting cascades to
 * its rows and runs, and those are the only per-student record of what was
 * submitted to the portal (the audit entry keeps batch totals only), so a
 * batch with anything on the portal, or with a run still working on it, is
 * kept. The server enforces the same rule (batches.delete_problem answers 409);
 * this keeps the button honest.
 */
export function batchDeleteBlock(
  batch: Pick<Batch, 'status' | 'counts'>,
  hasActiveRun: boolean,
): string | null {
  if (SUBMITTED_STATUSES.includes(batch.status)) {
    return 'Marks from this batch were submitted to the portal, so it is part of the audit trail.'
  }
  if ((batch.counts?.submitted ?? 0) > 0) {
    return `${batch.counts.submitted} record(s) of this batch are on the portal, so it is part of the audit trail.`
  }
  if (hasActiveRun) return 'A run is still working on this batch. Cancel it first.'
  return null
}

/** Batch statuses from which the engine may start a run (automation.LIVE_ALLOWED_STATES). */
const RUNNABLE_STATUSES: readonly BatchStatus[] = ['APPROVED', 'DRY_RUN_PASSED', 'PARTIALLY_FAILED']

export interface LiveRunGate {
  /** The server would accept a live run now. */
  allowed: boolean
  /** Why not, in one sentence ('' when allowed). */
  reason: string
  /** Settings require a clean dry run first. */
  requireDryRun: boolean
  /** A clean, full-scope dry run of this batch completed (isCleanDryRun). */
  cleanDryRun: boolean
  /** A run of this batch is queued, running or paused. */
  busy: boolean
}

type DryRunFields = 'mode' | 'status' | 'failure_count' | 'skipped_count' | 'resumed_from_run_id'

/**
 * A dry run that unlocks the live run, by the server's rule
 * (serializers.is_clean_dry_run, which also drives `batch.dry_run_passed`):
 * COMPLETED, no failed or skipped record, and over the whole batch, i.e.
 * not a resume or retry-failed follow-up that covered only part of it.
 */
export function isCleanDryRun(run: Pick<AutomationRun, DryRunFields>): boolean {
  return run.mode === 'dry_run' && run.status === 'COMPLETED'
    && !run.failure_count && !run.skipped_count
    && (run.resumed_from_run_id === null || run.resumed_from_run_id === undefined)
}

/**
 * Whether a live run can start, by the same rule as `create_run`: the batch
 * is approved, no run is in progress, and, while the `require_dry_run`
 * setting is on (the default), a clean, full-scope dry run exists
 * (isCleanDryRun; the same rule as `batch.dry_run_passed`).
 */
export function liveRunGate(
  batch: Pick<Batch, 'status'>,
  runs: readonly Pick<AutomationRun, DryRunFields>[] | undefined,
  settings: AppSettings | undefined,
): LiveRunGate {
  const list = runs ?? []
  const requireDryRun = settingEnabled(settings, 'require_dry_run', true)
  const cleanDryRun = list.some(isCleanDryRun)
  const busy = list.some((run) => isRunActive(run.status))

  let reason = ''
  if (!RUNNABLE_STATUSES.includes(batch.status)) {
    reason = batch.status === 'COMPLETED'
      ? 'Every record of this batch is already submitted.'
      : `A batch in state ${batch.status.replace(/_/g, ' ')} cannot be submitted.`
  } else if (busy) {
    reason = 'A run is already in progress for this batch.'
  } else if (requireDryRun && !cleanDryRun) {
    reason = 'A clean dry run of the whole batch is required first (a resumed or retried dry run '
      + 'covers only part of it). An exam-cell admin can turn this off in Settings.'
  }
  return { allowed: reason === '', reason, requireDryRun, cleanDryRun, busy }
}
