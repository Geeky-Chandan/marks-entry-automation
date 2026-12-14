import { ArrowDown, ArrowUp, Camera, FileText, Lightbulb, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'

import { cn } from '../../lib/cn'
import { formatBytes } from '../../lib/format'
import {
  acceptAttribute, addScanFiles, countPdfPages, describeAccepted, isPdfFile, moveScanFile,
  removeScanFile, type ScanLimits,
} from '../../lib/scan'
import { Button } from '../ui/Button'
import { Banner } from '../ui/Feedback'

// Page counts are only read for the time estimate; each PDF is read once.
const pdfPageCache = new WeakMap<File, Promise<number | null>>()

function pdfPageCount(file: File): Promise<number | null> {
  let pending = pdfPageCache.get(file)
  if (!pending) {
    pending = file.arrayBuffer()
      .then((buffer) => countPdfPages(new TextDecoder('latin1').decode(buffer)))
      .catch(() => null)
    pdfPageCache.set(file, pending)
  }
  return pending
}

/** Pages counted in each PDF of the list (a PDF missing from the map counts as one page). */
export function usePdfPageCounts(files: readonly File[]): ReadonlyMap<File, number> {
  const [counts, setCounts] = useState<ReadonlyMap<File, number>>(() => new Map())
  useEffect(() => {
    let live = true
    files.filter(isPdfFile).forEach((file) => {
      void pdfPageCount(file).then((pages) => {
        if (!live || !pages) return
        setCounts((current) => (current.get(file) === pages ? current : new Map(current).set(file, pages)))
      })
    })
    return () => {
      live = false
    }
  }, [files])
  return counts
}

interface PaperSheetPickerProps {
  files: File[]
  onChange: (files: File[]) => void
  limits: ScanLimits
  pdfPages: ReadonlyMap<File, number>
  disabled?: boolean
}

/**
 * Photos, scans or PDFs of one paper mark sheet, in the order the pages are
 * read and joined. Files can be picked or dropped (several at once), then
 * moved up or down or removed.
 */
export function PaperSheetPicker({ files, onChange, limits, pdfPages, disabled }: PaperSheetPickerProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [rejected, setRejected] = useState<string[]>([])
  const full = files.length >= limits.max_files

  const add = (incoming: File[]) => {
    if (disabled || incoming.length === 0) return
    const result = addScanFiles(files, incoming, limits)
    setRejected(result.rejected)
    if (result.files.length !== files.length) onChange(result.files)
  }

  return (
    <div className="space-y-4">
      {full ? null : (
        <div
          data-testid="paper-dropzone"
          onDragOver={(event) => {
            event.preventDefault()
            if (!disabled) setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault()
            setDragging(false)
            add(Array.from(event.dataTransfer.files ?? []))
          }}
          className={cn(
            'flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-6 text-center transition-colors',
            files.length > 0 ? 'py-5' : 'py-10',
            dragging ? 'border-seal bg-seal-light' : 'border-line bg-white',
          )}
        >
          {files.length === 0 ? <Camera className="h-8 w-8 text-ink-300" aria-hidden /> : null}
          <div>
            <p className="text-sm font-medium text-ink">
              {files.length === 0
                ? 'Drop photos, scans or a PDF of the sheet'
                : 'Add more pages'}
            </p>
            <p className="mt-1 text-[13px] text-ink-500">
              {describeAccepted(limits.accepted)} · up to {limits.max_files} files,{' '}
              {limits.max_file_mb} MB each
            </p>
          </div>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept={acceptAttribute(limits.accepted)}
            aria-label="Choose photos, scans or PDFs of the sheet"
            className="sr-only"
            onChange={(event) => {
              add(Array.from(event.target.files ?? []))
              // Picking the same file again after removing it must fire onChange.
              event.target.value = ''
            }}
          />
          <Button
            variant={files.length === 0 ? 'primary' : 'secondary'}
            size={files.length === 0 ? 'md' : 'sm'}
            onClick={() => inputRef.current?.click()}
            disabled={disabled}
          >
            {files.length === 0 ? 'Choose files' : 'Choose more files'}
          </Button>
        </div>
      )}

      {rejected.length > 0 ? (
        <Banner tone="warn" title="Some files were not added">
          <ul className="space-y-0.5">
            {rejected.map((message) => <li key={message}>{message}</li>)}
          </ul>
        </Banner>
      ) : null}

      {files.length > 0 ? (
        <div>
          <div className="mb-2 flex items-baseline justify-between gap-3">
            <p className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-300">
              Reading order
            </p>
            <p className="font-mono text-[11px] text-ink-300">
              {files.length} of {limits.max_files} files
            </p>
          </div>
          <ol className="divide-y divide-line rounded-lg border border-line bg-white" aria-label="Files in reading order">
            {files.map((file, index) => (
              <li
                key={`${file.name}-${file.size}-${file.lastModified}`}
                data-testid="paper-file"
                className="flex items-center gap-3 px-3 py-2.5"
              >
                <span className="w-5 shrink-0 text-right font-mono text-[12px] tabular-nums text-ink-300">
                  {index + 1}
                </span>
                <FileThumb file={file} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13px] font-medium text-ink" title={file.name}>{file.name}</p>
                  <p className="font-mono text-[11px] text-ink-500">
                    {formatBytes(file.size)}
                    {isPdfFile(file)
                      ? ` · PDF${pdfPages.get(file) ? `, ${pdfPages.get(file)} page${pdfPages.get(file) === 1 ? '' : 's'}` : ''}`
                      : ' · image'}
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-0.5">
                  <IconButton
                    label={`Move ${file.name} up`}
                    disabled={disabled || index === 0}
                    onClick={() => onChange(moveScanFile(files, index, -1))}
                  >
                    <ArrowUp className="h-3.5 w-3.5" />
                  </IconButton>
                  <IconButton
                    label={`Move ${file.name} down`}
                    disabled={disabled || index === files.length - 1}
                    onClick={() => onChange(moveScanFile(files, index, 1))}
                  >
                    <ArrowDown className="h-3.5 w-3.5" />
                  </IconButton>
                  <IconButton
                    label={`Remove ${file.name}`}
                    disabled={disabled}
                    onClick={() => {
                      setRejected([])
                      onChange(removeScanFile(files, index))
                    }}
                  >
                    <X className="h-3.5 w-3.5" />
                  </IconButton>
                </div>
              </li>
            ))}
          </ol>
        </div>
      ) : null}

      <div className="rounded-md border border-line bg-paper px-4 py-3">
        <p className="flex items-center gap-2 text-[12px] font-semibold text-ink">
          <Lightbulb className="h-3.5 w-3.5 text-brass" aria-hidden />
          For a clean reading
        </p>
        <ul className="mt-1.5 space-y-1 text-[12px] leading-relaxed text-ink-500">
          <li>· Lay the sheet flat, in good light, without shadows across the marks.</li>
          <li>· Keep the whole table in the frame, header row included.</li>
          <li>· One photo per page, added in page order. Use the arrows to fix the order.</li>
        </ul>
      </div>
    </div>
  )
}

