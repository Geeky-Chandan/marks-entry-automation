import { Download, FileCheck2, PlayCircle, Search, ShieldCheck, Zap } from 'lucide-react'
import { useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'

import {
  DEFAULT_LAUNCH_OPTIONS, RunLaunchOptions, toStartRunInput,
} from '../components/automation/RunLaunchOptions'
import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { AiBriefingCard } from '../components/review/AiBriefingCard'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Banner, Spinner, StatTile } from '../components/ui/Feedback'
import { Input, Label, Select, Textarea } from '../components/ui/Field'
import { Modal } from '../components/ui/Modal'
import { StatusPill } from '../components/ui/StatusPill'
import {
  useApproveBatch, useBatch, useRejectBatch, useRows, useRuns, useSettings, useStartRun,
  useSummary, useUnmatchedReport,
} from '../hooks/queries'
import { liveRunGate } from '../lib/batches'
import { cn } from '../lib/cn'
import { formatDateTime, formatMarks, shortHash } from '../lib/format'
import { MATCH_METHOD_LABELS } from '../lib/rows'

/** Provenance line of a batch's rows; none for an ordinary spreadsheet upload. */
const SOURCE_LABEL: Record<string, string> = {
  ocr_scan: 'Paper sheet, read on this server (offline)',
  ai_scan: 'Scanned sheet, transcribed by AI',
}

