import type { AutomationOverview, RunStatus } from '../../api/types'
import { RUN_STATUSES } from '../../api/types'
import { cn } from '../../lib/cn'
import { StatusPill } from '../ui/StatusPill'

/**
 * The worker pool as one slot per worker: filled slots are running a job.
 * The figures sit beside the slots, so the drawing never carries a number
 * on its own.
 */
export function WorkerPool({ workers }: { workers: AutomationOverview['workers'] }) {
  const slots = Math.max(workers.max, workers.busy)
  return (
    <div>
      <div className="flex items-baseline gap-2">
        <p className="text-3xl font-semibold tabular-nums text-ink">
          {workers.busy}
          <span className="text-lg text-ink-300"> / {workers.max}</span>
        </p>
        <p className="text-[13px] text-ink-500">workers busy</p>
      </div>
      <div
        className="mt-3 flex flex-wrap gap-1.5"
        role="img"
        aria-label={`${workers.busy} of ${workers.max} workers busy`}
      >
        {Array.from({ length: slots }, (_, index) => (
          <span
            key={index}
            className={cn(
              'h-7 w-10 rounded border',
              index < workers.busy
                ? 'animate-bar-pulse border-seal-dark/40 bg-seal'
                : 'border-line bg-paper',
            )}
          />
        ))}
      </div>
      <p className="mt-3 text-[13px] text-ink-500">
        <span className="font-mono font-medium tabular-nums text-ink">{workers.queued}</span>
        {' '}run{workers.queued === 1 ? '' : 's'} waiting in the queue
      </p>
    </div>
  )
}

/**
 * Runs per status as a meter list: one bar per status on a shared scale
 * (the largest count is full width), in a single hue. The status label and
 * count carry the meaning; the bar only shows proportion.
 */
export function StatusBreakdown({ byStatus }: { byStatus: AutomationOverview['by_status'] }) {
  const rows = RUN_STATUSES
    .map((status) => ({ status, count: byStatus[status] ?? 0 }))
    .filter((row) => row.count > 0)
  const extra = Object.entries(byStatus)
    .filter(([status, count]) => !RUN_STATUSES.includes(status as RunStatus) && (count ?? 0) > 0)
    .map(([status, count]) => ({ status, count: count ?? 0 }))
  const all = [...rows, ...extra]
  const total = all.reduce((sum, row) => sum + row.count, 0)
  const largest = Math.max(1, ...all.map((row) => row.count))

  if (all.length === 0) {
    return <p className="text-[13px] text-ink-300">No runs yet.</p>
  }

  return (
    <ul className="space-y-2">
      {all.map((row) => (
        <li
          key={row.status}
          className="grid grid-cols-[7.5rem_1fr_4.5rem] items-center gap-3"
          title={`${row.status}: ${row.count} of ${total}`}
        >
          <StatusPill status={row.status} className="justify-self-start" />
          <span className="h-2 rounded-full bg-seal-light">
            <span
              className="block h-full rounded-full bg-seal"
              style={{ width: `${Math.max(2, (row.count / largest) * 100)}%` }}
            />
          </span>
          <span className="text-right font-mono text-[12px] tabular-nums text-ink">
            {row.count}
            <span className="ml-1 text-ink-300">{Math.round((row.count / total) * 100)}%</span>
          </span>
        </li>
      ))}
    </ul>
  )
}
