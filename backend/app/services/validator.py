"""Validation rule engine: structural, field-level, cross-record and statistical.

A teacher may write only names, only enrollment numbers, or both. A row needs
at least one of the two (IDENTITY_MISSING otherwise); a row with a name but no
enrollment number is valid and is matched by name. A missing value is only
reported when the sheet has that column at all, so a names-only sheet is not
flooded with "enrollment missing" warnings.
"""
import json
import re
import statistics
from typing import Dict, List, Sequence, Tuple

from sqlalchemy.orm import Session

from ..constants import RowStatus, SEVERITY_ERROR, SEVERITY_WARNING, ValidationStatus
from ..models import BatchRow, Exam, UploadBatch
from .name_utils import exact_name_keys, has_text, normalize_enrollment
from .settings_store import get_bool_setting, get_float_setting, get_setting

# Fallbacks only. The live values come from app_settings via load_rules(), so
# an examination cell can retune the rules without touching this file.
ABSENT_TOKENS = {"ab", "a", "absent", "abs", "-", "--", "na", "n/a", "nil"}
ENROLLMENT_PATTERN = re.compile(r"^[A-Z0-9]{6,20}$")
MARKS_PATTERN = re.compile(r"^\d+(\.\d+)?$")


class Rules:
    """The configurable validation rule set for one run of the validator."""

    def __init__(self, db=None):
        if db is None:
            self.enrollment_pattern = ENROLLMENT_PATTERN
            self.min_name_length = 3
            self.absent_tokens = set(ABSENT_TOKENS)
            self.allow_absent = True
            self.allow_half_marks = True
            self.allow_other_decimals = False
            self.anomalies_enabled = True
            self.outlier_zscore = 2.6
            self.uniform_share = 0.85
            self.full_marks_share = 0.40
            self.min_sample = 5
            return

        raw_pattern = get_setting(db, "enrollment_pattern", r"^[A-Z0-9]{6,20}$")
        try:
            self.enrollment_pattern = re.compile(raw_pattern)
        except re.error:
            # A bad regex must not take the whole upload down.
            self.enrollment_pattern = ENROLLMENT_PATTERN

        self.min_name_length = int(get_float_setting(db, "min_name_length", 3))
        tokens = get_setting(db, "absent_tokens",
                             "AB, A, ABS, ABSENT, -, --, NA, N/A, NIL")
        self.absent_tokens = {t.strip().lower() for t in tokens.split(",") if t.strip()}
        self.allow_absent = get_bool_setting(db, "allow_absent", True)
        self.allow_half_marks = get_bool_setting(db, "allow_half_marks", True)
        self.allow_other_decimals = get_bool_setting(db, "allow_other_decimals", False)
        self.anomalies_enabled = get_bool_setting(db, "enable_anomaly_detection", True)
        self.outlier_zscore = get_float_setting(db, "outlier_zscore", 2.6)
        self.uniform_share = get_float_setting(db, "uniform_share_percent", 85) / 100.0
        self.full_marks_share = get_float_setting(db, "full_marks_share_percent", 40) / 100.0
        self.min_sample = int(get_float_setting(db, "anomaly_min_sample", 5))


def _issue(code: str, severity: str, message: str, field: str = "") -> Dict[str, str]:
    return {"code": code, "severity": severity, "message": message, "field": field}


def _column_present(mapping: Dict, field: str, values: Sequence[str]) -> bool:
    """Whether the sheet has a column for `field` at all.

    A spreadsheet's column map names the columns that were found. A scanned
    sheet has no column map, so there a column counts as present when any row
    has a value in it."""
    index = mapping.get(field)
    if isinstance(index, bool):
        if index:
            return True
    elif isinstance(index, int) and index >= 0:
        return True
    return any(has_text(value) for value in values)


def sheet_columns(batch: UploadBatch, rows: Sequence[BatchRow]) -> Tuple[bool, bool]:
    """(has an enrollment column, has a name column) for this batch."""
    try:
        mapping = json.loads(batch.column_map or "{}")
    except (TypeError, ValueError):
        mapping = {}
    if not isinstance(mapping, dict):
        mapping = {}
    return (_column_present(mapping, "enrollment", [r.raw_enrollment for r in rows]),
            _column_present(mapping, "name", [r.raw_name for r in rows]))