export function VerificationPage() {
  const { batchId } = useParams()
  const id = Number(batchId)
  const navigate = useNavigate()

  const { data: batch, isLoading } = useBatch(id)
  const { data: summary } = useSummary(id)
  const { data: rows } = useRows(id)
  const { data: runs } = useRuns(id)
  const { data: settings } = useSettings()
  const approve = useApproveBatch(id)
  const reject = useRejectBatch(id)
  const startRun = useStartRun(id)
  const unmatchedReport = useUnmatchedReport()

  const [confirmOpen, setConfirmOpen] = useState(false)
  const [confirmation, setConfirmation] = useState('')
  const [rejectOpen, setRejectOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [launchOptions, setLaunchOptions] = useState(DEFAULT_LAUNCH_OPTIONS)

  // Filters for the final mark sheet.
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('ALL')
  const [confidenceFilter, setConfidenceFilter] = useState('ALL')
  const [enrollmentFilter, setEnrollmentFilter] = useState('')

  const submittable = useMemo(
    () => (rows ?? []).filter((row) =>
      ['READY', 'ABSENT', 'SUBMITTED'].includes(row.final_status)),
    [rows],
  )

  const visibleRows = useMemo(() => {
    const needle = search.trim().toLowerCase()
    const enrollmentNeedle = enrollmentFilter.trim().toLowerCase()
    return submittable.filter((row) => {
      if (statusFilter !== 'ALL' && row.final_status !== statusFilter) return false

      if (confidenceFilter === 'EXACT' && row.match_method !== 'EXACT') return false
      if (confidenceFilter === 'NAME_EXACT' && row.match_method !== 'NAME_EXACT') return false
      if (confidenceFilter === 'FUZZY'
        && !['FUZZY_ENROLLMENT', 'FUZZY_NAME'].includes(row.match_method)) return false
      if (confidenceFilter === 'MANUAL' && row.match_method !== 'MANUAL') return false
      if (confidenceFilter === 'BELOW_95' && row.match_score >= 95) return false
      if (confidenceFilter === 'NAME_DOUBT'
        && !(row.raw_name && row.name_score < 80)) return false

      if (enrollmentNeedle
        && !(row.matched_enrollment ?? '').toLowerCase().includes(enrollmentNeedle)
        && !(row.raw_enrollment ?? '').toLowerCase().includes(enrollmentNeedle)) return false

      if (needle) {
        const haystack = [
          row.matched_enrollment, row.matched_name,
          row.raw_enrollment, row.raw_name, row.raw_marks,
        ].join(' ').toLowerCase()
        if (!haystack.includes(needle)) return false
      }
      return true
    })
  }, [submittable, search, statusFilter, confidenceFilter, enrollmentFilter])

  const filtersActive = search !== '' || statusFilter !== 'ALL'
    || confidenceFilter !== 'ALL' || enrollmentFilter !== ''

  if (isLoading || !batch || !summary) {
    return <AppShell title="Verification"><Spinner label="Loading verification summary" /></AppShell>
  }

  const approved = ['APPROVED', 'DRY_RUN_PASSED', 'SUBMITTING', 'COMPLETED', 'PARTIALLY_FAILED']
    .includes(batch.status)
  // The same rule the server applies when the live run is requested,
  // including the "Require dry run" setting.
  const live = liveRunGate(batch, runs, settings)

  const launch = (mode: 'dry_run' | 'live') => {
    startRun.mutate(toStartRunInput(mode, launchOptions), {
      onSuccess: (run) => navigate(`/batch/${batch.id}/run/${run.id}`),
    })
  }

  return (
    <AppShell
      title="Verification dashboard"
      subtitle={`Batch #${batch.id} · ${batch.course_code} ${batch.exam_type} · max ${batch.max_marks}`}
    >
      <WizardSteps current={approved ? 'run' : 'verify'} batchId={batch.id} />

      <div className="mb-5 grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <StatTile label="Ready" value={summary.ready} tone="ok" />
        <StatTile label="Absent" value={summary.absent} tone="info" />
        <StatTile label="Review" value={summary.review} tone={summary.review ? 'warn' : 'neutral'} />
        <StatTile label="Invalid" value={summary.invalid} tone={summary.invalid ? 'bad' : 'neutral'} />
        <StatTile label="Skipped" value={summary.skipped} />
      </div>

      <div className="grid gap-5 lg:grid-cols-[1.55fr_1fr]">
        <div className="space-y-5">
          {summary.blocking_issues.length > 0 ? (
            <Banner tone={summary.can_approve ? 'warn' : 'bad'} title="Before you approve">
              <ul className="mt-1 space-y-1">
                {summary.blocking_issues.map((issue) => (
                  <li key={issue}>· {issue}</li>
                ))}
              </ul>
              <Button
                size="sm"
                variant="secondary"
                className="mt-3"
                icon={<Download className="h-3.5 w-3.5" />}
                loading={unmatchedReport.isPending}
                onClick={() => unmatchedReport.mutate(batch.id)}
              >
                Download unmatched-record report
              </Button>
            </Banner>
          ) : (
            <Banner tone="ok" title="Nothing is blocking this batch">
              Every record is validated, matched and accounted for.
            </Banner>
          )}

          {summary.missing_from_file.length > 0 ? (
            <Card>
              <CardHeader
                title="On the roster but not in the file"
                eyebrow={`${summary.missing_from_file.length} of ${summary.roster_total} students`}
                description="These students will keep whatever the portal already holds. This is a warning, not a blocker."
              />
              <CardBody>
                <ul className="flex flex-wrap gap-2">
                  {summary.missing_from_file.map((student) => (
                    <li
                      key={student.id}
                      className="rounded border border-line bg-paper px-2.5 py-1 text-[12px]"
                    >
                      <span className="font-mono text-ink">{student.enrollment_no}</span>
                      <span className="ml-2 text-ink-500">{student.name}</span>
                    </li>
                  ))}
                </ul>
              </CardBody>
            </Card>
          ) : null}

          <Card>
            <CardHeader
              title="Final mark sheet"
              eyebrow={filtersActive
                ? `${visibleRows.length} of ${submittable.length} records shown`
                : `${submittable.length} records will be submitted`}
              description="This is the exact set of values the automation engine will type into the portal."
              actions={filtersActive ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setSearch('')
                    setStatusFilter('ALL')
                    setConfidenceFilter('ALL')
                    setEnrollmentFilter('')
                  }}
                >
                  Clear filters
                </Button>
              ) : undefined}
            />

            <div className="grid gap-3 border-b border-line px-5 py-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="relative">
                <Search
                  className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-300"
                  aria-hidden
                />
                <Input
                  aria-label="Search the mark sheet"
                  className="h-9 pl-8"
                  placeholder="Search name or marks"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </div>
              <Input
                aria-label="Filter by enrollment number"
                className="h-9 font-mono"
                placeholder="Enrollment number"
                value={enrollmentFilter}
                onChange={(event) => setEnrollmentFilter(event.target.value)}
              />
              <Select
                aria-label="Filter by status"
                className="h-9"
                value={statusFilter}
                onChange={(event) => setStatusFilter(event.target.value)}
              >
                <option value="ALL">All statuses</option>
                <option value="READY">Ready</option>
                <option value="ABSENT">Absent</option>
                <option value="SUBMITTED">Submitted</option>
              </Select>
              <Select
                aria-label="Filter by match confidence"
                className="h-9"
                value={confidenceFilter}
                onChange={(event) => setConfidenceFilter(event.target.value)}
              >
                <option value="ALL">Any confidence</option>
                <option value="EXACT">Exact enrollment only</option>
                <option value="NAME_EXACT">{MATCH_METHOD_LABELS.NAME_EXACT} only</option>
                <option value="FUZZY">Fuzzy matches</option>
                <option value="MANUAL">Chosen by faculty</option>
                <option value="BELOW_95">Match below 95%</option>
                <option value="NAME_DOUBT">Name agreement below 80%</option>
              </Select>
            </div>

            <div className="max-h-[26rem] overflow-auto">
              <table className="w-full min-w-max text-[13px]">
                <thead className="sticky top-0">
                  <tr className="border-b border-line bg-paper text-left">
                    <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Enrollment</th>
                    <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Student</th>
                    <th className="px-4 py-2.5 text-right font-mono text-[11px] uppercase tracking-wider text-ink-300">Marks</th>
                    <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Source</th>
                    <th className="px-4 py-2.5 text-right font-mono text-[11px] uppercase tracking-wider text-ink-300">Confidence</th>
                    <th className="px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRows.map((row) => (
                    <tr key={row.id} className="border-b border-line last:border-0">
                      <td className="px-4 py-2.5 font-mono text-[12px] text-ink">{row.matched_enrollment}</td>
                      <td className="px-4 py-2.5 text-ink">{row.matched_name}</td>
                      <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink">
                        {formatMarks(row.parsed_marks, row.is_absent)}
                      </td>
                      <td className="px-4 py-2.5 text-[12px] text-ink-500">
                        {row.match_method === 'MANUAL' ? 'Faculty decision' : 'Automatic'}
                      </td>
                      <td className={cn(
                        'px-4 py-2.5 text-right font-mono text-[12px] tabular-nums',
                        row.match_score >= 95 ? 'text-ink-500' : 'text-warn',
                      )}>
                        {row.match_score.toFixed(0)}%
                      </td>
                      <td className="px-4 py-2.5"><StatusPill status={row.final_status} /></td>
                    </tr>
                  ))}
                  {visibleRows.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-4 py-8 text-center text-[13px] text-ink-300">
                        No records match these filters.
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </Card>
        </div>

        <div className="space-y-5">
          <AiBriefingCard batch={batch} />

          <Card>
            <CardHeader title="File integrity" eyebrow="Provenance" />
            <CardBody className="space-y-2 text-[13px]">
              <Line label="File" value={batch.original_filename} />
              {SOURCE_LABEL[batch.source_type] ? (
                <Line label="Source" value={SOURCE_LABEL[batch.source_type]} />
              ) : null}
              <Line label="SHA-256" value={shortHash(batch.file_hash)} mono />
              <Line label="Uploaded by" value={batch.uploaded_by_name} />
              <Line label="Uploaded at" value={formatDateTime(batch.created_at)} />
              <Line label="Rows read" value={String(batch.row_count)} mono />
              {batch.notes ? <Line label="Notes" value={batch.notes} /> : null}
            </CardBody>
          </Card>

          <Card>
            <CardHeader title="Approval" eyebrow="Governance gate" />
            <CardBody className="space-y-3">
              {approved ? (
                <div className="rounded-md border border-seal/30 bg-seal-light px-4 py-4 text-center">
                  <span className="stamp text-[12px]">Approved</span>
                  <p className="mt-3 text-[13px] text-ink">
                    {batch.approved_by_name}
                  </p>
                  <p className="font-mono text-[11px] text-ink-500">
                    {formatDateTime(batch.approved_at)}
                  </p>
                </div>
              ) : (
                <>
                  <p className="text-[13px] leading-relaxed text-ink-500">
                    Approving locks this batch. Records can no longer be edited and the
                    automation engine is unlocked.
                  </p>
                  <Button
                    variant="primary"
                    className="w-full"
                    icon={<ShieldCheck className="h-4 w-4" />}
                    disabled={!summary.can_approve}
                    onClick={() => setConfirmOpen(true)}
                  >
                    Approve batch
                  </Button>
                  <Button
                    variant="ghost"
                    className="w-full"
                    onClick={() => setRejectOpen(true)}
                  >
                    Reject batch
                  </Button>
                </>
              )}
            </CardBody>
          </Card>

          {approved ? (
            <Card>
              <CardHeader title="Automation" eyebrow="Portal entry" />
              <CardBody className="space-y-3">
                <RunLaunchOptions
                  idPrefix="verify-launch"
                  value={launchOptions}
                  onChange={setLaunchOptions}
                />
                <Button
                  variant="brass"
                  className="w-full"
                  icon={<PlayCircle className="h-4 w-4" />}
                  loading={startRun.isPending}
                  disabled={live.busy}
                  onClick={() => launch('dry_run')}
                >
                  Start dry run
                </Button>
                <p className="text-[12px] leading-relaxed text-ink-500">
                  Fills every field and reaches the confirmation page without submitting.
                </p>

                <Button
                  variant="primary"
                  className="w-full"
                  icon={<Zap className="h-4 w-4" />}
                  loading={startRun.isPending}
                  disabled={!live.allowed}
                  onClick={() => launch('live')}
                >
                  Run live submission
                </Button>
                {live.reason ? (
                  <p className="text-[12px] leading-relaxed text-warn">{live.reason}</p>
                ) : !live.requireDryRun && !live.cleanDryRun ? (
                  <p className="text-[12px] leading-relaxed text-ink-500">
                    Settings allow a live run without a dry run. A dry run is still the safer first step.
                  </p>
                ) : null}

                {runs && runs.length > 0 ? (
                  <ul className="space-y-1.5 border-t border-line pt-3">
                    {runs.map((run) => (
                      <li key={run.id}>
                        <button
                          type="button"
                          onClick={() => navigate(`/batch/${batch.id}/run/${run.id}`)}
                          className="flex w-full items-center justify-between gap-2 rounded px-2 py-1.5 text-left hover:bg-paper"
                        >
                          <span className="font-mono text-[12px] text-ink">
                            #{run.id} {run.mode === 'dry_run' ? 'dry run' : run.mode === 'extension' ? 'extension' : 'live'}
                          </span>
                          <StatusPill status={run.status} />
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : null}

                <Button
                  variant="secondary"
                  className="w-full"
                  icon={<FileCheck2 className="h-4 w-4" />}
                  onClick={() => navigate(`/batch/${batch.id}/report`)}
                >
                  Open processing report
                </Button>
              </CardBody>
            </Card>
          ) : null}
        </div>
      </div>

      <Modal
        open={confirmOpen}
        title="Approve this batch"
        description="This action is recorded against your name and cannot be undone."
        onClose={() => setConfirmOpen(false)}
        width="md"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmOpen(false)}>Cancel</Button>
            <Button
              variant="primary"
              loading={approve.isPending}
              disabled={confirmation.trim().toUpperCase() !== 'APPROVE'}
              onClick={() =>
                approve.mutate(confirmation, {
                  onSuccess: () => {
                    setConfirmOpen(false)
                    setConfirmation('')
                  },
                })}
            >
              Approve batch
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div className="rounded-md border border-line bg-paper px-4 py-3 text-[13px] text-ink">
            <p>{summary.ready} records will be submitted with marks.</p>
            <p>{summary.absent} records will be marked absent.</p>
            <p>{summary.skipped} records are excluded.</p>
          </div>
          <div>
            <Label htmlFor="confirm">Type APPROVE to confirm</Label>
            <Input
              id="confirm"
              className="font-mono uppercase"
              value={confirmation}
              placeholder="APPROVE"
              onChange={(event) => setConfirmation(event.target.value)}
            />
          </div>
        </div>
      </Modal>

      <Modal
        open={rejectOpen}
        title="Reject this batch"
        description="Give a reason so the rejection is traceable in the audit log."
        onClose={() => setRejectOpen(false)}
        width="md"
        footer={
          <>
            <Button variant="ghost" onClick={() => setRejectOpen(false)}>Cancel</Button>
            <Button
              variant="danger"
              loading={reject.isPending}
              disabled={!reason.trim()}
              onClick={() =>
                reject.mutate(reason, {
                  onSuccess: () => {
                    setRejectOpen(false)
                    navigate('/dashboard')
                  },
                })}
            >
              Reject batch
            </Button>
          </>
        }
      >
        <Label htmlFor="reason">Reason</Label>
        <Textarea
          id="reason"
          value={reason}
          placeholder="e.g. Wrong assessment selected, re-uploading against IA2"
          onChange={(event) => setReason(event.target.value)}
        />
      </Modal>
    </AppShell>
  )
}

function Line({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-line pb-2 last:border-0 last:pb-0">
      <span className="shrink-0 text-ink-500">{label}</span>
      <span className={`min-w-0 break-words text-right text-ink ${mono ? 'font-mono text-[12px]' : ''}`}>
        {value}
      </span>
    </div>
  )
}
