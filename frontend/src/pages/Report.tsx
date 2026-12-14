import { ArrowLeft, Download, Printer } from 'lucide-react'
import { useNavigate, useParams } from 'react-router-dom'

import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Spinner, StatTile } from '../components/ui/Feedback'
import { StatusPill } from '../components/ui/StatusPill'
import { useReport, useValidationReport } from '../hooks/queries'
import { formatDateTime, formatMarks, shortHash } from '../lib/format'
import { matchMethodLabel, MISSING } from '../lib/rows'

export function ReportPage() {
  const { batchId } = useParams()
  const id = Number(batchId)
  const navigate = useNavigate()
  const { data: report, isLoading } = useReport(id)
  const validationReport = useValidationReport()

  if (isLoading || !report) {
    return <AppShell title="Processing report"><Spinner label="Building report" /></AppShell>
  }

  const { batch, totals } = report
  const submitted = report.rows.filter((row) => row.final_status === 'SUBMITTED')
  const liveRun = [...report.runs].reverse().find((run) => run.mode === 'live')

  return (
    <AppShell
      title="Final processing report"
      subtitle={`Batch #${batch.id} · generated ${formatDateTime(report.generated_at)}`}
    >
      <WizardSteps current="report" batchId={batch.id} />

      <div className="no-print mb-5 flex flex-wrap gap-2">
        <Button
          variant="secondary"
          icon={<ArrowLeft className="h-4 w-4" />}
          onClick={() => navigate('/dashboard')}
        >
          Back to dashboard
        </Button>
        <Button
          variant="secondary"
          icon={<Download className="h-4 w-4" />}
          loading={validationReport.isPending}
          onClick={() => validationReport.mutate(id)}
        >
          Download validation report
        </Button>
        <Button
          variant="primary"
          icon={<Printer className="h-4 w-4" />}
          onClick={() => window.print()}
        >
          Print or save as PDF
        </Button>
      </div>

      <Card className="mb-5">
        <div className="border-b-4 border-brass px-6 py-5">
          <p className="text-[15px] font-semibold uppercase tracking-[0.06em] text-ink">
            {report.institution}
          </p>
          <p className="mt-0.5 text-[13px] text-ink-500">{report.department}</p>
          <p className="mt-3 font-mono text-[11px] uppercase tracking-[0.16em] text-ink-300">
            Internal assessment marks — processing and submission record
          </p>
        </div>
        <CardBody className="grid gap-x-8 gap-y-2 text-[13px] sm:grid-cols-2">
          <Line label="Course" value={`${batch.course_code} — ${batch.course_name}`} />
          <Line label="Assessment" value={`${batch.exam_type} (max ${batch.max_marks})`} />
          <Line label="Source file" value={batch.original_filename} />
          <Line label="SHA-256" value={shortHash(batch.file_hash)} mono />
          <Line label="Uploaded by" value={report.faculty} />
          <Line label="Uploaded at" value={formatDateTime(batch.created_at)} />
          <Line label="Approved by" value={report.approver ?? 'Not approved'} />
          <Line label="Approved at" value={formatDateTime(batch.approved_at)} />
          <Line label="Portal reference" value={liveRun?.portal_reference || 'Not submitted'} mono />
          <Line label="Final status" value={batch.status.replace(/_/g, ' ')} />
        </CardBody>
      </Card>

      <div className="mb-5 grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <StatTile label="Rows read" value={totals.total} />
        <StatTile label="Submitted" value={totals.submitted} tone={totals.submitted ? 'ok' : 'neutral'} />
        <StatTile label="Absent" value={totals.absent} tone="info" />
        <StatTile label="Skipped" value={totals.skipped} />
        <StatTile label="Failed" value={totals.failed} tone={totals.failed ? 'bad' : 'neutral'} />
        <StatTile label="Anomaly flags" value={totals.anomalies} tone={totals.anomalies ? 'warn' : 'neutral'} />
      </div>

      {batch.status === 'COMPLETED' ? (
        <div className="mb-5 flex items-center gap-5 rounded-lg border border-seal/30 bg-seal-light px-6 py-5">
          <span className="stamp text-[12px]">Submitted</span>
          <div className="text-[13px] leading-relaxed text-ink">
            <p className="font-medium">
              {submitted.length} records were entered into the examination portal.
            </p>
            <p className="text-ink-500">
              Acknowledgement reference{' '}
              <span className="font-mono">{liveRun?.portal_reference || '—'}</span>
              {liveRun ? ` · ${formatDateTime(liveRun.finished_at)}` : ''}
            </p>
          </div>
        </div>
      ) : null}

      <Card className="mb-5">
        <CardHeader title="Automation runs" eyebrow={`${report.runs.length} runs`} />
        <div className="overflow-x-auto">
          <table className="w-full min-w-max text-[13px]">
            <thead>
              <tr className="border-b border-line bg-paper text-left">
                <Th>Run</Th><Th>Mode</Th><Th>Status</Th><Th className="text-right">Entered</Th>
                <Th className="text-right">Failed</Th><Th className="text-right">Skipped</Th>
                <Th>Reference</Th><Th>Finished</Th>
              </tr>
            </thead>
            <tbody>
              {report.runs.map((run) => (
                <tr key={run.id} className="border-b border-line last:border-0">
                  <td className="px-4 py-2.5 font-mono text-[12px] text-ink">#{run.id}</td>
                  <td className="px-4 py-2.5 text-ink">
                    {run.mode === 'dry_run' ? 'Dry run' : 'Live'}
                  </td>
                  <td className="px-4 py-2.5"><StatusPill status={run.status} /></td>
                  <td className="px-4 py-2.5 text-right font-mono tabular-nums">{run.success_count}</td>
                  <td className="px-4 py-2.5 text-right font-mono tabular-nums">{run.failure_count}</td>
                  <td className="px-4 py-2.5 text-right font-mono tabular-nums">{run.skipped_count}</td>
                  <td className="px-4 py-2.5 font-mono text-[12px]">{run.portal_reference || '—'}</td>
                  <td className="px-4 py-2.5 text-ink-500">{formatDateTime(run.finished_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card className="mb-5">
        <CardHeader title="Record-by-record outcome" eyebrow={`${report.rows.length} rows`} />
        <div className="overflow-x-auto">
          <table className="w-full min-w-max text-[13px]">
            <thead>
              <tr className="border-b border-line bg-paper text-left">
                <Th>Row</Th><Th>Enrollment</Th><Th>Student</Th>
                <Th className="text-right">Marks</Th><Th>Match</Th><Th>Status</Th><Th>Portal</Th>
              </tr>
            </thead>
            <tbody>
              {report.rows.map((row) => (
                <tr key={row.id} className="border-b border-line last:border-0">
                  <td className="px-4 py-2 font-mono text-[11px] text-ink-300">{row.row_number}</td>
                  <td className="px-4 py-2 font-mono text-[12px] text-ink">
                    {row.matched_enrollment || row.raw_enrollment || MISSING}
                  </td>
                  <td className="px-4 py-2 text-ink">{row.matched_name || row.raw_name || MISSING}</td>
                  <td className="px-4 py-2 text-right font-mono tabular-nums text-ink">
                    {formatMarks(row.parsed_marks, row.is_absent)}
                  </td>
                  <td className="px-4 py-2 text-[12px] text-ink-500">
                    {matchMethodLabel(row.match_method)}
                  </td>
                  <td className="px-4 py-2"><StatusPill status={row.final_status} /></td>
                  <td className="px-4 py-2 max-w-[16rem] truncate text-[12px] text-ink-500">
                    {row.portal_message || '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card>
        <CardHeader
          title="Audit summary"
          eyebrow={`${report.audit_summary.length} entries`}
          description="Chronological record of every action taken on this batch."
        />
        <ul className="divide-y divide-line">
          {report.audit_summary.map((log) => (
            <li key={log.id} className="flex flex-wrap items-start gap-3 px-5 py-2.5">
              <span className="w-40 shrink-0 font-mono text-[11px] text-ink-300">
                {formatDateTime(log.created_at)}
              </span>
              <span className="w-32 shrink-0 font-mono text-[11px] uppercase tracking-wider text-ink-500">
                {log.action}
              </span>
              <span className="min-w-0 flex-1 text-[13px] leading-relaxed text-ink">
                {log.summary}
              </span>
              <span className="shrink-0 text-[12px] text-ink-500">{log.actor_name}</span>
            </li>
          ))}
        </ul>
      </Card>

      <p className="mt-6 text-center font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
        Generated by the AI-assisted internal examination marks entry system
      </p>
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

function Line({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-line py-1.5">
      <span className="shrink-0 text-ink-500">{label}</span>
      <span className={`min-w-0 break-words text-right text-ink ${mono ? 'font-mono text-[12px]' : ''}`}>
        {value}
      </span>
    </div>
  )
}
