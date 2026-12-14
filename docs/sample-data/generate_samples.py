"""Generate the complete demo dataset from the real class roster.

Eleven files, each built to demonstrate one specific capability during the
presentation. Run from the project root:

    python docs/sample-data/generate_samples.py                    # every file
    python docs/sample-data/generate_samples.py fifty_mark_paper   # just one

Every file is deterministic (fixed random seeds), so the numbers on your slides
will match the numbers on screen. Student names, enrollment numbers, courses
and faculty all come from branding.json at the project root - this file adds
no data of its own, it only arranges what is already there into test files.
The one exception is FIFTY_MARK_EXAM, an extra paper that is not seeded:
backend/test_rules_and_reports.py creates it through the admin API.
"""
import csv
import json
import random
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

_BRANDING = json.loads((ROOT / "branding.json").read_text(encoding="utf-8"))
_INST = _BRANDING["institution"]
_ENROLLMENT_NUMBERS = _BRANDING.get("enrollment", {}).get("numbers", [])
_ENROLLMENT_FORMAT = _BRANDING.get("enrollment", {}).get("format", "{index:03d}")
_COURSES = {c["code"]: c["name"] for c in _BRANDING["courses"]}
_EXAMS = _BRANDING["exams"]
STUDENTS = _BRANDING["students"]

INSTITUTION = _INST["name"]

# A paper with a different maximum from the seeded 40-mark exams, on the first
# seeded course. Not in branding.json (so not seeded); created on demand.
FIFTY_MARK_EXAM = {
    "course": _EXAMS[0]["course"] if _EXAMS else "ARO373",
    "exam_type": "Mid-Semester Examination",
    "max_marks": 50,
}
FIFTY_MARK_FILE = "11_fifty_mark_paper.xlsx"
THIN = Side(style="thin", color="B6C1D0")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def roll(index: int) -> str:
    """Enrollment number for student `index` (1-based). Prefers the real,
    explicit roster numbers; falls back to the pattern for any index beyond it."""
    if 1 <= index <= len(_ENROLLMENT_NUMBERS):
        return _ENROLLMENT_NUMBERS[index - 1]
    return _ENROLLMENT_FORMAT.format(index=index)


def subtitle(exam_index) -> str:
    """Build the sheet subtitle from branding.json so the files stay in sync.

    `exam_index` is a position in branding.json's exams, or an exam dict.
    """
    exam = exam_index if isinstance(exam_index, dict) else _EXAMS[exam_index]
    return (f"{exam['course']} - {_COURSES.get(exam['course'], exam['course'])} | "
            f"{exam['exam_type']} | Max Marks: {exam['max_marks']}")


