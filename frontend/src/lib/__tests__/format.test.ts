import { describe, equal, test } from '../../test/harness'
import { formatRate, parseApiDate } from '../format'

describe('formatRate', () => {
  test('reads success_rate as the 0-1 fraction the API sends', () => {
    equal(formatRate(0.934), '93.4%')
    equal(formatRate(1), '100%')
    equal(formatRate(0), '0%')
    equal(formatRate(0.005), '0.5%')
  })

  test('null (no finished run yet) shows a dash', () => {
    equal(formatRate(null), '—')
    equal(formatRate(undefined), '—')
  })
})

describe('parseApiDate', () => {
  test('naive API timestamps are UTC', () => {
    equal(parseApiDate('2026-12-14T10:00:00'), Date.UTC(2026, 11, 14, 10, 0, 0))
    equal(parseApiDate('2026-12-14T10:00:00Z'), Date.UTC(2026, 11, 14, 10, 0, 0))
    equal(parseApiDate('2026-12-14T15:30:00+05:30'), Date.UTC(2026, 11, 14, 10, 0, 0))
    equal(parseApiDate('2026-12-14T05:00:00-05:00'), Date.UTC(2026, 11, 14, 10, 0, 0))
  })

  test('missing or invalid values are NaN', () => {
    equal(Number.isNaN(parseApiDate(null)), true)
    equal(Number.isNaN(parseApiDate('not a date')), true)
  })
})
