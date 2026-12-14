import { AlertTriangle, CornerDownRight, Wrench, XCircle } from 'lucide-react'
import { memo, useMemo, useState } from 'react'

import type { AutomationEvent, RunTimelineStep } from '../../api/types'
import { isHeal, isNestedStep, isRowOutcome, summarizeTimeline } from '../../lib/automation'
import type { TimedStep } from '../../lib/automation'
import { cn } from '../../lib/cn'
import { formatDuration } from '../../lib/format'

/** Rows rendered before "Show all": a 500-record batch logs well over a thousand timed steps. */
const VISIBLE_STEPS = 150

type Order = 'sequence' | 'slowest'

/**
 * Timed steps of the run. The event log already in the cache is the source
 * (the metrics endpoint's `timeline` holds the same rows), so a live run
 * needs no extra polling; `timeline` is only a fallback when no events are
 * loaded.
 */
function timedSource(events: AutomationEvent[], timeline?: RunTimelineStep[]): TimedStep[] {
  if (events.length === 0) return timeline ?? []
  return events.map((event) => ({
    seq: event.sequence, action: event.action,
    duration_ms: event.duration_ms, status: event.status,
  }))
}

/**
 * A horizontal duration bar per step, all on one scale (the slowest step is
 * full width), so slow pages, retries and heals stand out at a glance.
 * Run-level summaries (`run.finish` carries the whole run's duration) are
 * left out so they cannot flatten every real step; steps timed inside
 * another (a re-login during a page save) are shown but not counted twice.
 * One hue for every bar; failed or warning steps add an icon and a label,
 * never colour alone.
 */
export function StepTimeline({
  events, timeline, runDurationMs = 0,
}: {
  events: AutomationEvent[]
  timeline?: RunTimelineStep[]
  /** Wall-clock duration of the whole run, shown next to the step total. */
  runDurationMs?: number
}) {
  const [order, setOrder] = useState<Order>('sequence')
  const [showAll, setShowAll] = useState(false)

  const summary = useMemo(() => summarizeTimeline(timedSource(events, timeline)), [events, timeline])
  // A step is marked healed when it is the heal itself or the outcome of a
  // record whose locators needed a heal.
  const healed = useMemo(() => {
    const heals = events.filter(isHeal)
    if (heals.length === 0) return new Set<number>()
    const rows = new Set(heals.map((event) => event.batch_row_id).filter((id): id is number => id !== null))
    return new Set([
      ...heals.map((event) => event.sequence),
      ...events
        .filter((event) => isRowOutcome(event) && event.batch_row_id !== null && rows.has(event.batch_row_id))
        .map((event) => event.sequence),
    ])
  }, [events])

  const ordered = useMemo(() => (order === 'slowest'
    ? [...summary.steps].sort((a, b) => b.duration_ms - a.duration_ms)
    : summary.steps), [summary.steps, order])

  const { steps, totalMs, longestMs, slowest } = summary
  if (steps.length === 0) {
    return (
      <p className="rounded-md border border-dashed border-line bg-white px-4 py-6 text-center text-[13px] text-ink-300">
        No timed steps yet. Durations appear as the engine completes each action.
      </p>
    )
  }

  // In sequence order the newest steps matter most on a live run; slowest-first keeps the top.
  const hidden = showAll ? 0 : Math.max(0, ordered.length - VISIBLE_STEPS)
  const shown = hidden === 0 ? ordered
    : order === 'slowest' ? ordered.slice(0, VISIBLE_STEPS) : ordered.slice(-VISIBLE_STEPS)

  return (
    <div>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <p className="text-[12px] text-ink-500">
          {steps.length} timed steps · {formatDuration(totalMs)} of step time
          {runDurationMs > 0 ? <> · run took {formatDuration(runDurationMs)}</> : null}
          {slowest ? (
            <> · slowest <span className="font-mono text-ink">{slowest.action}</span> ({formatDuration(longestMs)})</>
          ) : null}
        </p>
        <div className="flex gap-1" role="group" aria-label="Order steps">
          {(['sequence', 'slowest'] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={order === option}
              onClick={() => setOrder(option)}
              className={cn(
                'rounded border px-2 py-0.5 text-[11px] transition-colors',
                order === option
                  ? 'border-seal bg-seal text-white'
                  : 'border-line bg-white text-ink-500 hover:bg-paper',
              )}
            >
              {option === 'sequence' ? 'In order' : 'Slowest first'}
            </button>
          ))}
        </div>
      </div>
      <ol className="max-h-[22rem] space-y-1 overflow-y-auto rounded-md border border-line bg-white p-2">
        {hidden > 0 && order === 'sequence' ? (
          <ShowAll hidden={hidden} onClick={() => setShowAll(true)} />
        ) : null}
        {shown.map((step) => (
          <StepRow
            key={step.seq}
            step={step}
            longestMs={longestMs}
            heal={healed.has(step.seq)}
          />
        ))}
        {hidden > 0 && order === 'slowest' ? (
          <ShowAll hidden={hidden} onClick={() => setShowAll(true)} />
        ) : null}
      </ol>
    </div>
  )
}

function ShowAll({ hidden, onClick }: { hidden: number; onClick: () => void }) {
  return (
    <li className="text-center">
      <button type="button" onClick={onClick} className="text-[12px] text-seal underline">
        Show {hidden} more step{hidden === 1 ? '' : 's'}
      </button>
    </li>
  )
}

const StepRow = memo(function StepRow({
  step, longestMs, heal,
}: { step: TimedStep; longestMs: number; heal: boolean }) {
  const failed = step.status === 'FAILED'
  const warned = step.status === 'WARNING'
  const nested = isNestedStep(step)
  const width = longestMs > 0 ? Math.max(1, (step.duration_ms / longestMs) * 100) : 0
  return (
    <li
      title={`#${step.seq} ${step.action} · ${formatDuration(step.duration_ms)} · ${step.status}`
        + (nested ? ' · timed inside the enclosing step, not added to the total' : '')}
      className={cn(
        'grid grid-cols-[2.5rem_minmax(0,11rem)_1fr_4.5rem] items-center gap-2 rounded px-1 py-0.5 hover:bg-paper',
        heal && 'bg-info-bg/50',
      )}
    >
      <span className="text-right font-mono text-[11px] text-ink-300">{step.seq}</span>
      <span className="flex min-w-0 items-center gap-1 font-mono text-[11px] text-ink-500">
        {nested ? <CornerDownRight className="h-3 w-3 shrink-0 text-ink-300" aria-label="nested step" /> : null}
        {failed ? <XCircle className="h-3 w-3 shrink-0 text-bad" aria-label="failed" /> : null}
        {warned ? <AlertTriangle className="h-3 w-3 shrink-0 text-warn" aria-label="warning" /> : null}
        {heal ? <Wrench className="h-3 w-3 shrink-0 text-info" aria-label="healed locator" /> : null}
        <span className="truncate">{step.action}</span>
      </span>
      <span className="h-2.5 rounded-sm bg-line/60">
        <span
          className={cn(
            'block h-full rounded-r',
            failed ? 'bg-bad' : warned ? 'bg-warn' : 'bg-seal',
            nested && 'opacity-60',
          )}
          style={{ width: `${width}%` }}
        />
      </span>
      <span className="text-right font-mono text-[11px] tabular-nums text-ink">
        {formatDuration(step.duration_ms)}
      </span>
    </li>
  )
})
