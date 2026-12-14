"""Turn the raw OCR text of one cell into a field value - without guessing.

The engine's safety rule lives here: a value is only reported as ``clear``
when the text is unambiguous and the model was confident. Everything else is
``uncertain`` (a plausible value was read, a person should glance at it) or
``illegible`` (nothing trustworthy was read: the value is left empty so no
number is ever invented). The raw OCR text always goes into the note so the
reviewer sees what the machine saw.

Pure functions only - no images, no OCR - so they are easy to unit-test.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Iterable, List, NamedTuple, Optional, Sequence, Tuple

CLEAR, UNCERTAIN, ILLEGIBLE = "clear", "uncertain", "illegible"
_RANK = {CLEAR: 0, UNCERTAIN: 1, ILLEGIBLE: 2}

DEFAULT_MIN_CONFIDENCE = 0.80     # below this a read is not "clear"
DEFAULT_ILLEGIBLE_BELOW = 0.50    # below this even a number-shaped read is not trusted

ABSENT_WORDS = {"ab", "a", "abs", "absent", "absnt", "abst"}


@dataclass
class FieldRead:
    """What one cell says, after cleaning."""
    value: str = ""
    legibility: str = CLEAR
    note: str = ""
    confidence: float = 1.0
    raw: str = ""

    def as_dict(self) -> dict:
        return {"text": self.value, "raw": self.raw, "confidence": round(self.confidence, 3),
                "legibility": self.legibility, "note": self.note}


def worst(*levels: str) -> str:
    """The least legible of several legibility levels."""
    return max(levels, key=lambda lv: _RANK.get(lv, 0)) if levels else CLEAR


def _fmt_score(score: float) -> str:
    return f"{score:.0%}"


# ================================================================== marks

_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1",
                            "|": "1", "i": "1", "!": "1", "S": "5", "s": "5", "B": "8",
                            "Z": "2", "z": "2", "g": "9", "q": "9"})
_NUMBER = re.compile(r"^\d{1,3}(?:\.\d{1,2})?$")
_FRACTION = re.compile(r"^(\d{1,3}(?:\.\d{1,2})?)\s*/\s*(\d{1,3})$")


def _normalise_number_text(token: str) -> str:
    """Decimal separators and stray punctuation -> plain '17.5' form."""
    t = token.strip()
    t = re.sub(r"(?<=\d)½", ".5", t).replace("½", "0.5").replace("·", ".").replace("•", ".").replace("∙", ".")
    t = re.sub(r"(?<=\d),(?=\d)", ".", t)          # 17,5 -> 17.5
    t = re.sub(r"(?<=\d)\s*\.\s*(?=\d)", ".", t)   # 17 . 5 -> 17.5
    return t.strip(" .,:;'\"`_-~=()[]{}|")    # '|' at an edge: usually a column rule


def _canonical_number(text: str) -> str:
    """'08' -> '8', '17.50' -> '17.5', '20.0' -> '20.0' (as written, minus zeros on the left)."""
    if "." in text:
        whole, frac = text.split(".", 1)
        whole = whole.lstrip("0") or "0"
        frac = frac.rstrip("0")
        return f"{whole}.{frac}" if frac else f"{whole}.0"
    return text.lstrip("0") or "0"


class MarksToken(NamedTuple):
    kind: str                 # 'number' | 'absent' | 'dash' | 'junk'
    value: str                # cleaned: '28', '17.5', 'AB', '-', or the raw junk
    adjusted: bool = False    # letters read as digits, or stray characters dropped
    out_of: str = ""          # denominator of '32/40'


def classify_marks_token(token: str) -> MarksToken:
    """What one whitespace-free token of a marks cell is."""
    raw = token.strip()
    letters = re.sub(r"[^A-Za-z]", "", raw).lower()
    if letters and letters == re.sub(r"[^A-Za-z.]", "", raw).replace(".", "").lower() \
            and not re.search(r"\d", raw):
        if letters in ABSENT_WORDS or re.fullmatch(r"a+b+s?e?n?t?", letters):
            return MarksToken("absent", "AB")
    if re.fullmatch(r"[-–—_~=]+", raw):
        return MarksToken("dash", "-")
    t = _normalise_number_text(raw)
    # Characters dropped around the number other than spaces and a full stop
    # ('(28)', '-28', '28|') may be noise - or a minus sign, or part of a
    # neighbouring value: worth a look, never silently.
    dropped = bool(set(raw) - set(t) - set(" .,·•∙½"))
    frac = _FRACTION.match(t.replace(" ", ""))
    if frac:
        return MarksToken("number", _canonical_number(frac.group(1)), dropped, frac.group(2))
    if _NUMBER.match(t):
        return MarksToken("number", _canonical_number(t), dropped)
    if re.search(r"\d", t) and len(t) <= 6:
        fixed = t.translate(_DIGIT_FIX)
        if _NUMBER.match(fixed):
            return MarksToken("number", _canonical_number(fixed), True)
    if re.fullmatch(r"\d{4,6}", t):
        return MarksToken("number", t, dropped)    # merged digits, judged by the caller
    return MarksToken("junk", raw)


def is_marks_like(text: str) -> bool:
    """A short number or an absent mark - what a marks cell holds."""
    tok = classify_marks_token(text.replace(" ", ""))
    return tok.kind == "absent" or (tok.kind == "number" and len(tok.value.split(".")[0]) <= 3)


def _split_merged(digits: str, max_marks: Optional[float]) -> Optional[Tuple[str, str]]:
    """'2328' (max 40) -> ('23', '28'): a struck-out value and its correction
    read as one token. Only when exactly one split gives two plausible marks."""
    if max_marks is None or not digits.isdigit() or len(digits) < 2:
        return None
    if float(digits) <= max_marks:
        return None
    options = []
    for cut in range(1, len(digits)):
        left, right = digits[:cut], digits[cut:]
        if (left[0] != "0" or left == "0") and (right[0] != "0" or right == "0") \
                and float(left) <= max_marks and float(right) <= max_marks:
            options.append((left, right))
    return options[0] if len(options) == 1 else None


def parse_marks(pieces: Sequence[Tuple[str, float]], max_marks: Optional[float] = None,
                min_confidence: float = DEFAULT_MIN_CONFIDENCE,
                illegible_below: float = DEFAULT_ILLEGIBLE_BELOW) -> FieldRead:
    """Read a marks cell from its OCR pieces (text, confidence), left to right.

    * blank -> '' (clear, "No marks written")
    * '28', '17.5', '17,5', '17·5', '17½', '32/40' -> the number;
      'AB'/'Absent' -> 'AB' (a lone 'A' too, but flagged: it can be a 4)
    * a merged '2328' above max_marks that splits into two plausible marks,
      or two numbers in one cell -> the last one (the correction), uncertain
    * low confidence -> uncertain if a plausible number was read, else
      illegible with marks '' so that nothing is guessed
    * a value above max_marks is reported as read; the validator rejects it
    * flagged although readable: letters taken as digits, stray characters
      dropped ('(28)'), a fraction other than .5 ('3.3' - often a speck),
      '/20' on a paper out of 40
    """
    pieces = [(t.strip(), float(s)) for t, s in pieces if t and t.strip()]
    if not pieces:
        return FieldRead(value="", legibility=CLEAR, note="No marks written", confidence=1.0)
    raw = " ".join(t for t, _ in pieces)
    conf = min(s for _, s in pieces)
    tokens: List[Tuple[str, float]] = []
    for text, score in pieces:
        # '32 / 40' arrives as one piece with spaces: keep a fraction together.
        joined = re.sub(r"\s*/\s*", "/", text)
        joined = re.sub(r"(?<=\d)\s*[.,·]\s*(?=\d)", ".", joined)
        for tok in joined.split():
            tokens.append((tok, score))
    # A '/40' or 'out of 40' after a number is the maximum, not a second mark.
    cleaned: List[Tuple[str, float]] = []
    i = 0
    while i < len(tokens):
        tok, score = tokens[i]
        low = tok.lower()
        if cleaned and re.fullmatch(r"/\d{1,3}", tok):
            i += 1
            continue
        if cleaned and low == "/" and i + 1 < len(tokens):
            i += 2
            continue
        if cleaned and low == "out" and i + 2 < len(tokens) and tokens[i + 1][0].lower() == "of":
            i += 3
            continue
        # A half written apart from its number ('17' '½', '17' '.5', '17.' '5'
        # read as separate boxes) belongs to it.
        if cleaned and re.fullmatch(r"\d{1,3}[.,·]?", cleaned[-1][0]) and (
                tok == "½" or re.fullmatch(r"[.,·]\d{1,2}", tok)
                or (cleaned[-1][0][-1] in ".,·" and re.fullmatch(r"\d{1,2}", tok))):
            prev, prev_score = cleaned[-1]
            cleaned[-1] = (prev + tok, min(prev_score, score))
            i += 1
            continue
        cleaned.append((tok, score))
        i += 1
    # 'A' 'B' read as two boxes is still 'AB'.
    if len(cleaned) > 1:
        together = "".join(tok for tok, _ in cleaned)
        if classify_marks_token(together).kind == "absent":
            cleaned = [(together, min(sc for _, sc in cleaned))]
    reads = [(classify_marks_token(tok), score, tok) for tok, score in cleaned]
    numbers = [(r, s, tok) for r, s, tok in reads if r.kind in ("number", "absent")]
    junk = [tok for r, _, tok in reads if r.kind == "junk"]
    dashes = [tok for r, _, tok in reads if r.kind == "dash"]

    if not numbers:
        if dashes and not junk:
            return FieldRead(value="-", legibility=UNCERTAIN, raw=raw, confidence=conf,
                             note=f"Only a dash is written (read '{raw}'); check whether the "
                                  "student was absent.")
        return FieldRead(value="", legibility=ILLEGIBLE, raw=raw, confidence=conf,
                         note=f"Marks could not be read (the scan shows '{raw}', "
                              f"{_fmt_score(conf)} sure); nothing was entered.")

    (kind, value, adjusted, out_of), score, token = numbers[-1]
    notes: List[str] = []
    legibility = CLEAR

    if kind == "number" and "." not in value and len(value) >= 4:
        split = _split_merged(value, max_marks)
        if split is None:
            return FieldRead(value="", legibility=ILLEGIBLE, raw=raw, confidence=conf,
                             note=f"Marks read as '{raw}', which is not a possible mark; "
                                  "nothing was entered.")
        value = split[1]
        legibility = UNCERTAIN
        notes.append(f"A value appears to be struck out and replaced (read '{token}' as "
                     f"{split[0]} corrected to {split[1]}); {split[1]} was taken.")
    if len(numbers) > 1:
        earlier = ", ".join(r.value for r, _, _ in numbers[:-1])
        legibility = UNCERTAIN
        notes.append(f"More than one value is written in the cell ({earlier} and {value}); "
                     f"the last one, {value}, was taken as the correction.")
    if junk:
        legibility = UNCERTAIN
        notes.append(f"The cell also holds writing that could not be read ('{' '.join(junk)}'), "
                     f"probably a struck-out value; {value} was taken.")
    if adjusted:
        legibility = UNCERTAIN
        notes.append(f"Read as '{token}' and taken as {value}; check the digits.")
    if out_of and max_marks is not None and float(out_of) != float(max_marks):
        legibility = UNCERTAIN
        notes.append(f"Written as '{token}': out of {out_of}, but this exam is out of "
                     f"{max_marks:g}; {value} was taken as written.")
    if kind == "number" and "." in value and not value.endswith(".5"):
        # Half marks are common; any other fraction is more often a speck or
        # a stroke of the pen read as a decimal point ('33' -> '3.3').
        legibility = UNCERTAIN
        notes.append(f"Read as {value}; check the decimal point.")
    if kind == "number" and max_marks is not None and re.fullmatch(r"\d\d5", value) \
            and float(value) > max_marks >= float(value[:2] + ".5"):
        # '175' on a paper out of 40: reported as read (the validator rejects
        # it), with the likely reading for the teacher to confirm.
        legibility = UNCERTAIN
        notes.append(f"Read as {value}, above the maximum of {max_marks:g}; if a decimal "
                     f"point was missed it is {value[:2]}.5.")
    if kind == "absent" and token.strip(" .").lower() == "a":
        # A lone 'A' is the shakiest absent mark: a hand-written 4 can look the same.
        legibility = UNCERTAIN
        notes.append("A single 'A' was taken as absent; check it is not a number.")
    # Judge the value by the confidence of the token it came from: an
    # unreadable crossed-out scrawl next to a clear '28' must not hide the 28
    # (the cell is already flagged above).
    if kind == "number" and max_marks is not None and score < min_confidence \
            and float(value) > max_marks:
        # Low confidence *and* impossible: treat as unread rather than as a value.
        return FieldRead(value="", legibility=ILLEGIBLE, raw=raw, confidence=conf,
                         note=f"Marks read as '{raw}' with low confidence "
                              f"({_fmt_score(score)}) and above the maximum; nothing was entered.")
    if score < illegible_below:
        return FieldRead(value="", legibility=ILLEGIBLE, raw=raw, confidence=conf,
                         note=f"Marks are unclear (the scan shows '{raw}', only "
                              f"{_fmt_score(score)} sure); nothing was entered.")
    if score < min_confidence:
        legibility = UNCERTAIN
        notes.append(f"Read as '{token}' with low confidence ({_fmt_score(score)}).")
    return FieldRead(value=value, legibility=legibility, note=" ".join(notes), raw=raw,
                     confidence=conf)


# ============================================================= enrollment

_ENR_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1",
                                "|": "1", "i": "1", "!": "1", "S": "5", "s": "5", "B": "8",
                                "Z": "2", "z": "2"})


@dataclass
class EnrollmentProfile:
    """What enrollment numbers of this class look like, learned from the roster.

    Only the *shape* is learned (lengths, digits-only or not, separators); the
    roster values themselves are never used to fill in or correct a read -
    the matcher must see what was written."""
    lengths: Counter = field(default_factory=Counter)
    digits_only: bool = True
    keep_chars: str = ""          # separators that are part of the IDs, e.g. '/'

    @classmethod
    def from_roster(cls, roster: Optional[Iterable[dict]]) -> "EnrollmentProfile":
        values = []
        for entry in roster or []:
            value = str(entry.get("enrollment_no") or entry.get("enrollment") or "").strip()
            if value:
                values.append(value)
        if not values:
            return cls()
        keep = "".join(sorted({c for v in values for c in v if c in "/-."}))
        compact = [re.sub(r"\s", "", v) for v in values]
        if not keep:
            compact = [v.replace("-", "") for v in compact]
        return cls(lengths=Counter(len(v) for v in compact),
                   digits_only=all(v.isdigit() for v in compact), keep_chars=keep)

    @property
    def typical_length(self) -> Optional[int]:
        return self.lengths.most_common(1)[0][0] if self.lengths else None

    def plausible_length(self, n: int) -> bool:
        if not self.lengths:
            return 6 <= n <= 16
        return min(self.lengths) - 2 <= n <= max(self.lengths) + 2


def _compact_enrollment(text: str, profile: EnrollmentProfile) -> str:
    drop = "".join(c for c in " -_.,:;'\"`" if c not in profile.keep_chars)
    return "".join(c for c in text.strip() if c not in drop)


def looks_like_enrollment(text: str, profile: Optional[EnrollmentProfile] = None) -> bool:
    """An enrollment-shaped token: long, (nearly) all digits once the usual
    OCR letter/digit confusions are undone."""
    profile = profile or EnrollmentProfile()
    compact = _compact_enrollment(text, profile)
    if not compact or not profile.plausible_length(len(compact)):
        return False
    if profile.digits_only:
        fixed = compact.translate(_ENR_DIGIT_FIX)
        digits = sum(c.isdigit() for c in fixed)
        return digits >= max(5, 0.85 * len(fixed)) and sum(c.isdigit() for c in compact) >= 0.5 * len(compact)
    return sum(c.isdigit() for c in compact) >= 4 and sum(c.isalnum() for c in compact) >= 0.7 * len(compact)


def clean_enrollment(pieces: Sequence[Tuple[str, float]],
                     profile: Optional[EnrollmentProfile] = None,
                     min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> FieldRead:
    """Enrollment as written, minus spaces/dashes, with O->0, I->1, S->5,
    B->8, Z->2 undone when the class's numbers are all digits."""
    profile = profile or EnrollmentProfile()
    pieces = [(t, float(s)) for t, s in pieces if t and t.strip()]
    if not pieces:
        return FieldRead(value="", legibility=CLEAR, confidence=1.0)
    raw = " ".join(t for t, _ in pieces)
    conf = min(s for _, s in pieces)
    compact = _compact_enrollment(raw, profile)
    value = compact.upper() if not profile.digits_only else compact
    notes: List[str] = []
    legibility = CLEAR
    if profile.digits_only and re.search(r"\d", compact):
        value = compact.translate(_ENR_DIGIT_FIX)
        if not value.isdigit():
            legibility = UNCERTAIN
            notes.append(f"Enrollment read as '{raw}' contains characters that are not digits.")
    typical = profile.typical_length
    if typical and len(value) not in profile.lengths and value:
        legibility = UNCERTAIN
        notes.append(f"Enrollment '{value}' has {len(value)} characters; this class's "
                     f"numbers have {typical}.")
    if conf < min_confidence:
        legibility = UNCERTAIN
        notes.append(f"Enrollment read as '{raw}' with low confidence ({_fmt_score(conf)}).")
    return FieldRead(value=value, legibility=legibility, note=" ".join(notes), raw=raw,
                     confidence=conf)


