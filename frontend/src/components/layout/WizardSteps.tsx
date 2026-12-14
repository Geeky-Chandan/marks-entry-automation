import { Check } from 'lucide-react'
import { Link } from 'react-router-dom'

import { cn } from '../../lib/cn'

export type StepId = 'upload' | 'validate' | 'match' | 'verify' | 'run' | 'report'

const STEPS: Array<{ id: StepId; label: string; path: (batchId: number) => string }> = [
  { id: 'upload', label: 'Upload', path: () => '/upload' },
  { id: 'validate', label: 'Validate', path: (id) => `/batch/${id}/validation` },
  { id: 'match', label: 'Match', path: (id) => `/batch/${id}/matching` },
  { id: 'verify', label: 'Verify', path: (id) => `/batch/${id}/verify` },
  { id: 'run', label: 'Run', path: (id) => `/batch/${id}/verify` },
  { id: 'report', label: 'Report', path: (id) => `/batch/${id}/report` },
]

interface WizardStepsProps {
  current: StepId
  batchId?: number
}

export function WizardSteps({ current, batchId }: WizardStepsProps) {
  const currentIndex = STEPS.findIndex((step) => step.id === current)

  return (
    <nav aria-label="Progress" className="no-print mb-5 overflow-x-auto">
      <ol className="flex min-w-max items-center gap-1">
        {STEPS.map((step, index) => {
          const done = index < currentIndex
          const active = index === currentIndex
          const clickable = done && batchId
          const content = (
            <span
              className={cn(
                'flex items-center gap-2 rounded-md px-3 py-1.5 text-[13px] transition-colors',
                active && 'bg-seal text-white font-medium',
                done && 'text-seal hover:bg-seal-light',
                !active && !done && 'text-ink-300',
              )}
            >
              <span
                className={cn(
                  'flex h-5 w-5 items-center justify-center rounded-full border text-[11px] font-mono',
                  active && 'border-white/50 bg-white/15 text-white',
                  done && 'border-seal bg-seal text-white',
                  !active && !done && 'border-line text-ink-300',
                )}
              >
                {done ? <Check className="h-3 w-3" /> : index + 1}
              </span>
              {step.label}
            </span>
          )
          return (
            <li key={step.id} className="flex items-center">
              {clickable ? (
                <Link to={step.path(batchId as number)}>{content}</Link>
              ) : content}
              {index < STEPS.length - 1 ? (
                <span aria-hidden className="mx-0.5 h-px w-4 bg-line" />
              ) : null}
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
