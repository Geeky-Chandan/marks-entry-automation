import { ArrowRight, Bot } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

import { useAutomationOverview } from '../../hooks/queries'
import { formatRate, formatRelative } from '../../lib/format'
import { Card } from '../ui/Card'
import { StatusPill } from '../ui/StatusPill'

function Figure({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">{label}</p>
      <div className="mt-1 text-[15px] font-semibold tabular-nums text-ink">{children}</div>
    </div>
  )
}

/** Compact engine status for the dashboard; the full view is the automation console. */
export function AutomationHealth() {
  const { data: overview, isError } = useAutomationOverview(15_000)
  const last = overview?.recent?.[0]

  return (
    <Card className="mb-6">
      <div className="flex flex-wrap items-center gap-x-8 gap-y-4 px-5 py-4">
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-md bg-seal-light text-seal">
            <Bot className="h-5 w-5" aria-hidden />
          </span>
          <div>
            <p className="font-mono text-[11px] uppercase tracking-[0.16em] text-ink-300">Automation health</p>
            <p className="text-[13px] text-ink-500">
              {isError && !overview ? 'Engine status unavailable' : 'Playwright workers and job queue'}
            </p>
          </div>
        </div>

        {overview ? (
          <>
            <Figure label="Workers busy">
              {overview.workers.busy}
              <span className="text-ink-300"> / {overview.workers.max}</span>
            </Figure>
            <Figure label="Queued">{overview.workers.queued}</Figure>
            <Figure label="Success rate">{formatRate(overview.totals.success_rate)}</Figure>
            <Figure label="Last run">
              {last ? (
                <Link
                  to={`/batch/${last.batch_id}/run/${last.id}`}
                  className="flex items-center gap-2 text-[13px] font-medium hover:underline"
                >
                  #{last.id} <StatusPill status={last.status} />
                  <span className="font-normal text-ink-500">{formatRelative(last.started_at)}</span>
                </Link>
              ) : <span className="text-[13px] font-normal text-ink-300">none yet</span>}
            </Figure>
          </>
        ) : null}

        <Link
          to="/automation"
          className="ml-auto inline-flex items-center gap-1 text-[13px] font-medium text-seal hover:underline"
        >
          Open console <ArrowRight className="h-3.5 w-3.5" aria-hidden />
        </Link>
      </div>
    </Card>
  )
}
