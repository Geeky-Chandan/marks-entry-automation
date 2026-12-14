import { Image as ImageIcon, RefreshCcw, Wrench } from 'lucide-react'
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import { fetchArtifact } from '../../api/endpoints'
import type { AutomationEvent } from '../../api/types'
import { groupRetries, healDetail, isHeal, isRetry, retryError } from '../../lib/automation'
import type { LogEntry } from '../../lib/automation'
import { cn } from '../../lib/cn'
import { formatDateTime, formatDuration } from '../../lib/format'
import { Button } from '../ui/Button'

const FILTERS = [
  { id: 'ALL', label: 'All' },
  { id: 'SUCCESS', label: 'Success' },
  { id: 'FAILED', label: 'Failed' },
  { id: 'WARNING', label: 'Warnings' },
  { id: 'HEALS', label: 'Heals' },
  { id: 'RETRIES', label: 'Retried' },
] as const

type FilterId = (typeof FILTERS)[number]['id']

/** Entries rendered at once; older ones load on demand ("Show earlier"). */
const PAGE = 200
/** Within this many pixels of the bottom the log follows new events. */
const STICK_PX = 40

function matches(entry: LogEntry, filter: FilterId): boolean {
  switch (filter) {
    case 'ALL': return true
    case 'HEALS': return isHeal(entry.event)
    case 'RETRIES':
      return entry.retries.length > 0 || entry.reentries.length > 0 || isRetry(entry.event)
    default: return entry.event.status === filter
  }
}

const TONE: Record<string, string> = {
  SUCCESS: 'text-ok',
  FAILED: 'text-bad',
  WARNING: 'text-warn',
  INFO: 'text-info',
}

interface EventLogProps {
  runId: number
  events: AutomationEvent[]
  live: boolean
  onSelectScreenshot: (filename: string) => void
}

/**
 * The run's event log. Locator heals are highlighted with the element and the
 * fallback candidate that matched; retries are folded under the record they
 * belong to so the log reads one line per outcome.
 *
 * While the run is live the list follows new events, but only inside its own
 * scroll box and only when the reader is already at the bottom, so scrolling
 * up to read (or anywhere else on the page) is never interrupted.
 */
export function EventLog({ runId, events, live, onSelectScreenshot }: EventLogProps) {
  const [filter, setFilter] = useState<FilterId>('ALL')
  const [limit, setLimit] = useState(PAGE)
  const listRef = useRef<HTMLDivElement>(null)
  const stickRef = useRef(true)

  const entries = useMemo(() => groupRetries(events), [events])
  const counts = useMemo(() => {
    const result: Record<FilterId, number> = {
      ALL: entries.length, SUCCESS: 0, FAILED: 0, WARNING: 0, HEALS: 0, RETRIES: 0,
    }
    for (const entry of entries) {
      for (const option of FILTERS) {
        if (option.id !== 'ALL' && matches(entry, option.id)) result[option.id] += 1
      }
    }
    return result
  }, [entries])
  const visible = useMemo(
    () => (filter === 'ALL' ? entries : entries.filter((entry) => matches(entry, filter))),
    [entries, filter],
  )
  const hidden = Math.max(0, visible.length - limit)
  const shown = hidden > 0 ? visible.slice(hidden) : visible
  const newest = visible.length > 0 ? visible[visible.length - 1].event.sequence : 0

  const onScroll = () => {
    const list = listRef.current
    if (!list) return
    stickRef.current = list.scrollHeight - list.scrollTop - list.clientHeight <= STICK_PX
  }

  // Follow new events by moving the list's own scrollTop. scrollIntoView would
  // also scroll the page, dragging the reader away from Progress or Cancel.
  useLayoutEffect(() => {
    const list = listRef.current
    if (live && list && stickRef.current) list.scrollTop = list.scrollHeight
  }, [newest, live])

  return (
    <div>
      <div className="mb-3 flex flex-wrap gap-1.5">
        {FILTERS.map((option) => (
          <button
            key={option.id}
            type="button"
            onClick={() => {
              setFilter(option.id)
              setLimit(PAGE)
            }}
            className={cn(
              'rounded-md border px-2.5 py-1 text-[12px] transition-colors',
              filter === option.id
                ? 'border-seal bg-seal text-white'
                : 'border-line bg-white text-ink-500 hover:bg-paper',
            )}
          >
            {option.label}
            {option.id !== 'ALL' ? (
              <span className="ml-1.5 font-mono opacity-70">{counts[option.id]}</span>
            ) : null}
          </button>
        ))}
      </div>

      <div
        ref={listRef}
        onScroll={onScroll}
        data-testid="event-log-list"
        className="max-h-[30rem] overflow-y-auto rounded-md border border-line bg-white"
      >
        {visible.length === 0 ? (
          <p className="px-4 py-8 text-center text-[13px] text-ink-300">
            No events with this filter yet.
          </p>
        ) : (
          <ul className="divide-y divide-line">
            {hidden > 0 ? (
              <li className="px-4 py-2 text-center">
                <button
                  type="button"
                  className="text-[12px] text-seal underline"
                  onClick={() => {
                    stickRef.current = false
                    setLimit((current) => current + PAGE)
                  }}
                >
                  Show {Math.min(PAGE, hidden)} earlier event{Math.min(PAGE, hidden) === 1 ? '' : 's'} ({hidden} hidden)
                </button>
              </li>
            ) : null}
            {shown.map((entry) => (
              <EventItem
                key={entry.event.id}
                entry={entry}
                live={live}
                onSelectScreenshot={onSelectScreenshot}
              />
            ))}
          </ul>
        )}
      </div>
      <p className="mt-2 font-mono text-[11px] text-ink-300">
        Artifacts served from /api/runs/{runId}/artifacts/
      </p>
    </div>
  )
}

