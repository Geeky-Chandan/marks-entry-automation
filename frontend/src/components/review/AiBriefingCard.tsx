import { Sparkles } from 'lucide-react'

import type { Batch } from '../../api/types'
import { useAiBatchInsights, useAiStatus } from '../../hooks/queries'
import { formatDateTime } from '../../lib/format'
import { Button } from '../ui/Button'
import { Card, CardBody, CardHeader } from '../ui/Card'

/** Plain-language briefing for the approver, written by the AI from the
 *  batch's validation and matching results. Advisory only. */
export function AiBriefingCard({ batch }: { batch: Batch }) {
  const { data: ai } = useAiStatus()
  const generate = useAiBatchInsights(batch.id)
  if (!ai?.available) return null
  const insights = batch.ai_insights

  return (
    <Card>
      <CardHeader
        title="AI briefing"
        eyebrow="For the approver"
        actions={
          <Button
            size="sm"
            variant="secondary"
            icon={<Sparkles className="h-4 w-4" />}
            loading={generate.isPending}
            onClick={() => generate.mutate()}
          >
            {insights ? 'Refresh' : 'Generate'}
          </Button>
        }
      />
      <CardBody className="space-y-3 text-[13px] leading-relaxed">
        {insights ? (
          <>
            <p className="font-medium text-ink">{insights.headline}</p>
            <p className="text-ink-500">{insights.summary}</p>
            {insights.risks.length > 0 ? (
              <div>
                <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">Check before approving</p>
                <ul className="mt-1 list-disc space-y-0.5 pl-5 text-ink">
                  {insights.risks.map((risk) => <li key={risk}>{risk}</li>)}
                </ul>
              </div>
            ) : null}
            {insights.statistics_comment ? (
              <p className="text-ink-500"><span className="font-medium text-ink">Marks distribution: </span>{insights.statistics_comment}</p>
            ) : null}
            {insights.recommended_actions.length > 0 ? (
              <div>
                <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-300">Suggested next steps</p>
                <ol className="mt-1 list-decimal space-y-0.5 pl-5 text-ink">
                  {insights.recommended_actions.map((step) => <li key={step}>{step}</li>)}
                </ol>
              </div>
            ) : null}
            <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-ink-300">
              {insights.model} · {formatDateTime(insights.generated_at)} · advisory only
            </p>
          </>
        ) : (
          <p className="text-ink-500">
            Get a short summary of this batch: what is risky, what the marks distribution
            suggests, and what to check before you approve.
          </p>
        )}
      </CardBody>
    </Card>
  )
}
