import { cn } from '../../lib/cn'

export function ConfidenceBar({ score, label }: { score: number; label?: string }) {
  const tone = score >= 92 ? 'bg-ok' : score >= 72 ? 'bg-warn' : 'bg-bad'
  return (
    <div className="min-w-[110px]">
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-[11px] text-ink-500">{label ?? 'Confidence'}</span>
        <span className="font-mono text-[12px] font-medium tabular-nums text-ink">
          {score.toFixed(0)}%
        </span>
      </div>
      <div className="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-line">
        <div className={cn('h-full rounded-full', tone)} style={{ width: `${Math.min(100, score)}%` }} />
      </div>
    </div>
  )
}
