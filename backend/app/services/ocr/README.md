# Offline OCR engine for paper mark sheets

`app.services.ocr` turns photos, scans and PDFs of a paper mark sheet into rows
for the app's normal pipeline (validation, roster matching, human approval). It
is free and runs entirely on the server's CPU: no API key, no network call, and
the picture never leaves the machine.

```python
from app.services.ocr import read_sheet, SheetReadError

result = read_sheet([("page1.jpg", data1), ("page2.jpg", data2)], max_marks=40, roster=roster)
for row in result["rows"]:
    row["enrollment"], row["name"], row["marks"], row["legibility"], row["note"]
```

`read_sheet(files, *, max_marks=None, roster=None, options=None)` returns:

| Key | Contents |
|---|---|
| `rows` | `[{enrollment, name, marks, legibility, note, confidence, page, box, fields}]`. `legibility` is `clear`, `uncertain` or `illegible`. `box` is `[x0, y0, x1, y1]` in the pixels of that page's normalised image. `fields` gives the text, confidence and box of each cell |
| `warnings` | Notes for the teacher (overlapping photos, a page with no table, rows to check) |
| `sheet_title` | The text above the table header, if any |
| `pages` | PNG bytes of each normalised page, which the boxes refer to |
| `page_info`, `stats` | Per page: size, rotation, skew, rows, timings. Overall: pages, seconds, boxes, mean confidence |

`SheetReadError` (a `ValueError`) carries a message written for the teacher:
an unsupported or empty file, a file over 20 MB, more than 10 pages, or no mark
table found.

The web upload (`POST /api/scan`, see `services/scan.py` and `routers/scan.py`)
calls it in a worker thread, stores the pages, and creates a batch with
`source_type = "ocr_scan"`. Every row keeps `source_page`, `source_box` and
`source_confidence`, so the review screens can show the handwriting next to
what was read.

## The safety rule: never guess

A value is `clear` only when the text is unambiguous and the model's confidence
is at least 0.80. Otherwise it is `uncertain` (a plausible value, to be checked)
or `illegible` (below 0.50, or nothing number-shaped). An illegible marks cell
is left **empty**, so no number is ever invented, and the raw reading always
goes into `note`. In the app a non-empty note becomes a `READING_UNCERTAIN`
issue (stored as `AI_UNCERTAIN`), and the matcher always holds that row for a
person.

Enrollment numbers and names are reported **as written**. Matching them to the
roster is the matcher's job, and it must see the original. The roster is used
only to learn the *shape* of enrollment numbers (length, digits only), never
their values.

## Pipeline

Each module does one step (see the docstrings for details):

1. **`loading`**: file bytes become upright RGB pages. The type comes from the
   magic bytes, not the file name. EXIF orientation is applied (phones store
   pixels sideways). Transparency is flattened onto white. PDFs are rasterised
   at about 200 dpi with PyMuPDF. Limits: 20 MB per file, 10 pages in total.
2. **`normalise`**: the paper's outline is found and warped flat (OpenCV). The
   page is resized to a 2,200 px long side, and small messaging-app pictures
   are enlarged. A text-line probe settles 0/90/180/270 degree orientation and
   the residual skew. Faint ruled lines are erased before reading.
3. **`recognizer`**: RapidOCR (PaddleOCR PP-OCRv6 small detection and
   recognition models run by onnxruntime) returns text boxes with confidences.
   It uses one shared instance under a lock.
4. **`layout`**: the header line (S.No / Enrollment No. / Name / Marks ...)
   fixes the columns. Without a header, columns are named by their content.
   Rows are anchored on the most reliable column (enrollment, else name, else
   serial number), the baseline slope of a photographed page is fitted, and
   every box joins the nearest row line. A value is never pulled from the next
   line.
5. **`fields`**: each cell is cleaned. `AB`/`Absent` means absent. `17.5` and
   `18/40` are understood. A struck-out value merged with its correction
   (`2328` with a maximum of 40) becomes the correction, flagged uncertain.
   Digit look-alikes (`O`/`0`, `l`/`1`) are folded only where a number is
   expected.
6. **`api`**: every marks cell is read a **second time** on its own, and a value
   the two readings disagree on is flagged. Pages from several files are joined
   in order, and rows repeated where two photos overlap are kept once.

## Accuracy on the seven sample sheets

The samples are in `docs/sample-data/paper/`, with the ground truth in
`expected.json`. This is the output of
`python docs/sample-data/paper/check_scan.py --base http://127.0.0.1:8000`
on a fresh stack (scratch databases, no AI key, engine `ocr`). It goes through
the real upload, validation and matching:

