"""Tiered student matching: exact enrollment, fuzzy enrollment, then fuzzy name."""
import json
from typing import Dict, List, Optional, Tuple

from rapidfuzz import fuzz, process
from sqlalchemy.orm import Session

from ..constants import (
    MatchMethod, RowStatus, SEVERITY_WARNING, ValidationStatus,
)
from ..models import BatchRow, Enrollment, Student, UploadBatch
from .name_utils import (
    confusable_enrollment, initials_expandable, normalize_enrollment,
    normalize_name, tokenize_name,
)
from .settings_store import get_float_setting


class RosterIndex:
    """Pre-computed lookup structures for one course roster."""

    def __init__(self, students: List[Student]):
        self.students = students
        self.by_enrollment: Dict[str, Student] = {}
        self.by_confusable: Dict[str, List[Student]] = {}
        self.normalized_names: Dict[int, str] = {}

        for student in students:
            key = normalize_enrollment(student.enrollment_no)
            self.by_enrollment[key] = student
            self.by_confusable.setdefault(confusable_enrollment(student.enrollment_no),
                                          []).append(student)
            self.normalized_names[student.id] = normalize_name(student.name)

        self.enrollment_keys = list(self.by_enrollment.keys())
        self.name_choices = {s.id: self.normalized_names[s.id] for s in students}


def load_roster(db: Session, batch: UploadBatch) -> List[Student]:
    course_id = batch.exam.course_id
    return (
        db.query(Student)
        .join(Enrollment, Enrollment.student_id == Student.id)
        .filter(Enrollment.course_id == course_id, Student.is_active.is_(True))
        .order_by(Student.enrollment_no)
        .all()
    )


def _directional_score(source: List[str], target: List[str]) -> float:
    """Average best-match score of every source token, weighted by token length.

    Longer tokens (surnames, given names) count for more than short ones, so a
    single shared first name cannot carry an otherwise different name over the
    threshold. This is what catches 'Tanvi Bhardwaj' sitting on the roll number
    that belongs to 'Tanvi Joshi'.
    """
    total, weight = 0.0, 0
    for token in source:
        best = max((fuzz.ratio(token, other) for other in target), default=0.0)
        total += best * len(token)
        weight += len(token)
    return total / weight if weight else 0.0


def name_similarity(file_name: str, roster_name: str) -> float:
    """0-100 similarity that tolerates word order, initials and spelling variants."""
    if not file_name or not roster_name:
        return 0.0
    left, right = tokenize_name(file_name), tokenize_name(roster_name)
    if not left or not right:
        return 0.0
    score = (_directional_score(left, right) + _directional_score(right, left)) / 2
    if initials_expandable(file_name, roster_name):
        score = max(score, 90.0)
    return round(float(score), 1)


def _candidate(student: Student, score: float, reason: str) -> Dict:
    return {
        "student_id": student.id,
        "enrollment_no": student.enrollment_no,
        "name": student.name,
        "score": round(float(score), 1),
        "reason": reason,
    }


def _best_name_candidates(index: RosterIndex, file_name: str, limit: int = 4) -> List[Dict]:
    if not file_name or not index.students:
        return []
    query = normalize_name(file_name)
    if not query:
        return []
    results = process.extract(
        query, index.name_choices, scorer=fuzz.token_set_ratio, limit=limit,
    )
    by_id = {s.id: s for s in index.students}
    candidates = []
    for _value, _score, student_id in results:
        student = by_id.get(student_id)
        if not student:
            continue
        score = name_similarity(file_name, student.name)
        candidates.append(_candidate(student, score, "Name similarity"))
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates


def match_row(
    row: BatchRow,
    index: RosterIndex,
    auto_threshold: float,
    review_threshold: float,
    name_threshold: float,
) -> Tuple[Optional[Student], str, float, float, List[Dict]]:
    """Return (student, method, match_score, name_score, candidates)."""
    raw_enrollment = (row.raw_enrollment or "").strip()
    normalized = normalize_enrollment(raw_enrollment)
    candidates: List[Dict] = []

    # Tier 1 - exact enrollment.
    student = index.by_enrollment.get(normalized)
    if student:
        score = name_similarity(row.raw_name, student.name)
        return student, MatchMethod.EXACT, 100.0, score, [
            _candidate(student, 100.0, "Exact enrollment number")
        ]

    # Tier 2 - confusable-character enrollment (O/0, I/1, S/5).
    if normalized:
        confusable = confusable_enrollment(raw_enrollment)
        bucket = index.by_confusable.get(confusable, [])
        if len(bucket) == 1:
            student = bucket[0]
            name_score = name_similarity(row.raw_name, student.name)
            return student, MatchMethod.FUZZY_ENROLLMENT, 96.0, name_score, [
                _candidate(student, 96.0, "Enrollment differs only by confusable characters")
            ]

        # Tier 2b - single-character edit distance on the enrollment number.
        near = process.extract(
            normalized, index.enrollment_keys, scorer=fuzz.ratio, limit=3, score_cutoff=80,
        )
        for key, score, _ in near:
            near_student = index.by_enrollment[key]
            candidates.append(_candidate(near_student, score, "Similar enrollment number"))

    # Tier 3 - name based.
    name_candidates = _best_name_candidates(index, row.raw_name)
    seen = {c["student_id"] for c in candidates}
    for candidate in name_candidates:
        if candidate["student_id"] not in seen:
            candidates.append(candidate)
            seen.add(candidate["student_id"])

    candidates.sort(key=lambda c: c["score"], reverse=True)

    if candidates:
        top = candidates[0]
        runner_up = candidates[1]["score"] if len(candidates) > 1 else 0.0
        unambiguous = (top["score"] - runner_up) >= 6.0
        method = (MatchMethod.FUZZY_ENROLLMENT
                  if top["reason"].startswith("Similar enrollment")
                  else MatchMethod.FUZZY_NAME)
        student = next(s for s in index.students if s.id == top["student_id"])
        name_score = name_similarity(row.raw_name, student.name)

        if top["score"] >= auto_threshold and unambiguous:
            return student, method, top["score"], name_score, candidates[:4]
        if top["score"] >= review_threshold:
            return None, method, top["score"], name_score, candidates[:4]

    return None, MatchMethod.NONE, candidates[0]["score"] if candidates else 0.0, 0.0, \
        candidates[:4]



def build_recommendation(
    row: BatchRow,
    student: Optional[Student],
    method: str,
    score: float,
    name_score: float,
    candidates: List[Dict],
    name_threshold: float,
) -> Dict:
    """Explain, in plain language, what the matcher concluded and why.

    This powers the recommendation panel in the UI. It is advisory only: the
    system never acts on it, a person has to accept it.
    """
    top = candidates[0] if candidates else None
    runner_up = candidates[1] if len(candidates) > 1 else None
    signals: List[str] = []
    cautions: List[str] = []

    raw_enrollment = (row.raw_enrollment or "").strip()
    raw_name = (row.raw_name or "").strip()

    if method == MatchMethod.EXACT:
        signals.append(
            f"Enrollment number {raw_enrollment} matches the roster exactly."
        )
    elif method == MatchMethod.FUZZY_ENROLLMENT and top:
        signals.append(
            f"'{raw_enrollment}' is not on the roster, but it resolves to "
            f"{top['enrollment_no']} once characters that are routinely mistyped "
            f"(O/0, I/1, S/5, B/8, Z/2) are folded together."
        )
    elif method == MatchMethod.FUZZY_NAME and top:
        signals.append(
            f"The enrollment number could not be resolved, so the decision rests "
            f"on the name '{raw_name}' resembling '{top['name']}' at "
            f"{top['score']:.0f}%."
        )

    if student and raw_name:
        if name_score >= 95:
            signals.append(
                f"The name in the sheet and the name on the roster agree at "
                f"{name_score:.0f}% after normalising spelling variants and word order."
            )
        elif name_score >= name_threshold:
            signals.append(
                f"Name agreement is {name_score:.0f}% — acceptable, but not exact."
            )
        else:
            cautions.append(
                f"The sheet says '{raw_name}' while the roster says '{student.name}'. "
                f"They agree only {name_score:.0f}%. A roll number can be correct and "
                f"still belong to a different student, so this needs a human decision."
            )

    if runner_up and top and (top["score"] - runner_up["score"]) < 6.0:
        cautions.append(
            f"{runner_up['name']} ({runner_up['enrollment_no']}) scores "
            f"{runner_up['score']:.0f}%, within 6 points of the top suggestion. "
            f"The two cannot be separated confidently."
        )

    if not candidates:
        cautions.append(
            "No student on this course roster resembles this record at all. It may "
            "belong to a different course, or the row may be a stray entry."
        )

    if row.is_absent:
        signals.append("The marks cell reads as absent, so no mark will be entered.")

    if student:
        headline = f"Enter these marks against {student.enrollment_no} — {student.name}"
        action = "accept" if not cautions else "review"
    elif top:
        headline = f"Possible match: {top['enrollment_no']} — {top['name']}"
        action = "review"
    else:
        headline = "No recommendation available"
        action = "manual"

    return {
        "headline": headline,
        "action": action,
        "student_id": student.id if student else (top["student_id"] if top else None),
        "confidence": round(float(score), 1),
        "name_confidence": round(float(name_score), 1),
        "method": method,
        "signals": signals,
        "cautions": cautions,
        "alternatives": candidates[1:4],
        "advisory": "This is a suggestion. Marks are only submitted after a person "
                    "approves the batch.",
    }

