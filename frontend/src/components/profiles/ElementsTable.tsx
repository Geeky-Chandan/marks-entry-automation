import { ArrowUpToLine, CheckCircle2, Sparkles } from 'lucide-react'

import type { PortalProfile, ProfileTestResult } from '../../api/types'
import { cn } from '../../lib/cn'
import { formatDateTime } from '../../lib/format'
import {
  ELEMENT_HELP, REQUIRED_ELEMENTS, candidateHits, candidateKind, elementKeys, isTestedCandidate,
  unlistedCandidates,
} from '../../lib/profiles'
import type { UnlistedCandidate } from '../../lib/profiles'

const KIND_STYLE: Record<string, string> = {
  css: 'border-line bg-paper text-ink-500',
  xpath: 'border-info/25 bg-info-bg text-info',
  text: 'border-seal/25 bg-seal-light text-seal',
  label: 'border-seal/25 bg-seal-light text-seal',
  placeholder: 'border-seal/25 bg-seal-light text-seal',
}

function KindChip({ candidate }: { candidate: string }) {
  const kind = candidateKind(candidate)
  return (
    <span className={cn('shrink-0 rounded border px-1.5 py-px font-mono text-[10px] uppercase', KIND_STYLE[kind])}>
      {kind}
    </span>
  )
}

/**
 * Each element with its ordered locator candidates and the heals recorded
 * for it. Hits count heals: times a fallback candidate (or an AI suggestion)
 * had to be used, at most once per element per page load. A first candidate
 * that resolves normally is not counted, so its column stays empty unless
 * the list was reordered after heals.
 *
 * Candidates the engine used that the spec does not list (an AI suggestion,
 * or one removed since) are shown under their element, with a button that
 * puts them first in the editor below. `test` must belong to the profile's
 * current version (the caller drops a stale result); the candidate it
 * resolved is ticked.
 */
