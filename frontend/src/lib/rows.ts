/**
 * How a batch row is shown wherever rows are reviewed. Sheets may carry only
 * names or only enrollment numbers, so a missing value is a dash, and once
 * the row is bound to a roster student the student's own value fills the gap.
 */
import type { BatchRow } from '../api/types'

export const MISSING = '—'

/** Matching methods as the matcher writes them (match_method), in plain words. */
export const MATCH_METHOD_LABELS: Readonly<Record<string, string>> = {
  EXACT: 'Exact enrollment',
  NAME_EXACT: 'Name (exact)',
  FUZZY_ENROLLMENT: 'Enrollment similarity',
  FUZZY_NAME: 'Name similarity',
  MANUAL: 'Chosen by faculty',
  NONE: 'No match',
}

/** "Name (exact)" for NAME_EXACT; an unknown method reads as words ("Some method"). */
export function matchMethodLabel(method: string | null | undefined): string {
  if (!method) return MATCH_METHOD_LABELS.NONE
  const known = MATCH_METHOD_LABELS[method]
  if (known) return known
  const words = method.replace(/_/g, ' ').trim().toLowerCase()
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : MATCH_METHOD_LABELS.NONE
}

/**
 * Whether "Accept" has one student to bind the row to. The server refuses
 * (409) a row with no bound student, no single suggestion and no enrollment
 * number: a name that fits two students would otherwise be a blind pick, so
 * the faculty must choose the student in the row dialog instead.
 */
export function canQuickAccept(row: Pick<BatchRow,
  'matched_student_id' | 'recommendation' | 'raw_enrollment' | 'candidates'>): boolean {
  if (row.matched_student_id || row.recommendation?.student_id) return true
  const enrollment = (row.raw_enrollment ?? '').toUpperCase().replace(/[^A-Z0-9]/g, '')
  return enrollment.length > 0 && row.candidates.length > 0
}

type IdentityFields = Pick<BatchRow,
  'raw_enrollment' | 'raw_name' | 'matched_student_id' | 'matched_enrollment' | 'matched_name'>

export interface ShownValue {
  text: string
  /** Not on the sheet; taken from the roster student the row is bound to. */
  fromRoster: boolean
  /** Neither on the sheet nor known from a match: shown as a dash. */
  missing: boolean
}

function shown(raw: string | null | undefined, matched: string | null | undefined,
  isMatched: boolean): ShownValue {
  const value = (raw ?? '').trim()
  if (value) return { text: value, fromRoster: false, missing: false }
  const roster = (matched ?? '').trim()
  if (isMatched && roster) return { text: roster, fromRoster: true, missing: false }
  return { text: MISSING, fromRoster: false, missing: true }
}

export function shownEnrollment(row: IdentityFields): ShownValue {
  return shown(row.raw_enrollment, row.matched_enrollment, Boolean(row.matched_student_id))
}

export function shownName(row: IdentityFields): ShownValue {
  return shown(row.raw_name, row.matched_name, Boolean(row.matched_student_id))
}

/** Who a row is about, for headings: the name if anyone knows it, else the enrollment. */
export function rowLabel(row: IdentityFields): string {
  const name = shownName(row)
  if (!name.missing) return name.text
  const enrollment = shownEnrollment(row)
  return enrollment.missing ? 'unnamed record' : enrollment.text
}

/** Lower-case text a row search box matches: what was read and who it was matched to. */
export function rowSearchText(row: IdentityFields & Pick<BatchRow, 'raw_marks'>): string {
  return [row.raw_enrollment, row.raw_name, row.raw_marks, row.matched_enrollment, row.matched_name]
    .filter(Boolean).join(' ').toLowerCase()
}

/**
 * The issue code as shown on a row. AI_UNCERTAIN is what servers before the
 * offline reader call an uncertain reading; the scan path shows no AI wording.
 */
export function issueCodeLabel(code: string): string {
  return code === 'AI_UNCERTAIN' ? 'READING_UNCERTAIN' : code
}
