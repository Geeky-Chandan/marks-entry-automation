"""Server-side canonical parsing of the uploaded workbook.

The browser parses the same file with SheetJS to give the faculty an instant
preview and to propose a column mapping. The backend re-parses the stored file
so that the record written to the database never depends on client-side data.
"""
import csv
import hashlib
import re
import io
from typing import Dict, List, Optional, Tuple

from openpyxl import load_workbook

CANONICAL_FIELDS = ("enrollment", "name", "marks")
# A teacher may write only names, only enrollment numbers, or both: a sheet
# needs the marks plus at least one way to tell who each mark belongs to.
IDENTITY_FIELDS = ("enrollment", "name")
REQUIRED_COLUMNS = ("A sheet needs a marks column plus at least one of an enrollment "
                    "number column or a student name column (both is fine).")

HEADER_HINTS = {
    "enrollment": [
        "enrollment", "enrolment", "enroll", "enrol", "en no", "enno", "roll",
        "rollno", "roll number", "registration", "reg no", "regno", "student id",
        "studentid", "univ roll", "university roll", "prn", "usn",
    ],
    "name": [
        "name", "student name", "studentname", "student", "candidate",
        "candidate name", "full name", "fullname",
    ],
    "marks": [
        "marks", "mark", "score", "obtained", "marks obtained", "marksobtained",
        "internal", "ia", "ia1", "ia2", "total", "result", "grade points",
    ],
}


# Headers that contain a hint but are never that column: "Remarks" contains
# "marks", and award lists often have a Remarks column, sometimes before the
# marks themselves.
NOT_THE_COLUMN = {"marks": ("remark",)}


def file_digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _norm_header(value) -> str:
    """Lowercase, drop punctuation, collapse spaces.

    Real sheets write the same column as "En. No", "En.No.", "Roll-No" or
    "ENROLLMENT_NO". Stripping punctuation makes all of them comparable.
    """
    text = str(value or "").strip().lower()
    text = re.sub(r"[._\-/\\()\[\]#:]+", " ", text)
    return " ".join(text.split())


def _mapped(column_map: Dict, field: str) -> bool:
    index = (column_map or {}).get(field)
    return isinstance(index, int) and not isinstance(index, bool) and index >= 0


def columns_usable(column_map: Dict) -> bool:
    """A marks column plus an enrollment column, a name column, or both."""
    return _mapped(column_map, "marks") and any(_mapped(column_map, f) for f in IDENTITY_FIELDS)


def column_problem(column_map: Dict, headers: List[str]) -> Optional[str]:
    """Why the mapped columns cannot be used, in words for the faculty; None when fine."""
    if columns_usable(column_map):
        return None
    no_marks = not _mapped(column_map, "marks")
    no_identity = not any(_mapped(column_map, f) for f in IDENTITY_FIELDS)
    if no_marks and no_identity:
        found = ("Could not identify a marks column, nor an enrollment number or student "
                 "name column.")
    elif no_marks:
        found = "Could not identify a marks column."
    else:
        found = "Could not identify an enrollment number column or a student name column."
    detected = ", ".join(str(h).strip() for h in headers if str(h or "").strip()) or "none"
    return (f"{found} {REQUIRED_COLUMNS} Map the columns on the upload screen and try "
            f"again. Detected headers: {detected}.")


def guess_column_map(headers: List[str]) -> Dict[str, int]:
    """Best-effort mapping of sheet headers onto canonical fields."""
    mapping: Dict[str, int] = {}
    normalized = [_norm_header(h) for h in headers]
    used = set()

    for field in CANONICAL_FIELDS:
        best_index, best_rank = None, 10_000
        excluded = NOT_THE_COLUMN.get(field, ())
        for idx, header in enumerate(normalized):
            if idx in used or not header:
                continue
            if any(word.startswith(prefix) for word in header.split() for prefix in excluded):
                continue
            for rank, hint in enumerate(HEADER_HINTS[field]):
                if header == hint:
                    score = rank
                elif header.startswith(hint) or hint in header:
                    score = rank + 50
                else:
                    continue
                if score < best_rank:
                    best_rank, best_index = score, idx
                break
        if best_index is not None:
            mapping[field] = best_index
            used.add(best_index)
    return mapping


