import {
  ArrowRight, Camera, FileSpreadsheet, Info, Loader2, ScanLine, Sparkles,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { errorMessage, errorStatus, isTimeout } from '../api/client'
import { aiColumnMap, SCAN_TIMEOUT_MS } from '../api/endpoints'

import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { ColumnMapper } from '../components/upload/ColumnMapper'
import { Dropzone } from '../components/upload/Dropzone'
import { PaperSheetPicker, usePdfPageCounts } from '../components/upload/PaperSheetPicker'
import { PreviewTable } from '../components/upload/PreviewTable'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Banner, ProgressBar } from '../components/ui/Feedback'
import { Label, Select, Textarea } from '../components/ui/Field'
import { useAiStatus, useCreateBatch, useExams, useScanSheet, useScanStatus } from '../hooks/queries'
import { cn } from '../lib/cn'
import { CANONICAL_FIELDS, missingColumns, type CanonicalField } from '../lib/headerMap'
import { parseWorkbook, type ParsedWorkbook } from '../lib/parseWorkbook'
import {
  SCAN_DEFAULTS, estimateScanSeconds, formatSeconds, scanEngineHint, scanErrorTitle,
  scanNavigationState, scanPageTotal, scanProgress, scanSuccessMessage,
} from '../lib/scan'
import { useUiStore } from '../stores/uiStore'

function describeScanError(caught: unknown): { title: string; message: string } {
  if (isTimeout(caught)) {
    return {
      title: 'Reading took too long',
      message: `The page stopped waiting after ${formatSeconds(SCAN_TIMEOUT_MS / 1000)}. Try `
        + 'fewer pages at a time. If the server finished anyway, the batch is on the dashboard.',
    }
  }
  return {
    title: scanErrorTitle(errorStatus(caught)),
    message: errorMessage(caught, 'The sheet could not be read.'),
  }
}

