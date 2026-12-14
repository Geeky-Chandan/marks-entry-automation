import { Card, CardBody, CardHeader } from '../ui/Card'
import { Input, Label, Toggle } from '../ui/Field'

interface NumberSetting {
  key: string
  label: string
  hint: string
  min: number
  max: number
  help: string
}

/** Ranges mirror NUMERIC_KEYS in backend/app/services/settings_store.py. */
const NUMBERS: NumberSetting[] = [
  {
    key: 'automation_max_workers', label: 'Concurrent runs', hint: '1–8', min: 1, max: 8,
    help: 'Size of the worker pool. Each worker drives its own Chromium.',
  },
  {
    key: 'automation_retry_attempts', label: 'Attempts per action', hint: '1–10', min: 1, max: 10,
    help: 'Includes the first try. Transient portal errors are retried up to this many times.',
  },
  {
    key: 'automation_backoff_ms', label: 'Backoff base', hint: 'ms', min: 0, max: 30000,
    help: 'Wait before retry n is roughly base × 2ⁿ, with random jitter.',
  },
  {
    key: 'automation_circuit_breaker', label: 'Circuit breaker', hint: 'failures', min: 1, max: 1000,
    help: 'Consecutive record failures that stop the run instead of failing every record.',
  },
  {
    key: 'automation_action_timeout_ms', label: 'Action timeout', hint: 'ms', min: 1000, max: 120000,
    help: 'How long one click, fill or navigation may take before it counts as failed.',
  },
  {
    key: 'automation_type_delay_ms', label: 'Typing delay', hint: 'ms per key', min: 0, max: 500,
    help: '0 fills instantly; a few ms types like a person for portals that watch keystrokes.',
  },
  {
    key: 'automation_artifact_keep_runs', label: 'Keep recordings for', hint: 'newest runs', min: 1, max: 10000,
    help: 'trace.zip and video.webm of older runs are deleted after each run. Screenshots and run history are kept.',
  },
]

const TOGGLES = [
  {
    key: 'automation_trace',
    label: 'Record a Playwright trace',
    description: 'Saves trace.zip per run: every action with DOM snapshots and network, for replay.',
  },
  {
    key: 'automation_video',
    label: 'Record video',
    description: 'Saves a .webm of the browser per run. Larger files; off by default.',
  },
  {
    key: 'automation_reconcile',
    label: 'Read back after a live submit',
    description: 'Opens the portal records page and compares every stored mark with the approved sheet.',
  },
  {
    key: 'automation_ai_heal',
    label: 'Ask the AI when every locator fails',
    description: 'Requests a locator for the element from the AI; suggestions are stored on the profile and listed under Portal profiles. Needs AI assistance to be configured.',
  },
]

interface AutomationEngineCardProps {
  values: Record<string, string>
  set: (key: string, value: string) => void
}

/** Engine tuning. Saved with the rest of the settings page (admin only, dirty fields only). */
export function AutomationEngineCard({ values, set }: AutomationEngineCardProps) {
  const bool = (key: string) => String(values[key]).toLowerCase() === 'true'

  return (
    <Card>
      <CardHeader
        title="Automation engine"
        eyebrow="Workers, retries, recording"
        description="Applies to runs started after saving. Every change is written to the audit log."
      />
      <CardBody className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          {NUMBERS.map((setting) => (
            <div key={setting.key}>
              <Label htmlFor={setting.key} hint={setting.hint}>{setting.label}</Label>
              <Input
                id={setting.key}
                type="number"
                min={setting.min}
                max={setting.max}
                className="font-mono"
                value={values[setting.key] ?? ''}
                onChange={(event) => set(setting.key, event.target.value)}
              />
              <p className="mt-1.5 text-[12px] leading-relaxed text-ink-500">{setting.help}</p>
            </div>
          ))}
        </div>
        <div className="space-y-2">
          {TOGGLES.map((toggle) => (
            <Toggle
              key={toggle.key}
              checked={bool(toggle.key)}
              onChange={(next) => set(toggle.key, next ? 'true' : 'false')}
              label={toggle.label}
              description={toggle.description}
            />
          ))}
        </div>
      </CardBody>
    </Card>
  )
}