def _rows_from_csv(content: bytes) -> List[List[str]]:
    text = content.decode("utf-8-sig", errors="replace")
    sample = text[:4096]
    delimiter = ","
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        pass
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [[(cell or "").strip() for cell in row] for row in reader]


def _rows_from_xlsx(content: bytes, sheet_name: str = "") -> List[List[str]]:
    workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    sheet = workbook[sheet_name] if sheet_name and sheet_name in workbook.sheetnames \
        else workbook[workbook.sheetnames[0]]
    rows: List[List[str]] = []
    for excel_row in sheet.iter_rows(values_only=True):
        rows.append([
            "" if cell is None else (
                str(int(cell)) if isinstance(cell, float) and cell.is_integer() else str(cell)
            ).strip()
            for cell in excel_row
        ])
    workbook.close()
    return rows


def read_table(filename: str, content: bytes, sheet_name: str = "") -> List[List[str]]:
    lowered = filename.lower()
    if lowered.endswith((".csv", ".txt", ".tsv")):
        return _rows_from_csv(content)
    if lowered.endswith((".xlsx", ".xlsm", ".xltx")):
        return _rows_from_xlsx(content, sheet_name)
    raise ValueError("Unsupported file type. Upload .xlsx, .xlsm, .csv or .tsv.")


def find_header_row(rows: List[List[str]]) -> int:
    """Skip title banners like 'GOVT. INSTITUTE OF ENGINEERING' above the real header."""
    best_index, best_hits = 0, -1
    for index, row in enumerate(rows[:12]):
        hits = 0
        for cell in row:
            header = _norm_header(cell)
            if not header:
                continue
            for hints in HEADER_HINTS.values():
                if any(header == hint or hint in header for hint in hints):
                    hits += 1
                    break
        filled = sum(1 for cell in row if str(cell).strip())
        if hits > best_hits and filled >= 2:
            best_hits, best_index = hits, index
    return best_index if best_hits > 0 else 0


def extract_records(
    filename: str,
    content: bytes,
    column_map: Dict[str, int] = None,
    sheet_name: str = "",
    header_row: int = None,
) -> Tuple[List[Dict[str, str]], Dict[str, int], List[str]]:
    """Return (records, resolved column map, headers)."""
    rows = read_table(filename, content, sheet_name)
    if not rows:
        return [], {}, []

    header_index = (header_row if header_row is not None and 0 <= header_row < len(rows)
                    else find_header_row(rows))
    headers = [str(cell) for cell in rows[header_index]]

    resolved = dict(column_map or {})
    resolved = {k: int(v) for k, v in resolved.items()
                if k in CANONICAL_FIELDS and str(v).lstrip("-").isdigit() and int(v) >= 0}
    # A usable mapping from the upload screen is taken as it is: leaving the
    # enrollment (or name) column out is a choice, e.g. a "Roll No." column
    # that holds class serial numbers. Otherwise the gaps are guessed.
    if not columns_usable(resolved):
        taken = set(resolved.values())
        for field, index in guess_column_map(headers).items():
            if field not in resolved and index not in taken:
                resolved[field] = index
                taken.add(index)

    records: List[Dict[str, str]] = []
    for offset, row in enumerate(rows[header_index + 1:], start=1):
        if not any(str(cell).strip() for cell in row):
            continue

        def cell_for(field: str) -> str:
            index = resolved.get(field)
            if index is None or index >= len(row):
                return ""
            return str(row[index]).strip()

        records.append({
            "row_number": header_index + 1 + offset,
            "enrollment": cell_for("enrollment"),
            "name": cell_for("name"),
            "marks": cell_for("marks"),
        })
    return records, resolved, headers
