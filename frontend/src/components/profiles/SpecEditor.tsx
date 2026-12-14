import { CheckCircle2, GitFork, RotateCcw, Save, XCircle } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

import { errorMessage } from '../../api/client'
import type { PortalProfile, ProfileInput } from '../../api/types'
import { useCreateProfile, useUpdateProfile } from '../../hooks/queries'
import { checkSpecText, profileEditRights, withCandidateFirst } from '../../lib/profiles'
import { Button } from '../ui/Button'
import { Banner } from '../ui/Feedback'
import { Input, Label, Textarea } from '../ui/Field'
import { Modal } from '../ui/Modal'

function pretty(spec: PortalProfile['spec']): string {
  return JSON.stringify(spec, null, 2)
}

/** A request from the elements table to put a candidate first in an element's list. */
export interface PromotionRequest {
  element: string
  candidate: string
  /** Changes on every request, so the same candidate can be asked for twice. */
  nonce: number
}

/**
 * Edit a profile's name, origin, notes and JSON spec. The JSON is parsed on
 * every keystroke so syntax errors show before saving; the server then runs
 * the full validation and its message is shown here verbatim. Only changed
 * fields are sent, and a spec or origin change makes the server bump the
 * version.
 *
 * The active profile drives the next run and the builtin one takes over
 * when nothing is active, so their origin and spec are guarded:
 * - an HOD's change to them is saved as a new inactive copy, which an
 *   exam-cell admin tests and activates (name and notes save in place);
 * - an admin saving them onto the active profile confirms first that it
 *   applies to the next run, or saves an inactive copy to test instead.
 *
 * The parent keys this component on the profile id and `updated_at`, so a
 * different profile or a newly saved version starts from a fresh form.
 */
