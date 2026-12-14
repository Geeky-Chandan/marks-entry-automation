import {
  ArrowRight, FileSpreadsheet, Search, Trash2, Upload as UploadIcon,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'

import type { Batch } from '../api/types'
import { AutomationHealth } from '../components/automation/AutomationHealth'
import { AppShell } from '../components/layout/AppShell'
import { Button } from '../components/ui/Button'
import { Card, CardHeader } from '../components/ui/Card'
import { EmptyState, Spinner, StatTile } from '../components/ui/Feedback'
import { Input, Select } from '../components/ui/Field'
import { StatusPill } from '../components/ui/StatusPill'
import { useActiveRuns, useBatches, useDeleteBatch } from '../hooks/queries'
import { batchDeleteBlock } from '../lib/batches'
import { formatBytes, formatRelative } from '../lib/format'

const RESUME_PATH: Record<string, (id: number) => string> = {
  UPLOADED: (id) => `/batch/${id}/validation`,
  VALIDATED: (id) => `/batch/${id}/matching`,
  MATCHED: (id) => `/batch/${id}/verify`,
  APPROVED: (id) => `/batch/${id}/verify`,
  DRY_RUN_PASSED: (id) => `/batch/${id}/verify`,
  SUBMITTING: (id) => `/batch/${id}/verify`,
  COMPLETED: (id) => `/batch/${id}/report`,
  PARTIALLY_FAILED: (id) => `/batch/${id}/report`,
  REJECTED: (id) => `/batch/${id}/report`,
}

const STATUS_OPTIONS = [
  'UPLOADED', 'VALIDATED', 'MATCHED', 'APPROVED', 'DRY_RUN_PASSED',
  'SUBMITTING', 'COMPLETED', 'PARTIALLY_FAILED', 'REJECTED',
]

export function DashboardPage() {
  const navigate = useNavigate()
  const [status, setStatus] = useState('')
  const [search, setSearch] = useState('')
  const { data: batches, isLoading } = useBatches(status ? { status } : undefined)
  const { data: activeRuns } = useActiveRuns()
  const deleteBatch = useDeleteBatch()
  const busyBatches = useMemo(
    () => new Set((activeRuns?.items ?? []).map((run) => run.batch_id)),
    [activeRuns],
  )

  const filtered = useMemo(() => {
    if (!batches) return []
    const needle = search.trim().toLowerCase()
    if (!needle) return batches
    return batches.filter((batch) =>
      `${batch.original_filename} ${batch.course_code} ${batch.course_name} ${batch.exam_type} ${batch.uploaded_by_name}`
        .toLowerCase()
        .includes(needle),
    )
  }, [batches, search])

  const totals = useMemo(() => {
    const list = batches ?? []
    return {
      batches: list.length,
      records: list.reduce((sum, batch) => sum + batch.row_count, 0),
      awaiting: list.filter((batch) =>
        ['UPLOADED', 'VALIDATED', 'MATCHED'].includes(batch.status)).length,
      submitted: list.filter((batch) => batch.status === 'COMPLETED').length,
    }
  }, [batches])

  return (
    <AppShell title="Dashboard" subtitle="Every marks batch you have uploaded this semester">
      <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile label="Batches" value={totals.batches} />
        <StatTile label="Records processed" value={totals.records} />
        <StatTile label="Awaiting action" value={totals.awaiting} tone={totals.awaiting ? 'warn' : 'neutral'} />
        <StatTile label="Submitted to portal" value={totals.submitted} tone={totals.submitted ? 'ok' : 'neutral'} />
      </div>

      <AutomationHealth />

      <Card className="mb-6">
        <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-5">
          <div className="flex items-start gap-4">
            <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-md bg-seal-light text-seal">
              <UploadIcon className="h-5 w-5" aria-hidden />
            </div>
            <div>
              <h2 className="text-[15px] font-semibold text-ink">Start a new marks entry</h2>
              <p className="mt-1 max-w-lg text-[13px] leading-relaxed text-ink-500">
                Upload the Excel or CSV sheet exactly as you keep it. Column names are
                detected for you and you can correct them before anything is saved.
              </p>
            </div>
          </div>
          <Link to="/upload">
            <Button variant="primary" icon={<ArrowRight className="h-4 w-4" />}>
              Upload marks
            </Button>
          </Link>
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Recent batches"
          eyebrow="Processing history"
          actions={
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-300" aria-hidden />
                <Input
                  aria-label="Search batches"
                  className="h-9 w-56 pl-8"
                  placeholder="Search file, course, faculty"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </div>
              <Select
                aria-label="Filter by status"
                className="h-9 w-44"
                value={status}
                onChange={(event) => setStatus(event.target.value)}
              >
                <option value="">All statuses</option>
                {STATUS_OPTIONS.map((option) => (
                  <option key={option} value={option}>{option.replace(/_/g, ' ')}</option>
                ))}
              </Select>
            </div>
          }
        />

        {isLoading ? <Spinner label="Loading batches" /> : null}

        {!isLoading && filtered.length === 0 ? (
          <EmptyState
            icon={<FileSpreadsheet className="h-8 w-8" />}
            title="No batches yet"
            message="Upload a mark sheet to see it here. Everything you process stays on this list with its full audit trail."
            action={<Link to="/upload"><Button variant="primary">Upload marks</Button></Link>}
          />
        ) : null}

        {!isLoading && filtered.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-max text-[13px]">
              <thead>
                <tr className="border-b border-line bg-paper text-left">
                  <Th>Batch</Th>
                  <Th>Course</Th>
                  <Th>Examination</Th>
                  <Th>File</Th>
                  <Th className="text-right">Rows</Th>
                  <Th>Status</Th>
                  <Th>Updated</Th>
                  <Th className="text-right">Action</Th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((batch) => (
                  <BatchRowItem
                    key={batch.id}
                    batch={batch}
                    // Until the run list loads, assume a run may be active.
                    deleteBlock={batchDeleteBlock(batch, !activeRuns || busyBatches.has(batch.id))}
                    onOpen={() => navigate((RESUME_PATH[batch.status] ?? RESUME_PATH.UPLOADED)(batch.id))}
                    onDelete={() => {
                      if (window.confirm(
                        `Delete batch #${batch.id} (${batch.original_filename})? Its records and run `
                        + 'history are removed for good; the audit log keeps only a summary of the batch.',
                      )) {
                        deleteBatch.mutate(batch.id)
                      }
                    }}
                  />
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>
    </AppShell>
  )
}

function Th({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <th className={`px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300 ${className ?? ''}`}>
      {children}
    </th>
  )
}

function BatchRowItem({
  batch, deleteBlock, onOpen, onDelete,
}: { batch: Batch; deleteBlock: string | null; onOpen: () => void; onDelete: () => void }) {
  return (
    <tr className="border-b border-line last:border-0 hover:bg-paper/60">
      <td className="px-4 py-3 font-mono text-[12px] font-medium text-ink">#{batch.id}</td>
      <td className="px-4 py-3">
        <p className="font-mono text-[12px] font-medium text-ink">{batch.course_code}</p>
        <p className="text-[12px] text-ink-500">{batch.course_name}</p>
      </td>
      <td className="px-4 py-3 text-ink">
        {batch.exam_type}
        <span className="ml-1.5 font-mono text-[11px] text-ink-300">max {batch.max_marks}</span>
      </td>
      <td className="px-4 py-3">
        <p className="max-w-[15rem] truncate text-ink">{batch.original_filename}</p>
        <p className="font-mono text-[11px] text-ink-300">{formatBytes(batch.file_size)}</p>
      </td>
      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink">{batch.row_count}</td>
      <td className="px-4 py-3"><StatusPill status={batch.status} /></td>
      <td className="px-4 py-3 text-ink-500">{formatRelative(batch.updated_at)}</td>
      <td className="px-4 py-3">
        <div className="flex items-center justify-end gap-1">
          <Button size="sm" variant="secondary" onClick={onOpen}>
            {batch.status === 'COMPLETED' || batch.status === 'PARTIALLY_FAILED' ? 'Report' : 'Resume'}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            aria-label={`Delete batch ${batch.id}`}
            title={deleteBlock ?? `Delete batch #${batch.id}`}
            disabled={deleteBlock !== null}
            icon={<Trash2 className="h-3.5 w-3.5" />}
            onClick={onDelete}
          />
        </div>
      </td>
    </tr>
  )
}
