import type {
  HealStats, PortalProfile, PortalProfileSpec, ProfileTestElement,
} from '../api/types'

/** Element keys every profile needs (spec section 1.1); a missing one falls back to the builtin candidates. */
export const REQUIRED_ELEMENTS = [
  'username_input', 'password_input', 'login_submit', 'session_marker',
  'entry_table', 'entry_row', 'marks_input', 'preview_submit', 'final_submit',
] as const

/** One-line meaning of each known element key. */
export const ELEMENT_HELP: Record<string, string> = {
  username_input: 'Sign-in user ID field',
  password_input: 'Sign-in password field',
  login_submit: 'Sign-in button',
  login_error: 'Shown after a rejected sign-in',
  session_marker: 'Present on every page while signed in',
  entry_table: 'The marks entry table',
  entry_row: 'Row for one enrollment (template)',
  marks_input: 'Marks field for one enrollment (template)',
  next_page: 'Save & Next on paginated sheets',
  page_indicator: 'Text like "Page 2 of 3"',
  preview_submit: 'Saves and opens the confirmation page',
  final_submit: 'Commits the sheet (never clicked by the extension)',
  confirm_table: 'Confirmation page table',
  confirm_row: 'Confirmation page row for one enrollment (checked before Final Submit)',
  confirm_marks: 'Confirmation page marks cell for one enrollment',
  confirm_rows: 'Every entry row of the confirmation table (not the header)',
  sheet_code: 'Optional: text naming the open sheet (the extension checks it)',
  success_banner: 'Shown after a successful submit',
  reference_number: 'Acknowledgement reference',
  validation_error: 'Portal-side validation message',
  records_row: 'Read-back row for one enrollment',
  records_marks: 'Read-back marks cell for one enrollment',
  error_page: 'Transient server error page (retried)',
}

export type CandidateKind = 'css' | 'xpath' | 'text' | 'label' | 'placeholder'

/** Which locator syntax a candidate uses (spec section 1.2). */
export function candidateKind(candidate: string): CandidateKind {
  if (candidate.startsWith('xpath=')) return 'xpath'
  if (candidate.startsWith('text=')) return 'text'
  if (candidate.startsWith('label=')) return 'label'
  if (candidate.startsWith('placeholder=')) return 'placeholder'
  return 'css'
}

/** `{candidate: hits}` for one element, ignoring anything that is not a count. */
export function candidateHits(stats: HealStats, element: string): Record<string, number> {
  const entry = stats[element]
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return {}
  return Object.fromEntries(
    Object.entries(entry as Record<string, unknown>)
      .filter(([, hits]) => typeof hits === 'number') as [string, number][],
  )
}

/**
 * Heals recorded for a profile: hits on any candidate other than the first
 * of its element (including candidates no longer in the spec).
 */
export function healTotal(profile: Pick<PortalProfile, 'spec' | 'heal_stats'>): number {
  let total = 0
  for (const element of Object.keys(profile.heal_stats ?? {})) {
    if (element.startsWith('_')) continue
    const primary = profile.spec.elements?.[element]?.[0]
    for (const [candidate, hits] of Object.entries(candidateHits(profile.heal_stats, element))) {
      if (candidate !== primary) total += hits
    }
  }
  return total
}

export interface AiSuggestion {
  element: string
  candidate: string
  note: string
  /** When it was proposed (UTC ISO), if recorded. */
  at: string
  /** The run that asked for it, if recorded. */
  runId: number | null
}

function suggestionFrom(element: string, value: unknown): AiSuggestion[] {
  if (typeof value === 'string') {
    return value ? [{ element, candidate: value, note: '', at: '', runId: null }] : []
  }
  if (Array.isArray(value)) return value.flatMap((item) => suggestionFrom(element, item))
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    const candidate = record.candidate ?? record.selector ?? record.locator
    if (typeof candidate !== 'string' || !candidate) return []
    const note = record.reason ?? record.note ?? record.explanation ?? ''
    const at = record.at ?? record.created_at
    const runId = Number(record.run_id)
    return [{
      element: typeof record.element === 'string' ? record.element : element,
      candidate,
      note: typeof note === 'string' ? note : '',
      at: typeof at === 'string' ? at : '',
      runId: Number.isInteger(runId) && runId > 0 ? runId : null,
    }]
  }
  return []
}

/**
 * Locators the AI proposed after every candidate failed, from
 * `heal_stats._ai_suggestions`: `{element: [{candidate, at, run_id}]}`.
 * Also accepts `{element: candidate}` and a list of `{element, candidate}`.
 */
export function aiSuggestions(stats: HealStats): AiSuggestion[] {
  const raw = stats._ai_suggestions
  if (Array.isArray(raw)) return raw.flatMap((item) => suggestionFrom('', item))
  if (raw && typeof raw === 'object') {
    return Object.entries(raw as Record<string, unknown>)
      .flatMap(([element, value]) => suggestionFrom(element, value))
  }
  return []
}

/** A locator that resolved an element during a run but is not in the profile's list. */
export interface UnlistedCandidate {
  candidate: string
  hits: number
  /** Known to come from an AI suggestion (`_ai_suggestions`). */
  ai: boolean
  at: string
  runId: number | null
}

/**
 * Per element, the candidates the engine used that the spec does not list:
 * an AI suggestion (the engine records its hits under the element like any
 * other candidate) or a candidate removed from the spec since. These are
 * the heals an operator most needs to see, and often the locator to adopt.
 */
