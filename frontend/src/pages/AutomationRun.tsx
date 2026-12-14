import { ArrowLeft, FileCheck2, PlayCircle, RotateCcw, Square, Zap } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'

import { isRunActive } from '../api/types'
import type { AutomationEvent, RunMode } from '../api/types'
import { AppShell } from '../components/layout/AppShell'
import { WizardSteps } from '../components/layout/WizardSteps'
import { EventLog, ScreenshotViewer } from '../components/automation/EventLog'
import { ReconciliationPanel } from '../components/automation/ReconciliationPanel'
import { RunArtifacts } from '../components/automation/RunArtifacts'
import {
  DEFAULT_LAUNCH_OPTIONS, RunLaunchOptions, toStartRunInput,
} from '../components/automation/RunLaunchOptions'
import { ModeBanner, RunProgress } from '../components/automation/RunProgress'
import { RunTelemetry } from '../components/automation/RunTelemetry'
import { StepTimeline } from '../components/automation/StepTimeline'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Spinner } from '../components/ui/Feedback'
import {
  useBatch, useCancelRun, useResumeRun, useRetryFailed, useRun, useRunEvents,
  useRunMetrics, useStartRun,
} from '../hooks/queries'
import { useRunStream } from '../hooks/useRunStream'
import type { RunStreamState } from '../hooks/useRunStream'

/** A stable empty list, so memoised children do not recompute while events load. */
const EMPTY_EVENTS: AutomationEvent[] = []

const TITLES: Record<RunMode, string> = {
  dry_run: 'Dry run',
  live: 'Live submission',
  extension: 'Extension run',
}

const STREAM_LABEL: Record<RunStreamState, string> = {
  idle: 'Playwright engine',
  scheduled: 'Scheduled · checking the queue',
  paused: 'Live · paused while this tab is hidden',
  connecting: 'Connecting live stream',
  open: 'Live · streaming',
  reconnecting: 'Live · reconnecting',
  polling: 'Live · polling every second',
  ended: 'Playwright engine · stream closed',
}

/**
 * How often the run and its events are polled. While the stream is pushing
 * (or about to), polling is a slow safety net; a run scheduled for later only
 * needs the occasional check; if the stream failed it is once a second. All
 * event polls are incremental (`after` the last cached sequence).
 */
const POLL_MS: Record<RunStreamState, number> = {
  idle: 1000,
  scheduled: 15_000,
  paused: 15_000,
  connecting: 15_000,
  open: 15_000,
  reconnecting: 15_000,
  polling: 1000,
  ended: 1000,
}

