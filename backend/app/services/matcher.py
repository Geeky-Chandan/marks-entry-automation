"""Student matching: tie every row of a mark sheet to one roster student.

Rows WITH an enrollment number keep the enrollment tiers:

1. the exact enrollment number                         -> EXACT
2. the same number once confusable characters fold     -> FUZZY_ENROLLMENT
3. near numbers, then the written name                 -> FUZZY_ENROLLMENT / FUZZY_NAME

Only an exact number whose name agrees with the roster is accepted without a
person.

Rows WITHOUT one (a teacher may write only names) are matched by name. The row
is accepted without a person (NAME_EXACT) only when the written name is exactly
one roster student's name (name_utils.exact_name_keys says what "exactly"
allows: case, spacing, dots, hyphens, word order, titles, and the short forms
Kr / Md / Mohd), no other roster student has that name or a longer name
containing it, and no other row of the sheet already has that student.
Everything else - initials ('R. Khanna'), part of a name, a misspelling, a
name that fits two students ('Harshit R.') - is held for review with the
candidates and a plain recommendation, and an initial may make one student
the top suggestion but never accepts it.

A wrong automatic match puts marks on the wrong student in a government
portal, so whenever anything is in doubt the row waits for a person. After
matching, rows bound to the same student are all held, so one mark can never
silently overwrite another.
"""
import json
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple

from rapidfuzz import fuzz, process
from sqlalchemy.orm import Session

from ..constants import (
    MatchMethod, RowStatus, SEVERITY_ERROR, SEVERITY_WARNING, ValidationStatus,
)
from ..models import BatchRow, Enrollment, Student, UploadBatch
from .name_utils import (
    confusable_enrollment, exact_name_keys, initials_expandable, name_words,
    normalize_enrollment, normalize_name, short_forms_used, tokenize_name,
)
from .settings_store import get_float_setting

# Two suggestions closer than this (0-100 points) cannot be told apart.
AMBIGUITY_MARGIN = 6.0
# Confidence shown for a name that is exactly one roster name but also part of
# a longer one ('Vaibhav' when Vaibhav and Vaibhav Singh are both enrolled):
# probably right, but a person must confirm it.
PARTIAL_NAME_CONFIDENCE = 80.0
# A name that is not exactly a roster name ('R. Khanna', 'Harshith Rana') is a
# guess however similar it reads: its confidence stays below the 92% line, so
# "Accept all above 92%" never sweeps it up. name_score keeps the similarity.
NAME_GUESS_CEILING = 90.0
# Roster names offered for a row matched by name.
NAME_CANDIDATES = 5

ADVISORY = ("This is a suggestion. Marks are only submitted after a person approves "
            "the batch.")
NAME_ROW_SIGNAL = ("There is no enrollment number on this row, so the student was found "
                   "by name.")
# Rows the automation may type into the portal (serializers.submittable_rows).
SUBMITTABLE = (RowStatus.READY, RowStatus.ABSENT, RowStatus.SUBMITTED, RowStatus.FAILED)


