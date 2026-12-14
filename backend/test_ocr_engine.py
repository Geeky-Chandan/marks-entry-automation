"""Offline OCR engine: unit tests and sample-sheet accuracy (no server, no network).

    python backend/test_ocr_engine.py

Part 1 checks the pure pieces (marks parsing, enrollment / name cleanup,
header detection, row grouping on synthetic boxes, page rotation, PDF input,
error messages). Part 2 reads every sample in docs/sample-data/paper/ with
``read_sheet`` and scores it against expected.json:

* rows read == rows expected (04 is one combined read of both photos, in order)
* enrollment numbers exact on >= 95% of rows where one is written
* marks exact on >= 95% of normal rows, and no row ever carries another
  row's marks
* >= 90% of written names read with similarity >= 0.85
* the messy sheet 05: correction -> 28 (uncertain), AB, 17.5, illegible ->
  '' (illegible), blank -> '', 45 reported as read

Every check prints PASS or FAIL; an accuracy table is printed at the end and
the exit code is 1 if anything failed. OCR_ONLY=name1,name2 runs just those
sections (debugging aid).
"""
import io
import json
import os
import sys
import threading
import time
import traceback
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SAMPLES = HERE.parent / "docs" / "sample-data" / "paper"
ROSTER_CSV = HERE.parent / "docs" / "sample-data" / "students_seed.csv"

from app.services.ocr import SheetReadError, read_sheet  # noqa: E402
from app.services.ocr import fields, layout, loading, normalise, recognizer  # noqa: E402
from app.services.ocr.recognizer import TextBox  # noqa: E402

RESULTS = {"pass": 0, "fail": 0}
ACCURACY = []        # rows for the final table
TIMINGS = {}


def check(label: str, condition) -> bool:
    ok = bool(condition)
    RESULTS["pass" if ok else "fail"] += 1
    print(("PASS " if ok else "FAIL ") + label, flush=True)
    return ok


def section(fn):
    """Run a group of checks; an unexpected exception is one FAIL, not a crash."""
    only = os.environ.get("OCR_ONLY", "")
    if only and fn.__name__ not in only.split(","):
        return fn
    print(f"--- {fn.__name__}", flush=True)
    try:
        fn()
    except Exception:  # noqa: BLE001
        check(f"{fn.__name__} raised\n{traceback.format_exc()}", False)
    return fn


def load_roster():
    import csv
    with ROSTER_CSV.open(encoding="utf-8") as fh:
        return [{"enrollment_no": r["enrollment_no"], "name": r["name"]} for r in csv.DictReader(fh)]


def box(text, x0, y0, x1, y1, score=0.99, slope=0.0):
    """A text box; with ``slope`` the quad is tilted like OCR quads of a
    tilted line (y0/y1 are then the top/bottom at x0)."""
    dy = slope * (x1 - x0)
    quad = np.array([[x0, y0], [x1, y0 + dy], [x1, y1 + dy], [x0, y1]], dtype=np.float32)
    return TextBox(text=text, score=score, quad=quad)


def similar(a: str, b: str) -> float:
    norm = lambda s: " ".join(s.lower().replace(".", ". ").split())
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def image_bytes(img: Image.Image, fmt="PNG", **kw) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **kw)
    return buf.getvalue()


# ======================================================== part 1: units

def marks(text_or_pieces, max_marks=40, **kw):
    pieces = text_or_pieces if isinstance(text_or_pieces, list) else [(text_or_pieces, 0.99)]
    return fields.parse_marks(pieces, max_marks, **kw)


