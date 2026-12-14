import {
  Bot, Cpu, FileStack, KeyRound, ListOrdered, PackageOpen, RefreshCcw, Wrench,
} from 'lucide-react'
import type { ComponentType } from 'react'
import { Link } from 'react-router-dom'

import { StatusBreakdown, WorkerPool } from '../components/automation/EnginePanels'
import { FleetTable } from '../components/automation/FleetTable'
import { AppShell } from '../components/layout/AppShell'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Banner, Spinner, StatTile } from '../components/ui/Feedback'
import { useActiveProfile, useAutomationOverview } from '../hooks/queries'
import { formatCount, formatRate } from '../lib/format'

interface Stage {
  icon: ComponentType<{ className?: string }>
  title: string
  body: string
}

/** How a run moves through the engine; mirrors docs/PORTAL_PROFILE_SPEC.md sections 1, 4 and 5. */
const STAGES: Stage[] = [
  {
    icon: ListOrdered,
    title: 'Queue',
    body: 'Starting a run writes a QUEUED row. Priority and an optional start time decide the order.',
  },
  {
    icon: Cpu,
    title: 'Worker',
    body: 'A pool of workers claims the highest-priority due run and sends a heartbeat. Runs orphaned by a crash are marked INTERRUPTED and resume from their checkpoint.',
  },
  {
    icon: Bot,
    title: 'Profile-driven Playwright',
    body: 'The active portal profile supplies paths and an ordered list of locator candidates for every element. No portal is hard-coded.',
  },
  {
    icon: Wrench,
    title: 'Self-healing locators',
    body: 'When the first candidate stops matching, the next one is tried. Every fallback is logged as a heal and counted against the profile.',
  },
  {
    icon: RefreshCcw,
    title: 'Retries and circuit breaker',
    body: 'Transient errors are retried with exponential backoff and jitter. Too many consecutive failures open the circuit and stop the run cleanly.',
  },
  {
    icon: KeyRound,
    title: 'Session recovery',
    body: 'If the portal session expires mid-sheet, the engine signs in again and continues from the same record.',
  },
  {
    icon: FileStack,
    title: 'Pagination',
    body: 'Multi-page sheets are walked with Save & Next until the preview, and the page count is reported.',
  },
  {
    icon: PackageOpen,
    title: 'Trace and read-back',
    body: 'Each run can save a Playwright trace and video. After a live submit the records page is read back and compared mark by mark.',
  },
]

export function AutomationConsolePage() {
  const { data: overview, isLoading, isError } = useAutomationOverview()
  const { data: profile } = useActiveProfile()

  return (
    <AppShell
      title="Automation console"
      subtitle="Worker pool, run health and every run across all batches"
    >
      {isLoading ? <Spinner label="Loading engine status" /> : null}
      {isError && !overview ? (
        <Banner tone="bad" className="mb-5" title="Engine status unavailable">
          The automation overview could not be loaded. The run list below may still work.
        </Banner>
      ) : null}

      {overview ? (
        <>
          <div className="mb-5 grid gap-5 lg:grid-cols-[1fr_2fr]">
            <Card>
              <CardHeader title="Worker pool" eyebrow="Job queue" />
              <CardBody className="space-y-4">
                <WorkerPool workers={overview.workers} />
                <p className="border-t border-line pt-3 text-[12px] leading-relaxed text-ink-500">
                  Active profile:{' '}
                  {profile ? (
                    <Link to={`/portal-profiles?id=${profile.id}`} className="font-medium text-seal hover:underline">
                      {profile.name} · v{profile.version}
                    </Link>
                  ) : '—'}
                  . Pool size is set under{' '}
                  <Link to="/settings" className="text-seal underline">Settings → Automation engine</Link>.
                </p>
              </CardBody>
            </Card>

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <StatTile label="Runs" value={formatCount(overview.totals.runs)} />
              <StatTile label="Rows filled" value={formatCount(overview.totals.rows_filled)} />
              <StatTile
                label="Success rate"
                value={formatRate(overview.totals.success_rate)}
                hint="of finished runs"
              />
              <StatTile
                label="Last 24 h"
                value={formatCount(overview.last_24h.runs)}
                hint={`${formatCount(overview.last_24h.rows)} rows`}
              />
              <StatTile
                label="Locator heals"
                value={formatCount(overview.totals.heals)}
                tone={overview.totals.heals ? 'info' : 'neutral'}
                hint="fallback candidate used"
              />
              <StatTile
                label="Retries"
                value={formatCount(overview.totals.retries)}
                tone={overview.totals.retries ? 'warn' : 'neutral'}
                hint="transient errors absorbed"
              />
              <StatTile
                label="Re-logins"
                value={formatCount(overview.totals.relogins)}
                tone={overview.totals.relogins ? 'warn' : 'neutral'}
                hint="expired sessions recovered"
              />
              <StatTile
                label="Queued"
                value={overview.workers.queued}
                tone={overview.workers.queued ? 'info' : 'neutral'}
              />
            </div>
          </div>

          <div className="mb-5 grid gap-5 lg:grid-cols-[1fr_2fr]">
            <Card>
              <CardHeader title="Runs by status" eyebrow="All time" />
              <CardBody>
                <StatusBreakdown byStatus={overview.by_status} />
              </CardBody>
            </Card>
            <EngineExplainer />
          </div>
        </>
      ) : null}

      {!overview && !isLoading ? <div className="mb-5"><EngineExplainer /></div> : null}

      <FleetTable />
    </AppShell>
  )
}

function EngineExplainer() {
  return (
    <Card>
      <CardHeader
        title="How the engine works"
        eyebrow="Queue → worker → browser"
        description="The same portal profile drives this engine and the Chrome extension."
      />
      <CardBody>
        <ol className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
          {STAGES.map(({ icon: Icon, title, body }, index) => (
            <li key={title} className="flex gap-3">
              <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-seal-light text-seal">
                <Icon className="h-3.5 w-3.5" aria-hidden />
              </span>
              <div className="min-w-0">
                <p className="text-[13px] font-semibold text-ink">
                  <span className="mr-1.5 font-mono text-[11px] text-ink-300">{index + 1}</span>
                  {title}
                </p>
                <p className="mt-0.5 text-[12px] leading-relaxed text-ink-500">{body}</p>
              </div>
            </li>
          ))}
        </ol>
      </CardBody>
    </Card>
  )
}
