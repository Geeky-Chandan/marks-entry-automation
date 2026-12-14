/**
 * Pure helpers for reading paper mark sheets (photos, scans, PDFs): the file
 * list a teacher builds before reading, the time estimate shown while the
 * server reads, and the messages around it. Kept free of DOM and React so the
 * unit tests run them in Node.
 */
import type { BatchRow, ScanEngine, ScanResult, ScanStatus } from '../api/types'
import { formatBytes } from './format'

/** What the page assumes when GET /api/scan/status cannot be read. */
export const SCAN_DEFAULTS: ScanStatus = {
  available: true,
  engine: 'ocr',
  max_files: 10,
  max_file_mb: 20,
  accepted: ['.jpg', '.jpeg', '.png', '.webp', '.bmp', '.tif', '.tiff', '.pdf'],
  seconds_per_page: 6.5,
}

export type ScanLimits = Pick<ScanStatus, 'max_files' | 'max_file_mb' | 'accepted'>

/** The parts of a browser File the list logic needs (a File satisfies it). */
export interface FileLike {
  name: string
  size: number
  type?: string
  lastModified?: number
}

/** ".jpg" for "IMG_0042.JPG"; '' when the name has no extension. */
export function fileExtension(name: string): string {
  const dot = name.lastIndexOf('.')
  return dot > 0 ? name.slice(dot).toLowerCase() : ''
}

export function isPdfFile(file: FileLike): boolean {
  return fileExtension(file.name) === '.pdf' || file.type === 'application/pdf'
}

function normaliseExtensions(accepted: readonly string[]): string[] {
  return accepted
    .map((ext) => ext.trim().toLowerCase())
    .filter(Boolean)
    .map((ext) => (ext.startsWith('.') ? ext : `.${ext}`))
}

/** "JPG, PNG, WEBP, BMP, TIFF or PDF" from [".jpg", ".jpeg", ".png", ...]. */
export function describeAccepted(accepted: readonly string[]): string {
  const alias: Record<string, string> = { '.jpeg': '.jpg', '.tif': '.tiff' }
  const names = [...new Set(normaliseExtensions(accepted).map((ext) => alias[ext] ?? ext))]
    .map((ext) => ext.slice(1).toUpperCase())
  if (names.length <= 1) return names.join('')
  return `${names.slice(0, -1).join(', ')} or ${names[names.length - 1]}`
}

/** The `accept` attribute of the file input: the extensions the server reads. */
export function acceptAttribute(accepted: readonly string[]): string {
  return normaliseExtensions(accepted).join(',')
}

function sameFile(a: FileLike, b: FileLike): boolean {
  return a.name === b.name && a.size === b.size && (a.lastModified ?? 0) === (b.lastModified ?? 0)
}

const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })

export interface AddFilesResult<T> {
  files: T[]
  /** One plain sentence per file that was left out, and why. */
  rejected: string[]
}

/**
 * Append newly picked or dropped files to the reading order.
 *
 * Files picked together are added in natural name order ("page2" before
 * "page10"), which for phone photos is the order they were taken; the
 * teacher can still move them. A file the server would refuse (type, size,
 * empty), one already in the list, and anything past the file limit is left
 * out with a reason.
 */
export function addScanFiles<T extends FileLike>(
  current: readonly T[], incoming: readonly T[], limits: ScanLimits,
): AddFilesResult<T> {
  const files = [...current]
  const rejected: string[] = []
  const accepted = new Set(normaliseExtensions(limits.accepted))
  const maxBytes = limits.max_file_mb * 1024 * 1024
  let overLimit = 0
  const sorted = [...incoming].sort((a, b) => byName.compare(a.name, b.name))
  for (const file of sorted) {
    if (!accepted.has(fileExtension(file.name))) {
      rejected.push(`${file.name} is not a photo, scan or PDF that can be read `
        + `(${describeAccepted(limits.accepted)}).`)
    } else if (file.size <= 0) {
      rejected.push(`${file.name} is empty.`)
    } else if (file.size > maxBytes) {
      rejected.push(`${file.name} is ${formatBytes(file.size)}; each file can be at most `
        + `${limits.max_file_mb} MB.`)
    } else if (files.some((existing) => sameFile(existing, file))) {
      rejected.push(`${file.name} is already in the list.`)
    } else if (files.length >= limits.max_files) {
      overLimit += 1
    } else {
      files.push(file)
    }
  }
  if (overLimit > 0) {
    rejected.push(`At most ${limits.max_files} files can be read together, so ${overLimit} `
      + `${overLimit === 1 ? 'file was' : 'files were'} left out.`)
  }
  return { files, rejected }
}

/** The list with one file moved a place up (-1) or down (+1); unchanged at either end. */
export function moveScanFile<T>(files: readonly T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta
  const next = [...files]
  if (index < 0 || index >= files.length || target < 0 || target >= files.length) return next
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}

export function removeScanFile<T>(files: readonly T[], index: number): T[] {
  return files.filter((_, position) => position !== index)
}

/**
 * Number of pages in a PDF, from its text: page objects are `/Type /Page`
 * (the tree's inner nodes are `/Type /Pages`). Null when none is visible,
 * e.g. when the page objects sit in a compressed object stream; callers then
 * count the PDF as one page. Only used for the time estimate.
 */
export function countPdfPages(source: string): number | null {
  const pages = source.match(/\/Type\s*\/Page(?![A-Za-z])/g)
  return pages && pages.length > 0 ? pages.length : null
}

/** Pages the server will read: one per image, the counted pages of each PDF (one if unknown). */
export function scanPageTotal<T extends FileLike>(
  files: readonly T[], pdfPages: ReadonlyMap<T, number>,
): number {
  return files.reduce((sum, file) => sum + (isPdfFile(file) ? pdfPages.get(file) ?? 1 : 1), 0)
}

