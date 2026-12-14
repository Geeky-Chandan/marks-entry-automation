import { Download, Film, Lock, PackageOpen } from 'lucide-react'

import { isRunActive } from '../../api/types'
import type { AutomationRun } from '../../api/types'
import { useRunDownload } from '../../hooks/queries'
import { canDownloadRunArtifacts } from '../../lib/automation'
import { useAuthStore } from '../../stores/authStore'
import { Button } from '../ui/Button'

/**
 * Downloads for the run's Playwright trace and screen recording. Both are
 * protected (they show marks), so they go through the authenticated client,
 * and only admins, HODs and the person who started the run are offered them
 * (the API refuses everyone else with 403).
 */
export function RunArtifacts({ run }: { run: AutomationRun }) {
  const trace = useRunDownload('trace')
  const video = useRunDownload('video')
  const user = useAuthStore((state) => state.user)

  if (!run.trace_file && !run.video_file) {
    return (
      <p className="text-[12px] leading-relaxed text-ink-500">
        {isRunActive(run.status)
          ? 'The trace and video are saved when the run finishes.'
          : 'No trace or video was recorded for this run. Both are switched on under Settings → Automation engine.'}
      </p>
    )
  }

  if (!canDownloadRunArtifacts(run, user)) {
    const recorded = run.trace_file && run.video_file
      ? 'a trace and a video' : run.trace_file ? 'a trace' : 'a video'
    const starter = run.triggered_by_name ? ` (${run.triggered_by_name})` : ''
    return (
      <p className="flex gap-2 text-[12px] leading-relaxed text-ink-500" data-testid="artifacts-restricted">
        <Lock className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
        <span>
          {`This run has ${recorded}. A recording replays every portal page with its marks and `
            + 'names, so only an exam-cell admin, a head of department or the person who started '
            + `the run${starter} can download it.`}
        </span>
      </p>
    )
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2">
        {run.trace_file ? (
          <Button
            size="sm"
            variant="secondary"
            icon={<PackageOpen className="h-3.5 w-3.5" />}
            loading={trace.isPending}
            onClick={() => trace.mutate(run.id)}
          >
            trace.zip
          </Button>
        ) : null}
        {run.video_file ? (
          <Button
            size="sm"
            variant="secondary"
            icon={<Film className="h-3.5 w-3.5" />}
            loading={video.isPending}
            onClick={() => video.mutate(run.id)}
          >
            Video (.webm)
          </Button>
        ) : null}
      </div>
      {run.trace_file ? (
        <p className="flex gap-2 text-[12px] leading-relaxed text-ink-500">
          <Download className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          <span>
            Replay every action, DOM snapshot and network call with{' '}
            <code className="rounded bg-paper px-1 font-mono text-[11px] text-ink">
              npx playwright show-trace run-{run.id}-trace.zip
            </code>{' '}
            or drop the file on{' '}
            <a href="https://trace.playwright.dev" target="_blank" rel="noreferrer" className="text-seal underline">
              trace.playwright.dev
            </a>{' '}
            (it is opened locally in your browser, not uploaded).
          </span>
        </p>
      ) : null}
    </div>
  )
}