# =================================================================== names

def looks_like_name(text: str) -> bool:
    letters = sum(c.isalpha() for c in text)
    visible = sum(not c.isspace() for c in text)
    return letters >= 2 and letters >= 0.6 * max(1, visible)


def clean_name(pieces: Sequence[Tuple[str, float]],
               min_confidence: float = DEFAULT_MIN_CONFIDENCE) -> FieldRead:
    """The name as written: pieces joined in reading order, a serial number
    that ran into the name removed, stray rules/punctuation trimmed. Short
    forms and initials ('Kr.', 'R. Khanna') are kept - the matcher knows them."""
    pieces = [(t, float(s)) for t, s in pieces if t and t.strip()]
    if not pieces:
        return FieldRead(value="", legibility=CLEAR, confidence=1.0)
    raw = " ".join(t.strip() for t, _ in pieces)
    conf = min(s for _, s in pieces)
    value = re.sub(r"\s+", " ", raw)
    value = re.sub(r"^\s*\d{1,3}\s*[.)\-:]?\s+(?=[A-Za-z])", "", value)   # '12. Name'
    value = value.strip(" |_-–—:;,~=*'\"`")
    notes: List[str] = []
    legibility = CLEAR
    if re.search(r"\d", value):
        legibility = UNCERTAIN
        notes.append(f"Name read as '{raw}' contains digits.")
    if conf < min_confidence:
        legibility = UNCERTAIN
        notes.append(f"Name read as '{raw}' with low confidence ({_fmt_score(conf)}).")
    return FieldRead(value=value, legibility=legibility, note=" ".join(notes), raw=raw,
                     confidence=conf)