@section
def test_marks_parsing():
    for raw, want in [("28", "28"), ("17.5", "17.5"), ("17·5", "17.5"), ("17,5", "17.5"),
                      ("32/40", "32"), ("32 / 40", "32"), ("32 out of 40", "32"), ("08", "8"),
                      ("0", "0"), ("40", "40"), ("17½", "17.5")]:
        r = marks(raw)
        check(f"marks {raw!r} -> {want!r} clear", r.value == want and r.legibility == "clear")
    for raw in ("AB", "Absent", "ab", "Abs", "A.B."):
        r = marks(raw)
        check(f"marks {raw!r} -> 'AB' (absent)", r.value == "AB" and r.legibility == "clear")
    check("'A' and 'B' read as two boxes -> 'AB' clear",
          marks([("A", 0.95), ("B", 0.95)]).value == "AB"
          and marks([("A", 0.95), ("B", 0.95)]).legibility == "clear")
    for pieces in ([("17", 0.95), ("½", 0.9)], [("17", 0.95), (".5", 0.9)],
                   [("17.", 0.95), ("5", 0.9)]):
        r = marks(pieces)
        check(f"half written apart {pieces} -> 17.5 clear",
              r.value == "17.5" and r.legibility == "clear")
    for raw in ("3.3", "2.0", "17.25"):
        r = marks(raw)
        check(f"'{raw}': a fraction other than .5 is kept as read but flagged",
              r.value == raw and r.legibility == "uncertain" and "decimal point" in r.note)
    missed_point = marks("175")
    check("'175' (max 40) -> reported as read, flagged, note offers 17.5",
          missed_point.value == "175" and missed_point.legibility == "uncertain"
          and "17.5" in missed_point.note)
    lone_a = marks("A")
    check("marks 'A' -> 'AB', flagged (a hand-written 4 can look like A)",
          lone_a.value == "AB" and lone_a.legibility == "uncertain" and "'A'" in lone_a.note)
    for raw, want in (("(28)", "28"), ("28|", "28"), ("-28", "28")):
        r = marks(raw)
        check(f"marks {raw!r} -> {want}, flagged because characters were dropped",
              r.value == want and r.legibility == "uncertain" and raw in r.note)
    check("marks '28.' (trailing full stop) -> 28 clear",
          marks("28.").value == "28" and marks("28.").legibility == "clear")
    other_total = marks("17/20")
    check("'17/20' on a paper out of 40 -> 17 as written, flagged",
          other_total.value == "17" and other_total.legibility == "uncertain"
          and "20" in other_total.note)
    r = marks([("32", 0.98), ("/40", 0.95)])
    check("'32' + '/40' as two pieces -> 32", r.value == "32" and r.legibility == "clear")
    blank = marks([])
    check("blank cell -> '' clear with 'No marks written'",
          blank.value == "" and blank.legibility == "clear" and "No marks written" in blank.note)
    merged = marks([("2328", 0.95)])
    check("merged '2328' (max 40) -> last value 28, uncertain",
          merged.value == "28" and merged.legibility == "uncertain")
    check("merged note explains the strike-out", "struck out" in merged.note and "23" in merged.note)
    two = marks([("23", 0.9), ("28", 0.97)])
    check("two numbers in one cell -> the last (28), uncertain",
          two.value == "28" and two.legibility == "uncertain")
    junk_and_value = marks([("Ez", 0.6), ("28", 0.97)])
    check("crossed-out scrawl + 28 -> 28, uncertain",
          junk_and_value.value == "28" and junk_and_value.legibility == "uncertain")
    faint_scrawl = marks([("Ez", 0.41), ("28", 0.97)])
    check("an unreadable struck-out value does not hide the clear correction",
          faint_scrawl.value == "28" and faint_scrawl.legibility == "uncertain"
          and "struck" in faint_scrawl.note)
    over = marks("45")
    check("45 above max 40 is reported as read (not clamped)",
          over.value == "45" and over.legibility == "clear")
    scrawl = marks([("52h", 0.55)])
    check("junk '52h' -> '' illegible, raw text kept in the note",
          scrawl.value == "" and scrawl.legibility == "illegible" and "52h" in scrawl.note)
    low = marks([("28", 0.62)])
    check("plausible number at low confidence -> kept, uncertain",
          low.value == "28" and low.legibility == "uncertain")
    very_low = marks([("28", 0.3)])
    check("number at very low confidence -> '' illegible",
          very_low.value == "" and very_low.legibility == "illegible")
    check("threshold is configurable",
          marks([("28", 0.85)], min_confidence=0.9).legibility == "uncertain"
          and marks([("28", 0.85)]).legibility == "clear")
    letters = marks("2O")
    check("'2O' -> 20 with letters-as-digits flagged", letters.value == "20"
          and letters.legibility == "uncertain")
    impossible = marks("9999")
    check("'9999' (no plausible split) -> '' illegible", impossible.value == ""
          and impossible.legibility == "illegible")
    ambiguous = marks("1234", max_marks=100)
    check("'1234' (max 100: 1|234 no, 12|34 yes, 123|4 no) -> 34",
          ambiguous.value == "34" and ambiguous.legibility == "uncertain")
    check("no max_marks: '2328' is not split", marks("2328", max_marks=None).value == "")
    dash = marks("-")
    check("lone dash -> '-' uncertain (absent?)", dash.value == "-" and dash.legibility == "uncertain")


@section
def test_enrollment_cleanup():
    profile = fields.EnrollmentProfile.from_roster(load_roster())
    check("roster profile: 11 digits", profile.typical_length == 11 and profile.digits_only)
    cases = [("00119051724", "00119051724"), ("O0119051724", "00119051724"),
             ("001 1905 1724", "00119051724"), ("001-19051-724", "00119051724"),
             ("l3119O51724", "13119051724"), ("S0119051724", "50119051724"),
             ("0B119051724", "08119051724"), ("0Z119051724", "02119051724"),
             ("|3119051724", "13119051724")]
    for raw, want in cases:
        r = fields.clean_enrollment([(raw, 0.97)], profile)
        check(f"enrollment {raw!r} -> {want}", r.value == want and r.legibility == "clear")
    short = fields.clean_enrollment([("0011905172", 0.99)], profile)
    check("10-digit read of an 11-digit class -> uncertain, not padded",
          short.value == "0011905172" and short.legibility == "uncertain")
    low = fields.clean_enrollment([("00119051724", 0.5)], profile)
    check("low-confidence enrollment -> uncertain", low.legibility == "uncertain")
    check("enrollment-shaped: 11 digits", fields.looks_like_enrollment("05319051724", profile))
    check("enrollment-shaped: with O for 0", fields.looks_like_enrollment("O5319O51724", profile))
    check("not enrollment-shaped: a mark", not fields.looks_like_enrollment("28", profile))
    check("not enrollment-shaped: a name", not fields.looks_like_enrollment("Bhavya Jain", profile))
    check("not enrollment-shaped: a date", not fields.looks_like_enrollment("08/12/2026", profile))
    alnum = fields.EnrollmentProfile.from_roster([{"enrollment_no": "2K21/CO/123"},
                                                  {"enrollment_no": "2K21/CO/124"}])
    r = fields.clean_enrollment([("2K21/CO/125", 0.95)], alnum)
    check("alphanumeric roster: letters and '/' kept as written",
          r.value == "2K21/CO/125" and r.legibility == "clear")
    no_roster = fields.clean_enrollment([("05319O51724", 0.95)])
    check("without a roster, digit-shaped tokens still get O->0", no_roster.value == "05319051724")


