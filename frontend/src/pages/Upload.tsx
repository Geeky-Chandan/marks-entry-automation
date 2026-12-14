import { ArrowRight, Camera, FileSpreadsheet, Info, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'

import { errorMessage } from '../api/client'
import { aiColumnMap, aiScanSheet } from '../api/endpoints'

import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { ColumnMapper } from '../components/upload/ColumnMapper'
import { Dropzone } from '../components/upload/Dropzone'
import { PreviewTable } from '../components/upload/PreviewTable'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Banner } from '../components/ui/Feedback'
import { Label, Select, Textarea } from '../components/ui/Field'
import { useAiStatus, useCreateBatch, useExams } from '../hooks/queries'
import { cn } from '../lib/cn'
import { CANONICAL_FIELDS, type CanonicalField } from '../lib/headerMap'
import { parseWorkbook, type ParsedWorkbook } from '../lib/parseWorkbook'
import { useUiStore } from '../stores/uiStore'

export function UploadPage() {
  const navigate = useNavigate()
  const pushToast = useUiStore((state) => state.pushToast)
  const { data: exams } = useExams()
  const createBatch = useCreateBatch()
  const { data: ai } = useAiStatus()

  // "sheet": Excel/CSV parsed in the browser. "scan": a photo or PDF of a
  // paper mark sheet, read on the server by the AI.
  const [mode, setMode] = useState<'sheet' | 'scan'>('sheet')
  const [scanFile, setScanFile] = useState<File | null>(null)
  const [scanning, setScanning] = useState(false)
  const [scanError, setScanError] = useState('')
  const [aiMapping, setAiMapping] = useState(false)
  const [aiNote, setAiNote] = useState('')

  const [file, setFile] = useState<File | null>(null)
  const [parsed, setParsed] = useState<ParsedWorkbook | null>(null)
  const [mapping, setMapping] = useState<Partial<Record<CanonicalField, number>>>({})
  const [examId, setExamId] = useState('')
  const [notes, setNotes] = useState('')
  const [parseError, setParseError] = useState('')
  const [parsing, setParsing] = useState(false)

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
      const missing = CANONICAL_FIELDS.filter((field) => result.suggestedMap[field] === undefined)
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

  const missingFields = CANONICAL_FIELDS.filter((field) => mapping[field] === undefined)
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

  const submitScan = async () => {
    if (!scanFile || !examId) return
    setScanning(true)
    setScanError('')
    try {
      const result = await aiScanSheet({ file: scanFile, examId: Number(examId), notes })
      pushToast(
        result.uncertain > 0 ? 'info' : 'success',
        `Read ${result.batch.row_count} rows from the scan` +
          (result.uncertain > 0 ? `; ${result.uncertain} need checking against the paper.` : '.'),
      )
      navigate(`/batch/${result.batch.id}/validation`)
    } catch (caught) {
      setScanError(errorMessage(caught, 'The scan could not be read.'))
    } finally {
      setScanning(false)
    }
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

  return (
    <AppShell title="Upload marks" subtitle="Step 1 — read the sheet and confirm the columns">
      <WizardSteps current="upload" />

      <div className="grid gap-5 lg:grid-cols-[1.6fr_1fr]">
        <div className="space-y-5">
          {ai?.available ? (
            <div className="grid grid-cols-2 gap-2 rounded-lg border border-line bg-white p-1.5">
              {([
                ['sheet', FileSpreadsheet, 'Spreadsheet', 'Excel or CSV file'],
                ['scan', Camera, 'Paper sheet', 'Photo or PDF, read by AI'],
              ] as const).map(([key, Icon, label, hint]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setMode(key)}
                  className={cn(
                    'flex items-center gap-3 rounded-md px-3 py-2.5 text-left transition-colors',
                    mode === key ? 'bg-seal-light text-ink' : 'text-ink-500 hover:bg-paper',
                  )}
                >
                  <Icon className={cn('h-4 w-4 shrink-0', mode === key ? 'text-seal' : '')} />
                  <span>
                    <span className="block text-[13px] font-medium">{label}</span>
                    <span className="block text-[11px]">{hint}</span>
                  </span>
                </button>
              ))}
            </div>
          ) : null}

          {mode === 'scan' ? (
            <Card>
              <CardHeader
                title="Scanned or photographed mark sheet"
                eyebrow="AI transcription"
                description="The AI reads every row (enrollment, name, marks) from the image or PDF. The result goes through the same validation, roster matching and approval as a spreadsheet. Any value it is unsure of is flagged and held for your review."
              />
              <CardBody className="space-y-4">
                <Dropzone
                  file={scanFile}
                  disabled={scanning}
                  accept=".jpg,.jpeg,.png,.webp,.pdf"
                  title="Drop a photo or PDF of the sheet"
                  hint="JPG, PNG, WEBP or PDF up to 20 MB. Photograph the sheet flat, in good light, with every row in frame."
                  onSelect={setScanFile}
                />
                {scanError ? <Banner tone="bad" title="The scan could not be read">{scanError}</Banner> : null}
                {scanning ? (
                  <p className="flex items-center gap-2 text-[13px] text-ink-500">
                    <Sparkles className="h-3.5 w-3.5 animate-pulse text-seal" />
                    Reading the sheet. This usually takes 20–60 seconds…
                  </p>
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
                      Choose a column for: {missingFields.join(', ')}. Without them the sheet
                      cannot be matched to students.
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
                  placeholder="e.g. Re-upload after correcting two absentee entries"
                  onChange={(event) => setNotes(event.target.value)}
                />
              </div>

              {mode === 'scan' ? (
                <Button
                  variant="primary"
                  className="w-full"
                  disabled={!scanFile || !examId}
                  loading={scanning}
                  icon={<Sparkles className="h-4 w-4" />}
                  onClick={() => void submitScan()}
                >
                  Read sheet with AI
                </Button>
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
            <ol className="mt-3 space-y-2 text-[13px] leading-relaxed text-ink-500">
              <li>1. Every row is checked for blanks, bad formats, duplicates and marks outside the permitted range.</li>
              <li>2. Each row is matched to a student on this course roster.</li>
              <li>3. You review, approve, dry-run, then submit.</li>
            </ol>
          </div>
        </div>
      </div>
    </AppShell>
  )
}