/** "8 s", "45 s", "1 min 05 s", "3 min". */
export function formatSeconds(totalSeconds: number): string {
  const seconds = Math.max(0, Math.round(totalSeconds))
  if (seconds < 60) return `${seconds} s`
  const minutes = Math.floor(seconds / 60)
  const rest = seconds % 60
  return rest === 0 ? `${minutes} min` : `${minutes} min ${String(rest).padStart(2, '0')} s`
}

/** Expected reading time: pages x the server's seconds per page, whole seconds, at least 1. */
export function estimateScanSeconds(pages: number, secondsPerPage: number): number {
  const perPage = Number.isFinite(secondsPerPage) && secondsPerPage > 0
    ? secondsPerPage : SCAN_DEFAULTS.seconds_per_page
  return Math.max(1, Math.ceil(Math.max(1, pages) * perPage))
}

export interface ScanProgress {
  /** Seconds the reading is expected to take. */
  estimate: number
  /** For a progress bar: elapsed / estimate, held below 100 until the answer arrives. */
  percent: number
  /** The estimate has passed and the server is still reading. */
  overdue: boolean
  /** "12 s so far · about 20 s for 3 pages". */
  text: string
}

export function scanProgress(elapsed: number, pages: number, secondsPerPage: number): ScanProgress {
  const estimate = estimateScanSeconds(pages, secondsPerPage)
  const count = Math.max(1, pages)
  const pageText = `${count} page${count === 1 ? '' : 's'}`
  const overdue = elapsed > estimate
  const percent = Math.min(95, Math.round((Math.max(0, elapsed) / estimate) * 100))
  const text = overdue
    ? `${formatSeconds(elapsed)} so far · longer than the usual ${formatSeconds(estimate)} `
      + `for ${pageText}, still reading`
    : `${formatSeconds(elapsed)} so far · about ${formatSeconds(estimate)} for ${pageText}`
  return { estimate, percent, overdue, text }
}

/** The toast after a successful reading: "Read 25 rows from 2 pages; 3 need checking against the paper." */
export function scanSuccessMessage(
  result: Pick<ScanResult, 'pages' | 'uncertain'> & { batch: { row_count: number } },
): string {
  const rows = result.batch.row_count
  const pages = Math.max(1, result.pages)
  const base = `Read ${rows} row${rows === 1 ? '' : 's'} from ${pages} page${pages === 1 ? '' : 's'}`
  if (result.uncertain > 0) {
    return `${base}; ${result.uncertain} ${result.uncertain === 1 ? 'needs' : 'need'} `
      + 'checking against the paper.'
  }
  return `${base}.`
}

/** What the upload page tells the validation page about the sheet it just read. */
export interface ScanNotice {
  warnings: string[]
  sheetTitle: string
  pages: number
  seconds: number
}

/** Router location state carrying a ScanNotice under `scan`. */
export function scanNavigationState(result: ScanResult): { scan: ScanNotice } {
  return {
    scan: {
      warnings: (result.warnings ?? []).filter((warning) => typeof warning === 'string' && warning.trim()),
      sheetTitle: result.sheet_title ?? '',
      pages: result.pages,
      seconds: result.seconds,
    },
  }
}

/** The ScanNotice in a location state, or null (no state, another page's state, or a reload). */
export function scanNoticeFrom(state: unknown): ScanNotice | null {
  if (!state || typeof state !== 'object') return null
  const scan = (state as { scan?: unknown }).scan
  if (!scan || typeof scan !== 'object') return null
  const { warnings, sheetTitle, pages, seconds } = scan as Record<string, unknown>
  return {
    warnings: Array.isArray(warnings)
      ? warnings.filter((warning): warning is string => typeof warning === 'string' && warning.trim() !== '')
      : [],
    sheetTitle: typeof sheetTitle === 'string' ? sheetTitle : '',
    pages: typeof pages === 'number' && Number.isFinite(pages) ? pages : 0,
    seconds: typeof seconds === 'number' && Number.isFinite(seconds) ? seconds : 0,
  }
}

/** Heading above the server's own message when a reading is refused. */
export function scanErrorTitle(status: number | undefined): string {
  switch (status) {
    case 400: return 'These files could not be read'
    case 404: return 'That examination was not found'
    case 409: return 'This examination is locked'
    case 413: return 'The upload is too large'
    case 422: return 'No rows could be read from the sheet'
    case 429: return 'The reader is busy with other sheets'
    case 503: return 'Paper sheets cannot be read right now'
    default: return 'The sheet could not be read'
  }
}

/** The mode switch's line under "Paper sheet": where the pages are read. */
export function scanEngineHint(engine: ScanEngine | undefined): string {
  return engine === 'claude'
    ? 'Photo, scan or PDF — sent to the Claude service to read'
    : 'Photo, scan or PDF — read on this server, offline'
}

/**
 * The row was read from paper with low certainty, so it is held for a person
 * to compare with the sheet. The scan stores the reason in `source_note`;
 * the validator turns it into an *_UNCERTAIN issue (AI_UNCERTAIN on servers
 * that predate the offline reader).
 */
export function isUncertainReading(row: Pick<BatchRow, 'source_note' | 'issues'>): boolean {
  if ((row.source_note ?? '').trim()) return true
  return (row.issues ?? []).some((issue) => /(^|_)(UNCERTAIN|ILLEGIBLE)(_|$)/.test(issue.code))
}

/** A reading confidence as a 0-100 percentage, whether the server sent 0-1 or 0-100. */
export function readingConfidencePercent(value: number | null | undefined): number | null {
  if (value === null || value === undefined || !Number.isFinite(value)) return null
  const percent = value <= 1 ? value * 100 : value
  return Math.max(0, Math.min(100, percent))
}
