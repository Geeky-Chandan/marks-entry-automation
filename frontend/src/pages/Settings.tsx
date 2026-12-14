import { RotateCcw, Save } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'

import { AppShell } from '../components/layout/AppShell'
import { Button } from '../components/ui/Button'
import { Card, CardBody, CardHeader } from '../components/ui/Card'
import { Banner, Spinner } from '../components/ui/Feedback'
import { Input, Label, Toggle } from '../components/ui/Field'
import { AiCard } from '../components/settings/AiCard'
import { AutomationEngineCard } from '../components/settings/AutomationEngineCard'
import { PortalCard } from '../components/settings/PortalCard'
import { useSaveSettings, useSettings } from '../hooks/queries'
import { useAuthStore } from '../stores/authStore'

// Only rule and threshold defaults. Portal connection, AI and institution
// values are deployment-specific, so "Reset to defaults" never touches them.
const DEFAULTS: Record<string, string> = {
  enrollment_pattern: '^[A-Z0-9]{6,20}$',
  min_name_length: '3',
  absent_tokens: 'AB, A, ABS, ABSENT, -, --, NA, N/A, NIL',
  allow_absent: 'true',
  allow_half_marks: 'true',
  allow_other_decimals: 'false',
  enable_anomaly_detection: 'true',
  outlier_zscore: '2.6',
  uniform_share_percent: '85',
  full_marks_share_percent: '40',
  anomaly_min_sample: '5',
  auto_accept_threshold: '92',
  review_threshold: '72',
  name_mismatch_threshold: '62',
  require_dry_run: 'true',
  max_rows_per_batch: '500',
}

