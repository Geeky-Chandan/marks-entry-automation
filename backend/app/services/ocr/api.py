"""``read_sheet``: photos / scans / PDFs of a mark sheet -> rows to review.

Pipeline per page (each step lives in its own module):

    loading     file bytes -> upright RGB pages (EXIF applied, PDF rasterised)
    normalise   sheet outline flattened, turned upright, deskewed, size capped
    recognizer  RapidOCR text boxes (offline, CPU)
    layout      header, columns and rows found from the boxes
    fields      each cell cleaned; anything unclear flagged, never guessed
    (api)       each marks cell read a second time on its own; a value the two
                readings disagree on is flagged

Pages from all files are read in order and joined into one row list; rows
that repeat at the seam of two overlapping photos are kept once.

The result keeps the contract of the model-based scan (``ai.extract_sheet``):
``{"rows": [{"enrollment", "name", "marks", "legibility", "note"}],
"warnings": [...], "sheet_title": str}`` and adds, per row, ``confidence``,
``page``, ``box`` and ``fields`` (text, confidence and box of each cell), and
at the top level ``pages`` (the normalised page images as PNG, which the boxes
refer to - for showing a crop of each row next to what was read) and
``stats``. Enrollment numbers and names are reported as written: matching
them to the roster is the matcher's job, and it must see the original.
"""
from __future__ import annotations

import time
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

from . import fields, layout, loading, normalise, recognizer
from .errors import SheetReadError
from .fields import CLEAR, ILLEGIBLE, UNCERTAIN, FieldRead

DEFAULT_OPTIONS: Dict[str, Any] = {
    "max_side": 2200,          # px, long side of a normalised page
    "min_confidence": fields.DEFAULT_MIN_CONFIDENCE,
    "illegible_below": fields.DEFAULT_ILLEGIBLE_BELOW,
    "detect_sheet": True,      # find + flatten the paper in photos
    "fix_orientation": True,   # turn sideways / upside-down pages
    "deskew": True,
    "enlarge_small": True,     # blow up small (messaging-app) photos before OCR
    "remove_rules": True,      # erase faint ruled lines before OCR
    "check_blank_cells": True, # look for ink in marks cells OCR found empty
    "second_read": True,       # read every marks cell again on its own; flag disagreements
    "include_pages": True,     # return the normalised pages as PNG bytes
    "max_pages": loading.MAX_PAGES,
    "max_overlap_rows": 5,     # rows compared at the seam of two photos
}

OFF_LINE = 0.35                # value further than this (in rows) from its row line


# ------------------------------------------------------------------ output

def _union(boxes: Sequence[recognizer.TextBox]) -> Optional[List[float]]:
    if not boxes:
        return None
    return [round(min(b.x0 for b in boxes), 1), round(min(b.y0 for b in boxes), 1),
            round(max(b.x1 for b in boxes), 1), round(max(b.y1 for b in boxes), 1)]


def _pieces(row: layout.TableRow, role: str) -> List[Tuple[str, float]]:
    return [(b.text, b.score) for b in row.cells.get(role, [])]


def _band(table: layout.PageTable, row: layout.TableRow, x0: float, x1: float,
          shape: Tuple[int, int], half: float = 0.5) -> List[float]:
    """The strip of page a row occupies between x0 and x1."""
    h, w = shape
    ys = [row.y_at(x) for x in (x0, x1)]
    y0 = min(ys) - half * table.pitch
    y1 = max(ys) + half * table.pitch
    return [round(max(0.0, x0), 1), round(max(0.0, y0), 1),
            round(min(float(w), x1), 1), round(min(float(h), y1), 1)]


