import type { ShownValue } from '../../lib/rows'
import { cn } from '../../lib/cn'

/**
 * A row's enrollment or name as shown in review tables: the value on the
 * sheet, a dash when the sheet has none, or the matched roster student's
 * value, tagged "roster", once the row is bound to a student.
 */
export function ShownValueText({
  value, mono = false, className,
}: { value: ShownValue; mono?: boolean; className?: string }) {
  if (value.missing) {
    return (
      <span className={cn('text-ink-300', className)} title="Not on the sheet">
        {value.text}
      </span>
    )
  }
  return (
    <span className={cn(mono && 'font-mono text-[12px]', className)}>
      {value.text}
      {value.fromRoster ? (
        <span
          className="ml-1.5 rounded border border-seal/25 bg-seal-light px-1 py-px align-middle font-sans text-[10px] font-medium text-seal"
          title="Not on the sheet: taken from the roster student this row is matched to"
        >
          roster
        </span>
      ) : null}
    </span>
  )
}