@section
def test_name_cleanup():
    for pieces, want in [([("Rahul Kr.", 0.98)], "Rahul Kr."), ([("R. Khanna", 0.97)], "R. Khanna"),
                         ([("12. Bhavya Jain", 0.97)], "Bhavya Jain"),
                         ([("Arun Singh", 0.99), ("Negi", 0.98)], "Arun Singh Negi"),
                         ([("| Vansh |", 0.95)], "Vansh"), ([("Harshit R.", 0.97)], "Harshit R.")]:
        r = fields.clean_name(pieces)
        check(f"name {pieces[0][0]!r}.. -> {want!r}", r.value == want and r.legibility == "clear")
    r = fields.clean_name([("Pria Ydav", 0.6)])
    check("low-confidence name -> uncertain, kept as read", r.value == "Pria Ydav"
          and r.legibility == "uncertain")
    check("name-like", fields.looks_like_name("Kundan Kr.") and not fields.looks_like_name("28"))


@section
def test_header_detection():
    for text, role in [("S.No", "sno"), ("S·No", "sno"), ("Sr. No.", "sno"), ("Enrollment No.", "enrollment"),
                       ("Enrolment No", "enrollment"), ("Enroll No", "enrollment"),
                       ("Roll No.", "enrollment"), ("Reg. No.", "enrollment"),
                       ("Registration Number", "enrollment"), ("Name", "name"), ("Narne", "name"),
                       ("Student Name", "name"), ("Name of Candidate", "name"),
                       ("Candidate", "name"), ("Marks", "marks"), ("Marks /40", "marks"),
                       ("Marks Obtained", "marks"), ("Score", "marks"), ("Total", "marks"),
                       ("Enrollrnent No.", "enrollment")]:
        check(f"header label {text!r} -> {role}", fields.header_role(text) == role)
    for text in ("Sem 5", "Date: 08/12/2026", "ARO373", "Section A", "Bhavya Jain", "28"):
        check(f"not a header label: {text!r}", fields.header_role(text) is None)
    spans = fields.header_roles_in("S.No Enrollment No.")
    check("one box naming two columns is split", [s[0] for s in spans] == ["sno", "enrollment"])
    # A title line mentioning 'Max Marks' must not be taken for the header.
    lines = [[box("Max Marks: 40", 180, 160, 450, 200), box("Sem 5", 500, 160, 620, 200)],
             [box("S.No", 170, 500, 250, 540), box("Enrollment No.", 280, 500, 510, 540),
              box("Name", 680, 500, 790, 540), box("Marks", 1310, 500, 1420, 540)]]
    header = layout.find_header(lines, 0.0)
    check("header line found", header is not None and len(header.anchors) == 4)
    check("header roles in order", header and [a[0] for a in header.anchors]
          == ["sno", "enrollment", "name", "marks"])


NAMES = ["Bhavya Jain", "Kaushal Kumar", "Utpal", "Jayant Banati", "Himanshu Kumar",
         "Deepesh Saharan", "Shrey Methi", "Harshit Rana", "Navneet Patidar", "Ayush Giri",
         "Ashish Mishra", "Divya Tewari"]


def synthetic_sheet(slope=0.0, pitch=60.0, blank_rows=(), missing_enrollment=(), n=12,
                    slope_bottom=None):
    """Boxes of a 4-column sheet, rows tilted by ``slope`` (dy/dx). With
    ``slope_bottom`` the slope changes row by row down to that value, like
    a photo taken at an angle (keystone)."""
    boxes = [box(label, x0, 440 + slope * x0, x1, 480 + slope * x0, slope=slope)
             for label, x0, x1 in (("S.No", 170, 250), ("Enrollment No.", 280, 510),
                                   ("Name", 680, 790), ("Marks", 1310, 1420))]
    truth = []
    for i in range(n):
        y = 520 + i * pitch
        row_slope = slope if slope_bottom is None else \
            slope + (slope_bottom - slope) * i / max(1, n - 1)
        tilt = lambda x, y=y, s=row_slope: y + s * x
        slope_i = row_slope
        enr = f"{i + 1:03d}19051724"
        mark = str(10 + i)
        boxes.append(box(str(i + 1), 165, tilt(165) - 20, 200, tilt(165) + 20, slope=slope_i))
        if i not in missing_enrollment:
            boxes.append(box(enr, 280, tilt(280) - 20, 505, tilt(280) + 20, slope=slope_i))
        boxes.append(box(NAMES[i], 680, tilt(680) - 20, 900, tilt(680) + 20, slope=slope_i))
        if i not in blank_rows:
            boxes.append(box(mark, 1310, tilt(1310) - 22, 1370, tilt(1310) + 22, slope=slope_i))
        truth.append((enr if i not in missing_enrollment else "", NAMES[i],
                      "" if i in blank_rows else mark))
    return boxes, truth


