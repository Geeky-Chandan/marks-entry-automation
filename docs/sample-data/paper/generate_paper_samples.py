"""Generate photographed / scanned handwritten mark sheets for testing the
"Paper sheet" upload (read by the offline OCR engine).

Every image is drawn from the real class roster (docs/sample-data/students_seed.csv)
with a fixed seed, and `expected.json` records what is actually written on each
sheet, so the reader's transcription and the matcher can be checked row by row.

    python docs/sample-data/paper/generate_paper_samples.py

Needs Pillow and numpy. Uses handwriting fonts that ship with Windows
(Ink Free, Segoe Print, Lucida Handwriting, Bradley Hand, MV Boli); on other
systems pass --font-dir pointing at any folder with .ttf handwriting fonts.
"""
import argparse
import csv
import json
import math
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
ROSTER = HERE.parent / "students_seed.csv"

COURSE = "ARO373"
COURSE_NAME = "Mobile Application Development"
EXAM = "Internal Assessment 1"
MAX_MARKS = 40

PAPER = (247, 244, 235)
BLUE_INK = (28, 42, 112)
BLACK_INK = (30, 30, 34)
RULE = (170, 196, 226)
MARGIN = (214, 120, 120)

# A4 at 200 dpi.
PAGE_W, PAGE_H = 1654, 2339


# --------------------------------------------------------------------- data

def load_roster():
    with ROSTER.open(encoding="utf-8") as fh:
        return [(r["enrollment_no"], r["name"]) for r in csv.DictReader(fh)]


def marks_for(rng):
    """Plausible IA marks out of 40, skewed towards the middle."""
    return max(6, min(MAX_MARKS, int(round(rng.gauss(27, 7)))))


# ---------------------------------------------------------------- drawing

class Hand:
    """Draws text that looks hand-written: per-item size, tilt and offset jitter."""

    def __init__(self, font_path, size, ink, rng):
        self.font_path = font_path
        self.size = size
        self.ink = ink
        self.rng = rng

    def font(self, scale=1.0):
        jitter = self.rng.uniform(0.94, 1.06)
        return ImageFont.truetype(str(self.font_path), int(self.size * scale * jitter))

    def write(self, page, xy, text, scale=1.0, tilt=1.6, ink=None):
        """Render `text` with its top-left near `xy`. Returns the drawn box."""
        font = self.font(scale)
        left, top, right, bottom = font.getbbox(text)
        w, h = right - left + 24, bottom - top + 24
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((12 - left, 12 - top), text, font=font,
                                   fill=(*(ink or self.ink), 235))
        layer = layer.rotate(self.rng.uniform(-tilt, tilt), resample=Image.BICUBIC,
                             expand=True)
        x = int(xy[0] + self.rng.uniform(-4, 4))
        y = int(xy[1] + self.rng.uniform(-5, 3))
        page.alpha_composite(layer, (x, y))
        return (x, y, x + layer.width, y + layer.height)

    def strike(self, page, box):
        """A pen stroke through a value the teacher corrected."""
        draw = ImageDraw.Draw(page)
        x0, y0, x1, y1 = box
        mid = (y0 + y1) / 2
        draw.line([(x0 + 6, mid + self.rng.uniform(-4, 4)),
                   (x1 - 6, mid + self.rng.uniform(-4, 4))],
                  fill=(*self.ink, 255), width=4)
        draw.line([(x0 + 10, mid + 8), (x1 - 4, mid - 6)], fill=(*self.ink, 255), width=3)

    def scribble(self, page, xy, width=110, height=34):
        """An illegible entry: overlapping loops, no readable digits."""
        draw = ImageDraw.Draw(page)
        x, y = xy
        points = []
        for i in range(40):
            t = i / 39
            points.append((x + t * width + 9 * math.sin(t * 19),
                           y + height / 2 + height / 2 * math.sin(t * 13 + self.rng.random())))
        draw.line(points, fill=(*self.ink, 255), width=4, joint="curve")