function IconButton({
  label, disabled, onClick, children,
}: { label: string; disabled?: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      disabled={disabled}
      onClick={onClick}
      className="rounded p-1.5 text-ink-500 transition-colors hover:bg-paper hover:text-ink disabled:cursor-not-allowed disabled:opacity-30"
    >
      {children}
    </button>
  )
}

/** A small preview of an image file (object URL revoked when the file leaves the list). */
function FileThumb({ file }: { file: File }) {
  const [url, setUrl] = useState<string | null>(null)
  const [broken, setBroken] = useState(false)
  const pdf = isPdfFile(file)

  useEffect(() => {
    if (pdf) return undefined
    const next = URL.createObjectURL(file)
    setUrl(next)
    setBroken(false)
    return () => URL.revokeObjectURL(next)
  }, [file, pdf])

  if (pdf || !url || broken) {
    return (
      <span
        className={cn(
          'flex h-11 w-11 shrink-0 flex-col items-center justify-center rounded border',
          pdf ? 'border-bad/25 bg-bad-bg text-bad' : 'border-line bg-paper text-ink-300',
        )}
        aria-hidden
      >
        <FileText className="h-4 w-4" />
        {pdf ? <span className="mt-0.5 font-mono text-[8px] font-semibold">PDF</span> : null}
      </span>
    )
  }
  return (
    <img
      src={url}
      alt=""
      onError={() => setBroken(true)}
      className="h-11 w-11 shrink-0 rounded border border-line bg-paper object-cover"
    />
  )
}
