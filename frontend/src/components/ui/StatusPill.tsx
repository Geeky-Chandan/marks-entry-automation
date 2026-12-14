import { cn } from '../../lib/cn'

type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'neutral' | 'seal'

const TONES: Record<Tone, string> = {
  ok: 'bg-ok-bg text-ok border-ok/25',
  warn: 'bg-warn-bg text-warn border-warn/25',
  bad: 'bg-bad-bg text-bad border-bad/25',
  info: 'bg-info-bg text-info border-info/25',
  seal: 'bg-seal-light text-seal border-seal/25',
  neutral: 'bg-paper text-ink-500 border-line',
}

const STATUS_MAP: Record<string, { tone: Tone; label: string }> = {
  // Row statuses
  READY: { tone: 'ok', label: 'Ready' },
  REVIEW: { tone: 'warn', label: 'Review required' },
  INVALID: { tone: 'bad', label: 'Invalid' },
  SKIPPED: { tone: 'neutral', label: 'Skipped' },
  ABSENT: { tone: 'info', label: 'Absent' },
  SUBMITTED: { tone: 'seal', label: 'Submitted' },
  FAILED: { tone: 'bad', label: 'Failed' },
  PENDING: { tone: 'neutral', label: 'Not matched' },
  // Validation
  VALID: { tone: 'ok', label: 'Valid' },
  WARNING: { tone: 'warn', label: 'Warning' },
  ERROR: { tone: 'bad', label: 'Error' },
  // Batch statuses
  UPLOADED: { tone: 'neutral', label: 'Uploaded' },
  VALIDATED: { tone: 'info', label: 'Validated' },
  MATCHED: { tone: 'info', label: 'Matched' },
  APPROVED: { tone: 'seal', label: 'Approved' },
  DRY_RUN_PASSED: { tone: 'seal', label: 'Dry run passed' },
  SUBMITTING: { tone: 'warn', label: 'Submitting' },
  COMPLETED: { tone: 'ok', label: 'Completed' },
  PARTIALLY_FAILED: { tone: 'warn', label: 'Partially failed' },
  REJECTED: { tone: 'bad', label: 'Rejected' },
  // Run statuses
  QUEUED: { tone: 'neutral', label: 'Queued' },
  RUNNING: { tone: 'info', label: 'Running' },
  CANCELLED: { tone: 'neutral', label: 'Cancelled' },
  PARTIAL: { tone: 'warn', label: 'Partial' },
  PAUSED: { tone: 'warn', label: 'Paused' },
  INTERRUPTED: { tone: 'bad', label: 'Interrupted' },
  // Event statuses
  SUCCESS: { tone: 'ok', label: 'Success' },
  INFO: { tone: 'info', label: 'Info' },
}

interface StatusPillProps {
  status: string
  label?: string
  className?: string
}

export function StatusPill({ status, label, className }: StatusPillProps) {
  const entry = STATUS_MAP[status] ?? { tone: 'neutral' as Tone, label: status }
  return (
    <span
      className={cn(
        'inline-flex items-center whitespace-nowrap rounded border px-2 py-0.5',
        'text-[11px] font-medium uppercase tracking-[0.06em]',
        TONES[entry.tone], className,
      )}
    >
      {label ?? entry.label}
    </span>
  )
}

export function Pill({
  tone = 'neutral', children, className,
}: { tone?: Tone; children: React.ReactNode; className?: string }) {
  return (
    <span
      className={cn(
        'inline-flex items-center rounded border px-2 py-0.5 text-[11px] font-medium',
        TONES[tone], className,
      )}
    >
      {children}
    </span>
  )
}
