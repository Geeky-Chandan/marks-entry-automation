import type { AutomationEvent } from '../../api/types'
import { assert, deepEqual, describe, equal, test } from '../../test/harness'
import {
  canDownloadRunArtifacts, groupRetries, isNestedStep, isRunSummary, summarizeTimeline,
} from '../automation'
import type { TimedStep } from '../automation'

let nextId = 1
function ev(sequence: number, action: string, rowId: number | null = null,
  extra: Partial<AutomationEvent> = {}): AutomationEvent {
  return {
    id: nextId++, sequence, batch_row_id: rowId, action, status: 'SUCCESS', message: action,
    screenshot: '', created_at: '2026-12-14T10:00:00', duration_ms: 0, attempt: 1, meta: null,
    ...extra,
  }
}

describe('groupRetries', () => {
  test('folds retries into the outcome that follows them', () => {
    const entries = groupRetries([
      ev(1, 'portal.page'),
      ev(2, 'row.retry', 10),
      ev(3, 'row.retry', 10),
      ev(4, 'row.fill', 10),
    ])
    deepEqual(entries.map((entry) => entry.event.sequence), [1, 4])
    deepEqual(entries[1].retries.map((retry) => retry.sequence), [2, 3])
    equal(entries[1].awaitingOutcome, false)
  })

  test('values re-typed after a re-login attach to their earlier outcome, not "waiting"', () => {
    // runner._redo_unsaved logs row.retry for rows whose row.fill came earlier.
    const entries = groupRetries([
      ev(1, 'row.fill', 10),
      ev(2, 'row.fill', 11),
      ev(3, 'portal.relogin', null, { duration_ms: 1800 }),
      ev(4, 'row.retry', 10, { duration_ms: 300 }),
      ev(5, 'row.retry', 11, { duration_ms: 280 }),
      ev(6, 'portal.page'),
      ev(7, 'run.finish'),
    ])
    deepEqual(entries.map((entry) => entry.event.sequence), [1, 2, 3, 6, 7])
    assert(entries.every((entry) => !entry.awaitingOutcome), 'nothing is pending on a finished run')
    deepEqual(entries[0].reentries.map((retry) => retry.sequence), [4])
    deepEqual(entries[1].reentries.map((retry) => retry.sequence), [5])
    equal(entries[0].retries.length, 0)
  })

  test('a retry after a failure folds into the later outcome (extension re-attempt)', () => {
    const entries = groupRetries([
      ev(1, 'row.fail', 10, { status: 'FAILED' }),
      ev(2, 'row.retry', 10),
      ev(3, 'row.fill', 10),
    ])
    deepEqual(entries.map((entry) => entry.event.sequence), [1, 3])
    deepEqual(entries[1].retries.map((retry) => retry.sequence), [2])
    equal(entries[0].reentries.length, 0)
  })

  test('a retry with no outcome yet stays its own entry, in sequence order', () => {
    const entries = groupRetries([
      ev(1, 'row.fill', 9),
      ev(2, 'row.retry', 10),
      ev(3, 'portal.page'),
    ])
    deepEqual(entries.map((entry) => entry.event.sequence), [1, 2, 3])
    equal(entries[1].awaitingOutcome, true)
  })
})

function step(seq: number, action: string, duration: number, status = 'SUCCESS'): TimedStep {
  return { seq, action, duration_ms: duration, status }
}

describe('summarizeTimeline', () => {
  const timeline = [
    step(1, 'run.queued', 0),
    step(2, 'run.start', 0),
    step(3, 'browser.launch', 900),
    step(4, 'portal.login', 1200),
    step(5, 'row.fill', 400),
    step(6, 'portal.relogin', 1500, 'WARNING'),
    step(7, 'row.retry', 300, 'WARNING'),
    step(8, 'portal.page', 2500),
    step(9, 'portal.preview', 800),
    step(10, 'run.reconcile', 1100),
    step(11, 'run.finish', 60_000, 'INFO'),
  ]

  test('leaves out run.finish (the whole run) so real steps keep their scale', () => {
    const summary = summarizeTimeline(timeline)
    assert(!summary.steps.some((item) => item.action === 'run.finish'), 'run.finish excluded')
    equal(summary.slowest?.action, 'portal.page')
    equal(summary.longestMs, 2500)
    // The slowest real step is full width instead of ~4% of run.finish.
    equal(Math.round((2500 / summary.longestMs) * 100), 100)
  })

  test('keeps the post-submit read-back, which is real portal work', () => {
    assert(summarizeTimeline(timeline).steps.some((item) => item.action === 'run.reconcile'))
    equal(isRunSummary('run.reconcile'), false)
    equal(isRunSummary('run.finish'), true)
    equal(isRunSummary('run.dry_stop'), true)
  })

  test('counts nested re-login and re-typing once, inside their enclosing step', () => {
    const summary = summarizeTimeline(timeline)
    assert(summary.steps.some((item) => item.action === 'portal.relogin'), 'still shown')
    equal(summary.totalMs, 900 + 1200 + 400 + 2500 + 800 + 1100)
    equal(isNestedStep({ action: 'portal.relogin' }), true)
    equal(isNestedStep({ action: 'row.fill' }), false)
  })

  test('an empty or untimed run has no steps', () => {
    const summary = summarizeTimeline([step(1, 'run.start', 0), step(2, 'run.finish', 50)])
    equal(summary.steps.length, 0)
    equal(summary.slowest, null)
  })
})

describe('canDownloadRunArtifacts', () => {
  // serializers.artifact_access_problem: admins, HODs and the run's starter.
  const run = { triggered_by_id: 7 }
  test('the person who started the run may download its trace and video', () => {
    equal(canDownloadRunArtifacts(run, { id: 7, role: 'faculty' }), true)
  })

  test('admins and HODs may download any run', () => {
    equal(canDownloadRunArtifacts(run, { id: 1, role: 'admin' }), true)
    equal(canDownloadRunArtifacts(run, { id: 2, role: 'hod' }), true)
  })

  test('another faculty member, or nobody signed in, may not', () => {
    equal(canDownloadRunArtifacts(run, { id: 8, role: 'faculty' }), false)
    equal(canDownloadRunArtifacts(run, null), false)
  })

  test('a run without a recorded starter is admin / HOD only', () => {
    equal(canDownloadRunArtifacts({ triggered_by_id: null }, { id: 7, role: 'faculty' }), false)
    equal(canDownloadRunArtifacts({ triggered_by_id: null }, { id: 1, role: 'admin' }), true)
  })
})