# ================================================================ headers

HEADER_PHRASES = {
    "sno": ["s no", "sno", "s.no", "sl no", "slno", "sr no", "srno", "sr", "sl", "serial",
            "serial no", "s n", "sn", "no", "#"],
    "enrollment": ["enrollment", "enrolment", "enrollment no", "enrolment no", "enroll no",
                   "enrol no", "enrollment number", "enrolment number", "enroll", "enrol",
                   "roll", "roll no", "roll number", "reg", "reg no", "regn no",
                   "registration", "registration no", "registration number", "admission no",
                   "student id", "id", "uid", "prn", "usn"],
    "name": ["name", "student", "student name", "students name", "name of student",
             "name of the student", "candidate", "candidate name", "name of candidate",
             "name of the candidate"],
    "marks": ["marks", "mark", "score", "obtained", "marks obtained", "total", "ia",
              "ia marks", "awarded", "marks awarded"],
}
_PHRASE_INDEX = {re.sub(r"[^a-z#]", "", p): role
                 for role, phrases in HEADER_PHRASES.items() for p in phrases}


def _key(text: str) -> str:
    return re.sub(r"[^a-z#]", "", text.lower())


def header_role(text: str, fuzzy: bool = True) -> Optional[str]:
    """Which column a header label names ('sno', 'enrollment', 'name',
    'marks') or None. Tolerates OCR noise ('Enrolment N0.', 'Narne',
    'S·No', 'Marks /40') by exact match on letters, then (``fuzzy``) a close
    match for longer words. Short labels ('no', 'id', 'ia') must match
    exactly."""
    key = _key(text)
    if not key:
        return None
    if key in _PHRASE_INDEX:
        return _PHRASE_INDEX[key]
    # Classic OCR confusions in printed and handwritten labels: 'rn' for 'm'
    # ('Narne'), 'vv' for 'w', 'cl' for 'd'.
    alt = key.replace("rn", "m").replace("vv", "w").replace("cl", "d")
    if alt in _PHRASE_INDEX:
        return _PHRASE_INDEX[alt]
    if not fuzzy or len(key) < 4:
        return None
    best, best_role = 0.0, None
    for phrase, role in _PHRASE_INDEX.items():
        if len(phrase) < 4:
            continue
        ratio = SequenceMatcher(None, key, phrase).ratio()
        if ratio > best:
            best, best_role = ratio, role
    if best >= 0.8:
        return best_role
    for stem, role in (("enrol", "enrollment"), ("regist", "enrollment"),
                       ("candidat", "name"), ("student", "name"), ("obtain", "marks")):
        if key.startswith(stem):
            return role
    return None


