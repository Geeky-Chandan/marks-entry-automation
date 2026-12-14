import { UserCheck } from 'lucide-react'

import type { MatchCandidate } from '../../api/types'
import { cn } from '../../lib/cn'
import { Button } from '../ui/Button'
import { ConfidenceBar } from './ConfidenceBar'

interface MatchCandidatesProps {
  candidates: MatchCandidate[]
  selectedId?: number | null
  onAssign: (studentId: number) => void
  busy?: boolean
}

export function MatchCandidates({
  candidates, selectedId, onAssign, busy,
}: MatchCandidatesProps) {
  if (candidates.length === 0) {
    return (
      <p className="rounded border border-line bg-paper px-3 py-2 text-[13px] text-ink-500">
        No roster student resembles this record. Pick one manually or skip the record.
      </p>
    )
  }

  return (
    <ul className="space-y-2">
      {candidates.map((candidate) => {
        const selected = selectedId === candidate.student_id
        return (
          <li
            key={candidate.student_id}
            className={cn(
              'flex flex-wrap items-center gap-3 rounded-md border px-3 py-2.5',
              selected ? 'border-seal bg-seal-light' : 'border-line bg-white',
            )}
          >
            <div className="min-w-0 flex-1">
              <p className="font-mono text-[12px] font-medium text-ink">
                {candidate.enrollment_no}
              </p>
              <p className="truncate text-[13px] text-ink">{candidate.name}</p>
              <p className="mt-0.5 text-[11px] text-ink-500">{candidate.reason}</p>
            </div>
            <ConfidenceBar score={candidate.score} label="Match" />
            <Button
              size="sm"
              variant={selected ? 'primary' : 'secondary'}
              icon={<UserCheck className="h-3.5 w-3.5" />}
              disabled={busy}
              onClick={() => onAssign(candidate.student_id)}
            >
              {selected ? 'Selected' : 'Use this student'}
            </Button>
          </li>
        )
      })}
    </ul>
  )
}
