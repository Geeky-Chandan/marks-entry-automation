import {
  Download, FileSpreadsheet, Pencil, Plus, Search, Trash2, Upload, UserMinus, UserPlus,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'

import * as api from '../../api/endpoints'
import type { AdminStudent } from '../../api/types'
import { useAdminCourses, useAdminMutation, useStudents, useToast } from '../../hooks/queries'
import { errorMessage } from '../../api/client'
import { Button } from '../ui/Button'
import { Card, CardHeader } from '../ui/Card'
import { EmptyState, Spinner } from '../ui/Feedback'
import { FieldError, Input, Label, Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { Pill } from '../ui/StatusPill'
import { RosterImportModal } from './RosterImportModal'

const PAGE_SIZE = 50

function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return (
    <th className={`whitespace-nowrap px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300 ${className ?? ''}`}>
      {children}
    </th>
  )
}

interface StudentForm {
  enrollment_no: string
  name: string
  semester: string
  section: string
  programme: string
  batch_year: string
  email: string
  course_ids: number[]
}

const EMPTY_FORM: StudentForm = {
  enrollment_no: '', name: '', semester: '1', section: '', programme: '',
  batch_year: '', email: '', course_ids: [],
}

export function StudentsPanel({ canEdit }: { canEdit: boolean }) {
  const toast = useToast()
  const [search, setSearch] = useState('')
  const [debounced, setDebounced] = useState('')
  const [courseId, setCourseId] = useState<number | undefined>()
  const [status, setStatus] = useState<'active' | 'inactive' | 'all'>('active')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<number[]>([])

  const [editing, setEditing] = useState<AdminStudent | null>(null)
  const [creating, setCreating] = useState(false)
  const [importing, setImporting] = useState(false)
  const [enrolling, setEnrolling] = useState(false)
  const [deleting, setDeleting] = useState<AdminStudent | null>(null)

  useEffect(() => {
    const handle = window.setTimeout(() => setDebounced(search.trim()), 300)
    return () => window.clearTimeout(handle)
  }, [search])

  useEffect(() => {
    setPage(1)
    setSelected([])
  }, [debounced, courseId, status])

  const { data: courses } = useAdminCourses()
  const { data, isLoading, isFetching } = useStudents({
    search: debounced || undefined, course_id: courseId, status, page, page_size: PAGE_SIZE,
  })

  const toggleActive = useAdminMutation(
    (student: AdminStudent) => api.updateStudent(student.id, { is_active: !student.is_active }),
    (result) => (result.is_active ? `${result.name} reactivated.` : `${result.name} deactivated.`),
  )
  const remove = useAdminMutation(
    (studentId: number) => api.deleteStudent(studentId),
    (result) => (result.outcome === 'deleted'
      ? 'Student deleted.'
      : 'This student has marks on record, so they were deactivated instead of deleted.'),
  )
  const unenroll = useAdminMutation(
    (ids: number[]) => api.unenrollStudents(courseId as number, ids),
    (result) => `Removed ${result.removed} student(s) from the course.`,
  )

  const total = data?.total ?? 0
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const items = data?.items ?? []
  const course = courses?.find((c) => c.id === courseId)
  const allSelected = items.length > 0 && items.every((s) => selected.includes(s.id))

  const download = async (path: string, filename: string) => {
    try {
      await api.downloadFile(path, filename)
    } catch (error) {
      toast('error', errorMessage(error, 'Download failed.'))
    }
  }

  return (
    <>
      <Card>
        <CardHeader
          title="Students"
          eyebrow={`${total} ${status === 'all' ? '' : status} record${total === 1 ? '' : 's'}`}
          description="The roster every uploaded sheet is matched against. Students with marks on record are deactivated rather than deleted."
          actions={(
            <>
              <Button size="sm" variant="ghost" icon={<FileSpreadsheet className="h-4 w-4" />}
                onClick={() => void download('/admin/students/template.csv', 'roster-template.csv')}>
                Template
              </Button>
              <Button size="sm" variant="secondary" icon={<Download className="h-4 w-4" />}
                onClick={() => void download(
                  courseId ? `/admin/students/export.csv?course_id=${courseId}` : '/admin/students/export.csv',
                  courseId ? `roster-${course?.code ?? courseId}.csv` : 'roster.csv',
                )}>
                Export CSV
              </Button>
              {canEdit ? (
                <>
                  <Button size="sm" variant="secondary" icon={<Upload className="h-4 w-4" />}
                    onClick={() => setImporting(true)}>
                    Import roster
                  </Button>
                  <Button size="sm" variant="primary" icon={<Plus className="h-4 w-4" />}
                    onClick={() => setCreating(true)}>
                    Add student
                  </Button>
                </>
              ) : null}
            </>
          )}
        />

        <div className="grid gap-3 border-b border-line px-5 py-4 sm:grid-cols-[1fr_14rem_10rem]">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-300" />
            <Input
              aria-label="Search students"
              className="pl-9"
              placeholder="Search enrollment, name, section or programme"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
            />
          </div>
          <Select
            aria-label="Course"
            value={courseId ?? ''}
            onChange={(event) => setCourseId(event.target.value ? Number(event.target.value) : undefined)}
          >
            <option value="">All courses</option>
            {courses?.map((c) => (
              <option key={c.id} value={c.id}>{c.code} · {c.name}</option>
            ))}
          </Select>
          <Select
            aria-label="Status"
            value={status}
            onChange={(event) => setStatus(event.target.value as typeof status)}
          >
            <option value="active">Active</option>
            <option value="inactive">Inactive</option>
            <option value="all">All</option>
          </Select>
        </div>

        {canEdit && courseId ? (
          <div className="flex flex-wrap items-center gap-2 border-b border-line bg-paper px-5 py-2.5">
            <span className="text-[13px] text-ink-500">
              {course?.code}: {selected.length} selected
            </span>
            <div className="ml-auto flex gap-2">
              <Button size="sm" variant="secondary" icon={<UserPlus className="h-4 w-4" />}
                onClick={() => setEnrolling(true)}>
                Enrol students
              </Button>
              <Button size="sm" variant="danger" icon={<UserMinus className="h-4 w-4" />}
                disabled={selected.length === 0} loading={unenroll.isPending}
                onClick={() => unenroll.mutate(selected, { onSuccess: () => setSelected([]) })}>
                Remove from course
              </Button>
            </div>
          </div>
        ) : null}

        {isLoading ? <Spinner label="Loading students" /> : null}
        {!isLoading && items.length === 0 ? (
          <EmptyState
            title="No students found"
            message={debounced || courseId || status !== 'active'
              ? 'Nothing matches these filters. Clear the search or pick another course.'
              : 'Import the roster from Excel or CSV, or add students one by one.'}
          />
        ) : null}

        {items.length > 0 ? (
          <div className={`overflow-x-auto ${isFetching ? 'opacity-70' : ''}`}>
            <table className="w-full min-w-max text-[13px]">
              <thead>
                <tr className="border-b border-line bg-paper text-left">
                  {canEdit && courseId ? (
                    <Th className="w-10">
                      <input
                        type="checkbox"
                        aria-label="Select all on this page"
                        checked={allSelected}
                        onChange={() => setSelected(allSelected ? [] : items.map((s) => s.id))}
                      />
                    </Th>
                  ) : null}
                  <Th>Enrollment</Th>
                  <Th>Name</Th>
                  <Th>Sem</Th>
                  <Th>Sec</Th>
                  <Th>Programme</Th>
                  <Th>Courses</Th>
                  <Th>Status</Th>
                  {canEdit ? <Th className="text-right">Actions</Th> : null}
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {items.map((student) => (
                  <tr key={student.id} className="hover:bg-paper/60">
                    {canEdit && courseId ? (
                      <td className="px-4 py-2.5">
                        <input
                          type="checkbox"
                          aria-label={`Select ${student.name}`}
                          checked={selected.includes(student.id)}
                          onChange={() => setSelected((current) => (current.includes(student.id)
                            ? current.filter((id) => id !== student.id)
                            : [...current, student.id]))}
                        />
                      </td>
                    ) : null}
                    <td className="px-4 py-2.5 font-mono text-[12px] text-ink">{student.enrollment_no}</td>
                    <td className="px-4 py-2.5 text-ink">
                      {student.name}
                      {student.email ? (
                        <span className="block text-[11px] text-ink-300">{student.email}</span>
                      ) : null}
                    </td>
                    <td className="px-4 py-2.5 font-mono tabular-nums text-ink-500">{student.semester}</td>
                    <td className="px-4 py-2.5 font-mono text-ink-500">{student.section || '—'}</td>
                    <td className="px-4 py-2.5 text-ink-500">
                      {student.programme || '—'}
                      {student.batch_year ? <span className="ml-1 text-ink-300">({student.batch_year})</span> : null}
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="flex flex-wrap gap-1">
                        {student.course_codes.length === 0
                          ? <span className="text-ink-300">None</span>
                          : student.course_codes.map((code) => <Pill key={code}>{code}</Pill>)}
                      </div>
                    </td>
                    <td className="px-4 py-2.5">
                      <Pill tone={student.is_active ? 'ok' : 'neutral'}>
                        {student.is_active ? 'Active' : 'Inactive'}
                      </Pill>
                    </td>
                    {canEdit ? (
                      <td className="px-4 py-2.5">
                        <div className="flex justify-end gap-1">
                          <Button size="sm" variant="ghost" icon={<Pencil className="h-3.5 w-3.5" />}
                            onClick={() => setEditing(student)}>
                            Edit
                          </Button>
                          <Button size="sm" variant="ghost"
                            onClick={() => toggleActive.mutate(student)}>
                            {student.is_active ? 'Deactivate' : 'Reactivate'}
                          </Button>
                          <Button size="sm" variant="ghost" aria-label={`Delete ${student.name}`}
                            icon={<Trash2 className="h-3.5 w-3.5 text-bad" />}
                            onClick={() => setDeleting(student)} />
                        </div>
                      </td>
                    ) : null}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}

        {total > PAGE_SIZE ? (
          <div className="flex items-center justify-between border-t border-line px-5 py-3 text-[13px] text-ink-500">
            <span>
              Showing {(page - 1) * PAGE_SIZE + 1}–{Math.min(page * PAGE_SIZE, total)} of {total}
            </span>
            <div className="flex gap-2">
              <Button size="sm" variant="secondary" disabled={page <= 1}
                onClick={() => setPage((p) => p - 1)}>Previous</Button>
              <span className="self-center font-mono text-[12px]">{page} / {pages}</span>
              <Button size="sm" variant="secondary" disabled={page >= pages}
                onClick={() => setPage((p) => p + 1)}>Next</Button>
            </div>
          </div>
        ) : null}
      </Card>

      {creating || editing ? (
        <StudentModal
          student={editing}
          onClose={() => { setCreating(false); setEditing(null) }}
        />
      ) : null}

      <RosterImportModal open={importing} onClose={() => setImporting(false)} />

      {enrolling && courseId ? (
        <EnrolModal courseId={courseId} courseLabel={course?.code ?? ''}
          onClose={() => setEnrolling(false)} />
      ) : null}

      <Modal
        open={deleting !== null}
        title="Delete student"
        width="md"
        onClose={() => setDeleting(null)}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="danger" loading={remove.isPending}
              onClick={() => deleting && remove.mutate(deleting.id, { onSuccess: () => setDeleting(null) })}>
              Delete
            </Button>
          </>
        )}
      >
        <p className="text-[13px] leading-relaxed text-ink-500">
          Delete <span className="font-medium text-ink">{deleting?.name}</span> (
          <span className="font-mono">{deleting?.enrollment_no}</span>)? If any uploaded sheet
          already has marks for this student, they are deactivated instead so the audit trail
          stays intact.
        </p>
      </Modal>
    </>
  )
}

function StudentModal({ student, onClose }: { student: AdminStudent | null; onClose: () => void }) {
  const { data: courses } = useAdminCourses()
  const [form, setForm] = useState<StudentForm>(() => (student ? {
    enrollment_no: student.enrollment_no, name: student.name, semester: String(student.semester),
    section: student.section, programme: student.programme, batch_year: student.batch_year,
    email: student.email, course_ids: [],
  } : EMPTY_FORM))
  const [error, setError] = useState('')

  const create = useAdminMutation(api.createStudent, (s) => `Added ${s.name}.`)
  const update = useAdminMutation(
    (patch: Partial<api.StudentInput>) => api.updateStudent(student?.id as number, patch),
    (s) => `Saved ${s.name}.`,
  )
  const set = (key: keyof StudentForm, value: string) => setForm((f) => ({ ...f, [key]: value }))

  const submit = () => {
    if (!form.enrollment_no.trim() || !form.name.trim()) {
      setError('Enrollment number and name are required.')
      return
    }
    const semester = Number(form.semester)
    if (!Number.isInteger(semester) || semester < 1 || semester > 12) {
      setError('Semester must be a whole number from 1 to 12.')
      return
    }
    setError('')
    const payload = {
      enrollment_no: form.enrollment_no.trim(), name: form.name.trim(), semester,
      section: form.section.trim(), programme: form.programme.trim(),
      batch_year: form.batch_year.trim(), email: form.email.trim(),
    }
    if (student) {
      update.mutate(payload, { onSuccess: onClose })
    } else {
      create.mutate({ ...payload, course_ids: form.course_ids }, { onSuccess: onClose })
    }
  }

  return (
    <Modal
      open
      title={student ? `Edit ${student.name}` : 'Add student'}
      onClose={onClose}
      footer={(
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={create.isPending || update.isPending} onClick={submit}>
            {student ? 'Save changes' : 'Add student'}
          </Button>
        </>
      )}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="st-enr">Enrollment number</Label>
          <Input id="st-enr" className="font-mono" value={form.enrollment_no}
            onChange={(e) => set('enrollment_no', e.target.value)} />
        </div>
        <div>
          <Label htmlFor="st-name">Full name</Label>
          <Input id="st-name" value={form.name} onChange={(e) => set('name', e.target.value)} />
        </div>
        <div>
          <Label htmlFor="st-sem">Semester</Label>
          <Input id="st-sem" type="number" min={1} max={12} className="font-mono"
            value={form.semester} onChange={(e) => set('semester', e.target.value)} />
        </div>
        <div>
          <Label htmlFor="st-sec">Section</Label>
          <Input id="st-sec" className="font-mono" value={form.section}
            onChange={(e) => set('section', e.target.value)} />
        </div>
        <div>
          <Label htmlFor="st-prog">Programme</Label>
          <Input id="st-prog" placeholder="B.Tech CSE" value={form.programme}
            onChange={(e) => set('programme', e.target.value)} />
        </div>
        <div>
          <Label htmlFor="st-batch">Batch year</Label>
          <Input id="st-batch" placeholder="2022" value={form.batch_year}
            onChange={(e) => set('batch_year', e.target.value)} />
        </div>
        <div className="sm:col-span-2">
          <Label htmlFor="st-email" hint="optional">Email</Label>
          <Input id="st-email" type="email" value={form.email}
            onChange={(e) => set('email', e.target.value)} />
        </div>
        {!student ? (
          <div className="sm:col-span-2">
            <Label>Enrol in courses</Label>
            <div className="grid max-h-40 gap-1.5 overflow-y-auto rounded-md border border-line p-3 sm:grid-cols-2">
              {(courses ?? []).filter((c) => c.is_active).map((c) => (
                <label key={c.id} className="flex items-center gap-2 text-[13px] text-ink">
                  <input
                    type="checkbox"
                    checked={form.course_ids.includes(c.id)}
                    onChange={() => setForm((f) => ({
                      ...f,
                      course_ids: f.course_ids.includes(c.id)
                        ? f.course_ids.filter((id) => id !== c.id)
                        : [...f.course_ids, c.id],
                    }))}
                  />
                  <span className="font-mono text-[12px]">{c.code}</span>
                  <span className="truncate text-ink-500">{c.name}</span>
                </label>
              ))}
              {(courses ?? []).length === 0 ? (
                <p className="text-[13px] text-ink-300">No courses yet.</p>
              ) : null}
            </div>
          </div>
        ) : (
          <p className="text-[12px] text-ink-500 sm:col-span-2">
            Course enrolment is managed from the course filter above.
          </p>
        )}
      </div>
      <FieldError>{error}</FieldError>
    </Modal>
  )
}

function EnrolModal({
  courseId, courseLabel, onClose,
}: { courseId: number; courseLabel: string; onClose: () => void }) {
  const [semester, setSemester] = useState('')
  const [section, setSection] = useState('')
  const [error, setError] = useState('')
  const enrol = useAdminMutation(
    (payload: { semester?: number; section?: string }) => api.enrollStudents(courseId, payload),
    (result) => `Enrolled ${result.added} student(s). ${courseLabel} now has ${result.total}.`,
  )

  const submit = () => {
    if (!semester && !section.trim()) {
      setError('Choose a semester, a section, or both.')
      return
    }
    setError('')
    enrol.mutate({
      semester: semester ? Number(semester) : undefined,
      section: section.trim() || undefined,
    }, { onSuccess: onClose })
  }

  return (
    <Modal
      open
      width="md"
      title={`Enrol students in ${courseLabel}`}
      description="Adds every active student in the chosen semester and/or section. Students already enrolled are left as they are."
      onClose={onClose}
      footer={(
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={enrol.isPending} onClick={submit}>Enrol</Button>
        </>
      )}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="en-sem">Semester</Label>
          <Input id="en-sem" type="number" min={1} max={12} className="font-mono"
            value={semester} onChange={(e) => setSemester(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="en-sec">Section</Label>
          <Input id="en-sec" className="font-mono" placeholder="A" value={section}
            onChange={(e) => setSection(e.target.value)} />
        </div>
      </div>
      <FieldError>{error}</FieldError>
    </Modal>
  )
}