def table_rows(table):
    out = []
    for r in table.rows:
        get = lambda role: " ".join(b.text for b in r.cells.get(role, []))
        out.append((get("enrollment"), get("name"), get("marks")))
    return out


@section
def test_row_grouping():
    profile = fields.EnrollmentProfile.from_roster(load_roster())
    boxes, truth = synthetic_sheet()
    table = layout.analyse_page(boxes, 1600, 2200, profile)
    check("level sheet: header + 12 rows", table.header_found and len(table.rows) == 12)
    check("level sheet: every cell on its own row", table_rows(table) == truth)
    # Skew: over 1000 px of width a 0.04 slope moves the marks 40 px - two
    # thirds of a row. Nearest-y grouping without a slope would misplace them.
    boxes, truth = synthetic_sheet(slope=0.04)
    table = layout.analyse_page(boxes, 1600, 2600, profile)
    check("skewed sheet (2.3 deg): 12 rows", len(table.rows) == 12)
    check("skewed sheet: marks stay on their own rows", table_rows(table) == truth)
    check("skewed sheet: slope recovered", abs(table.slope - 0.04) < 0.01)
    boxes, truth = synthetic_sheet(slope=-0.03)
    table = layout.analyse_page(boxes, 1600, 2600, profile)
    check("skewed the other way: marks stay on their own rows", table_rows(table) == truth)
    # Keystone: the slope runs from 0.06 at the top to -0.02 at the bottom, so
    # no single page slope keeps the far-right marks within half a row of
    # their anchors at both ends; the per-row slope refinement must.
    boxes, truth = synthetic_sheet(slope=0.06, slope_bottom=-0.02)
    table = layout.analyse_page(boxes, 1600, 2600, profile)
    check("keystone (slope 0.06 -> -0.02 down the page): marks stay on their own rows",
          table_rows(table) == truth)
    # The headings written again half-way down the page are not a student.
    boxes, truth = synthetic_sheet()
    for b in boxes:
        if b.cy > 520 + 5.5 * 60:
            b.quad[:, 1] += 60
    boxes += [box(label, x0, 520 + 6 * 60 - 20, x1, 520 + 6 * 60 + 20)
              for label, x0, x1 in (("S.No", 170, 250), ("Enrollment No.", 280, 510),
                                    ("Name", 680, 790), ("Marks", 1310, 1420))]
    table = layout.analyse_page(boxes, 1600, 2600, profile)
    check("headings repeated half-way down the page are skipped",
          table_rows(table) == truth)
    boxes, truth = synthetic_sheet(blank_rows=(3, 4, 9))
    table = layout.analyse_page(boxes, 1600, 2200, profile)
    check("blank marks cells stay blank (nothing pulled up from below)",
          table_rows(table) == truth)
    boxes, truth = synthetic_sheet(missing_enrollment=(5,))
    table = layout.analyse_page(boxes, 1600, 2200, profile)
    rows = table_rows(table)
    check("row whose enrollment was not read is still one row with its own marks",
          len(rows) == 12 and rows[5] == truth[5])
    used = [id(b) for r in table.rows for b in r.boxes()]
    check("no box is used twice", len(used) == len(set(used)))
    # A box that OCR merged across the enrollment and name columns is split.
    merged = [box("S.No", 170, 440, 250, 480), box("Enrollment No.", 280, 440, 510, 480),
              box("Name", 680, 440, 790, 480), box("Marks", 1310, 440, 1420, 480)]
    for i in range(4):
        y = 520 + 60 * i
        merged.append(box(f"{i + 1:03d}19051724", 280, y - 20, 505, y + 20))
        merged.append(box(f"Name{chr(65 + i)} {20 + i}", 680, y - 20, 1380, y + 20))
    table = layout.analyse_page(merged, 1600, 2200, profile)
    check("box straddling name and marks columns is split between them",
          [r[1:] for r in table_rows(table)] == [(f"Name{chr(65 + i)}", str(20 + i)) for i in range(4)])


@section
def test_second_read():
    """A marks value the second, cell-by-cell reading contradicts is flagged."""
    from app.services.ocr import api
    profile = fields.EnrollmentProfile.from_roster(load_roster())
    boxes, _ = synthetic_sheet()
    for b in boxes:
        if b.text == "12":
            b.text = "1.2"                       # a speck read as a decimal point
    table = layout.analyse_page(boxes, 1600, 2600, profile)
    row = table.rows[2]
    opts = dict(api.DEFAULT_OPTIONS)
    args = (row, table, 0, None, (2600, 1600), (0.0, 1600.0), None, 40.0, 40, profile, opts)
    agree = api._row_record(*args, second=("1.2", 0.97))
    disagree = api._row_record(*args, second=("12", 0.99))
    unreadable = api._row_record(*args, second=("~", 0.2))
    check("second read agrees -> no extra note", "second look" not in agree["note"])
    check("second read '12' vs first '1.2' -> first kept, flagged, both named",
          disagree["marks"] == "1.2" and disagree["legibility"] == "uncertain"
          and "'12'" in disagree["note"] and "1.2" in disagree["note"])
    check("an unreadable second read is no evidence either way",
          "second look" not in unreadable["note"])