def blank_page(rng, lines=True):
    page = Image.new("RGBA", (PAGE_W, PAGE_H), (*PAPER, 255))
    draw = ImageDraw.Draw(page)
    if lines:
        for y in range(330, PAGE_H - 80, 62):
            draw.line([(0, y), (PAGE_W, y)], fill=(*RULE, 255), width=2)
        draw.line([(150, 0), (150, PAGE_H)], fill=(*MARGIN, 255), width=3)
    # faint paper grain
    grain = np.random.default_rng(rng.randint(0, 10**6)).normal(0, 3.2, (PAGE_H, PAGE_W, 1))
    arr = np.asarray(page).astype(np.float32)
    arr[..., :3] = np.clip(arr[..., :3] + grain, 0, 255)
    return Image.fromarray(arr.astype(np.uint8), "RGBA")


def header(page, hand, title_lines):
    y = 70
    for i, line in enumerate(title_lines):
        scale = 1.0 if i == 0 else 0.82
        # Wide fonts would run off the paper: shrink the line until it fits.
        font = ImageFont.truetype(str(hand.font_path), int(hand.size * scale))
        available = PAGE_W - 190 - 110
        if font.getlength(line) * 1.06 > available:
            scale *= available / (font.getlength(line) * 1.06)
        hand.write(page, (190, y), line, scale=scale, tilt=0.8)
        y += 78 if i == 0 else 64


def table(page, hand, columns, rows, start_y=360, row_h=62, special=None):
    """Hand-ruled table. `columns` = [(title, x)], rows = list of cell lists.

    `special(row_index, col_index, xy)` may draw a cell itself and return True.
    """
    draw = ImageDraw.Draw(page)
    pencil = (95, 95, 105, 255)
    # header row
    for title, x in columns:
        hand.write(page, (x, start_y - 64), title, scale=0.78, tilt=0.6)
    draw.line([(160, start_y - 4), (PAGE_W - 90, start_y + 3)], fill=pencil, width=3)
    # hand-drawn column separators, slightly wavy
    for _, x in columns[1:]:
        sep = x - 22
        bottom = start_y + row_h * len(rows) + 10
        pts = [(sep + 3 * math.sin(i / 3.0) + hand.rng.uniform(-1, 1), y)
               for i, y in enumerate(range(start_y - 70, bottom, 40))]
        draw.line(pts, fill=pencil, width=2)
    for r, cells in enumerate(rows):
        y = start_y + r * row_h + 6
        for c, ((_, x), value) in enumerate(zip(columns, cells)):
            if special and special(r, c, (x, y)):
                continue
            if value not in (None, ""):
                hand.write(page, (x, y), str(value), scale=0.74)


# ------------------------------------------------------- photo / scan look

def _perspective_coeffs(src, dst):
    matrix = []
    for (x, y), (u, v) in zip(dst, src):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
    a = np.array(matrix, dtype=np.float64)
    b = np.array(src, dtype=np.float64).reshape(8)
    return np.linalg.lstsq(a, b, rcond=None)[0].tolist()


