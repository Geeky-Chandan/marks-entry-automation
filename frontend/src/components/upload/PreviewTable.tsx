import { cn } from '../../lib/cn'
import type { CanonicalField } from '../../lib/headerMap'

interface PreviewTableProps {
  headers: string[]
  rows: string[][]
  mapping: Partial<Record<CanonicalField, number>>
  limit?: number
}

const FIELD_TINT: Record<CanonicalField, string> = {
  enrollment: 'bg-info-bg',
  name: 'bg-seal-light',
  marks: 'bg-brass-light',
}

export function PreviewTable({ headers, rows, mapping, limit = 8 }: PreviewTableProps) {
  const tintFor = (index: number): string => {
    const entry = (Object.keys(mapping) as CanonicalField[])
      .find((field) => mapping[field] === index)
    return entry ? FIELD_TINT[entry] : ''
  }

  return (
    <div className="overflow-x-auto rounded-md border border-line">
      <table className="w-full min-w-max text-[13px]">
        <thead>
          <tr className="border-b border-line bg-paper">
            <th className="px-3 py-2 text-left font-mono text-[11px] uppercase tracking-wider text-ink-300">
              #
            </th>
            {headers.map((header, index) => (
              <th
                key={index}
                className={cn(
                  'px-3 py-2 text-left font-medium text-ink',
                  tintFor(index),
                )}
              >
                {header?.trim() ? header : <span className="text-ink-300">Column {index + 1}</span>}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, limit).map((row, rowIndex) => (
            <tr key={rowIndex} className="border-b border-line last:border-0">
              <td className="px-3 py-2 font-mono text-[11px] text-ink-300">{rowIndex + 1}</td>
              {headers.map((_header, colIndex) => (
                <td
                  key={colIndex}
                  className={cn('px-3 py-2 text-ink', tintFor(colIndex))}
                >
                  {row[colIndex] ?? ''}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > limit ? (
        <p className="border-t border-line bg-paper px-3 py-2 text-[12px] text-ink-500">
          Showing {limit} of {rows.length} data rows.
        </p>
      ) : null}
    </div>
  )
}
