import { ArrowRight, CheckCircle2, PlugZap, RefreshCw, XCircle } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'

import { errorMessage } from '../../api/client'
import { syncMockPortal, testPortal } from '../../api/endpoints'
import type { PortalTestResult } from '../../api/types'
import { useActiveProfile, useToast } from '../../hooks/queries'
import { Button } from '../ui/Button'
import { Card, CardBody, CardHeader } from '../ui/Card'
import { Banner } from '../ui/Feedback'
import { Input, Label, Textarea, Toggle } from '../ui/Field'

const SELECTOR_EXAMPLE = `{
  "MARKS_INPUT": "input[name='m_{enrollment}']",
  "PREVIEW_SUBMIT": "#btn-preview"
}`

interface PortalCardProps {
  values: Record<string, string>
  set: (key: string, value: string) => void
  isAdmin: boolean
  dirty: boolean
}

export function PortalCard({ values, set, isAdmin, dirty }: PortalCardProps) {
  const toast = useToast()
  const [testing, setTesting] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [result, setResult] = useState<PortalTestResult | null>(null)
  const headless = String(values.portal_headless).toLowerCase() === 'true'
  const { data: profile } = useActiveProfile()

  const runTest = async () => {
    setTesting(true)
    setResult(null)
    try {
      setResult(await testPortal())
    } catch (caught) {
      toast('error', errorMessage(caught, 'The connection test failed.'))
    } finally {
      setTesting(false)
    }
  }

  const runSync = async () => {
    setSyncing(true)
    try {
      const outcome = await syncMockPortal()
      toast('success', `Sent ${outcome.sheets} mark sheet(s) and ${outcome.students} student(s) to the portal.`)
    } catch (caught) {
      toast('error', errorMessage(caught, 'Sync failed.'))
    } finally {
      setSyncing(false)
    }
  }

  return (
    <Card>
      <CardHeader
        title="Examination portal"
        eyebrow="Automation target"
        description="Where the browser engine signs in and enters marks. The password is stored on the server and never sent back to the browser."
      />
      <CardBody className="space-y-4">
        <div>
          <Label htmlFor="purl">Portal URL</Label>
          <Input
            id="purl"
            className="font-mono"
            placeholder="https://exam.university.edu"
            value={values.portal_url ?? ''}
            onChange={(event) => set('portal_url', event.target.value)}
          />
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <Label htmlFor="puser">User ID</Label>
            <Input
              id="puser"
              className="font-mono"
              autoComplete="off"
              value={values.portal_username ?? ''}
              onChange={(event) => set('portal_username', event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="ppass">Password</Label>
            <Input
              id="ppass"
              type="password"
              className="font-mono"
              autoComplete="new-password"
              value={values.portal_password ?? ''}
              onChange={(event) => set('portal_password', event.target.value)}
            />
          </div>
        </div>
        <Toggle
          checked={headless}
          onChange={(next) => set('portal_headless', next ? 'true' : 'false')}
          label="Run the browser headless"
          description="Turn this off to watch Chromium type into the portal on the server's screen."
        />

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-seal/20 bg-seal-light px-3 py-2.5">
          <div className="min-w-0">
            <p className="text-[13px] font-medium text-ink">
              Locators come from the active portal profile
            </p>
            <p className="mt-0.5 truncate text-[12px] text-ink-500">
              {profile ? `${profile.name} · v${profile.version}` : 'Paths, ordered locator candidates and flow for this portal'}
            </p>
          </div>
          <Link
            to="/portal-profiles"
            className="inline-flex shrink-0 items-center gap-1 text-[13px] font-medium text-seal hover:underline"
          >
            Portal profiles <ArrowRight className="h-3.5 w-3.5" aria-hidden />
          </Link>
        </div>

        <details className="rounded-md border border-line bg-paper px-3 py-2">
          <summary className="cursor-pointer text-[13px] font-medium text-ink">
            Legacy overrides
          </summary>
          <p className="mt-2 text-[12px] leading-relaxed text-ink-500">
            Kept for older set-ups. Each entry is put in front of the matching element's
            candidates in the active profile (<span className="font-mono">MARKS_INPUT</span> →
            <span className="font-mono"> marks_input</span>, <span className="font-mono">PREVIEW_SUBMIT</span> →
            <span className="font-mono"> preview_submit</span>, …). Templates may use
            <span className="font-mono"> {'{portal_code}'}</span> and
            <span className="font-mono"> {'{enrollment}'}</span>. Prefer editing the profile;
            leave this as <span className="font-mono">{'{}'}</span>.
          </p>
          <Textarea
            rows={5}
            className="mt-2 font-mono text-[12px]"
            spellCheck={false}
            placeholder={SELECTOR_EXAMPLE}
            value={values.portal_selectors ?? '{}'}
            onChange={(event) => set('portal_selectors', event.target.value)}
          />
        </details>

        {isAdmin ? (
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              size="sm"
              icon={<PlugZap className="h-4 w-4" />}
              loading={testing}
              onClick={() => void runTest()}
            >
              Test connection
            </Button>
            <Button
              variant="ghost"
              size="sm"
              icon={<RefreshCw className="h-4 w-4" />}
              loading={syncing}
              onClick={() => void runSync()}
              title="Only for the bundled mock portal: copies courses, exams and rosters to it"
            >
              Sync roster to mock portal
            </Button>
          </div>
        ) : null}
        {dirty && isAdmin ? (
          <p className="text-[12px] text-ink-500">Save your changes first; the test uses the saved settings.</p>
        ) : null}

        {result ? (
          <div className="space-y-3 rounded-md border border-line bg-white p-3">
            <Banner tone={result.ok ? 'ok' : 'bad'}>
              {result.ok
                ? `Connected in ${(result.elapsed_ms / 1000).toFixed(1)} s.`
                : 'The portal could not be reached or rejected the sign in.'}
            </Banner>
            <ul className="space-y-1 text-[12px]">
              {result.steps.map((step) => (
                <li key={step.step} className="flex gap-2">
                  {step.ok
                    ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ok" />
                    : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-bad" />}
                  <span><span className="font-medium">{step.step}:</span> {step.detail}</span>
                </li>
              ))}
            </ul>
            {result.ok && result.coverage.length > 0 ? (
              <div>
                <p className="mb-1 font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">
                  Exams with a matching portal sheet
                </p>
                <ul className="space-y-0.5 text-[12px]">
                  {result.coverage.map((item) => (
                    <li key={item.exam_id} className={item.found ? 'text-ok' : 'text-bad'}>
                      {item.found ? '✓' : '✗'} {item.label}{' '}
                      <span className="font-mono text-ink-500">({item.portal_code})</span>
                    </li>
                  ))}
                </ul>
                {result.coverage.some((item) => !item.found) ? (
                  <p className="mt-1 text-[12px] text-ink-500">
                    Missing sheets: fix the portal code under Master data → Exams, or sync the
                    roster if you are using the mock portal.
                  </p>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}
      </CardBody>
    </Card>
  )
}
