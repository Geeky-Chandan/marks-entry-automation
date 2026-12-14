import { ArrowRight, Download, RefreshCw, Search } from 'lucide-react'
import { Fragment, useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'

import type { BatchRow } from '../api/types'
import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { IssueSummary } from '../components/review/IssueList'
import { RowDetailModal } from '../components/review/RowDetailModal'
import { ShownValueText } from '../components/review/ShownValue'
import { SnippetTableRow, SnippetToggle, useSnippetRows } from '../components/review/SheetSnippet'
import { Button } from '../components/ui/Button'
import { Card, CardHeader } from '../components/ui/Card'
import { Banner, Spinner, StatTile } from '../components/ui/Feedback'
import { Input } from '../components/ui/Field'
import { StatusPill } from '../components/ui/StatusPill'
import {
  useBatch, useMatchBatch, useResolveRow, useRoster, useRows, useUpdateRow,
  useValidateBatch, useValidationReport,
} from '../hooks/queries'
import { cn } from '../lib/cn'
import { formatSeconds, isUncertainReading, scanNoticeFrom } from '../lib/scan'
import { shortHash } from '../lib/format'
import { rowSearchText, shownEnrollment, shownName } from '../lib/rows'

type FilterId = 'ALL' | 'ERROR' | 'WARNING' | 'ANOMALY' | 'VALID' | 'UNCERTAIN'

const FILTERS: readonly { id: FilterId; label: string }[] = [
  { id: 'ALL', label: 'All records' },
  { id: 'ERROR', label: 'Errors' },
  { id: 'WARNING', label: 'Warnings' },
  { id: 'ANOMALY', label: 'Anomalies' },
  { id: 'VALID', label: 'Clean' },
]

const COLUMNS = 7

export function ValidationPage() {
  const { batchId } = useParams()
  const id = Number(batchId)
  const navigate = useNavigate()
  // Set by the upload page right after a paper sheet was read.
  const scanNotice = scanNoticeFrom(useLocation().state)
  const snippets = useSnippetRows()

  const { data: batch, isLoading } = useBatch(id)
  const { data: rows } = useRows(id)
  const { data: roster } = useRoster(batch?.exam_id)
  const validate = useValidateBatch()
  const match = useMatchBatch()
  const updateRow = useUpdateRow(id)
  const resolveRow = useResolveRow(id)
  const validationReport = useValidationReport()

  const [filter, setFilter] = useState<FilterId>('ALL')
  const [search, setSearch] = useState('')
  const [selected, setSelected] = useState<BatchRow | null>(null)

  // Validation runs automatically the first time the batch lands here.
  useEffect(() => {
    if (batch && batch.status === 'UPLOADED' && !validate.isPending) {
      validate.mutate(batch.id)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [batch?.id, batch?.status])

  useEffect(() => {
    if (!selected || !rows) return
    const fresh = rows.find((row) => row.id === selected.id)
    if (fresh && fresh !== selected) setSelected(fresh)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows])

  const uncertainCount = useMemo(() => (rows ?? []).filter(isUncertainReading).length, [rows])
  // "Uncertain reading" is offered only for rows read from paper (and stays
  // while selected, so the list never loses its highlighted filter).
  const filters = uncertainCount > 0 || filter === 'UNCERTAIN'
    ? [...FILTERS, { id: 'UNCERTAIN' as const, label: `Uncertain reading (${uncertainCount})` }]
    : FILTERS

  const visible = useMemo(() => {
    let list = rows ?? []
    if (filter === 'ERROR') list = list.filter((row) => row.validation_status === 'ERROR')
    if (filter === 'WARNING') list = list.filter((row) => row.validation_status === 'WARNING')
    if (filter === 'VALID') list = list.filter((row) => row.validation_status === 'VALID')
    if (filter === 'ANOMALY') {
      list = list.filter((row) => row.issues.some((issue) => issue.code.startsWith('ANOMALY')))
    }
    if (filter === 'UNCERTAIN') list = list.filter(isUncertainReading)
    const needle = search.trim().toLowerCase()
    if (needle) {
      // Matched roster values count too: a names-only sheet is found by enrollment number.
      list = list.filter((row) => rowSearchText(row).includes(needle))
    }
    return list
  }, [rows, filter, search])

  const counts = batch?.counts
  const blocked = (counts?.errors ?? 0) > 0

  if (isLoading || !batch) {
    return <AppShell title="Validation"><Spinner label="Loading batch" /></AppShell>
  }

  const editable = ['UPLOADED', 'VALIDATED', 'MATCHED'].includes(batch.status)

  return (
    <AppShell
      title="Validation results"
      subtitle={`Batch #${batch.id} · ${batch.course_code} ${batch.exam_type} · ${batch.original_filename}`}
    >
      <WizardSteps current="validate" batchId={batch.id} />

      <div className="mb-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile label="Total records" value={counts?.total ?? 0} />
        <StatTile label="Errors" value={counts?.errors ?? 0} tone={counts?.errors ? 'bad' : 'ok'} />
        <StatTile label="Warnings" value={counts?.warnings ?? 0} tone={counts?.warnings ? 'warn' : 'neutral'} />
        <StatTile label="Anomaly flags" value={counts?.anomalies ?? 0} tone={counts?.anomalies ? 'info' : 'neutral'} />
      </div>

      {scanNotice ? (
        <Banner
          tone={scanNotice.warnings.length > 0 ? 'warn' : 'info'}
          className="mb-5"
          title={`Read from the paper sheet${scanNotice.sheetTitle ? ` “${scanNotice.sheetTitle}”` : ''}`}
        >
          <p>
            {scanNotice.pages > 0
              ? `${scanNotice.pages} page${scanNotice.pages === 1 ? '' : 's'} read`
                + (scanNotice.seconds > 0 ? ` in ${formatSeconds(scanNotice.seconds)}` : '') + '. '
              : ''}
            {uncertainCount > 0
              ? `${uncertainCount} record${uncertainCount === 1 ? ' was' : 's were'} read with low certainty and ${uncertainCount === 1 ? 'is' : 'are'} shown with a picture of the row: compare ${uncertainCount === 1 ? 'it' : 'them'} with the paper.`
              : 'Every record was read clearly.'}
          </p>
          {scanNotice.warnings.length > 0 ? (
            <ul className="mt-1.5 space-y-0.5">
              {scanNotice.warnings.map((warning) => <li key={warning}>· {warning}</li>)}
            </ul>
          ) : null}
        </Banner>
      ) : null}

      {blocked ? (
        <Banner tone="bad" className="mb-5" title="Some records cannot go forward">
          {counts?.errors} record(s) have blocking errors. Open each one to correct the value,
          or skip it so the rest of the batch can continue.
        </Banner>
      ) : (
        <Banner tone="ok" className="mb-5" title="No blocking errors">
          Every record passed validation. Continue to student matching.
        </Banner>
      )}

      <Card>
        <CardHeader
          title="Records"
          eyebrow={`SHA-256 ${shortHash(batch.file_hash)}`}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-300" aria-hidden />
                <Input
                  aria-label="Search records"
                  className="h-9 w-56 pl-8"
                  placeholder="Enrollment, name or marks"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </div>
              <Button
                size="sm"
                variant="secondary"
                icon={<Download className="h-3.5 w-3.5" />}
                loading={validationReport.isPending}
                onClick={() => validationReport.mutate(batch.id)}
              >
                Download validation report
              </Button>
              <Button
                size="sm"
                variant="secondary"
                icon={<RefreshCw className="h-3.5 w-3.5" />}
                loading={validate.isPending}
                onClick={() => validate.mutate(batch.id)}
                disabled={!editable}
              >
                Re-run validation
              </Button>
              <Button
                size="sm"
                variant="primary"
                icon={<ArrowRight className="h-3.5 w-3.5" />}
                loading={match.isPending}
                disabled={blocked || !editable}
                onClick={() =>
                  match.mutate(batch.id, {
                    onSuccess: () => navigate(`/batch/${batch.id}/matching`),
                  })}
              >
                Continue to matching
              </Button>
            </div>
          }
        />

        <div className="flex flex-wrap gap-1.5 border-b border-line px-5 py-3">
          {filters.map((entry) => (
            <button
              key={entry.id}
              type="button"
              onClick={() => setFilter(entry.id)}
              className={cn(
                'rounded-md border px-2.5 py-1 text-[12px] transition-colors',
                filter === entry.id
                  ? 'border-seal bg-seal text-white'
                  : 'border-line bg-white text-ink-500 hover:bg-paper',
              )}
            >
              {entry.label}
            </button>
          ))}
          <span className="ml-auto self-center font-mono text-[11px] text-ink-300">
            {visible.length} shown
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full min-w-max text-[13px]">
            <thead>
              <tr className="border-b border-line bg-paper text-left">
                <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Row</th>
                <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Enrollment</th>
                <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Name in file</th>
                <th className="px-4 py-2.5 text-right font-mono text-[11px] uppercase tracking-wider text-ink-300">Marks</th>
                <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Validation</th>
                <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Issues</th>
                <th className="px-4 py-2.5 text-right font-mono text-[11px] uppercase tracking-wider text-ink-300">Action</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((row) => {
                const open = snippets.isOpen(row)
                return (
                  <Fragment key={row.id}>
                    <tr
                      data-testid="validation-row"
                      className={cn(
                        'border-b border-line hover:bg-paper/60',
                        open ? 'border-b-0' : 'last:border-0',
                        row.validation_status === 'ERROR' && 'bg-bad-bg/40',
                      )}
                    >
                      <td className="px-4 py-2.5 font-mono text-[12px] text-ink-300">
                        <span className="flex items-center gap-2">
                          {row.row_number}
                          {row.has_snippet ? (
                            <SnippetToggle
                              open={open}
                              rowNumber={row.row_number}
                              emphasis={isUncertainReading(row)}
                              onToggle={() => snippets.toggle(row)}
                            />
                          ) : null}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 text-ink" data-testid="row-enrollment">
                        <ShownValueText value={shownEnrollment(row)} mono />
                      </td>
                      <td className="px-4 py-2.5 text-ink" data-testid="row-name">
                        <ShownValueText value={shownName(row)} />
                      </td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink">
                        {row.raw_marks || <span className="text-ink-300">—</span>}
                      </td>
                      <td className="px-4 py-2.5"><StatusPill status={row.validation_status} /></td>
                      <td className="px-4 py-2.5 max-w-[22rem]">
                        <IssueSummary issues={row.issues} />
                        {row.issues[0] ? (
                          <p className="mt-0.5 truncate text-[12px] text-ink-500">{row.issues[0].message}</p>
                        ) : null}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <Button size="sm" variant="secondary" onClick={() => setSelected(row)}>
                          {editable ? 'Fix' : 'View'}
                        </Button>
                      </td>
                    </tr>
                    {open ? <SnippetTableRow batchId={batch.id} row={row} colSpan={COLUMNS} /> : null}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>

      <RowDetailModal
        row={selected}
        maxMarks={batch.max_marks}
        roster={roster ?? []}
        editable={editable}
        busy={updateRow.isPending || resolveRow.isPending}
        onClose={() => setSelected(null)}
        onSave={(payload) =>
          selected && updateRow.mutate(
            { rowId: selected.id, payload },
            { onSuccess: () => setSelected(null) },
          )}
        onResolve={(action, studentId) =>
          selected && resolveRow.mutate(
            { rowId: selected.id, action, studentId },
            { onSuccess: () => setSelected(null) },
          )}
      />

    </AppShell>
  )
}
