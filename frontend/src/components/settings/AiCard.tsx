import { Sparkles } from 'lucide-react'

import { useAiStatus } from '../../hooks/queries'
import { Card, CardBody, CardHeader } from '../ui/Card'
import { Banner } from '../ui/Feedback'
import { Input, Label, Toggle } from '../ui/Field'

interface AiCardProps {
  values: Record<string, string>
  set: (key: string, value: string) => void
}

export function AiCard({ values, set }: AiCardProps) {
  const { data: status } = useAiStatus()
  const bool = (key: string) => String(values[key]).toLowerCase() === 'true'

  return (
    <Card>
      <CardHeader
        title="AI assistance"
        eyebrow="Claude"
        description="Reads photographed or scanned sheets, maps unfamiliar column layouts, gives a second opinion on doubtful records and briefs the approver. It only suggests: validation, matching and human approval still decide what is submitted."
      />
      <CardBody className="space-y-4">
        {status ? (
          status.available ? (
            <Banner tone="ok">
              <span className="inline-flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5" /> Connected. Using <span className="font-mono">{status.model}</span>.
              </span>
            </Banner>
          ) : (
            <Banner tone={status.enabled ? 'warn' : 'info'} title="AI is not available">
              {status.reason}
            </Banner>
          )
        ) : null}
        <Toggle
          checked={bool('ai_enabled')}
          onChange={(next) => set('ai_enabled', next ? 'true' : 'false')}
          label="Enable AI assistance"
          description="When off, every AI feature is hidden and the rule-based pipeline runs on its own."
        />
        <Toggle
          checked={bool('ai_auto_column_mapping')}
          onChange={(next) => set('ai_auto_column_mapping', next ? 'true' : 'false')}
          label="Let AI identify columns the keyword rules cannot"
          description="Used only when an upload's enrollment, name or marks column is not recognised."
        />
        <div>
          <Label htmlFor="aimodel" hint="Claude model ID">Model</Label>
          <Input
            id="aimodel"
            className="font-mono"
            value={values.ai_model ?? ''}
            onChange={(event) => set('ai_model', event.target.value)}
          />
          <p className="mt-1.5 text-[12px] text-ink-500">
            Credentials are read on the server from <span className="font-mono">ANTHROPIC_API_KEY</span>{' '}
            or an <span className="font-mono">ant auth login</span> profile. They are never stored here.
          </p>
        </div>
      </CardBody>
    </Card>
  )
}
