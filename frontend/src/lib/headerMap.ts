/** Header detection that mirrors the backend, so preview and upload agree. */
export const CANONICAL_FIELDS = ['enrollment', 'name', 'marks'] as const
export type CanonicalField = (typeof CANONICAL_FIELDS)[number]

const HINTS: Record<CanonicalField, string[]> = {
  enrollment: [
    'enrollment', 'enrolment', 'enroll', 'enrol', 'en no', 'enno', 'roll',
    'rollno', 'roll number', 'registration', 'reg no', 'regno', 'student id',
    'studentid', 'univ roll', 'university roll', 'prn', 'usn',
  ],
  name: [
    'name', 'student name', 'studentname', 'student', 'candidate',
    'candidate name', 'full name', 'fullname',
  ],
  marks: [
    'marks', 'mark', 'score', 'obtained', 'marks obtained', 'marksobtained',
    'internal', 'ia', 'ia1', 'ia2', 'total', 'result',
  ],
}

export const FIELD_LABELS: Record<CanonicalField, string> = {
  enrollment: 'Enrollment number',
  name: 'Student name',
  marks: 'Marks',
}

/**
 * Lowercase, drop punctuation, collapse spaces. Real sheets write the same
 * column as "En. No", "En.No.", "Roll-No" or "ENROLLMENT_NO". This must stay
 * identical to _norm_header in backend/app/services/parser.py.
 */
function normalise(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[._\-/\\()[\]#:]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/** Score the likelihood that a row of cells is the real header row. */
export function findHeaderRow(rows: string[][]): number {
  let bestIndex = 0
  let bestHits = -1
  rows.slice(0, 12).forEach((row, index) => {
    let hits = 0
    row.forEach((cell) => {
      const header = normalise(String(cell ?? ''))
      if (!header) return
      const matched = CANONICAL_FIELDS.some((field) =>
        HINTS[field].some((hint) => header === hint || header.includes(hint)),
      )
      if (matched) hits += 1
    })
    const filled = row.filter((cell) => String(cell ?? '').trim()).length
    if (hits > bestHits && filled >= 2) {
      bestHits = hits
      bestIndex = index
    }
  })
  return bestHits > 0 ? bestIndex : 0
}

export function guessColumnMap(headers: string[]): Partial<Record<CanonicalField, number>> {
  const mapping: Partial<Record<CanonicalField, number>> = {}
  const normalised = headers.map((header) => normalise(String(header ?? '')))
  const used = new Set<number>()

  CANONICAL_FIELDS.forEach((field) => {
    let bestIndex: number | null = null
    let bestRank = Number.MAX_SAFE_INTEGER
    normalised.forEach((header, index) => {
      if (used.has(index) || !header) return
      HINTS[field].some((hint, rank) => {
        let score: number | null = null
        if (header === hint) score = rank
        else if (header.startsWith(hint) || header.includes(hint)) score = rank + 50
        if (score !== null && score < bestRank) {
          bestRank = score
          bestIndex = index
        }
        return score !== null
      })
    })
    if (bestIndex !== null) {
      mapping[field] = bestIndex
      used.add(bestIndex)
    }
  })
  return mapping
}
