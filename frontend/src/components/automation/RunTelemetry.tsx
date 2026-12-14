import {
  Bot, CalendarClock, Chrome, Clock, FileStack, Gauge, KeyRound, RefreshCcw, Server, Wrench,
} from 'lucide-react'
import type { ComponentType, ReactNode } from 'react'
import { Link } from 'react-router-dom'

import type { AutomationRun, RunMetrics } from '../../api/types'
import { isRunActive } from '../../api/types'
import { useProfile } from '../../hooks/queries'
import { cn } from '../../lib/cn'
import { formatDateTime, formatDuration, parseApiDate } from '../../lib/format'

function Chip({
  icon: Icon, label, children, tone = 'neutral', title,
}: {
  icon: ComponentType<{ className?: string }>
  label: string
  children: ReactNode
  tone?: 'neutral' | 'warn' | 'info'
  title?: string
}) {
  return (
    <div
      title={title}
      className={cn(
        'flex min-w-0 items-center gap-2 rounded-md border px-2.5 py-1.5',
        tone === 'warn' && 'border-warn/25 bg-warn-bg',
        tone === 'info' && 'border-info/25 bg-info-bg',
        tone === 'neutral' && 'border-line bg-white',
      )}
    >
      <Icon className="h-3.5 w-3.5 shrink-0 text-ink-500" aria-hidden />
      <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-300">{label}</span>
      <span className="min-w-0 truncate text-[12px] font-medium tabular-nums text-ink">{children}</span>
    </div>
  )
}

/** Wall-clock time of the run: the engine's figure once known, otherwise derived from timestamps. */
function runDuration(run: AutomationRun): number {
  if (run.duration_ms > 0) return run.duration_ms
  // A queued run has not started working yet; its started_at is the queue time.
  if (run.status === 'QUEUED') return 0
  const start = parseApiDate(run.started_at)
  if (Number.isNaN(start)) return 0
  if (run.finished_at) {
    const end = parseApiDate(run.finished_at)
    return Number.isNaN(end) ? 0 : Math.max(0, end - start)
  }
  return isRunActive(run.status) ? Math.max(0, Date.now() - start) : 0
}

/** Records per minute: the server's figure for a finished run, else derived from the run itself. */
function rowsPerMinute(run: AutomationRun, metrics: RunMetrics | undefined): number {
  if (metrics && metrics.rows_per_minute > 0) return metrics.rows_per_minute
  const duration = runDuration(run)
  return duration > 0 && run.processed_rows > 0 ? (run.processed_rows * 60_000) / duration : 0
}

/**
 * One line of engine telemetry: which channel and profile drove the run and
 * how much resilience it needed (retries, locator heals, re-logins), plus
 * page and timing figures.
 */
export function RunTelemetry({ run, metrics }: { run: AutomationRun; metrics?: RunMetrics }) {
  const { data: profile } = useProfile(run.profile_id)
  const extension = run.channel === 'extension' || run.mode === 'extension'
  const pace = rowsPerMinute(run, metrics)
  // Runs recorded before per-run telemetry only have the figures the metrics endpoint derives.
  const avgRowMs = run.avg_row_ms || metrics?.avg_row_ms || 0
  const p95RowMs = run.p95_row_ms || metrics?.p95_row_ms || 0

  return (
    <div className="flex flex-wrap gap-2">
      <Chip icon={extension ? Chrome : Server} label="Channel">
        {extension ? 'Chrome extension' : 'Playwright engine'}
        {run.worker_id ? <span className="ml-1 font-mono text-ink-300">{run.worker_id}</span> : null}
      </Chip>
      {run.profile_name || profile ? (
        <Chip
          icon={Bot}
          label="Profile"
          title={profile ? 'Version shown is the profile\'s current version' : undefined}
        >
          <Link to={`/portal-profiles?id=${run.profile_id ?? ''}`} className="hover:underline">
            {run.profile_name || profile?.name}
          </Link>
          {profile ? <span className="ml-1 font-mono text-ink-300">v{profile.version}</span> : null}
        </Chip>
      ) : null}
      <Chip icon={RefreshCcw} label="Retries" tone={run.retry_count ? 'warn' : 'neutral'}>
        {run.retry_count}
      </Chip>
      <Chip icon={Wrench} label="Heals" tone={run.heal_count ? 'info' : 'neutral'}
        title="Times a fallback locator was used because the first candidate no longer matched">
        {run.heal_count}
      </Chip>
      <Chip icon={KeyRound} label="Re-logins" tone={run.relogin_count ? 'warn' : 'neutral'}>
        {run.relogin_count}
      </Chip>
      <Chip icon={FileStack} label="Pages">{run.page_count || '—'}</Chip>
      <Chip icon={Gauge} label="Per row" title="Average and 95th percentile time to fill one record">
        {formatDuration(avgRowMs)}
        <span className="ml-1 text-ink-300">p95 {formatDuration(p95RowMs)}</span>
      </Chip>
      <Chip icon={Clock} label="Duration">
        {formatDuration(runDuration(run))}
        {pace > 0 ? (
          <span className="ml-1 text-ink-300">{pace.toFixed(1)} rows/min</span>
        ) : null}
      </Chip>
      {run.status === 'QUEUED' ? (
        <Chip icon={CalendarClock} label="Queue" tone="info">
          priority {run.priority}
          {run.scheduled_for ? ` · not before ${formatDateTime(run.scheduled_for)}` : ''}
        </Chip>
      ) : null}
    </div>
  )
}
