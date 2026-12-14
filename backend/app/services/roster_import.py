"""Bulk student roster import from Excel / CSV.

Accepts the sheets institutions actually have: any header row position, any
column order, and loose header names ("En. No", "Roll No", "Student Name",
"Sem", "Sec"). Only enrollment number and name are required.
"""
import re
from typing import Dict, List, Optional, Tuple

from . import parser

ROSTER_FIELDS: Dict[str, List[str]] = {
    "enrollment": parser.HEADER_HINTS["enrollment"],
    "name": parser.HEADER_HINTS["name"],
    "semester": ["semester", "sem", "term"],
    "section": ["section", "sec", "division", "div", "group"],
    "programme": ["programme", "program", "branch", "course of study", "degree", "stream"],
    "batch_year": ["batch", "batch year", "admission year", "year of admission", "passout"],
    "email": ["email", "e mail", "mail", "email id"],
    "courses": ["courses", "course codes", "subjects", "subject codes", "papers"],
}

REQUIRED = ("enrollment", "name")


def _norm(value) -> str:
    return parser._norm_header(value)  # noqa: SLF001 - shared helper


def guess_roster_map(headers: List[str]) -> Dict[str, int]:
    normalized = [_norm(h) for h in headers]
    mapping: Dict[str, int] = {}
    used = set()
    # Exact matches first, then containment, field by field.
    for exact in (True, False):
        for field, hints in ROSTER_FIELDS.items():
            if field in mapping:
                continue
            for idx, header in enumerate(normalized):
                if idx in used or not header:
                    continue
                hit = any(header == h for h in hints) if exact else any(
                    h in header for h in hints if len(h) > 2)
                # "name" must not swallow "father's name" style columns.
                if field == "name" and ("father" in header or "mother" in header):
                    hit = False
                if field == "enrollment" and header in ("batch",):
                    hit = False
                if hit:
                    mapping[field] = idx
                    used.add(idx)
                    break
    return mapping


def _header_row(rows: List[List[str]]) -> int:
    best, best_hits = 0, -1
    for index, row in enumerate(rows[:15]):
        mapping = guess_roster_map([str(c) for c in row])
        hits = len(mapping) + (2 if all(f in mapping for f in REQUIRED) else 0)
        if hits > best_hits:
            best, best_hits = index, hits
    return best


def clean_enrollment(raw: str) -> str:
    text = str(raw or "").strip().upper()
    if re.fullmatch(r"\d+\.0", text):  # Excel numeric cell
        text = text[:-2]
    return re.sub(r"[\s\-./]", "", text)


def parse_roster(filename: str, content: bytes,
                 column_map: Optional[Dict[str, int]] = None) -> Tuple[List[Dict], Dict[str, int], List[str], List[str]]:
    """Return (records, mapping, headers, errors)."""
    rows = parser.read_table(filename, content)
    if not rows:
        return [], {}, [], ["The file is empty."]
    header_index = _header_row(rows)
    headers = [str(c) for c in rows[header_index]]
    mapping = dict(column_map or {}) or guess_roster_map(headers)
    errors: List[str] = []
    missing = [f for f in REQUIRED if f not in mapping]
    if missing:
        return [], mapping, headers, [
            "Could not find the column for: " + ", ".join(missing)
            + ". Detected headers: " + (", ".join(h for h in headers if h) or "none") + "."
        ]

    records: List[Dict] = []
    seen = {}
    for offset, row in enumerate(rows[header_index + 1:], start=header_index + 2):
        if not any(str(c).strip() for c in row):
            continue

        def cell(field: str) -> str:
            idx = mapping.get(field)
            if idx is None or idx >= len(row):
                return ""
            return str(row[idx]).strip()

        enrollment = clean_enrollment(cell("enrollment"))
        name = " ".join(cell("name").split())
        if not enrollment and not name:
            continue
        if not enrollment:
            errors.append(f"Row {offset}: enrollment number is blank.")
            continue
        if not name:
            errors.append(f"Row {offset}: name is blank for {enrollment}.")
            continue
        if enrollment in seen:
            errors.append(f"Row {offset}: {enrollment} repeats row {seen[enrollment]}; "
                          "the later row was ignored.")
            continue
        seen[enrollment] = offset
        semester_raw = re.sub(r"[^0-9]", "", cell("semester"))
        courses = [c.strip().upper() for c in re.split(r"[,;/|]", cell("courses")) if c.strip()]
        records.append({
            "row_number": offset,
            "enrollment_no": enrollment,
            "name": name.title() if name.isupper() else name,
            "semester": int(semester_raw) if semester_raw else None,
            "section": cell("section").upper()[:8],
            "programme": cell("programme")[:120],
            "batch_year": cell("batch_year")[:16],
            "email": cell("email").lower()[:160],
            "courses": courses,
        })
    return records, mapping, headers, errors
