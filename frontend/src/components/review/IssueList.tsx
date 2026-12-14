import { AlertTriangle, XCircle } from 'lucide-react'

import type { Issue } from '../../api/types'
import { cn } from '../../lib/cn'
import { issueCodeLabel } from '../../lib/rows'

export function IssueList({ issues, compact = false }: { issues: Issue[]; compact?: boolean }) {
  if (issues.length === 0) {
    return <p className="text-[13px] text-ink-300">No issues found on this record.</p>
  }
  return (
    <ul className={cn('space-y-1.5', compact && 'space-y-1')}>
      {issues.map((issue, index) => (
        <li
          key={`${issue.code}-${index}`}
          className={cn(
            'flex gap-2 rounded border px-2.5 py-1.5 text-[12px] leading-relaxed',
            issue.severity === 'error'
              ? 'border-bad/25 bg-bad-bg text-bad'
              : 'border-warn/25 bg-warn-bg text-warn',
          )}
        >
          <span className="mt-0.5 shrink-0">
            {issue.severity === 'error'
              ? <XCircle className="h-3.5 w-3.5" />
              : <AlertTriangle className="h-3.5 w-3.5" />}
          </span>
          <span className="min-w-0">
            <span className="font-mono text-[10px] uppercase tracking-wider opacity-70">
              {issueCodeLabel(issue.code)}
            </span>
            <span className="mt-0.5 block text-ink">{issue.message}</span>
          </span>
        </li>
      ))}
    </ul>
  )
}

export function IssueSummary({ issues }: { issues: Issue[] }) {
  if (issues.length === 0) {
    return <span className="text-[13px] text-ink-300">—</span>
  }
  const errors = issues.filter((issue) => issue.severity === 'error').length
  const warnings = issues.length - errors
  return (
    <span className="text-[12px] text-ink-500">
      {errors > 0 ? <span className="font-medium text-bad">{errors} error{errors > 1 ? 's' : ''}</span> : null}
      {errors > 0 && warnings > 0 ? ', ' : null}
      {warnings > 0 ? <span className="text-warn">{warnings} warning{warnings > 1 ? 's' : ''}</span> : null}
    </span>
  )
}
