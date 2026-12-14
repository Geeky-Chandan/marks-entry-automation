import type { PortalProfile, ProfileTestElement } from '../../api/types'
import { assert, deepEqual, describe, equal, test } from '../../test/harness'
import {
  aiSuggestions, elementKeys, healTotal, isTestedCandidate, profileEditRights,
  unlistedCandidates, withCandidateFirst,
} from '../profiles'

function profile(overrides: Partial<PortalProfile> = {}): PortalProfile {
  return {
    id: 1, name: 'Portal', origin: 'https://exam.example.edu', version: 3, is_active: false,
    source: 'recorder', notes: '', created_at: null, updated_at: null,
    spec: { schema: 1, paths: {}, elements: { marks_input: ['#m-{enrollment}', 'input[name=m]'] } },
    heal_stats: {},
    ...overrides,
  }
}

describe('heal statistics', () => {
  // runner._on_heal records an AI-found locator under its element like any
  // other candidate: heal_stats[element][<ai candidate>] += 1.
  const healed = profile({
    heal_stats: {
      marks_input: { 'input[name=m]': 2, 'xpath=//td/input': 3 },
      next_page: { 'text=Save & Next': 1 },
      _ai_suggestions: {
        marks_input: [{ candidate: 'xpath=//td/input', at: '2026-12-14T09:00:00', run_id: 41 }],
        login_submit: [{ candidate: 'text=Sign in', at: '2026-12-14T09:05:00', run_id: 42 }],
      },
    },
  })

  test('candidates used by runs but missing from the spec are surfaced', () => {
    const unlisted = unlistedCandidates(healed)
    deepEqual(unlisted.marks_input.map((item) => item.candidate), ['xpath=//td/input'])
    equal(unlisted.marks_input[0].hits, 3)
    equal(unlisted.marks_input[0].ai, true, 'known AI suggestion')
    equal(unlisted.marks_input[0].runId, 41)
    equal(unlisted.next_page[0].ai, false, 'unknown origin: AI or removed')
    equal(unlisted.login_submit[0].hits, 0, 'suggestion without hits still listed')
  })

  test('the table covers every element with heals, so the total is never invisible', () => {
    const keys = elementKeys(healed)
    assert(keys.includes('next_page') && keys.includes('login_submit'), keys.join(','))
    equal(healTotal(healed), 2 + 3 + 1, 'AI hits count as heals; _ keys do not')
  })

  test('_ai_suggestions in the documented and older shapes', () => {
    deepEqual(aiSuggestions({ _ai_suggestions: { a: [{ candidate: '#x', at: 't', run_id: 5 }] } }),
      [{ element: 'a', candidate: '#x', note: '', at: 't', runId: 5 }])
    equal(aiSuggestions({ _ai_suggestions: { a: '#y' } })[0].candidate, '#y')
    equal(aiSuggestions({ _ai_suggestions: [{ element: 'b', candidate: '#z' }] })[0].element, 'b')
    deepEqual(aiSuggestions({}), [])
  })

  test('withCandidateFirst promotes without duplicating', () => {
    const spec = withCandidateFirst(healed.spec, 'marks_input', 'input[name=m]')
    deepEqual(spec.elements.marks_input, ['input[name=m]', '#m-{enrollment}'])
    deepEqual(withCandidateFirst(healed.spec, 'next_page', '#n').elements.next_page, ['#n'])
    deepEqual(healed.spec.elements.marks_input, ['#m-{enrollment}', 'input[name=m]'], 'input untouched')
  })
})

describe('isTestedCandidate', () => {
  const tested: ProfileTestElement = { ok: true, candidate: '#m-{enrollment}', index: 0, note: '' }

  test('ticks the candidate the test resolved', () => {
    const list = ['#m-{enrollment}', 'input[name=m]']
    equal(isTestedCandidate(tested, list[0], 0, list), true)
    equal(isTestedCandidate(tested, list[1], 1, list), false)
  })

  test('a candidate inserted at the old index after the test is not ticked', () => {
    const edited = ['#new-untested', '#m-{enrollment}', 'input[name=m]']
    equal(isTestedCandidate(tested, edited[0], 0, edited), false)
  })

  test('matches by text when legacy overrides offset the index', () => {
    const offset: ProfileTestElement = { ok: true, candidate: 'input[name=m]', index: 2, note: '' }
    const list = ['#m-{enrollment}', 'input[name=m]']
    equal(isTestedCandidate(offset, list[1], 1, list), true)
  })

  test('a failed element ticks nothing', () => {
    equal(isTestedCandidate({ ok: false, candidate: null, index: null, note: '' }, '#a', 0, ['#a']), false)
  })
})

describe('profileEditRights', () => {
  test('an HOD forks the active profile instead of changing what the next run does', () => {
    const rights = profileEditRights(profile({ is_active: true }), 'hod')
    equal(rights.canEdit, true)
    equal(rights.canChangeBehaviour, false)
    equal(rights.forkOnChange, true)
  })

  test('the builtin profile is guarded the same way', () => {
    equal(profileEditRights(profile({ source: 'builtin' }), 'hod').forkOnChange, true)
  })

  test('an HOD edits an inactive profile in place', () => {
    const rights = profileEditRights(profile(), 'hod')
    equal(rights.canChangeBehaviour, true)
    equal(rights.forkOnChange, false)
    equal(rights.affectsNextRun, false)
  })

  test('an admin may change the active profile, flagged as affecting the next run', () => {
    const rights = profileEditRights(profile({ is_active: true }), 'admin')
    equal(rights.canChangeBehaviour, true)
    equal(rights.forkOnChange, false)
    equal(rights.affectsNextRun, true)
  })

  test('faculty cannot edit profiles', () => {
    const rights = profileEditRights(profile(), 'faculty')
    equal(rights.canEdit, false)
    equal(rights.canChangeBehaviour, false)
    equal(rights.forkOnChange, false)
  })
})