export function SpecEditor({
  profile, role, promotion, onPromotionApplied, onForked,
}: {
  profile: PortalProfile
  role: string | undefined
  promotion?: PromotionRequest | null
  onPromotionApplied?: () => void
  /** A guarded change was saved as a new inactive profile. */
  onForked?: (id: number) => void
}) {
  const update = useUpdateProfile()
  const fork = useCreateProfile()
  const rights = profileEditRights(profile, role)
  const [name, setName] = useState(profile.name)
  const [origin, setOrigin] = useState(profile.origin)
  const [notes, setNotes] = useState(profile.notes)
  const [text, setText] = useState(() => pretty(profile.spec))
  const [serverError, setServerError] = useState('')
  const [confirmOpen, setConfirmOpen] = useState(false)

  const check = useMemo(() => checkSpecText(text), [text])
  const specChanged = text !== pretty(profile.spec)
  const originChanged = origin.trim() !== profile.origin
  const behaviourChanged = specChanged || originChanged
  const dirty = behaviourChanged || name !== profile.name || notes !== profile.notes
  const forks = rights.forkOnChange && behaviourChanged

  // "Use first" in the elements table edits the text here, so it goes
  // through the same review and the same guarded save as a hand edit.
  useEffect(() => {
    if (!promotion || !rights.canEdit) return
    const current = checkSpecText(text)
    if (current.ok) {
      setText(pretty(withCandidateFirst(current.spec, promotion.element, promotion.candidate)))
      setServerError('')
    } else {
      setServerError(`Fix the JSON below before adding a candidate: ${current.error}`)
    }
    onPromotionApplied?.()
    // Keyed on the request alone: each request applies once, to the text as it is then.
  }, [promotion?.nonce])

  const saveInPlace = () => {
    if (!check.ok) return
    const patch: Partial<ProfileInput> = {}
    if (name !== profile.name) patch.name = name.trim()
    if (originChanged) patch.origin = origin.trim()
    if (notes !== profile.notes) patch.notes = notes
    if (specChanged) patch.spec = check.spec
    setServerError('')
    setConfirmOpen(false)
    update.mutate(
      { id: profile.id, patch },
      { onError: (error) => setServerError(errorMessage(error, 'The server rejected this profile.')) },
    )
  }

  const saveAsCopy = () => {
    if (!check.ok) return
    setServerError('')
    setConfirmOpen(false)
    const base = name.trim() || profile.name
    fork.mutate(
      {
        name: base === profile.name ? `${base} (draft)` : base,
        origin: origin.trim(),
        spec: check.spec,
        notes: `Draft of "${profile.name}" v${profile.version}.${notes ? ` ${notes}` : ''}`,
        source: 'manual',
      },
      {
        onSuccess: (created) => onForked?.(created.id),
        onError: (error) => setServerError(errorMessage(error, 'The server rejected this profile.')),
      },
    )
  }

  const save = () => {
    if (!check.ok) return
    if (forks) saveAsCopy()
    else if (behaviourChanged && rights.affectsNextRun) setConfirmOpen(true)
    else saveInPlace()
  }

  return (
    <div className="space-y-4">
      {rights.forkOnChange ? (
        <Banner tone="warn" title={profile.is_active ? 'This is the active profile' : 'This is the builtin profile'}>
          {profile.is_active
            ? 'Its origin and locators drive the next live run, '
            : 'It becomes the active profile whenever no other is, so its origin and locators can drive live runs, '}
          so changes to them are saved as a new inactive copy. An exam-cell admin tests and
          activates it. The name and notes can be changed here directly.
        </Banner>
      ) : null}
      {rights.canChangeBehaviour && rights.affectsNextRun ? (
        <Banner tone="info" title="This is the active profile">
          Saved changes to the origin or spec apply to the next engine run and to the extension.
          To try a change first, save it as an inactive copy and test that.
        </Banner>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="profile-name">Name</Label>
          <Input
            id="profile-name"
            value={name}
            disabled={!rights.canEdit}
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        <div>
          <Label htmlFor="profile-origin" hint="scheme + host">Origin</Label>
          <Input
            id="profile-origin"
            className="font-mono"
            placeholder="https://exam.university.edu"
            value={origin}
            disabled={!rights.canEdit}
            onChange={(event) => setOrigin(event.target.value)}
          />
        </div>
      </div>
      <div>
        <Label htmlFor="profile-notes">Notes</Label>
        <Textarea
          id="profile-notes"
          rows={2}
          value={notes}
          disabled={!rights.canEdit}
          onChange={(event) => setNotes(event.target.value)}
        />
      </div>
      <div>
        <Label htmlFor="profile-spec" hint="docs/PORTAL_PROFILE_SPEC.md">Spec (JSON)</Label>
        <Textarea
          id="profile-spec"
          spellCheck={false}
          rows={22}
          className="font-mono text-[12px] leading-relaxed"
          value={text}
          readOnly={!rights.canEdit}
          onChange={(event) => setText(event.target.value)}
        />
        <p
          className={`mt-1.5 flex items-start gap-1.5 text-[12px] ${check.ok ? 'text-ok' : 'text-bad'}`}
          role="status"
        >
          {check.ok
            ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
            : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />}
          {check.ok
            ? `Valid JSON · ${Object.keys(check.spec.elements).length} elements`
              + (check.missing.length
                ? ` · ${check.missing.join(', ')} not set (builtin candidates will be used)`
                : '')
            : check.error}
        </p>
      </div>

      {serverError ? (
        <Banner tone="bad" title="The server rejected this profile">{serverError}</Banner>
      ) : null}

      {rights.canEdit ? (
        <div className="flex flex-wrap gap-2">
          <Button
            variant="primary"
            icon={forks ? <GitFork className="h-4 w-4" /> : <Save className="h-4 w-4" />}
            loading={update.isPending || fork.isPending}
            disabled={!dirty || !check.ok}
            onClick={save}
          >
            {forks
              ? 'Save as new inactive copy'
              : behaviourChanged ? `Save as version ${profile.version + 1}` : 'Save changes'}
          </Button>
          <Button
            variant="ghost"
            icon={<RotateCcw className="h-4 w-4" />}
            disabled={!dirty}
            onClick={() => {
              setName(profile.name)
              setOrigin(profile.origin)
              setNotes(profile.notes)
              setText(pretty(profile.spec))
              setServerError('')
            }}
          >
            Discard
          </Button>
        </div>
      ) : (
        <p className="text-[12px] text-ink-500">
          Only the Head of Department or the exam cell can edit portal profiles.
        </p>
      )}

      <Modal
        open={confirmOpen}
        title="Change the active profile?"
        description={`Saving creates version ${profile.version + 1} of "${profile.name}". The next engine run and the extension use it straight away, without a test.`}
        onClose={() => setConfirmOpen(false)}
        width="md"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmOpen(false)}>Cancel</Button>
            <Button variant="secondary" icon={<GitFork className="h-4 w-4" />} onClick={saveAsCopy}>
              Save as inactive copy
            </Button>
            <Button variant="primary" onClick={saveInPlace}>Apply to the next run</Button>
          </>
        }
      >
        <p className="text-[13px] leading-relaxed text-ink-500">
          {originChanged
            ? `The engine will sign in at ${origin.trim() || 'the Settings portal URL'} with the portal service account. `
            : ''}
          A wrong locator types marks into the wrong field, and the read-back check uses the
          same locator, so it would not catch it. An inactive copy can be tested on the portal
          first and then activated.
        </p>
      </Modal>
    </div>
  )
}
