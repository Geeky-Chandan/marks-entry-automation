import { FileSpreadsheet, UploadCloud, X } from 'lucide-react'
import { useRef, useState } from 'react'

import { cn } from '../../lib/cn'
import { formatBytes } from '../../lib/format'
import { Button } from '../ui/Button'

interface DropzoneProps {
  file: File | null
  onSelect: (file: File | null) => void
  disabled?: boolean
  accept?: string
  title?: string
  hint?: string
}

const ACCEPT = '.xlsx,.xlsm,.csv,.tsv,.txt'

export function Dropzone({
  file, onSelect, disabled, accept = ACCEPT,
  title = 'Drop the mark sheet here',
  hint = 'Excel (.xlsx, .xlsm) or delimited text (.csv, .tsv). Title rows above the header are handled automatically.',
}: DropzoneProps) {
  const [dragging, setDragging] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  if (file) {
    return (
      <div className="flex items-center gap-3 rounded-lg border border-seal/30 bg-seal-light px-4 py-3">
        <FileSpreadsheet className="h-5 w-5 shrink-0 text-seal" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="truncate text-[13px] font-medium text-ink">{file.name}</p>
          <p className="font-mono text-[11px] text-ink-500">{formatBytes(file.size)}</p>
        </div>
        <Button
          size="sm"
          variant="ghost"
          icon={<X className="h-4 w-4" />}
          onClick={() => onSelect(null)}
          disabled={disabled}
        >
          Remove
        </Button>
      </div>
    )
  }

  return (
    <div
      onDragOver={(event) => {
        event.preventDefault()
        setDragging(true)
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={(event) => {
        event.preventDefault()
        setDragging(false)
        const dropped = event.dataTransfer.files?.[0]
        if (dropped) onSelect(dropped)
      }}
      className={cn(
        'flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-6 py-12 text-center transition-colors',
        dragging ? 'border-seal bg-seal-light' : 'border-line bg-white',
      )}
    >
      <UploadCloud className="h-8 w-8 text-ink-300" aria-hidden />
      <div>
        <p className="text-sm font-medium text-ink">{title}</p>
        <p className="mt-1 text-[13px] text-ink-500">{hint}</p>
      </div>
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        className="sr-only"
        onChange={(event) => onSelect(event.target.files?.[0] ?? null)}
      />
      <Button variant="primary" onClick={() => inputRef.current?.click()} disabled={disabled}>
        Browse files
      </Button>
    </div>
  )
}
