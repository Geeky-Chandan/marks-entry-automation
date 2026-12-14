import { AlertTriangle, CheckCircle2, Chrome, PauseCircle, ShieldCheck, Zap } from 'lucide-react'

import { isRunActive } from '../../api/types'
import type { AutomationRun, RunMode } from '../../api/types'
import { cn } from '../../lib/cn'
import { formatDateTime } from '../../lib/format'
import { ProgressBar, StatTile } from '../ui/Feedback'
import { StatusPill } from '../ui/StatusPill'

export function ModeBanner({ mode }: { mode: RunMode }) {
  if (mode === 'extension') {
    return (
      <div className="flex items-start gap-3 rounded-lg border-2 border-info bg-info-bg px-5 py-4">
        <Chrome className="mt-0.5 h-6 w-6 shrink-0 text-info" aria-hidden />
        <div>
          <p className="text-[15px] font-semibold uppercase tracking-[0.1em] text-info">
            Chrome extension run — filling only
          </p>
          <p className="mt-1 text-[13px] leading-relaxed text-ink">
            The extension typed these marks into the portal tab the faculty member had
            open. It never clicks Final Submit; the person does that themselves and
            records the acknowledgement reference here.
          </p>
        </div>
      </div>
    )
  }

  const dry = mode === 'dry_run'
  return (
    <div
      className={cn(
        'flex items-start gap-3 rounded-lg border-2 px-5 py-4',
        dry ? 'border-brass bg-brass-light' : 'border-seal bg-seal-light',
      )}
    >
      <span className={cn('mt-0.5 shrink-0', dry ? 'text-brass' : 'text-seal')}>
        {dry ? <ShieldCheck className="h-6 w-6" /> : <Zap className="h-6 w-6" />}
      </span>
      <div>
        <p
          className={cn(
            'text-[15px] font-semibold uppercase tracking-[0.1em]',
            dry ? 'text-brass' : 'text-seal',
          )}
        >
          {dry ? 'Dry run — nothing will be submitted' : 'Live run — writing to the portal'}
        </p>
        <p className="mt-1 text-[13px] leading-relaxed text-ink">
          {dry
            ? 'The browser signs in, types every mark and reaches the portal confirmation page, then deliberately stops without clicking Final Submit.'
            : 'The browser signs in, types every mark, confirms the sheet and clicks Final Submit. The portal returns an acknowledgement reference.'}
        </p>
      </div>
    </div>
  )
}

export function RunProgress({ run }: { run: AutomationRun }) {
  const live = isRunActive(run.status)
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <StatusPill status={run.status} />
          <span className="text-[13px] text-ink-500">
            Run #{run.id} started {formatDateTime(run.started_at)} by {run.triggered_by_name}
          </span>
        </div>
        <span className="font-mono text-[13px] font-medium tabular-nums text-ink">
          {run.processed_rows} / {run.total_rows} records
        </span>
      </div>

      <ProgressBar
        value={run.processed_rows}
        total={run.total_rows}
        tone={run.mode === 'dry_run' ? 'brass' : 'seal'}
        animated={live}
      />

      <div className="grid gap-3 sm:grid-cols-4">
        <StatTile label="Entered" value={run.success_count} tone="ok" />
        <StatTile label="Failed" value={run.failure_count} tone={run.failure_count ? 'bad' : 'neutral'} />
        <StatTile label="Skipped" value={run.skipped_count} tone={run.skipped_count ? 'warn' : 'neutral'} />
        <StatTile
          label="Portal reference"
          value={run.portal_reference || '—'}
          tone={run.portal_reference ? 'info' : 'neutral'}
        />
      </div>

      {run.status === 'PAUSED' ? (
        <div className="flex gap-3 rounded-md border border-warn/30 bg-warn-bg px-4 py-3 text-[13px] text-warn">
          <PauseCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <div>
            <p className="font-semibold">Paused, waiting for a person</p>
            <p className="mt-0.5 leading-relaxed text-ink">
              {run.error_message || 'The portal session expired in the browser tab.'} Sign in to
              the portal again; the run continues from the same record when it is resumed.
            </p>
          </div>
        </div>
      ) : null}

      {run.error_message && run.status !== 'PAUSED' ? (
        <div className="flex gap-3 rounded-md border border-bad/30 bg-bad-bg px-4 py-3 text-[13px] text-bad">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <div>
            <p className="font-semibold">The run stopped early</p>
            <p className="mt-0.5 leading-relaxed text-ink">{run.error_message}</p>
          </div>
        </div>
      ) : null}

      {!live && run.status === 'COMPLETED' && run.mode === 'dry_run' ? (
        <div className="flex gap-3 rounded-md border border-ok/30 bg-ok-bg px-4 py-3 text-[13px] text-ok">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <p className="leading-relaxed text-ink">
            Dry run passed with no failures. The live run is now unlocked.
          </p>
        </div>
      ) : null}
    </div>
  )
}
