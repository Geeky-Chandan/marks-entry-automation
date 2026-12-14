import * as XLSX from 'xlsx'

import { findHeaderRow, guessColumnMap, type CanonicalField } from './headerMap'

export interface ParsedWorkbook {
  sheetNames: string[]
  activeSheet: string
  headerRowIndex: number
  headers: string[]
  rows: string[][]
  suggestedMap: Partial<Record<CanonicalField, number>>
  totalDataRows: number
  /** The first raw rows, title banners included, for AI column mapping. */
  topRows: string[][]
}

function cellToString(value: unknown): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'number') {
    return Number.isInteger(value) ? String(value) : String(value)
  }
  if (value instanceof Date) return value.toISOString().slice(0, 10)
  return String(value).trim()
}

/** Parse a File in the browser with SheetJS to drive the instant preview. */
export async function parseWorkbook(file: File, sheetName?: string): Promise<ParsedWorkbook> {
  const buffer = await file.arrayBuffer()
  const workbook = XLSX.read(buffer, { type: 'array', cellDates: true })
  const sheetNames = workbook.SheetNames
  if (sheetNames.length === 0) {
    throw new Error('That workbook has no sheets in it.')
  }
  const active = sheetName && sheetNames.includes(sheetName) ? sheetName : sheetNames[0]
  const sheet = workbook.Sheets[active]

  const raw = XLSX.utils.sheet_to_json<unknown[]>(sheet, {
    header: 1, blankrows: false, defval: '',
  })
  const grid = raw.map((row) => row.map(cellToString))
  if (grid.length === 0) {
    throw new Error('That sheet is empty.')
  }

  const headerRowIndex = findHeaderRow(grid)
  const headers = grid[headerRowIndex] ?? []
  const rows = grid
    .slice(headerRowIndex + 1)
    .filter((row) => row.some((cell) => cell !== ''))

  return {
    sheetNames,
    activeSheet: active,
    headerRowIndex,
    headers,
    rows,
    suggestedMap: guessColumnMap(headers),
    totalDataRows: rows.length,
    topRows: grid.slice(0, 15),
  }
}
