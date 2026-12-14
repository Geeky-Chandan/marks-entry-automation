import type { AutomationEvent, AutomationRun, User } from '../api/types'

/** Roles that may download any run's trace and video (serializers.ARTIFACT_ROLES). */
const ARTIFACT_ROLES: readonly string[] = ['admin', 'hod']

/**
 * Whether `user` may download the run's Playwright trace and video, by the
 * server's rule (serializers.artifact_access_problem): exam-cell admins,
 * heads of department and the person who started the run. A trace replays
 * every portal page with marks and names, so everyone else gets a 403 and
 * is not offered the buttons.
 */
export function canDownloadRunArtifacts(
  run: Pick<AutomationRun, 'triggered_by_id'>,
  user: Pick<User, 'id' | 'role'> | null | undefined,
): boolean {
  if (!user) return false
  if (ARTIFACT_ROLES.includes(user.role)) return true
  return run.triggered_by_id !== null && run.triggered_by_id !== undefined
    && run.triggered_by_id === user.id
}

/** Details of a `locator.healed` event: which fallback candidate was used. */
export interface HealDetail {
  element: string
  candidate: string
  index: number | null
  source: string
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : value === undefined || value === null ? '' : String(value)
}

export function isHeal(event: AutomationEvent): boolean {
  return event.action === 'locator.healed'
}

export function isRetry(event: AutomationEvent): boolean {
  return event.action === 'row.retry'
}

export function healDetail(event: AutomationEvent): HealDetail | null {
  if (!isHeal(event)) return null
  const meta = event.meta ?? {}
  const index = typeof meta.index === 'number' ? meta.index : Number(meta.index)
  return {
    element: text(meta.element),
    candidate: text(meta.candidate),
    index: Number.isFinite(index) ? index : null,
    source: text(meta.source),
  }
}

/** The error that caused a `row.retry`, falling back to the event message. */
export function retryError(event: AutomationEvent): string {
  return text(event.meta?.error) || event.message
}

/**
 * One entry of the event log: an event, the retries that preceded it for the
 * same record, and values typed again after it.
 */
export interface LogEntry {
  event: AutomationEvent
  /** `row.retry` events before this outcome (failed attempts of the same record). */
  retries: AutomationEvent[]
  /**
   * `row.retry` events after this outcome: the value was typed again because
   * the portal lost it (a session re-login or a reloaded page before saving).
   */
  reentries: AutomationEvent[]
  /** A retry whose outcome has not been logged (yet). Only set on retry entries. */
  awaitingOutcome: boolean
}

/** Events that close out one record: fill, fail, skip, already done. */
export function isRowOutcome(event: AutomationEvent): boolean {
  return event.action.startsWith('row.') && !isRetry(event)
}

/**
 * Fold every `row.retry` into the record it belongs to, so a record that
 * needed three attempts reads as one line with its retries underneath:
 *
 * - retries followed by an outcome for the same row fold into that outcome;
 * - retries after the row's last outcome (the engine re-typing unsaved values
 *   after a re-login) attach to that outcome as re-entries;
 * - only a retry with no outcome at all for its row stays a separate entry,
 *   marked `awaitingOutcome` (its outcome is still coming on a live run).
 */
export function groupRetries(events: AutomationEvent[]): LogEntry[] {
  const entries: LogEntry[] = []
  const pending = new Map<number, AutomationEvent[]>()
  const lastOutcome = new Map<number, LogEntry>()

  for (const event of events) {
    const rowId = event.batch_row_id
    if (isRetry(event) && rowId !== null) {
      const queue = pending.get(rowId)
      if (queue) queue.push(event)
      else pending.set(rowId, [event])
      continue
    }
    const entry: LogEntry = { event, retries: [], reentries: [], awaitingOutcome: false }
    if (rowId !== null && isRowOutcome(event)) {
      entry.retries = pending.get(rowId) ?? []
      pending.delete(rowId)
      lastOutcome.set(rowId, entry)
    }
    entries.push(entry)
  }

  let orphaned = false
  for (const [rowId, retries] of pending) {
    const outcome = lastOutcome.get(rowId)
    if (outcome) {
      outcome.reentries = retries
      continue
    }
    orphaned = true
    for (const retry of retries) {
      entries.push({ event: retry, retries: [], reentries: [], awaitingOutcome: true })
    }
  }
  return orphaned ? entries.sort((a, b) => a.event.sequence - b.event.sequence) : entries
}

/* --------------------------------------------------------- step timeline */

/** A timed step for the timeline: one event with a measurable duration. */
export interface TimedStep {
  seq: number
  action: string
  duration_ms: number
  status: string
}

/**
 * Run-level envelope events. `run.finish` carries the whole run's wall-clock
 * duration and the others are lifecycle markers, so none of them is a step of
 * the run. `run.reconcile` is the exception: the post-submit read-back is
 * real portal work with its own duration.
 */
export function isRunSummary(action: string): boolean {
  return action.startsWith('run.') && action !== 'run.reconcile'
}

/**
 * Steps timed inside another step. A session re-login (`portal.relogin`) and
 * the values typed again after it (`row.retry` with a duration) happen while
 * the engine retries a navigation, so their time is already part of the
 * enclosing step (`portal.page`, `portal.preview`, ...). They are shown, but
 * not added to the total.
 */
export function isNestedStep(step: Pick<TimedStep, 'action'>): boolean {
  return step.action === 'portal.relogin' || step.action === 'row.retry'
}

export interface TimelineSummary {
  steps: TimedStep[]
  /** Sum of top-level steps: each millisecond counted once. */
  totalMs: number
  /** Longest step, the full-width bar. */
  longestMs: number
  slowest: TimedStep | null
}

/** Timed steps of a run from its events, without run-level summaries, plus totals for the header. */
export function summarizeTimeline(source: readonly TimedStep[]): TimelineSummary {
  const steps = source.filter((step) => step.duration_ms > 0 && !isRunSummary(step.action))
  let totalMs = 0
  let slowest: TimedStep | null = null
  for (const step of steps) {
    if (!isNestedStep(step)) totalMs += step.duration_ms
    if (!slowest || step.duration_ms > slowest.duration_ms) slowest = step
  }
  return { steps, totalMs, longestMs: slowest?.duration_ms ?? 0, slowest }
}