@section
def test_layout_without_header():
    profile = fields.EnrollmentProfile.from_roster(load_roster())
    boxes, truth = synthetic_sheet(n=10)
    body = [b for b in boxes if b.text not in ("S.No", "Enrollment No.", "Name", "Marks")]
    body.append(box("IA1 marks - Section A", 170, 300, 900, 345))
    table = layout.analyse_page(body, 1600, 2200, profile)
    check("no header: columns recognised from content",
          [c.role for c in table.columns] == ["sno", "enrollment", "name", "marks"])
    check("no header: 10 rows, cells right", table_rows(table) == truth)
    check("no header: title line kept", table.title_lines[:1] == ["IA1 marks - Section A"])
    check("no header: warning says columns were inferred", any("headings" in w for w in table.warnings))
    names_only = [b for b in body if not fields.looks_like_enrollment(b.text, profile)]
    table = layout.analyse_page(names_only, 1600, 2200, profile)
    check("no header, names + marks only: anchored on names",
          table.anchor_role == "name" and [r[1:] for r in table_rows(table)] == [t[1:] for t in truth])


@section
def test_rotation_handling():
    profile = fields.EnrollmentProfile.from_roster(load_roster())
    base = Image.open(SAMPLES / "01_enrollment_name_marks_scan.jpg").convert("RGB")
    base = base.resize((base.width // 2 * 2 * 7 // 10, base.height * 7 // 10))
    upright = normalise.normalise_page(np.asarray(base), 1600)
    check("upright scan is left as is", upright.rotation == 0)
    for transpose, label, want in [(Image.ROTATE_90, "turned 90 (counter-clockwise)", 270),
                                   (Image.ROTATE_180, "upside down", 180),
                                   (Image.ROTATE_270, "turned 90 (clockwise)", 90)]:
        page = normalise.normalise_page(np.asarray(base.transpose(transpose)), 1600)
        h, w = page.image.shape[:2]
        check(f"{label}: corrected by {want} degrees, page upright (portrait)",
              page.rotation == want and h > w)
    # EXIF orientation is applied on load (phones store pixels sideways).
    exif = Image.Exif()
    exif[0x0112] = 6
    stored = base.transpose(Image.ROTATE_90)
    data = image_bytes(stored, "JPEG", exif=exif.tobytes(), quality=85)
    page = loading.load_files([("sideways.jpg", data)])[0]
    check("EXIF orientation 6 applied on load", page.image.shape[:2] == (base.height, base.width))
    # Small skew is measured and removed.
    tilted = base.rotate(2.0, resample=Image.BICUBIC, expand=True, fillcolor=(250, 250, 248))
    page = normalise.normalise_page(np.asarray(tilted), 1600)
    check(f"2 degree skew corrected (measured {page.skew:.2f})", 1.4 <= abs(page.skew) <= 2.6)
    small = base.resize((base.width * 900 // base.height, 900))
    page = normalise.normalise_page(np.asarray(small), 2200)
    check("a small picture is enlarged to the working size",
          max(page.image.shape[:2]) == 2200 and any("enlarged" in s for s in page.steps))
    page = normalise.normalise_page(np.asarray(small), 2200, enlarge_small=False)
    check("enlarging can be switched off", max(page.image.shape[:2]) == 900)
    _ = profile


@section
def test_pdf_and_formats():
    import pymupdf
    img = Image.open(SAMPLES / "07_typed_list_screenshot.png").convert("RGB")
    doc = pymupdf.open()
    for _ in range(2):
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=image_bytes(img, "JPEG", quality=85))
    pdf = doc.tobytes()
    pages = loading.load_files([("two.pdf", pdf)])
    check("PDF: two pages rasterised", len(pages) == 2 and pages[1].page_in_file == 1)
    check("PDF: ~200 dpi, long side capped", max(pages[0].image.shape[:2]) <= 2200
          and max(pages[0].image.shape[:2]) >= 1500)
    rgba = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
    page = loading.load_files([("clear.png", image_bytes(rgba))])[0]
    check("transparent PNG flattened onto white", int(page.image.mean()) == 255)
    for fmt, name in (("WEBP", "a.webp"), ("BMP", "a.bmp"), ("TIFF", "a.tiff")):
        pages = loading.load_files([(name, image_bytes(img.resize((540, 1170)), fmt))])
        check(f"{fmt} loads", len(pages) == 1 and pages[0].image.shape[2] == 3)
    pages = loading.load_files([("noext", image_bytes(img.resize((540, 1170)), "JPEG"))])
    check("type decided from bytes, not the file name", len(pages) == 1)
    # Pixel limits, scaled down: Pillow warns above MAX_IMAGE_PIXELS. A JPEG
    # that large is still read (decoded shrunk, like a 108 MP phone photo);
    # a PNG that large is refused with a message.
    limit = Image.MAX_IMAGE_PIXELS
    big = img.resize((1200, 2600))
    try:
        Image.MAX_IMAGE_PIXELS = 2_000_000
        pages = loading.load_files([("huge.jpg", image_bytes(big, "JPEG"))], max_side=600)
        check("very large JPEG is decoded shrunk, not refused",
              len(pages) == 1 and max(pages[0].image.shape[:2]) < 2600)
        try:
            loading.load_files([("huge.png", image_bytes(big, "PNG"))])
            check("very large PNG is refused", False)
        except SheetReadError as exc:
            check("very large PNG is refused with a message", "too many pixels" in str(exc))
    finally:
        Image.MAX_IMAGE_PIXELS = limit


def expect_error(label, files, needle, **kw):
    try:
        read_sheet(files, **kw)
    except SheetReadError as exc:
        msg = str(exc)
        check(f"{label}: SheetReadError ({msg[:70]}...)", needle.lower() in msg.lower())
        check(f"{label}: is a ValueError", isinstance(exc, ValueError))
        return
    except Exception as exc:  # noqa: BLE001
        check(f"{label}: wrong exception {exc!r}", False)
        return
    check(f"{label}: no error raised", False)


@section
def test_error_messages():
    import pymupdf
    expect_error("no files", [], "no file")
    expect_error("empty file", [("sheet.jpg", b"")], "empty")
    expect_error("text file", [("marks.txt", b"Name,Marks\nA,1\n")], "not a supported file")
    expect_error("HEIC photo", [("IMG_1.HEIC", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)], "HEIC")
    expect_error("over 20 MB", [("big.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * (20 * 1024 * 1024 + 10))],
                 "20 MB")
    expect_error("damaged JPEG", [("bad.jpg", b"\xff\xd8\xff\xe0" + b"\x13" * 500)], "could not")
    doc = pymupdf.open()
    for _ in range(11):
        doc.new_page()
    expect_error("11-page PDF", [("long.pdf", doc.tobytes())], "at most 10")
    blank = image_bytes(Image.new("RGB", (800, 1100), (250, 250, 250)))
    expect_error("eleven photos", [(f"p{i}.png", blank) for i in range(11)], "at most 10")
    expect_error("blank page", [("blank.png", blank)], "No mark table")
    photo = Image.new("RGB", (900, 600), (90, 120, 60))
    from PIL import ImageDraw
    ImageDraw.Draw(photo).text((40, 40), "Holiday photo", fill=(255, 255, 255))
    expect_error("photo without a table", [("cat.png", image_bytes(photo))], "No mark table")
    enc = pymupdf.open()
    enc.new_page()
    secret = enc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    expect_error("password-protected PDF", [("locked.pdf", secret)], "password")


@section
def test_thread_safety():
    img = np.full((120, 600, 3), 255, np.uint8)
    import cv2
    cv2.putText(img, "Marks 28", (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 4)
    results, errors = [], []

    def work():
        try:
            results.append(" ".join(b.text for b in recognizer.read_text(img)))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=work) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("4 threads share one engine without errors", not errors and len(results) == 4)
    check("concurrent reads agree", len(set(results)) == 1 and "28" in results[0])
    check("one process-wide engine", recognizer.get_engine() is recognizer.get_engine())


# ================================================ part 2: sample accuracy

SPECIAL = {"corrected", "absent", "half", "illegible", "over_max", "blank"}


def expected_read(row) -> str:
    case = row.get("case")
    if case == "absent":
        return "AB"
    if case in ("illegible", "blank"):
        return ""
    if case == "corrected":
        return "28"
    return row["written"]


def align(read_rows, expected_rows):
    """Pair read rows with expected rows in order (dynamic programming, so a
    missing or extra row does not shift every later comparison)."""
    def score(r, e):
        s = 0.0
        if r["enrollment"] and r["enrollment"] == e["enrollment"]:
            s += 2
        written = e.get("written_name") or e["name"]
        if r["name"] and similar(r["name"], written) >= 0.7:
            s += 1
        if r["marks"] == expected_read(e):
            s += 0.5
        return s
    n, m = len(read_rows), len(expected_rows)
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i][j] = max(dp[i + 1][j], dp[i][j + 1],
                           dp[i + 1][j + 1] + score(read_rows[i], expected_rows[j]) + 0.01)
    pairs, i, j = [], 0, 0
    while i < n and j < m:
        if dp[i][j] == dp[i + 1][j + 1] + score(read_rows[i], expected_rows[j]) + 0.01:
            pairs.append((read_rows[i], expected_rows[j]))
            i, j = i + 1, j + 1
        elif dp[i][j] == dp[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairs


def read_sample(key, roster, max_marks):
    names = [part.strip() for part in key.split("+")]
    files = [(name, (SAMPLES / name).read_bytes()) for name in names]
    started = time.perf_counter()
    result = read_sheet(files, max_marks=max_marks, roster=roster)
    TIMINGS[key] = (time.perf_counter() - started, len(names), result["stats"])
    return result


def check_contract(key, result):
    rows = result["rows"]
    ok = all(isinstance(r[k], str) for r in rows for k in ("enrollment", "name", "marks", "note"))
    ok &= all(r["legibility"] in ("clear", "uncertain", "illegible") for r in rows)
    ok &= all(0.0 <= r["confidence"] <= 1.0 for r in rows)
    ok &= all(set(r["fields"]) == {"enrollment", "name", "marks"} for r in rows)
    ok &= all({"text", "confidence", "box"} <= set(f) for r in rows for f in r["fields"].values())
    check(f"{key}: rows follow the contract (+confidence, page, box, fields)", ok)
    check(f"{key}: warnings is a list of str, sheet_title is str",
          isinstance(result["warnings"], list) and isinstance(result["sheet_title"], str))
    pages = result["pages"]
    check(f"{key}: one PNG per page", len(pages) == result["stats"]["pages"]
          and all(p[:8] == b"\x89PNG\r\n\x1a\n" for p in pages))
    sizes = [Image.open(io.BytesIO(p)).size for p in pages]
    inside = all(0 <= r["page"] < len(pages)
                 and 0 <= r["box"][0] < r["box"][2] <= sizes[r["page"]][0] + 1
                 and 0 <= r["box"][1] < r["box"][3] <= sizes[r["page"]][1] + 1 for r in rows)
    check(f"{key}: every row box lies inside its page image", inside)
    stats = result["stats"]
    check(f"{key}: stats has pages/seconds/boxes/mean_confidence",
          {"pages", "seconds", "boxes", "mean_confidence"} <= set(stats))


def score_sample(key, info, result):
    expected_rows = info["rows"]
    rows = result["rows"]
    columns = info["columns"]
    check(f"{key}: rows read {len(rows)} == expected {len(expected_rows)}",
          len(rows) == len(expected_rows))
    pairs = align(rows, expected_rows)
    in_order = len(pairs) == len(expected_rows) == len(rows)

    enr_total = enr_ok = 0
    if "enrollment" in columns:
        for r, e in pairs:
            enr_total += 1
            enr_ok += r["enrollment"] == e["enrollment"]
        enr_total += len(expected_rows) - len(pairs)
        check(f"{key}: enrollment exact {enr_ok}/{enr_total} >= 95%",
              enr_total and enr_ok >= 0.95 * enr_total)
    normal = [(r, e) for r, e in pairs if e.get("case") not in SPECIAL]
    normal_expected = sum(1 for e in expected_rows if e.get("case") not in SPECIAL)
    marks_ok = sum(r["marks"] == e["written"] for r, e in normal)
    check(f"{key}: marks exact on normal rows {marks_ok}/{normal_expected} >= 95%",
          marks_ok >= 0.95 * normal_expected)
    # No row may carry another row's marks: every wrong value is checked
    # against the neighbours' marks.
    shifted = []
    for i, (r, e) in enumerate(pairs):
        if r["marks"] == expected_read(e) or not r["marks"]:
            continue
        neighbours = {expected_read(pairs[j][1]) for j in (i - 1, i + 1) if 0 <= j < len(pairs)}
        if r["marks"] in neighbours:
            shifted.append((e.get("sno"), r["marks"]))
    check(f"{key}: no row carries a neighbouring row's marks {shifted}", not shifted)
    wrong_clear = [(e.get("sno") or e["enrollment"], r["marks"], expected_read(e)) for r, e in pairs
                   if r["marks"] != expected_read(e) and r["legibility"] == "clear"
                   and r["fields"]["marks"]["legibility"] == "clear"]
    check(f"{key}: every wrong mark is flagged for review {wrong_clear}", not wrong_clear)
    names_total = names_ok = 0
    if "name" in columns:
        for r, e in pairs:
            names_total += 1
            names_ok += similar(r["name"], e.get("written_name") or e["name"]) >= 0.85
        names_total += len(expected_rows) - len(pairs)
        check(f"{key}: names similar (>= 0.85) {names_ok}/{names_total} >= 90%",
              names_ok >= 0.9 * names_total)
    ACCURACY.append({"file": key, "expected": len(expected_rows), "read": len(rows),
                     "enr": f"{enr_ok}/{enr_total}" if enr_total else "-",
                     "marks": f"{marks_ok}/{normal_expected}",
                     "names": f"{names_ok}/{names_total}" if names_total else "-",
                     "flagged": sum(r["legibility"] != "clear" for r in rows),
                     "seconds": TIMINGS.get(key, (0,))[0], "in_order": in_order})
    return pairs


def sample_section(key):
    def run():
        expected = json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))
        info = expected["files"][key]
        result = read_sample(key, load_roster(), expected["max_marks"])
        check_contract(key, result)
        pairs = score_sample(key, info, result)
        extra = SAMPLE_EXTRA.get(key)
        if extra:
            extra(result, pairs)
    run.__name__ = "sample_" + key.split("_")[0]
    return run


def extra_01(result, pairs):
    title = "Internal Assessment 1 - ARO373 Mobile Application Development"
    check(f"01: sheet title is the first written line ({result['sheet_title']!r})",
          similar(result["sheet_title"], title) >= 0.85)
    check("01: clean scan -> no row flagged", all(r["legibility"] == "clear" for r in result["rows"]))


def extra_02(result, pairs):
    check("02: names-only sheet has no enrollment values",
          all(r["enrollment"] == "" for r in result["rows"]))
    by_case = {e.get("case"): r for r, e in pairs}
    check("02: short form 'Kr.' kept as written", "Kr." in by_case["short_form"]["name"])
    check("02: initial kept as written ('R. Khanna')",
          similar(by_case["initial_and_surname"]["name"], "R. Khanna") >= 0.85)
    check("02: ambiguous 'Harshit R.' not expanded", by_case["ambiguous_name"]["name"].startswith("Harshit")
          and "Ra" not in by_case["ambiguous_name"]["name"])


def extra_03(result, pairs):
    info = result["page_info"][0]
    check("03: sideways phone photo upright after EXIF + sheet flattened",
          info["size"][1] > info["size"][0] and any("flattened" in s for s in info["steps"]))


def extra_04(result, pairs):
    rows = result["rows"]
    check("04: rows come from both photos, page 1 first",
          [r["page"] for r in rows] == sorted(r["page"] for r in rows) and {r["page"] for r in rows} == {0, 1})
    check("04: the repeated header/title on photo 2 is not a row",
          not any("Enrollment" in r["name"] or "Marks" in r["name"] for r in rows))
    check("04: two normalised pages returned", len(result["pages"]) == 2)


def extra_05(result, pairs):
    by_sno = {e["sno"]: (r, e) for r, e in pairs}
    r, _ = by_sno[1]
    check(f"05 corrected: 23 struck out, 28 -> '28' uncertain (got {r['marks']!r}, {r['legibility']})",
          r["marks"] == "28" and r["legibility"] != "clear")
    check("05 corrected: note says a value was struck out / replaced",
          "struck" in r["note"].lower() or "more than one value" in r["note"].lower())
    r, _ = by_sno[3]
    check(f"05 absent: 'AB' (got {r['marks']!r})", r["marks"] == "AB")
    r, _ = by_sno[5]
    check(f"05 half: '17.5' (got {r['marks']!r})", r["marks"] == "17.5")
    r, _ = by_sno[6]
    check(f"05 illegible: marks '' and illegible (got {r['marks']!r}, {r['legibility']})",
          r["marks"] == "" and r["legibility"] == "illegible")
    check("05 illegible: the raw reading is in the note", "nothing was entered" in r["note"])
    r, _ = by_sno[8]
    check(f"05 over max: '45' reported as read (got {r['marks']!r})", r["marks"] == "45")
    r, _ = by_sno[10]
    check(f"05 blank: marks '' (got {r['marks']!r}, {r['legibility']})", r["marks"] == "")
    check("05 blank: not taken from the next row", r["marks"] != by_sno[11][0]["marks"] or r["marks"] == "")
    r1, r13 = by_sno[1][0], by_sno[13][0]
    check("05 duplicate: both rows of the student kept (the validator flags it)",
          r1["enrollment"] == r13["enrollment"] == "13119051724" and r13["marks"] == "23")


def extra_06(result, pairs):
    check("06: PDF read as one page", result["stats"]["pages"] == 1)
    check("06: printed title found", "AWARD LIST" in result["sheet_title"].upper())


def extra_07(result, pairs):
    check("07: screenshot header 'Marks /40' not read as a mark",
          not any(r["marks"] == "40" for r in result["rows"]))
    check("07: status bar / app bar are not rows", len(result["rows"]) == 15)


SAMPLE_EXTRA = {
    "01_enrollment_name_marks_scan.jpg": extra_01,
    "02_names_only_scan.jpg": extra_02,
    "03_enrollment_only_phone_photo.jpg": extra_03,
    "04_two_photos_page1.jpg + 04_two_photos_page2.jpg": extra_04,
    "05_messy_corrections_photo.jpg": extra_05,
    "06_printed_register_scan.pdf": extra_06,
    "07_typed_list_screenshot.png": extra_07,
}

for _key in json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))["files"]:
    section(sample_section(_key))


@section
def test_whatsapp_copy():
    """The usual way a teacher's photo arrives: forwarded over a messaging
    app, shrunk to 1280 px and recompressed."""
    expected = json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))
    source = "01_enrollment_name_marks_scan.jpg"
    img = Image.open(SAMPLES / source).convert("RGB")
    img.thumbnail((1280, 1280), Image.LANCZOS)
    key = "01 forwarded over WhatsApp (1280 px, JPEG q60)"
    started = time.perf_counter()
    result = read_sheet([("IMG-WA0001.jpg", image_bytes(img, "JPEG", quality=60))],
                        max_marks=expected["max_marks"], roster=load_roster())
    TIMINGS[key] = (time.perf_counter() - started, 1, result["stats"])
    check_contract(key, result)
    score_sample(key, expected["files"][source], result)


@section
def test_photo_speed():
    photos = [(k, v) for k, v in TIMINGS.items() if "photo" in k]
    if not photos:
        return
    per_photo = [seconds / count for _, (seconds, count, _) in photos]
    worst = max(per_photo)
    # The target is < 15 s per phone photo on an idle CPU; the check allows
    # head-room for a busy machine so the suite does not flap.
    check(f"phone photos read in {worst:.1f} s or less each (target < 15 s, limit 45 s)",
          worst < 45)


def print_table():
    if not ACCURACY:
        return
    print("\nAccuracy on docs/sample-data/paper (enrollment / marks on normal rows / names):")
    head = f"{'file':52} {'rows':>9} {'enroll':>7} {'marks':>7} {'names':>7} {'flagged':>7} {'sec':>6}"
    print(head)
    print("-" * len(head))
    for a in ACCURACY:
        print(f"{a['file'][:52]:52} {a['read']:>4}/{a['expected']:<4} {a['enr']:>7} {a['marks']:>7} "
              f"{a['names']:>7} {a['flagged']:>7} {a['seconds']:>6.1f}")


print_table()
print(f"\n{RESULTS['pass']} passed, {RESULTS['fail']} failed")
sys.exit(1 if RESULTS["fail"] else 0)
