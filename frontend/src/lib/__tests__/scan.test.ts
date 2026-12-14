import type { Issue } from '../../api/types'
import { assert, deepEqual, describe, equal, test } from '../../test/harness'
import {
  acceptAttribute, addScanFiles, countPdfPages, describeAccepted, estimateScanSeconds,
  formatSeconds, isUncertainReading, moveScanFile, readingConfidencePercent, removeScanFile,
  SCAN_DEFAULTS, scanEngineHint, scanErrorTitle, scanNavigationState, scanNoticeFrom,
  scanPageTotal, scanProgress, scanSuccessMessage, type FileLike, type ScanLimits,
} from '../scan'

const MB = 1024 * 1024
const file = (name: string, size = 2 * MB, lastModified = 1): FileLike => ({ name, size, lastModified })
const names = (files: readonly FileLike[]) => files.map((entry) => entry.name)
const limits = (over: Partial<ScanLimits> = {}): ScanLimits => ({
  max_files: SCAN_DEFAULTS.max_files,
  max_file_mb: SCAN_DEFAULTS.max_file_mb,
  accepted: SCAN_DEFAULTS.accepted,
  ...over,
})

describe('addScanFiles (reading order of the paper-sheet files)', () => {
  test('files picked together are added in natural name order', () => {
    const { files, rejected } = addScanFiles(
      [], [file('page10.jpg'), file('page2.jpg'), file('page1.jpg')], limits())
    deepEqual(names(files), ['page1.jpg', 'page2.jpg', 'page10.jpg'])
    deepEqual(rejected, [])
  })

  test('new files go after the ones already listed, whose order is kept', () => {
    const current = [file('b-second.jpg'), file('a-first.jpg')]
    const { files } = addScanFiles(current, [file('c.png')], limits())
    deepEqual(names(files), ['b-second.jpg', 'a-first.jpg', 'c.png'])
  })

  test('upper-case extensions and PDFs are accepted', () => {
    const { files, rejected } = addScanFiles([], [file('SCAN.JPG'), file('register.PDF')], limits())
    deepEqual(names(files), ['register.PDF', 'SCAN.JPG'])
    equal(rejected.length, 0)
  })

  test('types the server does not read, empty and oversized files are left out with a reason', () => {
    const { files, rejected } = addScanFiles(
      [], [file('notes.docx'), file('blank.png', 0), file('huge.jpg', 21 * MB), file('ok.webp')],
      limits())
    deepEqual(names(files), ['ok.webp'])
    equal(rejected.length, 3)
    assert(rejected.some((line) => line.startsWith('notes.docx') && line.includes('PDF')), rejected.join(' | '))
    assert(rejected.some((line) => line.startsWith('blank.png') && line.includes('empty')), rejected.join(' | '))
    assert(rejected.some((line) => line.startsWith('huge.jpg') && line.includes('20 MB')), rejected.join(' | '))
  })

  test('the same file twice is added once; a different file with the same name is kept', () => {
    const current = [file('page1.jpg', 2 * MB, 5)]
    const { files, rejected } = addScanFiles(
      current, [file('page1.jpg', 2 * MB, 5), file('page1.jpg', 3 * MB, 6)], limits())
    equal(files.length, 2)
    assert(rejected[0]?.includes('already in the list'), rejected.join(' | '))
  })

  test('stops at the file limit and says how many were left out', () => {
    const { files, rejected } = addScanFiles(
      [file('1.jpg'), file('2.jpg')], [file('3.jpg'), file('4.jpg'), file('5.jpg')],
      limits({ max_files: 3 }))
    deepEqual(names(files), ['1.jpg', '2.jpg', '3.jpg'])
    deepEqual(rejected, ['At most 3 files can be read together, so 2 files were left out.'])
  })

  test('the server may list extensions without the dot', () => {
    const { files } = addScanFiles([], [file('a.JPG'), file('b.pdf')], limits({ accepted: ['jpg'] }))
    deepEqual(names(files), ['a.JPG'])
  })

  test('the current list is never mutated', () => {
    const current = [file('a.jpg')]
    addScanFiles(current, [file('b.jpg')], limits())
    equal(current.length, 1)
  })
})