def parse_marks_cell(raw: str, rules: "Rules" = None):
    """Return (value, is_absent, parse_error)."""
    rules = rules or Rules()
    text = (raw or "").strip()
    if text == "":
        return None, False, "empty"
    if text.lower() in rules.absent_tokens:
        if not rules.allow_absent:
            return None, False, "absent_not_allowed"
        return None, True, None
    cleaned = text.replace(",", ".").replace(" ", "")
    cleaned = re.sub(r"(?i)(marks|out of \d+|/\d+)$", "", cleaned).strip()
    negative = cleaned.startswith("-")
    if negative:
        cleaned = cleaned[1:]
    if not MARKS_PATTERN.match(cleaned):
        return None, False, "format"
    value = float(cleaned)
    return (-value if negative else value), False, None


def validate_batch(db: Session, batch: UploadBatch) -> Dict[str, int]:
    """Run every rule over the batch rows and persist issues + statuses."""
    rules = Rules(db)
    exam: Exam = batch.exam
    max_marks = float(exam.max_marks)
    rows: List[BatchRow] = sorted(batch.rows, key=lambda r: r.row_number)
    has_enrollment_column, has_name_column = sheet_columns(batch, rows)

    seen_enrollment: Dict[str, int] = {}
    # Rows without an enrollment number, by exact-name key: the first row
    # that wrote each name.
    seen_names: Dict[str, int] = {}
    numeric_values: List[float] = []

    for row in rows:
        issues: List[Dict[str, str]] = []
        enrollment = (row.raw_enrollment or "").strip()
        name = (row.raw_name or "").strip()
        normalized = normalize_enrollment(enrollment)
        has_name = has_text(name)

        if not normalized and not has_name:
            issues.append(_issue(
                "IDENTITY_MISSING", SEVERITY_ERROR,
                "Neither an enrollment number nor a name is written on this row, so it "
                "cannot be matched to a student. Add one of them, or skip the row.",
                "enrollment"))
        else:
            if not normalized:
                # Matched by name instead. Only worth a word when the sheet has
                # an enrollment column and this row left it empty.
                if has_enrollment_column:
                    issues.append(_issue(
                        "ENROLLMENT_MISSING", SEVERITY_WARNING,
                        f"No enrollment number is written on this row, so it will be "
                        f"matched by the name '{name}' alone.", "enrollment"))
            elif not rules.enrollment_pattern.match(normalized):
                issues.append(_issue("ENROLLMENT_FORMAT", SEVERITY_ERROR,
                                     f"'{enrollment}' is not a valid enrollment number "
                                     "format.", "enrollment"))

            if not has_name:
                if has_name_column:
                    issues.append(_issue("NAME_MISSING", SEVERITY_WARNING,
                                         "Student name is blank. Matching will rely on the "
                                         "enrollment number alone.", "name"))
            elif len(name) < rules.min_name_length:
                issues.append(_issue("NAME_TOO_SHORT", SEVERITY_WARNING,
                                     f"'{name}' is too short to verify against the roster.",
                                     "name"))

        if normalized:
            if normalized in seen_enrollment:
                issues.append(_issue(
                    "DUPLICATE_ROW", SEVERITY_ERROR,
                    f"Enrollment {enrollment} already appears on row "
                    f"{seen_enrollment[normalized]}.", "enrollment"))
            else:
                seen_enrollment[normalized] = row.row_number
        elif has_name:
            keys = exact_name_keys(name)
            earlier = sorted(seen_names[key] for key in keys if key in seen_names)
            if earlier:
                issues.append(_issue(
                    "DUPLICATE_NAME", SEVERITY_WARNING,
                    f"The name '{name}' is also written on row {earlier[0]}, and neither "
                    "row has an enrollment number. If it is the same student written "
                    "twice, keep the correct row and skip the other; if they are two "
                    "students with the same name, choose the right student for each row.",
                    "name"))
            for key in keys:
                seen_names.setdefault(key, row.row_number)

        if (row.source_note or "").strip():
            issues.append(_issue("AI_UNCERTAIN", SEVERITY_WARNING,
                                 "Read from a scanned sheet with low certainty: "
                                 f"{row.source_note.strip()} Check against the paper copy.",
                                 "marks"))

        value, is_absent, parse_error = parse_marks_cell(row.raw_marks, rules)
        row.is_absent = is_absent
        row.parsed_marks = value

        if parse_error == "empty":
            issues.append(_issue("MARKS_MISSING", SEVERITY_ERROR,
                                 "Marks cell is blank. Enter a value or mark the "
                                 "student absent.", "marks"))
        elif parse_error == "format":
            issues.append(_issue("MARKS_FORMAT", SEVERITY_ERROR,
                                 f"'{row.raw_marks}' is not a number.", "marks"))
        elif parse_error == "absent_not_allowed":
            issues.append(_issue(
                "ABSENT_NOT_ALLOWED", SEVERITY_ERROR,
                f"'{row.raw_marks}' marks this student absent, but absence "
                "entries are switched off for this examination.", "marks"))
        elif value is not None:
            if value < 0:
                issues.append(_issue("MARKS_NEGATIVE", SEVERITY_ERROR,
                                     f"Marks cannot be negative ({value:g}).", "marks"))
            elif value > max_marks:
                issues.append(_issue("MARKS_ABOVE_MAX", SEVERITY_ERROR,
                                     f"{value:g} exceeds the maximum of {max_marks:g}.",
                                     "marks"))
            else:
                fraction = round(value - int(value), 4)
                allowed = {0.0}
                if rules.allow_half_marks:
                    allowed.add(0.5)
                if fraction not in allowed and not rules.allow_other_decimals:
                    permitted = ("whole or half numbers" if rules.allow_half_marks
                                 else "whole numbers")
                    issues.append(_issue("MARKS_PRECISION", SEVERITY_WARNING,
                                         f"{value:g} uses an unusual fraction. This "
                                         f"examination expects {permitted}.",
                                         "marks"))
                numeric_values.append(value)

        row.issues = json.dumps(issues)
        row.validation_status = (
            ValidationStatus.ERROR
            if any(i["severity"] == SEVERITY_ERROR for i in issues)
            else ValidationStatus.WARNING if issues else ValidationStatus.VALID
        )

    if rules.anomalies_enabled:
        _apply_statistical_rules(rows, numeric_values, max_marks, rules)

    counts = {"valid": 0, "warning": 0, "error": 0}
    for row in rows:
        issues = json.loads(row.issues or "[]")
        row.validation_status = (
            ValidationStatus.ERROR
            if any(i["severity"] == SEVERITY_ERROR for i in issues)
            else ValidationStatus.WARNING if issues else ValidationStatus.VALID
        )
        if row.final_status == RowStatus.SKIPPED:
            pass  # A record the faculty excluded stays excluded.
        elif row.validation_status == ValidationStatus.ERROR:
            row.final_status = RowStatus.INVALID
        elif row.is_absent:
            row.final_status = RowStatus.ABSENT
        else:
            row.final_status = RowStatus.PENDING
        counts[row.validation_status.lower()] += 1

    counts["anomalies"] = sum(
        1 for row in rows
        if any(i["code"].startswith("ANOMALY") for i in json.loads(row.issues or "[]"))
    )
    counts["total"] = len(rows)
    return counts


