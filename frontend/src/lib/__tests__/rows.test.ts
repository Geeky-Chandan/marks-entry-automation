import type { BatchRow } from '../../api/types'
import { deepEqual, describe, equal, test } from '../../test/harness'
import { guessColumnMap, missingColumns } from '../headerMap'
import {
  canQuickAccept, issueCodeLabel, matchMethodLabel, MISSING, rowLabel, rowSearchText, shownEnrollment, shownName,
} from '../rows'

type Identity = Pick<BatchRow,
  'raw_enrollment' | 'raw_name' | 'raw_marks' | 'matched_student_id' | 'matched_enrollment' | 'matched_name'>

const row = (over: Partial<Identity> = {}): Identity => ({
  raw_enrollment: '', raw_name: '', raw_marks: '28', matched_student_id: null,
  matched_enrollment: null, matched_name: null, ...over,
})
const STUDENT = { matched_student_id: 7, matched_enrollment: '00119051724', matched_name: 'Bhavya Jain' }

describe('matchMethodLabel', () => {
  test('every method the matcher writes has a plain label', () => {
    equal(matchMethodLabel('EXACT'), 'Exact enrollment')
    equal(matchMethodLabel('NAME_EXACT'), 'Name (exact)')
    equal(matchMethodLabel('FUZZY_ENROLLMENT'), 'Enrollment similarity')
    equal(matchMethodLabel('FUZZY_NAME'), 'Name similarity')
    equal(matchMethodLabel('MANUAL'), 'Chosen by faculty')
    equal(matchMethodLabel('NONE'), 'No match')
  })

  test('an unknown method reads as words; nothing at all is no match', () => {
    equal(matchMethodLabel('ROLL_NUMBER_LOOKUP'), 'Roll number lookup')
    equal(matchMethodLabel(''), 'No match')
    equal(matchMethodLabel(null), 'No match')
    equal(matchMethodLabel(undefined), 'No match')
  })
})

describe('shown enrollment and name (names-only and enrollment-only sheets)', () => {
  test('a value missing from the sheet is a dash until the row is matched', () => {
    deepEqual(shownEnrollment(row({ raw_name: 'Bhavya Jain' })),
      { text: MISSING, fromRoster: false, missing: true })
    deepEqual(shownName(row({ raw_enrollment: '00119051724' })),
      { text: MISSING, fromRoster: false, missing: true })
    equal(MISSING, '—')
  })

  test('once matched, the roster fills the gap and says so', () => {
    deepEqual(shownEnrollment(row({ raw_name: 'Bhavya Jain', ...STUDENT })),
      { text: '00119051724', fromRoster: true, missing: false })
    deepEqual(shownName(row({ raw_enrollment: '00119051724', ...STUDENT })),
      { text: 'Bhavya Jain', fromRoster: true, missing: false })
  })

  test('what is on the sheet always wins over the roster', () => {
    deepEqual(shownName(row({ raw_name: 'B. Jain', ...STUDENT })),
      { text: 'B. Jain', fromRoster: false, missing: false })
  })

  test('blank space is not a value', () => {
    equal(shownEnrollment(row({ raw_enrollment: '   ' })).missing, true)
  })

  test('a candidate is not a match: no roster value without matched_student_id', () => {
    equal(shownEnrollment(row({ matched_enrollment: '00119051724', matched_name: 'Bhavya Jain' })).missing, true)
  })
})

describe('rowLabel', () => {
  test('name, then roster name, then enrollment, then a placeholder', () => {
    equal(rowLabel(row({ raw_name: 'Bhavya Jain', raw_enrollment: '001' })), 'Bhavya Jain')
    equal(rowLabel(row({ raw_enrollment: '00119051724', ...STUDENT })), 'Bhavya Jain')
    equal(rowLabel(row({ raw_enrollment: '00119051724' })), '00119051724')
    equal(rowLabel(row()), 'unnamed record')
  })
})

describe('rowSearchText', () => {
  test('a names-only row is found by its matched enrollment number', () => {
    const text = rowSearchText(row({ raw_name: 'Bhavya Jain', ...STUDENT }))
    equal(text.includes('00119051724'), true)
    equal(text.includes('bhavya jain'), true)
    equal(text.includes('null'), false)
  })
})

describe('issueCodeLabel', () => {
  test('the scan path shows no AI wording', () => {
    equal(issueCodeLabel('AI_UNCERTAIN'), 'READING_UNCERTAIN')
    equal(issueCodeLabel('MARKS_ABOVE_MAX'), 'MARKS_ABOVE_MAX')
  })
})

describe('canQuickAccept', () => {
  const base = { matched_student_id: null, recommendation: null, raw_enrollment: '', candidates: [] }
  const candidate = { student_id: 3 } as unknown as BatchRow['candidates'][number]
  const recommendation = (studentId: number | null) =>
    ({ student_id: studentId }) as unknown as BatchRow['recommendation']

  test('a bound student or a single suggestion can be accepted', () => {
    equal(canQuickAccept({ ...base, matched_student_id: 7 }), true)
    equal(canQuickAccept({ ...base, recommendation: recommendation(3), candidates: [candidate] }), true)
  })

  test('a name-only row with candidates but no single suggestion is not (the server says 409)', () => {
    equal(canQuickAccept({ ...base, recommendation: recommendation(null), candidates: [candidate, candidate] }), false)
    equal(canQuickAccept({ ...base, raw_enrollment: ' - ', candidates: [candidate] }), false)
  })

  test('a row with an enrollment number and a candidate keeps the old accept', () => {
    equal(canQuickAccept({ ...base, raw_enrollment: '0011905-1724', candidates: [candidate] }), true)
    equal(canQuickAccept({ ...base, raw_enrollment: '00119051724' }), false)
  })
})

describe('column rule (same as the backend parser)', () => {
  test('marks plus an enrollment column, a name column or both', () => {
    deepEqual(missingColumns({ enrollment: 0, name: 1, marks: 2 }), [])
    deepEqual(missingColumns({ name: 0, marks: 1 }), [])
    deepEqual(missingColumns({ enrollment: 0, marks: 1 }), [])
    deepEqual(missingColumns({ enrollment: 0, name: 1 }), ['marks'])
    deepEqual(missingColumns({ marks: 0 }), ['enrollment or name'])
    deepEqual(missingColumns({}), ['marks', 'enrollment or name'])
  })

  test('a Remarks column placed before the marks is never guessed as marks', () => {
    deepEqual(guessColumnMap(['Name', 'Remarks', 'Marks']), { name: 0, marks: 2 })
    deepEqual(guessColumnMap(['Student Name', 'Remarks']), { name: 0 })
  })
})
