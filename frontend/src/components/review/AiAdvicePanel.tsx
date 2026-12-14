import { Sparkles } from 'lucide-react'

import type { BatchRow } from '../../api/types'
import { useAiRowAdvice, useAiStatus } from '../../hooks/queries'
import { formatDateTime } from '../../lib/format'
import { Button } from '../ui/Button'

const ACTION_TEXT: Record<string, string> = {
  accept: 'Accept the current match',
  assign: 'Assign to a different student',
  absent: 'Mark the student absent',
  skip: 'Skip this record',
  review: 'Check the paper sheet before deciding',
}

interface AiAdvicePanelProps {
  batchId: number
  row: BatchRow
  editable: boolean
  busy: boolean
  candidates: { student_id: number; enrollment_no: string; name: string }[]
  onApply: (action: 'accept' | 'assign' | 'skip' | 'absent', studentId?: number) => void
}

/** A second opinion from the AI. Advisory only: applying it is a normal,
 *  audited faculty decision. */
export function AiAdvicePanel({ batchId, row, editable, busy, candidates, onApply }: AiAdvicePanelProps) {
  const { data: ai } = useAiStatus()
  const advise = useAiRowAdvice(batchId)
  if (!ai?.available) return null

  const advice = row.ai_advice
  const target = advice?.student_id
    ? candidates.find((c) => c.student_id === advice.student_id)
    : undefined
  const canApply = editable && advice && advice.action !== 'review' &&
    (advice.action !== 'assign' || target)

  return (
    <div className="rounded-md border border-seal/25 bg-seal-light/50 px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="flex items-center gap-2 text-[13px] font-semibold text-ink">
          <Sparkles className="h-4 w-4 text-seal" aria-hidden />
          AI second opinion
        </p>
        <Button
          size="sm"
          variant="secondary"
          loading={advise.isPending}
          onClick={() => advise.mutate(row.id)}
        >
          {advice ? 'Ask again' : 'Ask AI'}
        </Button>
      </div>

      {advice ? (
        <div className="mt-2 space-y-1.5 text-[13px] leading-relaxed text-ink">
          <p>
            <span className="font-medium">{ACTION_TEXT[advice.action] ?? advice.action}</span>
            {target ? (
              <span className="font-mono text-[12px]"> → {target.enrollment_no} {target.name}</span>
            ) : null}
            <span className="ml-2 text-ink-500">({Math.round(advice.confidence)}% confident)</span>
          </p>
          <p className="text-ink-500">{advice.reasoning}</p>
          {advice.marks_comment ? <p className="text-warn">{advice.marks_comment}</p> : null}
          <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-300">
            {advice.model} · {formatDateTime(advice.generated_at)} · advisory, you decide
          </p>
          {canApply ? (
            <Button
              size="sm"
              variant="primary"
              disabled={busy}
              onClick={() => onApply(
                advice.action as 'accept' | 'assign' | 'skip' | 'absent',
                advice.student_id ?? undefined,
              )}
            >
              Apply this suggestion
            </Button>
          ) : null}
        </div>
      ) : (
        <p className="mt-1.5 text-[12px] text-ink-500">
          The AI weighs the roster candidates, Indian name variants and common digit slips,
          then explains what it would do. Nothing changes until you act.
        </p>
      )}
    </div>
  )
}
