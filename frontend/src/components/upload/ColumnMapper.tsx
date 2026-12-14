import { Wand2 } from 'lucide-react'

import { CANONICAL_FIELDS, FIELD_LABELS, type CanonicalField } from '../../lib/headerMap'
import { Label, Select } from '../ui/Field'

interface ColumnMapperProps {
  headers: string[]
  value: Partial<Record<CanonicalField, number>>
  autoDetected: Partial<Record<CanonicalField, number>>
  onChange: (field: CanonicalField, index: number | undefined) => void
}

export function ColumnMapper({ headers, value, autoDetected, onChange }: ColumnMapperProps) {
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      {CANONICAL_FIELDS.map((field) => {
        const detected = autoDetected[field]
        const matchesDetection = detected !== undefined && value[field] === detected
        return (
          <div key={field}>
            <Label htmlFor={`map-${field}`}>{FIELD_LABELS[field]}</Label>
            <Select
              id={`map-${field}`}
              value={value[field] ?? ''}
              onChange={(event) => {
                const raw = event.target.value
                onChange(field, raw === '' ? undefined : Number(raw))
              }}
            >
              <option value="">Not mapped</option>
              {headers.map((header, index) => (
                <option key={`${field}-${index}`} value={index}>
                  {header?.trim() ? header : `Column ${index + 1}`}
                </option>
              ))}
            </Select>
            {matchesDetection ? (
              <p className="mt-1.5 flex items-center gap-1.5 text-[12px] text-seal">
                <Wand2 className="h-3 w-3" aria-hidden />
                Detected automatically
              </p>
            ) : (
              <p className="mt-1.5 text-[12px] text-ink-300">Set manually</p>
            )}
          </div>
        )
      })}
    </div>
  )
}
