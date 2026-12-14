import { CheckCircle2, FileSpreadsheet, Upload } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import * as api from '../../api/endpoints'
import { errorMessage } from '../../api/client'
import type { RosterImportResult } from '../../api/types'
import { useAdminCourses, useAdminMutation } from '../../hooks/queries'
import { Button } from '../ui/Button'
import { Banner, StatTile } from '../ui/Feedback'
import { FieldError, Input, Label, Toggle } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { Pill } from '../ui/StatusPill'

const FIELD_LABELS: Record<string, string> = {
  enrollment: 'Enrollment',
  name: 'Name',
  semester: 'Semester',
  section: 'Section',
  programme: 'Programme',
  batch_year: 'Batch',
  email: 'Email',
  courses: 'Courses',
}

export function RosterImportModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { data: courses } = useAdminCourses()
  const inputRef = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [courseIds, setCourseIds] = useState<number[]>([])
  const [semester, setSemester] = useState('')
  const [updateExisting, setUpdateExisting] = useState(true)
  const [deactivateMissing, setDeactivateMissing] = useState(false)
  const [preview, setPreview] = useState<RosterImportResult | null>(null)
  const [done, setDone] = useState<RosterImportResult | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [error, setError] = useState('')

  const commit = useAdminMutation(
    api.importRoster,
    (r) => `Roster imported: ${r.created} new, ${r.updated} updated, ${r.enrolled} enrollment(s).`,
  )

  useEffect(() => {
    if (!open) {
      setFile(null)
      setCourseIds([])
      setSemester('')
      setUpdateExisting(true)
      setDeactivateMissing(false)
      setPreview(null)
      setDone(null)
      setError('')
    }
  }, [open])

  // Any change to the options invalidates the preview.
  useEffect(() => {
    setPreview(null)
  }, [file, courseIds, semester, updateExisting, deactivateMissing])

  const input = (dryRun: boolean): api.RosterImportInput => ({
    file: file as File,
    courseIds,
    defaultSemester: semester ? Number(semester) : 0,
    updateExisting,
    deactivateMissing,
    dryRun,
  })

  const runPreview = async () => {
    if (!file) {
      setError('Choose an Excel or CSV file first.')
      return
    }
    setError('')
    setPreviewing(true)
    try {
      setPreview(await api.importRoster(input(true)))
    } catch (caught) {
      setError(errorMessage(caught, 'The file could not be read.'))
    } finally {
      setPreviewing(false)
    }
  }

  const runImport = () => {
    commit.mutate(input(false), { onSuccess: (result) => setDone(result) })
  }

  const result = done ?? preview

  return (
    <Modal
      open={open}
      width="xl"
      title="Import student roster"
      description="Upload the roster as Excel or CSV. Only enrollment number and name are required; semester, section, programme, batch, email and course codes are picked up when present."
      onClose={onClose}
      footer={done ? (
        <Button variant="primary" onClick={onClose}>Close</Button>
      ) : (
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button variant="secondary" loading={previewing} onClick={() => void runPreview()}>
            Preview
          </Button>
          <Button
            variant="primary"
            icon={<Upload className="h-4 w-4" />}
            disabled={!preview || preview.rows === 0}
            loading={commit.isPending}
            onClick={runImport}
          >
            Import {preview ? `${preview.rows} rows` : ''}
          </Button>
        </>
      )}
    >
      {done ? (
        <Banner tone="ok" title="Import complete" className="mb-4">
          {done.created} student(s) added, {done.updated} updated, {done.unchanged} unchanged,{' '}
          {done.enrolled} enrollment(s) created
          {done.deactivated ? `, ${done.deactivated} deactivated` : ''}. The change is in the
          audit log.
        </Banner>
      ) : (
        <div className="grid gap-5 lg:grid-cols-2">
          <div className="space-y-4">
            <div>
              <Label>Roster file</Label>
              <button
                type="button"
                onClick={() => inputRef.current?.click()}
                className="flex w-full items-center gap-3 rounded-md border border-dashed border-line bg-paper px-4 py-4 text-left hover:border-seal"
              >
                <FileSpreadsheet className="h-5 w-5 shrink-0 text-ink-300" />
                <span className="min-w-0">
                  <span className="block truncate text-[13px] font-medium text-ink">
                    {file ? file.name : 'Choose .xlsx, .xlsm or .csv'}
                  </span>
                  <span className="block text-[12px] text-ink-500">
                    {file ? `${(file.size / 1024).toFixed(1)} KB` : 'Header row can be anywhere in the first rows.'}
                  </span>
                </span>
              </button>
              <input
                ref={inputRef}
                type="file"
                accept=".xlsx,.xlsm,.csv,.tsv"
                className="hidden"
                onChange={(event) => setFile(event.target.files?.[0] ?? null)}
              />
            </div>
            <div>
              <Label htmlFor="imp-sem" hint="used when the file has no semester column">
                Default semester
              </Label>
              <Input id="imp-sem" type="number" min={1} max={12} className="font-mono"
                value={semester} onChange={(e) => setSemester(e.target.value)} />
            </div>
            <Toggle
              checked={updateExisting}
              onChange={setUpdateExisting}
              label="Update students already on the roster"
              description="Names, sections and other details are overwritten from the file. Off: existing students are left untouched."
            />
            <Toggle
              checked={deactivateMissing}
              onChange={setDeactivateMissing}
              label="Deactivate students missing from this file"
              description="Use only when the file is the complete roster. Deactivated students drop out of matching but keep their history."
            />
          </div>

          <div>
            <Label>Enrol everyone in the file into</Label>
            <div className="max-h-72 space-y-1.5 overflow-y-auto rounded-md border border-line p-3">
              {(courses ?? []).filter((c) => c.is_active).map((c) => (
                <label key={c.id} className="flex items-center gap-2 text-[13px] text-ink">
                  <input
                    type="checkbox"
                    checked={courseIds.includes(c.id)}
                    onChange={() => setCourseIds((ids) => (ids.includes(c.id)
                      ? ids.filter((id) => id !== c.id) : [...ids, c.id]))}
                  />
                  <span className="font-mono text-[12px]">{c.code}</span>
                  <span className="truncate text-ink-500">{c.name}</span>
                </label>
              ))}
              {(courses ?? []).length === 0 ? (
                <p className="text-[13px] text-ink-300">No courses yet. Create courses first, or import without enrolling.</p>
              ) : null}
            </div>
            <p className="mt-1.5 text-[12px] text-ink-500">
              A "Courses" column in the file (codes separated by ; or ,) enrols per student as well.
            </p>
          </div>
        </div>
      )}

      <FieldError>{error}</FieldError>

      {result ? (
        <div className="mt-5 space-y-4 border-t border-line pt-4">
          {!done ? (
            <p className="flex items-center gap-2 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
              <CheckCircle2 className="h-3.5 w-3.5" /> Preview: nothing has been saved yet
            </p>
          ) : null}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
            <StatTile label="Rows" value={result.rows} />
            <StatTile label="New" value={result.created} tone="ok" />
            <StatTile label="Updated" value={result.updated} tone="info" />
            <StatTile label="Enrollments" value={result.enrolled} />
            <StatTile label="Deactivated" value={result.deactivated}
              tone={result.deactivated ? 'warn' : 'neutral'} />
          </div>

          {result.errors.length > 0 ? (
            <Banner tone="warn" title={`${result.errors.length} problem(s) in the file`}>
              <ul className="list-disc space-y-0.5 pl-4">
                {result.errors.slice(0, 12).map((message) => <li key={message}>{message}</li>)}
              </ul>
              {result.errors.length > 12 ? <p className="mt-1">…and {result.errors.length - 12} more.</p> : null}
            </Banner>
          ) : null}

          <div>
            <p className="mb-1.5 font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
              Detected columns
            </p>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(result.column_map).map(([field, index]) => (
                <Pill key={field} tone="seal">
                  {FIELD_LABELS[field] ?? field} ← {result.headers[index] || `column ${index + 1}`}
                </Pill>
              ))}
            </div>
          </div>

          {result.preview.length > 0 ? (
            <div className="overflow-x-auto rounded-md border border-line">
              <table className="w-full min-w-max text-[12px]">
                <thead>
                  <tr className="border-b border-line bg-paper text-left font-mono text-[10px] uppercase tracking-wider text-ink-300">
                    <th className="px-3 py-2">Row</th>
                    <th className="px-3 py-2">Enrollment</th>
                    <th className="px-3 py-2">Name</th>
                    <th className="px-3 py-2">Sem</th>
                    <th className="px-3 py-2">Sec</th>
                    <th className="px-3 py-2">Programme</th>
                    <th className="px-3 py-2">Courses</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {result.preview.map((row) => (
                    <tr key={row.row_number}>
                      <td className="px-3 py-1.5 font-mono text-ink-300">{row.row_number}</td>
                      <td className="px-3 py-1.5 font-mono text-ink">{row.enrollment_no}</td>
                      <td className="px-3 py-1.5 text-ink">{row.name}</td>
                      <td className="px-3 py-1.5 font-mono text-ink-500">{row.semester ?? '—'}</td>
                      <td className="px-3 py-1.5 font-mono text-ink-500">{row.section || '—'}</td>
                      <td className="px-3 py-1.5 text-ink-500">{row.programme || '—'}</td>
                      <td className="px-3 py-1.5 font-mono text-ink-500">{row.courses.join(', ') || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {result.rows > result.preview.length ? (
                <p className="border-t border-line bg-paper px-3 py-1.5 text-[12px] text-ink-500">
                  First {result.preview.length} of {result.rows} rows shown.
                </p>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
    </Modal>
  )
}
