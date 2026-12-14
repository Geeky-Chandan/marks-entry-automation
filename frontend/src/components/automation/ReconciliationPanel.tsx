import { RefreshCw } from 'lucide-react'

import type { AutomationRun } from '../../api/types'
import { isRunActive } from '../../api/types'
import { useReconcileRun } from '../../hooks/queries'
import { formatDateTime } from '../../lib/format'
import { Button } from '../ui/Button'
import { Banner, StatTile } from '../ui/Feedback'

/**
 * Post-submit read-back: the engine re-opens the portal's records page and
 * compares every mark it entered with what the portal actually stored.
 */
export function ReconciliationPanel({ run }: { run: AutomationRun }) {
  const reconcile = useReconcileRun()
  const result = run.reconciliation
  const canRecheck = run.mode === 'live' && !isRunActive(run.status)
  const missing = result?.missing ?? []
  const mismatched = result?.mismatched ?? []

  return (
    <div className="space-y-3">
      {result ? (
        <>
          <div className="grid grid-cols-2 gap-2">
            <StatTile label="Checked" value={result.checked} />
            <StatTile label="Matched" value={result.matched} tone={result.matched ? 'ok' : 'neutral'} />
            <StatTile label="Mismatched" value={mismatched.length} tone={mismatched.length ? 'bad' : 'neutral'} />
            <StatTile label="Missing" value={missing.length} tone={missing.length ? 'warn' : 'neutral'} />
          </div>
          {mismatched.length === 0 && missing.length === 0 ? (
            <Banner tone="ok">
              Every checked record on the portal matches the approved mark sheet.
            </Banner>
          ) : null}
          {mismatched.length + missing.length > 0 ? (
            <div className="max-h-64 overflow-auto rounded-md border border-line">
              <table className="w-full text-[12px]">
                <thead>
                  <tr className="border-b border-line bg-paper text-left font-mono text-[10px] uppercase tracking-wider text-ink-300">
                    <th className="px-3 py-2">Enrollment</th>
                    <th className="px-3 py-2">Problem</th>
                    <th className="px-3 py-2 text-right">Expected</th>
                    <th className="px-3 py-2 text-right">On portal</th>
                  </tr>
                </thead>
                <tbody>
                  {mismatched.map((row) => (
                    <tr key={`m-${row.enrollment}`} className="border-b border-line last:border-0">
                      <td className="px-3 py-1.5 font-mono text-ink">{row.enrollment}</td>
                      <td className="px-3 py-1.5 text-bad">Different value</td>
                      <td className="px-3 py-1.5 text-right font-mono text-ink">{row.expected}</td>
                      <td className="px-3 py-1.5 text-right font-mono text-bad">{row.found || '—'}</td>
                    </tr>
                  ))}
                  {missing.map((enrollment) => (
                    <tr key={`x-${enrollment}`} className="border-b border-line last:border-0">
                      <td className="px-3 py-1.5 font-mono text-ink">{enrollment}</td>
                      <td className="px-3 py-1.5 text-warn">Not on the records page</td>
                      <td className="px-3 py-1.5 text-right font-mono text-ink-300">—</td>
                      <td className="px-3 py-1.5 text-right font-mono text-ink-300">—</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          {result.at ? (
            <p className="font-mono text-[11px] text-ink-300">Checked {formatDateTime(result.at)}</p>
          ) : null}
        </>
      ) : (
        <p className="text-[12px] leading-relaxed text-ink-500">
          {run.mode === 'live'
            ? 'Not checked yet. After a live submission the engine can read the portal\'s records page back and compare every mark.'
            : 'Reconciliation applies to live submissions; a dry run never commits marks to the portal.'}
        </p>
      )}
      {canRecheck ? (
        <Button
          size="sm"
          variant="secondary"
          icon={<RefreshCw className="h-3.5 w-3.5" />}
          loading={reconcile.isPending}
          onClick={() => reconcile.mutate(run.id)}
        >
          Re-check portal
        </Button>
      ) : null}
    </div>
  )
}