def as_scan(page, rng):
    """Flatbed scan: tiny skew, slight blur, mild noise."""
    img = page.convert("RGB").rotate(rng.uniform(-0.9, 0.9), resample=Image.BICUBIC,
                                     expand=False, fillcolor=(250, 250, 248))
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    arr = np.asarray(img).astype(np.float32)
    arr += np.random.default_rng(rng.randint(0, 10**6)).normal(0, 4, arr.shape)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def as_phone_photo(page, rng, size=(3024, 4032), heavy_noise=False):
    """The page lying on a desk, shot at an angle: perspective, shadow, vignette."""
    W, H = size
    desk = np.zeros((H, W, 3), np.float32)
    desk[:] = (92, 74, 58)  # wooden desk
    desk += np.random.default_rng(rng.randint(0, 10**6)).normal(0, 9, desk.shape)
    canvas = Image.fromarray(np.clip(desk, 0, 255).astype(np.uint8))

    sheet = page.convert("RGB").resize((int(W * 0.80), int(W * 0.80 * PAGE_H / PAGE_W)))
    sw, sh = sheet.size
    ox, oy = (W - sw) // 2, (H - sh) // 2
    # where the page corners land in the photo (keystone + tilt)
    j = lambda a: rng.uniform(-a, a)
    dst = [(ox + 90 + j(30), oy + 60 + j(30)), (ox + sw - 40 + j(30), oy + 10 + j(30)),
           (ox + sw + 30 + j(30), oy + sh - 20 + j(30)), (ox - 30 + j(30), oy + sh + 40 + j(30))]
    src = [(0, 0), (sw, 0), (sw, sh), (0, sh)]
    coeffs = _perspective_coeffs(src, dst)
    warped = sheet.transform((W, H), Image.PERSPECTIVE, coeffs, Image.BICUBIC)
    mask = Image.new("L", sheet.size, 255).transform((W, H), Image.PERSPECTIVE, coeffs,
                                                      Image.BICUBIC)
    canvas.paste(warped, (0, 0), mask)

    arr = np.asarray(canvas).astype(np.float32)
    yy, xx = np.mgrid[0:H, 0:W]
    # uneven light from the top-left window, plus vignette
    light = 1.06 - 0.22 * ((xx / W) * 0.6 + (yy / H) * 0.4)
    r = np.sqrt(((xx - W / 2) / W) ** 2 + ((yy - H / 2) / H) ** 2)
    light *= 1 - 0.35 * r ** 2
    arr *= light[..., None]
    # soft shadow of the phone across the lower-right corner
    shadow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(shadow).polygon([(int(W * 0.55), H), (W, int(H * 0.62)), (W, H)], fill=120)
    shadow = np.asarray(shadow.filter(ImageFilter.GaussianBlur(160))).astype(np.float32) / 255
    arr *= (1 - 0.45 * shadow)[..., None]
    arr += np.random.default_rng(rng.randint(0, 10**6)).normal(
        0, 7 if heavy_noise else 3.5, arr.shape)
    photo = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    return photo.filter(ImageFilter.GaussianBlur(0.8))


# ---------------------------------------------------------------- samples