def _cell_has_ink(clean: np.ndarray, rect: Sequence[float], text_h: float) -> bool:
    """Is something written in this cell although OCR found no text there?

    Safety net for the "blank" verdict: a faint scrawl the text detector
    missed must be reported as unreadable, not as "No marks written". Ruled
    lines are already erased from ``clean``; a column rule crossing the whole
    cell from top to bottom, or one running along it, is not writing."""
    x0, y0, x1, y1 = (int(round(v)) for v in rect)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return False
    crop = clean[y0:y1, x0:x1]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    paper = float(np.percentile(gray, 90)) or 1.0
    ink = ((paper - gray) / paper > 0.35).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    ch, cw = crop.shape[:2]
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        spans_height = y == 0 and y + h >= ch
        spans_width = x == 0 and x + w >= cw
        if (spans_height and w < 0.35 * text_h) or (spans_width and h < 0.35 * text_h):
            continue                       # a ruling, not writing
        if h >= 0.3 * text_h and w >= 0.15 * text_h and area >= 0.04 * text_h * text_h:
            return True
    return False


def _second_reads(image: np.ndarray, table: layout.PageTable) -> Dict[int, Tuple[str, float]]:
    """Every marks cell read once more, on its own: {id(row): (text, confidence)}.

    The first reading comes from the whole page with ruled lines erased; this
    one from a crop of the cell on the page as photographed. The two inputs
    differ just enough that a misread rarely repeats itself - a speck taken
    for a decimal point, a 2 taken for a 7 - while a clear mark reads the
    same both times (no disagreement on any sample sheet). One batch per
    page, a fraction of a second."""
    crops, keys = [], []
    h, w = image.shape[:2]
    for row in table.rows:
        cell = row.cells.get("marks")
        if not cell:
            continue
        x0, y0 = min(b.x0 for b in cell), min(b.y0 for b in cell)
        x1, y1 = max(b.x1 for b in cell), max(b.y1 for b in cell)
        pad = 0.35 * max(8.0, y1 - y0)
        crop = image[int(max(0.0, y0 - pad)):int(min(h, y1 + pad)),
                     int(max(0.0, x0 - pad)):int(min(w, x1 + pad))]
        crops.append(crop)
        keys.append(id(row))
    return dict(zip(keys, recognizer.recognise_crops(crops))) if crops else {}


def _compare_second_read(read: FieldRead, second: Optional[Tuple[str, float]],
                         max_marks: Optional[float], opts: Dict[str, Any]) -> None:
    """Flag a marks value the second reading contradicts (the value read
    first is kept; both are named in the note)."""
    if not second or not second[0].strip():
        return
    alt = fields.parse_marks([second], max_marks, opts["min_confidence"], opts["illegible_below"])
    if alt.value in ("", "-"):
        return                       # nothing definite read the second time
    if read.value and alt.value != read.value:
        read.legibility = fields.worst(read.legibility, UNCERTAIN)
        read.note = (read.note + " " if read.note else "") + (
            f"A second look at the cell read '{second[0]}' instead of {read.value}; "
            "check which is right.")
    elif not read.value and read.legibility == ILLEGIBLE:
        read.note = (read.note + " " if read.note else "") + (
            f"(A second look read '{second[0]}'.)")


