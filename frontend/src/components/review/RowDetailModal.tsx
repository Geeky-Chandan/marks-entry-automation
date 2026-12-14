import { useEffect, useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'

import type { BatchRow, Student } from '../../api/types'
import { formatMarks } from '../../lib/format'
import { Button } from '../ui/Button'
import { Input, Label, Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { StatusPill } from '../ui/StatusPill'
import { AiAdvicePanel } from './AiAdvicePanel'
import { IssueList } from './IssueList'
import { MatchCandidates } from './MatchCandidates'
import { RecommendationPanel } from './RecommendationPanel'

interface RowDetailModalProps {
  row: BatchRow | null
  maxMarks: number
  roster: Student[]
  editable: boolean
  busy: boolean
  onClose: () => void
  onSave: (payload: { marks?: string; name?: string; enrollment?: string }) => void
  onResolve: (action: 'accept' | 'assign' | 'skip' | 'absent' | 'unskip', studentId?: number) => void
}

export function RowDetailModal({
  row, maxMarks, roster, editable, busy, onClose, onSave, onResolve,
}: RowDetailModalProps) {
  const [marks, setMarks] = useState('')
  const [name, setName] = useState('')
  const [enrollment, setEnrollment] = useState('')
  const [manualStudent, setManualStudent] = useState('')
  const { batchId } = useParams()

  useEffect(() => {
    if (!row) return
    setMarks(row.raw_marks)
    setName(row.raw_name)
    setEnrollment(row.raw_enrollment)
    setManualStudent(row.matched_student_id ? String(row.matched_student_id) : '')
  }, [row])

  const dirty = useMemo(() => {
    if (!row) return false
    return marks !== row.raw_marks || name !== row.raw_name || enrollment !== row.raw_enrollment
  }, [row, marks, name, enrollment])

  if (!row) return null

  return (
    <Modal
      open={Boolean(row)}
      onClose={onClose}
      width="xl"
      title={`Row ${row.row_number} — ${row.raw_name || 'unnamed record'}`}
      description={`As it appears in the uploaded sheet, and what the system matched it to.`}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Close</Button>
          {editable ? (
            <>
              <Button
                variant="secondary"
                disabled={busy}
                onClick={() => onResolve(row.final_status === 'SKIPPED' ? 'unskip' : 'skip')}
              >
                {row.final_status === 'SKIPPED' ? 'Put back in batch' : 'Skip this record'}
              </Button>
              <Button
                variant="secondary"
                disabled={busy}
                onClick={() => onResolve('absent')}
              >
                Mark absent
              </Button>
              <Button
                variant="primary"
                loading={busy}
                disabled={!dirty}
                onClick={() => onSave({ marks, name, enrollment })}
              >
                Save changes
              </Button>
            </>
          ) : null}
        </>
      }
    >
      <div className="space-y-5">
        <div className="flex flex-wrap items-center gap-2">
          <StatusPill status={row.final_status} />
          <StatusPill status={row.validation_status} />
          {row.match_method !== 'NONE' ? (
            <span className="rounded border border-line bg-paper px-2 py-0.5 font-mono text-[11px] uppercase tracking-wider text-ink-500">
              {row.match_method.replace(/_/g, ' ')}
            </span>
          ) : null}
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <div>
            <Label htmlFor="row-enrollment">Enrollment in file</Label>
            <Input
              id="row-enrollment"
              className="font-mono"
              value={enrollment}
              disabled={!editable}
              onChange={(event) => setEnrollment(event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="row-name">Name in file</Label>
            <Input
              id="row-name"
              value={name}
              disabled={!editable}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div>
            <Label htmlFor="row-marks" hint={`max ${maxMarks}`}>Marks</Label>
            <Input
              id="row-marks"
              className="font-mono"
              value={marks}
              disabled={!editable}
              onChange={(event) => setMarks(event.target.value)}
            />
          </div>
        </div>

        <div className="rounded-md border border-line bg-paper px-4 py-3">
          <p className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
            Matched roster record
          </p>
          {row.matched_student_id ? (
            <p className="mt-1.5 text-[13px] text-ink">
              <span className="font-mono font-medium">{row.matched_enrollment}</span>
              {' — '}
              {row.matched_name}
              <span className="ml-2 text-ink-500">
                (name similarity {row.name_score.toFixed(0)}%)
              </span>
            </p>
          ) : (
            <p className="mt-1.5 text-[13px] text-ink-500">Not matched to any student yet.</p>
          )}
          <p className="mt-1 text-[12px] text-ink-500">
            Parsed marks: <span className="font-mono">{formatMarks(row.parsed_marks, row.is_absent)}</span>
            {row.portal_message ? ` · Portal: ${row.portal_message}` : ''}
          </p>
        </div>

        <div>
          <h3 className="mb-2 text-[13px] font-semibold text-ink">Issues</h3>
          <IssueList issues={row.issues} />
        </div>

        <div>
          <h3 className="mb-2 text-[13px] font-semibold text-ink">
            Recommendation
          </h3>
          <RecommendationPanel
            row={row}
            editable={editable}
            busy={busy}
            onAccept={() => onResolve('accept')}
            onAssign={(studentId) => onResolve('assign', studentId)}
            onSkip={() => onResolve('skip')}
          />
        </div>

        {batchId ? (
          <AiAdvicePanel
            batchId={Number(batchId)}
            row={row}
            editable={editable}
            busy={busy}
            candidates={[
              ...row.candidates,
              ...(row.matched_student_id && row.matched_enrollment
                ? [{ student_id: row.matched_student_id, enrollment_no: row.matched_enrollment,
                     name: row.matched_name ?? '' }]
                : []),
            ]}
            onApply={(action, studentId) => onResolve(action, studentId)}
          />
        ) : null}

        {editable ? (
          <div>
            <h3 className="mb-2 text-[13px] font-semibold text-ink">All candidates</h3>
            <MatchCandidates
              candidates={row.candidates}
              selectedId={row.matched_student_id}
              busy={busy}
              onAssign={(studentId) => onResolve('assign', studentId)}
            />

            <div className="mt-4">
              <Label htmlFor="manual-student">Or pick any student from the roster</Label>
              <div className="flex gap-2">
                <Select
                  id="manual-student"
                  value={manualStudent}
                  onChange={(event) => setManualStudent(event.target.value)}
                >
                  <option value="">Select a student…</option>
                  {roster.map((student) => (
                    <option key={student.id} value={student.id}>
                      {student.enrollment_no} — {student.name}
                    </option>
                  ))}
                </Select>
                <Button
                  variant="secondary"
                  disabled={!manualStudent || busy}
                  onClick={() => onResolve('assign', Number(manualStudent))}
                >
                  Assign
                </Button>
              </div>
            </div>
          </div>
        ) : null}
      </div>
    </Modal>
  )
}
