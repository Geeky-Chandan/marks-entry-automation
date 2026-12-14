# Paper mark-sheet samples

Test inputs for the **paper-sheet upload** (`POST /api/scan`): photos, scans and a
screenshot of handwritten or typed IA1 mark lists for ARO373, drawn from the real class
roster. The server reads them with its free offline OCR engine (RapidOCR / PaddleOCR
models on the CPU: no key, no network). `expected.json` records exactly what is written
on every sheet, so a scan can be scored row by row.

| File | What it tests |
|---|---|
| `01_enrollment_name_marks_scan.jpg` | Clean flatbed scan: enrollment, name and marks (25 rows) |
| `02_names_only_scan.jpg` | No enrollment column: match by name, including "Kr." for Kumar, "R. Khanna", and the ambiguous "Harshit R." (Rana or Rawat?) (20 rows) |
| `03_enrollment_only_phone_photo.jpg` | Phone photo at an angle with a shadow, 8.3 MB, stored sideways with an EXIF rotation tag; enrollment and marks only (30 rows) |
| `04_two_photos_page1.jpg` + `page2.jpg` | One class list photographed in two parts, uploaded together as one sheet (40 rows) |
| `05_messy_corrections_photo.jpg` | Struck-out 23 corrected to 28, AB, 17.5, an illegible scrawl, 45 out of 40, a blank cell, a duplicate student (13 rows) |
| `06_printed_register_scan.pdf` | Printed award list with marks filled in by pen, scanned to PDF (20 rows) |
| `07_typed_list_screenshot.png` | Phone screenshot of a typed list: names and marks only (15 rows) |

## Regenerate

```
python docs/sample-data/paper/generate_paper_samples.py
```

The output is deterministic (fixed seed). It needs Pillow and numpy, and uses the
handwriting fonts that ship with Windows; pass `--font-dir` elsewhere.

## Score a scan

```
python docs/sample-data/paper/check_scan.py --base http://127.0.0.1:8000
python docs/sample-data/paper/check_scan.py --only 05_messy_corrections_photo.jpg
```

This uploads each sample to `POST /api/scan` - the two photos of 04 together in one
request, in page order, as a teacher would send them - validates and matches the batch it
creates, and reports, per sheet: rows read, marks read correctly, enrollment numbers read
exactly, rows placed on the right student, rows flagged as unclear, rows with a picture of
the paper (the snippet shown next to each row in review), and any row that should have
been held for review (illegible, ambiguous, out of range, duplicate) but was not. It exits
non-zero on a wrong match, an unsafe pass or a sample the server could not read.

No AI key is needed. Reading takes from about 6 s to half a minute per page on a laptop
CPU, depending on the page and the load, and the full set is 8 pages; `GET /api/scan/status` reports the typical time on that server. The batches
are validated and matched but never approved, and can be deleted from the UI.

The engine itself is scored without a server by `backend/test_ocr_engine.py` (row-by-row
accuracy on these samples), and the upload API by `backend/test_paper_scan.py`.