interface EventItemProps {
  entry: LogEntry
  live: boolean
  onSelectScreenshot: (filename: string) => void
}

/**
 * groupRetries builds new entry objects on every update, but the events in
 * them keep their identity, so an entry only re-renders when its own event
 * or its retries changed.
 */
function sameEntry(prev: EventItemProps, next: EventItemProps): boolean {
  return prev.entry.event === next.entry.event
    && prev.entry.retries.length === next.entry.retries.length
    && prev.entry.reentries.length === next.entry.reentries.length
    && prev.entry.awaitingOutcome === next.entry.awaitingOutcome
    && prev.live === next.live
    && prev.onSelectScreenshot === next.onSelectScreenshot
}

const EventItem = memo(function EventItem({ entry, live, onSelectScreenshot }: EventItemProps) {
  const { event, retries, reentries } = entry
  const heal = healDetail(event)

  return (
    <li className={cn('flex gap-3 px-4 py-2.5', heal && 'border-l-2 border-l-info bg-info-bg/40')}>
      <span className="w-8 shrink-0 pt-0.5 text-right font-mono text-[11px] text-ink-300">
        {event.sequence}
      </span>
      <span
        className={cn(
          'w-16 shrink-0 pt-0.5 font-mono text-[10px] uppercase tracking-wider',
          TONE[event.status] ?? 'text-ink-500',
        )}
      >
        {event.status}
      </span>
      <div className="min-w-0 flex-1">
        <p className="flex flex-wrap items-center gap-x-2 font-mono text-[11px] text-ink-500">
          {heal ? <Wrench className="h-3 w-3 text-info" aria-hidden /> : null}
          {event.action}
          {event.attempt > 1 ? <span className="text-warn">attempt {event.attempt}</span> : null}
          {event.duration_ms > 0 ? (
            <span className="text-ink-300">{formatDuration(event.duration_ms)}</span>
          ) : null}
        </p>
        <p className="mt-0.5 whitespace-pre-wrap text-[13px] leading-relaxed text-ink">
          {event.message}
        </p>

        {heal ? (
          <dl className="mt-1.5 grid gap-x-3 gap-y-0.5 rounded border border-info/25 bg-white px-2.5 py-1.5 text-[12px] sm:grid-cols-[auto_1fr]">
            <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-300">Element</dt>
            <dd className="font-mono text-ink">{heal.element || '—'}</dd>
            <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-300">Matched</dt>
            <dd className="break-all font-mono text-ink">
              {heal.candidate || '—'}
              {heal.source === 'ai' ? (
                <span className="ml-2 text-ink-500">suggested by AI</span>
              ) : heal.index !== null ? (
                <span className="ml-2 text-ink-500">candidate #{heal.index + 1}</span>
              ) : null}
            </dd>
            {heal.source ? (
              <>
                <dt className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-300">Source</dt>
                <dd className="text-ink">{heal.source}</dd>
              </>
            ) : null}
          </dl>
        ) : null}

        {entry.awaitingOutcome ? (
          <p className="mt-0.5 text-[12px] text-warn">
            {live ? 'Waiting for the next attempt…' : 'No later outcome was logged for this record.'}
          </p>
        ) : null}

        {retries.length > 0 ? (
          <RetryList
            title={`${retries.length} ${retries.length === 1 ? 'retry' : 'retries'} before this result`}
            retries={retries}
          />
        ) : null}
        {reentries.length > 0 ? (
          <RetryList
            title={`Typed again ${reentries.length === 1 ? 'once' : `${reentries.length} times`} after this result`
              + ' (the portal lost the unsaved value)'}
            retries={reentries}
            describe={(retry) => retry.message}
          />
        ) : null}

        <p className="mt-0.5 text-[11px] text-ink-300">{formatDateTime(event.created_at)}</p>
      </div>
      {event.screenshot ? (
        <Button
          size="sm"
          variant="ghost"
          icon={<ImageIcon className="h-3.5 w-3.5" />}
          onClick={() => onSelectScreenshot(event.screenshot)}
        >
          View
        </Button>
      ) : null}
    </li>
  )
}, sameEntry)