export function unlistedCandidates(
  profile: Pick<PortalProfile, 'spec' | 'heal_stats'>,
): Record<string, UnlistedCandidate[]> {
  const stats = profile.heal_stats ?? {}
  const result: Record<string, UnlistedCandidate[]> = {}
  const add = (element: string, item: UnlistedCandidate) => {
    const listed = profile.spec.elements?.[element] ?? []
    if (!element || listed.includes(item.candidate)) return
    const bucket = result[element] ?? (result[element] = [])
    const existing = bucket.find((other) => other.candidate === item.candidate)
    if (!existing) {
      bucket.push(item)
      return
    }
    existing.hits = Math.max(existing.hits, item.hits)
    existing.ai = existing.ai || item.ai
    existing.at = existing.at || item.at
    existing.runId = existing.runId ?? item.runId
  }
  for (const element of Object.keys(stats)) {
    if (element.startsWith('_')) continue
    for (const [candidate, hits] of Object.entries(candidateHits(stats, element))) {
      add(element, { candidate, hits, ai: false, at: '', runId: null })
    }
  }
  for (const suggestion of aiSuggestions(stats)) {
    add(suggestion.element, {
      candidate: suggestion.candidate, hits: 0, ai: true, at: suggestion.at, runId: suggestion.runId,
    })
  }
  for (const bucket of Object.values(result)) bucket.sort((a, b) => b.hits - a.hits)
  return result
}

/**
 * Element keys to show for a profile: those in its spec, the required ones
 * it leaves to the builtin defaults, and any with recorded heals.
 */
export function elementKeys(profile: Pick<PortalProfile, 'spec' | 'heal_stats'>): string[] {
  const keys = Object.keys(profile.spec.elements ?? {})
  const seen = new Set(keys)
  const push = (key: string) => {
    if (!seen.has(key)) {
      seen.add(key)
      keys.push(key)
    }
  }
  REQUIRED_ELEMENTS.forEach(push)
  Object.keys(unlistedCandidates(profile)).forEach(push)
  return keys
}

/**
 * Whether `candidate` (at `index` in the profile's list) is the one a test
 * resolved. The candidate text decides: the test runs the *effective* spec,
 * which puts any legacy `portal_selectors` override first, so the reported
 * index can be offset from the profile's own list. The index only breaks a
 * tie when the same text is listed twice.
 */
export function isTestedCandidate(
  tested: ProfileTestElement | undefined,
  candidate: string,
  index: number,
  candidates: readonly string[],
): boolean {
  if (!tested?.ok || tested.candidate !== candidate) return false
  const first = candidates.indexOf(candidate)
  return first === index || tested.index === index
}

/** The spec with `candidate` moved (or added) to the front of `element`'s list. */
export function withCandidateFirst(
  spec: PortalProfileSpec, element: string, candidate: string,
): PortalProfileSpec {
  const current = spec.elements?.[element] ?? []
  return {
    ...spec,
    elements: {
      ...spec.elements,
      [element]: [candidate, ...current.filter((item) => item !== candidate)],
    },
  }
}

/**
 * The active profile drives the next live run, and the builtin profile
 * becomes active automatically when nothing else is. Changing what either
 * does (origin or spec) is an exam-cell decision.
 */
export function isGuardedProfile(profile: Pick<PortalProfile, 'is_active' | 'source'>): boolean {
  return profile.is_active || profile.source === 'builtin'
}

export interface ProfileEditRights {
  /** May edit anything at all (name and notes at least). */
  canEdit: boolean
  /** May save origin or spec changes onto this profile itself. */
  canChangeBehaviour: boolean
  /** Origin or spec changes are saved as a new inactive copy instead. */
  forkOnChange: boolean
  /** Saving origin or spec changes here affects the very next run. */
  affectsNextRun: boolean
}

/**
 * What a role may do to a profile. Managers (HOD, admin) edit inactive
 * profiles; on a guarded one (active or builtin) an HOD's origin or spec
 * change becomes a new inactive copy for an admin to test and activate,
 * mirroring the rule that only an admin activates a profile.
 */
export function profileEditRights(
  profile: Pick<PortalProfile, 'is_active' | 'source'>,
  role: string | undefined,
): ProfileEditRights {
  const isAdmin = role === 'admin'
  const canEdit = isAdmin || role === 'hod'
  const guarded = isGuardedProfile(profile)
  return {
    canEdit,
    canChangeBehaviour: canEdit && (isAdmin || !guarded),
    forkOnChange: canEdit && !isAdmin && guarded,
    affectsNextRun: profile.is_active,
  }
}

export type SpecCheck =
  | { ok: true; spec: PortalProfileSpec; missing: string[] }
  | { ok: false; error: string }

/**
 * Client-side sanity check before the server's full validation: the text
 * must be a JSON object whose `elements` maps keys to lists of strings.
 */
export function checkSpecText(text: string): SpecCheck {
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch (error) {
    return { ok: false, error: error instanceof Error ? error.message : 'Not valid JSON.' }
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { ok: false, error: 'The spec must be a JSON object.' }
  }
  const spec = parsed as PortalProfileSpec
  if (!spec.elements || typeof spec.elements !== 'object' || Array.isArray(spec.elements)) {
    return { ok: false, error: '"elements" must be an object of element key → candidate list.' }
  }
  for (const [key, candidates] of Object.entries(spec.elements)) {
    if (!Array.isArray(candidates) || candidates.some((item) => typeof item !== 'string')) {
      return { ok: false, error: `"elements.${key}" must be a list of locator strings.` }
    }
  }
  const missing = REQUIRED_ELEMENTS.filter((key) => !spec.elements[key]?.length)
  return { ok: true, spec, missing }
}