class RosterIndex:
    """Pre-computed lookup structures for one course roster."""

    def __init__(self, students: List[Student]):
        self.students = students
        self.by_id: Dict[int, Student] = {s.id: s for s in students}
        self.by_enrollment: Dict[str, Student] = {}
        self.by_confusable: Dict[str, List[Student]] = {}
        self.normalized_names: Dict[int, str] = {}
        # Exact-name comparison: key -> students, and each student's word sets.
        self.by_name_key: Dict[str, List[Student]] = {}
        self.name_word_sets: Dict[int, List[FrozenSet[str]]] = {}

        for student in students:
            key = normalize_enrollment(student.enrollment_no)
            self.by_enrollment[key] = student
            self.by_confusable.setdefault(confusable_enrollment(student.enrollment_no),
                                          []).append(student)
            self.normalized_names[student.id] = normalize_name(student.name)
            keys = exact_name_keys(student.name)
            for name_key in sorted(keys):
                bucket = self.by_name_key.setdefault(name_key, [])
                if student not in bucket:
                    bucket.append(student)
            self.name_word_sets[student.id] = [frozenset(k.split()) for k in keys]

        self.enrollment_keys = list(self.by_enrollment.keys())
        self.name_choices = {s.id: self.normalized_names[s.id] for s in students}

    def exact_name_matches(self, written: str) -> List[Student]:
        """Roster students whose name is exactly the written name."""
        found: Dict[int, Student] = {}
        for key in exact_name_keys(written):
            for student in self.by_name_key.get(key, []):
                found[student.id] = student
        return sorted(found.values(), key=lambda s: s.enrollment_no)

    def longer_names_containing(self, written: str, exclude: Iterable[int]) -> List[Student]:
        """Roster students whose name has every word of `written` and more.

        'Vaibhav' is contained in 'Vaibhav Singh': a teacher who writes only a
        first name may mean either student."""
        skip = set(exclude)
        written_sets = [frozenset(k.split()) for k in exact_name_keys(written)]
        found = []
        for student in self.students:
            if student.id in skip:
                continue
            theirs = self.name_word_sets.get(student.id, [])
            if any(mine < their for mine in written_sets for their in theirs):
                found.append(student)
        return sorted(found, key=lambda s: s.enrollment_no)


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
    candidates = []
    for _value, _score, student_id in results:
        student = index.by_id.get(student_id)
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
    """The enrollment tiers. Return (student, method, match_score, name_score, candidates)."""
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
        unambiguous = (top["score"] - runner_up) >= AMBIGUITY_MARGIN
        method = (MatchMethod.FUZZY_ENROLLMENT
                  if top["reason"].startswith("Similar enrollment")
                  else MatchMethod.FUZZY_NAME)
        student = index.by_id[top["student_id"]]
        name_score = name_similarity(row.raw_name, student.name)

        if top["score"] >= auto_threshold and unambiguous:
            return student, method, top["score"], name_score, candidates[:4]
        if top["score"] >= review_threshold:
            return None, method, top["score"], name_score, candidates[:4]

    return None, MatchMethod.NONE, candidates[0]["score"] if candidates else 0.0, 0.0, \
        candidates[:4]


def _uncertain_reading_caution(row: BatchRow) -> Optional[str]:
    note = (row.source_note or "").strip()
    if not note:
        return None
    return (f"This row was read from a paper sheet with low certainty: {note} Compare it "
            "with the paper before accepting.")