export function AutomationRunPage() {
  const { batchId, runId } = useParams()
  const batchKey = Number(batchId)
  const runKey = Number(runId)
  const navigate = useNavigate()

  const [pollMs, setPollMs] = useState(1000)
  const { data: batch } = useBatch(batchKey)
  const { data: run, isLoading } = useRun(runKey, pollMs)
  const live = isRunActive(run?.status)
  const { data: events, isSuccess, isError: eventsFailed } = useRunEvents(runKey, live, pollMs)
  // Open the stream after the first event load settles, so it resumes from
  // there instead of replaying the same history.
  const stream = useRunStream(run, isSuccess || eventsFailed)
  // Final figures once the run is over; a live run shows what the stream delivers.
  const { data: metrics } = useRunMetrics(runKey, Boolean(run) && !live)
  const cancelRun = useCancelRun()
  const startRun = useStartRun(batchKey)
  const resumeRun = useResumeRun()
  const retryFailed = useRetryFailed()

  const [screenshot, setScreenshot] = useState<string | null>(null)
  const [launchOptions, setLaunchOptions] = useState(DEFAULT_LAUNCH_OPTIONS)

  useEffect(() => {
    setPollMs(POLL_MS[stream])
  }, [stream])

  if (isLoading || !run || !batch) {
    return <AppShell title="Automation run"><Spinner label="Loading run" /></AppShell>
  }

  const dryRunFinishedClean = run.mode === 'dry_run'
    && run.status === 'COMPLETED'
    && run.failure_count === 0

  return (
    <AppShell
      title={TITLES[run.mode] ?? 'Automation run'}
      subtitle={`Batch #${batch.id} · ${batch.course_code} ${batch.exam_type} · run #${run.id}`}
    >
      <WizardSteps current="run" batchId={batch.id} />

      <div className="mb-5">
        <ModeBanner mode={run.mode} />
      </div>

      <div className="grid gap-5 lg:grid-cols-[1.5fr_1fr]">
        <div className="space-y-5">
          <Card>
            <CardHeader
              title="Progress"
              eyebrow={run.channel === 'extension' && stream === 'idle'
                ? 'Chrome extension'
                : STREAM_LABEL[stream]}
              actions={
                live ? (
                  <Button
                    size="sm"
                    variant="danger"
                    icon={<Square className="h-3.5 w-3.5" />}
                    loading={cancelRun.isPending}
                    onClick={() => cancelRun.mutate(run.id)}
                  >
                    Cancel run
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={<ArrowLeft className="h-3.5 w-3.5" />}
                    onClick={() => navigate(`/batch/${batch.id}/verify`)}
                  >
                    Back to verification
                  </Button>
                )
              }
            />
            <CardBody className="space-y-3">
              <RunProgress run={run} />
              <RunTelemetry run={run} metrics={metrics} />
              {run.resumed_from_run_id ? (
                <p className="rounded border border-line bg-paper px-3 py-2 text-[12px] text-ink-500">
                  Resumed from run #{run.resumed_from_run_id}.
                  {run.already_done_count > 0
                    ? ` ${run.already_done_count} record(s) were already correct on the `
                      + 'portal and were left untouched.'
                    : ''}
                </p>
              ) : null}
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Step timeline"
              eyebrow="Where the time went"
              description="Every timed action on one scale. Run-level summaries are left out; a re-login timed inside a page save is shown nested and counted once. Healed locators are marked; failed and warning steps carry an icon."
            />
            <CardBody>
              <StepTimeline
                events={events ?? EMPTY_EVENTS}
                timeline={metrics?.timeline}
                runDurationMs={live ? 0 : (run.duration_ms || metrics?.duration_ms || 0)}
              />
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Event log"
              eyebrow={`${events?.length ?? 0} events`}
              description="Every action the browser took, in order, with the screenshot captured at that moment. Retries are folded under the record they belong to."
            />
            <CardBody>
              <EventLog
                runId={run.id}
                events={events ?? EMPTY_EVENTS}
                live={Boolean(live)}
                onSelectScreenshot={setScreenshot}
              />
            </CardBody>
          </Card>
        </div>

        <div className="space-y-5">
          <Card>
            <CardHeader title="Portal screenshot" eyebrow="Evidence" />
            <CardBody>
              <ScreenshotViewer
                runId={run.id}
                filename={screenshot}
                onClose={() => setScreenshot(null)}
              />
            </CardBody>
          </Card>

          {run.can_resume || run.can_retry ? (
            <Card className="border-warn/30">
              <CardHeader
                title="Recovery"
                eyebrow="Checkpoint"
                description={
                  run.can_resume
                    ? `This run stopped after record ${run.checkpoint_index} of `
                      + `${run.total_rows}. Resuming continues from record `
                      + `${run.checkpoint_index + 1} — it does not start the batch again.`
                    : `${run.failure_count} record(s) failed. Retrying covers only `
                      + 'those records; everything already entered is left alone.'
                }
              />
              <CardBody className="space-y-3">
                {run.can_resume ? (
                  <Button
                    variant="primary"
                    className="w-full"
                    icon={<PlayCircle className="h-4 w-4" />}
                    loading={resumeRun.isPending}
                    onClick={() =>
                      resumeRun.mutate(run.id, {
                        onSuccess: (next) =>
                          navigate(`/batch/${batch.id}/run/${next.id}`),
                      })}
                  >
                    Resume from record {run.checkpoint_index + 1}
                  </Button>
                ) : null}
                {run.can_retry ? (
                  <Button
                    variant="secondary"
                    className="w-full"
                    icon={<RotateCcw className="h-4 w-4" />}
                    loading={retryFailed.isPending}
                    onClick={() =>
                      retryFailed.mutate(run.id, {
                        onSuccess: (next) =>
                          navigate(`/batch/${batch.id}/run/${next.id}`),
                      })}
                  >
                    Retry {run.failure_count} failed record(s)
                  </Button>
                ) : null}
                <p className="text-[12px] leading-relaxed text-ink-500">
                  Records already correct on the portal are verified and skipped rather
                  than typed again, so a resume is safe to run more than once.
                </p>
              </CardBody>
            </Card>
          ) : null}

          {dryRunFinishedClean ? (
            <Card className="border-seal/30">
              <CardHeader
                title="Live run unlocked"
                eyebrow="Next step"
                description="The dry run reached the confirmation page with no failures. The same sequence will now be repeated and submitted."
              />
              <CardBody className="space-y-3">
                <RunLaunchOptions value={launchOptions} onChange={setLaunchOptions} />
                <Button
                  variant="primary"
                  className="w-full"
                  icon={<Zap className="h-4 w-4" />}
                  loading={startRun.isPending}
                  onClick={() =>
                    startRun.mutate(toStartRunInput('live', launchOptions), {
                      onSuccess: (next) => navigate(`/batch/${batch.id}/run/${next.id}`),
                    })}
                >
                  Run live submission
                </Button>
              </CardBody>
            </Card>
          ) : null}

          {run.channel !== 'extension' && run.mode !== 'extension' ? (
            <Card>
              <CardHeader title="Trace and video" eyebrow="Replay" />
              <CardBody>
                <RunArtifacts run={run} />
              </CardBody>
            </Card>
          ) : null}

          {run.mode === 'live' ? (
            <Card>
              <CardHeader
                title="Reconciliation"
                eyebrow="Portal read-back"
                description="What the portal actually stored, compared with the approved sheet."
              />
              <CardBody>
                <ReconciliationPanel run={run} />
              </CardBody>
            </Card>
          ) : null}

          {run.mode === 'live' && !live ? (
            <Card>
              <CardHeader title="Completion" eyebrow="Report" />
              <CardBody>
                <Button
                  variant="secondary"
                  className="w-full"
                  icon={<FileCheck2 className="h-4 w-4" />}
                  onClick={() => navigate(`/batch/${batch.id}/report`)}
                >
                  Open processing report
                </Button>
              </CardBody>
            </Card>
          ) : null}
        </div>
      </div>
    </AppShell>
  )
}
