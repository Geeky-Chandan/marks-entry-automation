import { Maximize2, ScanLine, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { createPortal } from 'react-dom'

import type { BatchRow } from '../../api/types'
import { useRowSnippet } from '../../hooks/queries'
import { cn } from '../../lib/cn'
import { isUncertainReading } from '../../lib/scan'

/** True once the element has come near the viewport; at once when `immediate`. */
function useSeen(ref: RefObject<Element>, immediate: boolean): boolean {
  const [seen, setSeen] = useState(immediate)
  useEffect(() => {
    if (seen) return undefined
    const element = ref.current
    if (!element || typeof IntersectionObserver === 'undefined') {
      setSeen(true)
      return undefined
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        setSeen(true)
        observer.disconnect()
      }
    }, { rootMargin: '160px 0px' })
    observer.observe(element)
    return () => observer.disconnect()
  }, [seen, ref])
  return seen
}

/** An object URL for the blob, revoked when the blob changes or the viewer goes away. */
function useObjectUrl(blob: Blob | undefined): string | null {
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!blob) {
      setUrl(null)
      return undefined
    }
    const next = URL.createObjectURL(blob)
    setUrl(next)
    return () => URL.revokeObjectURL(next)
  }, [blob])
  return url
}

interface SheetSnippetProps {
  batchId: number
  rowId: number
  rowNumber: number
  page?: number | null
  /** Fetch only once the picture scrolls into view (tables). The row dialog loads at once. */
  lazy?: boolean
  /** The reading of this row was uncertain: a louder frame. */
  emphasis?: boolean
  className?: string
}

/**
 * The row as written on the paper sheet: a crop of the flattened page the
 * server read it from. The image holds a student's handwriting and marks, so
 * it comes through the authenticated API client as a Blob rather than a plain
 * <img src>. Click to enlarge.
 */
export function SheetSnippet({
  batchId, rowId, rowNumber, page, lazy = false, emphasis = false, className,
}: SheetSnippetProps) {
  const holder = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const seen = useSeen(holder, !lazy)
  const snippet = useRowSnippet(batchId, rowId, seen)
  const url = useObjectUrl(snippet.data)
  const [enlarged, setEnlarged] = useState(false)
  const title = `Row ${rowNumber} on the sheet${page ? `, page ${page}` : ''}`

  const close = useCallback(() => {
    setEnlarged(false)
    trigger.current?.focus()
  }, [])

  return (
    <div
      ref={holder}
      data-testid="sheet-snippet"
      className={cn(
        'overflow-hidden rounded-md border bg-white',
        emphasis ? 'border-warn/50' : 'border-line',
        className,
      )}
    >
      {snippet.isError ? (
        <p className="px-3 py-3 text-[12px] text-ink-500">
          The picture of this row could not be loaded. Compare the values with the paper itself.
        </p>
      ) : url ? (
        <button
          ref={trigger}
          type="button"
          onClick={() => setEnlarged(true)}
          aria-label={`Enlarge row ${rowNumber} as written on the sheet`}
          className="group relative block w-full cursor-zoom-in bg-white text-left focus:outline-none focus-visible:ring-2 focus-visible:ring-seal/40"
        >
          <img
            src={url}
            alt={`Row ${rowNumber} as written on the paper sheet`}
            className="block h-auto max-w-full"
          />
          <span
            className="absolute right-1.5 top-1.5 rounded border border-line bg-white/90 p-1 text-ink-500 opacity-70 shadow-card transition-opacity group-hover:opacity-100"
            aria-hidden
          >
            <Maximize2 className="h-3.5 w-3.5" />
          </span>
        </button>
      ) : (
        <div
          role="status"
          aria-label={`Loading row ${rowNumber} from the sheet`}
          className="h-14 animate-pulse bg-paper"
        />
      )}
      {enlarged && url ? <SnippetLightbox url={url} title={title} onClose={close} /> : null}
    </div>
  )
}