def _sheet(workbook, subtitle: str, headers, widths=(8, 18, 28, 16, 22)):
    sheet = workbook.active
    sheet.title = "Marks"
    span = f"A1:{chr(64 + len(headers))}1"
    sheet.merge_cells(span)
    sheet["A1"] = INSTITUTION
    sheet["A1"].font = Font(bold=True, size=13)
    sheet["A1"].alignment = Alignment(horizontal="center")
    sheet.merge_cells(span.replace("1", "2"))
    sheet["A2"] = subtitle
    sheet["A2"].alignment = Alignment(horizontal="center")
    sheet.append([])
    sheet.append(list(headers))
    fill = PatternFill("solid", fgColor="1F3864")
    for cell in sheet[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
        cell.border = BORDER
    for column, width in zip("ABCDEFG", widths):
        sheet.column_dimensions[column].width = width
    return sheet


def _save(workbook, name: str) -> str:
    workbook.save(HERE / name)
    return name


# ---------------------------------------------------------------- 01 clean
def clean_full_class():
    """A perfect file, the full class. Proves the happy path and gives a baseline."""
    random.seed(101)
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(0),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    for index, name in enumerate(STUDENTS, start=1):
        sheet.append([index, roll(index), name, random.randint(15, 40), ""])
    return _save(workbook, "01_clean_full_class.xlsx")


# -------------------------------------------------------------- 02 showcase
def messy_showcase():
    """The flagship demo file. One of every defect the system is built to catch."""
    random.seed(7)
    rows = []
    for index, name in enumerate(STUDENTS, start=1):
        rows.append([index, roll(index), name, random.randint(15, 38), ""])

    #  1. Letter O typed for digit 0 in the enrollment number (student 1).
    rows[0][1] = roll(1).replace("0", "O", 2)
    #  2. All-caps rendering of the name (student 1).
    rows[0][2] = STUDENTS[0].upper()
    #  3. Digit 1 typed as letter I (student 3).
    rows[2][1] = roll(3).replace("1", "I", 1)
    #  4. Marks above the permitted maximum (student 4).
    rows[3][3] = 44
    #  5. Negative marks (student 6).
    rows[5][3] = -5
    #  6. Blank marks cell (student 8).
    rows[7][3] = ""
    #  7. Marks written as a word (student 10).
    rows[9][3] = "thirty"
    #  8. Absent, short form (student 12).
    rows[11][3] = "AB"
    rows[11][4] = "Medical leave"
    #  9. Name reduced to initials only (student 14).
    first, *rest = STUDENTS[13].split(" ")
    rows[13][2] = f"{first[0]}. {' '.join(rest)}" if rest else STUDENTS[13]
    # 10. Enrollment number missing entirely (student 16).
    rows[15][1] = ""
    # 11. Right roll number, a different student's name - the dangerous case.
    rows[17][2] = STUDENTS[40]  # student 18's row now carries student 41's name
    # 12. Implausible fraction (student 20).
    rows[19][3] = 26.25
    # 13. Statistical outlier against the class mean (student 22).
    rows[21][3] = 2
    # 14. Whitespace, lowercase and a hyphen in the enrollment number (student 25).
    raw25 = roll(25)
    rows[24][1] = f" {raw25[:3]}-{raw25[3:]} ".lower()
    # 15. Surname-first name order (student 29).
    parts = STUDENTS[28].split(" ")
    if len(parts) >= 2:
        rows[28][2] = " ".join([parts[-1]] + parts[:-1])
    # 16. Absent, spelled out (student 31).
    rows[30][3] = "Absent"
    # 17. Trailing text in the marks cell (student 34).
    rows[33][3] = "28 marks"
    # 18. Exact duplicate: the same enrollment number typed twice (student 5 again).
    rows.append([len(rows) + 1, roll(5), STUDENTS[4], 22, "Re-entered by mistake"])
    # 19. A subtler duplicate: student 3 already has a confusable-character typo
    #     above; this repeats student 3 correctly, so both resolve to one person.
    rows.append([len(rows) + 1, roll(3), STUDENTS[2], 24, "Second entry"])
    # 20. A student who is not on this course roster at all.
    rows.append([len(rows) + 1, "90000051724", "Suresh Patil", 21, "Transferred in"])

    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(0),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    for row in rows:
        sheet.append(row)
    return _save(workbook, "02_messy_showcase.xlsx")


# ------------------------------------------------------ 03 alternate headers
def alternate_headers():
    """Column names nobody standardised. Proves header auto-detection."""
    random.seed(23)
    path = HERE / "03_alternate_headers.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["S.No", "En. No", "Name of Student", "IA-1 Score", "Sign"])
        for index, name in enumerate(STUDENTS, start=1):
            writer.writerow([index, roll(index), name, random.randint(14, 40), ""])
    return path.name


# ----------------------------------------------------------- 04 title banner
def title_banner():
    """Five rows of letterhead above the real header, and columns out of order."""
    random.seed(44)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Marks"
    exam = _EXAMS[2]
    banner = [
        INSTITUTION,
        _INST.get("campus", ""),
        _INST.get("department", "").upper(),
        f"Internal Assessment - I : Academic Year {_INST.get('academic_year', '')}",
        f"Subject: {exam['course']} {_COURSES[exam['course']]}"
        f"          Max Marks: {exam['max_marks']}",
    ]
    for row, text in enumerate(banner, start=1):
        sheet.merge_cells(f"A{row}:E{row}")
        sheet[f"A{row}"] = text
        sheet[f"A{row}"].alignment = Alignment(horizontal="center")
        sheet[f"A{row}"].font = Font(bold=(row <= 3), size=13 if row == 1 else 11)
    sheet.append([])
    # Deliberately shuffled column order.
    sheet.append(["Sr.", "Candidate Name", "Marks Obtained", "Enrollment No.", "Attendance %"])
    fill = PatternFill("solid", fgColor="1F3864")
    for cell in sheet[7]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = fill
    for index, name in enumerate(STUDENTS, start=1):
        sheet.append([index, name, random.randint(15, 40),
                      roll(index), random.randint(72, 98)])
    for column, width in zip("ABCDE", (8, 28, 16, 18, 14)):
        sheet.column_dimensions[column].width = width
    return _save(workbook, "04_title_banner_shuffled_columns.xlsx")


# ------------------------------------------------------------- 05 absentees
def absent_heavy():
    """A batch of absentees in several notations. Proves absence is carried through."""
    random.seed(55)
    notations = ["AB", "ab", "A", "Absent", "absent", "-",
                 "N/A", "NIL", "abs", "AB", "A", "Absent"]
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(1),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    total = len(STUDENTS)
    absent_at = set(random.sample(range(1, total + 1), min(18, total // 6)))
    pointer = 0
    for index, name in enumerate(STUDENTS, start=1):
        if index in absent_at:
            sheet.append([index, roll(index), name, notations[pointer % len(notations)],
                          "Did not appear"])
            pointer += 1
        else:
            sheet.append([index, roll(index), name, random.randint(14, 40), ""])
    return _save(workbook, "05_absentees_mixed_notation.xlsx")


# -------------------------------------------------------------- 06 anomalies
def anomalies():
    """Format-valid but statistically suspicious. Proves anomaly detection."""
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(2),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    total = len(STUDENTS)
    uniform_cut = int(total * 0.87)
    full_cut = uniform_cut + max(3, int(total * 0.05))
    for index, name in enumerate(STUDENTS, start=1):
        if index <= uniform_cut:
            marks = 33           # suspicious uniformity across most of the class
        elif index <= full_cut:
            marks = 40           # a cluster at full marks
        else:
            marks = 4            # far below the mean
        sheet.append([index, roll(index), name, marks, ""])
    return _save(workbook, "06_statistical_anomalies.xlsx")


# --------------------------------------------------------- 07 name variants
def name_variants():
    """A batch of name spellings that differ from the roster. The matching stress test."""
    random.seed(77)

    def tweak(name: str, kind: int) -> str:
        parts = name.split(" ")
        if kind == 0 and len(parts) >= 2:               # surname first
            return " ".join([parts[-1]] + parts[:-1])
        if kind == 1 and len(parts) >= 1:                 # first-name initial only
            return f"{parts[0][0]}. {' '.join(parts[1:])}" if len(parts) > 1 else name
        if kind == 2 and len(parts) >= 1:                 # doubled-letter typo
            word = parts[-1]
            mid = max(1, len(word) // 2)
            return " ".join(parts[:-1] + [word[:mid] + word[mid - 1] + word[mid:]])
        if kind == 3 and len(parts) >= 3:                 # dropped middle name
            return f"{parts[0]} {parts[-1]}"
        return name

    variant_indices = list(range(1, len(STUDENTS) + 1, 6))[:20]
    variants = {i: tweak(STUDENTS[i - 1], i % 4) for i in variant_indices}

    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(0),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    for index, name in enumerate(STUDENTS, start=1):
        display = variants.get(index, name)
        sheet.append([index, roll(index), display, random.randint(18, 40),
                      "spelling as submitted" if index in variants else ""])
    return _save(workbook, "07_name_spelling_variants.xlsx")


# ------------------------------------------------------------ 08 partial class
def partial_class():
    """Only part of the class. Proves the roster coverage warning."""
    random.seed(88)
    total = len(STUDENTS)
    present_count = max(10, int(total * 0.62))
    present = sorted(random.sample(range(1, total + 1), present_count))
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(1),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    for position, index in enumerate(present, start=1):
        sheet.append([position, roll(index), STUDENTS[index - 1],
                      random.randint(14, 40), ""])
    return _save(workbook, f"08_partial_class_{present_count}_of_{total}.xlsx")


# ------------------------------------------------------------ 09 wrong course
def wrong_course():
    """Students from an entirely different class. Proves off-roster records cannot slip through."""
    random.seed(99)
    others = [
        "Suresh Patil", "Anita Kale", "Ramesh Jadhav", "Sujata More",
        "Ganesh Shinde", "Vaishali Pawar", "Mahesh Sawant", "Kalpana Bhosale",
        "Nitin Kadam", "Shobha Gaikwad", "Prakash Salunkhe", "Rekha Chavan",
    ]
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(2),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    subset = STUDENTS[:40]
    for index, name in enumerate(subset, start=1):
        sheet.append([index, roll(index), name, random.randint(15, 40), ""])
    for offset, name in enumerate(others, start=1):
        sheet.append([len(subset) + offset, f"9{offset:03d}051724", name,
                      random.randint(15, 40), "wrong class"])
    return _save(workbook, "09_wrong_course_students.xlsx")


# --------------------------------------------------- 10 half marks precision
def half_marks_precision():
    """Half-mark and fractional entries on a real paper. Tests the precision rule."""
    random.seed(110)
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(0),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    for index, name in enumerate(STUDENTS, start=1):
        base = random.randint(16, 39)
        if index % 5 == 0:
            marks = base + 0.5           # allowed by default
        elif index % 11 == 0:
            marks = base + 0.25          # not a whole or half number
        else:
            marks = base
        sheet.append([index, roll(index), name, marks, ""])
    # One value that breaks even a 40-mark paper, so the range rule is visible.
    sheet["D5"] = 45
    sheet["E5"] = "over maximum"
    return _save(workbook, "10_half_marks_precision.xlsx")


# ------------------------------------------------------ 11 fifty mark paper
def fifty_mark_paper():
    """A 50-mark paper. Proves the range rule follows the selected exam (marks
    from 41 to 50 are valid here and would be errors on a 40-mark paper), and
    carries half marks for the precision rule."""
    random.seed(150)
    workbook = Workbook()
    sheet = _sheet(workbook, subtitle(FIFTY_MARK_EXAM),
                   ("Sr. No.", "Enrollment No.", "Candidate Name", "Marks Obtained", "Remarks"))
    for index, name in enumerate(STUDENTS, start=1):
        if index % 6 == 0:
            marks = random.randint(41, 49) + 0.5   # above 40, half mark: valid on 50
        elif index % 4 == 0:
            marks = random.randint(20, 39) + 0.5   # half mark
        elif index % 9 == 0:
            marks = 50                              # full marks
        else:
            marks = random.randint(22, 48)
        sheet.append([index, roll(index), name, marks, ""])
    return _save(workbook, FIFTY_MARK_FILE)


# ------------------------------------------------------------- roster export
def roster_csv():
    path = HERE / "students_seed.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["enrollment_no", "name", "semester"])
        semester = _BRANDING["courses"][0]["semester"] if _BRANDING["courses"] else 5
        for index, name in enumerate(STUDENTS, start=1):
            writer.writerow([roll(index), name, semester])
    return path.name


BUILDERS = [
    clean_full_class, messy_showcase, alternate_headers, title_banner,
    absent_heavy, anomalies, name_variants, partial_class, wrong_course,
    half_marks_precision, fifty_mark_paper, roster_csv,
]


if __name__ == "__main__":
    by_name = {builder.__name__: builder for builder in BUILDERS}
    wanted = sys.argv[1:]
    unknown = [name for name in wanted if name not in by_name]
    if unknown:
        sys.exit(f"Unknown file builder(s): {', '.join(unknown)}. "
                 f"Choose from: {', '.join(by_name)}.")
    for builder in ([by_name[name] for name in wanted] if wanted else BUILDERS):
        print("wrote", builder())
    print(f"\n{len(STUDENTS)} students | {len(_BRANDING['courses'])} courses | "
          f"{len(_EXAMS)} examinations")