describe('moveScanFile / removeScanFile', () => {
  const list = ['p1', 'p2', 'p3']

  test('moves a file one place up or down', () => {
    deepEqual(moveScanFile(list, 1, -1), ['p2', 'p1', 'p3'])
    deepEqual(moveScanFile(list, 1, 1), ['p1', 'p3', 'p2'])
  })

  test('the first file cannot go up nor the last down; bad indexes change nothing', () => {
    deepEqual(moveScanFile(list, 0, -1), list)
    deepEqual(moveScanFile(list, 2, 1), list)
    deepEqual(moveScanFile(list, 7, 1), list)
    deepEqual(moveScanFile(list, -1, 1), list)
  })

  test('returns a new list and leaves the old one alone', () => {
    const moved = moveScanFile(list, 0, 1)
    assert(moved !== list)
    deepEqual(list, ['p1', 'p2', 'p3'])
  })

  test('remove drops exactly that file', () => {
    deepEqual(removeScanFile(list, 1), ['p1', 'p3'])
    deepEqual(removeScanFile(list, 9), list)
  })
})

describe('accepted types', () => {
  test('are described in words and become the file input accept list', () => {
    equal(describeAccepted(SCAN_DEFAULTS.accepted), 'JPG, PNG, WEBP, BMP, TIFF or PDF')
    equal(acceptAttribute(['.jpg', 'PNG', ' .pdf ']), '.jpg,.png,.pdf')
    equal(describeAccepted(['.pdf']), 'PDF')
  })
})

describe('page count for the estimate', () => {
  test('counts PDF page objects, not the page tree or page labels', () => {
    const pdf = '<< /Type /Pages /Count 3 >> << /Type /Page >> << /Type/Page >> '
      + '<< /Type /Page /Parent 2 0 R >> << /Type /PageLabel >>'
    equal(countPdfPages(pdf), 3)
  })

  test('null when no page object is visible (compressed object streams)', () => {
    equal(countPdfPages('%PDF-1.7 << /Type /ObjStm >>'), null)
  })

  test('one page per image, the counted pages of each PDF, one for an uncounted PDF', () => {
    const a = file('a.jpg')
    const b = file('register.pdf')
    const c = file('other.pdf')
    equal(scanPageTotal([a, b, c], new Map([[b, 4]])), 6)
    equal(scanPageTotal([], new Map()), 0)
  })
})

describe('reading time estimate', () => {
  test('pages x seconds per page, rounded up, at least one page', () => {
    equal(estimateScanSeconds(3, 6.5), 20)
    equal(estimateScanSeconds(1, 6.5), 7)
    equal(estimateScanSeconds(0, 6.5), 7)
    equal(estimateScanSeconds(2, 0), 13, 'a missing pace falls back to the default')
    equal(estimateScanSeconds(2, Number.NaN), 13)
  })

  test('seconds read as seconds, then minutes', () => {
    equal(formatSeconds(0), '0 s')
    equal(formatSeconds(45), '45 s')
    equal(formatSeconds(65), '1 min 05 s')
    equal(formatSeconds(180), '3 min')
  })

  test('progress text while reading', () => {
    const progress = scanProgress(12, 3, 6.5)
    equal(progress.text, '12 s so far · about 20 s for 3 pages')
    equal(progress.estimate, 20)
    equal(progress.percent, 60)
    equal(progress.overdue, false)
    equal(scanProgress(0, 1, 6.5).text, '0 s so far · about 7 s for 1 page')
  })

  test('past the estimate it says so and the bar never reaches the end', () => {
    const progress = scanProgress(31, 3, 6.5)
    equal(progress.overdue, true)
    equal(progress.text, '31 s so far · longer than the usual 20 s for 3 pages, still reading')
    equal(progress.percent, 95)
  })
})