export function UploadPage() {
  const navigate = useNavigate()
  const pushToast = useUiStore((state) => state.pushToast)
  const { data: exams } = useExams()
  const createBatch = useCreateBatch()
  const { data: ai } = useAiStatus()
  const { data: scanStatus } = useScanStatus()
  const scan = useScanSheet()

  // "sheet": Excel/CSV parsed in the browser. "scan": photos, scans or PDFs
  // of a paper mark sheet, read on the server.
  const [mode, setMode] = useState<'sheet' | 'scan'>('sheet')
  const [scanFiles, setScanFiles] = useState<File[]>([])
  const [scanError, setScanError] = useState<{ title: string; message: string } | null>(null)
  const [readStartedAt, setReadStartedAt] = useState(0)
  const [now, setNow] = useState(() => Date.now())
  const [aiMapping, setAiMapping] = useState(false)
  const [aiNote, setAiNote] = useState('')

  const [file, setFile] = useState<File | null>(null)
  const [parsed, setParsed] = useState<ParsedWorkbook | null>(null)
  const [mapping, setMapping] = useState<Partial<Record<CanonicalField, number>>>({})
  const [examId, setExamId] = useState('')
  const [notes, setNotes] = useState('')
  const [parseError, setParseError] = useState('')
  const [parsing, setParsing] = useState(false)

  const scanLimits = scanStatus ?? SCAN_DEFAULTS
  const pdfPages = usePdfPageCounts(scanFiles)
  const scanPages = scanPageTotal(scanFiles, pdfPages)
  const reading = scan.isPending

  // While the server reads, tick once a second for the elapsed time.
  useEffect(() => {
    if (!reading) return undefined
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [reading])

  const loadFile = async (nextFile: File | null, sheetName?: string) => {
    setParseError('')
    if (!nextFile) {
      setFile(null)
      setParsed(null)
      setMapping({})
      return
    }
    setParsing(true)
    try {
      const result = await parseWorkbook(nextFile, sheetName)
      setFile(nextFile)
      setParsed(result)
      setMapping(result.suggestedMap)
      const missing = missingColumns(result.suggestedMap)
      if (missing.length > 0) {
        pushToast('info', `Map these columns before continuing: ${missing.join(', ')}.`)
      }
    } catch (caught) {
      setParseError(caught instanceof Error ? caught.message : 'That file could not be read.')
      setFile(null)
      setParsed(null)
    } finally {
      setParsing(false)
    }
  }

  const missingFields = missingColumns(mapping)
  const ready = Boolean(file && parsed && examId && missingFields.length === 0)

  const suggestWithAi = async () => {
    if (!parsed) return
    setAiMapping(true)
    setAiNote('')
    try {
      const result = await aiColumnMap(parsed.topRows, examId ? Number(examId) : undefined)
      const next: Partial<Record<CanonicalField, number>> = {}
      CANONICAL_FIELDS.forEach((field) => {
        const index = result.column_map[field]
        if (index !== undefined && index < parsed.headers.length) next[field] = index
      })
      setMapping((current) => ({ ...current, ...next }))
      const headerNote = result.header_row_index !== parsed.headerRowIndex
        ? ` The AI read line ${result.header_row_index + 1} as the header row; check the preview.`
        : ''
      setAiNote(`AI mapping applied (${Math.round(result.confidence)}% confidence). ${result.notes}${headerNote}`.trim())
    } catch (caught) {
      pushToast('error', errorMessage(caught, 'The AI could not map the columns.'))
    } finally {
      setAiMapping(false)
    }
  }

  const submitScan = () => {
    if (scanFiles.length === 0 || !examId || reading) return
    setScanError(null)
    setReadStartedAt(Date.now())
    setNow(Date.now())
    scan.mutate(
      { files: scanFiles, examId: Number(examId), notes },
      {
        onSuccess: (result) => {
          pushToast(result.uncertain > 0 ? 'info' : 'success', scanSuccessMessage(result))
          navigate(`/batch/${result.batch.id}/validation`, { state: scanNavigationState(result) })
        },
        onError: (caught) => setScanError(describeScanError(caught)),
      },
    )
  }

  const submit = () => {
    if (!file || !parsed || !examId) return
    createBatch.mutate(
      {
        file,
        examId: Number(examId),
        columnMap: mapping as Record<string, number>,
        sheetName: parsed.activeSheet,
        notes,
      },
      { onSuccess: (batch) => navigate(`/batch/${batch.id}/validation`) },
    )
  }

  const elapsed = reading ? Math.max(0, Math.floor((now - readStartedAt) / 1000)) : 0
  const progress = scanProgress(elapsed, scanPages, scanLimits.seconds_per_page)
  const onServer = scanLimits.engine !== 'claude'

  return (
    <AppShell
      title="Upload marks"
      subtitle={mode === 'scan'
        ? 'Step 1 — add the pages of the paper sheet'
        : 'Step 1 — read the sheet and confirm the columns'}
    >
      <WizardSteps current="upload" />

      <div className="grid gap-5 lg:grid-cols-[1.6fr_1fr]">
        <div className="space-y-5">
          <div
            role="group"
            aria-label="What are you uploading?"
            className="grid grid-cols-2 gap-2 rounded-lg border border-line bg-white p-1.5"
          >
            {([
              ['sheet', FileSpreadsheet, 'Spreadsheet', 'Excel or CSV file'],
              ['scan', Camera, 'Paper sheet', scanEngineHint(scanLimits.engine)],
            ] as const).map(([key, Icon, label, hint]) => (
              <button
                key={key}
                type="button"
                aria-pressed={mode === key}
                disabled={reading}
                onClick={() => setMode(key)}
                className={cn(
                  'flex items-center gap-3 rounded-md px-3 py-2.5 text-left transition-colors disabled:cursor-not-allowed',
                  mode === key ? 'bg-seal-light text-ink' : 'text-ink-500 hover:bg-paper',
                )}
              >
                <Icon className={cn('h-4 w-4 shrink-0', mode === key ? 'text-seal' : '')} aria-hidden />
                <span>
                  <span className="block text-[13px] font-medium">{label}</span>
                  <span className="block text-[11px]">{hint}</span>
                </span>
              </button>
            ))}
          </div>

          {mode === 'scan' ? (
            <Card>
              <CardHeader
                title="Paper mark sheet"
                eyebrow={onServer ? 'Read on this server, offline' : 'Read by the Claude service'}
                description="Photos, scans or a PDF of a handwritten or printed list: enrollment numbers, names or both, with the marks. The pages are read in the order below and joined into one list, which then goes through the same validation, roster matching and approval as a spreadsheet. Anything the reader is unsure of is held for you to check against a picture of that row."
              />
              <CardBody className="space-y-4">
                {scanStatus && !scanStatus.available ? (
                  <Banner tone="warn" title="Paper sheets cannot be read right now">
                    The reader on this server is not available. Upload a spreadsheet instead, or
                    ask the exam cell to check the server.
                  </Banner>
                ) : null}
                <PaperSheetPicker
                  files={scanFiles}
                  limits={scanLimits}
                  pdfPages={pdfPages}
                  disabled={reading}
                  onChange={(next) => {
                    setScanFiles(next)
                    setScanError(null)
                  }}
                />
                {scanError ? (
                  <Banner tone="bad" title={scanError.title}>{scanError.message}</Banner>
                ) : null}
                {reading ? (
                  <div
                    data-testid="scan-progress"
                    className="rounded-md border border-seal/25 bg-seal-light/60 px-4 py-3"
                  >
                    <p role="status" className="flex items-center gap-2 text-[13px] font-medium text-ink">
                      <Loader2 className="h-4 w-4 animate-spin text-seal" aria-hidden />
                      Reading {scanPages} page{scanPages === 1 ? '' : 's'}
                      {onServer ? ' on this server' : ''}…
                    </p>
                    <p className="mt-1 font-mono text-[12px] tabular-nums text-ink-500">
                      {progress.text}
                    </p>
                    <div className="mt-2">
                      <ProgressBar value={progress.percent} total={100} animated />
                    </div>
                    <p className="mt-2 text-[12px] leading-relaxed text-ink-500">
                      Keep this page open. The rows open for validation as soon as the reading
                      is done.
                    </p>
                  </div>
                ) : null}
              </CardBody>
            </Card>
          ) : null}

          {mode === 'sheet' ? (
          <Card>
            <CardHeader
              title="Mark sheet file"
              eyebrow="Source"
              description="The file is parsed in your browser first so you see it immediately. The original is then stored with a SHA-256 hash and re-read on the server."
            />
            <CardBody className="space-y-4">
              <Dropzone
                file={file}
                disabled={parsing || createBatch.isPending}
                onSelect={(next) => void loadFile(next)}
              />
              {parseError ? <Banner tone="bad" title="That file could not be read">{parseError}</Banner> : null}
              {parsing ? <p className="text-[13px] text-ink-500">Reading the workbook…</p> : null}

              {parsed && parsed.sheetNames.length > 1 ? (
                <div className="max-w-xs">
                  <Label htmlFor="sheet">Sheet</Label>
                  <Select
                    id="sheet"
                    value={parsed.activeSheet}
                    onChange={(event) => void loadFile(file, event.target.value)}
                  >
                    {parsed.sheetNames.map((name) => (
                      <option key={name} value={name}>{name}</option>
                    ))}
                  </Select>
                </div>
              ) : null}
            </CardBody>
          </Card>
          ) : null}

          {mode === 'sheet' && parsed ? (
            <>
              <Card>
                <CardHeader
                  title="Column mapping"
                  eyebrow="Detected automatically"
                  description={`Header row found at line ${parsed.headerRowIndex + 1}. Correct any column the system read wrongly.`}
                  actions={ai?.available ? (
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<Sparkles className="h-4 w-4" />}
                      loading={aiMapping}
                      onClick={() => void suggestWithAi()}
                    >
                      Map with AI
                    </Button>
                  ) : undefined}
                />
                <CardBody>
                  {aiNote ? <Banner tone="info" className="mb-4">{aiNote}</Banner> : null}
                  <ColumnMapper
                    headers={parsed.headers}
                    value={mapping}
                    autoDetected={parsed.suggestedMap}
                    onChange={(field, index) =>
                      setMapping((current) => {
                        const next = { ...current }
                        if (index === undefined) delete next[field]
                        else next[field] = index
                        return next
                      })
                    }
                  />
                  {missingFields.length > 0 ? (
                    <Banner tone="warn" className="mt-4" title="Some columns are not mapped">
                      Choose a column for: {missingFields.join(', ')}. A sheet needs the marks
                      plus an enrollment number column, a student name column, or both, so each
                      mark can be matched to a student.
                    </Banner>
                  ) : null}
                </CardBody>
              </Card>

              <Card>
                <CardHeader
                  title="Preview"
                  eyebrow={`${parsed.totalDataRows} data rows`}
                  description="Mapped columns are tinted. This is exactly what the server will read."
                />
                <CardBody>
                  <PreviewTable headers={parsed.headers} rows={parsed.rows} mapping={mapping} />
                </CardBody>
              </Card>
            </>
          ) : null}
        </div>

        <div className="space-y-5">
          <Card>
            <CardHeader title="Examination" eyebrow="Destination" />
            <CardBody className="space-y-4">
              <div>
                <Label htmlFor="exam">Course and assessment</Label>
                <Select
                  id="exam"
                  value={examId}
                  disabled={reading}
                  onChange={(event) => setExamId(event.target.value)}
                >
                  <option value="">Select an examination…</option>
                  {(exams ?? []).map((exam) => (
                    <option key={exam.id} value={exam.id}>
                      {exam.course.code} — {exam.exam_type} (max {exam.max_marks})
                    </option>
                  ))}
                </Select>
              </div>

              {examId ? (
                <div className="rounded-md border border-line bg-paper px-3 py-2.5 text-[12px] leading-relaxed text-ink-500">
                  {(() => {
                    const exam = (exams ?? []).find((entry) => entry.id === Number(examId))
                    if (!exam) return null
                    return (
                      <>
                        <p className="text-ink">{exam.course.name}</p>
                        <p className="mt-1 font-mono">
                          {exam.student_count} students on roster · portal sheet {exam.portal_code}
                        </p>
                      </>
                    )
                  })()}
                </div>
              ) : null}

              <div>
                <Label htmlFor="notes" hint="optional">Notes for the audit trail</Label>
                <Textarea
                  id="notes"
                  value={notes}
                  disabled={reading}
                  placeholder="e.g. Re-upload after correcting two absentee entries"
                  onChange={(event) => setNotes(event.target.value)}
                />
              </div>

              {mode === 'scan' ? (
                <div className="space-y-2">
                  <Button
                    variant="primary"
                    className="w-full"
                    disabled={scanFiles.length === 0 || !examId || scanStatus?.available === false}
                    loading={reading}
                    icon={<ScanLine className="h-4 w-4" />}
                    onClick={submitScan}
                  >
                    Read the sheet
                  </Button>
                  <p className="text-[12px] leading-relaxed text-ink-500">
                    {scanFiles.length === 0
                      ? 'Add the photos, scans or PDF of the sheet first.'
                      : !examId
                        ? 'Choose the examination the marks belong to.'
                        : `${scanPages} page${scanPages === 1 ? '' : 's'} · about `
                          + `${formatSeconds(estimateScanSeconds(scanPages, scanLimits.seconds_per_page))} to read`}
                  </p>
                </div>
              ) : (
                <Button
                  variant="primary"
                  className="w-full"
                  disabled={!ready}
                  loading={createBatch.isPending}
                  icon={<ArrowRight className="h-4 w-4" />}
                  onClick={submit}
                >
                  Upload and validate
                </Button>
              )}
            </CardBody>
          </Card>

          <div className="rounded-lg border border-line bg-white p-4">
            <p className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
              <Info className="h-3 w-3" aria-hidden />
              What happens next
            </p>
            {mode === 'scan' ? (
              <ol className="mt-3 space-y-2 text-[13px] leading-relaxed text-ink-500">
                <li>1. Every row is read from the pages: enrollment number, name and marks, whichever the sheet has.</li>
                <li>2. Rows are checked and matched to the course roster, by enrollment number or by name.</li>
                <li>3. Anything the reader was unsure of is held, with a picture of the row, for you to compare with the paper. Then you approve, dry-run and submit.</li>
              </ol>
            ) : (
              <ol className="mt-3 space-y-2 text-[13px] leading-relaxed text-ink-500">
                <li>1. Every row is checked for blanks, bad formats, duplicates and marks outside the permitted range.</li>
                <li>2. Each row is matched to a student on this course roster.</li>
                <li>3. You review, approve, dry-run, then submit.</li>
              </ol>
            )}
          </div>
        </div>
      </div>
    </AppShell>
  )
}