export function ElementsTable({
  profile, test, onPromote,
}: {
  profile: PortalProfile
  test: ProfileTestResult | null
  /** Put a candidate first in the element's list (opens it in the spec editor). Omit for read-only. */
  onPromote?: (element: string, candidate: string) => void
}) {
  const elements = profile.spec.elements ?? {}
  const keys = elementKeys(profile)
  const unlisted = unlistedCandidates(profile)

  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full min-w-[40rem] text-[12px]">
        <thead>
          <tr className="border-b border-line bg-paper text-left font-mono text-[10px] uppercase tracking-wider text-ink-300">
            <th className="w-56 px-3 py-2">Element</th>
            <th className="px-3 py-2">Candidates, in order</th>
            <th className="w-20 px-3 py-2 text-right" title="Times this candidate was used as a heal">Heals</th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => {
            const candidates = elements[key] ?? []
            const hits = candidateHits(profile.heal_stats ?? {}, key)
            const extra = unlisted[key] ?? []
            const required = (REQUIRED_ELEMENTS as readonly string[]).includes(key)
            const tested = test?.elements?.[key]
            const testedElsewhere = Boolean(tested?.ok && tested.candidate
              && !candidates.includes(tested.candidate))
            return (
              <tr key={key} className="border-b border-line align-top last:border-0">
                <td className="px-3 py-2">
                  <p className="font-mono font-medium text-ink">{key}</p>
                  <p className="mt-0.5 text-[11px] text-ink-500">
                    {ELEMENT_HELP[key] ?? 'Custom key (kept, ignored by the engine)'}
                  </p>
                  {required ? (
                    <span className="mt-1 inline-block font-mono text-[10px] uppercase tracking-wider text-ink-300">
                      required
                    </span>
                  ) : null}
                  {tested ? (
                    <p
                      className={cn(
                        'mt-1 text-[11px] font-medium',
                        tested.ok === null ? 'text-ink-500' : tested.ok ? 'text-ok' : 'text-bad',
                      )}
                    >
                      Test: {tested.ok === null ? 'not checked' : tested.ok ? 'resolved' : 'not found'}
                      {tested.note ? <span className="font-normal text-ink-500"> · {tested.note}</span> : null}
                    </p>
                  ) : null}
                </td>
                <td className="px-3 py-2" colSpan={2}>
                  {candidates.length === 0 ? (
                    <p className="py-0.5 text-[12px] text-warn">
                      Not in this profile; the builtin candidates are used.
                    </p>
                  ) : (
                    <ol className="space-y-1">
                      {candidates.map((candidate, index) => {
                        const count = hits[candidate] ?? 0
                        const matched = isTestedCandidate(tested, candidate, index, candidates)
                        return (
                          <li key={`${index}-${candidate}`} className="flex items-start gap-2">
                            <span className="w-5 shrink-0 pt-0.5 text-right font-mono text-[11px] text-ink-300">
                              {index + 1}
                            </span>
                            <KindChip candidate={candidate} />
                            <code className="min-w-0 flex-1 break-all font-mono text-[12px] text-ink">
                              {candidate}
                            </code>
                            {matched ? (
                              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ok" aria-label="matched in the last test" />
                            ) : null}
                            <span
                              className={cn(
                                'w-14 shrink-0 text-right font-mono tabular-nums',
                                count ? 'font-medium text-info' : 'text-ink-500',
                              )}
                              title={count ? `${count} heal(s) used this candidate` : undefined}
                            >
                              {count || '—'}
                            </span>
                          </li>
                        )
                      })}
                    </ol>
                  )}
                  {testedElsewhere && tested?.candidate ? (
                    <p className="mt-1.5 flex items-start gap-1.5 text-[11px] text-ink-500">
                      <CheckCircle2 className="mt-0.5 h-3 w-3 shrink-0 text-ok" aria-hidden />
                      <span>
                        The test resolved <code className="break-all font-mono text-ink">{tested.candidate}</code>,
                        which is not in this list (a legacy portal_selectors override or a builtin default).
                      </span>
                    </p>
                  ) : null}
                  {extra.length > 0 ? (
                    <UnlistedList element={key} items={extra} onPromote={onPromote} />
                  ) : null}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function UnlistedList({
  element, items, onPromote,
}: {
  element: string
  items: UnlistedCandidate[]
  onPromote?: (element: string, candidate: string) => void
}) {
  return (
    <div className="mt-2 rounded border border-info/25 bg-info-bg/50 px-2 py-1.5">
      <p className="flex items-center gap-1.5 text-[11px] font-semibold text-info">
        <Sparkles className="h-3 w-3" aria-hidden />
        Used by runs but not in this list
      </p>
      <ul className="mt-1 space-y-1">
        {items.map((item) => (
          <li key={item.candidate} className="flex items-start gap-2">
            <KindChip candidate={item.candidate} />
            <div className="min-w-0 flex-1">
              <code className="break-all font-mono text-[12px] text-ink">{item.candidate}</code>
              <p className="text-[11px] text-ink-500">
                {item.ai ? 'Suggested by AI after every listed candidate failed' : 'AI-suggested, or removed from the list since'}
                {item.at ? ` · ${formatDateTime(item.at)}` : ''}
                {item.runId ? ` · run #${item.runId}` : ''}
              </p>
            </div>
            {onPromote ? (
              <button
                type="button"
                onClick={() => onPromote(element, item.candidate)}
                className="flex shrink-0 items-center gap-1 rounded border border-line bg-white px-1.5 py-0.5 text-[11px] text-ink-500 hover:bg-paper"
                title="Put this candidate first in the spec editor below; nothing changes until you save"
              >
                <ArrowUpToLine className="h-3 w-3" aria-hidden />
                Use first
              </button>
            ) : null}
            <span
              className={cn('w-14 shrink-0 text-right font-mono tabular-nums', item.hits ? 'font-medium text-info' : 'text-ink-500')}
              title={item.hits ? `${item.hits} heal(s) used this candidate` : undefined}
            >
              {item.hits || '—'}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}
