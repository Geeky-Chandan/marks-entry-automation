import type { AppSettings, AutomationRun, BatchCounts, BatchStatus } from '../../api/types'
import { assert, describe, equal, test } from '../../test/harness'
import { batchDeleteBlock, isCleanDryRun, liveRunGate, settingEnabled } from '../batches'

const counts = (submitted = 0): BatchCounts => ({
  total: 10, ready: 10 - submitted, review: 0, invalid: 0, skipped: 0, absent: 0, submitted,
  failed: 0, pending: 0, warnings: 0, errors: 0, anomalies: 0,
})

type RunLike = Pick<AutomationRun,
  'mode' | 'status' | 'failure_count' | 'skipped_count' | 'resumed_from_run_id'>
const run = (mode: RunLike['mode'], status: RunLike['status'], failures = 0,
  extra: Partial<RunLike> = {}): RunLike =>
  ({ mode, status, failure_count: failures, skipped_count: 0, resumed_from_run_id: null, ...extra })
const settings = (requireDryRun: string): AppSettings => ({ values: { require_dry_run: requireDryRun } })

describe('batchDeleteBlock', () => {
  test('a partially failed live batch keeps its per-row submission record', () => {
    const reason = batchDeleteBlock({ status: 'PARTIALLY_FAILED', counts: counts(8) }, false)
    assert(reason, 'PARTIALLY_FAILED must not be deletable')
  })

  test('submitting and completed batches are kept', () => {
    for (const status of ['SUBMITTING', 'COMPLETED'] as BatchStatus[]) {
      assert(batchDeleteBlock({ status, counts: counts() }, false), status)
    }
  })

  test('any submitted record blocks deletion whatever the status', () => {
    assert(batchDeleteBlock({ status: 'DRY_RUN_PASSED', counts: counts(2) }, false))
  })

  test('a batch with an active run cannot be deleted under the worker', () => {
    const reason = batchDeleteBlock({ status: 'APPROVED', counts: counts() }, true)
    assert(reason && reason.includes('run'), String(reason))
  })

  test('an idle batch with nothing on the portal can be deleted', () => {
    equal(batchDeleteBlock({ status: 'APPROVED', counts: counts() }, false), null)
    equal(batchDeleteBlock({ status: 'REJECTED', counts: counts() }, false), null)
  })
})

describe('liveRunGate', () => {
  test('with "Require dry run" off, a live run is allowed without a dry run', () => {
    const gate = liveRunGate({ status: 'APPROVED' }, [], settings('false'))
    equal(gate.allowed, true)
    equal(gate.requireDryRun, false)
  })

  test('with it on (or settings not loaded), a clean COMPLETED dry run is required', () => {
    equal(liveRunGate({ status: 'APPROVED' }, [], settings('true')).allowed, false)
    equal(liveRunGate({ status: 'APPROVED' }, [], undefined).allowed, false, 'server default is on')
    equal(liveRunGate({ status: 'DRY_RUN_PASSED' }, [run('dry_run', 'COMPLETED')], settings('true')).allowed, true)
  })

  test('a PARTIAL or failing dry run does not unlock live (create_run needs COMPLETED, 0 failures)', () => {
    equal(liveRunGate({ status: 'APPROVED' }, [run('dry_run', 'PARTIAL')], settings('true')).allowed, false)
    equal(liveRunGate({ status: 'APPROVED' }, [run('dry_run', 'COMPLETED', 1)], settings('true')).allowed, false)
  })

  test('a dry run with a skipped record, or a resumed / retried one, does not unlock live', () => {
    // serializers.is_clean_dry_run: COMPLETED, clean and over the whole batch.
    equal(liveRunGate({ status: 'APPROVED' },
      [run('dry_run', 'COMPLETED', 0, { skipped_count: 2 })], settings('true')).allowed, false)
    const resumed = liveRunGate({ status: 'APPROVED' },
      [run('dry_run', 'CANCELLED'), run('dry_run', 'COMPLETED', 0, { resumed_from_run_id: 1 })],
      settings('true'))
    equal(resumed.allowed, false)
    equal(resumed.cleanDryRun, false)
    assert(resumed.reason.includes('whole batch'), resumed.reason)
  })

  test('no live run while another run of the batch is active', () => {
    const gate = liveRunGate({ status: 'DRY_RUN_PASSED' },
      [run('dry_run', 'COMPLETED'), run('dry_run', 'RUNNING')], settings('true'))
    equal(gate.allowed, false)
    equal(gate.busy, true)
  })

  test('only approved, dry-run-passed or partially failed batches can go live', () => {
    equal(liveRunGate({ status: 'COMPLETED' }, [run('dry_run', 'COMPLETED')], settings('false')).allowed, false)
    equal(liveRunGate({ status: 'SUBMITTING' }, [], settings('false')).allowed, false)
    equal(liveRunGate({ status: 'PARTIALLY_FAILED' }, [run('dry_run', 'COMPLETED')], settings('true')).allowed, true)
  })

  test('boolean settings parse like the backend', () => {
    equal(settingEnabled({ values: { x: 'Yes' } }, 'x', false), true)
    equal(settingEnabled({ values: { x: '0' } }, 'x', true), false)
    equal(settingEnabled({ values: {} }, 'x', true), true)
  })
})

describe('isCleanDryRun', () => {
  test('mirrors serializers.is_clean_dry_run (the rule behind batch.dry_run_passed)', () => {
    equal(isCleanDryRun(run('dry_run', 'COMPLETED')), true)
    equal(isCleanDryRun(run('live', 'COMPLETED')), false, 'a live run is not a dry run')
    equal(isCleanDryRun(run('dry_run', 'PARTIAL')), false)
    equal(isCleanDryRun(run('dry_run', 'COMPLETED', 1)), false, 'a failed record')
    equal(isCleanDryRun(run('dry_run', 'COMPLETED', 0, { skipped_count: 1 })), false, 'a skipped record')
    equal(isCleanDryRun(run('dry_run', 'COMPLETED', 0, { resumed_from_run_id: 4 })), false, 'part of the batch')
  })
})