| Sample | Rows read | Marks correct | Enrollment exact | Right student | Flagged unclear |
|---|---|---|---|---|---|
| 01 scan: enrollment + name + marks | 25/25 | 25/25 | 25/25 | 25/25 | 0 |
| 02 scan: names only | 20/20 | 20/20 | – | 18/20 (2 held) | 0 |
| 03 phone photo, tilted, stored sideways: enrollment only | 30/30 | 30/30 | 30/30 | 30/30 | 0 |
| 04 one list in two photos (one batch) | 40/40 | 40/40 | 40/40 | 40/40 | 1 |
| 05 messy photo (correction, AB, 17.5, scrawl, 45 > 40, blank, duplicate) | 13/13 | 13/13 | 13/13 | 9/13 (4 held) | 2 |
| 06 printed register PDF with pen marks | 20/20 | 20/20 | 20/20 | 20/20 | 1 |
| 07 phone screenshot: names + marks | 15/15 | 15/15 | – | 15/15 | 0 |

Result: **no wrong matches and nothing unsafe let through.** All 163 rows were
read. Every written enrollment number was exact, and every mark was either read
exactly or, for the illegible and the blank cell, left empty and held. Every row
that is not on its student is *held*, never bound to someone else:

- On 02, `R. Khanna` (initial) and `Harshit R.` (fits two students) wait in
  review with suggestions.
- On 05, the correction 23 to 28 is flagged. The illegible and the blank marks
  are `MARKS_MISSING`, 45 is `MARKS_ABOVE_MAX`, and the second row of the same
  student is `DUPLICATE_ROW`. Approval stays blocked until a person decides.
- Every row has its picture (163/163 snippets).

`backend/test_ocr_engine.py` checks the same samples on the engine alone,
plus a copy of 01 forwarded over WhatsApp (1,280 px, JPEG quality 60, 25/25
rows exact). On the seven samples, 132 of the 133 written names were read with
a similarity of at least 0.85 (the miss is one name on 04).

**Speed.** Reading is CPU-bound, and its speed depends on the page size and
how busy the machine is. On the development laptop (12 logical CPUs), the
engine suite read a page in 5–8 s when the machine was idle (13 s for the two
photos of 04). In the
`check_scan` run above, after hours of other test load, it took 23–35 s per
page (214 s for all 8 pages). A 15-row screenshot takes about 6 s. The first
read in a new process also loads the models (about 2 s).
`GET /api/scan/status` reports a running average of real reads.

## Limits

- **Handwriting quality.** The models read neat print-style handwriting well.
  Joined-up cursive, very faint pencil or heavy crossings-out come back
  `uncertain` or `illegible` and need a person. That is by design, not a
  wrong value.
- **Layout.** The reader expects one table of rows, and a header line helps a
  lot. Every sample has a single table with one marks column. Two class lists
  side by side on one page, or several marks columns per student (Q1, Q2,
  total), have not been tested.
- **Names** are read as written. Matching handles short forms and word order
  but not a different spelling of the same person (the matcher holds those for
  review).
- **Throughput.** Sheets are read one at a time by default (`ocr_max_concurrent`
  1–4). At most 8 uploads queue, each waiting up to 150 s, and beyond that the
  API answers 429.
- **Sizes.** 20 MB per file, 10 files and 10 pages per upload.

## Dependencies

`rapidocr` (3.10.x), `onnxruntime`, `opencv-python-headless`, `PyMuPDF`,
`Pillow`, `numpy`, all in `backend/requirements.txt`. The three ONNX models
(about 32 MB) **ship inside the rapidocr wheel** and are only checksum-checked
at start-up, so nothing is downloaded at run time and CI needs no model cache
beyond pip's. The libraries are imported only when a sheet is read, so the rest
of the app starts without them, and the scan API then answers 503 with
install instructions.

## How to test

```bash
python backend/test_ocr_engine.py      # 275 checks: pure field/layout rules + the 7 samples; no server
python backend/test_paper_scan.py      # 168 checks: the scan API in-process with real OCR (snippets, limits, alias)
python backend/test_name_or_enrollment.py   # 158 checks: name-only / enrollment-only matching

# Through a running backend (any port), scored against expected.json:
python docs/sample-data/paper/check_scan.py --base http://127.0.0.1:8000
python docs/sample-data/paper/check_scan.py --only 05_messy_corrections_photo.jpg
```

`OCR_ONLY=<section>` runs one section of the engine suite. `check_scan.py`
exits 1 on a wrong match, an unsafe pass or a sample that could not be read.
In CI the first two suites run in the `paper-sheets` job and the third in
`backend-unit`.