def match_batch(db: Session, batch: UploadBatch) -> Dict[str, int]:
    auto_threshold = get_float_setting(db, "auto_accept_threshold", 92.0)
    review_threshold = get_float_setting(db, "review_threshold", 72.0)
    name_threshold = get_float_setting(db, "name_mismatch_threshold", 62.0)

    index = RosterIndex(load_roster(db, batch))
    counts = {"matched": 0, "review": 0, "unmatched": 0, "invalid": 0,
              "absent": 0, "skipped": 0}

    for row in batch.rows:
        if row.final_status == RowStatus.SKIPPED:
            counts["skipped"] = counts.get("skipped", 0) + 1
            continue
        if row.validation_status == ValidationStatus.ERROR:
            row.final_status = RowStatus.INVALID
            counts["invalid"] += 1
            blocking = [
                i["message"] for i in json.loads(row.issues or "[]")
                if i.get("severity") == "error"
            ]
            row.recommendation = json.dumps({
                "headline": "Fix this record before it can be matched",
                "action": "manual",
                "student_id": None,
                "confidence": 0.0,
                "name_confidence": 0.0,
                "method": MatchMethod.NONE,
                "signals": [],
                "cautions": blocking or ["This record failed validation."],
                "alternatives": [],
                "advisory": "Matching is not attempted while a record has blocking "
                            "errors. Correct the value or skip the record.",
            })
            continue
        if row.match_method == MatchMethod.MANUAL and row.matched_student_id:
            # The faculty already decided this record. Re-running matching must
            # never overturn a human decision, so the status is recomputed from
            # that decision rather than re-derived from the matching tiers.
            if row.is_absent:
                row.final_status = RowStatus.ABSENT
                counts["absent"] += 1
            else:
                row.final_status = RowStatus.READY
                counts["matched"] += 1
            row.recommendation = json.dumps({
                "headline": f"Bound to {row.student.enrollment_no} — {row.student.name} "
                            f"by a faculty decision" if row.student else "Resolved manually",
                "action": "resolved",
                "student_id": row.matched_student_id,
                "confidence": 100.0,
                "name_confidence": row.name_score,
                "method": MatchMethod.MANUAL,
                "signals": ["A person chose this student. The matcher does not "
                            "override human decisions."],
                "cautions": [],
                "alternatives": [],
                "advisory": "Manual decisions are recorded in the audit log.",
            })
            continue

        student, method, score, name_score, candidates = match_row(
            row, index, auto_threshold, review_threshold, name_threshold,
        )

        row.match_method = method
        row.match_score = float(score)
        row.name_score = float(name_score)
        row.candidates = json.dumps(candidates)
        row.matched_student_id = student.id if student else None
        row.recommendation = json.dumps(build_recommendation(
            row, student, method, score, name_score, candidates, name_threshold,
        ))

        issues = json.loads(row.issues or "[]")
        issues = [i for i in issues if not i["code"].startswith("MATCH_")]

        if student is None:
            row.final_status = RowStatus.REVIEW if candidates else RowStatus.INVALID
            issues.append({
                "code": "MATCH_AMBIGUOUS" if candidates else "MATCH_NOT_FOUND",
                "severity": SEVERITY_WARNING if candidates else "error",
                "message": (
                    "More than one roster student could be meant here. Pick the correct one."
                    if candidates else
                    "No student on this course roster matches this row."
                ),
                "field": "enrollment",
            })
            if candidates:
                counts["review"] += 1
            else:
                counts["unmatched"] += 1
        else:
            if row.is_absent:
                row.final_status = RowStatus.ABSENT
                counts["absent"] += 1
            elif name_score < name_threshold and (row.raw_name or "").strip():
                row.final_status = RowStatus.REVIEW
                issues.append({
                    "code": "MATCH_NAME_MISMATCH",
                    "severity": SEVERITY_WARNING,
                    "message": (
                        f"Enrollment matches {student.enrollment_no} but the sheet says "
                        f"'{row.raw_name}' and the roster says '{student.name}' "
                        f"({name_score:.0f}% similar). Confirm this is the right student."
                    ),
                    "field": "name",
                })
                counts["review"] += 1
            elif any(i["code"] == "AI_UNCERTAIN" for i in issues):
                # A value read from a scan that the AI was unsure of is never
                # accepted automatically, however good the roster match.
                row.final_status = RowStatus.REVIEW
                counts["review"] += 1
            elif method != MatchMethod.EXACT:
                row.final_status = RowStatus.REVIEW
                issues.append({
                    "code": "MATCH_FUZZY",
                    "severity": SEVERITY_WARNING,
                    "message": (
                        f"Matched to {student.enrollment_no} ({student.name}) at "
                        f"{score:.0f}% confidence rather than an exact enrollment match."
                    ),
                    "field": "enrollment",
                })
                counts["review"] += 1
            else:
                row.final_status = RowStatus.READY
                counts["matched"] += 1

        row.issues = json.dumps(issues)

    _flag_duplicate_students(batch, counts)
    counts["total"] = len(batch.rows)
    return counts


