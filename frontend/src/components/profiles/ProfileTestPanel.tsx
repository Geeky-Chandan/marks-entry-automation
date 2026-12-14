import { CheckCircle2, XCircle } from 'lucide-react'

import type { ProfileTestElement, ProfileTestResult } from '../../api/types'
import { formatDuration } from '../../lib/format'
import { Banner } from '../ui/Feedback'

function outcome(element: ProfileTestElement): { label: string; tone: string } {
  if (element.ok === null) return { label: 'not checked', tone: 'text-ink-500' }
  if (!element.ok) return { label: 'not found', tone: 'text-bad' }
  return (element.index ?? 0) > 0
    ? { label: 'healed', tone: 'text-info' }
    : { label: 'found', tone: 'text-ok' }
}

/**
 * Result of `POST /portal/profiles/{id}/test`: the sign-in and navigation
 * steps, then for every element which candidate resolved on the live page.
 */
export function ProfileTestPanel({ result }: { result: ProfileTestResult }) {
  const elements = Object.entries(result.elements ?? {})
  const checked = elements.filter(([, element]) => element.ok !== null).length
  const resolved = elements.filter(([, element]) => element.ok === true).length
  const healed = elements.filter(([, element]) => element.ok && (element.index ?? 0) > 0).length
  const took = result.duration_ms ? ` in ${formatDuration(result.duration_ms)}` : ''

  return (
    <div className="space-y-3">
      <Banner tone={result.ok ? 'ok' : 'bad'}>
        {result.ok
          ? `Test passed${took}: ${resolved} of ${checked} checked elements found`
            + (healed ? `, ${healed} only through a fallback candidate.` : '.')
          : `The profile does not fully work on this portal: ${resolved} of ${checked} checked elements found${took}.`}
      </Banner>

      <ul className="space-y-1 text-[12px]">
        {result.steps.map((step) => (
          <li key={step.name} className="flex gap-2">
            {step.ok
              ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ok" aria-label="passed" />
              : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-bad" aria-label="failed" />}
            <span><span className="font-medium">{step.name}:</span> {step.detail}</span>
          </li>
        ))}
      </ul>

      {elements.length > 0 ? (
        <div className="overflow-x-auto rounded-md border border-line">
          <table className="w-full text-[12px]">
            <thead>
              <tr className="border-b border-line bg-paper text-left font-mono text-[10px] uppercase tracking-wider text-ink-300">
                <th className="px-3 py-2">Element</th>
                <th className="px-3 py-2">Result</th>
                <th className="px-3 py-2">Matched candidate</th>
                <th className="px-3 py-2 text-right">#</th>
              </tr>
            </thead>
            <tbody>
              {elements.map(([key, element]) => (
                <tr key={key} className="border-b border-line align-top last:border-0">
                  <td className="px-3 py-1.5 font-mono text-ink">{key}</td>
                  <td className="px-3 py-1.5">
                    <span className={outcome(element).tone}>{outcome(element).label}</span>
                    {element.note ? <p className="text-[11px] text-ink-500">{element.note}</p> : null}
                  </td>
                  <td className="break-all px-3 py-1.5 font-mono text-ink">{element.candidate ?? '—'}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-ink-500">
                    {element.index !== null && element.index !== undefined ? element.index + 1 : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  )
}