export function SettingsPage() {
  const { data, isLoading } = useSettings()
  const save = useSaveSettings()
  const [values, setValues] = useState<Record<string, string>>({})
  const isAdmin = useAuthStore((state) => state.user?.role) === 'admin'
  const dirty = useMemo(
    () => Object.entries(values).some(([key, value]) => data?.values?.[key] !== value),
    [values, data],
  )

  useEffect(() => {
    if (data?.values) setValues(data.values)
  }, [data])

  if (isLoading || !data) {
    return <AppShell title="Settings"><Spinner label="Loading settings" /></AppShell>
  }

  const set = (key: string, value: string) =>
    setValues((current) => ({ ...current, [key]: value }))
  const bool = (key: string) => String(values[key]).toLowerCase() === 'true'
  const num = (key: string) => Number(values[key] ?? DEFAULTS[key])

  return (
    <AppShell title="Settings" subtitle="Thresholds, safety rules, portal connection, automation engine and AI">
      {!isAdmin ? (
        <Banner tone="info" className="mb-5" title="Read only">
          Only the exam cell administrator can change these settings. You can see the rules
          that are being applied to your uploads.
        </Banner>
      ) : null}
      <fieldset disabled={!isAdmin} className="min-w-0">
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="space-y-5">
          <Card>
            <CardHeader
              title="Matching thresholds"
              eyebrow="Confidence"
              description="Every change is written to the audit log."
            />
            <CardBody className="space-y-4">
              <div>
                <Label htmlFor="auto" hint="0–100">Accept automatically at or above</Label>
                <Input
                  id="auto"
                  type="number"
                  min={0}
                  max={100}
                  className="font-mono"
                  value={values.auto_accept_threshold ?? ''}
                  onChange={(event) => set('auto_accept_threshold', event.target.value)}
                />
                <p className="mt-1.5 text-[12px] text-ink-500">
                  Records scoring {num('auto_accept_threshold')}% or higher are bound to a student
                  without asking you.
                </p>
              </div>
              <div>
                <Label htmlFor="review" hint="0–100">Send for review at or above</Label>
                <Input
                  id="review"
                  type="number"
                  min={0}
                  max={100}
                  className="font-mono"
                  value={values.review_threshold ?? ''}
                  onChange={(event) => set('review_threshold', event.target.value)}
                />
                <p className="mt-1.5 text-[12px] text-ink-500">
                  Records below {num('review_threshold')}% are treated as unmatched instead of
                  offering a suggestion.
                </p>
              </div>
              <div>
                <Label htmlFor="namecheck" hint="0–100">Flag a name mismatch below</Label>
                <Input
                  id="namecheck"
                  type="number"
                  min={0}
                  max={100}
                  className="font-mono"
                  value={values.name_mismatch_threshold ?? ''}
                  onChange={(event) => set('name_mismatch_threshold', event.target.value)}
                />
                <p className="mt-1.5 text-[12px] text-ink-500">
                  Even on an exact enrollment match, a name similarity under{' '}
                  {num('name_mismatch_threshold')}% is held for review. This is what catches
                  marks landing on the wrong student.
                </p>
              </div>
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Validation rules"
              eyebrow="What counts as a valid record"
              description="These are the rules the validator applies to every uploaded sheet. Every change is audited."
            />
            <CardBody className="space-y-4">
              <div>
                <Label htmlFor="enrollpat" hint="regular expression">
                  Enrollment number format
                </Label>
                <Input
                  id="enrollpat"
                  className="font-mono text-[12px]"
                  value={values.enrollment_pattern ?? ''}
                  onChange={(event) => set('enrollment_pattern', event.target.value)}
                />
                <p className="mt-1.5 text-[12px] text-ink-500">
                  Checked after normalising to uppercase letters and digits. An
                  invalid expression falls back to the default rather than failing
                  the upload.
                </p>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <Label htmlFor="minname">Minimum name length</Label>
                  <Input
                    id="minname"
                    type="number"
                    min={1}
                    className="font-mono"
                    value={values.min_name_length ?? ''}
                    onChange={(event) => set('min_name_length', event.target.value)}
                  />
                </div>
                <div>
                  <Label htmlFor="minsample" hint="records">Anomaly sample size</Label>
                  <Input
                    id="minsample"
                    type="number"
                    min={2}
                    className="font-mono"
                    value={values.anomaly_min_sample ?? ''}
                    onChange={(event) => set('anomaly_min_sample', event.target.value)}
                  />
                </div>
              </div>

              <div>
                <Label htmlFor="absent" hint="comma separated">
                  Notations that mean absent
                </Label>
                <Input
                  id="absent"
                  className="font-mono text-[12px]"
                  value={values.absent_tokens ?? ''}
                  onChange={(event) => set('absent_tokens', event.target.value)}
                />
              </div>

              <Toggle
                checked={bool('allow_absent')}
                onChange={(next) => set('allow_absent', next ? 'true' : 'false')}
                label="Accept absent entries"
                description="Turn this off for an examination where every candidate must carry a numeric mark. Absent notations then become errors."
              />
              <Toggle
                checked={bool('allow_half_marks')}
                onChange={(next) => set('allow_half_marks', next ? 'true' : 'false')}
                label="Allow half marks (.5)"
                description="When off, any fractional mark is flagged for review."
              />
              <Toggle
                checked={bool('allow_other_decimals')}
                onChange={(next) => set('allow_other_decimals', next ? 'true' : 'false')}
                label="Allow any decimal value"
                description="When on, no precision warning is raised at all. Use for papers marked to two decimal places."
              />
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Anomaly detection"
              eyebrow="Statistically implausible marks"
              description="These rules flag values that are valid in format but unlikely in practice. They warn, they never block."
            />
            <CardBody className="space-y-4">
              <Toggle
                checked={bool('enable_anomaly_detection')}
                onChange={(next) =>
                  set('enable_anomaly_detection', next ? 'true' : 'false')}
                label="Run anomaly detection"
                description="Switch off to validate format only."
              />
              <div>
                <Label htmlFor="zscore" hint="standard deviations">
                  Flag an outlier at or beyond
                </Label>
                <Input
                  id="zscore"
                  type="number"
                  step="0.1"
                  min={0}
                  className="font-mono"
                  value={values.outlier_zscore ?? ''}
                  onChange={(event) => set('outlier_zscore', event.target.value)}
                />
                <p className="mt-1.5 text-[12px] text-ink-500">
                  Lower catches more; 2.6 is roughly the top and bottom 1% of a
                  normal distribution.
                </p>
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <Label htmlFor="uniform" hint="%">Suspicious uniformity at</Label>
                  <Input
                    id="uniform"
                    type="number"
                    min={0}
                    max={100}
                    className="font-mono"
                    value={values.uniform_share_percent ?? ''}
                    onChange={(event) =>
                      set('uniform_share_percent', event.target.value)}
                  />
                </div>
                <div>
                  <Label htmlFor="fullmarks" hint="%">Full-marks share at</Label>
                  <Input
                    id="fullmarks"
                    type="number"
                    min={0}
                    max={100}
                    className="font-mono"
                    value={values.full_marks_share_percent ?? ''}
                    onChange={(event) =>
                      set('full_marks_share_percent', event.target.value)}
                  />
                </div>
              </div>
              <p className="text-[12px] leading-relaxed text-ink-500">
                Flags when {num('uniform_share_percent')}% of the class carries the
                identical mark, or {num('full_marks_share_percent')}% scored the
                maximum.
              </p>
            </CardBody>
          </Card>
        </div>

        <div className="space-y-5">
          <Card>
            <CardHeader title="Safety" eyebrow="Guard rails" />
            <CardBody className="space-y-3">
                <Toggle
                  checked={bool('require_dry_run')}
                  onChange={(next) => set('require_dry_run', next ? 'true' : 'false')}
                  label="Require a clean dry run before the live run"
                  description="Strongly recommended. Without it, the live run can be started straight after approval."
                />
                <div>
                  <Label htmlFor="maxrows">Maximum rows per batch</Label>
                  <Input
                    id="maxrows"
                    type="number"
                    min={1}
                    className="font-mono"
                    value={values.max_rows_per_batch ?? ''}
                    onChange={(event) => set('max_rows_per_batch', event.target.value)}
                  />
                </div>
              </CardBody>
          </Card>

          <PortalCard values={values} set={set} isAdmin={isAdmin} dirty={dirty} />

          <AutomationEngineCard values={values} set={set} />

          <AiCard values={values} set={set} />

          <Card>
            <CardHeader title="Institution" eyebrow="Name, logo, academic year" />
            <CardBody>
              <p className="text-[13px] text-ink-500">
                The institution name, department, logo and academic year printed on reports are
                managed under{' '}
                <Link to="/master-data?tab=institution" className="text-seal underline">
                  Master data → Institution
                </Link>
                .
              </p>
            </CardBody>
          </Card>
        </div>
      </div>
      </fieldset>

      {num('review_threshold') > num('auto_accept_threshold') ? (
        <Banner tone="warn" className="mt-5" title="These thresholds conflict">
          The review threshold is higher than the auto-accept threshold, so no record can ever
          be accepted automatically.
        </Banner>
      ) : null}

      {isAdmin ? (
      <div className="mt-5 flex flex-wrap gap-2">
        <Button
          variant="primary"
          icon={<Save className="h-4 w-4" />}
          loading={save.isPending}
          disabled={!dirty}
          onClick={() => save.mutate(
            Object.fromEntries(
              Object.entries(values).filter(([key, value]) => data?.values?.[key] !== value),
            ),
          )}
        >
          Save changes
        </Button>
        <Button
          variant="secondary"
          icon={<RotateCcw className="h-4 w-4" />}
          onClick={() => setValues({ ...values, ...DEFAULTS })}
        >
          Reset rules to defaults
        </Button>
      </div>
      ) : null}
    </AppShell>
  )
}
