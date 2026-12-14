import {
  CheckCircle2, Copy, Download, FileUp, FlaskConical, PackageCheck, Radio, Trash2,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent } from 'react'
import { useSearchParams } from 'react-router-dom'

import { errorMessage } from '../api/client'
import type { PortalProfile, PortalProfileSpec, ProfileTestResult } from '../api/types'
import { AppShell } from '../components/layout/AppShell'
import { ElementsTable } from '../components/profiles/ElementsTable'
import { ProfileTestPanel } from '../components/profiles/ProfileTestPanel'
import { SpecEditor } from '../components/profiles/SpecEditor'
import type { PromotionRequest } from '../components/profiles/SpecEditor'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Banner, EmptyState, Spinner } from '../components/ui/Feedback'
import { Pill } from '../components/ui/StatusPill'
import {
  useActivateProfile, useActiveProfile, useCreateProfile, useDeleteProfile, useExportProfile,
  useProfiles, useTestProfile, useToast,
} from '../hooks/queries'
import { cn } from '../lib/cn'
import { formatDateTime, formatRelative } from '../lib/format'
import { checkSpecText, healTotal } from '../lib/profiles'
import { useAuthStore } from '../stores/authStore'

const SOURCE_LABEL: Record<string, string> = {
  builtin: 'Builtin',
  recorder: 'Recorded',
  manual: 'Manual',
  import: 'Imported',
}

/**
 * Read an uploaded file as a profile. Accepts the bare spec (what Export
 * downloads) or a `{name, origin, spec, notes}` wrapper.
 */
function profileFromFile(text: string, filename: string) {
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw new Error(`${filename} is not valid JSON.`)
  }
  const wrapper = parsed as { name?: unknown; origin?: unknown; notes?: unknown; spec?: unknown }
  const specValue = wrapper && typeof wrapper.spec === 'object' && wrapper.spec ? wrapper.spec : parsed
  const check = checkSpecText(JSON.stringify(specValue))
  if (!check.ok) throw new Error(`${filename}: ${check.error}`)
  const spec: PortalProfileSpec = check.spec
  const stem = filename.replace(/\.json$/i, '')
  return {
    name: (typeof wrapper.name === 'string' && wrapper.name) || spec.name || stem,
    origin: (typeof wrapper.origin === 'string' && wrapper.origin) || spec.origin || '',
    notes: typeof wrapper.notes === 'string' ? wrapper.notes : `Imported from ${filename}`,
    spec,
  }
}