function RetryList({
  title, retries, describe = retryError,
}: {
  title: string
  retries: AutomationEvent[]
  describe?: (retry: AutomationEvent) => string
}) {
  return (
    <details className="mt-1.5 rounded border border-warn/25 bg-warn-bg/50 px-2.5 py-1.5">
      <summary className="flex cursor-pointer items-center gap-1.5 text-[12px] font-medium text-warn">
        <RefreshCcw className="h-3 w-3" aria-hidden />
        {title}
      </summary>
      <ol className="mt-1 space-y-0.5 text-[12px] text-ink">
        {retries.map((retry) => (
          <li key={retry.id} className="flex gap-2">
            <span className="shrink-0 font-mono text-ink-500">
              #{retry.sequence} · attempt {String(retry.meta?.attempt ?? retry.attempt)}
            </span>
            <span className="min-w-0 break-words">{describe(retry)}</span>
          </li>
        ))}
      </ol>
    </details>
  )
}

export function ScreenshotViewer({
  runId, filename, onClose,
}: { runId: number; filename: string | null; onClose: () => void }) {
  const [objectUrl, setObjectUrl] = useState<string | null>(null)
  const [loadError, setLoadError] = useState('')

  // The artifact endpoint requires a bearer token, which an <img src> cannot
  // send, so the image is fetched through the authenticated client instead.
  useEffect(() => {
    if (!filename) {
      setObjectUrl(null)
      return undefined
    }
    let revoked: string | null = null
    let cancelled = false
    setLoadError('')
    fetchArtifact(runId, filename)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url)
          return
        }
        revoked = url
        setObjectUrl(url)
      })
      .catch(() => {
        if (!cancelled) setLoadError('That screenshot could not be loaded.')
      })
    return () => {
      cancelled = true
      if (revoked) URL.revokeObjectURL(revoked)
    }
  }, [runId, filename])

  if (!filename) {
    return (
      <div className="flex h-full min-h-[18rem] flex-col items-center justify-center gap-2 rounded-md border border-dashed border-line bg-white px-6 text-center">
        <ImageIcon className="h-7 w-7 text-ink-300" aria-hidden />
        <p className="text-[13px] font-medium text-ink">No screenshot selected</p>
        <p className="max-w-xs text-[12px] leading-relaxed text-ink-500">
          Every filled record is captured. Pick one from the event log to see exactly
          what the portal looked like at that moment.
        </p>
      </div>
    )
  }

  return (
    <div className="rounded-md border border-line bg-white">
      <div className="flex items-center justify-between gap-3 border-b border-line px-3 py-2">
        <p className="truncate font-mono text-[12px] text-ink-500">{filename}</p>
        <Button size="sm" variant="ghost" onClick={onClose}>Clear</Button>
      </div>
      {loadError ? (
        <p className="px-3 py-6 text-center text-[13px] text-bad">{loadError}</p>
      ) : objectUrl ? (
        <img
          src={objectUrl}
          alt={`Portal screenshot ${filename}`}
          className="w-full rounded-b-md"
        />
      ) : (
        <p className="px-3 py-6 text-center text-[13px] text-ink-300">
          Loading screenshot…
        </p>
      )}
    </div>
  )
}
