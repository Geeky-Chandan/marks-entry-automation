import { ArrowRight, CheckCheck, Download, RefreshCw, Search } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'

import type { BatchRow } from '../api/types'
import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { ConfidenceBar } from '../components/review/ConfidenceBar'
import { RowDetailModal } from '../components/review/RowDetailModal'
import { Button } from '../components/ui/Button'
import { Card, CardHeader } from '../components/ui/Card'
import { Banner, Spinner, StatTile } from '../components/ui/Feedback'
import { Input } from '../components/ui/Field'
import { StatusPill } from '../components/ui/StatusPill'
import {
  useBatch, useMatchBatch, useResolveRow, useRoster, useRows, useUnmatchedReport,
  useUpdateRow,
} from '../hooks/queries'
import { cn } from '../lib/cn'

const METHOD_LABEL: Record<string, string> = {
  EXACT: 'Exact enrollment',
  FUZZY_ENROLLMENT: 'Enrollment similarity',
  FUZZY_NAME: 'Name similarity',
  MANUAL: 'Chosen by faculty',
  NONE: 'No match',
}

export function MatchingPage() {
  const { batchId } = useParams()
  const id = Number(batchId)
  const navigate = useNavigate()

  const { data: batch, isLoading } = useBatch(id)
  const { data: rows } = useRows(id)
  const { data: roster } = useRoster(batch?.exam_id)
  const match = useMatchBatch()
  const resolveRow = useResolveRow(id)
  const updateRow = useUpdateRow(id)
  const unmatchedReport = useUnmatchedReport()

  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<BatchRow | null>(null)
  const [showAuto, setShowAuto] = useState(false)

  useEffect(() => {
    if (batch && batch.status === 'VALIDATED' && !match.isPending) {
      match.mutate(batch.id)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [batch?.id, batch?.status])

  useEffect(() => {
    if (!selected || !rows) return
    const fresh = rows.find((row) => row.id === selected.id)
    if (fresh && fresh !== selected) setSelected(fresh)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows])

  const groups = useMemo(() => {
    const needle = search.trim().toLowerCase()
    const list = (rows ?? []).filter((row) =>
      !needle
      || `${row.raw_enrollment} ${row.raw_name} ${row.matched_enrollment ?? ''} ${row.matched_name ?? ''}`
        .toLowerCase().includes(needle))
    return {
      auto: list.filter((row) => row.final_status === 'READY' || row.final_status === 'ABSENT'),
      review: list.filter((row) => row.final_status === 'REVIEW'),
      unmatched: list.filter((row) => row.final_status === 'INVALID' && !row.matched_student_id),
      skipped: list.filter((row) => row.final_status === 'SKIPPED'),
    }
  }, [rows, search])

  if (isLoading || !batch) {
    return <AppShell title="Student matching"><Spinner label="Loading batch" /></AppShell>
  }

  const editable = ['VALIDATED', 'MATCHED'].includes(batch.status)
  const outstanding = groups.review.length + groups.unmatched.length

  const acceptAllConfident = () => {
    groups.review
      .filter((row) => row.match_score >= 92 || row.matched_student_id)
      .forEach((row) => resolveRow.mutate({ rowId: row.id, action: 'accept' }))
  }

  return (
    <AppShell
      title="Matching results"
      subtitle={`Batch #${batch.id} · matched against ${batch.course_code} roster`}
    >
      <WizardSteps current="match" batchId={batch.id} />

      <div className="mb-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile label="Auto-matched" value={groups.auto.length} tone="ok" />
        <StatTile label="Review required" value={groups.review.length} tone={groups.review.length ? 'warn' : 'neutral'} />
        <StatTile label="Unmatched" value={groups.unmatched.length} tone={groups.unmatched.length ? 'bad' : 'neutral'} />
        <StatTile label="Skipped" value={groups.skipped.length} />
      </div>

      {outstanding > 0 ? (
        <Banner tone="warn" className="mb-5" title="Matching decisions are pending">
          {outstanding} record(s) need a decision before this batch can be approved. Accept the
          suggestion, choose a different student, or skip the record.
        </Banner>
      ) : (
        <Banner tone="ok" className="mb-5" title="Every record is resolved">
          All records are bound to a roster student. Continue to verification.
        </Banner>
      )}

      <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-300" aria-hidden />
          <Input
            aria-label="Search records"
            className="h-9 w-64 pl-8"
            placeholder="Search file or roster values"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="secondary"
            icon={<Download className="h-3.5 w-3.5" />}
            loading={unmatchedReport.isPending}
            onClick={() => unmatchedReport.mutate(batch.id)}
          >
            Unmatched report
          </Button>
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshCw className="h-3.5 w-3.5" />}
            loading={match.isPending}
            disabled={!editable}
            onClick={() => match.mutate(batch.id)}
          >
            Re-run matching
          </Button>
          <Button
            size="sm"
            variant="secondary"
            icon={<CheckCheck className="h-3.5 w-3.5" />}
            disabled={!editable || groups.review.length === 0}
            onClick={acceptAllConfident}
          >
            Accept all above 92%
          </Button>
          <Button
            size="sm"
            variant="primary"
            icon={<ArrowRight className="h-3.5 w-3.5" />}
            disabled={outstanding > 0}
            onClick={() => navigate(`/batch/${batch.id}/verify`)}
          >
            Continue to verification
          </Button>
        </div>
      </div>

      <div className="space-y-5">
        <MatchGroup
          title="Needs review"
          description="The system found a plausible student but is not confident enough to decide on its own."
          rows={groups.review}
          tone="warn"
          editable={editable}
          busy={resolveRow.isPending}
          onOpen={setSelected}
          onAccept={(row) => resolveRow.mutate({ rowId: row.id, action: 'accept' })}
          onSkip={(row) => resolveRow.mutate({ rowId: row.id, action: 'skip' })}
        />

        <MatchGroup
          title="Unmatched"
          description="No roster student could be bound to these records. Assign one manually or skip them."
          rows={groups.unmatched}
          tone="bad"
          editable={editable}
          busy={resolveRow.isPending}
          onOpen={setSelected}
          onAccept={(row) => resolveRow.mutate({ rowId: row.id, action: 'accept' })}
          onSkip={(row) => resolveRow.mutate({ rowId: row.id, action: 'skip' })}
        />

        <Card>
          <CardHeader
            title="Auto-matched"
            eyebrow={`${groups.auto.length} records`}
            description="Exact enrollment matches whose names also agree with the roster."
            actions={
              <Button size="sm" variant="ghost" onClick={() => setShowAuto((value) => !value)}>
                {showAuto ? 'Hide' : 'Show'}
              </Button>
            }
          />
          {showAuto ? (
            <MatchTable
              rows={groups.auto}
              editable={editable}
              busy={resolveRow.isPending}
              onOpen={setSelected}
              onAccept={(row) => resolveRow.mutate({ rowId: row.id, action: 'accept' })}
              onSkip={(row) => resolveRow.mutate({ rowId: row.id, action: 'skip' })}
            />
          ) : null}
        </Card>

        {groups.skipped.length > 0 ? (
          <Card>
            <CardHeader
              title="Skipped"
              eyebrow={`${groups.skipped.length} records`}
              description="These are excluded from submission but stay in the audit record."
            />
            <MatchTable
              rows={groups.skipped}
              editable={editable}
              busy={resolveRow.isPending}
              onOpen={setSelected}
              onAccept={(row) => resolveRow.mutate({ rowId: row.id, action: 'unskip' })}
              onSkip={(row) => resolveRow.mutate({ rowId: row.id, action: 'unskip' })}
              acceptLabel="Put back"
              hideSkip
            />
          </Card>
        ) : null}
      </div>

      <RowDetailModal
        row={selected}
        maxMarks={batch.max_marks}
        roster={roster ?? []}
        editable={editable}
        busy={updateRow.isPending || resolveRow.isPending}
        onClose={() => setSelected(null)}
        onSave={(payload) =>
          selected && updateRow.mutate({ rowId: selected.id, payload },
            { onSuccess: () => setSelected(null) })}
        onResolve={(action, studentId) =>
          selected && resolveRow.mutate({ rowId: selected.id, action, studentId },
            { onSuccess: () => setSelected(null) })}
      />
    </AppShell>
  )
}

interface GroupProps {
  title: string
  description: string
  rows: BatchRow[]
  tone: 'warn' | 'bad'
  editable: boolean
  busy: boolean
  onOpen: (row: BatchRow) => void
  onAccept: (row: BatchRow) => void
  onSkip: (row: BatchRow) => void
}

function MatchGroup({
  title, description, rows, tone, editable, busy, onOpen, onAccept, onSkip,
}: GroupProps) {
  if (rows.length === 0) return null
  return (
    <Card className={cn(tone === 'bad' ? 'border-bad/30' : 'border-warn/30')}>
      <CardHeader title={title} eyebrow={`${rows.length} records`} description={description} />
      <MatchTable
        rows={rows}
        editable={editable}
        busy={busy}
        onOpen={onOpen}
        onAccept={onAccept}
        onSkip={onSkip}
      />
    </Card>
  )
}

interface TableProps {
  rows: BatchRow[]
  editable: boolean
  busy: boolean
  onOpen: (row: BatchRow) => void
  onAccept: (row: BatchRow) => void
  onSkip: (row: BatchRow) => void
  acceptLabel?: string
  hideSkip?: boolean
}

function MatchTable({
  rows, editable, busy, onOpen, onAccept, onSkip, acceptLabel = 'Accept', hideSkip = false,
}: TableProps) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-max text-[13px]">
        <thead>
          <tr className="border-b border-line bg-paper text-left">
            <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Row</th>
            <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">In the file</th>
            <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Matched student</th>
            <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Method</th>
            <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Confidence</th>
            <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Status</th>
            <th className="px-4 py-2.5 text-right font-mono text-[11px] uppercase tracking-wider text-ink-300">Action</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.id} className="border-b border-line last:border-0 hover:bg-paper/60">
              <td className="px-4 py-3 font-mono text-[12px] text-ink-300">{row.row_number}</td>
              <td className="px-4 py-3">
                <p className="font-mono text-[12px] text-ink">{row.raw_enrollment || '—'}</p>
                <p className="text-[12px] text-ink-500">{row.raw_name || 'no name'}</p>
              </td>
              <td className="px-4 py-3">
                {row.matched_student_id ? (
                  <>
                    <p className="font-mono text-[12px] text-ink">{row.matched_enrollment}</p>
                    <p className="text-[12px] text-ink-500">{row.matched_name}</p>
                  </>
                ) : (
                  <span className="text-[12px] text-ink-300">
                    {row.candidates.length > 0
                      ? `${row.candidates.length} candidate(s)`
                      : 'no candidate'}
                  </span>
                )}
              </td>
              <td className="px-4 py-3 text-[12px] text-ink-500">
                {METHOD_LABEL[row.match_method] ?? row.match_method}
              </td>
              <td className="px-4 py-3">
                <ConfidenceBar score={row.match_score} />
                {row.raw_name ? (
                  <p className="mt-1 font-mono text-[11px] text-ink-300">
                    name {row.name_score.toFixed(0)}%
                  </p>
                ) : null}
              </td>
              <td className="px-4 py-3"><StatusPill status={row.final_status} /></td>
              <td className="px-4 py-3">
                <div className="flex items-center justify-end gap-1.5">
                  <Button size="sm" variant="secondary" onClick={() => onOpen(row)}>
                    Review
                  </Button>
                  {editable && (row.candidates.length > 0 || row.matched_student_id) ? (
                    <Button size="sm" variant="primary" disabled={busy} onClick={() => onAccept(row)}>
                      {acceptLabel}
                    </Button>
                  ) : null}
                  {editable && !hideSkip ? (
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => onSkip(row)}>
                      Skip
                    </Button>
                  ) : null}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