function SnippetLightbox({ url, title, onClose }: { url: string; title: string; onClose: () => void }) {
  const [natural, setNatural] = useState(0)

  useEffect(() => {
    // Capture phase on window runs before the row dialog's own Escape
    // handler, so Escape closes only the enlarged picture.
    const handler = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.stopPropagation()
      onClose()
    }
    window.addEventListener('keydown', handler, true)
    return () => window.removeEventListener('keydown', handler, true)
  }, [onClose])

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={onClose}
      className="fixed inset-0 z-[70] flex cursor-zoom-out items-center justify-center bg-ink/80 p-4"
    >
      <figure className="max-h-full max-w-full overflow-auto rounded-lg bg-white p-3 shadow-pop">
        <figcaption className="mb-2 flex items-center justify-between gap-4">
          <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-ink-500">{title}</span>
          <button
            type="button"
            autoFocus
            onClick={onClose}
            aria-label="Close the enlarged picture"
            className="rounded p-1 text-ink-300 hover:bg-paper hover:text-ink"
          >
            <X className="h-4 w-4" />
          </button>
        </figcaption>
        <img
          src={url}
          alt={title}
          onLoad={(event) => setNatural(event.currentTarget.naturalWidth)}
          // Up to twice the crop's own size, never wider than the window.
          style={{ width: natural ? `min(92vw, ${natural * 2}px)` : 'min(92vw, 1000px)' }}
          className="block h-auto max-w-none"
        />
      </figure>
    </div>,
    document.body,
  )
}

/** The small "Sheet" button in a review table that shows or hides the row's picture. */
export function SnippetToggle({
  open, rowNumber, emphasis = false, onToggle,
}: { open: boolean; rowNumber: number; emphasis?: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      aria-label={`${open ? 'Hide' : 'Show'} row ${rowNumber} on the sheet`}
      title={open ? 'Hide the picture of this row' : 'Show this row as written on the paper sheet'}
      className={cn(
        'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-sans text-[11px] transition-colors',
        open
          ? 'border-seal/40 bg-seal-light text-seal'
          : emphasis
            ? 'border-warn/40 bg-warn-bg text-warn hover:bg-white'
            : 'border-line bg-white text-ink-500 hover:bg-paper',
      )}
    >
      <ScanLine className="h-3 w-3" aria-hidden />
      Sheet
    </button>
  )
}

/** The full-width table row under a record that holds its picture. */
export function SnippetTableRow({
  batchId, row, colSpan,
}: { batchId: number; row: BatchRow; colSpan: number }) {
  const uncertain = isUncertainReading(row)
  return (
    <tr className={cn('border-b border-line', uncertain ? 'bg-warn-bg/40' : 'bg-paper/50')}>
      <td colSpan={colSpan} className="px-4 pb-3 pt-1.5">
        <p className="mb-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-ink-500">
          On the sheet{row.source_page ? ` · page ${row.source_page}` : ''}
          {uncertain ? <span className="text-warn"> · reading uncertain, compare before accepting</span> : null}
        </p>
        <SheetSnippet
          batchId={batchId}
          rowId={row.id}
          rowNumber={row.row_number}
          page={row.source_page}
          lazy
          emphasis={uncertain}
          className="max-w-[62rem]"
        />
        {uncertain && row.source_note ? (
          <p className="mt-1.5 max-w-[62rem] text-[12px] leading-relaxed text-warn">{row.source_note}</p>
        ) : null}
      </td>
    </tr>
  )
}

/**
 * Which records of a review table show their picture. Rows whose reading was
 * uncertain start open, so the handwriting sits right under what was read;
 * the teacher can open or close any row with a picture.
 */
export function useSnippetRows() {
  const [overrides, setOverrides] = useState<Record<number, boolean>>({})
  const isOpen = (row: BatchRow) =>
    Boolean(row.has_snippet) && (overrides[row.id] ?? isUncertainReading(row))
  const toggle = (row: BatchRow) =>
    setOverrides((current) => ({ ...current, [row.id]: !isOpen(row) }))
  return { isOpen, toggle }
}