def build_recommendation(
    row: BatchRow,
    student: Optional[Student],
    method: str,
    score: float,
    name_score: float,
    candidates: List[Dict],
    name_threshold: float,
) -> Dict:
    """Explain, in plain language, what the matcher concluded for an enrollment row.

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

    if runner_up and top and (top["score"] - runner_up["score"]) < AMBIGUITY_MARGIN:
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

    uncertain = _uncertain_reading_caution(row)
    if uncertain:
        cautions.append(uncertain)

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
        "advisory": ADVISORY,
    }


# ----------------------------------------------------------- name-only rows
def _quoted(text: str) -> str:
    return f"'{text}'"


def _who(student) -> str:
    """'Rishabh Khanna (03119051724)' for a Student or a candidate dict."""
    if isinstance(student, dict):
        return f"{student['name']} ({student['enrollment_no']})"
    return f"{student.name} ({student.enrollment_no})"


def _join(items: Iterable[str]) -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _issue(code: str, message: str, severity: str = SEVERITY_WARNING,
           field: str = "name") -> Dict[str, str]:
    return {"code": code, "severity": severity, "message": message, "field": field}


def _short_form_note(written: str, student: Student) -> str:
    """' (Kr read as Kumar)' when a short form made the names equal, else ''."""
    if sorted(name_words(written)) == sorted(name_words(student.name)):
        return ""
    roster_words = set()
    for key in exact_name_keys(student.name):
        roster_words.update(key.split())
    parts = []
    for word, readings in short_forms_used(written):
        reading = next((r for r in readings if r in roster_words), readings[0])
        parts.append(f"{word.capitalize()} read as {reading.capitalize()}")
    return f" ({', '.join(parts)})" if parts else ""


def _has_initial(written: str) -> bool:
    return any(len(word) == 1 for word in name_words(written))


def _name_candidates(index: RosterIndex, written: str) -> List[Dict]:
    """Roster names closest to a written name, best first (0-100).

    Every student the written initials fit is included, so 'Harshit R.' always
    lists both Harshit Rana and Harshit Rawat."""
    pool: Dict[int, Dict] = {
        c["student_id"]: c for c in _best_name_candidates(index, written, limit=8)
    }
    if _has_initial(written):
        for student in index.students:
            if initials_expandable(written, student.name):
                pool[student.id] = _candidate(student, name_similarity(written, student.name),
                                              "Initials fit this name")
    return sorted(pool.values(), key=lambda c: (-c["score"], c["enrollment_no"]))


def _taken_caution(student_id: int, taken: Dict[int, BatchRow], index: RosterIndex) -> List[str]:
    if student_id not in taken:
        return []
    student = index.by_id.get(student_id)
    label = _who(student) if student else "this student"
    return [f"Row {taken[student_id].row_number} is already matched to {label}. Only one "
            "mark can be submitted per student."]


def _match_name_only(row: BatchRow, index: RosterIndex, taken: Dict[int, BatchRow],
                     review_threshold: float, codes: Iterable[str]) -> Dict:
    """Decide a row that has a name but no enrollment number.

    Returns student (bound, or None), method, score, name_score, candidates,
    issue (a MATCH_* issue to add, or None), hold (bound but must wait for a
    person) and the recommendation."""
    written = (row.raw_name or "").strip()
    codes = set(codes)
    signals: List[str] = [NAME_ROW_SIGNAL]
    cautions: List[str] = []
    issue: Optional[Dict[str, str]] = None
    student: Optional[Student] = None
    suggestion: Optional[Dict] = None
    method, score, name_score = MatchMethod.NONE, 0.0, 0.0
    headline, action = "", "review"

    exact = index.exact_name_matches(written)
    if len(exact) == 1:
        match = exact[0]
        longer = index.longer_names_containing(written, {match.id})
        initials = ([s for s in index.students if s.id != match.id and s not in longer
                     and initials_expandable(written, s.name)]
                    if _has_initial(written) else [])
        others = longer + initials
        candidates = [_candidate(match, 100.0, "Exact name")] + [
            _candidate(s, name_similarity(written, s.name), "Has every word of this name")
            for s in longer] + [
            _candidate(s, name_similarity(written, s.name), "Initials fit this name")
            for s in initials]
        signals.append(f"{_quoted(written)} is exactly the roster name of "
                       f"{_who(match)}{_short_form_note(written, match)}.")
        method, name_score = MatchMethod.NAME_EXACT, 100.0
        if others:
            # A short name that is also part of a longer one, or initials that
            # fit someone else too: likely, not sure.
            listed = _join(_who(s) for s in others[:3])
            overlap = []
            if longer:
                overlap.append(f"{_quoted(written)} is also part of the name of "
                               f"{_join(_who(s) for s in longer[:3])}.")
            if initials:
                overlap.append(f"Its initials also fit {_join(_who(s) for s in initials[:3])}.")
            cautions.append(" ".join(overlap) + " A teacher writing a short name may mean "
                            "another student, so it is not accepted automatically.")
            issue = _issue("MATCH_NAME_UNCONFIRMED",
                           f"{_quoted(written)} matches {_who(match)} exactly, but it could "
                           f"also mean {listed}. Confirm which student is meant.")
            suggestion, score = candidates[0], PARTIAL_NAME_CONFIDENCE
            cautions += _taken_caution(match.id, taken, index)
        else:
            signals.append("No other student on this roster has this name.")
            student, score = match, 100.0
            cautions += _taken_caution(match.id, taken, index)
            if "NAME_TOO_SHORT" in codes:
                text = (f"{_quoted(written)} matches {_who(match)} exactly, but a name this "
                        "short is not accepted automatically. Confirm it against the paper "
                        "sheet.")
                cautions.append(text)
                issue = _issue("MATCH_NAME_UNCONFIRMED", text)
            if "DUPLICATE_NAME" in codes:
                cautions.append("The same name is written on another row of this sheet that "
                                "has no enrollment number either.")
            if row.is_absent:
                signals.append("The marks cell reads as absent, so no mark will be entered.")
    elif len(exact) > 1:
        candidates = [_candidate(s, 100.0, "Exact name") for s in exact]
        text = (f"{len(exact)} students on this roster are called {_quoted(written)}: "
                f"{_join(_who(s) for s in exact)}. The name alone cannot tell them apart, so "
                "choose the right one (the class register or the paper sheet will say which).")
        cautions.append(text)
        issue = _issue("MATCH_NAME_AMBIGUOUS", text)
        method, name_score = MatchMethod.NAME_EXACT, 100.0
        score = round(100.0 / len(exact), 1)
        headline = (f"Choose the student: {len(exact)} students on this roster are called "
                    f"{_quoted(written)}")
    else:
        candidates = _name_candidates(index, written)
        if candidates:
            top = candidates[0]
            tied = [c for c in candidates if top["score"] - c["score"] < AMBIGUITY_MARGIN]
            name_score = top["score"]
            if top["score"] < review_threshold:
                method, score = MatchMethod.NONE, top["score"]
                cautions.append(f"No student on this course roster has a name close to "
                                f"{_quoted(written)}; the nearest, {_who(top)}, is only "
                                f"{top['score']:.0f}% similar. The student may belong to "
                                "another course, or the name may have been misread.")
                issue = _issue("MATCH_NAME_UNKNOWN",
                               f"{_quoted(written)} is not a name on this course roster (the "
                               f"nearest is {_who(top)} at {top['score']:.0f}%). Choose a "
                               "student only if you are sure; otherwise skip this row.")
                headline = f"No student on this roster is called {_quoted(written)}"
                action = "manual"
            elif len(tied) > 1:
                method = MatchMethod.FUZZY_NAME
                score = round(top["score"] / len(tied), 1)
                listed = _join(_who(c) for c in tied)
                if _has_initial(written) and all(
                        initials_expandable(written, c["name"]) for c in tied):
                    reason = (f"{_quoted(written)} gives only an initial, and it fits "
                              f"{listed} equally well.")
                else:
                    reason = f"{_quoted(written)} is about equally close to {listed}."
                text = reason + " Check the paper sheet and choose the right student."
                cautions.append(text)
                issue = _issue("MATCH_NAME_AMBIGUOUS", text)
                headline = f"Choose the student: {_quoted(written)} fits {len(tied)} students"
            else:
                method, score = MatchMethod.FUZZY_NAME, min(top["score"], NAME_GUESS_CEILING)
                suggestion = top
                runner = candidates[1] if len(candidates) > 1 else None
                signals.append(f"The closest roster name is {_who(top)} at "
                               f"{top['score']:.0f}%" + (
                                   f"; the next closest, {runner['name']}, scores "
                                   f"{runner['score']:.0f}%." if runner else "."))
                top_words = set()
                for key in exact_name_keys(top["name"]):
                    top_words.update(key.split())
                mine = [set(k.split()) for k in exact_name_keys(written)]
                if _has_initial(written) and initials_expandable(written, top["name"]):
                    why = (f"{_quoted(written)} uses an initial, so it is not a full name. "
                           f"{top['name']} is the only student on this roster it fits, but a "
                           "name with initials is never accepted automatically.")
                elif any(words < top_words for words in mine):
                    why = (f"{_quoted(written)} is only part of the roster name "
                           f"{top['name']}, and a partial name is never accepted "
                           "automatically.")
                else:
                    why = (f"{_quoted(written)} is not spelled exactly like the roster name "
                           f"{top['name']}, and a name that differs is never accepted "
                           "automatically.")
                cautions.append(why)
                cautions += _taken_caution(top["student_id"], taken, index)
                issue = _issue("MATCH_NAME_UNCONFIRMED",
                               f"{_quoted(written)} is not exactly a roster name. The closest "
                               f"is {_who(top)} ({top['score']:.0f}%). Confirm it against the "
                               "paper sheet before accepting.")
        else:
            issue = _issue("MATCH_NOT_FOUND",
                           "No student on this course roster matches this row.",
                           severity=SEVERITY_ERROR)
            cautions.append(f"Nothing on this course roster resembles {_quoted(written)}. "
                            "Write the enrollment number on the row, or skip it.")
            headline, action = "No recommendation available", "manual"
    # Every student who shares the exact name stays listed, however many.
    candidates = candidates[:max(NAME_CANDIDATES, len(exact))]

    uncertain = _uncertain_reading_caution(row)
    if uncertain:
        cautions.append(uncertain)

    if student is not None:
        headline = f"Enter these marks against {student.enrollment_no} — {student.name}"
        action = "accept" if not cautions else "review"
        alternatives = candidates[1:4]
    elif suggestion is not None:
        headline = f"Possible match: {suggestion['enrollment_no']} — {suggestion['name']}"
        alternatives = [c for c in candidates if c["student_id"] != suggestion["student_id"]][:3]
    else:
        alternatives = candidates[:4]

    recommendation = {
        "headline": headline,
        "action": action,
        "student_id": (student.id if student is not None
                       else suggestion["student_id"] if suggestion is not None else None),
        "confidence": round(float(score), 1),
        "name_confidence": round(float(name_score), 1),
        "method": method,
        "signals": signals,
        "cautions": cautions,
        "alternatives": alternatives,
        "advisory": ADVISORY,
    }
    return {
        "student": student, "method": method, "score": float(score),
        "name_score": float(name_score), "candidates": candidates, "issue": issue,
        "hold": bool(cautions), "recommendation": recommendation,
    }


# ------------------------------------------------------------------ batches
def _invalid_recommendation(row: BatchRow) -> Dict:
    blocking = [
        i["message"] for i in json.loads(row.issues or "[]")
        if i.get("severity") == SEVERITY_ERROR
    ]
    return {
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
    }


def _manual_recommendation(row: BatchRow) -> Dict:
    return {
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
    }


def _settle_enrollment_row(row: BatchRow, index: RosterIndex, thresholds: Tuple[float, ...],
                           counts: Dict[str, int]) -> None:
    auto_threshold, review_threshold, name_threshold = thresholds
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
            "severity": SEVERITY_WARNING if candidates else SEVERITY_ERROR,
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
    # Every doubt is checked before absence: a doubtful row marked absent
    # would otherwise mark the wrong student absent on the portal unseen.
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
        # A value read from a paper sheet with low certainty is never accepted
        # automatically, however good the roster match.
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
    elif row.is_absent:
        row.final_status = RowStatus.ABSENT
        counts["absent"] += 1
    else:
        row.final_status = RowStatus.READY
        counts["matched"] += 1

    row.issues = json.dumps(issues)


def _settle_name_row(row: BatchRow, index: RosterIndex, taken: Dict[int, BatchRow],
                     review_threshold: float, counts: Dict[str, int]) -> None:
    issues = [i for i in json.loads(row.issues or "[]")
              if not i["code"].startswith("MATCH_")]
    result = _match_name_only(row, index, taken, review_threshold,
                              (i["code"] for i in issues))
    student = result["student"]

    row.match_method = result["method"]
    row.match_score = result["score"]
    row.name_score = result["name_score"]
    row.candidates = json.dumps(result["candidates"])
    row.matched_student_id = student.id if student is not None else None
    row.recommendation = json.dumps(result["recommendation"])
    if result["issue"]:
        issues.append(result["issue"])

    if student is None:
        if result["candidates"]:
            row.final_status = RowStatus.REVIEW
            counts["review"] += 1
        else:
            row.final_status = RowStatus.INVALID
            counts["unmatched"] += 1
    elif result["hold"] or any(i["code"] == "AI_UNCERTAIN" for i in issues):
        row.final_status = RowStatus.REVIEW
        counts["review"] += 1
    elif row.is_absent:
        row.final_status = RowStatus.ABSENT
        counts["absent"] += 1
    else:
        row.final_status = RowStatus.READY
        counts["matched"] += 1

    row.issues = json.dumps(issues)


def match_batch(db: Session, batch: UploadBatch) -> Dict[str, int]:
    auto_threshold = get_float_setting(db, "auto_accept_threshold", 92.0)
    review_threshold = get_float_setting(db, "review_threshold", 72.0)
    name_threshold = get_float_setting(db, "name_mismatch_threshold", 62.0)
    thresholds = (auto_threshold, review_threshold, name_threshold)

    index = RosterIndex(load_roster(db, batch))
    counts = {"matched": 0, "review": 0, "unmatched": 0, "invalid": 0,
              "absent": 0, "skipped": 0}

    # Students already bound to a row. Rows with an enrollment number (and
    # faculty decisions) are settled first, so a row matched only by name can
    # never take a student whose number is written elsewhere on the sheet.
    taken: Dict[int, BatchRow] = {}
    name_rows: List[BatchRow] = []

    for row in sorted(batch.rows, key=lambda r: (r.row_number, r.id or 0)):
        if row.final_status == RowStatus.SKIPPED:
            counts["skipped"] = counts.get("skipped", 0) + 1
            continue
        if row.validation_status == ValidationStatus.ERROR:
            row.final_status = RowStatus.INVALID
            counts["invalid"] += 1
            row.recommendation = json.dumps(_invalid_recommendation(row))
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
            row.recommendation = json.dumps(_manual_recommendation(row))
            taken.setdefault(row.matched_student_id, row)
            continue
        if not normalize_enrollment(row.raw_enrollment):
            name_rows.append(row)
            continue

        _settle_enrollment_row(row, index, thresholds, counts)
        if row.matched_student_id:
            taken.setdefault(row.matched_student_id, row)

    for row in name_rows:
        _settle_name_row(row, index, taken, review_threshold, counts)
        if row.matched_student_id:
            taken.setdefault(row.matched_student_id, row)

    _flag_duplicate_students(batch, index, counts)
    counts["total"] = len(batch.rows)
    return counts


def _flag_duplicate_students(batch: UploadBatch, index: RosterIndex,
                             counts: Dict[str, int]) -> None:
    """Hold every row of a group that resolves to the same student.

    The DUPLICATE_ROW rule in the validator compares raw enrollment text, so it
    misses the case where one row is typed correctly and another is typed with a
    confusable character, or where one row has the number and another only the
    name - all of them then match the same roster student. Submitting both
    would overwrite one mark (or an absence) with the other, silently.
    """
    seen: Dict[int, List[BatchRow]] = {}
    for row in batch.rows:
        if row.final_status == RowStatus.SKIPPED or not row.matched_student_id:
            continue
        seen.setdefault(row.matched_student_id, []).append(row)

    for student_id, rows in seen.items():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r: r.row_number)
        student = index.by_id.get(student_id) or rows[0].student
        where = ", ".join(str(r.row_number) for r in rows)
        caution = (f"Rows {where} all resolve to this student. Only one of them can be "
                   "submitted: keep the correct row and skip the others.")
        for row in rows:
            issues = json.loads(row.issues or "[]")
            if not any(i["code"] == "MATCH_DUPLICATE_STUDENT" for i in issues):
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
            try:
                recommendation = json.loads(row.recommendation or "{}")
            except json.JSONDecodeError:
                recommendation = {}
            if isinstance(recommendation, dict) and recommendation:
                cautions = recommendation.setdefault("cautions", [])
                if caution not in cautions:
                    cautions.append(caution)
                if recommendation.get("action") in ("accept", "resolved"):
                    recommendation["action"] = "review"
                row.recommendation = json.dumps(recommendation)
            if row.final_status == RowStatus.READY:
                row.final_status = RowStatus.REVIEW
                counts["matched"] = max(0, counts.get("matched", 0) - 1)
                counts["review"] = counts.get("review", 0) + 1
            elif row.final_status == RowStatus.ABSENT:
                row.final_status = RowStatus.REVIEW
                counts["absent"] = max(0, counts.get("absent", 0) - 1)
                counts["review"] = counts.get("review", 0) + 1


def duplicate_binding_problems(batch: UploadBatch) -> List[str]:
    """Rows that would each send a mark for the same student, one line per student.

    Matching holds such rows for review, but a person can still accept or put
    back two rows for one student. The approval gate refuses the batch while
    any remain, so one mark can never silently overwrite another on the portal.
    """
    groups: Dict[int, List[BatchRow]] = {}
    for row in batch.rows:
        if row.final_status in SUBMITTABLE and row.matched_student_id:
            groups.setdefault(row.matched_student_id, []).append(row)
    problems = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda r: r.row_number)
        student = rows[0].student
        who = (f"{student.enrollment_no} ({student.name})" if student
               else f"student #{rows[0].matched_student_id}")
        problems.append(
            f"Rows {_join(str(r.row_number) for r in rows)} are all bound to {who}. Only "
            "one mark per student can be submitted: skip the rows that are wrong."
        )
    return problems
