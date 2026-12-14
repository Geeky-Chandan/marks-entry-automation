import { Pencil, Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import type { ReactNode } from 'react'

import * as api from '../../api/endpoints'
import type { AdminCourse } from '../../api/types'
import { useAdminCourses, useAdminMutation, useUsers } from '../../hooks/queries'
import { Button } from '../ui/Button'
import { Card, CardHeader } from '../ui/Card'
import { EmptyState, Spinner } from '../ui/Feedback'
import { FieldError, Input, Label, Select, Toggle } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { Pill } from '../ui/StatusPill'

function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return (
    <th className={`whitespace-nowrap px-4 py-2.5 font-mono text-[11px] uppercase tracking-wider text-ink-300 ${className ?? ''}`}>
      {children}
    </th>
  )
}

export function CoursesPanel({ canEdit }: { canEdit: boolean }) {
  const { data: courses, isLoading } = useAdminCourses()
  const [editing, setEditing] = useState<AdminCourse | null>(null)
  const [creating, setCreating] = useState(false)
  const [deleting, setDeleting] = useState<AdminCourse | null>(null)

  const toggle = useAdminMutation(
    (course: AdminCourse) => api.updateCourse(course.id, { is_active: !course.is_active }),
    (c) => (c.is_active ? `${c.code} reactivated.` : `${c.code} deactivated. Its exams are hidden from new uploads.`),
  )
  const remove = useAdminMutation((id: number) => api.deleteCourse(id), 'Course deleted.')

  return (
    <>
      <Card>
        <CardHeader
          title="Courses"
          eyebrow={`${courses?.length ?? 0} courses`}
          description="Each course has its own roster (enrolled students) and one or more exams. Deactivated courses disappear from the upload screen but keep their history."
          actions={canEdit ? (
            <Button size="sm" variant="primary" icon={<Plus className="h-4 w-4" />}
              onClick={() => setCreating(true)}>
              Add course
            </Button>
          ) : undefined}
        />
        {isLoading ? <Spinner label="Loading courses" /> : null}
        {!isLoading && (courses?.length ?? 0) === 0 ? (
          <EmptyState title="No courses yet"
            message="Add the courses taught this term, then enrol students and create their exams." />
        ) : null}
        {courses && courses.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-max text-[13px]">
              <thead>
                <tr className="border-b border-line bg-paper text-left">
                  <Th>Code</Th>
                  <Th>Name</Th>
                  <Th className="text-right">Sem</Th>
                  <Th className="text-right">Credits</Th>
                  <Th>Faculty</Th>
                  <Th className="text-right">Students</Th>
                  <Th className="text-right">Exams</Th>
                  <Th>Status</Th>
                  {canEdit ? <Th className="text-right">Actions</Th> : null}
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {courses.map((course) => (
                  <tr key={course.id} className="hover:bg-paper/60">
                    <td className="px-4 py-2.5 font-mono text-[12px] font-medium text-ink">{course.code}</td>
                    <td className="px-4 py-2.5 text-ink">
                      {course.name}
                      <span className="block text-[11px] text-ink-300">{course.department}</span>
                    </td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink-500">{course.semester}</td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink-500">{course.credits || '—'}</td>
                    <td className="px-4 py-2.5 text-ink-500">{course.faculty_name ?? '—'}</td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink">{course.student_count}</td>
                    <td className="px-4 py-2.5 text-right font-mono tabular-nums text-ink">{course.exam_count}</td>
                    <td className="px-4 py-2.5">
                      <Pill tone={course.is_active ? 'ok' : 'neutral'}>
                        {course.is_active ? 'Active' : 'Inactive'}
                      </Pill>
                    </td>
                    {canEdit ? (
                      <td className="px-4 py-2.5">
                        <div className="flex justify-end gap-1">
                          <Button size="sm" variant="ghost" icon={<Pencil className="h-3.5 w-3.5" />}
                            onClick={() => setEditing(course)}>Edit</Button>
                          <Button size="sm" variant="ghost" onClick={() => toggle.mutate(course)}>
                            {course.is_active ? 'Deactivate' : 'Reactivate'}
                          </Button>
                          <Button size="sm" variant="ghost" aria-label={`Delete ${course.code}`}
                            icon={<Trash2 className="h-3.5 w-3.5 text-bad" />}
                            onClick={() => setDeleting(course)} />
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
        <CourseModal course={editing} onClose={() => { setCreating(false); setEditing(null) }} />
      ) : null}

      <Modal
        open={deleting !== null}
        width="md"
        title={`Delete ${deleting?.code ?? 'course'}`}
        onClose={() => setDeleting(null)}
        footer={(
          <>
            <Button variant="secondary" onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="danger" loading={remove.isPending}
              onClick={() => deleting && remove.mutate(deleting.id, {
                onSettled: () => setDeleting(null),
              })}>
              Delete course
            </Button>
          </>
        )}
      >
        <p className="text-[13px] leading-relaxed text-ink-500">
          This deletes {deleting?.code} {deleting?.name}, its {deleting?.exam_count ?? 0} exam(s)
          and {deleting?.student_count ?? 0} enrollment(s). Students themselves stay on the
          roster. A course with uploaded mark sheets cannot be deleted; deactivate it instead.
        </p>
      </Modal>
    </>
  )
}

function CourseModal({ course, onClose }: { course: AdminCourse | null; onClose: () => void }) {
  const { data: users } = useUsers()
  const [code, setCode] = useState(course?.code ?? '')
  const [name, setName] = useState(course?.name ?? '')
  const [semester, setSemester] = useState(String(course?.semester ?? 1))
  const [credits, setCredits] = useState(String(course?.credits ?? 0))
  const [department, setDepartment] = useState(course?.department ?? '')
  const [facultyId, setFacultyId] = useState<string>(course?.faculty_id ? String(course.faculty_id) : '')
  const [active, setActive] = useState(course?.is_active ?? true)
  const [error, setError] = useState('')

  const create = useAdminMutation(api.createCourse, (c) => `Created ${c.code}.`)
  const update = useAdminMutation(
    (patch: Partial<api.CourseInput>) => api.updateCourse(course?.id as number, patch),
    (c) => `Saved ${c.code}.`,
  )
  const staff = (users ?? []).filter((u) => u.is_active && (u.role === 'faculty' || u.role === 'hod'))

  const submit = () => {
    const sem = Number(semester)
    const cr = Number(credits)
    if (!code.trim() || !name.trim()) {
      setError('Course code and name are required.')
      return
    }
    if (!Number.isInteger(sem) || sem < 1 || sem > 12) {
      setError('Semester must be a whole number from 1 to 12.')
      return
    }
    if (!Number.isInteger(cr) || cr < 0 || cr > 40) {
      setError('Credits must be a whole number from 0 to 40.')
      return
    }
    setError('')
    const payload: api.CourseInput = {
      code: code.trim().toUpperCase(), name: name.trim(), semester: sem, credits: cr,
      department: department.trim(), faculty_id: facultyId ? Number(facultyId) : null,
      is_active: active,
    }
    if (course) update.mutate(payload, { onSuccess: onClose })
    else create.mutate(payload, { onSuccess: onClose })
  }

  return (
    <Modal
      open
      title={course ? `Edit ${course.code}` : 'Add course'}
      onClose={onClose}
      footer={(
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={create.isPending || update.isPending} onClick={submit}>
            {course ? 'Save changes' : 'Create course'}
          </Button>
        </>
      )}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="co-code">Course code</Label>
          <Input id="co-code" className="font-mono uppercase" placeholder="ARO373"
            value={code} onChange={(e) => setCode(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="co-name">Course name</Label>
          <Input id="co-name" value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="co-sem">Semester</Label>
          <Input id="co-sem" type="number" min={1} max={12} className="font-mono"
            value={semester} onChange={(e) => setSemester(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="co-cr">Credits</Label>
          <Input id="co-cr" type="number" min={0} max={40} className="font-mono"
            value={credits} onChange={(e) => setCredits(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="co-dept" hint="blank uses the institution's department">Department</Label>
          <Input id="co-dept" value={department} onChange={(e) => setDepartment(e.target.value)} />
        </div>
        <div>
          <Label htmlFor="co-fac">Course faculty</Label>
          <Select id="co-fac" value={facultyId} onChange={(e) => setFacultyId(e.target.value)}>
            <option value="">Not assigned</option>
            {staff.map((u) => (
              <option key={u.id} value={u.id}>{u.name}{u.employee_code ? ` (${u.employee_code})` : ''}</option>
            ))}
          </Select>
        </div>
        <div className="sm:col-span-2">
          <Toggle checked={active} onChange={setActive} label="Active"
            description="Inactive courses are hidden from the upload screen." />
        </div>
      </div>
      <FieldError>{error}</FieldError>
    </Modal>
  )
}
