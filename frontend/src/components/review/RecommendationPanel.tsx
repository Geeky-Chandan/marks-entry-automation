import { AlertTriangle, Check, Lightbulb, Lock, UserCheck } from 'lucide-react'

import type { BatchRow } from '../../api/types'
import { cn } from '../../lib/cn'
import { Button } from '../ui/Button'
import { ConfidenceBar } from './ConfidenceBar'

interface RecommendationPanelProps {
  row: BatchRow
  editable: boolean
  busy: boolean
  onAccept: () => void
  onAssign: (studentId: number) => void
  onSkip: () => void
}

const ACTION_STYLE: Record<string, { tone: string; label: string }> = {
  accept: { tone: 'border-ok/30 bg-ok-bg', label: 'Recommended' },
  review: { tone: 'border-warn/30 bg-warn-bg', label: 'Needs your judgement' },
  manual: { tone: 'border-bad/30 bg-bad-bg', label: 'No recommendation' },
  resolved: { tone: 'border-seal/30 bg-seal-light', label: 'Decided by you' },
}

export function RecommendationPanel({
  row, editable, busy, onAccept, onAssign, onSkip,
}: RecommendationPanelProps) {
  const recommendation = row.recommendation

  if (!recommendation) {
    return (
      <div className="rounded-md border border-line bg-paper px-4 py-3 text-[13px] text-ink-500">
        No recommendation has been generated for this record yet. Run matching first.
      </div>
    )
  }

  const style = ACTION_STYLE[recommendation.action] ?? ACTION_STYLE.manual
  const hasCautions = recommendation.cautions.length > 0

  return (
    <div className={cn('rounded-lg border-2', style.tone)}>
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-3">
        <div className="flex min-w-0 items-start gap-2.5">
          <Lightbulb className="mt-0.5 h-4 w-4 shrink-0 text-ink-500" aria-hidden />
          <div className="min-w-0">
            <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-ink-500">
              Recommendation · {style.label}
            </p>
            <p className="mt-1 text-[14px] font-semibold leading-snug text-ink">
              {recommendation.headline}
            </p>
          </div>
        </div>
        <div className="shrink-0">
          <ConfidenceBar score={recommendation.confidence} label="Match" />
          {row.raw_name ? (
            <p className="mt-1 text-right font-mono text-[11px] text-ink-500">
              name {recommendation.name_confidence.toFixed(0)}%
            </p>
          ) : null}
        </div>
      </header>

      <div className="space-y-4 px-4 py-3">
        {recommendation.signals.length > 0 ? (
          <section>
            <h4 className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.16em] text-ink-500">
              Why this was suggested
            </h4>
            <ul className="space-y-1.5">
              {recommendation.signals.map((signal, index) => (
                <li key={index} className="flex gap-2 text-[13px] leading-relaxed text-ink">
                  <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ok" aria-hidden />
                  <span>{signal}</span>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        {hasCautions ? (
          <section>
            <h4 className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.16em] text-ink-500">
              Why it is not automatic
            </h4>
            <ul className="space-y-1.5">
              {recommendation.cautions.map((caution, index) => (
                <li key={index} className="flex gap-2 text-[13px] leading-relaxed text-ink">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warn" aria-hidden />
                  <span>{caution}</span>
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        {recommendation.alternatives.length > 0 ? (
          <section>
            <h4 className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.16em] text-ink-500">
              Other students considered
            </h4>
            <ul className="space-y-1.5">
              {recommendation.alternatives.map((alternative) => (
                <li
                  key={alternative.student_id}
                  className="flex flex-wrap items-center gap-3 rounded border border-line bg-white px-3 py-2"
                >
                  <div className="min-w-0 flex-1">
                    <p className="font-mono text-[12px] text-ink">{alternative.enrollment_no}</p>
                    <p className="truncate text-[12px] text-ink-500">{alternative.name}</p>
                  </div>
                  <span className="font-mono text-[12px] tabular-nums text-ink-500">
                    {alternative.score.toFixed(0)}%
                  </span>
                  {editable ? (
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => onAssign(alternative.student_id)}
                    >
                      Use instead
                    </Button>
                  ) : null}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <p className="flex items-start gap-2 rounded border border-line bg-white px-3 py-2 text-[12px] leading-relaxed text-ink-500">
          <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          <span>{recommendation.advisory}</span>
        </p>

        {editable ? (
          <div className="flex flex-wrap gap-2">
            <Button
              variant="primary"
              icon={<UserCheck className="h-3.5 w-3.5" />}
              disabled={busy || recommendation.student_id === null}
              onClick={onAccept}
            >
              Accept this recommendation
            </Button>
            <Button variant="secondary" disabled={busy} onClick={onSkip}>
              Skip this record
            </Button>
          </div>
        ) : null}
      </div>
    </div>
  )
}
