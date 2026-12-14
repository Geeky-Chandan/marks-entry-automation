import { Lock, Pencil, Plus, Trash2, Unlock } from 'lucide-react'
import { useMemo, useState } from 'react'
import type { ReactNode } from 'react'

import * as api from '../../api/endpoints'
import type { AdminExam } from '../../api/types'
import {
  useAdminCourses, useAdminExams, useAdminMutation, useBranding,
} from '../../hooks/queries'
import { Button } from '../ui/Button'
import { Card, CardHeader } from '../ui/Card'
import { Banner, EmptyState, Spinner } from '../ui/Feedback'
import { FieldError, Input, Label, Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { Pill } from '../ui/StatusPill'

function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return (
    <th className={`whitespace-nowrap px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300 ${className ?? ''}`}>
      {children}
    </th>
  )
}

export function ExamsPanel({ canEdit }: { canEdit: boolean }) {
  const { data: exams, isLoading } = useAdminExams()
  const [editing, setEditing] = useState<AdminExam | null>(null)
  const [creating, setCreating] = useState(false)
  const [deleting, setDeleting] = useState<AdminExam | null>(null)

  const sorted = useMemo(
    () => [...(exams ?? [])].sort((a, b) =>
      a.course.code.localeCompare(b.course.code) || a.exam_type.localeCompare(b.exam_type)),
    [exams],
  )

  const lock = useAdminMutation(
    (exam: AdminExam) => api.updateExam(exam.id, { is_locked: !exam.is_locked }),
    (e) => (e.is_locked
      ? `${e.course.code} ${e.exam_type} locked. No new sheets can be uploaded against it.`
      : `${e.course.code} ${e.exam_type} unlocked.`),
  )
  const remove = useAdminMutation((id: number) => api.deleteExam(id), 'Exam deleted.')

  return (
    <>
      <Card>
        <CardHeader
          title="Examinations"
          eyebrow={`${sorted.length} exams`}
          description="Maximum marks drive the range check on every uploaded sheet. The portal code is the mark sheet the automation opens on the examination portal."
          actions={canEdit ? (
            <Button size="sm" variant="primary" icon={<Plus className="h-4 w-4" />}
              onClick={() => setCreating(true)}>
              Add exam
            </Button>
          ) : undefined}
        />
        {isLoading ? <Spinner label="Loading exams" /> : null}
        {!isLoading && sorted.length === 0 ? (
          <EmptyState title="No exams yet"
            message="Create an exam for a course (for example Internal Assessment 1, out of 40) before uploading marks." />
        ) : null}
        {sorted.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-max text-[13px]">
              <thead>
                <tr className="border-b border-line bg-paper text-left">
                  <Th>Course</Th>
                  <Th>Exam</Th>
                  <Th className="text-right">Max</Th>
                  <Th>Year</Th>
                  <Th>Portal code</Th>
                  <Th className="text-right">Students</Th>
                  <Th className="text-right">Batches</Th>
                  <Th>Entry</Th>
                  {canEdit ? <Th className="text-right">Actions</Th> : null}
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {sorted.map((exam) => (
                  <tr key={exam.id} className="hover:bg-paper/60">
                    <td className="px-4 py-2.5">
                      <p className="font-mono text-[12px] font-medium text-ink">{exam.course.code}</p>
                      <p className="text-[12px] text-ink-500">{exam.course.name}</p>
                    </td>
                    <td className="px-4 py-2.5 text-ink">{exam.exam_type}</td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink">{exam.max_marks}</td>
                    <td className="px-4 py-2.5 font-mono text-[12px] text-ink-500">{exam.academic_year}</td>
                    <td className="px-4 py-2.5 font-mono text-[12px] text-ink">{exam.portal_code}</td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink-500">{exam.student_count}</td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink-500">{exam.batch_count}</td>
                    <td className="px-4 py-2.5">
                      <Pill tone={exam.is_locked ? 'warn' : 'ok'}>{exam.is_locked ? 'Locked' : 'Open'}</Pill>
                    </td>
                    {canEdit ? (
                      <td className="px-4 py-2.5">
                        <div className="flex justify-end gap-1">
                          <Button size="sm" variant="ghost" icon={<Pencil className="h-3.5 w-3.5" />}
                            onClick={() => setEditing(exam)}>Edit</Button>
                          <Button size="sm" variant="ghost"
                            icon={exam.is_locked ? <Unlock className="h-3.5 w-3.5" /> : <Lock className="h-3.5 w-3.5" />}
                            onClick={() => lock.mutate(exam)}>
                            {exam.is_locked ? 'Unlock' : 'Lock'}
                          </Button>
                          <Button size="sm" variant="ghost" aria-label={`Delete ${exam.exam_type}`}
                            disabled={exam.batch_count > 0}
                            title={exam.batch_count > 0 ? 'Sheets have been uploaded; lock it instead.' : undefined}
                            icon={<Trash2 className="h-3.5 w-3.5 text-bad" />}
                            onClick={() => setDeleting(exam)} />
                        </div>
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </Card>

      {creating || editing ? (
        <ExamModal exam={editing} onClose={() => { setCreating(false); setEditing(null) }} />
      ) : null}

      <Modal
        open={deleting !== null}
        width="md"
        title="Delete exam"
        onClose={() => setDeleting(null)}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="danger" loading={remove.isPending}
              onClick={() => deleting && remove.mutate(deleting.id, { onSettled: () => setDeleting(null) })}>
              Delete exam
            </Button>
          </>
        )}
      >
        <p className="text-[13px] leading-relaxed text-ink-500">
          Delete {deleting?.course.code} {deleting?.exam_type}? This is only possible while no
          mark sheet has been uploaded against it.
        </p>
      </Modal>
    </>
  )
}

function ExamModal({ exam, onClose }: { exam: AdminExam | null; onClose: () => void }) {
  const { data: courses } = useAdminCourses()
  const { data: brand } = useBranding()
  const [courseId, setCourseId] = useState(exam ? String(exam.course_id) : '')
  const [examType, setExamType] = useState(exam?.exam_type ?? '')
  const [maxMarks, setMaxMarks] = useState(String(exam?.max_marks ?? 40))
  const [year, setYear] = useState(exam?.academic_year ?? '')
  const [portalCode, setPortalCode] = useState(exam?.portal_code ?? '')
  const [error, setError] = useState('')

  const create = useAdminMutation(api.createExam,
    (e) => `Created ${e.course.code} ${e.exam_type} (portal code ${e.portal_code}).`)
  const update = useAdminMutation(
    (patch: Partial<api.ExamInput>) => api.updateExam(exam?.id as number, patch),
    (e) => `Saved ${e.course.code} ${e.exam_type}.`,
  )
  const marksFrozen = (exam?.batch_count ?? 0) > 0

  const submit = () => {
    const max = Number(maxMarks)
    if (!courseId) {
      setError('Choose the course.')
      return
    }
    if (!examType.trim()) {
      setError('Name the exam, for example Internal Assessment 1.')
      return
    }
    if (!Number.isFinite(max) || max < 1 || max > 1000) {
      setError('Maximum marks must be between 1 and 1000.')
      return
    }
    setError('')
    if (exam) {
      const patch: Partial<api.ExamInput> = {
        exam_type: examType.trim(), academic_year: year.trim(), portal_code: portalCode.trim(),
      }
      if (!marksFrozen) patch.max_marks = Math.round(max)
      update.mutate(patch, { onSuccess: onClose })
    } else {
      create.mutate({
        course_id: Number(courseId), exam_type: examType.trim(), max_marks: Math.round(max),
        academic_year: year.trim(), portal_code: portalCode.trim(),
      }, { onSuccess: onClose })
    }
  }

  return (
    <Modal
      open
      title={exam ? `Edit ${exam.course.code} ${exam.exam_type}` : 'Add exam'}
      onClose={onClose}
      footer={(
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={create.isPending || update.isPending} onClick={submit}>
            {exam ? 'Save changes' : 'Create exam'}
          </Button>
        </>
      )}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <Label htmlFor="ex-course">Course</Label>
          <Select id="ex-course" value={courseId} disabled={Boolean(exam)}
            onChange={(e) => setCourseId(e.target.value)}>
            <option value="">Choose a course</option>
            {(courses ?? []).map((c) => (
              <option key={c.id} value={c.id}>{c.code} · {c.name}{c.is_active ? '' : ' (inactive)'}</option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="ex-type">Exam name</Label>
          <Input id="ex-type" placeholder="Internal Assessment 1" value={examType}
            onChange={(e) => setExamType(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="ex-max">Maximum marks</Label>
          <Input id="ex-max" type="number" min={1} max={1000} className="font-mono"
            disabled={marksFrozen} value={maxMarks} onChange={(e) => setMaxMarks(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="ex-year" hint={brand?.academic_year ? `blank uses ${brand.academic_year}` : undefined}>
            Academic year
          </Label>
          <Input id="ex-year" className="font-mono" placeholder={brand?.academic_year ?? '2025-26'}
            value={year} onChange={(e) => setYear(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="ex-portal" hint="blank to generate">Portal sheet code</Label>
          <Input id="ex-portal" className="font-mono" placeholder="ARO373-IA1" value={portalCode}
            onChange={(e) => setPortalCode(e.target.value)} />
        </div>
      </div>
      {marksFrozen ? (
        <Banner tone="info" className="mt-4">
          Sheets have already been uploaded against this exam, so its maximum marks are fixed.
          Create a new exam if the paper changed.
        </Banner>
      ) : null}
      <FieldError>{error}</FieldError>
    </Modal>
  )
}