def _apply_statistical_rules(rows: List[BatchRow], values: List[float],
                             max_marks: float, rules: "Rules" = None):
    """Flag outliers and suspicious uniformity. These are warnings, never blockers."""
    rules = rules or Rules()
    if len(values) < rules.min_sample:
        return

    mean = statistics.fmean(values)
    try:
        stdev = statistics.pstdev(values)
    except statistics.StatisticsError:
        stdev = 0.0

    full_marks_share = sum(1 for v in values if v >= max_marks) / len(values)
    identical_share = 0.0
    if values:
        most_common = max(set(values), key=values.count)
        identical_share = values.count(most_common) / len(values)

    for row in rows:
        if row.parsed_marks is None or row.is_absent:
            continue
        issues = json.loads(row.issues or "[]")
        changed = False

        if stdev > 0.01:
            z_score = abs(row.parsed_marks - mean) / stdev
            if z_score >= rules.outlier_zscore:
                issues.append(_issue(
                    "ANOMALY_OUTLIER", SEVERITY_WARNING,
                    f"{row.parsed_marks:g} is {z_score:.1f} standard deviations from the "
                    f"class average of {mean:.1f}. Confirm before submitting.", "marks"))
                changed = True

        if (identical_share >= rules.uniform_share
                and row.parsed_marks == max(set(values), key=values.count)):
            issues.append(_issue(
                "ANOMALY_UNIFORM", SEVERITY_WARNING,
                f"{identical_share * 100:.0f}% of the class carries this exact mark. "
                "Check the sheet was not filled by copy-paste.", "marks"))
            changed = True

        if full_marks_share >= rules.full_marks_share and row.parsed_marks >= max_marks:
            issues.append(_issue(
                "ANOMALY_FULL_MARKS", SEVERITY_WARNING,
                f"{full_marks_share * 100:.0f}% of the class scored full marks.", "marks"))
            changed = True

        if changed:
            row.issues = json.dumps(issues)
