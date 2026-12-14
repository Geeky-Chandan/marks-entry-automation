import { CalendarClock } from 'lucide-react'

import type { StartRunInput } from '../../api/endpoints'
import { formatDateTime, localInputToIso } from '../../lib/format'
import { Input, Label, Select } from '../ui/Field'

/** Queue options chosen before a run is started. */
export interface LaunchOptions {
  priority: number
  /** Raw `datetime-local` value; empty means "as soon as a worker is free". */
  scheduleAt: string
}

export const DEFAULT_LAUNCH_OPTIONS: LaunchOptions = { priority: 0, scheduleAt: '' }

const PRIORITIES = [
  { value: 0, label: 'Normal' },
  { value: 5, label: 'High' },
  { value: 10, label: 'Urgent' },
]

export function toStartRunInput(
  mode: StartRunInput['mode'], options: LaunchOptions,
): StartRunInput {
  return {
    mode,
    priority: options.priority,
    scheduledFor: localInputToIso(options.scheduleAt),
  }
}

/** Current local time in the format a `datetime-local` input expects. */
function nowLocalInput(): string {
  const now = new Date()
  now.setSeconds(0, 0)
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

/**
 * Priority and an optional start time for the job queue. Higher priority
 * runs are claimed first when every worker is busy; a scheduled run stays
 * queued until its time.
 */
export function RunLaunchOptions({
  value, onChange, idPrefix = 'launch',
}: { value: LaunchOptions; onChange: (next: LaunchOptions) => void; idPrefix?: string }) {
  const scheduledIso = localInputToIso(value.scheduleAt)
  const inPast = scheduledIso ? new Date(scheduledIso).getTime() <= Date.now() : false

  return (
    <details className="rounded-md border border-line bg-paper px-3 py-2">
      <summary className="flex cursor-pointer items-center gap-2 text-[13px] font-medium text-ink">
        <CalendarClock className="h-4 w-4 text-ink-500" aria-hidden />
        Queue options
        <span className="ml-auto font-mono text-[11px] font-normal text-ink-500">
          {PRIORITIES.find((option) => option.value === value.priority)?.label ?? value.priority}
          {scheduledIso ? ` · ${formatDateTime(scheduledIso)}` : ' · now'}
        </span>
      </summary>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        <div>
          <Label htmlFor={`${idPrefix}-priority`}>Priority</Label>
          <Select
            id={`${idPrefix}-priority`}
            value={value.priority}
            onChange={(event) => onChange({ ...value, priority: Number(event.target.value) })}
          >
            {PRIORITIES.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label} ({option.value})
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor={`${idPrefix}-schedule`} hint="optional">Start at</Label>
          <Input
            id={`${idPrefix}-schedule`}
            type="datetime-local"
            min={nowLocalInput()}
            value={value.scheduleAt}
            onChange={(event) => onChange({ ...value, scheduleAt: event.target.value })}
          />
        </div>
      </div>
      <p className="mt-2 text-[12px] leading-relaxed text-ink-500">
        {inPast
          ? 'That time has already passed, so the run starts as soon as a worker is free.'
          : 'When every worker is busy, higher priority runs are picked first. A scheduled run waits in the queue until its start time.'}
      </p>
    </details>
  )
}