def _flag_duplicate_students(batch: UploadBatch, counts: Dict[str, int]) -> None:
    """Catch two rows that resolve to the same student.

    The DUPLICATE_ROW rule in the validator compares raw enrollment text, so it
    misses the case where one row is typed correctly and another is typed with a
    confusable character - both then match the same roster student. Submitting
    both would overwrite one mark with the other, silently.
    """
    seen: Dict[int, List[BatchRow]] = {}
    for row in batch.rows:
        if row.final_status == RowStatus.SKIPPED or not row.matched_student_id:
            continue
        seen.setdefault(row.matched_student_id, []).append(row)

    for rows in seen.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r: r.row_number)
        student = rows[0].student
        where = ", ".join(str(r.row_number) for r in rows)
        for row in rows:
            issues = json.loads(row.issues or "[]")
            if any(i["code"] == "MATCH_DUPLICATE_STUDENT" for i in issues):
                continue
            issues.append({
                "code": "MATCH_DUPLICATE_STUDENT",
                "severity": SEVERITY_WARNING,
                "message": (
                    f"Rows {where} all resolve to "
                    f"{student.enrollment_no if student else 'the same student'}"
                    f"{f' ({student.name})' if student else ''}. Only one mark can "
                    "be submitted; choose which row is correct and skip the rest."
                ),
                "field": "enrollment",
            })
            row.issues = json.dumps(issues)
            if row.final_status == RowStatus.READY:
                row.final_status = RowStatus.REVIEW
                counts["matched"] = max(0, counts.get("matched", 0) - 1)
                counts["review"] = counts.get("review", 0) + 1