def _row_record(row: layout.TableRow, table: layout.PageTable, page_index: int,
                clean: Optional[np.ndarray], shape: Tuple[int, int], table_x: Tuple[float, float],
                marks_x: Optional[Tuple[float, float]], text_h: float, max_marks: Optional[float],
                profile: fields.EnrollmentProfile, opts: Dict[str, Any],
                second: Optional[Tuple[str, float]] = None) -> Dict[str, Any]:
    min_conf, floor = opts["min_confidence"], opts["illegible_below"]
    reads: Dict[str, FieldRead] = {
        "enrollment": fields.clean_enrollment(_pieces(row, "enrollment"), profile, min_conf),
        "name": fields.clean_name(_pieces(row, "name"), min_conf),
        "marks": fields.parse_marks(_pieces(row, "marks"), max_marks, min_conf, floor),
    }
    _compare_second_read(reads["marks"], second, max_marks, opts)
    roles = {c.role for c in table.columns}
    notes: List[str] = []
    if not row.cells.get("marks") and marks_x and clean is not None and opts["check_blank_cells"]:
        cell = _band(table, row, marks_x[0], marks_x[1], shape, half=0.38)
        if _cell_has_ink(clean, cell, text_h):
            reads["marks"] = FieldRead(
                value="", legibility=ILLEGIBLE, confidence=0.0,
                note="Something is written in the marks cell but it could not be read; "
                     "nothing was entered.")
    for role, offset in row.offsets.items():
        if role in reads and offset > OFF_LINE and reads[role].value:
            r = reads[role]
            r.legibility = fields.worst(r.legibility, UNCERTAIN)
            r.note = (r.note + " " if r.note else "") + (
                f"The {role} '{r.value}' is written between two lines; check that it "
                "belongs to this student.")
    if not row.anchored:
        missing = [r for r in ("enrollment", "name") if r in roles and not reads[r].value]
        if missing:
            notes.append(f"No {' or '.join(missing)} could be read on this line.")
    for role in ("enrollment", "name", "marks"):
        if reads[role].note and (reads[role].legibility != CLEAR or role == "marks"):
            notes.append(reads[role].note)
    legibility = fields.worst(*(r.legibility for r in reads.values()))
    if notes and legibility == CLEAR and not row.anchored:
        legibility = UNCERTAIN
    used = [r.confidence for k, r in reads.items() if r.value or row.cells.get(k)]
    confidence = min(used) if used else 0.0
    field_out = {}
    for role, read in reads.items():
        box = _union(row.cells.get(role, []))
        if box is None and role == "marks" and marks_x:
            box = _band(table, row, marks_x[0], marks_x[1], shape, half=0.4)
        field_out[role] = {"text": read.value, "confidence": round(read.confidence, 3),
                           "legibility": read.legibility, "box": box, "raw": read.raw}
    band = _band(table, row, table_x[0], table_x[1], shape)
    own = row.rect()
    box = [min(band[0], own[0]), min(band[1], own[1]), max(band[2], own[2]),
           max(band[3], own[3])]
    return {
        "enrollment": reads["enrollment"].value,
        "name": reads["name"].value,
        "marks": reads["marks"].value,
        "legibility": legibility,
        "note": " ".join(n.strip() for n in notes if n.strip()),
        "confidence": round(confidence, 3),
        "page": page_index,
        "box": [round(v, 1) for v in box],
        "fields": field_out,
    }


# ------------------------------------------------------------- page seams