def build(out: Path, font_dir: Path):
    rng = random.Random(20261214)
    roster = load_roster()
    fonts = {
        "ink": font_dir / "Inkfree.ttf",
        "print": font_dir / "segoepr.ttf",
        "lucida": font_dir / "LHANDW.TTF",
        "bradley": font_dir / "BRADHITC.TTF",
        "boli": font_dir / "mvboli.ttf",
        "typed": font_dir / "times.ttf",
    }
    for key, path in fonts.items():
        if not path.exists():
            raise SystemExit(f"Font missing: {path} (use --font-dir)")

    expected = {"course": COURSE, "exam": EXAM, "max_marks": MAX_MARKS, "files": {}}

    def record(name, rows, **extra):
        expected["files"][name] = {**extra, "rows": rows}

    title = [f"{EXAM}  -  {COURSE}  {COURSE_NAME}", f"Max Marks: {MAX_MARKS}      Sem 5      Date: 08/12/2026"]

    # 1. Enrollment + name + marks, flatbed scan --------------------------------
    hand = Hand(fonts["ink"], 50, BLUE_INK, rng)
    page = blank_page(rng)
    header(page, hand, title + ["Section A"])
    picked = roster[0:25]
    rows, cells = [], []
    for i, (enr, name) in enumerate(picked, 1):
        m = marks_for(rng)
        cells.append([i, enr, name, m])
        rows.append({"sno": i, "enrollment": enr, "name": name, "written": str(m),
                     "expected_marks": m})
    table(page, hand, [("S.No", 175), ("Enrollment No.", 290), ("Name", 720), ("Marks", 1390)],
          cells, start_y=600, row_h=62)
    as_scan(page, rng).save(out / "01_enrollment_name_marks_scan.jpg", quality=90)
    record("01_enrollment_name_marks_scan.jpg", rows,
           tests="Clean flatbed scan with enrollment number, name and marks.",
           columns=["enrollment", "name", "marks"])

    # 2. Names only (no enrollment), teacher's short forms ----------------------
    hand = Hand(fonts["print"], 46, BLUE_INK, rng)
    page = blank_page(rng)
    header(page, hand, title + ["Section B  (names only)"])
    picked = roster[25:45]
    short_forms = {"Kumar": "Kr.", "Mohammed": "Mohd."}
    first_names = [n.split()[0] for _, n in roster]
    surnames = [n.split()[-1] for _, n in roster if len(n.split()) > 1]
    ambiguous_done = initial_done = False
    rows, cells = [], []
    for i, (enr, name) in enumerate(picked, 1):
        parts = name.split()
        written, case = name, "full_name"
        twins = [other for _, other in roster
                 if other != name and len(other.split()) > 1 and len(parts) > 1
                 and other.split()[0] == parts[0] and other.split()[-1][0] == parts[-1][0]]
        if not ambiguous_done and twins:
            # Another student has the same first name and surname initial
            # (Harshit Rana / Harshit Rawat): "Harshit R." cannot be decided safely.
            written, case, ambiguous_done = f"{parts[0]} {parts[-1][0]}.", "ambiguous_name", True
        elif (not initial_done and len(parts) > 1 and surnames.count(parts[-1]) == 1
              and first_names.count(parts[0]) == 1):
            # Initial + a surname nobody else has: still identifies one student.
            written, case, initial_done = f"{parts[0][0]}. {parts[-1]}", "initial_and_surname", True
        else:
            for full, short in short_forms.items():
                if full in written and rng.random() < 0.8:
                    written, case = written.replace(full, short), "short_form"
        m = marks_for(rng)
        cells.append([i, written, m])
        rows.append({"sno": i, "enrollment": enr, "name": name, "written_name": written,
                     "case": case, "written": str(m), "expected_marks": m,
                     "expected_outcome": {
                         "full_name": "matched by name",
                         "short_form": "matched by name (short form expanded)",
                         "initial_and_surname": "matched by name, or offered as the top suggestion",
                         "ambiguous_name": "held for review: more than one student fits, never auto-matched",
                     }[case]})
    table(page, hand, [("S.No", 175), ("Student Name", 330), ("Marks", 1300)],
          cells, start_y=600, row_h=64)
    as_scan(page, rng).save(out / "02_names_only_scan.jpg", quality=90)
    record("02_names_only_scan.jpg", rows,
           tests="No enrollment column: students must be matched by name (short forms such as 'Kr.' for Kumar).",
           columns=["name", "marks"])

    # 3. Enrollment only, phone photo > 5 MB, EXIF says 'rotate 90' --------------
    hand = Hand(fonts["lucida"], 40, BLACK_INK, rng)
    page = blank_page(rng)
    header(page, hand, title + ["Sec C - roll list"])
    picked = roster[45:75]
    rows, cells = [], []
    for i, (enr, name) in enumerate(picked, 1):
        m = marks_for(rng)
        cells.append([enr, m])
        rows.append({"enrollment": enr, "name": name, "written": str(m), "expected_marks": m})
    table(page, hand, [("Enrollment No.", 200), ("Marks", 900)], cells, start_y=520, row_h=56)
    photo = as_phone_photo(page, rng, heavy_noise=True)
    # Phones often store the pixels sideways and set the EXIF orientation tag.
    stored = photo.transpose(Image.ROTATE_90)
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 CW to display
    exif[0x010F] = "SampleCam"
    exif[0x0110] = "Phone"
    path = out / "03_enrollment_only_phone_photo.jpg"
    stored.save(path, quality=98, subsampling=0, exif=exif.tobytes())
    if path.stat().st_size <= 5 * 1024 * 1024:
        raise SystemExit(f"{path.name} is {path.stat().st_size} bytes; it must exceed 5 MB "
                         "to exercise the oversized-image path.")
    record(path.name, rows,
           tests="Phone photo at an angle with shadow, larger than the 5 MB API image limit, "
                 "pixels stored sideways with EXIF orientation 6. Only enrollment numbers and marks.",
           columns=["enrollment", "marks"], exif_orientation=6)

    # 4. One sheet across two photos ---------------------------------------------
    picked = roster[75:115]
    rows_all = []
    for part in (0, 1):
        hand = Hand(fonts["bradley"], 50, BLUE_INK, rng)
        page = blank_page(rng)
        header(page, hand, title + [f"Section D      Page {part + 1} of 2"])
        cells = []
        for i, (enr, name) in enumerate(picked[part * 20:(part + 1) * 20], part * 20 + 1):
            m = marks_for(rng)
            cells.append([i, enr, name, m])
            rows_all.append({"sno": i, "enrollment": enr, "name": name, "written": str(m),
                             "expected_marks": m, "photo": part + 1})
        table(page, hand, [("S.No", 175), ("Enrollment No.", 290), ("Name", 720), ("Marks", 1390)],
              cells, start_y=600, row_h=64)
        as_phone_photo(page, rng, size=(2268, 3024)).save(
            out / f"04_two_photos_page{part + 1}.jpg", quality=88)
    record("04_two_photos_page1.jpg + 04_two_photos_page2.jpg", rows_all,
           tests="One class list photographed in two parts; both photos should become one batch of 40.",
           columns=["enrollment", "name", "marks"])

    # 5. Messy: corrections, absent, half mark, illegible, over max, duplicate ---
    hand = Hand(fonts["boli"], 46, BLUE_INK, rng)
    page = blank_page(rng)
    header(page, hand, title + ["Section A - re-test"])
    picked = roster[115:126] + roster[0:1]
    plan = {
        1: ("corrected", "23", "28", 28),
        3: ("absent", "AB", None, None),
        5: ("half", "17.5", None, 17.5),
        6: ("illegible", None, None, None),
        8: ("over_max", "45", None, 45),
        10: ("blank", "", None, None),
    }
    rows, cells = [], []
    for i, (enr, name) in enumerate(picked, 1):
        kind, written, corrected, value = plan.get(i, ("normal", None, None, None))
        if kind == "normal":
            value = marks_for(rng)
            written = str(value)
        cells.append([i, enr, name, written if kind not in ("corrected", "illegible") else ""])
        rows.append({"sno": i, "enrollment": enr, "name": name, "case": kind,
                     "written": written if kind != "corrected" else f"{written} struck out, {corrected}",
                     "expected_marks": value,
                     "expected_outcome": {
                         "normal": "ready",
                         "corrected": "ready (value 28; flag for review is acceptable)",
                         "absent": "absent",
                         "half": "ready if half marks are allowed",
                         "illegible": "held for review (the reader must not guess)",
                         "over_max": "invalid: 45 is above the maximum of 40",
                         "blank": "flagged: no marks written",
                         "duplicate": "duplicate warning",
                     }[kind]})
    # row 12 repeats student 1 of this sheet (duplicate entry)
    dup_enr, dup_name = picked[0]
    dup_val = marks_for(rng)
    cells.append([13, dup_enr, dup_name, dup_val])
    rows.append({"sno": 13, "enrollment": dup_enr, "name": dup_name, "case": "duplicate",
                 "written": str(dup_val), "expected_marks": dup_val,
                 "expected_outcome": "duplicate of row 1 - flagged"})

    def messy_cell(r, c, xy):
        if c != 3:
            return False
        kind = plan.get(r + 1, ("normal",))[0]
        if kind == "corrected":
            box = hand.write(page, xy, "23", scale=0.74)
            hand.strike(page, box)
            hand.write(page, (box[2] + 18, xy[1] - 6), "28", scale=0.8)
            return True
        if kind == "illegible":
            hand.scribble(page, (xy[0], xy[1] + 4))
            return True
        return False

    table(page, hand, [("S.No", 175), ("Enrollment No.", 290), ("Name", 720), ("Marks", 1390)],
          cells, start_y=600, row_h=66, special=messy_cell)
    as_phone_photo(page, rng, size=(2268, 3024)).save(
        out / "05_messy_corrections_photo.jpg", quality=90)
    record("05_messy_corrections_photo.jpg", rows,
           tests="Struck-out value with a correction, AB, a half mark, an illegible scrawl, "
                 "a mark above the maximum, a blank cell and a duplicate student.",
           columns=["enrollment", "name", "marks"])

    # 6. Printed office register, scanned to PDF ---------------------------------
    typed = Hand(fonts["typed"], 40, BLACK_INK, rng)
    page = blank_page(rng, lines=False)
    d = ImageDraw.Draw(page)
    typed.write(page, (170, 90), "UNIVERSITY SCHOOL - AWARD LIST (INTERNAL ASSESSMENT)", scale=1.0, tilt=0)
    typed.write(page, (170, 170), f"Course: {COURSE} {COURSE_NAME}    Max: {MAX_MARKS}", scale=0.8, tilt=0)
    picked = roster[100:120]
    rows, y = [], 320
    d.rectangle([(150, y - 10), (PAGE_W - 120, y + 62 * (len(picked) + 1))], outline=(40, 40, 40, 255), width=3)
    for title_text, x in (("S.No", 175), ("Enrollment No.", 300), ("Name of Candidate", 700), ("Marks", 1350)):
        typed.write(page, (x, y), title_text, scale=0.7, tilt=0)
    ink_hand = Hand(fonts["ink"], 48, BLUE_INK, rng)
    for i, (enr, name) in enumerate(picked, 1):
        yy = y + 62 * i
        d.line([(150, yy - 8), (PAGE_W - 120, yy - 8)], fill=(60, 60, 60, 255), width=1)
        typed.write(page, (180, yy), str(i), scale=0.66, tilt=0)
        typed.write(page, (300, yy), enr, scale=0.66, tilt=0)
        typed.write(page, (700, yy), name, scale=0.66, tilt=0)
        m = marks_for(rng)
        ink_hand.write(page, (1370, yy - 6), str(m), scale=0.8)  # marks filled in by pen
        rows.append({"sno": i, "enrollment": enr, "name": name, "written": str(m),
                     "expected_marks": m})
    as_scan(page, rng).save(out / "06_printed_register_scan.pdf", resolution=200)
    record("06_printed_register_scan.pdf", rows,
           tests="Printed award list with marks written in pen, scanned to PDF.",
           columns=["enrollment", "name", "marks"])

    # 7. Phone screenshot of a typed list (name + marks only) ----------------------
    ui = lambda size, bold=False: ImageFont.truetype(
        str(font_dir / ("segoeuib.ttf" if bold and (font_dir / "segoeuib.ttf").exists()
                        else "segoeui.ttf")), size)
    shot = Image.new("RGB", (1080, 2340), (255, 255, 255))
    d = ImageDraw.Draw(shot)
    d.rectangle([(0, 0), (1080, 90)], fill=(245, 245, 245))                 # status bar
    d.text((48, 26), "10:42", font=ui(34, True), fill=(30, 30, 30))
    d.text((860, 26), "5G   87%", font=ui(32), fill=(30, 30, 30))
    d.rectangle([(0, 90), (1080, 230)], fill=(15, 108, 60))                 # app bar
    d.text((48, 126), f"{COURSE} IA1 marks", font=ui(48, True), fill=(255, 255, 255))
    col_name, col_marks, top, row_h = 150, 800, 230, 118
    d.rectangle([(0, top), (1080, top + row_h)], fill=(232, 240, 233))
    d.text((48, top + 36), "", font=ui(36), fill=(90, 90, 90))
    d.text((col_name, top + 34), "Student name", font=ui(38, True), fill=(40, 40, 40))
    d.text((col_marks, top + 34), f"Marks /{MAX_MARKS}", font=ui(38, True), fill=(40, 40, 40))
    picked = roster[60:75]
    rows = []
    for i, (enr, name) in enumerate(picked, 1):
        y = top + row_h * i
        d.line([(0, y), (1080, y)], fill=(214, 214, 214), width=2)
        m = marks_for(rng)
        d.text((48, y + 36), str(i), font=ui(34), fill=(130, 130, 130))
        d.text((col_name, y + 32), name, font=ui(40), fill=(20, 20, 20))
        d.text((col_marks + 40, y + 32), str(m), font=ui(40), fill=(20, 20, 20))
        rows.append({"sno": i, "enrollment": enr, "name": name, "written_name": name,
                     "written": str(m), "expected_marks": m})
    d.line([(col_marks - 30, top), (col_marks - 30, top + row_h * (len(picked) + 1))],
           fill=(214, 214, 214), width=2)
    d.rounded_rectangle([(390, 2290), (690, 2302)], radius=6, fill=(60, 60, 60))  # gesture bar
    shot.save(out / "07_typed_list_screenshot.png", optimize=True)
    record("07_typed_list_screenshot.png", rows,
           tests="A phone screenshot (PNG) of a typed list with only names and marks; "
                 "students must be matched by name.",
           columns=["name", "marks"])

    for name, info in expected["files"].items():
        info["size_bytes"] = sum((out / part.strip()).stat().st_size for part in name.split("+"))
    (out / "expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(HERE))
    parser.add_argument("--font-dir", default="C:/Windows/Fonts")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    expected = build(out, Path(args.font_dir))
    for name, info in expected["files"].items():
        print(f"{name}: {len(info['rows'])} rows")


if __name__ == "__main__":
    main()