describe('messages', () => {
  test('success toast: rows, pages and what needs checking', () => {
    equal(scanSuccessMessage({ batch: { row_count: 25 }, pages: 2, uncertain: 3 }),
      'Read 25 rows from 2 pages; 3 need checking against the paper.')
    equal(scanSuccessMessage({ batch: { row_count: 1 }, pages: 1, uncertain: 1 }),
      'Read 1 row from 1 page; 1 needs checking against the paper.')
    equal(scanSuccessMessage({ batch: { row_count: 40 }, pages: 2, uncertain: 0 }),
      'Read 40 rows from 2 pages.')
  })

  test('refusals get a plain heading by status', () => {
    equal(scanErrorTitle(400), 'These files could not be read')
    equal(scanErrorTitle(409), 'This examination is locked')
    equal(scanErrorTitle(422), 'No rows could be read from the sheet')
    equal(scanErrorTitle(429), 'The reader is busy with other sheets')
    equal(scanErrorTitle(undefined), 'The sheet could not be read')
    equal(scanErrorTitle(500), 'The sheet could not be read')
  })

  test('the mode hint says where the pages are read, without AI wording', () => {
    equal(scanEngineHint('ocr'), 'Photo, scan or PDF — read on this server, offline')
    equal(scanEngineHint(undefined), scanEngineHint('ocr'))
    for (const engine of ['ocr', 'claude'] as const) {
      assert(!/\bAI\b/.test(scanEngineHint(engine)), scanEngineHint(engine))
    }
  })
})

describe('uncertain readings', () => {
  const issue = (code: string): Issue => ({ code, severity: 'warning', message: '', field: 'marks' })

  test('a reason in source_note, or an *_UNCERTAIN issue, marks the reading uncertain', () => {
    equal(isUncertainReading({ source_note: 'Marks look like 23 struck out to 28.', issues: [] }), true)
    equal(isUncertainReading({ source_note: '', issues: [issue('AI_UNCERTAIN')] }), true)
    equal(isUncertainReading({ source_note: '', issues: [issue('OCR_UNCERTAIN')] }), true)
    equal(isUncertainReading({ source_note: '', issues: [issue('MARKS_ILLEGIBLE')] }), true)
  })

  test('ordinary rows and other issues are not', () => {
    equal(isUncertainReading({ source_note: '  ', issues: [] }), false)
    equal(isUncertainReading({ source_note: '', issues: [issue('MATCH_FUZZY'), issue('NAME_MISSING')] }), false)
  })

  test('confidence reads as a percentage whichever scale the server sends', () => {
    equal(readingConfidencePercent(0.63), 63)
    equal(readingConfidencePercent(87), 87)
    equal(readingConfidencePercent(1), 100)
    equal(readingConfidencePercent(140), 100)
    equal(readingConfidencePercent(null), null)
    equal(readingConfidencePercent(undefined), null)
    equal(readingConfidencePercent(Number.NaN), null)
  })
})

describe('notice handed to the validation page', () => {
  test('survives the round trip through router state', () => {
    const state = scanNavigationState({
      batch: {} as never, uncertain: 2, warnings: ['Page 2 is tilted.', ''], sheet_title: 'ARO373 IA1',
      pages: 2, seconds: 13.2, engine: 'ocr',
    })
    deepEqual(scanNoticeFrom(state),
      { warnings: ['Page 2 is tilted.'], sheetTitle: 'ARO373 IA1', pages: 2, seconds: 13.2 })
  })

  test('anything else is no notice', () => {
    equal(scanNoticeFrom(null), null)
    equal(scanNoticeFrom(undefined), null)
    equal(scanNoticeFrom({ from: '/upload' }), null)
    deepEqual(scanNoticeFrom({ scan: { warnings: [3, 'ok'], pages: 'x' } }),
      { warnings: ['ok'], sheetTitle: '', pages: 0, seconds: 0 })
  })
})