def header_roles_in(text: str) -> List[Tuple[str, int, int]]:
    """Roles named inside one OCR box that may hold several header labels
    ('S.No Enrollment No.'): [(role, start_char, end_char)], longest phrase
    first, left to right."""
    words = [(m.group(), m.start(), m.end()) for m in re.finditer(r"\S+", text)]
    out: List[Tuple[str, int, int]] = []
    i = 0
    while i < len(words):
        # Exact phrases first (longest wins), then a fuzzy match on one or two
        # words only - a fuzzy match on a long span would swallow a neighbouring
        # label ('S.No Enrollment No.' is close to 'Enrollment No.').
        attempts = [(span, False) for span in (4, 3, 2, 1)] + [(2, True), (1, True)]
        for span, fuzzy in attempts:
            if i + span > len(words):
                continue
            chunk = " ".join(w for w, _, _ in words[i:i + span])
            role = header_role(chunk, fuzzy=fuzzy)
            if role:
                out.append((role, words[i][1], words[i + span - 1][2]))
                i += span
                break
        else:
            i += 1
    return out


FOOTER_WORDS = ("signature", "sign", "signed", "examiner", "teacher", "hod", "principal",
                "coordinator", "verified", "checked", "total", "average", "present", "students",
                "date", "remarks", "page")


def is_footer_text(text: str) -> bool:
    low = text.lower()
    return any(re.search(rf"\b{w}\b", low) for w in FOOTER_WORDS)