def _same_row(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    if a["marks"] != b["marks"]:
        return False
    if a["enrollment"] and b["enrollment"]:
        return a["enrollment"] == b["enrollment"]
    if a["name"] and b["name"]:
        return SequenceMatcher(None, a["name"].lower(), b["name"].lower()).ratio() >= 0.85
    return False


def _seam_overlap(previous: List[Dict[str, Any]], current: List[Dict[str, Any]],
                  limit: int) -> int:
    """How many leading rows of ``current`` repeat the tail of ``previous``."""
    for k in range(min(limit, len(previous), len(current)), 0, -1):
        if all(_same_row(p, c) for p, c in zip(previous[-k:], current[:k])):
            return k
    return 0


# ------------------------------------------------------------------- main

def _encode_png(img: np.ndarray) -> bytes:
    # Level 1: photos hardly compress further, and it is twice as fast as 3.
    ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    return buf.tobytes() if ok else b""


def read_sheet(files: Sequence[Tuple[str, bytes]], *, max_marks: Optional[float] = None,
               roster: Optional[List[Dict[str, Any]]] = None,
               options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Read every student row from photos / scans / PDFs of a mark sheet.

    ``files``: [(filename, bytes)] in reading order (e.g. page 1, page 2).
    ``max_marks``: the exam maximum; used only to recognise a struck-out value
    merged with its correction ('2328' -> 28) - values above it are still
    reported as read, for the validator to reject.
    ``roster``: [{"enrollment_no", "name"}]; only the *shape* of enrollment
    numbers is learned from it (length, digits only), never the values.
    ``options``: overrides for ``DEFAULT_OPTIONS``.

    Raises ``SheetReadError`` (a ValueError) with a message for the teacher
    when the input cannot be used or holds no mark table.
    """
    opts = {**DEFAULT_OPTIONS, **(options or {})}
    started = time.perf_counter()
    sources = loading.load_files(files, max_side=int(opts["max_side"]),
                                 max_pages=int(opts["max_pages"]))
    profile = fields.EnrollmentProfile.from_roster(roster)
    multi = len(sources) > 1
    rows: List[Dict[str, Any]] = []
    warnings: List[str] = []
    titles: List[str] = []
    pages_png: List[bytes] = []
    page_info: List[Dict[str, Any]] = []
    all_scores: List[float] = []
    box_count = 0
    previous_page_rows: List[Dict[str, Any]] = []

    for index, source in enumerate(sources):
        t0 = time.perf_counter()
        where = (f"Page {index + 1} ('{source.file_name}'"
                 + (f", page {source.page_in_file + 1}" if source.page_in_file else "") + ")")
        page = normalise.normalise_page(
            source.image, int(opts["max_side"]), detect_sheet=bool(opts["detect_sheet"]),
            fix_orientation=bool(opts["fix_orientation"]), deskew=bool(opts["deskew"]),
            enlarge_small=bool(opts["enlarge_small"]))
        image = page.image
        clean = normalise.remove_ruled_lines(image) if opts["remove_rules"] else image
        boxes = recognizer.read_text(clean)
        box_count += len(boxes)
        h, w = image.shape[:2]
        table = layout.analyse_page(boxes, w, h, profile)
        titles.extend(table.title_lines)
        for message in table.warnings:
            warnings.append(f"{where}: {message}" if multi else message)

        page_rows: List[Dict[str, Any]] = []
        if table.rows:
            used = [b for r in table.rows for b in r.boxes()]
            table_x = (min(b.x0 for b in used), max(b.x1 for b in used))
            marks_boxes = [b for r in table.rows for b in r.cells.get("marks", [])]
            marks_x = None
            text_h = layout.median_height(used)
            if marks_boxes:
                marks_x = (float(np.percentile([b.x0 for b in marks_boxes], 10)) - 0.4 * text_h,
                           float(np.percentile([b.x1 for b in marks_boxes], 90)) + 0.4 * text_h)
            second = _second_reads(image, table) if opts["second_read"] else {}
            for row in table.rows:
                page_rows.append(_row_record(row, table, index, clean, (h, w), table_x, marks_x,
                                             text_h, max_marks, profile, opts,
                                             second=second.get(id(row))))
            all_scores.extend(b.score for b in used)
        overlap = _seam_overlap(previous_page_rows, page_rows, int(opts["max_overlap_rows"]))
        if overlap:
            warnings.append(f"{where}: the first {overlap} row(s) repeat the end of the "
                            "previous page (the photos overlap) and were read once.")
            page_rows = page_rows[overlap:]
        rows.extend(page_rows)
        if page_rows or table.rows:
            previous_page_rows = page_rows or previous_page_rows
        elif multi:
            warnings.append(f"{where}: no mark table was found on this page; it was skipped.")
        if opts["include_pages"]:
            pages_png.append(_encode_png(image))
        page_info.append({"file": source.file_name, "page_in_file": source.page_in_file,
                          "size": [w, h], "steps": page.steps, "rotation": page.rotation,
                          "skew": round(page.skew, 2), "header_found": table.header_found,
                          "rows": len(page_rows), "boxes": len(boxes),
                          "seconds": round(time.perf_counter() - t0, 2)})

    if not rows:
        raise SheetReadError(
            "No mark table could be found in the upload. Make sure the photo shows the whole "
            "sheet, flat, in focus and well lit, with columns such as Enrollment No. / Name "
            "and Marks.")
    flagged = sum(1 for r in rows if r["legibility"] != CLEAR)
    if flagged:
        warnings.append(f"{flagged} of {len(rows)} rows have unclear entries and need checking "
                        "against the paper.")
    seconds = time.perf_counter() - started
    return {
        "rows": rows,
        "warnings": warnings,
        "sheet_title": titles[0] if titles else "",
        "pages": pages_png,
        "page_info": page_info,
        "stats": {
            "pages": len(sources),
            "seconds": round(seconds, 2),
            "seconds_per_page": [p["seconds"] for p in page_info],
            "boxes": box_count,
            "rows": len(rows),
            "flagged_rows": flagged,
            "mean_confidence": round(float(np.mean(all_scores)), 3) if all_scores else 0.0,
        },
    }
