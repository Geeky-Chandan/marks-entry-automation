import { ChevronLeft, ChevronRight, ListChecks } from 'lucide-react'
import { useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useNavigate } from 'react-router-dom'

import { RUN_STATUSES } from '../../api/types'
import type { AutomationRun } from '../../api/types'
import { useRunFleet } from '../../hooks/queries'
import { formatDateTime, formatDuration, formatRelative } from '../../lib/format'
import { Button } from '../ui/Button'
import { Card, CardHeader } from '../ui/Card'
import { EmptyState, Spinner } from '../ui/Feedback'
import { Select } from '../ui/Field'
import { StatusPill } from '../ui/StatusPill'

const PAGE_SIZE = 15

const MODE_LABEL: Record<string, string> = {
  dry_run: 'Dry run',
  live: 'Live',
  extension: 'Extension',
}

function Th({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <th className={`px-3 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300 ${className ?? ''}`}>
      {children}
    </th>
  )
}

/** Every automation run across all batches, filtered and paged on the server. */
export function FleetTable() {
  const [status, setStatus] = useState('')
  const [channel, setChannel] = useState('')
  const [page, setPage] = useState(0)
  const { data, isLoading, isError, isFetching } = useRunFleet({
    status, channel, limit: PAGE_SIZE, offset: page * PAGE_SIZE,
  })

  const total = data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const items = data?.items ?? []

  return (
    <Card>
      <CardHeader
        title="Run fleet"
        eyebrow={isFetching ? 'Refreshing…' : 'Live · every 3 s'}
        description="Every engine and extension run across all batches, newest first."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="w-40">
            <Select
              aria-label="Filter by status"
              className="h-9"
              value={status}
              onChange={(event) => { setStatus(event.target.value); setPage(0) }}
            >
              <option value="">All statuses</option>
              {RUN_STATUSES.map((option) => (
                <option key={option} value={option}>{option.toLowerCase()}</option>
              ))}
            </Select>
            </div>
            <div className="w-44">
            <Select
              aria-label="Filter by channel"
              className="h-9"
              value={channel}
              onChange={(event) => { setChannel(event.target.value); setPage(0) }}
            >
              <option value="">All channels</option>
              <option value="engine">Playwright engine</option>
              <option value="extension">Chrome extension</option>
            </Select>
            </div>
          </div>
        }
      />

      {isLoading ? <Spinner label="Loading runs" /> : null}
      {isError && !data ? (
        <p className="px-5 py-8 text-center text-[13px] text-bad">The run list could not be loaded.</p>
      ) : null}

      {!isLoading && data && items.length === 0 ? (
        <EmptyState
          icon={<ListChecks className="h-8 w-8" />}
          title="No runs match"
          message="Start a dry run from a batch's verification page, or clear the filters."
        />
      ) : null}

      {items.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-max text-[13px]">
            <thead>
              <tr className="border-b border-line bg-paper text-left">
                <Th>Run</Th>
                <Th>Mode</Th>
                <Th>Status</Th>
                <Th className="text-right">Records</Th>
                <Th className="text-right">Retries · heals · re-logins</Th>
                <Th>Profile</Th>
                <Th className="text-right">Duration</Th>
                <Th>Started</Th>
              </tr>
            </thead>
            <tbody>
              {items.map((run) => <FleetRow key={run.id} run={run} />)}
            </tbody>
          </table>
        </div>
      ) : null}

      {total > PAGE_SIZE ? (
        <div className="flex items-center justify-between gap-3 border-t border-line px-5 py-3">
          <p className="font-mono text-[11px] text-ink-500">
            {page * PAGE_SIZE + 1}–{Math.min(total, (page + 1) * PAGE_SIZE)} of {total}
          </p>
          <div className="flex gap-1">
            <Button
              size="sm"
              variant="ghost"
              aria-label="Previous page"
              icon={<ChevronLeft className="h-4 w-4" />}
              disabled={page === 0}
              onClick={() => setPage((current) => Math.max(0, current - 1))}
            />
            <Button
              size="sm"
              variant="ghost"
              aria-label="Next page"
              icon={<ChevronRight className="h-4 w-4" />}
              disabled={page + 1 >= pages}
              onClick={() => setPage((current) => current + 1)}
            />
          </div>
        </div>
      ) : null}
    </Card>
  )
}

function FleetRow({ run }: { run: AutomationRun }) {
  const navigate = useNavigate()
  const href = `/batch/${run.batch_id}/run/${run.id}`
  const extension = run.channel === 'extension' || run.mode === 'extension'
  return (
    <tr
      className="cursor-pointer border-b border-line last:border-0 hover:bg-paper/60"
      onClick={() => navigate(href)}
    >
      <td className="px-3 py-2.5">
        <Link
          to={href}
          onClick={(event) => event.stopPropagation()}
          className="font-mono text-[12px] font-medium text-seal hover:underline"
        >
          #{run.id}
        </Link>
        <p className="font-mono text-[11px] text-ink-300">batch #{run.batch_id}</p>
      </td>
      <td className="px-3 py-2.5">
        <p className="text-ink">{MODE_LABEL[run.mode] ?? run.mode}</p>
        <p className="text-[11px] text-ink-500">{extension ? 'Chrome extension' : 'Playwright engine'}</p>
      </td>
      <td className="px-3 py-2.5">
        <StatusPill status={run.status} />
        {run.status === 'QUEUED' && (run.priority || run.scheduled_for) ? (
          <p className="mt-0.5 font-mono text-[11px] text-ink-500">
            p{run.priority}
            {run.scheduled_for ? ` · ${formatDateTime(run.scheduled_for)}` : ''}
          </p>
        ) : null}
        {run.worker_id && run.status === 'RUNNING' ? (
          <p className="mt-0.5 font-mono text-[11px] text-ink-300">{run.worker_id}</p>
        ) : null}
      </td>
      <td className="px-3 py-2.5 text-right font-mono tabular-nums text-ink">
        {run.processed_rows}/{run.total_rows}
        {run.failure_count ? (
          <p className="text-[11px] text-bad">{run.failure_count} failed</p>
        ) : null}
      </td>
      <td className="px-3 py-2.5 text-right font-mono tabular-nums text-ink-500">
        {run.retry_count} · {run.heal_count} · {run.relogin_count}
      </td>
      <td className="max-w-[12rem] truncate px-3 py-2.5 text-ink-500">{run.profile_name || '—'}</td>
      <td className="px-3 py-2.5 text-right font-mono tabular-nums text-ink">
        {formatDuration(run.duration_ms)}
      </td>
      <td className="px-3 py-2.5 text-ink-500">{formatRelative(run.started_at)}</td>
    </tr>
  )
}