export function PortalProfilesPage() {
  const role = useAuthStore((state) => state.user?.role)
  const isManager = role === 'admin' || role === 'hod'
  const toast = useToast()

  const { data: profiles, isLoading, isError, error, refetch } = useProfiles()
  // Asking for the active profile seeds the builtin one on a fresh install;
  // reload the list once that has happened.
  const { data: active } = useActiveProfile()
  const listIsEmpty = profiles?.length === 0
  useEffect(() => {
    if (listIsEmpty && active) void refetch()
  }, [listIsEmpty, active, refetch])
  const createProfile = useCreateProfile()
  const [params, setParams] = useSearchParams()
  const fileInput = useRef<HTMLInputElement>(null)

  const requested = Number(params.get('id'))
  const selected = profiles?.find((profile) => profile.id === requested)
    ?? profiles?.find((profile) => profile.is_active)
    ?? profiles?.[0]

  const select = (id: number) => {
    const next = new URLSearchParams(params)
    next.set('id', String(id))
    setParams(next, { replace: true })
  }

  const importFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    try {
      const input = profileFromFile(await file.text(), file.name)
      createProfile.mutate(
        { ...input, source: 'import' },
        {
          onSuccess: (profile) => select(profile.id),
          onError: (caught) => toast('error', errorMessage(caught, 'The server rejected that profile.')),
        },
      )
    } catch (caught) {
      toast('error', caught instanceof Error ? caught.message : 'Could not read that file.')
    }
  }

  return (
    <AppShell
      title="Portal profiles"
      subtitle="How the engine and the extension find every field on an examination portal"
    >
      {isLoading ? <Spinner label="Loading profiles" /> : null}
      {isError ? (
        <Banner tone="bad" title="Profiles unavailable">{errorMessage(error)}</Banner>
      ) : null}

      {profiles ? (
        <div className="grid gap-5 lg:grid-cols-[19rem_1fr]">
          <Card className="self-start">
            <CardHeader
              title="Profiles"
              eyebrow={`${profiles.length} saved`}
              actions={isManager ? (
                <>
                  <input
                    ref={fileInput}
                    type="file"
                    accept="application/json,.json"
                    className="hidden"
                    onChange={(event) => void importFile(event)}
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={<FileUp className="h-3.5 w-3.5" />}
                    loading={createProfile.isPending}
                    onClick={() => fileInput.current?.click()}
                  >
                    Import
                  </Button>
                </>
              ) : undefined}
            />
            {profiles.length === 0 ? (
              <EmptyState
                title="No profiles yet"
                message="The builtin profile is created the first time the engine or this page asks for the active one."
              />
            ) : (
              <ul className="divide-y divide-line">
                {profiles.map((profile) => (
                  <li key={profile.id}>
                    <button
                      type="button"
                      onClick={() => select(profile.id)}
                      className={cn(
                        'w-full px-5 py-3 text-left transition-colors hover:bg-paper',
                        selected?.id === profile.id && 'bg-seal-light/60',
                      )}
                    >
                      <div className="flex items-center gap-2">
                        <p className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink">
                          {profile.name}
                        </p>
                        {profile.is_active ? <Pill tone="ok">Active</Pill> : null}
                      </div>
                      <p className="mt-0.5 truncate font-mono text-[11px] text-ink-500">
                        {profile.origin || 'no origin'}
                      </p>
                      <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                        <Pill tone={profile.source === 'recorder' && !profile.is_active ? 'warn' : 'neutral'}>
                          {SOURCE_LABEL[profile.source] ?? profile.source}
                        </Pill>
                        <span className="font-mono text-[11px] text-ink-300">v{profile.version}</span>
                        <span className="font-mono text-[11px] text-ink-300">
                          · {healTotal(profile)} heals
                        </span>
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          {selected ? (
            <ProfileDetail
              key={selected.id}
              profile={selected}
              role={role}
              onCreated={select}
            />
          ) : null}
        </div>
      ) : null}
    </AppShell>
  )
}

/** A test result and the profile version it ran against. */
interface TestRecord {
  version: number
  result: ProfileTestResult
}

function ProfileDetail({
  profile, role, onCreated,
}: {
  profile: PortalProfile
  role: string | undefined
  onCreated: (id: number) => void
}) {
  const isAdmin = role === 'admin'
  const isManager = role === 'admin' || role === 'hod'
  const toast = useToast()
  const activate = useActivateProfile()
  const remove = useDeleteProfile()
  const test = useTestProfile()
  const exportProfile = useExportProfile()
  const duplicate = useCreateProfile()
  const [tested, setTested] = useState<TestRecord | null>(null)
  const [promotion, setPromotion] = useState<PromotionRequest | null>(null)
  // A test only vouches for the version it ran against. Saving a new spec or
  // origin bumps the version, and the old result must not look current
  // (or tick candidates it never tried) next to the Activate button.
  const result = tested && tested.version === profile.version ? tested.result : null
  const staleTest = tested && tested.version !== profile.version ? tested : null

  const builtin = profile.source === 'builtin'
  const deleteBlocked = profile.is_active || builtin
  const paths = Object.entries(profile.spec.paths ?? {})
  const flow = Object.entries(profile.spec.flow ?? {})

  return (
    <div className="min-w-0 space-y-5">
      {profile.source === 'recorder' && !profile.is_active ? (
        <Banner tone="warn" title="Recorded by extension - review and activate">
          The Chrome extension's recorder built this profile by watching someone use the
          portal. Check the candidates below, run a test, then activate it so the engine and
          the extension both use it.
        </Banner>
      ) : null}

      <Card>
        <CardHeader
          title={profile.name}
          eyebrow={`${SOURCE_LABEL[profile.source] ?? profile.source} profile · version ${profile.version}`}
          description={profile.notes || undefined}
          actions={
            <div className="flex flex-wrap justify-end gap-2">
              {profile.is_active ? (
                <Pill tone="ok" className="h-8 gap-1.5 px-3">
                  <Radio className="h-3.5 w-3.5" aria-hidden /> Active
                </Pill>
              ) : isAdmin ? (
                <Button
                  size="sm"
                  variant="primary"
                  icon={<CheckCircle2 className="h-3.5 w-3.5" />}
                  loading={activate.isPending}
                  onClick={() => activate.mutate(profile.id)}
                >
                  Activate
                </Button>
              ) : null}
              {isAdmin ? (
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<FlaskConical className="h-3.5 w-3.5" />}
                  loading={test.isPending}
                  onClick={() => {
                    const version = profile.version
                    setTested(null)
                    test.mutate(profile.id, {
                      onSuccess: (outcome) => setTested({ version, result: outcome }),
                    })
                  }}
                >
                  Test on portal
                </Button>
              ) : null}
              <Button
                size="sm"
                variant="secondary"
                icon={<Download className="h-3.5 w-3.5" />}
                loading={exportProfile.isPending}
                onClick={() => exportProfile.mutate(profile)}
              >
                Export
              </Button>
              {isManager ? (
                <Button
                  size="sm"
                  variant="ghost"
                  icon={<Copy className="h-3.5 w-3.5" />}
                  loading={duplicate.isPending}
                  title="Create an editable copy (inactive)"
                  onClick={() => duplicate.mutate(
                    {
                      name: `${profile.name} (copy)`,
                      origin: profile.origin,
                      spec: profile.spec,
                      notes: `Copied from "${profile.name}" v${profile.version}`,
                      source: 'manual',
                    },
                    {
                      onSuccess: (created) => onCreated(created.id),
                      onError: (caught) => toast('error', errorMessage(caught, 'Could not copy that profile.')),
                    },
                  )}
                >
                  Duplicate
                </Button>
              ) : null}
              {isAdmin ? (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="Delete profile"
                  icon={<Trash2 className="h-3.5 w-3.5" />}
                  disabled={deleteBlocked}
                  loading={remove.isPending}
                  title={deleteBlocked
                    ? 'The active profile and the builtin profile cannot be deleted'
                    : 'Delete this profile'}
                  onClick={() => {
                    if (window.confirm(`Delete the profile "${profile.name}"? This cannot be undone.`)) {
                      remove.mutate(profile.id)
                    }
                  }}
                />
              ) : null}
            </div>
          }
        />
        <CardBody>
          <dl className="grid gap-x-6 gap-y-3 text-[13px] sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <dt className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">Origin</dt>
              <dd className="mt-0.5 break-all font-mono text-[12px] text-ink">{profile.origin || '—'}</dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">Heals recorded</dt>
              <dd className="mt-0.5 font-mono text-ink">{healTotal(profile)}</dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">Updated</dt>
              <dd className="mt-0.5 text-ink" title={formatDateTime(profile.updated_at)}>
                {formatRelative(profile.updated_at)}
              </dd>
            </div>
            <div>
              <dt className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">Created</dt>
              <dd className="mt-0.5 text-ink">{formatDateTime(profile.created_at)}</dd>
            </div>
          </dl>
          {paths.length > 0 || flow.length > 0 ? (
            <div className="mt-4 flex flex-wrap gap-1.5 border-t border-line pt-3">
              {paths.map(([key, value]) => (
                <span key={key} className="rounded border border-line bg-paper px-2 py-0.5 font-mono text-[11px] text-ink-500">
                  {key} <span className="text-ink">{value}</span>
                </span>
              ))}
              {flow.map(([key, value]) => (
                <span key={key} className="rounded border border-seal/20 bg-seal-light px-2 py-0.5 font-mono text-[11px] text-seal">
                  {key} {String(value)}
                </span>
              ))}
            </div>
          ) : null}
          {builtin ? (
            <p className="mt-3 flex items-center gap-1.5 text-[12px] text-ink-500">
              <PackageCheck className="h-3.5 w-3.5" aria-hidden />
              Shipped with the engine for the bundled portal. Duplicate it to adapt it to another portal.
            </p>
          ) : null}
        </CardBody>
      </Card>

      {test.isPending ? (
        <Card>
          <CardBody>
            <Spinner label="Signing in and resolving every element on the portal" />
          </CardBody>
        </Card>
      ) : null}

      {result ? (
        <Card>
          <CardHeader title="Test result" eyebrow={`Live portal check · version ${tested?.version}`} />
          <CardBody>
            <ProfileTestPanel result={result} />
          </CardBody>
        </Card>
      ) : null}

      {staleTest ? (
        <Banner tone="warn" title="The last test no longer applies">
          It ran against version {staleTest.version}; the profile is now version {profile.version}.
          {isAdmin ? ' Test it again before activating it.' : ' An exam-cell admin should test it again.'}
        </Banner>
      ) : null}

      <Card>
        <CardHeader
          title="Elements"
          eyebrow="Ordered locator candidates"
          description="The first candidate that resolves wins. Using any later one (or an AI suggestion) is a heal, which is logged on the run and counted here."
        />
        <CardBody>
          <ElementsTable
            profile={profile}
            test={result}
            onPromote={isManager ? (element, candidate) => {
              setPromotion({ element, candidate, nonce: Date.now() })
              document.getElementById('profile-spec')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
              toast('info', `Put ${candidate} first for ${element} in the editor below. Review it, then save.`)
            } : undefined}
          />
        </CardBody>
      </Card>

      <Card>
        <CardHeader
          title="Edit profile"
          eyebrow="JSON spec"
          description="Saving a changed spec or origin creates a new version. Runs record which profile and version they used."
        />
        <CardBody>
          <SpecEditor
            key={`${profile.id}-${profile.updated_at}`}
            profile={profile}
            role={role}
            promotion={promotion}
            onPromotionApplied={() => setPromotion(null)}
            onForked={onCreated}
          />
        </CardBody>
      </Card>
    </div>
  )
}
